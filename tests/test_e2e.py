"""End to end over MCP (STA use case 3): the real composition, its lifespan and Docket
worker, and the real ``openai_responses`` backend speaking to ``OpenAIMock``.

Nothing inside Hotline is faked: the only override is the backend's HTTP client, and
the ``Turns.enqueue`` spy calls the real method. Each test takes ``engine``, so it
runs on the memory engine and, with a Redis at hand, on Redis too. What the mock saw
is read inside ``serving``: leaving it releases whatever the mock still holds.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP

from kubed.hotline.caller import ANONYMOUS
from kubed.hotline.domain import TaskQuery, TaskRecord, TaskState
from kubed.hotline.hub import Hub, Turns
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, posts, serving

pytestmark = pytest.mark.unit


@pytest.fixture
def app(engine) -> QuickMCP:
    return create_app(config(engine))


@pytest.fixture
def queued(monkeypatch) -> list[tuple[str, int]]:
    """Every turn queued on Docket (path B); each goes on to the real method."""
    seen: list[tuple[str, int]] = []
    real = Turns.enqueue

    async def enqueue(self: Turns, task_id: str, number: int) -> str:
        seen.append((task_id, number))
        return await real(self, task_id, number)

    monkeypatch.setattr(Turns, "enqueue", enqueue)
    return seen


async def stored(app: QuickMCP, task_id: str) -> TaskRecord:
    return await (await app.resolve(Hub)).get(ANONYMOUS, task_id)


async def only_task(app: QuickMCP, agent: str) -> TaskRecord:
    """The caller's one task with ``agent``, once there is one."""
    hub = await app.resolve(Hub)
    found: list[TaskRecord] = []

    async def listed() -> bool:
        found[:] = (await hub.list_tasks(ANONYMOUS, TaskQuery(agent=agent))).tasks
        return bool(found)

    await until(listed, timeout=ENDS)
    [task] = found
    return task


async def ends_cancelled(app: QuickMCP, task_id: str) -> TaskRecord:
    async def cancelled() -> bool:
        return (await stored(app, task_id)).state == TaskState.CANCELLED

    await until(cancelled, timeout=ENDS)
    return await stored(app, task_id)


async def test_mcp_path_b_end_to_end(app, queued) -> None:
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "assistant", "message": "hi"}
            )
            out = sent.structured_content
            polled = await client.call_tool("get_task", {"task_id": out["task_id"]})
            read = await client.read_resource(f"task://{out['task_id']}")
            record = await stored(app, out["task_id"])
        seen = posts(mock)
    assert (out["state"], out["reply"]) == ("completed", "turn 1")
    assert queued == [(out["task_id"], 1)], "path B: queued on Docket"
    assert polled.structured_content == out
    resource = json.loads(read[0].text)
    assert resource == record.model_dump(mode="json", exclude={"backend_state"})
    assert (resource["task_id"], resource["state"]) == (out["task_id"], "completed")
    assert resource["messages"][-1]["parts"][0]["text"] == "turn 1"
    assert record.agent == "default/assistant"
    [post] = seen
    assert (post.json["input"], post.json["model"]) == ("hi", "gpt-5")


async def test_mcp_path_a_end_to_end(app, queued) -> None:
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "hi"}
            )
            out = (await task.result()).structured_content
            record = await stored(app, out["task_id"])
        seen = posts(mock)
    assert (out["state"], out["reply"]) == ("completed", "turn 1")
    assert queued == [], "path A runs in its own execution"
    assert (record.state, record.agent) == (TaskState.COMPLETED, "default/assistant")
    assert len(seen) == 1


async def test_path_a_cancel_tells_the_backend(app, queued, fast_polls) -> None:
    mock = OpenAIMock(stuck=True)
    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "worker", "message": "hi"}
            )
            await until(
                lambda: any(r.method == "GET" for r in mock.requests), timeout=ENDS
            )
            running = await only_task(app, "worker")
            await task.cancel()
            record = await ends_cancelled(app, running.task_id)
            await until(lambda: mock.cancelled, timeout=ENDS)
        cancelled, seen = list(mock.cancelled), posts(mock)
    assert record.status_message == "cancelled by the caller"
    assert cancelled == ["resp_1"]
    assert len(seen) == 1
    assert queued == []


async def test_path_a_cancel_closes_a_plain_turn(app, queued) -> None:
    """Review Focus 5: a turn with no response id yet is closed, never cancelled."""
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "hang"}
            )
            await mock.arrived.wait()
            running = await only_task(app, "assistant")
            await task.cancel()
            record = await ends_cancelled(app, running.task_id)
            await until(lambda: mock.closed, timeout=ENDS)
        closed, cancelled, seen = mock.closed, list(mock.cancelled), posts(mock)
    assert record.status_message == "cancelled by the caller"
    assert closed
    assert cancelled == []
    assert len(seen) == 1
    assert queued == []


async def test_the_agents_mode_reaches_the_backend(app) -> None:
    mock = OpenAIMock()
    headers = {"Hotline-Tools": "agents", "Hotline-Agents": "assistant"}
    async with (
        serving(app, mock) as served,
        served.mcp(headers, mode="legacy") as client,
    ):
        async with asyncio.timeout(ENDS):
            names = [tool.name for tool in await client.list_tools()]
            sent = await client.call_tool("assistant", {"message": "hi"})
            out = sent.structured_content
            record = await stored(app, out["task_id"])
        seen = posts(mock)
    assert names == ["assistant", "get_task"]
    assert (out["state"], out["reply"]) == ("completed", "turn 1")
    assert record.agent == "default/assistant"
    assert len(seen) == 1


async def test_an_approval_round_trip_over_mcp(app, queued) -> None:
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "deployer", "message": "deploy"}
            )
            asked = sent.structured_content
            [pending] = asked["pending_inputs"]
            answer: dict[str, Any] = {
                "to": "deployer",
                "task_id": asked["task_id"],
                "input_id": pending["input_id"],
                "decision": "approve",
            }
            done = (await client.call_tool("send_message", answer)).structured_content
            record = await stored(app, asked["task_id"])
        seen = posts(mock)
    assert asked["state"] == "input_required"
    assert pending["input_id"].startswith("mcpr_")
    assert (done["task_id"], done["state"], done["reply"]) == (
        asked["task_id"],
        "completed",
        "deployed",
    )
    assert (record.state, record.agent) == (TaskState.COMPLETED, "default/deployer")
    assert queued == [(asked["task_id"], 1), (asked["task_id"], 2)]
    first, second = seen
    assert first.json["input"] == "deploy"
    [answered] = [
        i for i in second.json["input"] if i["type"] == "mcp_approval_response"
    ]
    assert answered["approve"] is True
    assert answered["approval_request_id"] == pending["input_id"]
