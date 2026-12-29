"""The whole mail path end to end (MAIL-23, MAIL-27, MAIL-33): the real composition, its
lifespan and Docket worker, and named callers speaking through the hub and MCP. Nothing
inside Hotline is faked, and no backend is reached: mail runs no turn."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from a2a.types import TaskState as A2AState
from fastmcp_tasks.client import ToolTask, call_tool_task
from kubed.mcp import QuickMCP, ToolError
from kubed.mcp.queue import Inbox

from kubed.hotline.caller import A2A_ANONYMOUS
from kubed.hotline.domain import DEFAULT_TENANT, TaskQuery, TaskState
from kubed.hotline.hub import Hub, Inboxes, Mail, TaskRecords
from kubed.hotline.hub import hub as hub_module
from kubed.hotline.hub import records as records_module
from kubed.hotline.hub.records import box_name
from kubed.hotline.main import create_app
from kubed.hotline.views import agent_text
from tests.a2a_sdk import a2a_client, a2a_send
from tests.conftest import covering
from tests.fakes import CALLER, CALLER_ID, until
from tests.mock_backends import OpenAIMock
from tests.served import BACKENDS, ENDS, Served, config, serving, stored
from tests.test_inbox import mail_rows
from tests.test_listen import renewing_fast

pytestmark = pytest.mark.unit


def build(
    engine: dict[str, Any],
    mail: dict[str, Any] | None = None,
    notifiers: list[dict[str, Any]] | None = None,
    **hub: Any,
):
    return create_app(
        {
            **config(engine, **hub),
            "mail": mail or {},
            "notifiers": notifiers or [],
        }
    )


# The identities of test clients named ``helper`` and ``docs``: no sign-in, client
# ``other`` (AUTH-3).
HELPER, DOCS = "default/helper@.other", "default/docs@.other"


async def opened(app: QuickMCP, address: str) -> str:
    """``address``'s inbox, made as a request by it makes it (MAIL-23): an identity,
    or a covered name's plain address (MAIL-26)."""
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, address)
    return address


async def outcomes(app: QuickMCP, address: str) -> list[tuple[str, TaskState]]:
    """The tasks whose end waits in ``address``'s outcome list (MAIL-34), with their
    state."""
    found = await (await app.resolve(TaskRecords)).outcomes(DEFAULT_TENANT, address)
    return [(r.task_id, r.state) for r in found]


async def take(app: QuickMCP, address: str) -> list[dict[str, Any]]:
    """The next message in ``address``'s inbox, as ``a2a://inbox/next`` gives it,
    taken again until it gives one."""
    mail = await app.resolve(Mail)
    async with asyncio.timeout(ENDS):
        while True:
            message, _ = await mail.next(DEFAULT_TENANT, address)
            if message is not None:
                return [message.model_dump(mode="json", by_alias=True)]
            await asyncio.sleep(0.05)


async def answer(
    served: Served, name: str, to: str, text: str, task_id: str | None = None
) -> dict[str, Any]:
    """``name``'s ``send_message`` to ``to`` over MCP, which answers the mail task
    ``task_id``, or without it the one open from a ``to`` that takes no mail
    (MAIL-33): its structured content."""
    sent = {"to": to, "message": text, "wait_seconds": 0}
    if task_id is not None:
        sent["task_id"] = task_id
    async with served.mcp({"Hotline-Agent": name}, mode="legacy") as client:
        return (await client.call_tool("send_message", sent)).structured_content


async def test_an_unanswered_mail_expires_on_the_real_worker(engine) -> None:
    app: QuickMCP = create_app(
        {
            **config(engine, input_timeout=30),
            "backends": [{**b, "job_timeout": 1} for b in BACKENDS],  # CFG-15
            "mail": {"answer_timeout": 1},
            "notifiers": [],
        }
    )
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        await opened(app, "default/idle@.other")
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
    assert record.status_message == "not read by idle"


async def test_mail_to_a_covered_name_is_taken_once_it_is_used(engine) -> None:
    app = build(engine, notifiers=covering("open"))
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        async with asyncio.timeout(ENDS):
            sent = await c.call_tool(
                "send_message",
                {"to": "open/late", "message": "early", "wait_seconds": 0},
            )
            task_id = sent.structured_content["task_id"]
            assert sent.structured_content["state"] == "submitted"
            [message] = await take(app, await opened(app, "open/late"))
            record = await stored(app, task_id)
    assert (message["task_id"], message["text"]) == (task_id, "early")
    assert record.state == TaskState.WORKING


async def test_an_a2a_sender_gets_the_inboxs_answer(engine) -> None:
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served:
        helper = await opened(app, HELPER)
        # A live inbox, so the blocking send waits for the answer (A2A-18).
        await (await app.resolve(Inboxes)).read(DEFAULT_TENANT, HELPER)
        async with asyncio.timeout(ENDS):
            _, client = await a2a_client(served.http, "helper")
            sending = asyncio.create_task(a2a_send(client, "ping"))
            try:
                [message] = await take(app, helper)
                answered = await answer(served, "helper", A2A_ANONYMOUS, "pong")
                assert answered["state"] == "completed"
                task = await sending
            finally:
                sending.cancel()
            record = await stored(app, task.id, "default/a2a")
    assert message["text"] == "ping"
    assert task.status.state == A2AState.TASK_STATE_COMPLETED
    assert [p.text for p in task.status.message.parts] == ["pong"]
    assert record.state == TaskState.COMPLETED


async def test_an_mcp_sender_gets_the_inboxs_answer(engine) -> None:
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        helper = await opened(app, HELPER)
        async with asyncio.timeout(ENDS):
            sending = asyncio.create_task(
                c.call_tool("send_message", {"to": "helper", "message": "ping"})
            )
            try:
                [message] = await take(app, helper)
                answered = await answer(
                    served, "helper", CALLER, "pong", message["task_id"]
                )
                assert answered["state"] == "completed"
                sent = (await sending).structured_content
            finally:
                sending.cancel()
            record = await stored(app, sent["task_id"])
    assert message["text"] == "ping"
    assert (sent["state"], sent["message"]) == ("completed", "pong")
    assert record.state == TaskState.COMPLETED


async def test_two_senders_under_one_name_do_not_cancel_each_other(engine) -> None:
    """Two sends under one name (``tester``), as two clients that share it: each
    is a task of its own, and both stay open (MAIL-33)."""
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        helper = await opened(app, HELPER)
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
                taken += await take(app, helper)
    assert first != second
    assert (old.state, new.state) == (TaskState.SUBMITTED, TaskState.SUBMITTED)
    assert [m["text"] for m in taken] == ["one", "two"]


async def test_a_name_answers_each_message_by_its_task_id(engine) -> None:
    """Two messages wait in a name's inbox; it answers each by the ``task_id`` its
    mail names, over MCP as a model would, and each sender's task gets its own."""
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        helper = await opened(app, HELPER)
        named = {"Hotline-Agent": "helper"}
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
                taken += await take(app, helper)
            async with served.mcp(named, mode="legacy") as answering:
                for message in reversed(taken):
                    done = await answering.call_tool(
                        "send_message",
                        {
                            "to": message["from"],
                            "task_id": message["task_id"],
                            "message": f"re {message['text']}",
                        },
                    )
                    assert done.structured_content["task_id"] == message["task_id"]
            records = [await stored(app, task_id) for task_id in asked]
            mailed = await outcomes(app, CALLER_ID)
    assert [(r.state, r.messages[-1].parts[0].text) for r in records] == [
        (TaskState.COMPLETED, "re one"),
        (TaskState.COMPLETED, "re two"),
    ]
    # MAIL-34: each send returned ``submitted``, so each end nobody returned reaches
    # the sender's outcome list, once, in the order they ended.
    assert mailed == [
        (asked[1], TaskState.COMPLETED),
        (asked[0], TaskState.COMPLETED),
    ]


async def test_an_outcome_is_never_answered(engine) -> None:
    """MAIL-34: an outcome is an end. A send to its task is refused as one to an
    ended task, and the outcome stays listed."""
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        await opened(app, DOCS)
        async with asyncio.timeout(ENDS):
            sent = {"to": "docs", "message": "ping", "wait_seconds": 0}
            out = (await c.call_tool("send_message", sent)).structured_content
            task_id, context_id = out["task_id"], out["context_id"]
            await answer(served, "docs", CALLER, "pong", task_id)
            thanks = {"to": "docs", "task_id": task_id, "message": "thanks"}
            with pytest.raises(ToolError) as refused:
                await c.call_tool("send_message", thanks)
            rows = await mail_rows(c)
    assert str(refused.value) == (
        f"Task '{task_id}' is completed and takes no input. Send your message now "
        f"with context_id='{context_id}' and without task_id: it becomes a task of "
        "its own in this conversation."
    )
    assert [row["uri"] for row in rows] == [f"a2a://inbox/{task_id}"]


async def test_an_answer_by_task_id_over_an_mcp_task_returns_the_completed_task(
    engine,
) -> None:
    """Path A: the answer runs as an MCP task, and its result is the task it
    completed."""
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        helper = await opened(app, HELPER)
        named = {"Hotline-Agent": "helper"}
        async with asyncio.timeout(ENDS):
            for text in ("one", "two"):
                await c.call_tool(
                    "send_message", {"to": "helper", "message": text, "wait_seconds": 0}
                )
            taken: list[dict[str, Any]] = []
            while len(taken) < 2:
                taken += await take(app, helper)
            first = taken[0]
            async with served.mcp(named) as answering:
                task = await call_tool_task(
                    answering,
                    "send_message",
                    {"to": first["from"], "task_id": first["task_id"], "message": "ok"},
                )
                done = (await task.result()).structured_content
            record = await stored(app, first["task_id"])
            other = await stored(app, taken[1]["task_id"])
            mailed = await outcomes(app, CALLER_ID)
            answerers = await outcomes(app, helper)
    assert (done["task_id"], done["state"]) == (first["task_id"], "completed")
    assert done["status_message"] == (
        f"This answered task '{first['task_id']}' from '{first['from']}'; it is "
        "completed with your message."
    )
    assert (done["message"], done["artifacts"]) == (None, [])
    assert agent_text(record) == "ok"
    assert record.state == TaskState.COMPLETED
    assert other.state == TaskState.WORKING
    # Review Focus 2: the answering call returned the asker's task and recorded
    # nothing on it: its end is the asker's to read, as its ``submitted`` call left
    # it. Mail runs no turn, so its turn is 0.
    assert record.told == "completed:0"
    assert mailed == [(first["task_id"], TaskState.COMPLETED)]
    assert answerers == []


async def still_waits(task: ToolTask) -> None:
    """The MCP task is still working long after the wait that bounded it before
    (MCP-12). A real-time contract: ``max_wait`` is 0.2 s, so 0.5 s is past it, and
    a hold that ended there would read ``completed`` (or ``failed``)."""
    await asyncio.sleep(0.5)
    assert (await task.status()).status == "working"


async def sent_to_docs(app: QuickMCP, client: Any) -> tuple[ToolTask, str]:
    """``tester``'s send to ``docs`` (opened) as an MCP task with no wait, and the
    Hotline task it made."""
    await opened(app, DOCS)
    hub = await app.resolve(Hub)
    sent = {"to": "docs", "message": "ping", "wait_seconds": 0}
    task = await call_tool_task(client, "send_message", sent)
    found: list[str] = []

    async def made() -> bool:
        page = await hub.list_tasks(DEFAULT_TENANT, CALLER_ID, TaskQuery(agent=DOCS))
        found[:] = [t.task_id for t in page.tasks]
        return bool(found)

    await until(made, timeout=ENDS)
    return task, found[0]


async def test_a_held_send_gets_its_answer_after_the_old_bound(
    engine, monkeypatch
) -> None:
    """MCP-12: an MCP task's wait on mail has no deadline, ``wait_seconds`` 0 and
    ``max_wait`` 0.2 s notwithstanding. The epic's ten minutes (R18): the answer comes
    600 s on ``records.clock`` after the send, past many of the hold's wake-ups, and
    reaches the chat that asked, as its result and never as mail."""
    monkeypatch.setattr(hub_module, "HOLD_EVERY", 0.05)
    now = renewing_fast(monkeypatch)
    app = build(engine, {"answer_timeout": 30}, default_wait=0.1, max_wait=0.2)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task, task_id = await sent_to_docs(app, client)
            await still_waits(task)
            [message] = await take(app, DOCS)
            later = now + timedelta(minutes=10)
            monkeypatch.setattr(records_module, "clock", lambda: later)
            # The real-time contract: the hold wakes every HOLD_EVERY on the real
            # clock, so 0.5 s is ten wake-ups, each a fresh look at the task.
            await asyncio.sleep(0.5)
            async with served.mcp({"Hotline-Agent": "default/docs"}) as docs:
                await docs.call_tool(
                    "send_message",
                    {"to": message["from"], "task_id": task_id, "message": "pong"},
                )
            out = (await task.result()).structured_content
            record = await stored(app, task_id)
            mailed = await outcomes(app, CALLER_ID)
            listed = [r for r in await mail_rows(client) if task_id in r["uri"]]
    assert (out["task_id"], out["state"], out["message"]) == (
        task_id,
        "completed",
        "pong",
    )
    # MAIL-34: the held call returned the answer (mail's turn is 0), so nothing is
    # mailed.
    assert (record.told, mailed, listed) == ("completed:0", [], [])


async def test_cancelling_a_held_send_cancels_its_task(engine) -> None:
    app = build(engine, {"answer_timeout": 30}, default_wait=0.1, max_wait=0.2)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task, task_id = await sent_to_docs(app, client)
            await still_waits(task)
            await task.cancel()

            async def cancelled() -> bool:
                return (await stored(app, task_id)).state == TaskState.CANCELLED

            await until(cancelled, timeout=ENDS)
            box = box_name(DEFAULT_TENANT, DOCS)
            held = await (await app.resolve(Inbox)).take(
                box, reader="the-test", count=10
            )
    assert len(held) == 1
