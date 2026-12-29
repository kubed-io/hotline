"""How often a tasks client is told to poll a path A send (MCP-44): the interval a
``tasks/get`` answers with, by what the send waits on and for how long."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastmcp_tasks.client import ToolTask, call_tool_task
from kubed.mcp import QuickMCP

from kubed.hotline.domain import DEFAULT_TENANT, TaskQuery, TaskRecord, TaskState
from kubed.hotline.hub import Hub, Inboxes, Mail, TaskRecords
from kubed.hotline.main import create_app
from kubed.hotline.mcp import polls
from tests.fakes import CALLER_ID, until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving

pytestmark = pytest.mark.unit

HELPER = "default/helper"


@pytest.fixture
def later(monkeypatch):
    """Moves the clock a poll's age is read by ``seconds`` ahead."""

    def move(seconds: float) -> None:
        ahead = timedelta(seconds=seconds)
        monkeypatch.setattr(polls, "_now", lambda: datetime.now(UTC) + ahead)

    return move


async def mailed(app: QuickMCP, client: Any) -> ToolTask:
    """A path A send to ``helper``'s inbox, once its message is in."""
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, HELPER)
    mail = await app.resolve(Mail)
    task = await call_tool_task(
        client, "send_message", {"to": "helper", "message": "ping"}
    )

    async def posted() -> bool:
        return await mail.waiting(DEFAULT_TENANT, HELPER) > 0

    await until(posted, timeout=ENDS)
    return task


async def told(task: ToolTask) -> float:
    """The seconds a poll of ``task``, still working, is told to wait."""
    status = await task.status()
    assert status.status == "working"
    return status.poll_interval_ms / 1000


async def reaches(task: ToolTask, seconds: float) -> None:
    async def reached() -> bool:
        return await told(task) == seconds

    await until(reached, timeout=ENDS)


async def test_a_send_that_waits_for_mail_is_polled_less_the_longer_it_waits(
    engine, later
) -> None:
    app = create_app(config(engine))
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await mailed(app, client)
            first = await told(task)
            later(3600)
            await reaches(task, 30)
            later(10)
            soon = await told(task)
            later(60)
            minute = await told(task)
            await task.cancel()
    assert first == 1
    assert 2.5 <= soon < 5
    assert 15 <= minute < 17.5


async def test_a_configured_agents_reply_is_polled_for_every_poll_interval(
    engine, later
) -> None:
    """Its turn, and one behind it in the conversation's queue, however long."""
    app, mock = create_app(config(engine)), OpenAIMock()
    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            head = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "gated"}
            )
            await until(lambda: mock.waiting == 1, timeout=ENDS)
            hub = await app.resolve(Hub)
            context_id = (await _only(hub)).context_id
            behind = await call_tool_task(
                client,
                "send_message",
                {"to": "assistant", "message": "next", "context_id": context_id},
            )
            await asyncio.sleep(0.1)
            later(3600)
            intervals = [await told(head), await told(behind)]
            mock.gate.set()
            await behind.result()
    assert intervals == [1, 1]


async def _only(hub: Hub) -> TaskRecord:
    """The caller's one task."""
    page = await hub.list_tasks(DEFAULT_TENANT, CALLER_ID, TaskQuery(agent="assistant"))
    [record] = page.tasks
    return record


@pytest.mark.parametrize(
    ("base", "waited", "seconds"),
    [
        (1.0, 0, 1.0),
        (1.0, 4, 1.0),
        (1.0, 10, 2.5),
        (1.0, 60, 15.0),
        (1.0, 7200, 30.0),
        (1.0, -5, 1.0),
        (5.0, 10, 5.0),
        (5.0, 60, 15.0),
        (60.0, 7200, 60.0),
    ],
)
async def test_a_mail_waits_interval_starts_at_poll_interval(
    engine, base, waited, seconds
) -> None:
    app = create_app(config(engine, poll_interval=base))
    async with serving(app, OpenAIMock()):
        hub = await app.resolve(Hub)
        await (await app.resolve(TaskRecords)).mail_wait(DEFAULT_TENANT, "task-1")
        assert await hub.poll_after(DEFAULT_TENANT, "task-1", waited) == seconds
        assert await hub.poll_after(DEFAULT_TENANT, "task-2", waited) == base
        assert await hub.poll_after("other", "task-1", waited) == base


async def test_a_failed_interval_never_fails_the_poll(
    engine, later, monkeypatch, caplog
) -> None:
    """The answer goes out as FastMCP wrote it, with one warning by type."""

    async def poll_after(*_: Any) -> float:
        raise ConnectionError("store.example.com")

    app = create_app(config(engine))
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await mailed(app, client)
            later(3600)
            monkeypatch.setattr(Hub, "poll_after", poll_after)
            interval = await told(task)
            await task.cancel()
    assert interval == 1
    assert "(ConnectionError)" in caplog.text
    assert "store.example.com" not in caplog.text


async def test_a_wait_that_isnt_noted_still_waits(engine, monkeypatch, caplog) -> None:
    async def mail_wait(*_: Any) -> None:
        raise ConnectionError("store.example.com")

    monkeypatch.setattr(TaskRecords, "mail_wait", mail_wait)
    app = create_app(config(engine))
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await mailed(app, client)
            await until(lambda: "(ConnectionError)" in caplog.text, timeout=ENDS)
            interval = await told(task)
            mail = await app.resolve(Mail)
            message, _ = await mail.next(DEFAULT_TENANT, HELPER)
            hub = await app.resolve(Hub)
            await hub.cancel(DEFAULT_TENANT, CALLER_ID, message.task_id)
            out = (await task.result()).structured_content
    assert interval == 1
    assert out["state"] == TaskState.CANCELLED
    assert "store.example.com" not in caplog.text
