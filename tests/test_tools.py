"""The MCP tools: the view (MCP-11, DOM-10), ``send_message`` on both paths (MCP-12
to MCP-17) and ``get_task`` (MCP-18).

Path B runs a turn on a ``FakeDocket`` wired to the hub. Path A runs under the
in-process client (Task 1's findings), with the lifespan and a real Docket, and
``Turns.enqueue`` patched to fail the test: path A never enqueues (QUE-10).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from typing import Any

import pytest
from fastmcp import Client
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import ToolError
from kubed.mcp.store import StoreConflict, StoreUnavailable

from kubed.hotline.backends import TurnResult
from kubed.hotline.domain import (
    DataPart,
    Message,
    SendRequest,
    TaskQuery,
    TaskRecord,
    TaskState,
    TextPart,
    utc_now,
)
from kubed.hotline.hub import Hub, TaskRecords, Turns
from kubed.hotline.mcp.tools import STILL_WORKING
from kubed.hotline.views import TaskView
from tests.fakes import Scripted, completed, pending, until, wire

pytestmark = pytest.mark.unit

ANONYMOUS = "anonymous"  # every in-process call's caller
ENDS = 5.0


def record(**overrides: Any) -> TaskRecord:
    now = utc_now()
    fields: dict[str, Any] = {
        "task_id": "tsk_1",
        "context_id": "ctx_1",
        "agent": "default/assistant",
        "caller": "alice",
        "state": TaskState.COMPLETED,
        "turn": 1,
        "messages": [],
        "backend_state": {"response_id": "r1", "secret": "s3cr3t"},
        "created_at": now,
        "updated_at": now,
    }
    return TaskRecord(**{**fields, **overrides})


def message(role: str, *parts: Any) -> Message:
    return Message(
        message_id=f"msg_{role}_{len(parts)}",
        role=role,  # type: ignore[arg-type]
        parts=list(parts),
        created_at=utc_now(),
    )


# The view.


def test_the_view_reply_is_the_latest_agent_text() -> None:
    """DOM-10: the latest agent message's text parts, joined; None without one."""
    answered = record(
        messages=[
            message("user", TextPart(text="hello")),
            message("agent", TextPart(text="old")),
            message("user", TextPart(text="again")),
            message(
                "agent",
                TextPart(text="hi "),
                DataPart(data={"x": 1}),
                TextPart(text="back"),
            ),
        ]
    )
    view = TaskView.of(answered)
    assert view.reply == "hi back"
    assert view.agent == "assistant", "a default-namespace agent shows its bare name"
    assert (
        TaskView.of(record(messages=[message("user", TextPart(text="hi"))])).reply
        is None
    )
    assert "backend_state" not in TaskView.model_fields
    assert "s3cr3t" not in view.model_dump_json()


def test_the_view_shows_a_namespaced_agent_as_its_address() -> None:
    assert TaskView.of(record(agent="ops/assistant")).agent == "ops/assistant"


def test_the_view_tells_how_to_answer() -> None:
    waiting = record(
        state=TaskState.INPUT_REQUIRED,
        pending_inputs=pending("in_1"),
        status_message="the backend's own text",
    )
    assert TaskView.of(waiting).status_message == (
        "Waiting for approval: call send_message(to='assistant', task_id='tsk_1', "
        "decision='approve'|'reject')."
    )
    assert TaskView.of(waiting, via="reviewer").status_message == (
        "Waiting for approval: call reviewer(task_id='tsk_1', "
        "decision='approve'|'reject')."
    )
    assert [p.input_id for p in TaskView.of(waiting).pending_inputs] == ["in_1"]


def test_the_view_keeps_any_other_status_message() -> None:
    failed = record(state=TaskState.FAILED, status_message="send again")
    assert TaskView.of(failed).status_message == "send again"


# send_message, path B: a plain call.


async def test_send_message_path_b_returns_the_reply(mcp_hub, scripted, docket) -> None:
    app, hub = mcp_hub
    wire(docket, hub)
    scripted.results = [completed("hi back")]
    result = await app.server.call_tool(
        "send_message", {"to": "assistant", "message": "hi"}
    )
    out = result.structured_content
    assert out["reply"] == "hi back"
    assert out["state"] == "completed"
    assert out["agent"] == "assistant"
    assert out["status_message"] is None
    assert "backend_state" not in out
    assert scripted.sent == ["hi"]
    assert [key for key, _ in docket.added] == [f"turn:{out['task_id']}:1"]


async def test_send_message_path_b_still_working(mcp_hub, scripted, docket) -> None:
    app, hub = mcp_hub
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]
    result = await app.server.call_tool(
        "send_message",
        {"to": "assistant", "message": "hi", "wait_seconds": 0.05},
    )
    out = result.structured_content
    # The turn may not be claimed yet on a slow machine: either way it isn't done.
    assert out["state"] in ("submitted", "working")
    assert out["status_message"] == STILL_WORKING.format(task_id=out["task_id"])
    assert out["status_message"] == (
        f"Still working; call get_task(task_id='{out['task_id']}') to poll for "
        "completion."
    )
    scripted.gate.set()
    await asyncio.gather(*docket.tasks.values())


async def test_send_message_path_b_input_required(mcp_hub, scripted, docket) -> None:
    """MCP-15: ``input_required`` ends the call, with its pending inputs."""
    app, hub = mcp_hub
    wire(docket, hub)
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1"))
    ]
    result = await app.server.call_tool(
        "send_message", {"to": "assistant", "message": "deploy"}
    )
    out = result.structured_content
    assert out["state"] == "input_required"
    assert [p["input_id"] for p in out["pending_inputs"]] == ["in_1"]
    assert out["status_message"].startswith("Waiting for approval: call send_message(")


async def test_a_refusal_is_a_tool_error_with_its_text(mcp_hub) -> None:
    app, _ = mcp_hub
    with pytest.raises(ToolError) as refused:
        await app.server.call_tool("send_message", {"to": "nobody", "message": "hi"})
    assert str(refused.value) == (
        "Unknown agent 'nobody'. Available agents: assistant. "
        "Call list_agents to inspect."
    )
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__


async def test_a_busy_store_is_a_tool_error_naming_no_value(
    mcp_hub, records, monkeypatch, caplog
) -> None:
    """MCP-22: a ``StoreConflict`` that outlasts the retries is a fixed text, and
    nothing it carries is logged."""
    app, _ = mcp_hub

    async def conflict(record: TaskRecord) -> TaskRecord:
        raise StoreConflict("hotline:task:tsk_secretkey")

    monkeypatch.setattr(records, "create", conflict)
    with caplog.at_level(logging.DEBUG), pytest.raises(ToolError) as refused:
        await app.server.call_tool("send_message", {"to": "assistant", "message": "hi"})
    assert str(refused.value) == "Hotline's store is busy; send again."
    assert refused.value.__cause__ is None
    assert "tsk_secretkey" not in caplog.text


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (
            StoreUnavailable("the store at store.example.com:6379 can't be reached"),
            "Hotline's store can't be reached; send again.",
        ),
        (
            ConnectionError("Error connecting to queue.example.com:6379."),
            "Hotline couldn't take the call (ConnectionError); send again.",
        ),
    ],
)
async def test_a_turn_that_cant_be_queued_is_a_tool_error_naming_no_value(
    mcp_hub, docket, monkeypatch, error, text
) -> None:
    """Important 2: Docket's or the store's own text names a host; the caller reads a
    fixed text."""
    app, _ = mcp_hub

    def add(function: Any, *, key: str) -> Any:
        async def call(*args: Any) -> None:
            raise error

        return call

    monkeypatch.setattr(docket, "add", add)
    with pytest.raises(ToolError) as refused:
        await app.server.call_tool("send_message", {"to": "assistant", "message": "hi"})
    assert str(refused.value) == text
    assert "example.com" not in str(refused.value)


async def test_a_raising_backend_is_a_failed_task_not_a_tool_error(
    mcp_hub, scripted, docket
) -> None:
    """MCP-22: a backend's failure is the task's, returned."""
    app, hub = mcp_hub
    wire(docket, hub)
    scripted.raises = RuntimeError("token=sk-secret")
    result = await app.server.call_tool(
        "send_message", {"to": "assistant", "message": "hi"}
    )
    out = result.structured_content
    assert out["state"] == "failed"
    assert out["status_message"] == "the agent's backend failed (RuntimeError)"


async def test_send_message_declares_optional_task_support(state) -> None:
    app = state(poll_interval=2.5)
    tool = await app.get_tool("send_message")
    assert tool.task_config.mode == "optional"
    assert tool.task_config.poll_interval == timedelta(seconds=2.5)
    for name in ("list_agents", "get_task"):
        assert (await app.get_tool(name)).task_config.mode == "forbidden"


# send_message, path A: an MCP task.


@pytest.fixture
def served(app, scripted: Scripted, monkeypatch):
    """The app served by the in-process client, a real Docket under it, with
    ``scripted`` for the backend. ``enqueued`` is every turn queued: none, on path A."""
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    enqueued: list[tuple[str, int]] = []

    async def enqueue(self: Turns, task_id: str, number: int) -> str:
        enqueued.append((task_id, number))
        raise AssertionError("path A never enqueues (QUE-10)")

    monkeypatch.setattr(Turns, "enqueue", enqueue)
    return app, enqueued


async def only_task(app) -> TaskRecord:
    hub = await app.resolve(Hub)
    page = await hub.list_tasks(ANONYMOUS, TaskQuery(agent="assistant"))
    assert len(page.tasks) == 1
    return page.tasks[0]


async def test_send_message_path_a_returns_a_task_and_its_result(
    served, scripted
) -> None:
    app, enqueued = served
    scripted.results = [completed("hi back")]
    async with Client(app.server) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "hi"}
        )
        result = await asyncio.wait_for(task.result(), ENDS)
        stored = await only_task(app)
    assert task.task_id
    out = result.structured_content
    assert out["reply"] == "hi back"
    assert out["state"] == "completed"
    assert out["task_id"] == stored.task_id
    assert out["status_message"] is None
    assert scripted.sent == ["hi"]
    assert enqueued == []
    assert stored.runner_key is None
    assert stored.state == TaskState.COMPLETED


class Streaming(Scripted):
    """``Scripted`` that reports the agent's partial text before its gate."""

    def __init__(self) -> None:
        super().__init__([completed("all done")], gate=asyncio.Event())
        self.reported = asyncio.Event()

    async def send(
        self, agent: Any, task: Any, text: str, *, progress: Any = None
    ) -> TurnResult:
        self.sent.append(text)
        assert progress is not None
        await progress("a partial reply")
        self.reported.set()
        return await self._next()


class Beats:
    """Stands for an MCP task's ``Context``: records each progress report's text."""

    is_background_task = True

    def __init__(self) -> None:
        self.texts: list[str | None] = []

    async def report_progress(
        self, progress: float, total: float | None = None, message: str | None = None
    ) -> None:
        self.texts.append(message)


async def test_path_a_backend_steps_never_beat(hub, scripted, monkeypatch) -> None:
    """Important 1: a streaming backend's 200 steps add no progress report to the
    MCP task's: only the heartbeat's own, on entry, with MCP-14's text."""
    from kubed.hotline.caller import Caller
    from kubed.hotline.mcp.tools import deliver

    scripted.results = [completed("done")]

    async def send(agent: Any, task: Any, text: str, *, progress: Any = None) -> Any:
        scripted.sent.append(text)
        for i in range(200):
            await progress(f"a partial reply {i}")
        return await scripted._next()

    monkeypatch.setattr(scripted, "send", send)
    ctx = Beats()
    view = await deliver(
        hub,
        Caller(agent="alice"),
        ctx,  # type: ignore[arg-type]
        SendRequest(to="assistant", message="hi"),
        wait_seconds=None,
        via="send_message",
    )
    assert view.reply == "done"
    assert ctx.texts == [f"assistant ({view.task_id}) working..."]


async def test_path_a_progress_shows_only_mcp_14s_text(served) -> None:
    """A backend's progress report puts the agent's partial reply in the record,
    never in the MCP task's status, which keeps MCP-14's text."""
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app, enqueued = served
    streaming = Streaming()
    app.override(OpenAIResponsesBackend, streaming)
    async with Client(app.server) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "hi"}
        )
        await asyncio.wait_for(streaming.reported.wait(), ENDS)
        stored = await only_task(app)
        status = await task.status()
        streaming.gate.set()
        out = (await asyncio.wait_for(task.result(), ENDS)).structured_content
    assert status.status_message == f"assistant ({stored.task_id}) working..."
    assert stored.status_message == "a partial reply", (
        "the partial reply is the record's"
    )
    assert out["reply"] == "all done"
    assert enqueued == []


async def test_path_a_input_required_ends_the_leg(served, scripted) -> None:
    """MCP-15: the task's result is the ``input_required`` view."""
    app, enqueued = served
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1"))
    ]
    async with Client(app.server) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "deploy"}
        )
        result = await asyncio.wait_for(task.result(), ENDS)
    out = result.structured_content
    assert out["state"] == "input_required"
    assert [p["input_id"] for p in out["pending_inputs"]] == ["in_1"]
    assert out["status_message"] == (
        f"Waiting for approval: call send_message(to='assistant', "
        f"task_id='{out['task_id']}', decision='approve'|'reject')."
    )
    assert enqueued == []


async def test_path_a_answers_an_approval_inline(served, scripted) -> None:
    """The answer is a second path A call: accepted on the task, run inline."""
    app, enqueued = served
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1")),
        completed("deployed"),
    ]
    async with Client(app.server) as client:
        first = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "deploy"}
        )
        asked = (await asyncio.wait_for(first.result(), ENDS)).structured_content
        second = await call_tool_task(
            client,
            "send_message",
            {
                "to": "assistant",
                "task_id": asked["task_id"],
                "decision": "approve",
            },
        )
        out = (await asyncio.wait_for(second.result(), ENDS)).structured_content
    assert out["task_id"] == asked["task_id"]
    assert (out["state"], out["reply"]) == ("completed", "deployed")
    assert scripted.answered == [("in_1", True, None)]
    assert enqueued == []


async def test_tasks_cancel_cancels_a_path_a_turn(served, scripted) -> None:
    """MCP-17: ``tasks/cancel`` cancels the execution, and its cleanup marks the task
    cancelled and tells the backend."""
    app, enqueued = served
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]
    records = await app.resolve(TaskRecords)
    async with Client(app.server) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "hi"}
        )
        await until(lambda: scripted.sent, timeout=ENDS)
        stored = await only_task(app)
        await task.cancel()

        async def cancelled() -> bool:
            now = await records.get(stored.task_id)
            return now is not None and now.state == TaskState.CANCELLED

        await until(cancelled, timeout=ENDS)
        await until(lambda: scripted.cancelled, timeout=ENDS)
        after = await records.get(stored.task_id)
    assert after is not None
    assert after.runner_key is None
    assert scripted.cancelled == [stored.task_id]
    assert enqueued == []


async def test_path_a_waits_on_a_turn_another_runner_holds(
    served, scripted, monkeypatch
) -> None:
    """A redelivered call whose task another runner holds waits for it, with no
    foreground cap, and never sends."""
    app, enqueued = served
    hub = await app.resolve(Hub)
    records = await app.resolve(TaskRecords)
    accepted = await hub.accept(
        ANONYMOUS, SendRequest(to="assistant", message="hi"), task_id="tsk_" + "a" * 32
    )
    task_id = accepted.record.task_id
    await records.update(
        task_id,
        lambda old: old.model_copy(
            update={"state": TaskState.WORKING, "turn": 1, "runner_key": "elsewhere"}
        ),
    )

    def finish(old: TaskRecord) -> TaskRecord:
        return old.model_copy(
            update={
                "state": TaskState.COMPLETED,
                "runner_key": None,
                "messages": [*old.messages, completed("later").message],
            }
        )

    from kubed.hotline.mcp import tools

    # The id the carry minted for the request another runner already holds.
    monkeypatch.setattr(tools, "carried_task", lambda: task_id)
    waiting = asyncio.Event()
    real_wait = Hub.wait

    async def wait(self: Hub, *args: Any, **kwargs: Any) -> TaskRecord:
        waiting.set()
        return await real_wait(self, *args, **kwargs)

    monkeypatch.setattr(Hub, "wait", wait)
    async with Client(app.server) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "hi"}
        )
        await asyncio.wait_for(waiting.wait(), ENDS)
        await records.update(task_id, finish)
        out = (await asyncio.wait_for(task.result(), ENDS)).structured_content
    assert waiting.is_set(), "it waited on the other runner"
    assert (out["task_id"], out["state"], out["reply"]) == (
        task_id,
        "completed",
        "later",
    )
    assert scripted.sent == []
    assert enqueued == []


async def test_path_a_runs_as_the_carried_caller(served, scripted) -> None:
    """MCP-16: over HTTP the worker's caller is the one the carry snapshotted, and the
    task is created under the carried id."""
    import httpx2
    from fastmcp.client.transports import StreamableHttpTransport

    app, enqueued = served
    scripted.results = [completed("hi alice")]
    asgi = app.server.http_app()

    def factory(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=asgi), **options)

    transport = StreamableHttpTransport(
        "http://test/mcp",
        headers={"Hotline-Agent": "alice", "Hotline-Carried-Agent": "mallory"},
        httpx_client_factory=factory,
    )
    async with asgi.router.lifespan_context(asgi), Client(transport) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "hi"}
        )
        out = (await asyncio.wait_for(task.result(), ENDS)).structured_content
        hub = await app.resolve(Hub)
        mine = await hub.get("alice", out["task_id"])
    assert out["reply"] == "hi alice"
    assert mine.caller == "alice"
    assert mine.messages[0].message_id == "msg_" + out["task_id"].removeprefix("tsk_")
    assert enqueued == []


# get_task.


async def test_get_task_reads_a_task(mcp_hub) -> None:
    app, hub = mcp_hub
    accepted = await hub.accept(ANONYMOUS, SendRequest(to="assistant", message="hi"))
    result = await app.server.call_tool(
        "get_task", {"task_id": accepted.record.task_id}
    )
    out = result.structured_content
    assert (out["task_id"], out["state"]) == (accepted.record.task_id, "submitted")


async def test_get_task_refuses_another_callers_task(mcp_hub) -> None:
    app, hub = mcp_hub
    accepted = await hub.accept("alice", SendRequest(to="assistant", message="hi"))
    task_id = accepted.record.task_id
    with pytest.raises(ToolError, match=rf"^Task '{task_id}' not found\.$"):
        await app.server.call_tool("get_task", {"task_id": task_id})


async def test_get_task_waits_after_the_version_it_read(mcp_hub, records) -> None:
    """MCP-18: it returns on the first write after its read, well before the wait."""
    app, hub = mcp_hub
    accepted = await hub.accept(ANONYMOUS, SendRequest(to="assistant", message="hi"))
    task_id = accepted.record.task_id
    working = await records.update(
        task_id,
        lambda old: old.model_copy(update={"state": TaskState.WORKING, "turn": 1}),
    )
    assert working is not None

    async def write_later() -> None:
        await asyncio.sleep(0.1)
        await records.update(
            task_id,
            lambda old: old.model_copy(update={"status_message": "halfway"}),
        )

    writer = asyncio.ensure_future(write_later())
    started = time.monotonic()
    result = await app.server.call_tool(
        "get_task", {"task_id": task_id, "wait_seconds": 1}
    )
    elapsed = time.monotonic() - started
    await writer
    out = result.structured_content
    assert (out["state"], out["status_message"]) == ("working", "halfway")
    assert elapsed < 1


async def test_get_task_without_a_wait_returns_at_once(mcp_hub, records) -> None:
    app, hub = mcp_hub
    accepted = await hub.accept(ANONYMOUS, SendRequest(to="assistant", message="hi"))
    started = time.monotonic()
    await app.server.call_tool("get_task", {"task_id": accepted.record.task_id})
    assert time.monotonic() - started < 0.5


async def test_get_task_cancel(mcp_hub, scripted) -> None:
    app, hub = mcp_hub
    accepted = await hub.accept(ANONYMOUS, SendRequest(to="assistant", message="hi"))
    task_id = accepted.record.task_id
    result = await app.server.call_tool(
        "get_task", {"task_id": task_id, "cancel": True}
    )
    out = result.structured_content
    assert (out["state"], out["status_message"]) == (
        "cancelled",
        "cancelled by the caller",
    )
    assert scripted.cancelled == [task_id]
    with pytest.raises(ToolError, match=rf"^Task '{task_id}' is already cancelled\.$"):
        await app.server.call_tool("get_task", {"task_id": task_id, "cancel": True})


@pytest.fixture
async def mcp_hub(app, hub: Hub) -> tuple[Any, Hub]:
    """The app whose tools are called, and its hub (``hub``'s fakes installed)."""
    return app, hub
