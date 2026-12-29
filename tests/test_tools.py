"""The MCP tools: the view (MCP-11, DOM-10), ``send_message`` on both paths (MCP-12
to MCP-17) and its answer with ``inputs`` (MCP-35), and ``cancel_task`` (MCP-8).

Path B runs a turn on a ``FakeDocket`` wired to the hub. Path A runs under the
in-process client (Task 1's findings), with the lifespan and a real Docket, and
``Turns.enqueue`` patched to fail the test: path A never enqueues (QUE-10).
"""

from __future__ import annotations

import asyncio
import logging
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
from kubed.hotline.mcp.hints import STILL_WORKING
from kubed.hotline.views import TaskView
from tests.conftest import UNKEYABLE
from tests.fakes import (
    CALLER_ID,
    Scripted,
    closed,
    completed,
    docketed,
    pending,
    until,
    wire,
)
from tests.test_visibility import over_http

pytestmark = pytest.mark.unit

TESTER = CALLER_ID  # every client's caller (``tests.fakes.naming``)
# A direct server call's caller: it has no request, so no name (MCP-37).
ANONYMOUS = "default/anonymous"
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


async def call(app: Any, name: str, arguments: dict[str, Any]) -> Any:
    """``name`` called by a named client without tasks (path B), over in-process
    HTTP: a send needs a name (MCP-41)."""
    async with over_http(app, mode="legacy") as client:
        try:
            return await client.call_tool(name, arguments)
        except ToolError as error:
            # Raised outside the client, whose task groups would wrap it.
            refused = error
    raise refused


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
    view = TaskView.of(answered, agent="assistant")
    assert view.message == "hi back"
    unanswered = record(messages=[message("user", TextPart(text="hi"))])
    assert TaskView.of(unanswered, agent="assistant").message is None
    assert "backend_state" not in TaskView.model_fields
    assert "s3cr3t" not in view.model_dump_json()


def test_the_view_tells_how_to_answer() -> None:
    waiting = record(
        state=TaskState.INPUT_REQUIRED,
        pending_inputs=pending("in_1"),
        status_message="the backend's own text",
    )
    assert TaskView.of(waiting, agent="assistant").status_message == (
        "Waiting for input: call send_message(to='assistant', task_id='tsk_1', "
        "inputs={'in_1': true|false}); a reply without inputs accepts them all."
    )
    assert TaskView.of(waiting, agent="assistant", via="reviewer").status_message == (
        "Waiting for input: call reviewer(task_id='tsk_1', "
        "inputs={'in_1': true|false}); a reply without inputs accepts them all."
    )
    assert [
        p.input_id for p in TaskView.of(waiting, agent="assistant").pending_inputs
    ] == ["in_1"]


def test_the_view_keeps_any_other_status_message() -> None:
    failed = record(state=TaskState.FAILED, status_message="send again")
    assert TaskView.of(failed, agent="assistant").status_message == "send again"


# send_message, path B: a plain call.


async def test_send_message_path_b_returns_the_message(
    mcp_hub, scripted, docket
) -> None:
    app, hub = mcp_hub
    wire(docket, hub)
    scripted.results = [completed("hi back")]
    result = await call(app, "send_message", {"to": "assistant", "message": "hi"})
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
    result = await call(
        app,
        "send_message",
        {"to": "assistant", "message": "hi", "wait_seconds": 0.05},
    )
    out = result.structured_content
    # The turn may not be claimed yet on a slow machine: either way it isn't done.
    assert out["state"] in ("submitted", "working")
    assert out["status_message"] == STILL_WORKING.format(task_id=out["task_id"])
    assert out["status_message"] == (
        f"Still working; read a2a://tasks/{out['task_id']}?wait=30 for completion."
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
    result = await call(app, "send_message", {"to": "assistant", "message": "deploy"})
    out = result.structured_content
    assert out["state"] == "input_required"
    assert [p["input_id"] for p in out["pending_inputs"]] == ["in_1"]
    assert out["status_message"].startswith("Waiting for input: call send_message(")


async def test_a_refusal_is_a_tool_error_with_its_text(mcp_hub) -> None:
    """The tool's own raise, chained to nothing: what FastMCP logs of it."""
    from kubed.hotline.caller import Caller
    from kubed.hotline.mcp.tools import deliver

    _, hub = mcp_hub
    with pytest.raises(ToolError) as refused:
        await deliver(
            hub,
            Caller(agent="alice", tenant=DEFAULT_TENANT),
            Plain(),  # type: ignore[arg-type]
            SendRequest(to="nobody", message="hi"),
            wait_seconds=None,
            via="send_message",
        )
    assert str(refused.value) == (
        "Unknown agent 'nobody'. Available agents: assistant. "
        "Chats' inboxes take mail too. Read a2a://agents/_index.md to see them all."
    )
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__


async def test_an_unknown_agent_says_to_read_the_directory(mcp_hub) -> None:
    """MCP-9: with no selection, MCP's words list no inbox, say that inboxes take mail
    too and name the index; A2A's end at ``GET /agents``. The one template renders
    both (``Words.unlisted``)."""
    from kubed.hotline.a2a.errors import WORDS
    from kubed.hotline.domain import Selection
    from kubed.hotline.hub import Inboxes

    app, hub = mcp_hub
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/x")
    with pytest.raises(ToolError) as refused:
        await call(app, "send_message", {"to": "nobody", "message": "hi"})
    assert str(refused.value) == (
        "Unknown agent 'nobody'. Available agents: assistant. "
        "Chats' inboxes take mail too. Read a2a://agents/_index.md to see them all."
    )
    unknown = await hub.directory.unknown(
        DEFAULT_TENANT, "nobody", Selection(items=None), caller=TESTER
    )
    assert unknown.text_for(WORDS) == (
        "Unknown agent 'nobody'. Available agents: assistant. "
        "Call GET /agents to inspect."
    )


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
        await call(app, "send_message", {"to": "assistant", "message": "hi"})
    assert str(refused.value) == "Hotline's store is busy; try again."
    assert "tsk_secretkey" not in caplog.text


def test_a_store_error_is_raised_chained_to_nothing() -> None:
    """MCP-22: ``refusals`` raises each fixed text ``from None``, before a task
    exists and after, so what FastMCP logs of the tool error carries nothing of the
    store's own (a key, a host)."""
    from kubed.hotline.mcp.tools import refusals

    failures = [
        StoreConflict("hotline:task:tsk_secretkey"),
        StoreUnavailable("the store at store.example.com:6379 can't be reached"),
        RuntimeError("store.example.com went away"),
    ]
    for failed in failures:
        for taken in (None, lambda: "tsk_1"):
            with pytest.raises(ToolError) as refused, refusals(taken):
                raise failed
            error = refused.value
            assert error.__cause__ is None, (failed, taken)
            assert error.__suppress_context__, (failed, taken)


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (
            StoreUnavailable("the store at store.example.com:6379 can't be reached"),
            "Hotline's store can't be reached; read a2a://tasks/{id}.",
        ),
        (
            ConnectionError("Error connecting to queue.example.com:6379."),
            "Hotline couldn't finish the call (ConnectionError); "
            "read a2a://tasks/{id}.",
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
        await call(app, "send_message", {"to": "assistant", "message": "hi"})
    stored = await only_task(app)
    assert str(refused.value) == text.format(id=stored.task_id)
    assert "example.com" not in str(refused.value)
    assert "send again" not in str(refused.value)


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (
            StoreConflict("hotline:task:tsk_secretkey"),
            "Hotline's store is busy; read a2a://tasks/{id}.",
        ),
        (
            StoreUnavailable("the store at store.example.com:6379 can't be reached"),
            "Hotline's store can't be reached; read a2a://tasks/{id}.",
        ),
        (
            RuntimeError("store.example.com went away"),
            "Hotline couldn't finish the call (RuntimeError); read a2a://tasks/{id}.",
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
        await call(app, "send_message", {"to": "assistant", "message": "hi"})
    stored = await only_task(app)
    assert stored.state == TaskState.SUBMITTED, "the turn is queued, still to run"
    assert str(refused.value) == text.format(id=stored.task_id)
    assert "send again" not in str(refused.value)
    assert "example.com" not in str(refused.value)
    assert "tsk_secretkey" not in caplog.text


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
        f"Hotline's store can't be reached; read a2a://tasks/{stored.task_id}."
    )


async def test_a_store_error_before_a_task_exists_reads_try_again(
    mcp_hub, records, monkeypatch
) -> None:
    """#35 1: a cancel never creates a task; neither did a send refused before
    ``accept`` wrote one."""
    app, hub = mcp_hub
    accepted = await hub.accept(
        DEFAULT_TENANT, TESTER, SendRequest(to="assistant", message="hi")
    )

    async def get(tenant: str, task_id: str) -> Any:
        raise StoreUnavailable("the store at store.example.com:6379 can't be reached")

    async def select(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("Error connecting to store.example.com:6379.")

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(hub.directory, "require", select)
    # One client: a lifespan's end builds the app's parts anew.
    async with over_http(app, mode="legacy") as client:
        with pytest.raises(ToolError) as cancelled:
            await client.call_tool("cancel_task", {"task_id": accepted.record.task_id})
        with pytest.raises(ToolError) as refused:
            await client.call_tool("send_message", {"to": "assistant", "message": "x"})
    assert str(cancelled.value) == "Hotline's store can't be reached; try again."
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
    result = await call(app, "send_message", {"to": "assistant", "message": "hi"})
    out = result.structured_content
    assert out["state"] == "failed"
    assert out["status_message"] == "the agent's backend failed (RuntimeError)"


async def test_send_message_declares_optional_task_support(state) -> None:
    app = state(poll_interval=2.5)
    tool = await app.get_tool("send_message")
    assert tool.task_config.mode == "optional"
    assert tool.task_config.poll_interval == timedelta(seconds=2.5)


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
    page = await hub.list_tasks(DEFAULT_TENANT, TESTER, TaskQuery(agent="assistant"))
    assert len(page.tasks) == 1
    return page.tasks[0]


async def test_send_message_path_a_returns_a_task_and_its_result(
    served, scripted
) -> None:
    app, enqueued = served
    scripted.results = [completed("hi back")]
    async with over_http(app) as client:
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
    # A call's first leg: nothing asked yet (MCP-15).
    task_id = "mcp-task-1"
    request_state = None
    input_responses = None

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
    async with over_http(app) as client:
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


# A path B call cut as it returns still mails its task's end (MAIL-34).


class Plain(Beats):
    """A plain call's ``Context``: path B."""

    is_background_task = False


def plain_send(hub: Hub, **request: Any) -> asyncio.Future[TaskView]:
    """``deliver``'s path B for alice, in a task of its own, so a cut is its own."""
    from kubed.hotline.caller import Caller
    from kubed.hotline.mcp.tools import deliver

    return asyncio.ensure_future(
        deliver(
            hub,
            Caller(agent="alice", tenant=DEFAULT_TENANT),
            Plain(),  # type: ignore[arg-type]
            SendRequest(to="assistant", **request),
            wait_seconds=ENDS,
            via="send_message",
        )
    )


def cut_once() -> None:
    """Cancels the running task, once."""
    task = asyncio.current_task()
    assert task is not None
    task.cancel()


async def test_path_b_cut_as_its_heartbeat_ends_mails_the_end(
    hub, records, scripted, docket, monkeypatch
) -> None:
    """The cut lands at the heartbeat's exit, after ``Hub.send`` returned."""
    wire(docket, hub)
    scripted.results = [completed()]
    real = hub.send
    sent: list[TaskRecord] = []

    async def send(*args: Any, **kwargs: Any) -> TaskRecord:
        record = await real(*args, **kwargs)
        sent.append(record)
        cut_once()
        return record

    monkeypatch.setattr(hub, "send", send)
    with pytest.raises(asyncio.CancelledError):
        await plain_send(hub, message="hi")
    [done] = sent
    assert done.state == TaskState.COMPLETED
    ids = await records.outcome_ids(DEFAULT_TENANT, "default/alice")
    assert ids == [done.task_id]


async def test_path_b_cut_while_its_view_is_built_mails_the_end(
    hub, records, scripted, docket, monkeypatch
) -> None:
    wire(docket, hub)
    scripted.results = [completed()]
    real = hub.shown
    cuts: list[int] = []

    async def shown(*args: Any, **kwargs: Any) -> Any:
        if not cuts:
            cuts.append(1)
            cut_once()
            await asyncio.sleep(0)
        return await real(*args, **kwargs)

    monkeypatch.setattr(hub, "shown", shown)
    with pytest.raises(asyncio.CancelledError):
        await plain_send(hub, message="hi")
    assert cuts == [1]
    [done] = (
        await hub.list_tasks(
            DEFAULT_TENANT, "default/alice", TaskQuery(agent="assistant")
        )
    ).tasks
    assert done.state == TaskState.COMPLETED
    ids = await records.outcome_ids(DEFAULT_TENANT, "default/alice")
    assert ids == [done.task_id]


async def test_path_a_input_required_parks_the_leg(served, scripted) -> None:
    """MCP-15: the leg ends asking one form, its properties the pending inputs, and
    the MCP task waits in ``input_required``."""
    app, enqueued = served
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1"))
    ]
    async with over_http(app) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "deploy"}
        )
        status = await task.wait(state="input_required", timeout=ENDS)
        stored = await only_task(app)
    [form] = status.input_requests.values()
    assert form["method"] == "elicitation/create"
    assert form["params"]["requestedSchema"]["properties"] == {
        "in_1": stored.pending_inputs[0].value_schema()
    }
    assert form["params"]["message"].endswith(f"(task {stored.task_id})")
    assert stored.state == TaskState.INPUT_REQUIRED
    assert enqueued == []


async def test_path_a_answers_an_approval_inline(served, scripted) -> None:
    """The answer is a second path A call: accepted on the task, run inline."""
    app, enqueued = served
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1")),
        completed("deployed"),
    ]
    async with over_http(app) as client:
        first = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "deploy"}
        )
        await first.wait(state="input_required", timeout=ENDS)
        asked = await only_task(app)
        second = await call_tool_task(
            client,
            "send_message",
            {
                "to": "assistant",
                "task_id": asked.task_id,
                "inputs": {"in_1": True},
            },
        )
        out = (await asyncio.wait_for(second.result(), ENDS)).structured_content
    assert out["task_id"] == asked.task_id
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
    async with over_http(app) as client:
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
    docketed(app)
    hub = await app.resolve(Hub)
    records = await app.resolve(TaskRecords)
    accepted = await hub.accept(
        DEFAULT_TENANT,
        TESTER,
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
    async with over_http(app) as client:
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
    docketed(app)
    hub = await app.resolve(Hub)
    records = await app.resolve(TaskRecords)
    accepted = await hub.accept(
        DEFAULT_TENANT,
        TESTER,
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
        async with over_http(app) as client:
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
        mine = await hub.get(DEFAULT_TENANT, "default/alice@.other", out["task_id"])
    assert out["message"] == "hi alice"
    assert mine.caller == "default/alice@.other"
    assert mine.messages[0].message_id == "msg_" + out["task_id"].removeprefix("tsk_")
    assert enqueued == []


# cancel_task (MCP-8): any of the caller's tasks, whichever agent it is with.


async def test_cancel_task_cancels(mcp_hub, scripted) -> None:
    app, hub = mcp_hub
    accepted = await hub.accept(
        DEFAULT_TENANT, ANONYMOUS, SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    cancel = {"task_id": task_id}
    result = await app.server.call_tool("cancel_task", cancel)
    out = result.structured_content
    assert (out["task_id"], out["state"], out["status_message"]) == (
        task_id,
        "cancelled",
        "cancelled by the caller",
    )
    assert scripted.cancelled == [task_id]
    with pytest.raises(ToolError, match=rf"^Task '{task_id}' is already cancelled\.$"):
        await app.server.call_tool("cancel_task", cancel)


async def test_cancel_refuses_another_callers_task(mcp_hub) -> None:
    app, hub = mcp_hub
    accepted = await hub.accept(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    with pytest.raises(ToolError, match=rf"^Task '{task_id}' not found\.$"):
        await app.server.call_tool("cancel_task", {"task_id": task_id})


async def test_cancel_task_cancels_in_the_agents_mode(served_tools, scripted) -> None:
    """Callable by name in every mode, listed or not (MCP-4)."""

    app, hub = served_tools
    docketed(app)
    accepted = await hub.accept(
        DEFAULT_TENANT, TESTER, SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    headers = {"Hotline-Tools": "agents", "Hotline-Agents": "assistant"}
    async with over_http(app, headers) as client:
        result = await client.call_tool("cancel_task", {"task_id": task_id})
    assert result.structured_content["state"] == "cancelled"
    assert scripted.cancelled == [task_id]


async def test_a_tasks_client_cancels_by_name(served_tools, scripted) -> None:
    """A tasks client isn't listed ``cancel_task``, but its call by name cancels at
    once: no turn is accepted."""

    app, hub = served_tools
    docketed(app)
    accepted = await hub.accept(
        DEFAULT_TENANT, TESTER, SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    async with over_http(app) as client:
        called = await client.call_tool("cancel_task", {"task_id": task_id})
        out = called.structured_content
    assert (out["task_id"], out["state"]) == (task_id, "cancelled")
    assert scripted.sent == []


@pytest.mark.parametrize(
    ("name", "arguments"), [("get_task", {"task_id": "tsk_1"}), ("list_agents", {})]
)
async def test_a_removed_tool_is_gone(
    mcp_hub, name: str, arguments: dict[str, Any]
) -> None:
    """#64: a2a://tasks/ and a2a://agents replace them, with no alias."""
    app, _ = mcp_hub
    assert name not in {t.name for t in await app.server.list_tools()}
    with pytest.raises(Exception, match=name):
        await app.server.call_tool(name, arguments)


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
        b'{"name":"cancel_task","arguments":{"task_id":' + task_id + b"}}}"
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
    with caplog.at_level(logging.DEBUG), pytest.raises(ToolError) as refused:
        await app.server.call_tool("cancel_task", {"task_id": task_id})
    assert str(refused.value) == f"Task '{task_id}' not found."
    assert errors_logged(caplog) == []


@pytest.mark.parametrize("task_id", UNKEYABLE)
async def test_an_answer_to_an_id_no_key_can_hold_is_not_found(
    mcp_hub, caplog, task_id: str
) -> None:
    app, _ = mcp_hub
    arguments = {"to": "assistant", "task_id": task_id, "inputs": {"in_1": True}}
    with caplog.at_level(logging.DEBUG), pytest.raises(ToolError) as refused:
        await call(app, "send_message", arguments)
    assert str(refused.value) == f"Task '{task_id}' not found."
    assert errors_logged(caplog) == []


@pytest.mark.parametrize("context_id", UNKEYABLE)
async def test_a_context_id_no_key_can_hold_is_not_found(
    mcp_hub, caplog, context_id: str
) -> None:
    app, _ = mcp_hub
    arguments = {"to": "assistant", "message": "hi", "context_id": context_id}
    with caplog.at_level(logging.DEBUG), pytest.raises(ToolError) as refused:
        await call(app, "send_message", arguments)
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

SEND_MESSAGE_SCHEMA: dict[str, Any] = {
    "additionalProperties": False,
    "properties": {
        "to": {
            "description": "The agent's address, <namespace>/<name> as the "
            "directory lists it (a bare name means default/<name>), or the `from` "
            "of a message in your inbox.",
            "type": "string",
        },
        "message": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": "The text to send. Required unless task_id is given. On a "
            "task waiting on input, the reason sent with a false approval, or with no "
            "inputs the answer to every pending input.",
        },
        "context_id": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": "Continue a conversation you started: the context_id an "
            "earlier send to the same agent returned. Omit to start a new one.",
        },
        "task_id": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": (
                "The task this answers: one of yours waiting on input, or a "
                "message in your inbox, by its task_id. Omit it to send a new message, "
                "even to an agent whose message to you is still open."
            ),
        },
        "inputs": {
            "anyOf": [
                {
                    "additionalProperties": {
                        "anyOf": [{"type": "boolean"}, {"type": "string"}]
                    },
                    "type": "object",
                },
                {"type": "null"},
            ],
            "default": None,
            "description": "Answers to a task's pending inputs, by input_id: true or "
            "false for an approval, an option or text for a question. Only with "
            "task_id.",
        },
        "needs_answer": {
            "default": True,
            "description": "false for mail that needs no answer: the call returns at "
            "once and the task completes when it is read. Inboxes only.",
            "type": "boolean",
        },
        "also_answers": {
            "anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}],
            "default": None,
            "description": "With task_id: the task_ids of other messages from the "
            "same sender that this message answers too.",
        },
        "wait_seconds": {
            "anyOf": [{"minimum": 0, "type": "number"}, {"type": "null"}],
            "default": None,
            "description": "How long to wait for the agent's message before returning a task "
            "that is still working. As an MCP task the call holds until the task settles "
            "instead. Defaults to the server's.",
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


async def test_send_message_outside_the_selection_is_unknown(
    scoped, scripted, records
) -> None:
    """MCP-24: the text names the selection, and no task is created."""

    headers = {"Hotline-Agents": "assistant", "Hotline-Tasks": "off"}
    async with over_http(scoped, headers) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("send_message", {"to": "reviewer", "message": "hi"})
    assert str(refused.value) == (
        "Unknown agent 'reviewer'. Available agents in this session's "
        "Hotline-Agents selection: assistant. Read a2a://agents/_index.md to inspect."
    )
    assert scripted.sent == []
    assert (
        await records.list(DEFAULT_TENANT, TESTER, TaskQuery(agent="assistant"))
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
        f"Waiting for input: call assistant(task_id='{out['task_id']}', "
        "inputs={'in_1': true|false}); a reply without inputs accepts them all."
    )


async def test_the_input_schemas_are_unchanged(mcp) -> None:
    tools = {t.name: t for t in await mcp.server.list_tools()}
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
