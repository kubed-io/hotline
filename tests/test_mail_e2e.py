"""The whole mail path end to end (MAIL-3 to MAIL-6, MBR-24): the real composition, its
lifespan and Docket worker, and members speaking through the hub and MCP. Nothing inside
Hotline is faked, and no backend is reached: mail runs no turn."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from a2a.types import TaskState as A2AState
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP

from kubed.hotline.caller import A2A_ANONYMOUS, ANONYMOUS
from kubed.hotline.domain import TaskState
from kubed.hotline.main import create_app
from tests import member_setup
from tests.a2a_sdk import a2a_client, a2a_send
from tests.conftest import covering
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import BACKENDS, ENDS, config, serving, stored

pytestmark = pytest.mark.unit


def build(
    engine: dict[str, Any],
    members: dict[str, Any] | None = None,
    notifiers: list[dict[str, Any]] | None = None,
    **hub: Any,
):
    return create_app(
        {
            **config(engine, **hub),
            "members": members or {},
            "notifiers": notifiers or [],
        }
    )


async def test_an_unanswered_mail_expires_on_the_real_worker(engine) -> None:
    app: QuickMCP = create_app(
        {
            **config(engine, task_ttl=60, input_timeout=30),
            "backends": [{**b, "job_timeout": 1} for b in BACKENDS],  # CFG-15
            "members": {"answer_timeout": 1, "message_ttl": 30},
            "notifiers": [],
        }
    )
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        joined = await member_setup.join(app, "default", "idle")
        async with asyncio.timeout(ENDS):
            sent = await c.call_tool(
                "send_message", {"to": "idle", "message": "hi", "wait_seconds": 0}
            )
            task_id = sent.structured_content["task_id"]
            assert sent.structured_content["state"] == "submitted"

            async def failed() -> bool:
                return (await stored(app, task_id)).state == TaskState.FAILED

            await until(failed, timeout=ENDS)
            record = await stored(app, task_id)
            [message] = await member_setup.take(
                app, joined
            )  # the message outlives its task
    assert record.status_message == "no answer from idle"
    assert message["text"] == "hi"


async def test_mail_to_a_covered_name_is_taken_after_the_join(engine) -> None:
    app = build(engine, notifiers=covering("open"))
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        async with asyncio.timeout(ENDS):
            sent = await c.call_tool(
                "send_message",
                {"to": "open/late", "message": "early", "wait_seconds": 0},
            )
            task_id = sent.structured_content["task_id"]
            assert sent.structured_content["state"] == "submitted"
            joined = await member_setup.join(app, "open", "late")
            [message] = await member_setup.take(app, joined)
            record = await stored(app, task_id)
    assert (message["task_id"], message["text"]) == (task_id, "early")
    assert record.state == TaskState.WORKING


async def test_an_a2a_sender_gets_the_members_answer(engine) -> None:
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served:
        joined = await member_setup.join(app, "default", "helper")
        async with asyncio.timeout(ENDS):
            _, client = await a2a_client(served.http, "helper")
            sending = asyncio.create_task(a2a_send(client, "ping"))
            try:
                [message] = await member_setup.take(app, joined)
                answered = await member_setup.answer(
                    served, joined, A2A_ANONYMOUS, "pong"
                )
                assert answered["state"] == "completed"
                await member_setup.ack(app, joined, [message["id"]])
                task = await sending
            finally:
                sending.cancel()
            record = await stored(app, task.id, "default/a2a")
    assert message["text"] == "ping"
    assert task.status.state == A2AState.TASK_STATE_COMPLETED
    assert [p.text for p in task.status.message.parts] == ["pong"]
    assert record.state == TaskState.COMPLETED


async def test_an_mcp_sender_gets_the_members_answer(engine) -> None:
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        joined = await member_setup.join(app, "default", "helper")
        async with asyncio.timeout(ENDS):
            sending = asyncio.create_task(
                c.call_tool("send_message", {"to": "helper", "message": "ping"})
            )
            try:
                [message] = await member_setup.take(app, joined)
                answered = await member_setup.answer(served, joined, ANONYMOUS, "pong")
                assert answered["state"] == "completed"
                await member_setup.ack(app, joined, [message["id"]])
                sent = (await sending).structured_content
            finally:
                sending.cancel()
            record = await stored(app, sent["task_id"])
    assert message["text"] == "ping"
    assert (sent["state"], sent["message"]) == ("completed", "pong")
    assert record.state == TaskState.COMPLETED


async def test_two_senders_under_one_name_do_not_cancel_each_other(engine) -> None:
    """Two sends under the anonymous caller, as two clients that share a name: each
    is a task of its own, and both stay open (MAIL-33)."""
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        joined = await member_setup.join(app, "default", "helper")
        async with asyncio.timeout(ENDS):
            first, second = [
                (
                    await c.call_tool(
                        "send_message",
                        {"to": "helper", "message": text, "wait_seconds": 0},
                    )
                ).structured_content["task_id"]
                for text in ("one", "two")
            ]
            old = await stored(app, first)
            new = await stored(app, second)
            taken: list[dict[str, Any]] = []
            while len(taken) < 2:
                taken += await member_setup.take(app, joined)
    assert first != second
    assert (old.state, new.state) == (TaskState.SUBMITTED, TaskState.SUBMITTED)
    assert [m["text"] for m in taken] == ["one", "two"]


async def test_a_member_answers_each_message_by_its_task_id(engine) -> None:
    """Two messages wait in a member's box; it answers each by the ``task_id`` its
    mail names, over MCP as a model would, and each sender's task gets its own."""
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        joined = await member_setup.join(app, "default", "helper")
        member = member_setup.member_headers(joined)
        async with asyncio.timeout(ENDS):
            asked = [
                (
                    await c.call_tool(
                        "send_message",
                        {"to": "helper", "message": text, "wait_seconds": 0},
                    )
                ).structured_content["task_id"]
                for text in ("one", "two")
            ]
            taken: list[dict[str, Any]] = []
            while len(taken) < 2:
                taken += await member_setup.take(app, joined)
            async with served.mcp(member, mode="legacy") as helper:
                for message in reversed(taken):
                    done = await helper.call_tool(
                        "send_message",
                        {
                            "to": message["from"],
                            "task_id": message["task_id"],
                            "message": f"re {message['text']}",
                        },
                    )
                    assert done.structured_content["task_id"] == message["task_id"]
            records = [await stored(app, task_id) for task_id in asked]
    assert [(r.state, r.messages[-1].parts[0].text) for r in records] == [
        (TaskState.COMPLETED, "re one"),
        (TaskState.COMPLETED, "re two"),
    ]


async def test_an_answer_by_task_id_over_an_mcp_task_returns_the_completed_task(
    engine,
) -> None:
    """Path A: the answer runs as an MCP task, and its result is the task it
    completed."""
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        joined = await member_setup.join(app, "default", "helper")
        member = member_setup.member_headers(joined)
        async with asyncio.timeout(ENDS):
            for text in ("one", "two"):
                await c.call_tool(
                    "send_message", {"to": "helper", "message": text, "wait_seconds": 0}
                )
            taken: list[dict[str, Any]] = []
            while len(taken) < 2:
                taken += await member_setup.take(app, joined)
            first = taken[0]
            async with served.mcp(member) as helper:
                task = await call_tool_task(
                    helper,
                    "send_message",
                    {"to": first["from"], "task_id": first["task_id"], "message": "ok"},
                )
                done = (await task.result()).structured_content
            record = await stored(app, first["task_id"])
            other = await stored(app, taken[1]["task_id"])
    assert (done["task_id"], done["state"]) == (first["task_id"], "completed")
    assert record.state == TaskState.COMPLETED
    assert other.state == TaskState.WORKING
