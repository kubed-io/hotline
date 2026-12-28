"""The hub runs a turn once, claimed, and stores its result (STA-9, STA-11, BCK-15,
BCK-17, BCK-19, #32), and ``send`` accepts, starts and waits (STA-7, MCP-13)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import anyio
import pytest
from kubed.mcp.bus import Bus

from kubed.hotline.backends import TurnResult
from kubed.hotline.backends.live import LiveAgent
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Artifact,
    ContextRecord,
    DataPart,
    Message,
    PendingInput,
    SendRequest,
    TaskQuery,
    TaskRecord,
    TaskState,
    TextPart,
    agent_message,
    utc_now,
)
from kubed.hotline.hub import Accepted, Hub, Inboxes, TaskRecords, Turns, turn_key
from kubed.hotline.hub import hub as hub_module
from kubed.hotline.hub.records import task_key
from kubed.hotline.hub.turns import queued_key
from kubed.hotline.main import build, create_app
from tests.conftest import AGENTS
from tests.fakes import (
    FakeDocket,
    Scripted,
    closed,
    completed,
    load_file,
    lost_cancel,
    new_task,
    pending,
    until,
    wire,
)

pytestmark = pytest.mark.unit

# Every bounded wait in this module: none of them is an assertion on timing.
ENDS = 5.0


class Crash(BaseException):
    """Stands for the process dying while the backend is sending."""


def carried() -> str:
    return f"tsk_{uuid4().hex}"


async def run(hub: Hub, task_id: str, number: int = 1, **kwargs: Any) -> TaskRecord:
    return await hub.run_turn(
        DEFAULT_TENANT,
        task_id,
        number,
        runner=kwargs.pop("runner", turn_key(DEFAULT_TENANT, task_id, number)),
        **kwargs,
    )


# One turn.


async def test_a_turn_claims_sends_once_and_applies(hub, records, scripted) -> None:
    scripted.results = [
        completed(backend_state={"response_id": "r1"}, cursor="r1"),
    ]
    record = await new_task(hub)
    done = await run(hub, record.task_id)
    assert done.state == TaskState.COMPLETED
    assert done.runner_key is None
    assert done.turn == 1
    assert "sent_turn" not in done.backend_state
    assert done.backend_state == {"response_id": "r1"}
    assert done.messages[-1].role == "agent"
    assert scripted.sent == ["hello"]
    assert await records.get(DEFAULT_TENANT, record.task_id) == done
    ctx = await records.context(DEFAULT_TENANT, "alice", "assistant", record.context_id)
    assert ctx is not None and ctx.backend_cursor == "r1"
    assert ctx.latest_task_id == record.task_id
    assert hub._running == {}


async def test_the_context_is_written_before_the_result_is_applied(
    hub, records, scripted, monkeypatch
) -> None:
    """While the cursor is written the task is still working, so a turn claimed
    once it has ended reads the new cursor (BCK-19)."""
    scripted.results = [completed(cursor="r1")]
    record = await new_task(hub)
    seen: list[TaskState] = []
    real = records.set_cursor

    async def watched(*args: Any, **kwargs: Any) -> None:
        stored = await records.get(DEFAULT_TENANT, record.task_id)
        assert stored is not None
        seen.append(stored.state)
        await real(*args, **kwargs)

    monkeypatch.setattr(records, "set_cursor", watched)
    done = await run(hub, record.task_id)
    assert seen == [TaskState.WORKING]
    assert done.state == TaskState.COMPLETED


async def test_a_task_made_while_another_runs_sends_the_cursor_that_one_stored(
    hub, scripted
) -> None:
    scripted.results = [completed(cursor="resp_a"), completed()]
    first = await new_task(hub)
    second = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", message="more", context_id=first.context_id),
    )
    await run(hub, first.task_id)
    await run(hub, second.record.task_id)
    assert [h.get("cursor") for h in scripted.handed] == [None, "resp_a"]


async def test_a_redelivered_claim_keeps_the_cursor_it_sent(
    hub, records, scripted
) -> None:
    record = await new_task(hub)
    tid = record.task_id

    async def cursor(value: str) -> None:
        await records.put_context(
            DEFAULT_TENANT,
            "alice",
            "assistant",
            record.context_id,
            ContextRecord(
                latest_task_id=tid, backend_cursor=value, updated_at=utc_now()
            ),
        )

    await cursor("resp_a")
    scripted.raises = Crash()
    with pytest.raises(Crash):
        await run(hub, tid)
    await cursor("resp_b")
    done = await run(hub, tid)
    assert done.status_message == "interrupted by a restart; send again"
    assert done.backend_state["cursor"] == "resp_a"


async def test_pending_inputs_are_replaced(hub, records, scripted) -> None:
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("a", "b")),
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("c")),
    ]
    record = await new_task(hub)
    first = await run(hub, record.task_id)
    assert [p.input_id for p in first.pending_inputs] == ["a", "b"]
    answer = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", task_id=record.task_id, inputs={"a": True}),
    )
    assert answer.turn == 2
    second = await run(hub, record.task_id, 2)
    assert second.state == TaskState.INPUT_REQUIRED
    assert [p.input_id for p in second.pending_inputs] == ["c"]
    assert scripted.answered == [("a", True, None)]


async def test_forget_context_drops_the_context(hub, records, scripted) -> None:
    scripted.results = [completed(forget_context=True, cursor="ignored")]
    record = await new_task(hub)
    assert (
        await records.context(DEFAULT_TENANT, "alice", "assistant", record.context_id)
        is not None
    )
    await run(hub, record.task_id)
    assert (
        await records.context(DEFAULT_TENANT, "alice", "assistant", record.context_id)
        is None
    )


async def test_a_failed_background_turn_is_cancelled_once(
    hub, scripted, monkeypatch
) -> None:
    """#32: a failed turn that left a background response behind is cancelled."""
    failed = TurnResult(
        state=TaskState.FAILED,
        status_message="timed out",
        backend_state={"response_id": "r1"},
    )
    scripted.results = [failed, failed]
    record = await new_task(hub)
    done = await run(hub, record.task_id)
    assert done.state == TaskState.FAILED
    assert scripted.cancelled == [record.task_id]

    async def broken(agent: Any, task: Any) -> None:
        raise RuntimeError("cancel failed")

    monkeypatch.setattr(scripted, "cancel", broken)
    other = await new_task(hub, "again")
    assert (await run(hub, other.task_id)).state == TaskState.FAILED


async def test_a_completed_turn_is_not_cancelled(hub, scripted) -> None:
    scripted.results = [completed(backend_state={"response_id": "r1"})]
    record = await new_task(hub)
    await run(hub, record.task_id)
    assert scripted.cancelled == []


async def test_stop_leaves_a_pending_task_alone(
    hub, records, scripted, docket: FakeDocket
) -> None:
    """A pending task runs nothing here (STA-14): the stop neither fails it nor tells
    its backend, and its timers stay armed for any replica (STA-19)."""
    scripted.results = [
        TurnResult(
            state=TaskState.WORKING,
            job="resp_1",
            backend_state={"response_id": "resp_1"},
        )
    ]
    record = await new_task(hub)
    pending_task = await run(hub, record.task_id)
    await hub.stop()
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored == pending_task
    assert (stored.state, stored.job, stored.runner_key) == (
        TaskState.WORKING,
        "resp_1",
        None,
    )
    assert scripted.cancelled == []
    assert {
        f"t:default:check:{record.task_id}:1",
        f"t:default:job:{record.task_id}:1",
    } <= set(docket.timers)


# Redelivery (STA-9, STA-11).


async def test_a_redelivered_turn_after_its_send_fails_without_resending(
    hub, records, scripted
) -> None:
    record = await new_task(hub)
    tid = record.task_id
    await records.update(
        DEFAULT_TENANT,
        tid,
        lambda old: old.model_copy(
            update={
                "state": TaskState.WORKING,
                "turn": 1,
                "runner_key": turn_key(DEFAULT_TENANT, tid, 1),
                "backend_state": {"sent_turn": 1},
            }
        ),
    )
    done = await run(hub, tid)
    assert done.state == TaskState.FAILED
    assert done.status_message == "interrupted by a restart; send again"
    assert done.runner_key is None
    assert scripted.sent == []
    assert await records.get(DEFAULT_TENANT, tid) == done


async def test_a_redelivered_answer_after_its_send_fails_without_resending(
    hub, records, scripted
) -> None:
    """Review Focus 1: the answer's first delivery sent it, then the process died. Its
    redelivery is accepted as it is, never refused as working, and never resent."""
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("call-1"))
    ]
    record = await new_task(hub)
    tid = record.task_id
    await run(hub, tid)
    request_id = carried()
    request = SendRequest(to="assistant", task_id=tid, inputs={"call-1": True})
    runner = "mcp:" + request_id
    first = await hub.accept(DEFAULT_TENANT, "alice", request, task_id=request_id)
    assert first.turn == 2
    scripted.raises = Crash()
    with pytest.raises(Crash):
        await hub.run_turn(DEFAULT_TENANT, tid, first.turn, runner=runner)
    assert scripted.answered == [("call-1", True, None)]

    again = await hub.accept(DEFAULT_TENANT, "alice", request, task_id=request_id)
    assert again.turn == 2
    assert again.record.state == TaskState.WORKING
    scripted.raises = None
    done = await hub.run_turn(DEFAULT_TENANT, tid, again.turn, runner=runner)
    assert done.state == TaskState.FAILED
    assert done.status_message == "interrupted by a restart; send again"
    assert done.runner_key is None
    assert scripted.answered == [("call-1", True, None)], "never answered twice"
    assert done.pending_inputs == [], "STA-11's failure keeps no pending inputs"


async def test_a_cancel_during_the_redelivery_guard_releases_the_claim(
    hub, records, scripted, monkeypatch
) -> None:
    """M4: STA-11's guard runs inside the cancel cleanup, so a runner cancelled while
    it fails a redelivered turn still clears its own key."""
    record = await new_task(hub)
    tid = record.task_id
    await records.update(
        DEFAULT_TENANT,
        tid,
        lambda old: old.model_copy(update={"backend_state": {"sent_turn": 1}}),
    )
    real = records.update
    calls = 0
    held = asyncio.Event()

    async def update(tenant: str, task_id: str, change: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:  # the guard's: the claim was the first
            held.set()
            await asyncio.Event().wait()
        return await real(tenant, task_id, change)

    monkeypatch.setattr(records, "update", update)
    turn = asyncio.ensure_future(run(hub, tid))
    await held.wait()
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    stored = await real(DEFAULT_TENANT, tid, lambda old: None)
    assert stored is not None
    assert stored.state == TaskState.CANCELLED
    assert stored.runner_key is None
    assert scripted.sent == []
    assert hub._running == {}


async def test_a_turn_not_yet_sent_is_sent(hub, records, scripted) -> None:
    """A turn claimed by a runner that died before it sent: ``sent_turn`` is behind
    the turn, so the redelivery sends it."""
    scripted.results = [completed("done")]
    record = await new_task(hub)
    tid = record.task_id
    answer = Message(
        message_id="msg_answer",
        role="user",
        parts=[TextPart(text="why not")],
        created_at=utc_now(),
    )
    await records.update(
        DEFAULT_TENANT,
        tid,
        lambda old: old.model_copy(
            update={
                "state": TaskState.WORKING,
                "turn": 2,
                "runner_key": turn_key(DEFAULT_TENANT, tid, 2),
                "messages": [*old.messages, agent_message("?"), answer],
                "backend_state": {"sent_turn": 1},
            }
        ),
    )
    done = await run(hub, tid, 2)
    assert done.state == TaskState.COMPLETED
    assert scripted.sent == ["why not"]


async def test_a_done_turn_is_returned_unchanged(hub, records, scripted) -> None:
    scripted.results = [completed()]
    record = await new_task(hub)
    done = await run(hub, record.task_id)
    again = await run(hub, record.task_id)
    assert again == done
    assert await records.get(DEFAULT_TENANT, record.task_id) == done
    assert scripted.sent == ["hello"]


async def test_two_runners_one_send(hub, records, scripted, racy) -> None:
    """Review Focus 3: two runners claim one turn at once, and exactly one sends."""
    scripted.results = [completed(), completed()]
    record = await new_task(hub)
    await asyncio.gather(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner="a"),
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner="b"),
    )
    assert len(scripted.sent) == 1
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED
    assert stored.runner_key is None


async def test_two_runners_with_one_key_one_send(
    hub, records, scripted, racy, monkeypatch
) -> None:
    """M5: two runners under one key (a duplicate delivery) both pass the claim and
    STA-11's guard; only the one whose mark wrote sends."""
    scripted.results = [completed(), completed()]
    record = await new_task(hub)
    real = records.update
    claimed = 0
    both = asyncio.Event()

    async def update(tenant: str, task_id: str, change: Any) -> Any:
        nonlocal claimed
        stored = await real(tenant, task_id, change)
        if claimed < 2:  # each runner's first update is its claim
            claimed += 1
            if claimed == 2:
                both.set()
            await both.wait()
        return stored

    monkeypatch.setattr(records, "update", update)
    await asyncio.gather(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner="a"),
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner="a"),
    )
    assert len(scripted.sent) == 1
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED
    assert stored.runner_key is None


async def test_a_result_after_a_cancel_leaves_it_cancelled(
    hub, records, scripted
) -> None:
    """Review Focus 2: a cancel written while the turn is sending wins over the
    result that comes after it."""
    scripted.gate = asyncio.Event()
    scripted.results = [completed("too late")]
    record = await new_task(hub)
    turn = asyncio.ensure_future(run(hub, record.task_id))
    await until(lambda: scripted.sent)
    await records.update(
        DEFAULT_TENANT,
        record.task_id,
        lambda old: old.model_copy(
            update={
                "state": TaskState.CANCELLED,
                "status_message": "cancelled by the caller",
            }
        ),
    )
    scripted.gate.set()
    done = await turn
    assert done.state == TaskState.CANCELLED
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.CANCELLED
    assert stored.status_message == "cancelled by the caller"
    assert [m.role for m in stored.messages] == ["user"], "the result isn't applied"


async def test_cancelling_the_runner_marks_cancelled_and_cancels_the_backend(
    hub, records, scripted
) -> None:
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    turn = asyncio.ensure_future(run(hub, record.task_id))
    await until(lambda: scripted.sent)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.CANCELLED
    assert stored.runner_key is None
    assert scripted.cancelled == [record.task_id]
    assert hub._running == {}


# What a caller reads (BCK-15, MCP-22).


@pytest.fixture
async def guarded(engine, scripted: Scripted) -> Hub:
    """A hub whose agent's backend holds the token ``sk-1``."""
    from kubed.mcp.tasks import Docket

    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app = create_app(
        {
            **engine,
            "backends": [
                {
                    "name": "main",
                    "kind": "openai_responses",
                    "url": "http://agents.example.com/{name}/responses",
                    "auth": {"type": "bearer", "token": "sk-1"},
                }
            ],
            "agents": AGENTS,
        }
    )
    app.override(OpenAIResponsesBackend, scripted)
    app.override(Docket, FakeDocket())
    return await app.resolve(Hub)


async def test_status_message_is_redacted_for_any_backend(guarded, scripted) -> None:
    scripted.results = [
        TurnResult(
            state=TaskState.FAILED,
            status_message="failed: https://u:p@x.example.com sk-1",
        )
    ]
    record = await new_task(guarded)
    done = await run(guarded, record.task_id)
    assert done.status_message == "failed: https://***@x.example.com ***"


async def test_inputs_and_artifacts_are_redacted_for_any_backend(
    guarded, scripted
) -> None:
    """#103: a gated call's arguments (a pending input's prompt and metadata), a
    tool item (an artifact) and the agent's reply are stored redacted, whatever
    backend wrote them; the ids and options an answer names are kept."""
    leak = "https://u:p@x.example.com sk-1"
    scripted.results = [
        TurnResult(
            state=TaskState.INPUT_REQUIRED,
            message=agent_message(f"May I? {leak}"),
            pending_inputs=[
                PendingInput(
                    input_id="call-1",
                    kind="question",
                    prompt=f"run with {leak}?",
                    options=["yes", "no"],
                    metadata={"tool": "deploy", "args": [{"url": leak}]},
                )
            ],
            artifacts=[
                Artifact(
                    artifact_id="fc_1",
                    name="function_call",
                    parts=[
                        TextPart(text=leak),
                        DataPart(data={"arguments": leak, "n": 1}),
                    ],
                    metadata={"type": "function_call", "seen": leak},
                )
            ],
        )
    ]
    record = await new_task(guarded)
    done = await run(guarded, record.task_id)
    shown = "https://***@x.example.com ***"
    [pending] = done.pending_inputs
    assert (pending.input_id, pending.options) == ("call-1", ["yes", "no"])
    assert pending.prompt == f"run with {shown}?"
    assert pending.metadata == {"tool": "deploy", "args": [{"url": shown}]}
    [artifact] = done.artifacts
    assert artifact.parts == [
        TextPart(text=shown),
        DataPart(data={"arguments": shown, "n": 1}),
    ]
    assert artifact.metadata == {"type": "function_call", "seen": shown}
    assert done.messages[-1].parts == [TextPart(text=f"May I? {shown}")]


@pytest.fixture
async def sas(engine, scripted: Scripted, tmp_path) -> Hub:
    """A hub whose agent's URL holds a credential given to it as a ``params``
    reference, loaded from a file as only a reference can be (CFG-21)."""
    from kubed.mcp.tasks import Docket

    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    text = json.dumps(
        {
            **engine,
            "backends": [
                {
                    "name": "main",
                    "kind": "openai_responses",
                    "url": "http://agents.example.com/{name}/responses?sig={sig}",
                }
            ],
            "agents": [
                {
                    "name": "assistant",
                    "description": "A general assistant.",
                    "backend": "main",
                    "params": {"sig": "env://SIG"},
                }
            ],
        }
    )
    app = build(load_file(tmp_path, text, SIG="sv-secret-sig"))
    app.override(OpenAIResponsesBackend, scripted)
    app.override(Docket, FakeDocket())
    return await app.resolve(Hub)


async def test_a_params_credential_is_redacted_from_logs_and_the_record(
    sas, scripted, caplog
) -> None:
    url = "http://agents.example.com/assistant/responses?sig=sv-secret-sig"
    scripted.raises = RuntimeError(f"connect to {url} failed")
    record = await new_task(sas)
    with caplog.at_level(logging.DEBUG):
        done = await run(sas, record.task_id)
    assert done.state == TaskState.FAILED
    assert "sv-secret-sig" not in (done.status_message or "")
    assert "sv-secret-sig" not in caplog.text
    assert "sig=***" in caplog.text


async def test_a_params_credential_in_progress_is_stored_redacted(
    sas, scripted, monkeypatch
) -> None:
    records = sas._records
    scripted.gate = asyncio.Event()
    scripted.results = [completed("done")]
    monkeypatch.setattr(scripted, "send", streaming(scripted, "at sv-secret-sig"))
    record = await new_task(sas)
    turn = asyncio.ensure_future(run(sas, record.task_id))

    async def reported() -> bool:
        stored = await records.get(DEFAULT_TENANT, record.task_id)
        return stored is not None and stored.status_message is not None

    await until(reported)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.status_message == "at ***"
    scripted.gate.set()
    await turn


async def test_a_raising_backend_fails_the_task_safely(guarded, scripted) -> None:
    """Review Focus 4: the exception's text never reaches the record."""
    scripted.raises = RuntimeError("https://u:p@h sk-1")
    record = await new_task(guarded)
    done = await run(guarded, record.task_id)
    assert done.state == TaskState.FAILED
    assert done.status_message == "the agent's backend failed (RuntimeError)"
    assert done.runner_key is None


async def test_an_unknown_input_fails_the_turn(hub, records, scripted) -> None:
    from kubed.hotline.backends import UnknownInputError

    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("call-1"))
    ]
    record = await new_task(hub)
    await run(hub, record.task_id)
    await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", task_id=record.task_id, inputs={"call-1": False}),
    )
    scripted.raises = UnknownInputError("call-1")
    done = await run(hub, record.task_id, 2)
    assert done.state == TaskState.FAILED
    assert done.status_message == "that input is no longer pending; send again"


async def test_a_turn_of_an_agent_that_left_fails(
    leaving, hub, records, scripted
) -> None:
    """BCK-39: a turn that finds its agent gone fails, with no send."""
    agent, leave, text = leaving
    scripted.results = [completed()]
    record = await new_task(hub, to=agent)
    leave()
    done = await run(hub, record.task_id)
    assert (done.state, done.status_message, done.pending_inputs) == (
        TaskState.FAILED,
        text,
        [],
    )
    assert scripted.sent == []


async def test_a_turn_already_sent_runs_to_its_end(
    sourced, hub, records, scripted
) -> None:
    """BCK-39: only the next turn fails; a sent one is stored."""
    hub._backends.replace_live("cat", [LiveAgent(name="x", backend="main")])
    scripted.results = [completed("done")]
    scripted.gate = asyncio.Event()
    record = await new_task(hub, to="cat/x")
    turn = asyncio.create_task(run(hub, record.task_id))
    await until(lambda: scripted.sent)
    try:
        hub._backends.replace_live("cat", [])
    finally:
        scripted.gate.set()
    await turn
    assert scripted.sent == ["hello"]
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED
    assert stored.messages[-1].parts == [TextPart(text="done")]


async def test_a_backends_own_keyerror_is_a_backend_failure(
    sourced, hub, scripted
) -> None:
    """BCK-39: a KeyError from the backend is not a departure."""
    hub._backends.replace_live("cat", [LiveAgent(name="x", backend="main")])
    scripted.raises = KeyError("x")
    record = await new_task(hub, to="cat/x")
    done = await run(hub, record.task_id)
    assert done.state == TaskState.FAILED
    assert done.status_message == "the agent's backend failed (KeyError)"


# Progress (ruling 2).


def streaming(scripted: Scripted, *texts: str):
    """A ``send`` for ``scripted`` that reports each of ``texts`` before it answers."""

    async def send(agent: Any, task: Any, text: str, *, progress=None) -> TurnResult:
        scripted.sent.append(text)
        for chunk in texts:
            assert progress is not None
            await progress(chunk)
        return await scripted._next()

    return send


async def test_progress_sets_status_message_while_working(
    guarded, scripted, monkeypatch
) -> None:
    records = guarded._records
    scripted.gate = asyncio.Event()
    scripted.results = [completed("done")]
    monkeypatch.setattr(scripted, "send", streaming(scripted, "so far sk-1"))
    heard: list[str] = []

    async def heartbeat(text: str) -> None:
        heard.append(text)

    record = await new_task(guarded)
    turn = asyncio.ensure_future(run(guarded, record.task_id, progress=heartbeat))

    async def reported() -> bool:
        # The heartbeat follows the store's write, and on Redis this poll can see
        # the write before the turn resumes (#96): wait for both.
        stored = await records.get(DEFAULT_TENANT, record.task_id)
        return bool(heard) and stored is not None and stored.status_message is not None

    await until(reported)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert (stored.state, stored.status_message) == (TaskState.WORKING, "so far ***")
    assert heard == ["so far ***"]
    scripted.gate.set()
    assert (await turn).state == TaskState.COMPLETED


def spy_progress(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every text ``TaskRecords.progress`` is asked to store."""
    writes: list[str] = []
    real = TaskRecords.progress

    async def spy(self: TaskRecords, tenant: str, task_id: str, text: str) -> None:
        writes.append(text)
        await real(self, tenant, task_id, text)

    monkeypatch.setattr(TaskRecords, "progress", spy)
    return writes


def clock(monkeypatch: pytest.MonkeyPatch, start: float = 100.0) -> list[float]:
    """The hub's monotonic clock, held at ``start``: a test moves ``now[0]``."""
    now = [start]
    monkeypatch.setattr(hub_module, "monotonic", lambda: now[0], raising=False)
    return now


async def test_progress_within_one_interval_writes_at_most_twice(
    hub, scripted, monkeypatch
) -> None:
    """Important 1: a backend that streams 200 deltas inside one ``poll_interval``
    doesn't write the record 200 times, nor call the caller's hook 200 times."""
    clock(monkeypatch)
    scripted.results = [completed("done")]
    monkeypatch.setattr(
        scripted, "send", streaming(scripted, *(f"so far {i}" for i in range(200)))
    )
    writes = spy_progress(monkeypatch)
    heard: list[str] = []

    async def hook(text: str) -> None:
        heard.append(text)

    record = await new_task(hub)
    done = await run(hub, record.task_id, progress=hook)
    assert done.state == TaskState.COMPLETED
    assert 1 <= len(writes) <= 2
    assert heard == writes


async def test_progress_stores_the_latest_text_once_the_interval_allows(
    guarded, scripted, monkeypatch
) -> None:
    """The first step is stored, the steps inside the interval are dropped, and the
    step that comes once it has passed is stored, redacted (poll_interval is 1)."""
    records = guarded._records
    now = clock(monkeypatch)
    steps = [
        (100.0, "a"),
        (100.5, "b sk-1"),
        (100.9, "c"),
        (101.0, "d sk-1"),
        (101.2, "e"),
    ]
    scripted.gate = asyncio.Event()
    scripted.results = [completed("done")]
    reported = asyncio.Event()

    async def send(agent: Any, task: Any, text: str, *, progress=None) -> TurnResult:
        scripted.sent.append(text)
        assert progress is not None
        for at, chunk in steps:
            now[0] = at
            await progress(chunk)
        reported.set()
        return await scripted._next()

    monkeypatch.setattr(scripted, "send", send)
    writes = spy_progress(monkeypatch)
    heard: list[str] = []

    async def hook(text: str) -> None:
        heard.append(text)

    record = await new_task(guarded)
    turn = asyncio.ensure_future(run(guarded, record.task_id, progress=hook))
    await reported.wait()
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert (stored.state, stored.status_message) == (TaskState.WORKING, "d ***")
    assert writes == ["a", "d ***"]
    assert heard == ["a", "d ***"]
    scripted.gate.set()
    done = await turn
    assert (done.state, done.status_message) == (TaskState.COMPLETED, None)


async def test_a_raising_progress_callback_is_logged(
    hub, scripted, monkeypatch, caplog
) -> None:
    scripted.results = [completed("done")]
    monkeypatch.setattr(scripted, "send", streaming(scripted, "partial"))

    async def broken(text: str) -> None:
        raise RuntimeError("heartbeat lost")

    record = await new_task(hub)
    with caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"):
        done = await run(hub, record.task_id, progress=broken)
    assert done.state == TaskState.COMPLETED
    assert any(r.levelno == logging.WARNING for r in caplog.records)


# start and send (STA-7, MCP-13).


async def test_start_queues_the_turn_under_its_key(hub, docket) -> None:
    record = await new_task(hub)
    key = await hub.start(DEFAULT_TENANT, record.task_id, 1)
    assert key == turn_key(DEFAULT_TENANT, record.task_id, 1)
    assert docket.added == [(key, (DEFAULT_TENANT, record.task_id, 1))]


async def test_send_returns_a_working_task_after_the_wait(
    hub, scripted, docket
) -> None:
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hello"), wait=0.05
    )
    assert record.state == TaskState.WORKING
    scripted.gate.set()
    await asyncio.gather(*docket.tasks.values())


async def test_send_returns_the_message_in_time(hub, scripted, docket) -> None:
    """The claim changes the task first; ``send`` waits on past it for the message."""
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed("hi there")]
    asyncio.get_running_loop().call_later(0.05, scripted.gate.set)
    seen: list[str] = []
    record = await hub.send(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", message="hello"),
        wait=5,
        accepted=lambda a: seen.append(a.record.task_id),
    )
    assert record.state == TaskState.COMPLETED
    assert record.messages[-1].parts == [TextPart(text="hi there")]
    assert seen == [record.task_id]
    assert docket.added == [
        (
            turn_key(DEFAULT_TENANT, record.task_id, 1),
            (DEFAULT_TENANT, record.task_id, 1),
        )
    ]


async def test_a_send_on_a_closed_bus_returns_the_task_as_it_is(
    hub, docket, monkeypatch, caplog
) -> None:
    """The bus closed (the server stopping): ``send`` returns the task as a wait that
    ran out does, never spinning until ``max_wait``. ``docket`` isn't wired, so the
    task stays submitted."""

    monkeypatch.setattr(Bus, "wait_for", closed)
    with caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"):
        async with asyncio.timeout(ENDS):
            record = await hub.send(
                DEFAULT_TENANT,
                "alice",
                SendRequest(to="assistant", message="hello"),
                wait=ENDS,
            )
    assert record.state == TaskState.SUBMITTED
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1
    assert record.task_id in warned[0].getMessage()


async def test_hold_returns_the_task_when_the_bus_closes(
    hub, records, monkeypatch, caplog
) -> None:
    """The bus closed (the server stopping): ``hold`` returns the working task as it
    is, never waiting out ``HOLD_EVERY`` (MCP-12)."""
    record = await new_task(hub)
    working = await records.update(
        DEFAULT_TENANT,
        record.task_id,
        lambda r: r.model_copy(update={"state": TaskState.WORKING}),
    )
    assert working is not None
    monkeypatch.setattr(Bus, "wait_for", closed)
    with caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"):
        async with asyncio.timeout(ENDS):
            held = await hub.hold(working)
    assert held.state == TaskState.WORKING
    [warned] = caplog.records
    assert warned.levelno == logging.WARNING
    assert held.task_id in warned.getMessage()


# A cancel the wait below lost still ends the wait (MCP-44). Each test cancels once,
# with a bare ``Task.cancel()``: an anyio scope would cancel again.


async def working_task(hub: Hub, records: TaskRecords) -> TaskRecord:
    record = await new_task(hub)
    working = await records.update(
        DEFAULT_TENANT,
        record.task_id,
        lambda r: r.model_copy(update={"state": TaskState.WORKING}),
    )
    assert working is not None
    return working


async def held_until_completed(
    hub: Hub, records: TaskRecords, working: TaskRecord, *, taken_back: bool = False
) -> None:
    """A hold through a couple of ``HOLD_EVERY`` wake-ups and a write that settles
    nothing, then the task completed: it returns the completed task, and its own
    task is left with no cancel. With ``taken_back``, that task first has a cancel
    its scope took back (a timeout that fired)."""

    async def holding() -> tuple[TaskRecord, int]:
        if taken_back:
            with anyio.move_on_after(0):
                await anyio.sleep(1)
        held = await hub.hold(working)
        await asyncio.sleep(0)  # raises a cancel left on this task
        task = asyncio.current_task()
        assert task is not None
        return held, task.cancelling()

    hold = asyncio.ensure_future(holding())
    await asyncio.sleep(0.12)
    await records.update(
        DEFAULT_TENANT,
        working.task_id,
        lambda r: r.model_copy(update={"status_message": "still going"}),
    )
    await asyncio.sleep(0.06)
    assert not hold.done()
    await records.update(
        DEFAULT_TENANT,
        working.task_id,
        lambda r: r.model_copy(update={"state": TaskState.COMPLETED}),
    )
    held, cancelling = await asyncio.wait_for(hold, ENDS)
    assert held.state == TaskState.COMPLETED
    assert cancelling == 0


async def cancelled_once(waiting: asyncio.Event, call: Any) -> None:
    """Runs ``call``, cancels it once ``waiting`` is set, and requires it to end
    cancelled within ``ENDS``."""
    task = asyncio.ensure_future(call)
    await asyncio.wait_for(waiting.wait(), ENDS)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, ENDS)


async def test_a_lost_cancel_ends_a_wait(hub, records, monkeypatch) -> None:
    working = await working_task(hub, records)
    waiting = lost_cancel(records, monkeypatch)
    call = hub.wait(DEFAULT_TENANT, working.caller, working.task_id, timeout=ENDS * 10)
    await cancelled_once(waiting, call)


async def test_a_lost_cancel_records_path_bs_accepted_task(
    app, hub, records, monkeypatch
) -> None:
    """``Hub.send`` cut in its wait records the task it accepted (MAIL-34)."""
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/x")
    seen: list[TaskRecord] = []
    waiting = lost_cancel(records, monkeypatch)
    call = hub.send(
        DEFAULT_TENANT,
        "default/alice",
        SendRequest(to="ops/x", message="hi"),
        wait=ENDS * 10,
        accepted=lambda a: seen.append(a.record),
    )
    await cancelled_once(waiting, call)
    stored = await records.get(DEFAULT_TENANT, seen[0].task_id)
    assert stored is not None
    assert stored.told == "submitted:0"


async def test_a_hold_after_a_taken_back_cancel_still_holds(
    hub, records, monkeypatch
) -> None:
    """A cancel its scope took back (a timeout that fired) is no cancel."""
    monkeypatch.setattr(hub_module, "HOLD_EVERY", 0.05)
    working = await working_task(hub, records)
    await held_until_completed(hub, records, working, taken_back=True)


async def test_a_stop_during_a_hold_returns_the_task_as_it_is(
    hub, records, monkeypatch, caplog
) -> None:
    """The stop wins: the hold returns the working task, and its caller goes on
    with no cancel (MCP-44)."""
    working = await working_task(hub, records)
    waiting = asyncio.Event()
    real = records.wait

    async def spied(*args: Any, **kwargs: Any) -> Any:
        waiting.set()
        return await real(*args, **kwargs)

    monkeypatch.setattr(records, "wait", spied)

    async def caller() -> tuple[TaskRecord, int]:
        held = await hub.hold(working)
        await asyncio.sleep(0)  # raises a cancel left on this task
        task = asyncio.current_task()
        assert task is not None
        return held, task.cancelling()

    with caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"):
        holding = asyncio.ensure_future(caller())
        await asyncio.wait_for(waiting.wait(), ENDS)
        await hub.stop()
        held, cancelling = await asyncio.wait_for(holding, ENDS)
    assert held.state == TaskState.WORKING
    assert cancelling == 0
    [warned] = caplog.records
    assert working.task_id in warned.getMessage()


class QueueDown(RuntimeError):
    """Stands for Docket failing to queue a turn."""


def failing_add(docket: FakeDocket, monkeypatch: pytest.MonkeyPatch) -> None:
    """``docket.add`` raises, as Docket does when its server can't be reached."""

    def add(function: Any, *, key: str) -> Any:
        async def call(*args: Any) -> None:
            raise QueueDown("redis://u:p@queue.example.com:6379")

        return call

    monkeypatch.setattr(docket, "add", add)


async def test_a_turn_that_cant_be_queued_fails_its_task(
    hub, records, docket, monkeypatch
) -> None:
    """Important 2: nothing would ever run the task, so it is failed and its context
    freed: a send on the same conversation is accepted."""
    real_add = docket.add
    failing_add(docket, monkeypatch)
    seen: list[TaskRecord] = []
    with pytest.raises(QueueDown):
        await hub.send(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", message="hello"),
            wait=0,
            accepted=lambda a: seen.append(a.record),
        )
    stored = await records.get(DEFAULT_TENANT, seen[0].task_id)
    assert stored is not None
    assert stored.state == TaskState.FAILED
    assert stored.status_message == "the turn couldn't be queued; send again"
    assert stored.runner_key is None
    monkeypatch.setattr(docket, "add", real_add)
    again = await hub.send(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", message="again", context_id=stored.context_id),
        wait=0,
    )
    assert again.task_id != stored.task_id
    assert again.context_id == stored.context_id


async def test_a_failed_queue_raises_its_own_error_when_the_store_fails_too(
    hub, records, docket, monkeypatch, caplog
) -> None:
    """The failing write is logged, redacted, and never masks the queue's error."""
    failing_add(docket, monkeypatch)

    async def down(tenant: str, task_id: str, change: Any) -> None:
        raise RuntimeError("redis://u:p@store.example.com")

    monkeypatch.setattr(records, "update", down)
    with (
        caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"),
        pytest.raises(QueueDown),
    ):
        await hub.send(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", message="hello"),
            wait=0,
        )
    assert "RuntimeError: redis://***@store.example.com" in caplog.text
    assert "u:p@" not in caplog.text


async def test_a_stale_runner_never_reclaims_an_answered_task(
    hub, records, scripted
) -> None:
    """STA-9: once turn 1's answer is accepted, a redelivered turn-1 runner finds a
    later user message and leaves the task to turn 2's runner."""
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("call-1"))
    ]
    record = await new_task(hub)
    tid = record.task_id
    await run(hub, tid)
    answered = await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", task_id=tid, inputs={"call-1": True}),
    )
    stale = await run(hub, tid, 1)
    assert stale == answered.record
    assert await records.get(DEFAULT_TENANT, tid) == answered.record
    assert stale.runner_key is None
    assert scripted.sent == ["hello"]


async def test_a_raising_backends_log_is_redacted(guarded, scripted, caplog) -> None:
    """BCK-15: the traceback is logged, without the agent's secrets or userinfo."""
    scripted.raises = RuntimeError("https://u:p@h sk-1")
    record = await new_task(guarded)
    with caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"):
        await run(guarded, record.task_id)
    assert "Traceback (most recent call last)" in caplog.text
    assert 'File "' in caplog.text, "the frame lines are kept"
    assert "RuntimeError: https://***@h ***" in caplog.text
    assert "sk-1" not in caplog.text
    assert "u:p@" not in caplog.text


async def test_a_cancelled_scope_still_cleans_up(hub, records, scripted, racy) -> None:
    """anyio's cancellation is level-triggered: every await in a cancelled scope is
    cancelled again, so the cleanup's store round trips need the shield."""
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    with anyio.CancelScope() as scope:

        async def cancel_once_sent() -> None:
            await until(lambda: scripted.sent)
            scope.cancel()

        watcher = asyncio.ensure_future(cancel_once_sent())
        await run(hub, record.task_id)
    await watcher
    assert scope.cancelled_caught
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.CANCELLED
    assert stored.runner_key is None
    assert scripted.cancelled == [record.task_id]


# A conversation's queue: a waiting task queues no turn (STA-17, STA-18).

WAITING = "waiting for the tasks before it in this conversation"


def fallback(task_id: str, number: int = 1) -> str:
    return queued_key(DEFAULT_TENANT, task_id, number)


async def follow(hub: Hub, first: TaskRecord, text: str = "more") -> Accepted:
    """A second message on ``first``'s conversation, accepted."""
    return await hub.accept(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", message=text, context_id=first.context_id),
    )


def turns_added(docket: FakeDocket) -> list[str]:
    return [key for key, _ in docket.added]


async def test_a_waiting_send_queues_no_turn_and_arms_its_fallback(
    hub, records, docket
) -> None:
    first = await new_task(hub)
    sent = await hub.send(
        DEFAULT_TENANT,
        "alice",
        SendRequest(to="assistant", message="more", context_id=first.context_id),
        wait=0,
    )
    assert turn_key(DEFAULT_TENANT, sent.task_id, 1) not in turns_added(docket)
    out = (docket.whens[fallback(sent.task_id)] - datetime.now(UTC)).total_seconds()
    assert 50 < out <= 60
    stored = await records.get(DEFAULT_TENANT, sent.task_id)
    assert stored is not None
    assert (stored.state, stored.status_message) == (TaskState.SUBMITTED, WAITING)


async def test_every_queue_task_arms_its_fallback_before_its_create(
    hub, records, monkeypatch
) -> None:
    async def down(self: Turns, tenant: str, task_id: str, number: int) -> None:
        raise RuntimeError("docket is down")

    monkeypatch.setattr(Turns, "recheck", down)
    with pytest.raises(RuntimeError):
        await new_task(hub)
    page = await records.list(DEFAULT_TENANT, "alice", TaskQuery(agent="assistant"))
    assert page.tasks == []


async def test_a_head_that_ends_before_the_waits_read_leaves_no_wait(
    hub, records, monkeypatch
) -> None:
    first = await new_task(hub)
    real = records.create

    async def create(record: TaskRecord) -> TaskRecord:
        made = await real(record)
        await records.update(
            DEFAULT_TENANT,
            first.task_id,
            lambda old: old.model_copy(update={"state": TaskState.COMPLETED}),
        )
        return made

    monkeypatch.setattr(records, "create", create)
    second = await follow(hub, first)
    assert not second.waits
    assert second.record.status_message is None


async def test_the_claim_clears_waiting(hub, records, scripted) -> None:
    scripted.results = [completed(), completed()]
    first = await new_task(hub)
    second = await follow(hub, first)
    assert second.waits and second.record.status_message == WAITING
    await run(hub, first.task_id)
    scripted.gate = asyncio.Event()
    turn = asyncio.ensure_future(run(hub, second.record.task_id))

    async def claimed() -> bool:
        found = await records.get(DEFAULT_TENANT, second.record.task_id)
        return found is not None and found.state == TaskState.WORKING

    await until(claimed, timeout=ENDS)
    working = await records.get(DEFAULT_TENANT, second.record.task_id)
    assert working is not None and working.status_message is None
    scripted.gate.set()
    await turn


async def test_a_turn_that_isnt_the_head_ends_with_nothing_written(
    hub, records, scripted, docket
) -> None:
    first = await new_task(hub)
    second = await follow(hub, first)
    out = await run(hub, second.record.task_id)
    assert out == await records.get(DEFAULT_TENANT, second.record.task_id)
    assert (out.state, out.runner_key, out.version) == (
        TaskState.SUBMITTED,
        None,
        second.record.version,
    )
    assert scripted.sent == []
    rearmed = [k for k, _ in docket.replaced if k == fallback(second.record.task_id)]
    assert len(rearmed) == 2, "armed at accept, then by the guard"


async def test_the_fallback_rearms_behind_a_live_head(hub, docket) -> None:
    wire(docket, hub)
    first = await new_task(hub)
    second = await follow(hub, first)
    await docket.fire(fallback(second.record.task_id))
    assert turn_key(DEFAULT_TENANT, second.record.task_id, 1) not in turns_added(docket)
    assert fallback(second.record.task_id) in docket.timers


async def test_the_fallback_runs_a_waiting_task_whose_head_expired(
    hub, records, scripted, docket, store
) -> None:
    """The head's record expired without its leave: the fallback finds the waiting
    task the head and runs it."""
    scripted.results = [completed()]
    first = await new_task(hub)
    second = await follow(hub, first)
    await store.delete(task_key(DEFAULT_TENANT, first.task_id))
    wire(docket, hub)
    await docket.fire(fallback(second.record.task_id))
    await asyncio.gather(*docket.tasks.values())
    done = await records.get(DEFAULT_TENANT, second.record.task_id)
    assert done is not None and done.state == TaskState.COMPLETED


async def test_the_fallback_does_nothing_for_an_ended_or_run_task(
    hub, scripted, docket
) -> None:
    wire(docket, hub)
    scripted.results = [completed()]
    first = await new_task(hub)
    second = await follow(hub, first)
    await hub.cancel(DEFAULT_TENANT, "alice", second.record.task_id)
    await run(hub, first.task_id)
    added, replaced = len(docket.added), len(docket.replaced)
    await docket.fire(fallback(second.record.task_id))
    await docket.fire(fallback(first.task_id))
    assert (len(docket.added), len(docket.replaced)) == (added, replaced)
    assert scripted.sent == ["hello"]


async def test_cancelling_a_stuck_head_lets_the_next_run(
    hub, records, scripted, docket
) -> None:
    """A head left working under its runner, as a cursor write that ran out of time
    leaves it (STA-13): its cancel starts the next task."""
    wire(docket, hub)
    scripted.results = [completed("second")]
    first = await new_task(hub)
    second = await follow(hub, first)
    runner = turn_key(DEFAULT_TENANT, first.task_id, 1)
    await records.update(
        DEFAULT_TENANT,
        first.task_id,
        lambda old: old.model_copy(
            update={
                "state": TaskState.WORKING,
                "turn": 1,
                "runner_key": runner,
                "backend_state": {"sent_turn": 1},
            }
        ),
    )
    await hub.cancel(DEFAULT_TENANT, "alice", first.task_id)
    await asyncio.gather(*docket.tasks.values())
    done = await records.get(DEFAULT_TENANT, second.record.task_id)
    assert done is not None and done.state == TaskState.COMPLETED
    assert scripted.sent == ["more"]


async def test_a_redelivered_leg_of_a_waiting_task_still_waits(hub) -> None:
    """A path A leg redelivered under the same carried id finds its task, which
    still waits behind the head (MCP-12)."""
    first = await new_task(hub)
    request = SendRequest(to="assistant", message="more", context_id=first.context_id)
    tid = carried()
    leg = await hub.accept(DEFAULT_TENANT, "alice", request, task_id=tid)
    again = await hub.accept(DEFAULT_TENANT, "alice", request, task_id=tid)
    assert (leg.waits, again.waits) == (True, True)
    assert again.record.task_id == leg.record.task_id == tid
