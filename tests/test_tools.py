"""The MCP tools: the view (MCP-11, DOM-10), ``send_message`` on both paths (MCP-12
to MCP-17) and a cancel, a ``send_message`` decision (MCP-8).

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
from kubed.mcp.bus import Bus
from kubed.mcp.store import StoreConflict, StoreUnavailable

from kubed.hotline.backends import TurnResult
from kubed.hotline.domain import (
    DEFAULT_TENANT,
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
from tests.conftest import UNKEYABLE
from tests.fakes import Scripted, closed, completed, pending, until, wire

pytestmark = pytest.mark.unit

ANONYMOUS = "default/anonymous"  # every in-process call's caller
ENDS = 5.0


def record(**overrides: Any) -> TaskRecord:
    now = utc_now()
    fields: dict[str, Any] = {
        "tenant": DEFAULT_TENANT,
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


def test_the_view_message_is_the_latest_agent_text() -> None:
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
    assert view.message == "hi back"
    assert view.agent == "assistant", "a default-namespace agent shows its bare name"
    assert (
        TaskView.of(record(messages=[message("user", TextPart(text="hi"))])).message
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


async def test_send_message_path_b_returns_the_message(
    mcp_hub, scripted, docket
) -> None:
    app, hub = mcp_hub
    wire(docket, hub)
    scripted.results = [completed("hi back")]
    result = await app.server.call_tool(
        "send_message", {"to": "assistant", "message": "hi"}
    )
    out = result.structured_content
    assert out["message"] == "hi back"
    assert out["state"] == "completed"
    assert out["agent"] == "assistant"
    assert out["status_message"] is None
    assert "backend_state" not in out
    assert scripted.sent == ["hi"]
    assert [key for key, _ in docket.added] == [f"t:default:turn:{out['task_id']}:1"]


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
    assert str(refused.value) == "Hotline's store is busy; try again."
    assert refused.value.__cause__ is None
    assert "tsk_secretkey" not in caplog.text


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (
            StoreUnavailable("the store at store.example.com:6379 can't be reached"),
            "Hotline's store can't be reached; poll get_task(task_id='{id}').",
        ),
        (
            ConnectionError("Error connecting to queue.example.com:6379."),
            "Hotline couldn't finish the call (ConnectionError); "
            "poll get_task(task_id='{id}').",
        ),
    ],
)
async def test_a_turn_that_cant_be_queued_is_a_tool_error_naming_no_value(
    mcp_hub, docket, monkeypatch, error, text
) -> None:
    """Important 2: Docket's or the store's own text names a host; the caller reads a
    fixed text. The task exists by then (failed, unqueued), so the text names it."""
    app, _ = mcp_hub

    def add(function: Any, *, key: str) -> Any:
        async def call(*args: Any) -> None:
            raise error

        return call

    monkeypatch.setattr(docket, "add", add)
    with pytest.raises(ToolError) as refused:
        await app.server.call_tool("send_message", {"to": "assistant", "message": "hi"})
    stored = await only_task(app)
    assert str(refused.value) == text.format(id=stored.task_id)
    assert "example.com" not in str(refused.value)
    assert "send again" not in str(refused.value)


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (
            StoreConflict("hotline:task:tsk_secretkey"),
            "Hotline's store is busy; poll get_task(task_id='{id}').",
        ),
        (
            StoreUnavailable("the store at store.example.com:6379 can't be reached"),
            "Hotline's store can't be reached; poll get_task(task_id='{id}').",
        ),
        (
            RuntimeError("store.example.com went away"),
            "Hotline couldn't finish the call (RuntimeError); "
            "poll get_task(task_id='{id}').",
        ),
    ],
)
async def test_a_store_error_after_the_start_names_the_task_to_poll(
    mcp_hub, records, monkeypatch, caplog, error, text
) -> None:
    """#35 1: once the task exists and its turn is queued, a failure while waiting
    names the task to poll, never "send again", which would start a second one."""
    app, _ = mcp_hub

    async def wait(tenant: str, task_id: str, *, after: int, timeout: float) -> Any:
        raise error

    monkeypatch.setattr(records, "wait", wait)
    with caplog.at_level(logging.DEBUG), pytest.raises(ToolError) as refused:
        await app.server.call_tool("send_message", {"to": "assistant", "message": "hi"})
    stored = await only_task(app)
    assert stored.state == TaskState.SUBMITTED, "the turn is queued, still to run"
    assert str(refused.value) == text.format(id=stored.task_id)
    assert "send again" not in str(refused.value)
    assert "example.com" not in str(refused.value)
    assert "tsk_secretkey" not in caplog.text
    assert refused.value.__cause__ is None


async def test_a_store_error_after_a_path_a_accept_names_the_task_to_poll(
    hub, records, monkeypatch
) -> None:
    """#35 1, path A: the claim's write fails after ``accept`` created the task."""
    from kubed.hotline.caller import Caller
    from kubed.hotline.mcp.tools import deliver

    async def update(tenant: str, task_id: str, change: Any) -> Any:
        raise StoreUnavailable("the store at store.example.com:6379 can't be reached")

    monkeypatch.setattr(records, "update", update)
    with pytest.raises(ToolError) as refused:
        await deliver(
            hub,
            Caller(agent="alice", tenant=DEFAULT_TENANT),
            Beats(),  # type: ignore[arg-type]
            SendRequest(to="assistant", message="hi"),
            wait_seconds=None,
            via="send_message",
        )
    page = await hub.list_tasks(
        DEFAULT_TENANT, "default/alice", TaskQuery(agent="assistant")
    )
    [stored] = page.tasks
    assert str(refused.value) == (
        f"Hotline's store can't be reached; poll get_task(task_id='{stored.task_id}')."
    )


async def test_a_store_error_before_a_task_exists_reads_try_again(
    mcp_hub, records, monkeypatch
) -> None:
    """#35 1: a cancel and list_agents never create a task; neither did a send
    refused before ``accept`` wrote one."""
    app, hub = mcp_hub
    accepted = await hub.accept(
        DEFAULT_TENANT, ANONYMOUS, SendRequest(to="assistant", message="hi")
    )

    async def get(tenant: str, task_id: str) -> Any:
        raise StoreUnavailable("the store at store.example.com:6379 can't be reached")

    monkeypatch.setattr(records, "get", get)
    with pytest.raises(ToolError) as refused:
        await app.server.call_tool(
            "send_message",
            {
                "to": "assistant",
                "task_id": accepted.record.task_id,
                "decision": "cancel",
            },
        )
    assert str(refused.value) == "Hotline's store can't be reached; try again."

    async def cards(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("Error connecting to store.example.com:6379.")

    monkeypatch.setattr(hub.directory, "cards", cards)
    with pytest.raises(ToolError) as refused:
        await app.server.call_tool("list_agents", {})
    assert str(refused.value) == (
        "Hotline couldn't take the call (ConnectionError); try again."
    )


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
    for name in ("list_agents",):
        assert (await app.get_tool(name)).task_config.mode == "forbidden"


# send_message, path A: an MCP task.


@pytest.fixture
def served(app, scripted: Scripted, monkeypatch):
    """The app served by the in-process client, a real Docket under it, with
    ``scripted`` for the backend. ``enqueued`` is every turn queued: none, on path A."""
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    enqueued: list[tuple[str, int]] = []

    async def enqueue(self: Turns, tenant: str, task_id: str, number: int) -> str:
        enqueued.append((task_id, number))
        raise AssertionError("path A never enqueues (QUE-10)")

    monkeypatch.setattr(Turns, "enqueue", enqueue)
    return app, enqueued


async def only_task(app) -> TaskRecord:
    hub = await app.resolve(Hub)
    page = await hub.list_tasks(DEFAULT_TENANT, ANONYMOUS, TaskQuery(agent="assistant"))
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
    assert out["message"] == "hi back"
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
        await progress("a partial message")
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
            await progress(f"a partial message {i}")
        return await scripted._next()

    monkeypatch.setattr(scripted, "send", send)
    ctx = Beats()
    view = await deliver(
        hub,
        Caller(agent="alice", tenant=DEFAULT_TENANT),
        ctx,  # type: ignore[arg-type]
        SendRequest(to="assistant", message="hi"),
        wait_seconds=None,
        via="send_message",
    )
    assert view.message == "done"
    assert ctx.texts == [f"assistant ({view.task_id}) working..."]


async def test_path_a_progress_shows_only_mcp_14s_text(served) -> None:
    """A backend's progress report puts the agent's partial message in the record,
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
    assert stored.status_message == "a partial message", (
        "the partial message is the record's"
    )
    assert out["message"] == "all done"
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
    assert (out["state"], out["message"]) == ("completed", "deployed")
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
            now = await records.get(DEFAULT_TENANT, stored.task_id)
            return now is not None and now.state == TaskState.CANCELLED

        await until(cancelled, timeout=ENDS)
        await until(lambda: scripted.cancelled, timeout=ENDS)
        after = await records.get(DEFAULT_TENANT, stored.task_id)
    assert after is not None
    assert after.runner_key is None
    assert after.status_message == "cancelled by the caller", "#35 3: it says why"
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
        DEFAULT_TENANT,
        ANONYMOUS,
        SendRequest(to="assistant", message="hi"),
        task_id="tsk_" + "a" * 32,
    )
    task_id = accepted.record.task_id
    await records.update(
        DEFAULT_TENANT,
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
        await records.update(DEFAULT_TENANT, task_id, finish)
        out = (await asyncio.wait_for(task.result(), ENDS)).structured_content
    assert waiting.is_set(), "it waited on the other runner"
    assert (out["task_id"], out["state"], out["message"]) == (
        task_id,
        "completed",
        "later",
    )
    assert scripted.sent == []
    assert enqueued == []


async def test_a_redelivered_turn_on_a_closed_bus_is_still_working(
    served, scripted, monkeypatch, caplog
) -> None:
    """The bus closed under path A's wait on another runner's turn (the server
    stopping): the call returns the task to poll, never spinning on the wait."""
    app, enqueued = served
    hub = await app.resolve(Hub)
    records = await app.resolve(TaskRecords)
    accepted = await hub.accept(
        DEFAULT_TENANT,
        ANONYMOUS,
        SendRequest(to="assistant", message="hi"),
        task_id="tsk_" + "b" * 32,
    )
    task_id = accepted.record.task_id
    await records.update(
        DEFAULT_TENANT,
        task_id,
        lambda old: old.model_copy(
            update={"state": TaskState.WORKING, "turn": 1, "runner_key": "elsewhere"}
        ),
    )

    from kubed.hotline.mcp import tools

    monkeypatch.setattr(tools, "carried_task", lambda: task_id)
    monkeypatch.setattr(Bus, "wait_for", closed)
    with caplog.at_level(logging.WARNING, logger="kubed.hotline.mcp.tools"):
        async with Client(app.server) as client:
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "hi"}
            )
            out = (await asyncio.wait_for(task.result(), ENDS)).structured_content
    assert (out["task_id"], out["state"], out["status_message"]) == (
        task_id,
        "working",
        STILL_WORKING.format(task_id=task_id),
    )
    warned = [
        r
        for r in caplog.records
        if r.name == "kubed.hotline.mcp.tools" and r.levelno == logging.WARNING
    ]
    assert len(warned) == 1, [r.getMessage() for r in warned]
    assert task_id in warned[0].getMessage()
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
        mine = await hub.get(DEFAULT_TENANT, "default/alice", out["task_id"])
    assert out["message"] == "hi alice"
    assert mine.caller == "default/alice"
    assert mine.messages[0].message_id == "msg_" + out["task_id"].removeprefix("tsk_")
    assert enqueued == []


# Cancel: a decision (MCP-8, a controller ruling of 2026-12-09).


async def test_cancel_is_a_decision(mcp_hub, scripted) -> None:
    app, hub = mcp_hub
    accepted = await hub.accept(
        DEFAULT_TENANT, ANONYMOUS, SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    cancel = {"to": "assistant", "task_id": task_id, "decision": "cancel"}
    result = await app.server.call_tool("send_message", cancel)
    out = result.structured_content
    assert (out["task_id"], out["state"], out["status_message"]) == (
        task_id,
        "cancelled",
        "cancelled by the caller",
    )
    assert scripted.cancelled == [task_id]
    with pytest.raises(ToolError, match=rf"^Task '{task_id}' is already cancelled\.$"):
        await app.server.call_tool("send_message", cancel)


async def test_cancel_ignores_wait_seconds(mcp_hub) -> None:
    app, hub = mcp_hub
    accepted = await hub.accept(
        DEFAULT_TENANT, ANONYMOUS, SendRequest(to="assistant", message="hi")
    )
    cancel = {
        "to": "assistant",
        "task_id": accepted.record.task_id,
        "decision": "cancel",
        "wait_seconds": 30,
    }
    started = time.monotonic()
    result = await app.server.call_tool("send_message", cancel)
    assert result.structured_content["state"] == "cancelled"
    assert time.monotonic() - started < 1


async def test_cancel_names_the_tasks_agent(mcp_hub) -> None:
    app, hub = mcp_hub
    accepted = await hub.accept(
        DEFAULT_TENANT, ANONYMOUS, SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    cancel = {"to": "reviewer", "task_id": task_id, "decision": "cancel"}
    with pytest.raises(ToolError, match=rf"^Task '{task_id}' not found\.$"):
        await app.server.call_tool("send_message", cancel)
    assert (await hub.get(DEFAULT_TENANT, ANONYMOUS, task_id)).state == "submitted"


async def test_cancel_refuses_another_callers_task(mcp_hub) -> None:
    app, hub = mcp_hub
    accepted = await hub.accept(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    cancel = {"to": "assistant", "task_id": task_id, "decision": "cancel"}
    with pytest.raises(ToolError, match=rf"^Task '{task_id}' not found\.$"):
        await app.server.call_tool("send_message", cancel)


@pytest.mark.parametrize(
    "extra", [{"message": "x"}, {"input_id": "in_1"}, {"context_id": "ctx_1"}]
)
async def test_cancel_takes_only_to_and_task_id(
    mcp_hub, scripted, extra: dict[str, Any]
) -> None:
    from kubed.hotline.mcp.tools import CANCEL_ONLY

    app, hub = mcp_hub
    accepted = await hub.accept(
        DEFAULT_TENANT, ANONYMOUS, SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    cancel = {"to": "assistant", "task_id": task_id, "decision": "cancel", **extra}
    with pytest.raises(ToolError) as refused:
        await app.server.call_tool("send_message", cancel)
    assert str(refused.value) == CANCEL_ONLY
    assert CANCEL_ONLY == (
        "decision='cancel' takes no message, input_id or context_id."
    )
    assert (await hub.get(DEFAULT_TENANT, ANONYMOUS, task_id)).state == "submitted"
    assert scripted.cancelled == []


async def test_cancel_needs_a_task_id(mcp_hub) -> None:
    from kubed.hotline.mcp.tools import CANCEL_NEEDS_TASK

    app, _ = mcp_hub
    with pytest.raises(ToolError) as refused:
        await app.server.call_tool(
            "send_message", {"to": "assistant", "decision": "cancel"}
        )
    assert str(refused.value) == CANCEL_NEEDS_TASK
    assert CANCEL_NEEDS_TASK == "decision='cancel' requires task_id."


async def test_an_agent_tool_cancels(served_tools, scripted) -> None:
    from tests.test_visibility import over_http

    app, hub = served_tools
    accepted = await hub.accept(
        DEFAULT_TENANT, ANONYMOUS, SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    headers = {"Hotline-Tools": "agents", "Hotline-Agents": "assistant"}
    async with over_http(app, headers) as client:
        result = await client.call_tool(
            "assistant", {"task_id": task_id, "decision": "cancel"}
        )
    assert result.structured_content["state"] == "cancelled"
    assert scripted.cancelled == [task_id]


async def test_a_tasked_cancel_cancels_at_once(served_tools, scripted) -> None:
    """As an MCP task (path A) too, a cancel is a cancel: no turn is accepted."""
    from tests.test_visibility import over_http

    app, hub = served_tools
    accepted = await hub.accept(
        DEFAULT_TENANT, ANONYMOUS, SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    cancel = {"to": "assistant", "task_id": task_id, "decision": "cancel"}
    async with over_http(app) as client:
        task = await call_tool_task(client, "send_message", cancel)
        out = (await asyncio.wait_for(task.result(), ENDS)).structured_content
    assert (out["task_id"], out["state"]) == (task_id, "cancelled")
    assert scripted.sent == []


async def test_get_task_is_gone(mcp_hub) -> None:
    app, _ = mcp_hub
    assert "get_task" not in {t.name for t in await app.server.list_tools()}
    with pytest.raises(Exception, match="get_task"):
        await app.server.call_tool("get_task", {"task_id": "tsk_1"})


def errors_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The ERROR records, but the line FastMCP logs for every ``ToolError``, a
    refusal's too: "Error calling tool '<name>'", without a traceback."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.ERROR
        and not (
            r.name.startswith("fastmcp.")
            and not r.exc_info
            and r.getMessage().startswith("Error calling tool ")
        )
    ]


@pytest.mark.parametrize(
    "task_id",
    [
        pytest.param(rb'"a\ud800"', id="escaped"),
        pytest.param(b'"a\xed\xa0\x80"', id="utf-8"),
    ],
)
async def test_a_lone_surrogate_in_a_cancel_never_reaches_the_hub(
    mcp_hub, monkeypatch, caplog, task_id: bytes
) -> None:
    """Fix round 1: over HTTP the MCP SDK refuses a body holding a lone surrogate as
    a parse error (pydantic's JSON), so no hub call sees an id the store can't key.
    Pinned: A2A had to refuse it itself."""
    import httpx2

    app, _ = mcp_hub
    asked: list[str] = []
    real = Hub.get

    async def get(self: Hub, caller: str, task_id: str, **options: Any) -> Any:
        asked.append(task_id)
        return await real(self, caller, task_id, **options)

    monkeypatch.setattr(Hub, "get", get)
    asgi = app.server.http_app()
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    initialize = {
        "jsonrpc": "2.0",
        "id": 0,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    }
    call = (
        b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":'
        b'{"name":"send_message","arguments":{"to":"assistant",'
        b'"decision":"cancel","task_id":' + task_id + b"}}}"
    )
    transport = httpx2.ASGITransport(app=asgi)
    async with (
        asgi.router.lifespan_context(asgi),
        httpx2.AsyncClient(transport=transport, base_url="http://test") as http,
    ):
        started = await http.post("/mcp", json=initialize, headers=headers)
        session = {**headers, "mcp-session-id": started.headers["mcp-session-id"]}
        initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        await http.post("/mcp", json=initialized, headers=session)
        with caplog.at_level(logging.DEBUG):
            answer = await http.post("/mcp", content=call, headers=session)
    assert answer.status_code == 400
    assert answer.json()["error"]["code"] == -32700
    assert asked == []
    assert errors_logged(caplog) == []


@pytest.mark.parametrize("task_id", UNKEYABLE)
async def test_a_cancel_of_an_id_no_key_can_hold_is_not_found(
    mcp_hub, caplog, task_id: str
) -> None:
    """Dr K on PR #39: MCP-9's not-found text, never the store's ValueError as
    "couldn't take the call" with a traceback logged."""
    app, _ = mcp_hub
    arguments = {"to": "assistant", "task_id": task_id, "decision": "cancel"}
    with caplog.at_level(logging.DEBUG), pytest.raises(ToolError) as refused:
        await app.server.call_tool("send_message", arguments)
    assert str(refused.value) == f"Task '{task_id}' not found."
    assert errors_logged(caplog) == []


@pytest.mark.parametrize("task_id", UNKEYABLE)
async def test_an_answer_to_an_id_no_key_can_hold_is_not_found(
    mcp_hub, caplog, task_id: str
) -> None:
    app, _ = mcp_hub
    arguments = {"to": "assistant", "task_id": task_id, "decision": "approve"}
    with caplog.at_level(logging.DEBUG), pytest.raises(ToolError) as refused:
        await app.server.call_tool("send_message", arguments)
    assert str(refused.value) == f"Task '{task_id}' not found."
    assert errors_logged(caplog) == []


@pytest.mark.parametrize("context_id", UNKEYABLE)
async def test_a_context_id_no_key_can_hold_is_not_found(
    mcp_hub, caplog, context_id: str
) -> None:
    app, _ = mcp_hub
    arguments = {"to": "assistant", "message": "hi", "context_id": context_id}
    with caplog.at_level(logging.DEBUG), pytest.raises(ToolError) as refused:
        await app.server.call_tool("send_message", arguments)
    assert str(refused.value) == (
        f"Context '{context_id}' not found for agent 'assistant'; "
        "omit context_id to start a new conversation."
    )
    assert errors_logged(caplog) == []


@pytest.fixture
async def mcp_hub(app, hub: Hub) -> tuple[Any, Hub]:
    """The app whose tools are called, and its hub (``hub``'s fakes installed)."""
    return app, hub


@pytest.fixture
async def served_tools(app, scripted: Scripted) -> tuple[Any, Hub]:
    """The app, ``scripted`` answering for every agent, to serve over HTTP with its
    real Docket; and its hub."""
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    return app, await app.resolve(Hub)


# The Hotline-Agents selection (MCP-24) and via (MCP-11).

LIST_AGENTS_SCHEMA: dict[str, Any] = {
    "additionalProperties": False,
    "properties": {
        "status": {
            "default": "online",
            "description": "Which agents to list, by status.",
            "enum": ["online", "busy", "offline", "all"],
            "type": "string",
        },
        "kind": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": "Only agents of this kind, such as openai_responses.",
        },
    },
    "type": "object",
}
SEND_MESSAGE_SCHEMA: dict[str, Any] = {
    "additionalProperties": False,
    "properties": {
        "to": {
            "description": "The agent's address, <namespace>/<name> from list_agents (a "
            "bare name means default/<name>), or the `from` of a message you took "
            "with check_inbox.",
            "type": "string",
        },
        "message": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": "The text to send. Required unless decision is given; "
            "with a decision, the reason given to the agent.",
        },
        "context_id": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": "Continue this conversation: the context_id an earlier "
            "message from the same agent returned. Omit to start a new one.",
        },
        "task_id": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": "The task a decision answers. Only with decision.",
        },
        "decision": {
            "anyOf": [
                {"enum": ["approve", "reject", "cancel"], "type": "string"},
                {"type": "null"},
            ],
            "default": None,
            "description": "Answer a task that is waiting for approval.",
        },
        "input_id": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": "Which pending input the decision answers. Needed only "
            "when the task has more than one.",
        },
        "wait_seconds": {
            "anyOf": [{"minimum": 0, "type": "number"}, {"type": "null"}],
            "default": None,
            "description": "How long to wait for the agent's message before returning a task "
            "that is still working. Defaults to the server's.",
        },
    },
    "required": ["to"],
    "type": "object",
}


@pytest.fixture
def scoped(app, scripted: Scripted):
    """The app, ``scripted`` answering for every agent, to serve over HTTP."""
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    return app


async def test_list_agents_lists_only_the_selection(scoped) -> None:
    from tests.test_visibility import over_http

    async with over_http(scoped, {"Hotline-Agents": "assistant"}) as client:
        selected = await client.call_tool("list_agents", {"status": "all"})
    async with over_http(scoped) as client:
        every = await client.call_tool("list_agents", {"status": "all"})
    assert [a["name"] for a in selected.structured_content["agents"]] == ["assistant"]
    assert [a["name"] for a in every.structured_content["agents"]] == [
        "assistant",
        "reviewer",
    ]


async def test_send_message_outside_the_selection_is_unknown(
    scoped, scripted, records
) -> None:
    """MCP-24: the text names the selection, and no task is created."""
    from tests.test_visibility import over_http

    headers = {"Hotline-Agents": "assistant", "Hotline-Tasks": "off"}
    async with over_http(scoped, headers) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("send_message", {"to": "reviewer", "message": "hi"})
    assert str(refused.value) == (
        "Unknown agent 'reviewer'. Available agents in this session's "
        "Hotline-Agents selection: assistant. Call list_agents to inspect."
    )
    assert scripted.sent == []
    assert (
        await records.list(DEFAULT_TENANT, ANONYMOUS, TaskQuery(agent="assistant"))
    ).tasks == []


async def test_via_is_the_agent_tool_in_the_agents_mode(mcp_hub) -> None:
    from kubed.hotline.caller import Caller
    from kubed.hotline.domain import Selection
    from kubed.hotline.mcp.tools import via_of

    _, hub = mcp_hub
    chosen = Selection.parse("assistant")
    agents = Caller(tools="agents", agents=chosen, tenant=DEFAULT_TENANT)
    assert await via_of(hub, agents, "assistant") == "assistant"
    assert await via_of(hub, agents, "default/assistant") == "assistant"
    assert await via_of(hub, agents, "reviewer") == "send_message"
    directory = Caller(tools="directory", agents=chosen, tenant=DEFAULT_TENANT)
    assert await via_of(hub, directory, "assistant") == "send_message"
    assert (
        await via_of(hub, Caller(tools="agents", tenant=DEFAULT_TENANT), "assistant")
        == "assistant"
    )
    aliased = Caller(
        tools="agents",
        agents=Selection.parse("helper=assistant"),
        tenant=DEFAULT_TENANT,
    )
    assert await via_of(hub, aliased, "assistant") == "helper"


async def test_send_message_by_name_in_the_agents_mode_names_the_agent_tool(
    scoped, scripted
) -> None:
    """tools/call of send_message works in every mode; the answer tells the model to
    call the tool it sees."""
    from tests.test_visibility import over_http

    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1"))
    ]
    headers = {
        "Hotline-Tools": "agents",
        "Hotline-Agents": "assistant",
        "Hotline-Tasks": "off",
    }
    async with over_http(scoped, headers) as client:
        result = await client.call_tool(
            "send_message", {"to": "assistant", "message": "deploy"}
        )
    out = result.structured_content
    assert out["status_message"] == (
        f"Waiting for approval: call assistant(task_id='{out['task_id']}', "
        "decision='approve'|'reject')."
    )


async def test_the_input_schemas_are_unchanged(mcp) -> None:
    tools = {t.name: t for t in await mcp.server.list_tools()}
    assert tools["list_agents"].parameters == LIST_AGENTS_SCHEMA
    assert tools["send_message"].parameters == SEND_MESSAGE_SCHEMA


async def test_a_bad_header_read_in_send_message_is_a_tool_error(
    mcp_hub, monkeypatch
) -> None:
    """The caller is read inside ``refusals()``: HotlineVisibility refuses a bad
    header first over HTTP, so the body's own read is tested with it patched."""
    from kubed.hotline.domain import InvalidSelection
    from kubed.hotline.mcp import tools

    text = (
        "Hotline-Agents item 1 'Bad' must be [alias=]name, [alias=]namespace/name "
        "or namespace/*."
    )

    def refuse() -> None:
        raise InvalidSelection(text)

    monkeypatch.setattr(tools, "caller_of", refuse)
    _, hub = mcp_hub
    with pytest.raises(ToolError) as refused:
        await tools.send_message(hub, None, to="assistant", message="hi")
    assert str(refused.value) == text
