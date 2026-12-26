"""A pending result leaves its task working and lets go of its worker (BCK-32, STA-1,
STA-11, STA-19, DOM-8), and its checks bring the result (BCK-33)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from kubed.hotline.backends import TurnResult
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    TaskRecord,
    TaskState,
    TextPart,
    agent_message,
)
from kubed.hotline.hub import Hub, turn_key
from tests.conftest import BACKENDS
from tests.fakes import FakeDocket, Scripted, completed, new_task, pending, until

pytestmark = pytest.mark.unit

BACKGROUND = "the agent is working in the background"


def pending_result() -> TurnResult:
    return TurnResult(
        state=TaskState.WORKING, job="resp_1", backend_state={"response_id": "resp_1"}
    )


def check_key(task_id: str) -> str:
    return f"t:default:check:{task_id}:1"


def limit_key(task_id: str) -> str:
    return f"t:default:job:{task_id}:1"


async def run(hub: Hub, task_id: str) -> TaskRecord:
    return await hub.run_turn(
        DEFAULT_TENANT, task_id, 1, runner=turn_key(DEFAULT_TENANT, task_id, 1)
    )


async def test_a_pending_result_leaves_the_task_working_and_free(
    hub, records, scripted
) -> None:
    scripted.results = [pending_result()]
    record = await new_task(hub)
    done = await run(hub, record.task_id)
    assert done.state == TaskState.WORKING
    assert done.job == "resp_1"
    assert done.runner_key is None
    assert done.status_message == BACKGROUND
    assert done.backend_state == {"response_id": "resp_1"}
    assert done.turn == 1
    assert await records.get(DEFAULT_TENANT, record.task_id) == done
    assert await records.job_task("main", "resp_1") == (DEFAULT_TENANT, record.task_id)
    assert hub._running == {}


async def test_both_timers_are_armed_before_the_write(
    hub, records, scripted, docket: FakeDocket, monkeypatch
) -> None:
    scripted.results = [pending_result()]
    record = await new_task(hub)
    tid = record.task_id
    job_when_armed: dict[str, str | None] = {}

    def watched(real: Callable[..., Any]) -> Callable[..., Any]:
        def schedule(*args: Any, **kwargs: Any) -> Callable[..., Any]:
            call = real(*args, **kwargs)

            async def armed(*called: Any) -> None:
                stored = await records.get(DEFAULT_TENANT, tid)
                assert stored is not None
                job_when_armed[kwargs["key"]] = stored.job
                await call(*called)

            return armed

        return schedule

    monkeypatch.setattr(docket, "add", watched(docket.add))
    monkeypatch.setattr(docket, "replace", watched(docket.replace))
    before = datetime.now(UTC)
    done = await run(hub, tid)
    after = datetime.now(UTC)
    assert done.job == "resp_1"
    assert job_when_armed == {check_key(tid): None, limit_key(tid): None}
    limit = docket.whens[limit_key(tid)]
    assert before + timedelta(seconds=3600) <= limit <= after + timedelta(seconds=3600)
    check = docket.whens[check_key(tid)]
    assert before + timedelta(seconds=2) <= check <= after + timedelta(seconds=2)
    assert docket.timers[limit_key(tid)][1] == (DEFAULT_TENANT, tid, 1)
    assert docket.timers[check_key(tid)][1] == (DEFAULT_TENANT, tid, 1, 1)


async def test_a_redelivered_turn_after_the_pending_write_sends_nothing(
    hub, records, scripted
) -> None:
    scripted.results = [pending_result(), pending_result()]
    record = await new_task(hub)
    first = await run(hub, record.task_id)
    again = await run(hub, record.task_id)
    assert scripted.sent == ["hello"]
    assert again == first
    assert await records.get(DEFAULT_TENANT, record.task_id) == first


async def test_a_pending_result_on_a_cancelled_task_cancels_the_job(
    hub, records, scripted
) -> None:
    scripted.gate = asyncio.Event()
    scripted.results = [pending_result()]
    record = await new_task(hub)
    turn = asyncio.ensure_future(run(hub, record.task_id))
    await until(lambda: scripted.sent)
    await hub.cancel(DEFAULT_TENANT, "alice", record.task_id)
    scripted.gate.set()
    done = await turn
    assert done.state == TaskState.CANCELLED
    assert done.job is None
    assert scripted.cancelled == [record.task_id]
    assert scripted.cancel_handed[0]["response_id"] == "resp_1"


async def test_a_failed_arm_still_writes_the_result(
    hub, records, scripted, docket: FakeDocket, monkeypatch, caplog
) -> None:
    scripted.results = [pending_result()]
    record = await new_task(hub)

    def down(*args: Any, **kwargs: Any) -> Callable[..., Any]:
        raise RuntimeError("docket is down at secret-host")

    monkeypatch.setattr(docket, "add", down)
    with caplog.at_level(logging.WARNING):
        done = await run(hub, record.task_id)
    assert (done.state, done.job) == (TaskState.WORKING, "resp_1")
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "RuntimeError" in warnings[0].getMessage()
    assert "secret-host" not in caplog.text


# --- BCK-33: checking back ---


def checks_of(docket: FakeDocket, task_id: str) -> list[tuple]:
    """The args of each ``check:`` the task's checks armed, in order."""
    return [args for key, args in docket.replaced if key == check_key(task_id)]


def pause_of(docket: FakeDocket, task_id: str, since: datetime) -> float:
    """The seconds from ``since`` to the task's armed check."""
    return (docket.whens[check_key(task_id)] - since).total_seconds()


async def pending_task(hub: Hub, scripted: Scripted) -> TaskRecord:
    """A task whose turn came back pending on ``resp_1``, its first check armed."""
    scripted.results = [pending_result()]
    record = await new_task(hub)
    return await run(hub, record.task_id)


async def check(hub: Hub, task_id: str, attempt: int = 1, turn: int = 1) -> None:
    await hub.check_job(DEFAULT_TENANT, task_id, turn, attempt)


def unfinished(after: float | None = None) -> TurnResult:
    return pending_result().model_copy(update={"check_after": after})


async def test_checks_slow_down_to_a_minute(hub, scripted, docket) -> None:
    scripted.results = [pending_result()]
    record = await new_task(hub)
    tid = record.task_id
    scripted.checks = [unfinished() for _ in range(6)]
    pauses: list[float] = []
    before = datetime.now(UTC)
    await run(hub, tid)
    pauses.append(pause_of(docket, tid, before))
    for attempt in range(1, 7):
        before = datetime.now(UTC)
        await check(hub, tid, attempt)
        pauses.append(pause_of(docket, tid, before))
    assert [round(p) for p in pauses] == [2, 4, 8, 16, 32, 60, 60]
    assert checks_of(docket, tid)[1:] == [
        (DEFAULT_TENANT, tid, 1, n) for n in range(2, 8)
    ]
    assert scripted.checked == [{"response_id": "resp_1"}] * 6


async def test_retry_after_is_honoured_between_two_seconds_and_a_minute(
    hub, scripted, docket
) -> None:
    record = await pending_task(hub, scripted)
    tid = record.task_id
    scripted.checks = [unfinished(7), unfinished(86400), unfinished(0)]
    scripted.checks.append(unfinished(float("inf")))  # a date years out
    pauses: list[float] = []
    for attempt in range(1, 5):
        before = datetime.now(UTC)
        await check(hub, tid, attempt)
        pauses.append(pause_of(docket, tid, before))
    assert [round(p) for p in pauses] == [7, 60, 2, 60]


async def test_a_check_before_the_pending_write_waits_for_it(
    hub, records, scripted, docket
) -> None:
    scripted.gate = asyncio.Event()
    scripted.results = [pending_result()]
    record = await new_task(hub)
    tid = record.task_id
    turn = asyncio.ensure_future(run(hub, tid))
    await until(lambda: scripted.sent)
    try:
        sent = await records.get(DEFAULT_TENANT, tid)
        assert sent is not None and sent.runner_key is not None and sent.job is None
        before = datetime.now(UTC)
        await check(hub, tid, 1)
        assert round(pause_of(docket, tid, before)) == 4
        await check(hub, tid, 2)
        await check(hub, tid, 3)
        assert checks_of(docket, tid) == [
            (DEFAULT_TENANT, tid, 1, 2),
            (DEFAULT_TENANT, tid, 1, 3),
        ]
        assert scripted.checked == []
    finally:
        scripted.gate.set()
        await turn


async def test_a_failed_check_cancels_the_job(hub, scripted) -> None:
    record = await pending_task(hub, scripted)
    scripted.checks = [
        TurnResult(
            state=TaskState.FAILED,
            status_message="the agent failed",
            backend_state={"response_id": "resp_1"},
        )
    ]
    await check(hub, record.task_id)
    done = await hub.get(DEFAULT_TENANT, "alice", record.task_id)
    assert (done.state, done.job) == (TaskState.FAILED, None)
    assert scripted.cancelled == [record.task_id]
    assert scripted.cancel_handed == [{"response_id": "resp_1"}]


async def test_a_failed_check_that_finds_the_task_ended_cancels_nothing_more(
    hub, scripted
) -> None:
    record = await pending_task(hub, scripted)
    scripted.gate = asyncio.Event()
    scripted.checks = [
        TurnResult(
            state=TaskState.FAILED,
            status_message="the agent failed",
            backend_state={"response_id": "resp_1"},
        )
    ]
    checking = asyncio.ensure_future(check(hub, record.task_id))
    await until(lambda: scripted.checked)
    await hub.cancel(DEFAULT_TENANT, "alice", record.task_id)
    told = list(scripted.cancelled)
    scripted.gate.set()
    await checking
    done = await hub.get(DEFAULT_TENANT, "alice", record.task_id)
    assert done.state == TaskState.CANCELLED
    assert scripted.cancelled == told


@pytest.fixture
async def tokened(state, scripted: Scripted, docket: FakeDocket) -> Hub:
    """A hub whose agent's backend holds a bearer token."""
    from kubed.mcp.tasks import Docket

    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app = state(
        backends=[
            {**BACKENDS[0], "auth": {"type": "bearer", "token": "sk-secret-token"}}
        ]
    )
    app.override(OpenAIResponsesBackend, scripted)
    app.override(Docket, docket)
    return await app.resolve(Hub)


async def test_a_finished_check_applies_the_result_once(
    tokened, scripted, monkeypatch
) -> None:
    hub = tokened
    records = hub._records
    record = await pending_task(hub, scripted)
    tid = record.task_id
    scripted.checks = [completed("done with sk-secret-token", cursor="resp_1")]
    seen: list[tuple[TaskState, str | None]] = []
    real = records.set_cursor

    async def watched(*args: Any, **kwargs: Any) -> None:
        stored = await records.get(DEFAULT_TENANT, tid)
        assert stored is not None
        seen.append((stored.state, stored.job))
        await real(*args, **kwargs)

    monkeypatch.setattr(records, "set_cursor", watched)
    await check(hub, tid)
    await check(hub, tid)  # a late second check
    done = await records.get(DEFAULT_TENANT, tid)
    assert done is not None
    assert seen == [(TaskState.WORKING, "resp_1")]
    assert (done.state, done.job, done.runner_key) == (
        TaskState.COMPLETED,
        None,
        None,
    )
    assert done.messages[-1].parts == [TextPart(text="done with ***")]
    assert [m.role for m in done.messages] == ["user", "agent"]
    assert len(scripted.checked) == 1
    context = await records.context(
        DEFAULT_TENANT, "alice", "assistant", done.context_id
    )
    assert context is not None and context.backend_cursor == "resp_1"


async def test_a_check_that_asks_arms_the_input_timer(
    hub, records, scripted, docket
) -> None:
    record = await pending_task(hub, scripted)
    tid = record.task_id
    scripted.checks = [
        TurnResult(
            state=TaskState.INPUT_REQUIRED,
            message=agent_message("May I?"),
            pending_inputs=pending("call_1"),
        )
    ]
    await check(hub, tid)
    done = await records.get(DEFAULT_TENANT, tid)
    assert done is not None
    assert (done.state, done.job) == (TaskState.INPUT_REQUIRED, None)
    assert [p.input_id for p in done.pending_inputs] == ["call_1"]
    assert docket.timers[f"t:default:input:{tid}:1"][1] == (DEFAULT_TENANT, tid, 1)


async def test_a_check_of_an_ended_task_does_nothing(hub, scripted, docket) -> None:
    record = await pending_task(hub, scripted)
    tid = record.task_id
    await hub.cancel(DEFAULT_TENANT, "alice", tid)
    replaced, added = list(docket.replaced), list(docket.added)
    scripted.checks = [completed("late")]
    await check(hub, tid)
    await check(hub, "no-such-task")
    assert scripted.checked == []
    assert (docket.replaced, docket.added) == (replaced, added)
    done = await hub.get(DEFAULT_TENANT, "alice", tid)
    assert done.state == TaskState.CANCELLED


async def test_a_check_at_another_turn_does_nothing(
    hub, records, scripted, docket
) -> None:
    record = await pending_task(hub, scripted)
    tid = record.task_id
    replaced, added = list(docket.replaced), list(docket.added)
    scripted.checks = [completed("late", cursor="resp_late")] * 2
    await check(hub, tid, turn=2)
    assert scripted.checked == []
    # The task moves on to another job while its check is out.
    scripted.gate = asyncio.Event()
    checking = asyncio.ensure_future(check(hub, tid))
    await until(lambda: scripted.checked)
    await records.update(
        DEFAULT_TENANT, tid, lambda old: old.model_copy(update={"job": "resp_2"})
    )
    scripted.gate.set()
    await checking
    assert (docket.replaced, docket.added, docket.cancelled) == (replaced, added, [])
    done = await records.get(DEFAULT_TENANT, tid)
    assert done is not None
    assert (done.state, done.job, len(done.messages)) == (
        TaskState.WORKING,
        "resp_2",
        1,
    )
    context = await records.context(
        DEFAULT_TENANT, "alice", "assistant", done.context_id
    )
    assert context is not None and context.backend_cursor is None, "a lost check"


async def test_a_failing_check_is_armed_again(hub, scripted, docket, caplog) -> None:
    record = await pending_task(hub, scripted)
    tid = record.task_id
    scripted.checks = [RuntimeError("down at secret-host")]
    with caplog.at_level(logging.WARNING):
        before = datetime.now(UTC)
        await check(hub, tid)
    assert round(pause_of(docket, tid, before)) == 4
    assert checks_of(docket, tid)[-1] == (DEFAULT_TENANT, tid, 1, 2)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "RuntimeError" in warnings[0].getMessage()
    assert "secret-host" not in caplog.text


# --- BCK-34 and BCK-16: the job limit, and the one cancel ---


def unjob_key(task_id: str) -> str:
    return f"t:default:unjob:{task_id}:1"


def unjobs_of(docket: FakeDocket, task_id: str) -> list[tuple]:
    """The args of each ``unjob:`` the task's end queued, in order."""
    return [args for key, args in docket.added if key == unjob_key(task_id)]


def cut_here() -> Any:
    """Docket's cancel of the running execution, delivered at once: the task cancels
    itself and yields."""

    async def cut() -> None:
        current = asyncio.current_task()
        assert current is not None
        current.cancel()
        await asyncio.sleep(0)

    return cut()


@pytest.mark.parametrize("route", ["arm", "write", "abandon"])
async def test_a_cancelled_run_after_the_pending_write_posts_one_cancel(
    hub, records, scripted, docket, monkeypatch, route: str
) -> None:
    """The runner cancelled inside ``_send_and_store`` once the backend answered
    pending: inside ``Jobs.arm``, before the write (``arm``), or once ``pending_at``
    is written (``write``), as Docket's cancel of its execution; or path A's
    ``abandon`` once ``run_turn`` raised past its cleanup. Every way, the end queues
    ``unjob:``, and the backend hears one cancel, with the job's response id."""
    scripted.results = [pending_result()]
    record = await new_task(hub)
    tid = record.task_id
    cut: list[bool] = []
    if route == "arm":
        real_add = docket.add

        def add(function: Any, when: Any = None, *, key: str) -> Callable[..., Any]:
            call = real_add(function, when, key=key)
            if cut or key != limit_key(tid):
                return call

            async def cutting(*args: Any) -> None:
                await call(*args)
                cut.append(True)
                await cut_here()

            return cutting

        monkeypatch.setattr(docket, "add", add)
    elif route == "write":
        real = records.update

        async def update(tenant: str, task_id: str, change: Any) -> Any:
            stored = await real(tenant, task_id, change)
            if not cut and stored is not None and stored.job is not None:
                cut.append(True)
                await cut_here()
            return stored

        monkeypatch.setattr(records, "update", update)
    if route == "abandon":
        runner = "mcp:" + tid
        await hub.run_turn(DEFAULT_TENANT, tid, 1, runner=runner)
        message_id = record.messages[0].message_id
        assert await hub.abandon(DEFAULT_TENANT, tid, runner, message_id=message_id)
    else:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.ensure_future(run(hub, tid))
        assert cut
    ended = await records.get(DEFAULT_TENANT, tid)
    assert ended is not None
    assert (ended.state, ended.status_message) == (
        TaskState.CANCELLED,
        "cancelled by the caller",
    )
    assert scripted.cancelled == []
    assert unjobs_of(docket, tid) == [(DEFAULT_TENANT, tid, 1)]
    await hub.unjob(DEFAULT_TENANT, tid, 1)
    assert scripted.cancelled == [tid]
    assert scripted.cancel_handed == [{"response_id": "resp_1"}]


async def test_a_job_past_its_limit_fails_and_is_cancelled(
    hub, records, scripted, docket
) -> None:
    record = await pending_task(hub, scripted)
    tid = record.task_id
    # An answer's job: its inputs stay listed until its result.
    await records.update(
        DEFAULT_TENANT,
        tid,
        lambda old: old.model_copy(update={"pending_inputs": pending("call_1")}),
    )
    done = await hub.job_lapsed(DEFAULT_TENANT, tid, 1)
    assert done is not None
    assert (done.state, done.status_message, done.pending_inputs) == (
        TaskState.FAILED,
        "the agent did not finish within 3600 s",
        [],
    )
    assert await records.get(DEFAULT_TENANT, tid) == done
    assert docket.cancelled == [check_key(tid)]
    assert unjobs_of(docket, tid) == [(DEFAULT_TENANT, tid, 1)]
    assert scripted.cancelled == []
    await hub.unjob(DEFAULT_TENANT, tid, 1)
    assert scripted.cancel_handed == [{"response_id": "resp_1"}]


async def test_the_limit_leaves_a_finished_task_alone(
    hub, records, scripted, docket
) -> None:
    record = await pending_task(hub, scripted)
    tid = record.task_id
    scripted.checks = [completed("done")]
    await check(hub, tid)
    assert docket.cancelled == [limit_key(tid)], "only the job limit is dropped"
    finished = await records.get(DEFAULT_TENANT, tid)
    assert await hub.job_lapsed(DEFAULT_TENANT, tid, 1) is None
    assert await hub.job_lapsed(DEFAULT_TENANT, "no-such-task", 1) is None
    assert await records.get(DEFAULT_TENANT, tid) == finished
    assert unjobs_of(docket, tid) == []
    assert scripted.cancelled == []


async def test_cancelling_a_pending_task_cancels_the_job_once(
    hub, records, scripted, docket
) -> None:
    """Review Focus 5: the cancel drops both timers and leaves the backend to
    ``unjob:``, which tells it once."""
    record = await pending_task(hub, scripted)
    tid = record.task_id
    cancelled = await hub.cancel(DEFAULT_TENANT, "alice", tid)
    assert cancelled.state == TaskState.CANCELLED
    assert sorted(docket.cancelled) == sorted([check_key(tid), limit_key(tid)])
    assert unjobs_of(docket, tid) == [(DEFAULT_TENANT, tid, 1)]
    assert scripted.cancelled == []
    await hub.unjob(DEFAULT_TENANT, tid, 1)
    assert scripted.cancelled == [tid]
    assert scripted.cancel_handed == [{"response_id": "resp_1"}]


async def test_a_lost_unjob_keeps_the_end(
    hub, records, scripted, docket: FakeDocket, monkeypatch, caplog
) -> None:
    record = await pending_task(hub, scripted)
    tid = record.task_id
    real = docket.add

    def add(function: Any, when: Any = None, *, key: str) -> Callable[..., Any]:
        if key == unjob_key(tid):
            raise RuntimeError("docket is down at secret-host")
        return real(function, when, key=key)

    monkeypatch.setattr(docket, "add", add)
    with caplog.at_level(logging.WARNING):
        cancelled = await hub.cancel(DEFAULT_TENANT, "alice", tid)
    assert cancelled.state == TaskState.CANCELLED
    stored = await records.get(DEFAULT_TENANT, tid)
    assert stored is not None and stored.state == TaskState.CANCELLED
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "RuntimeError" in warnings[0].getMessage()
    assert "secret-host" not in caplog.text
    assert scripted.cancelled == []


@pytest.mark.parametrize("fire", ["check", "limit"])
async def test_a_pending_task_whose_agent_left_the_config_fails(
    hub, records, scripted, docket, monkeypatch, fire: str
) -> None:
    """BCK-33, BCK-34: the agent is gone from the config while its job runs."""
    record = await pending_task(hub, scripted)
    tid = record.task_id
    monkeypatch.delitem(hub._backends._agents, ("default", "assistant"))
    replaced = list(docket.replaced)
    if fire == "check":
        await check(hub, tid)
    else:
        await hub.job_lapsed(DEFAULT_TENANT, tid, 1)
    done = await records.get(DEFAULT_TENANT, tid)
    assert done is not None
    assert (done.state, done.status_message, done.pending_inputs) == (
        TaskState.FAILED,
        "the agent's backend failed (KeyError)",
        [],
    )
    assert docket.replaced == replaced, "no check is armed again"
    other = limit_key(tid) if fire == "check" else check_key(tid)
    assert docket.cancelled == [other]
    assert unjobs_of(docket, tid) == [(DEFAULT_TENANT, tid, 1)]
    await hub.unjob(DEFAULT_TENANT, tid, 1)  # logged, never raised
    assert scripted.cancelled == []
