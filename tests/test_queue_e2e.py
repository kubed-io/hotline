"""A conversation's queue end to end over MCP path B (STA-17, STA-18): the real
composition, its lifespan and Docket worker, and the real ``openai_responses``
backend speaking to ``OpenAIMock``. Each test takes ``engine``, so it runs on the
memory engine and, with a Redis at hand, on Redis too."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastmcp import Client
from kubed.mcp import QuickMCP

from kubed.hotline.domain import TaskState
from kubed.hotline.hub import Turns
from kubed.hotline.hub import turns as turns_module
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, posts, serving, stored

pytestmark = pytest.mark.unit

WAITING = "waiting for the tasks before it in this conversation"


@pytest.fixture
def app(engine) -> QuickMCP:
    return create_app(config(engine))


async def send(client: Client, message: str, **more: Any) -> dict[str, Any]:
    """``send_message`` on path B, returned at once (``wait_seconds`` 0)."""
    arguments = {"to": "assistant", "message": message, "wait_seconds": 0, **more}
    return (await client.call_tool("send_message", arguments)).structured_content


async def ends(app: QuickMCP, task_id: str, state: TaskState) -> None:
    async def there() -> bool:
        return (await stored(app, task_id)).state == state

    await until(there, timeout=ENDS)


async def test_a_second_message_runs_after_the_first(app) -> None:
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            first = await send(client, "gated")
            await until(lambda: mock.waiting == 1, timeout=ENDS)
            second = await send(client, "next", context_id=first["context_id"])
            waiting = await stored(app, second["task_id"])
            held = len(posts(mock))
            mock.gate.set()
            await ends(app, second["task_id"], TaskState.COMPLETED)
            head = await stored(app, first["task_id"])
        seen = posts(mock)
    assert (waiting.state, waiting.status_message) == (TaskState.SUBMITTED, WAITING)
    assert second["context_id"] == first["context_id"]
    assert held == 1, "the second waits: nothing is sent beside the first"
    assert head.state == TaskState.COMPLETED
    assert [p.json["input"] for p in seen] == ["gated", "next"]
    # It continues from the first's response (BCK-19).
    assert seen[1].json["previous_response_id"] == head.backend_state["response_id"]


@pytest.mark.parametrize("answer", ["answered", "timed out"])
async def test_a_queued_message_waits_for_an_input_ahead(engine, answer: str) -> None:
    """The head waits on an approval: the next runs once it is answered, or once
    ``hub.input_timeout`` fails it. The timeout is a real-time contract (STA-16)."""
    app = create_app(config(engine, input_timeout=1))
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            first = await send(client, "deploy", to="deployer", wait_seconds=ENDS)
            [pending] = first["pending_inputs"]
            second = await send(
                client, "next", to="deployer", context_id=first["context_id"]
            )
            held = len(posts(mock))
            if answer == "answered":
                await send(
                    client,
                    "yes",
                    to="deployer",
                    task_id=first["task_id"],
                    inputs={pending["input_id"]: True},
                )
            await ends(app, second["task_id"], TaskState.COMPLETED)
            head = await stored(app, first["task_id"])
        seen = posts(mock)
    assert first["state"] == "input_required"
    assert (second["state"], held) == ("submitted", 1)
    if answer == "answered":
        assert head.state == TaskState.COMPLETED
        assert len(seen) == 3 and seen[-1].json["input"] == "next"
    else:
        assert head.state == TaskState.FAILED
        assert [p.json["input"] for p in seen] == ["deploy", "next"]


async def test_cancelling_the_queued_one_leaves_the_head_alone(app) -> None:
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            first = await send(client, "gated")
            await until(lambda: mock.waiting == 1, timeout=ENDS)
            second = await send(client, "next", context_id=first["context_id"])
            await client.call_tool("cancel_task", {"task_id": second["task_id"]})
            head = await stored(app, first["task_id"])
            mock.gate.set()
            await ends(app, first["task_id"], TaskState.COMPLETED)
            cancelled = await stored(app, second["task_id"])
        seen = posts(mock)
    assert head.state == TaskState.WORKING
    assert cancelled.state == TaskState.CANCELLED
    assert [p.json["input"] for p in seen] == ["gated"]


async def test_queued_turns_past_concurrency_never_delay_another_agent(app) -> None:
    """25 messages on one conversation, each held at the mock once it runs, behind a
    head that holds one of the worker's 20 slots: the 24 waiting hold none, so a send
    to another agent completes in its wait (STA-18)."""
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            first = await send(client, "gated")
            for _ in range(24):
                await send(client, "gated", context_id=first["context_id"])
            other = await send(client, "hi", to="deployer", wait_seconds=ENDS)
            running = mock.waiting
    assert other["state"] == "completed"
    assert running == 1


async def test_a_lost_bring_forward_runs_by_the_fallback_on_docket(
    app, monkeypatch
) -> None:
    """The head's leave fails to queue the next turn: its ``queued:`` check, armed
    half a second out and re-armed by its own run while the head is held, runs it on
    the real Docket. The fallback's period is the real-time contract here."""
    monkeypatch.setattr(turns_module, "QUEUE_RECHECK", 0.5)
    rechecks: list[str] = []
    real_recheck, real_enqueue = Turns.recheck, Turns.enqueue
    lost: list[str] = []

    async def recheck(self: Turns, tenant: str, task_id: str, number: int) -> None:
        rechecks.append(task_id)
        await real_recheck(self, tenant, task_id, number)

    async def enqueue(self: Turns, tenant: str, task_id: str, number: int) -> str:
        if task_id in rechecks[1:] and not lost:
            lost.append(task_id)
            raise RuntimeError("the queue is down")
        return await real_enqueue(self, tenant, task_id, number)

    monkeypatch.setattr(Turns, "recheck", recheck)
    monkeypatch.setattr(Turns, "enqueue", enqueue)
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            first = await send(client, "gated")
            await until(lambda: mock.waiting == 1, timeout=ENDS)
            second = await send(client, "next", context_id=first["context_id"])
            await until(lambda: rechecks.count(second["task_id"]) >= 2, timeout=ENDS)
            mock.gate.set()
            await ends(app, second["task_id"], TaskState.COMPLETED)
    assert lost == [second["task_id"]], "the head's leave lost its enqueue"
