"""A caller cancels a task from any replica (STA-13), and a replica that stops fails
the turns it runs (STA-14)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Any

import anyio
import pytest
from kubed.mcp import ToolError
from kubed.mcp.bus import Bus
from kubed.mcp.protocol import types

from kubed.hotline.backends import BackendRegistry, TurnResult
from kubed.hotline.config import HubSettings
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    SendRequest,
    TaskNotCancelable,
    TaskNotFound,
    TaskQuery,
    TaskRecord,
    TaskState,
    TaskTerminal,
)
from kubed.hotline.hub import (
    Directory,
    Hub,
    Inboxes,
    InputTimers,
    Jobs,
    Mail,
    Notifications,
    TaskRecords,
    Turns,
    cleanup,
    turn_key,
)
from kubed.hotline.hub.records import cancel_topic
from kubed.hotline.views import TaskView
from tests.conftest import UNKEYABLE
from tests.fakes import completed, lost_cancel, pending, until, wire
from tests.fakes import new_task as seeded

pytestmark = pytest.mark.unit

# The longest a test waits for a turn that should already be ending.
ENDS = 5.0


async def new_task(hub: Hub, text: str = "hello") -> TaskRecord:
    """alice's submitted task: this file's caller is her address."""
    return await seeded(hub, text, "default/alice")


def path_a(task_id: str) -> str:
    """Path A's runner key (Branch 2): ``mcp:`` and the carried id."""
    return "mcp:" + task_id


async def held(records: TaskRecords, task_id: str, runner: str) -> TaskRecord:
    """The task, set working under ``runner`` as a claim leaves it."""
    record = await records.update(
        DEFAULT_TENANT,
        task_id,
        lambda old: old.model_copy(
            update={"state": TaskState.WORKING, "turn": 1, "runner_key": runner}
        ),
    )
    assert record is not None
    return record


@pytest.fixture
async def hub2(app, hub: Hub) -> Hub:
    """A second replica's hub: its own instance, over the same store and bus."""
    other = Hub(
        settings=await app.resolve(HubSettings),
        directory=await app.resolve(Directory),
        backends=await app.resolve(BackendRegistry),
        records=await app.resolve(TaskRecords),
        turns=await app.resolve(Turns),
        bus=await app.resolve(Bus),
        mail=await app.resolve(Mail),
        inputs=await app.resolve(InputTimers),
        notifications=await app.resolve(Notifications),
        inboxes=await app.resolve(Inboxes),
        jobs=await app.resolve(Jobs),
    )
    assert other is not hub
    return other


# Hub.cancel.


async def test_cancel_a_terminal_task_is_refused(hub, records, scripted) -> None:
    scripted.results = [completed()]
    record = await new_task(hub)
    await hub.run_turn(
        DEFAULT_TENANT,
        record.task_id,
        1,
        runner=turn_key(DEFAULT_TENANT, record.task_id, 1),
    )
    with pytest.raises(
        TaskNotCancelable, match=rf"^Task '{record.task_id}' is already completed\.$"
    ):
        await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED


async def test_cancel_another_callers_task_is_not_found(hub, records) -> None:
    record = await new_task(hub)
    with pytest.raises(TaskNotFound, match=rf"^Task '{record.task_id}' not found\.$"):
        await hub.cancel(DEFAULT_TENANT, "bob", record.task_id)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED


async def test_cancel_a_missing_task_is_not_found(hub) -> None:
    with pytest.raises(TaskNotFound, match=r"^Task 'tsk_1' not found\.$"):
        await hub.cancel(DEFAULT_TENANT, "default/alice", "tsk_1")


async def test_cancel_with_another_agent_is_not_found(hub, records, scripted) -> None:
    """A2A's per-endpoint scope: another agent's task reads as a missing one, and
    nothing is cancelled."""
    record = await new_task(hub)
    before = await records.get(DEFAULT_TENANT, record.task_id)
    with pytest.raises(TaskNotFound, match=rf"^Task '{record.task_id}' not found\.$"):
        await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id, agent="ops/a")
    with pytest.raises(TaskNotFound, match=rf"^Task '{record.task_id}' not found\.$"):
        await hub.get(DEFAULT_TENANT, "default/alice", record.task_id, agent="ops/a")
    with pytest.raises(TaskNotFound, match=rf"^Task '{record.task_id}' not found\.$"):
        await hub.wait(
            DEFAULT_TENANT, "default/alice", record.task_id, timeout=0, agent="ops/a"
        )
    assert await records.get(DEFAULT_TENANT, record.task_id) == before
    assert scripted.cancelled == []

    assert (
        await hub.get(
            DEFAULT_TENANT, "default/alice", record.task_id, agent="assistant"
        )
        == before
    )
    cancelled = await hub.cancel(
        DEFAULT_TENANT, "default/alice", record.task_id, agent="default/assistant"
    )
    assert cancelled.state == TaskState.CANCELLED


@pytest.mark.parametrize("call", ["get", "wait", "cancel"])
@pytest.mark.parametrize("task_id", UNKEYABLE)
async def test_an_id_no_key_can_hold_is_not_found_before_the_store_is_asked(
    hub, asked, call: str, task_id: str
) -> None:
    """Dr K on PR #39: an id kubed-mcp's store would refuse as a key is a missing
    task, never the store's ValueError, and the store isn't asked."""
    options: dict[str, Any] = {"timeout": 5} if call == "wait" else {}
    with pytest.raises(TaskNotFound) as refused:
        await getattr(hub, call)(DEFAULT_TENANT, "default/alice", task_id, **options)
    assert str(refused.value) == f"Task '{task_id}' not found."
    assert asked == []


@pytest.mark.parametrize("task_id", UNKEYABLE)
async def test_abandon_on_an_id_no_key_can_hold_writes_nothing(
    hub, asked, task_id: str
) -> None:
    """Fix round 1: as for a missing task, None, and the store isn't asked (a path A
    answer naming such an id, cancelled before ``accept`` refused it)."""
    assert (
        await hub.abandon(DEFAULT_TENANT, task_id, path_a("tsk_1"), message_id="msg_1")
        is None
    )
    assert asked == []


async def test_cancel_reaches_a_docket_runner(hub, records, scripted, docket) -> None:
    record = await new_task(hub)
    key = turn_key(DEFAULT_TENANT, record.task_id, 1)
    await held(records, record.task_id, key)
    cancelled = await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    assert cancelled.state == TaskState.CANCELLED
    assert cancelled.status_message == "cancelled by the caller"
    assert cancelled.runner_key == key, "the runner clears its own key"
    assert docket.cancelled == [key]
    assert scripted.cancelled == [], "the runner's cleanup tells the backend"
    assert await records.get(DEFAULT_TENANT, record.task_id) == cancelled


async def test_cancel_with_no_runner_cancels_the_backend(
    hub, records, scripted, docket
) -> None:
    record = await new_task(hub)
    cancelled = await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    assert cancelled.state == TaskState.CANCELLED
    assert cancelled.status_message == "cancelled by the caller"
    assert scripted.cancelled == [record.task_id]
    assert docket.cancelled == []


async def test_a_queued_turn_cancelled_before_its_claim_never_sends(
    hub, records, scripted
) -> None:
    """STA-13 4: the queued turn's claim finds the task cancelled."""
    scripted.results = [completed()]
    record = await new_task(hub)
    await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    after = await hub.run_turn(
        DEFAULT_TENANT,
        record.task_id,
        1,
        runner=turn_key(DEFAULT_TENANT, record.task_id, 1),
    )
    assert after.state == TaskState.CANCELLED
    assert scripted.sent == []


async def test_a_backends_failing_cancel_is_logged_not_raised(
    hub, scripted, monkeypatch, caplog
) -> None:
    async def refuse(agent: Any, task: Any) -> None:
        raise RuntimeError("the backend is down")

    monkeypatch.setattr(scripted, "cancel", refuse)
    record = await new_task(hub)
    with caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"):
        cancelled = await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    assert cancelled.state == TaskState.CANCELLED
    assert "RuntimeError: the backend is down" in caplog.text


async def test_a_path_a_runner_nobody_hears_gets_the_backend_cancelled(
    hub, records, scripted
) -> None:
    """The replica that ran it is gone: no listener hears the cancel, so the hub
    tells the backend itself, and clears the dead runner's key (#35 4)."""
    record = await new_task(hub)
    await held(records, record.task_id, path_a(record.task_id))
    cancelled = await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    assert cancelled.state == TaskState.CANCELLED
    assert scripted.cancelled == [record.task_id]
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.CANCELLED
    assert stored.status_message == "cancelled by the caller"
    assert stored.runner_key is None


async def test_a_redelivered_turn_of_a_cancelled_task_clears_its_key(
    hub, records, scripted
) -> None:
    """#35 4: the cancel left the dead path B runner's key; its redelivered turn
    finds the task cancelled, sends nothing, and clears its own key."""
    record = await new_task(hub)
    key = turn_key(DEFAULT_TENANT, record.task_id, 1)
    await held(records, record.task_id, key)
    await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    after = await hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=key)
    assert after.state == TaskState.CANCELLED
    assert after.status_message == "cancelled by the caller"
    assert after.runner_key is None
    assert scripted.sent == []
    assert await records.get(DEFAULT_TENANT, record.task_id) == after


# Cancel from any replica (Branch 2).


async def test_a_second_hub_cancels_a_path_a_turn(hub, hub2, records, scripted) -> None:
    """The fork's proof: hub 2 shares only the store and the bus with hub 1, and
    its cancel ends hub 1's turn, which returns the cancelled record."""
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    runner = path_a(record.task_id)
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=runner)
    )
    await until(lambda: scripted.sent)
    await hub2.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    done = await asyncio.wait_for(turn, ENDS)
    assert done.state == TaskState.CANCELLED
    assert done.status_message == "cancelled by the caller"
    assert done.runner_key is None
    assert scripted.cancelled == [record.task_id]
    assert await records.get(DEFAULT_TENANT, record.task_id) == done
    assert hub._running == {}


async def test_a_cancel_published_before_the_send_is_heard(
    hub, hub2, records, scripted, monkeypatch
) -> None:
    """The listener is open before the claim, so a cancel published once the turn
    is marked sent, before the backend is called, still ends it."""
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    runner = path_a(record.task_id)
    real = records.update
    fired: list[bool] = []

    async def update(tenant: str, task_id: str, change: Any) -> TaskRecord | None:
        stored = await real(tenant, task_id, change)
        if not fired and stored is not None and "sent_turn" in stored.backend_state:
            fired.append(True)
            await hub2.cancel(DEFAULT_TENANT, "default/alice", task_id)
        return stored

    monkeypatch.setattr(records, "update", update)
    done = await asyncio.wait_for(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=runner), ENDS
    )
    assert fired
    assert done.state == TaskState.CANCELLED
    assert done.runner_key is None
    assert scripted.cancelled == [record.task_id]


async def test_cancelling_a_path_a_execution_still_re_raises(
    hub, records, scripted
) -> None:
    """MCP-17: ``tasks/cancel`` cancels the execution itself, which goes on being
    cancelled once the cleanup is done. Only the hub's own cancel returns."""
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=path_a(record.task_id))
    )
    await until(lambda: scripted.sent)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.CANCELLED
    assert stored.runner_key is None
    assert scripted.cancelled == [record.task_id]
    assert hub._running == {}


async def test_a_cancelled_execution_says_why_after_a_progress_report(
    hub, records, scripted, monkeypatch
) -> None:
    """#35 3: ``tasks/cancel`` cancels the execution, not ``Hub.cancel``: the cleanup
    writes the reason over the last progress text."""
    reported = asyncio.Event()
    scripted.gate = asyncio.Event()

    async def send(agent: Any, task: Any, text: str, *, progress: Any = None) -> Any:
        scripted.sent.append(text)
        await progress("a partial message")
        reported.set()
        return await scripted._next()

    monkeypatch.setattr(scripted, "send", send)
    record = await new_task(hub)
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=path_a(record.task_id))
    )
    await asyncio.wait_for(reported.wait(), ENDS)
    progressed = await records.get(DEFAULT_TENANT, record.task_id)
    assert progressed is not None and progressed.status_message == "a partial message"
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.CANCELLED
    assert stored.status_message == "cancelled by the caller"
    assert stored.runner_key is None


async def test_a_path_a_turn_that_ends_is_its_result(hub, records, scripted) -> None:
    """The listener changes nothing for a turn nobody cancels."""
    scripted.results = [completed("done")]
    record = await new_task(hub)
    done = await asyncio.wait_for(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=path_a(record.task_id)),
        ENDS,
    )
    assert done.state == TaskState.COMPLETED
    assert done.runner_key is None
    assert scripted.cancelled == []
    assert hub._running == {}


async def test_a_raising_backend_on_path_a_fails_the_task(hub, scripted) -> None:
    """A backend's exception is the turn's failure, never an exception group."""
    scripted.raises = RuntimeError("boom")
    record = await new_task(hub)
    done = await asyncio.wait_for(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=path_a(record.task_id)),
        ENDS,
    )
    assert done.state == TaskState.FAILED
    assert done.status_message == "the agent's backend failed (RuntimeError)"


async def test_a_path_a_turn_that_finds_its_task_gone_is_not_found(
    hub, records, monkeypatch
) -> None:
    """An exception from the store is raised as it is, not as an exception group."""
    record = await new_task(hub)
    real = records.update
    calls: list[int] = []

    async def update(tenant: str, task_id: str, change: Any) -> TaskRecord | None:
        calls.append(1)
        if len(calls) == 2:  # the mark, after the claim
            return None
        return await real(tenant, task_id, change)

    monkeypatch.setattr(records, "update", update)
    with pytest.raises(TaskNotFound):
        await asyncio.wait_for(
            hub.run_turn(
                DEFAULT_TENANT, record.task_id, 1, runner=path_a(record.task_id)
            ),
            ENDS,
        )


async def test_another_runners_cancel_is_not_this_turns(hub, scripted, bus_of) -> None:
    """A message on the topic that names another runner leaves this turn going."""
    from kubed.hotline.hub.records import cancel_topic

    scripted.gate = asyncio.Event()
    scripted.results = [completed("done")]
    record = await new_task(hub)
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=path_a(record.task_id))
    )
    await until(lambda: scripted.sent)
    assert (
        await bus_of.publish(
            cancel_topic(DEFAULT_TENANT, record.task_id), "mcp:tsk_other"
        )
        == 1
    )
    await asyncio.sleep(0.05)
    assert not turn.done()
    scripted.gate.set()
    done = await asyncio.wait_for(turn, ENDS)
    assert done.state == TaskState.COMPLETED


@pytest.fixture
async def bus_of(app) -> Bus:
    return await app.resolve(Bus)


# Hub.stop.


@pytest.mark.parametrize("kind", ["docket", "path_a"])
async def test_stop_fails_the_turns_running_here(
    hub, records, scripted, kind: str
) -> None:
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    runner = (
        turn_key(DEFAULT_TENANT, record.task_id, 1)
        if kind == "docket"
        else path_a(record.task_id)
    )
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=runner)
    )
    await until(lambda: scripted.sent)
    await hub.stop()
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.FAILED
    assert stored.status_message == "the server stopped; send again"
    assert stored.runner_key is None
    assert scripted.cancelled == [record.task_id]
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)


@pytest.mark.parametrize("kind", ["docket", "path_a"])
async def test_the_drain_after_stop_leaves_the_task_failed(
    hub, records, scripted, kind: str
) -> None:
    """``stop`` runs before the drain, which cancels the turn: its shielded cleanup
    finds the task terminal and never writes ``cancelled`` over ``failed``."""
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    runner = (
        turn_key(DEFAULT_TENANT, record.task_id, 1)
        if kind == "docket"
        else path_a(record.task_id)
    )
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=runner)
    )
    await until(lambda: scripted.sent)
    await hub.stop()
    stopped = await records.get(DEFAULT_TENANT, record.task_id)
    turn.cancel()  # the drain
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.FAILED
    assert stored.status_message == "the server stopped; send again"
    assert stored == stopped, "the cleanup wrote nothing"
    assert hub._running == {}


async def test_stop_leaves_a_task_it_no_longer_holds(hub, records, scripted) -> None:
    """A task cancelled meanwhile is not this runner's to fail."""
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    turn = asyncio.ensure_future(
        hub.run_turn(
            DEFAULT_TENANT,
            record.task_id,
            1,
            runner=turn_key(DEFAULT_TENANT, record.task_id, 1),
        )
    )
    await until(lambda: scripted.sent)
    await records.update(
        DEFAULT_TENANT,
        record.task_id,
        lambda old: old.model_copy(update={"state": TaskState.CANCELLED}),
    )
    await hub.stop()
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.CANCELLED
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)


async def test_stop_with_nothing_running_does_nothing(hub, scripted) -> None:
    await hub.stop()
    assert scripted.cancelled == []


@pytest.mark.parametrize("kind", ["docket", "path_a"])
async def test_a_turn_claimed_after_stop_fails_when_drained(
    hub, records, scripted, kind: str
) -> None:
    """#35 5: ``stop`` already went through the turns running here, so a turn
    claimed after it is failed by the drain's cancel, with STA-14's reason."""
    scripted.gate = asyncio.Event()
    await hub.stop()
    record = await new_task(hub)
    runner = (
        turn_key(DEFAULT_TENANT, record.task_id, 1)
        if kind == "docket"
        else path_a(record.task_id)
    )
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=runner)
    )
    await until(lambda: scripted.sent)
    turn.cancel()  # the drain
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.FAILED
    assert stored.status_message == "the server stopped; send again"
    assert stored.runner_key is None
    assert scripted.cancelled == [record.task_id]


async def test_stop_logs_and_never_raises(
    hub, records, scripted, monkeypatch, caplog
) -> None:
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    turn = asyncio.ensure_future(
        hub.run_turn(
            DEFAULT_TENANT,
            record.task_id,
            1,
            runner=turn_key(DEFAULT_TENANT, record.task_id, 1),
        )
    )
    await until(lambda: scripted.sent)

    async def refuse(agent: Any, task: Any) -> None:
        raise RuntimeError("the backend is down")

    monkeypatch.setattr(scripted, "cancel", refuse)
    with caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"):
        await hub.stop()
    assert "RuntimeError: the backend is down" in caplog.text
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None and stored.state == TaskState.FAILED
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)


async def test_a_new_task_after_a_cancel_starts_on_the_context(hub) -> None:
    """A cancelled task frees its conversation."""
    record = await new_task(hub)
    await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    follow = await hub.accept(
        DEFAULT_TENANT,
        "default/alice",
        SendRequest(to="assistant", message="again", context_id=record.context_id),
    )
    assert follow.record.task_id != record.task_id


# What a cancelled turn leaves behind.


def after_the_claim(
    monkeypatch: pytest.MonkeyPatch, records: TaskRecords, then: Any
) -> list[bool]:
    """Runs ``then(task_id)`` once, right after the write that claims the task."""
    real = records.update
    fired: list[bool] = []

    async def update(tenant: str, task_id: str, change: Any) -> TaskRecord | None:
        stored = await real(tenant, task_id, change)
        if (
            not fired
            and stored is not None
            and stored.state == TaskState.WORKING
            and stored.runner_key is not None
        ):
            fired.append(True)
            await then(task_id)
        return stored

    monkeypatch.setattr(records, "update", update)
    return fired


@pytest.mark.parametrize("kind", ["docket", "path_a"])
async def test_a_task_cancelled_before_its_send_releases_the_runner(
    hub, records, scripted, monkeypatch, kind: str
) -> None:
    """The runner clears its own key, even when the cancel came before the send."""
    record = await new_task(hub)
    runner = (
        turn_key(DEFAULT_TENANT, record.task_id, 1)
        if kind == "docket"
        else path_a(record.task_id)
    )
    fired = after_the_claim(
        monkeypatch,
        records,
        lambda task_id: hub.cancel(DEFAULT_TENANT, "default/alice", task_id),
    )
    done = await asyncio.wait_for(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=runner), ENDS
    )
    assert fired
    assert scripted.sent == []
    assert done.state == TaskState.CANCELLED
    assert done.runner_key is None
    assert await records.get(DEFAULT_TENANT, record.task_id) == done


async def test_a_redelivered_turn_cancelled_before_it_fails_releases_the_runner(
    hub, records, scripted, monkeypatch
) -> None:
    """STA-11's guard finds the cancel first: it fails nothing, and clears the key."""
    record = await new_task(hub)
    key = turn_key(DEFAULT_TENANT, record.task_id, 1)
    await records.update(
        DEFAULT_TENANT,
        record.task_id,
        lambda old: old.model_copy(
            update={
                "state": TaskState.WORKING,
                "turn": 1,
                "runner_key": key,
                "backend_state": {"sent_turn": 1},
            }
        ),
    )
    after_the_claim(
        monkeypatch,
        records,
        lambda task_id: hub.cancel(DEFAULT_TENANT, "default/alice", task_id),
    )
    done = await hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=key)
    assert done.state == TaskState.CANCELLED
    assert done.status_message == "cancelled by the caller"
    assert done.runner_key is None


async def test_a_result_after_a_cancel_releases_the_runner(
    hub, records, scripted
) -> None:
    """Docket's cancel never reached the turn: the result is refused, and the
    runner still clears its key."""
    scripted.gate = asyncio.Event()
    scripted.results = [completed("too late")]
    record = await new_task(hub)
    turn = asyncio.ensure_future(
        hub.run_turn(
            DEFAULT_TENANT,
            record.task_id,
            1,
            runner=turn_key(DEFAULT_TENANT, record.task_id, 1),
        )
    )
    await until(lambda: scripted.sent)
    await hub.cancel(
        DEFAULT_TENANT, "default/alice", record.task_id
    )  # FakeDocket runs nothing to cancel
    scripted.gate.set()
    done = await asyncio.wait_for(turn, ENDS)
    assert done.state == TaskState.CANCELLED
    assert done.runner_key is None
    assert [m.role for m in done.messages] == ["user"]


@pytest.mark.parametrize("how", ["execution", "bus"])
async def test_a_cursor_the_backend_answered_survives_a_cancel(
    hub, hub2, records, scripted, monkeypatch, racy, how: str
) -> None:
    """Once the backend has answered, its conversation moved: a cancel delivered
    while the cursor is being written still lets it land, and the task ends
    cancelled. ``racy``: the store yields after the shield, where the cancel is
    delivered."""
    import anyio

    scripted.results = [completed(cursor="r2")]
    record = await new_task(hub)
    writing = asyncio.Event()
    gate = asyncio.Event()
    real = records.set_cursor

    async def slow(*args: Any, **kwargs: Any) -> None:
        writing.set()
        await gate.wait()
        await real(*args, **kwargs)

    monkeypatch.setattr(records, "set_cursor", slow)
    if how == "bus":
        turn = asyncio.ensure_future(
            hub.run_turn(
                DEFAULT_TENANT, record.task_id, 1, runner=path_a(record.task_id)
            )
        )
        await asyncio.wait_for(writing.wait(), ENDS)
        await hub2.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
        await asyncio.sleep(0.05)  # the listener cancels the send's scope
        gate.set()
        done = await asyncio.wait_for(turn, ENDS)
    else:
        with anyio.CancelScope() as scope:

            async def cancel_while_writing() -> None:
                await writing.wait()
                scope.cancel()
                await asyncio.sleep(0.05)
                gate.set()

            watcher = asyncio.ensure_future(cancel_while_writing())
            await hub.run_turn(
                DEFAULT_TENANT,
                record.task_id,
                1,
                runner=turn_key(DEFAULT_TENANT, record.task_id, 1),
            )
        await watcher
        assert scope.cancelled_caught
        done = await records.get(DEFAULT_TENANT, record.task_id)
    ctx = await records.context(
        DEFAULT_TENANT, "default/alice", "assistant", record.context_id
    )
    assert ctx is not None and ctx.backend_cursor == "r2"
    assert done is not None
    assert done.state == TaskState.CANCELLED
    assert done.runner_key is None
    assert [m.role for m in done.messages] == ["user"], "the result isn't applied"


# A path A execution cancelled before its claim (#35 2).


class Background:
    """Stands for an MCP task's ``Context``: path A, and nothing reported."""

    is_background_task = True
    # A call's first leg: nothing asked yet (MCP-15).
    task_id = "mcp-task-1"
    request_state = None
    input_responses = None

    async def report_progress(self, *args: Any, **kwargs: Any) -> None:
        return None


def path_a_send(hub: Hub, **request: Any) -> asyncio.Future[Any]:
    """``deliver``'s path A for alice, scheduled as the worker runs it."""
    from kubed.hotline.caller import Caller
    from kubed.hotline.mcp.tools import deliver

    return asyncio.ensure_future(
        deliver(
            hub,
            Caller(agent="alice", tenant=DEFAULT_TENANT),
            Background(),  # type: ignore[arg-type]
            SendRequest(to="assistant", **request),
            wait_seconds=None,
            via="send_message",
        )
    )


async def only(hub: Hub) -> TaskRecord:
    page = await hub.list_tasks(
        DEFAULT_TENANT, "default/alice", TaskQuery(agent="assistant")
    )
    [record] = page.tasks
    return record


async def test_a_path_a_execution_cancelled_after_accept_is_cancelled(
    hub, records, scripted, monkeypatch
) -> None:
    """Cancelled between ``accept`` and the claim, the task would stay submitted and
    keep its conversation busy: it ends cancelled, and nothing was sent."""
    scripted.results = [completed()]
    reached = asyncio.Event()

    async def run_turn(*args: Any, **kwargs: Any) -> TaskRecord:
        reached.set()
        await asyncio.Event().wait()  # cancelled here, before any claim
        raise AssertionError("unreachable")

    monkeypatch.setattr(hub, "run_turn", run_turn)
    send = path_a_send(hub, message="hi")
    await asyncio.wait_for(reached.wait(), ENDS)
    send.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(send, ENDS)
    stored = await only(hub)
    assert stored.state == TaskState.CANCELLED
    assert stored.status_message == "cancelled by the caller"
    assert stored.runner_key is None
    assert scripted.sent == []
    follow = await hub.accept(
        DEFAULT_TENANT,
        "default/alice",
        SendRequest(to="assistant", message="again", context_id=stored.context_id),
    )
    assert follow.record.task_id != stored.task_id


async def test_a_path_a_execution_cancelled_on_its_claim_is_cancelled(
    hub, records, scripted, monkeypatch, racy
) -> None:
    """The claim is written, then the cancel lands on the same store call: the task
    would stay working under ``mcp:<id>``. It ends cancelled, its key cleared."""
    scripted.results = [completed()]
    send: asyncio.Future[Any] | None = None

    async def cancel_now(task_id: str) -> None:
        assert send is not None
        send.cancel()
        await asyncio.sleep(0)  # delivered here, inside the claim's store call

    fired = after_the_claim(monkeypatch, records, cancel_now)
    send = path_a_send(hub, message="hi")
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(send, ENDS)
    assert fired
    stored = await only(hub)
    assert stored.state == TaskState.CANCELLED
    assert stored.status_message == "cancelled by the caller"
    assert stored.runner_key is None
    assert scripted.sent == []
    assert hub._running == {}
    follow = await hub.accept(
        DEFAULT_TENANT,
        "default/alice",
        SendRequest(to="assistant", message="again", context_id=stored.context_id),
    )
    assert follow.record.task_id != stored.task_id


async def test_abandon_leaves_a_turn_another_request_started(hub, records) -> None:
    """An abandoned path A answer never cancels a turn whose latest user message is
    another request's, nor a task another runner holds, nor a finished one."""
    record = await new_task(hub)
    first = record.messages[0].message_id
    assert (
        await hub.abandon(
            DEFAULT_TENANT, record.task_id, "mcp:tsk_x", message_id="msg_other"
        )
        is None
    )
    await held(records, record.task_id, "mcp:tsk_y")
    assert (
        await hub.abandon(DEFAULT_TENANT, record.task_id, "mcp:tsk_x", message_id=first)
        is None
    )
    assert (
        await hub.abandon(DEFAULT_TENANT, "tsk_missing", "mcp:tsk_x", message_id=first)
        is None
    )
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert (stored.state, stored.runner_key) == (TaskState.WORKING, "mcp:tsk_y")
    ended = await hub.abandon(
        DEFAULT_TENANT, record.task_id, "mcp:tsk_y", message_id=first
    )
    assert ended is not None
    assert (ended.state, ended.runner_key) == (TaskState.CANCELLED, None)
    assert ended.status_message == "cancelled by the caller"
    assert (
        await hub.abandon(DEFAULT_TENANT, record.task_id, "mcp:tsk_y", message_id=first)
        is None
    )


@pytest.mark.parametrize("end", ["cancel", "abandon", "withdraw", "execution"])
async def test_a_senders_own_end_is_never_mailed(
    hub, records, scripted, end: str
) -> None:
    """MAIL-34: a task its sender ends records that end as told in the write that
    makes it, so it is never mailed, though a call returned it working. The
    ``execution`` case is MCP-17's ``tasks/cancel`` of a running path A turn: its
    runner's cleanup (``_cancelled``) writes the end."""
    record = await new_task(hub)
    runner = path_a(record.task_id)

    async def returned() -> None:
        await records.returned(
            DEFAULT_TENANT, "default/alice", record.task_id, TaskState.WORKING, 1
        )

    if end == "execution":
        scripted.gate = asyncio.Event()

        async def sent() -> None:
            await until(lambda: scripted.sent, timeout=ENDS)
            await returned()

        await cut_once(
            lambda: hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=runner),
            sent,
        )
    else:
        await held(records, record.task_id, runner)
        await returned()
        if end == "cancel":
            await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
        elif end == "abandon":
            first = record.messages[0].message_id
            await hub.abandon(DEFAULT_TENANT, record.task_id, runner, message_id=first)
        else:
            await hub.withdraw(DEFAULT_TENANT, "default/alice", record.task_id)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert (stored.state, stored.told) == (TaskState.CANCELLED, "cancelled:1")
    assert await records.outcomes(DEFAULT_TENANT, "default/alice") == []


@pytest.mark.parametrize("runner", ["mcp:tsk_y", None])
async def test_abandon_leaves_a_turn_already_sent(hub, records, runner) -> None:
    """Fix round 1: once our turn is marked sent, what the backend did is unknown.
    That task stays STA-11's (failed on redelivery) or the caller's cancel."""
    record = await new_task(hub)
    first = record.messages[0].message_id
    sent = await records.update(
        DEFAULT_TENANT,
        record.task_id,
        lambda old: old.model_copy(
            update={
                "state": TaskState.WORKING,
                "turn": 1,
                "runner_key": runner,
                "backend_state": {"sent_turn": 1},
            }
        ),
    )
    assert (
        await hub.abandon(DEFAULT_TENANT, record.task_id, "mcp:tsk_y", message_id=first)
        is None
    )
    assert await records.get(DEFAULT_TENANT, record.task_id) == sent


async def test_a_failing_abandon_never_replaces_the_cancellation(
    hub, records, scripted, monkeypatch, caplog
) -> None:
    """The cleanup is best effort: its failure is logged, redacted, and the
    execution still ends cancelled."""
    reached = asyncio.Event()

    async def run_turn(*args: Any, **kwargs: Any) -> TaskRecord:
        reached.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def abandon(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("redis://user:hunter2@store.example.com is down")

    monkeypatch.setattr(hub, "run_turn", run_turn)
    monkeypatch.setattr(hub, "abandon", abandon)
    send = path_a_send(hub, message="hi")
    await asyncio.wait_for(reached.wait(), ENDS)
    with caplog.at_level(logging.WARNING):
        send.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(send, ENDS)
    assert "RuntimeError" in caplog.text
    assert "hunter2" not in caplog.text


async def test_abandon_while_stopping_fails_with_sta_14s_reason(hub) -> None:
    """The drain cancels a path A execution before its claim: as for a claimed
    turn, the server stopped, not the caller."""
    record = await new_task(hub)
    await hub.stop()
    ended = await hub.abandon(
        DEFAULT_TENANT,
        record.task_id,
        "mcp:tsk_x",
        message_id=record.messages[0].message_id,
    )
    assert ended is not None
    assert (ended.state, ended.status_message) == (
        TaskState.FAILED,
        "the server stopped; send again",
    )


async def test_a_path_a_answer_cancelled_before_its_claim_is_cancelled(
    hub, records, scripted, monkeypatch
) -> None:
    """Fix round 1: an approval answered through ``deliver`` as an MCP task, its
    execution cancelled after the answer's take and before the claim, ends
    cancelled with nothing sent."""
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1"))
    ]
    record = await new_task(hub)
    asked = await hub.run_turn(
        DEFAULT_TENANT,
        record.task_id,
        1,
        runner=turn_key(DEFAULT_TENANT, record.task_id, 1),
    )
    assert asked.state == TaskState.INPUT_REQUIRED
    reached = asyncio.Event()
    real_accept = hub.accept

    async def accept(*args: Any, **kwargs: Any) -> Any:
        taken = await real_accept(*args, **kwargs)
        assert taken.record.state == TaskState.WORKING, "the answer was taken"
        reached.set()
        await asyncio.Event().wait()  # cancelled here, before the claim
        raise AssertionError("unreachable")

    monkeypatch.setattr(hub, "accept", accept)
    send = path_a_send(
        hub, task_id=record.task_id, inputs={"in_1": True}, message="go ahead"
    )
    await asyncio.wait_for(reached.wait(), ENDS)
    send.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(send, ENDS)
    stored = await records.get(DEFAULT_TENANT, record.task_id)
    assert stored is not None
    assert stored.state == TaskState.CANCELLED
    assert stored.status_message == "cancelled by the caller"
    assert stored.runner_key is None
    assert scripted.answered == []
    assert scripted.sent == ["hello"], "only the first turn was sent"
    assert stored.pending_inputs == []
    assert TaskView.of(stored, agent="echo").pending_inputs == []


# A path B hang-up (#42).


def hung_up(
    monkeypatch: pytest.MonkeyPatch,
    hub: Hub,
    at: str = "start",
    *,
    first: Callable[[str, int], Awaitable[Any]] | None = None,
) -> asyncio.Event:
    """Where a path B send's caller hangs up: in ``hub.start``, or with
    ``at="create"`` in the first ``create`` or ``update`` of the hub's records, right
    after its real write. There the send sets the event this returns, then awaits
    until it is cancelled. In ``start``, ``first(task_id, turn)`` runs before."""
    reached = asyncio.Event()

    async def hang() -> None:
        reached.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    if at == "start":

        async def start(tenant: str, task_id: str, turn: int) -> str:
            if first is not None:
                await first(task_id, turn)
            await hang()
            raise AssertionError("unreachable")

        monkeypatch.setattr(hub, "start", start)
        return reached
    assert at == "create"
    records = hub._records
    for name in ("create", "update"):
        real = getattr(records, name)

        async def call(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
            stored = await _real(*args, **kwargs)
            if not reached.is_set():
                await hang()
            return stored

        monkeypatch.setattr(records, name, call)
    return reached


def path_b_send(hub: Hub, **request: Any) -> asyncio.Future[TaskRecord]:
    """alice's plain send, as A2A and MCP without tasks make it (path B)."""
    return asyncio.ensure_future(
        hub.send(
            DEFAULT_TENANT,
            "default/alice",
            SendRequest(to="assistant", **request),
            wait=0,
        )
    )


async def hang_up(send: asyncio.Future[Any], reached: asyncio.Event) -> None:
    """The caller hangs up once the send is ``reached``: it ends cancelled."""
    await asyncio.wait_for(reached.wait(), ENDS)
    send.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(send, ENDS)


async def asking_task(hub: Hub, scripted: Any) -> TaskRecord:
    """alice's task, waiting on input ``in_1``."""
    scripted.results = [
        TurnResult(state=TaskState.INPUT_REQUIRED, pending_inputs=pending("in_1"))
    ]
    record = await new_task(hub, "hi")
    asked = await hub.run_turn(
        DEFAULT_TENANT,
        record.task_id,
        1,
        runner=turn_key(DEFAULT_TENANT, record.task_id, 1),
    )
    assert asked.state == TaskState.INPUT_REQUIRED
    return asked


async def assert_free(hub: Hub, context_id: str, task_id: str) -> None:
    """A new message on the conversation is accepted, as its own task."""
    follow = await hub.accept(
        DEFAULT_TENANT,
        "default/alice",
        SendRequest(to="assistant", message="again", context_id=context_id),
    )
    assert follow.record.task_id != task_id


async def test_a_new_task_hung_up_before_its_queue_is_cancelled(
    hub, records, scripted, docket, monkeypatch, racy
) -> None:
    """A cancel before the turn is queued would leave the task submitted, holding
    its conversation: it ends cancelled, and nothing is queued or sent."""
    reached = hung_up(monkeypatch, hub)
    await hang_up(path_b_send(hub, message="hi"), reached)
    stored = await only(hub)
    assert stored.state == TaskState.CANCELLED
    assert stored.status_message == "cancelled by the caller"
    assert stored.runner_key is None
    assert scripted.sent == []
    assert docket.added == []
    await assert_free(hub, stored.context_id, stored.task_id)


@pytest.mark.parametrize("kind", ["new", "answer"])
async def test_a_task_hung_up_inside_its_create_is_cancelled(
    hub, records, scripted, docket, monkeypatch, racy, kind: str
) -> None:
    """The cancel lands inside ``accept``'s own write (``_open``'s create, or
    ``_answer``'s take), once it is stored: the send still knows its task and its
    message, and ends it."""
    if kind == "answer":
        asked = await asking_task(hub, scripted)
        request: dict[str, Any] = {
            "task_id": asked.task_id,
            "inputs": {"in_1": True},
        }
    else:
        request = {"message": "hi"}
    reached = hung_up(monkeypatch, hub, "create")
    await hang_up(path_b_send(hub, **request), reached)
    stored = await only(hub)
    assert stored.state == TaskState.CANCELLED
    assert stored.status_message == "cancelled by the caller"
    assert stored.runner_key is None
    assert scripted.sent == ([] if kind == "new" else ["hi"])
    assert scripted.answered == []
    # The asking turn armed its input timeout (STA-16); no turn was queued.
    assert [key for key, _ in docket.added if ":input:" not in key] == []
    await assert_free(hub, stored.context_id, stored.task_id)


async def test_a_hung_up_answer_is_cancelled_and_its_conversation_free(
    hub, records, scripted, docket, monkeypatch, racy
) -> None:
    """Review Focus 3: the answer was taken, then its caller hung up before the
    turn was queued. The task ends cancelled, the same answer again finds it
    finished, and the conversation takes a new message."""
    asked = await asking_task(hub, scripted)
    reached = hung_up(monkeypatch, hub)
    send = path_b_send(hub, task_id=asked.task_id, inputs={"in_1": True})
    await hang_up(send, reached)
    stored = await records.get(DEFAULT_TENANT, asked.task_id)
    assert stored is not None
    assert stored.state == TaskState.CANCELLED
    assert stored.status_message == "cancelled by the caller"
    assert stored.pending_inputs == []
    assert TaskView.of(stored, agent="echo").pending_inputs == []
    assert stored.runner_key is None
    assert scripted.answered == []
    with pytest.raises(TaskTerminal):
        await hub.accept(
            DEFAULT_TENANT,
            "default/alice",
            SendRequest(to="assistant", task_id=asked.task_id, inputs={"in_1": True}),
        )
    await assert_free(hub, stored.context_id, stored.task_id)


async def test_a_hang_up_after_the_claim_leaves_the_turn_running(
    hub, records, scripted, docket, monkeypatch, racy
) -> None:
    """Review Focus 2: a worker claimed the turn before the caller hung up. The
    hang-up's cleanup writes nothing, and the turn runs to completion."""
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]
    real_start = hub.start
    ids: list[str] = []

    async def claimed(task_id: str, turn: int) -> None:
        ids.append(task_id)
        await real_start(DEFAULT_TENANT, task_id, turn)

        async def runs() -> bool:
            record = await records.get(DEFAULT_TENANT, task_id)
            return record is not None and record.runner_key == turn_key(
                DEFAULT_TENANT, task_id, 1
            )

        await until(runs, timeout=ENDS)

    reached = hung_up(monkeypatch, hub, first=claimed)
    await hang_up(path_b_send(hub, message="hi"), reached)
    [task_id] = ids
    key = turn_key(DEFAULT_TENANT, task_id, 1)
    stored = await records.get(DEFAULT_TENANT, task_id)
    assert stored is not None
    assert (stored.state, stored.runner_key) == (TaskState.WORKING, key)
    scripted.gate.set()
    await asyncio.wait_for(docket.tasks[key], ENDS)
    done = await records.get(DEFAULT_TENANT, task_id)
    assert done is not None
    assert done.state == TaskState.COMPLETED
    assert done.runner_key is None
    assert scripted.sent == ["hi"]


async def test_a_hang_up_while_it_waits_mails_the_end(
    hub, records, scripted, docket
) -> None:
    """MAIL-34: the caller hung up while it waited on its running turn. The task runs
    on, recorded as returned as it was then, so its end, which no call returned, is
    mailed once."""
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed()]
    ids: list[str] = []

    async def sent() -> None:
        await until(lambda: scripted.sent == ["hi"], timeout=ENDS)

    await cut_once(
        lambda: hub.send(
            DEFAULT_TENANT,
            "default/alice",
            SendRequest(to="assistant", message="hi"),
            wait=ENDS,
            accepted=lambda record: ids.append(record.task_id),
        ),
        sent,
    )
    [task_id] = ids
    cut = await records.get(DEFAULT_TENANT, task_id)
    assert cut is not None and cut.told == "submitted:0"
    scripted.gate.set()
    await asyncio.wait_for(docket.tasks[turn_key(DEFAULT_TENANT, task_id, 1)], ENDS)
    done = await records.get(DEFAULT_TENANT, task_id)
    assert done is not None and done.told == "completed:1"
    assert await records.outcome_ids(DEFAULT_TENANT, "default/alice") == [task_id]


async def test_an_answer_returned_before_its_claim_mails_its_end(
    hub, records, scripted
) -> None:
    """MAIL-34: a door returned an answered task before a worker claimed its turn:
    ``working``, still at the asking turn. Its end, at the answer's turn, which no
    call returned, is mailed once."""
    asked = await asking_task(hub, scripted)
    scripted.results = [completed()]
    answered = await hub.send(
        DEFAULT_TENANT,
        "default/alice",
        SendRequest(to="assistant", task_id=asked.task_id, inputs={"in_1": True}),
        wait=0,
    )
    assert (answered.state, answered.turn) == (TaskState.WORKING, 1)
    await hub.returned(DEFAULT_TENANT, "default/alice", answered)
    key = turn_key(DEFAULT_TENANT, asked.task_id, 2)
    done = await hub.run_turn(DEFAULT_TENANT, asked.task_id, 2, runner=key)
    assert (done.state, done.turn) == (TaskState.COMPLETED, 2)
    assert await records.outcome_ids(DEFAULT_TENANT, "default/alice") == [asked.task_id]


async def test_a_queued_turn_after_a_hang_up_sends_nothing(
    hub, records, scripted, docket, monkeypatch, racy
) -> None:
    """The enqueue landed, then the caller hung up: the task ends cancelled, and the
    queued turn's claim finds it so and sends nothing."""
    scripted.results = [completed()]
    real_start = hub.start

    async def queued(task_id: str, turn: int) -> None:
        await real_start(DEFAULT_TENANT, task_id, turn)

    reached = hung_up(monkeypatch, hub, first=queued)
    await hang_up(path_b_send(hub, message="hi"), reached)
    stored = await only(hub)
    assert stored.state == TaskState.CANCELLED
    key = turn_key(DEFAULT_TENANT, stored.task_id, 1)
    assert [k for k, _ in docket.added] == [key]
    after = await hub.run_turn(DEFAULT_TENANT, stored.task_id, 1, runner=key)
    assert after.state == TaskState.CANCELLED
    assert after.runner_key is None
    assert scripted.sent == []


async def test_a_hang_up_while_stopping_fails_with_sta_14s_reason(
    hub, records, scripted, monkeypatch, racy
) -> None:
    """The drain hangs up a send before its turn is queued: the server stopped, not
    the caller."""
    reached = hung_up(monkeypatch, hub)
    send = path_b_send(hub, message="hi")
    await asyncio.wait_for(reached.wait(), ENDS)
    await hub.stop()
    send.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(send, ENDS)
    stored = await only(hub)
    assert (stored.state, stored.status_message) == (
        TaskState.FAILED,
        "the server stopped; send again",
    )
    assert stored.runner_key is None
    assert scripted.sent == []


async def test_a_failing_hang_up_cleanup_never_replaces_the_cancellation(
    hub, records, scripted, monkeypatch, caplog, racy
) -> None:
    """The cleanup is best effort: its failure is logged, redacted, and the send
    still ends cancelled."""
    reached = hung_up(monkeypatch, hub)
    send = path_b_send(hub, message="hi")
    await asyncio.wait_for(reached.wait(), ENDS)

    async def down(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("redis://user:hunter2@store.example.com is down")

    monkeypatch.setattr(records, "update", down)
    with caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"):
        send.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(send, ENDS)
    assert "RuntimeError" in caplog.text
    assert "hunter2" not in caplog.text


# A send cancelled between its context claim and its create (#51).


def hung_on_claim(
    monkeypatch: pytest.MonkeyPatch, records: TaskRecords, *, written: bool = True
) -> asyncio.Event:
    """Where a send's caller hangs up inside ``_open``: in its first
    ``claim_context``, right after the claim is written and before the task is
    created, or with ``written=False`` before the claim is. There the send sets the
    event this returns, then awaits until it is cancelled. Later claims are real."""
    reached = asyncio.Event()
    real = records.claim_context

    async def claim_context(*args: Any, **kwargs: Any) -> bool:
        if reached.is_set():
            return await real(*args, **kwargs)
        if written:
            assert await real(*args, **kwargs)
        reached.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(records, "claim_context", claim_context)
    return reached


def sending(hub: Hub, path: str, **request: Any) -> Callable[[], Awaitable[Any]]:
    """alice's send on ``path``: ``deliver`` as an MCP task (a), or ``Hub.send`` (b)."""
    from kubed.hotline.caller import Caller
    from kubed.hotline.mcp.tools import deliver

    if path == "a":
        return lambda: deliver(
            hub,
            Caller(agent="alice", tenant=DEFAULT_TENANT),
            Background(),  # type: ignore[arg-type]
            SendRequest(to="assistant", **request),
            wait_seconds=None,
            via="send_message",
        )
    return lambda: hub.send(
        DEFAULT_TENANT, "default/alice", SendRequest(to="assistant", **request), wait=0
    )


async def hang_up_level(send: Callable[[], Awaitable[Any]], reached: asyncio.Event):
    """The caller hangs up once the send is ``reached``, as anyio cancels: the scope
    stays cancelled, so every unshielded await of the cleanup is cancelled too. The
    send must end by its cancellation, never by an error of its own."""
    ended: list[str] = []

    async def run() -> None:
        try:
            await send()
        except anyio.get_cancelled_exc_class():
            ended.append("cancelled")
            raise
        ended.append("returned")

    with anyio.fail_after(ENDS):
        async with anyio.create_task_group() as group:
            group.start_soon(run)
            await reached.wait()
            group.cancel_scope.cancel()
    assert ended == ["cancelled"]


async def cut_once(
    send: Callable[[], Awaitable[Any]], reached: Callable[[], Awaitable[None]]
) -> None:
    """``hang_up_level`` once ``reached()`` returns. A bare ``task.cancel()`` can be
    lost on 3.11, where redis-py's ``asyncio.wait_for`` returns a read or write that
    ends as it is cancelled; anyio, as a door's call is cut, cancels again."""
    at = asyncio.Event()

    async def watch() -> None:
        await reached()
        at.set()

    watching = asyncio.ensure_future(watch())
    await hang_up_level(send, at)
    await watching


async def conversation(hub: Hub, records: TaskRecords) -> TaskRecord:
    """alice's completed task: its conversation takes a new message."""
    record = await new_task(hub)
    done = await records.update(
        DEFAULT_TENANT,
        record.task_id,
        lambda old: old.model_copy(update={"state": TaskState.COMPLETED}),
    )
    assert done is not None
    return done


async def on(hub: Hub, context_id: str) -> list[TaskRecord]:
    """The conversation's tasks, newest first."""
    page = await hub.list_tasks(
        DEFAULT_TENANT,
        "default/alice",
        TaskQuery(agent="assistant", context_id=context_id),
    )
    return page.tasks


@pytest.mark.parametrize("path", ["a", "b"])
async def test_a_send_cancelled_after_its_claim_frees_its_conversation(
    hub, records, scripted, docket, monkeypatch, racy, path: str
) -> None:
    """The claim names a task that was never created. The task is created ended, as
    a cancel a moment later leaves it, so the conversation's latest task is one that
    exists (STA-13), and the next message is accepted."""
    first = await conversation(hub, records)
    c = first.context_id
    reached = hung_on_claim(monkeypatch, records)
    await hang_up_level(sending(hub, path, message="hi", context_id=c), reached)
    await assert_free(hub, c, first.task_id)
    _, ended, before = await on(hub, c)
    assert before.task_id == first.task_id
    assert (ended.state, ended.status_message) == (
        TaskState.CANCELLED,
        "cancelled by the caller",
    )
    assert ended.runner_key is None
    assert [m.role for m in ended.messages] == ["user"]
    assert scripted.sent == []
    assert docket.added == []


@pytest.mark.parametrize("path", ["a", "b"])
async def test_a_send_cancelled_before_its_claim_creates_nothing(
    hub, records, scripted, docket, monkeypatch, racy, path: str
) -> None:
    """The claim was never written: the conversation is the earlier task's still,
    and no task is created for the cancelled send."""
    first = await conversation(hub, records)
    c = first.context_id
    reached = hung_on_claim(monkeypatch, records, written=False)
    await hang_up_level(sending(hub, path, message="hi", context_id=c), reached)
    assert [t.task_id for t in await on(hub, c)] == [first.task_id]
    ctx = await records.context(DEFAULT_TENANT, "default/alice", "assistant", c)
    assert ctx is not None
    assert ctx.latest_task_id == first.task_id
    await assert_free(hub, c, first.task_id)


@pytest.mark.parametrize("path", ["a", "b"])
async def test_a_task_made_for_a_cancelled_claim_is_made_ended(
    hub, records, scripted, monkeypatch, racy, path: str
) -> None:
    """The task is created ended, never left to the send's own cleanup: one that
    fails would leave a submitted task holding the conversation for ``task_ttl``."""
    first = await conversation(hub, records)
    c = first.context_id
    reached = hung_on_claim(monkeypatch, records)

    async def down(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the store is down")

    monkeypatch.setattr(records, "update", down)
    await hang_up_level(sending(hub, path, message="hi", context_id=c), reached)
    monkeypatch.undo()
    ended, _ = await on(hub, c)
    assert ended.state == TaskState.CANCELLED
    await assert_free(hub, c, ended.task_id)


async def test_a_send_cancelled_after_its_claim_while_stopping_fails(
    hub, records, scripted, monkeypatch, racy
) -> None:
    """The drain hangs up a send inside its claim: the server stopped, not the
    caller (STA-14)."""
    first = await conversation(hub, records)
    c = first.context_id
    reached = hung_on_claim(monkeypatch, records)
    await hub.stop()
    await hang_up_level(sending(hub, "b", message="hi", context_id=c), reached)
    ended, _ = await on(hub, c)
    assert (ended.state, ended.status_message) == (
        TaskState.FAILED,
        "the server stopped; send again",
    )


async def test_a_failing_claim_cleanup_never_replaces_the_cancellation(
    hub, records, scripted, monkeypatch, caplog, racy
) -> None:
    """The cleanup is best effort: its failure is logged, redacted, and the send
    still ends by its cancellation. The claim is left naming a task nobody creates."""
    first = await conversation(hub, records)
    c = first.context_id
    reached = hung_on_claim(monkeypatch, records)

    async def down(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("redis://user:hunter2@store.example.com is down")

    monkeypatch.setattr(records, "create", down)
    with caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"):
        await hang_up_level(sending(hub, "b", message="hi", context_id=c), reached)
    assert "RuntimeError" in caplog.text
    assert "hunter2" not in caplog.text


# An ended task keeps no pending inputs (the owner's ruling, 12-07).


async def answering(hub: Hub, scripted: Any, runner_of: Any) -> tuple[TaskRecord, str]:
    """alice's task asked ``in_1``, and its answer taken: working, the answer's turn
    not yet run. Returns the task and the runner key for the answer's turn."""
    asked = await asking_task(hub, scripted)
    scripted.gate = asyncio.Event()
    request_id = "tsk_" + "a" * 32
    taken = await hub.accept(
        DEFAULT_TENANT,
        "default/alice",
        SendRequest(to="assistant", task_id=asked.task_id, inputs={"in_1": True}),
        task_id=request_id,
    )
    assert taken.record.state == TaskState.WORKING
    assert [p.input_id for p in taken.record.pending_inputs] == ["in_1"]
    return taken.record, runner_of(request_id)


async def ended_without_inputs(records: TaskRecords, task_id: str, state: Any) -> None:
    """The stored task is in ``state``, and MCP's view lists no pending inputs."""
    stored = await records.get(DEFAULT_TENANT, task_id)
    assert stored is not None
    assert stored.state == state
    assert stored.pending_inputs == []
    view = TaskView.of(stored, agent="echo")
    assert view.state == state
    assert view.pending_inputs == []


@pytest.mark.parametrize("answered", [False, True])
async def test_a_cancelled_task_keeps_no_pending_inputs(
    hub, records, scripted, answered: bool
) -> None:
    """``Hub.cancel`` of a task waiting on input, or one whose answer was taken (and
    so still holds the input it answers for the backend)."""
    if answered:
        record, _ = await answering(hub, scripted, path_a)
    else:
        record = await asking_task(hub, scripted)
    assert [p.input_id for p in record.pending_inputs] == ["in_1"]
    await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    await ended_without_inputs(records, record.task_id, TaskState.CANCELLED)


async def test_an_answer_turn_cancelled_after_its_claim_keeps_no_pending_inputs(
    hub, records, scripted
) -> None:
    """MCP-17: the claimed answer's turn is cancelled while its backend works."""
    record, runner = await answering(hub, scripted, path_a)
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 2, runner=runner)
    )
    await until(lambda: scripted.answered)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)
    await ended_without_inputs(records, record.task_id, TaskState.CANCELLED)


async def test_an_answer_turn_running_at_stop_keeps_no_pending_inputs(
    hub, records, scripted
) -> None:
    """STA-14: the answer's turn is running when the server stops."""
    record, runner = await answering(hub, scripted, path_a)
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 2, runner=runner)
    )
    await until(lambda: scripted.answered)
    await hub.stop()
    await ended_without_inputs(records, record.task_id, TaskState.FAILED)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)
    await ended_without_inputs(records, record.task_id, TaskState.FAILED)


# A store that never answers: every shielded wait on it is bounded (#81).

BOUND = 0.05

UNFREED = "its claimed conversation wasn't freed (timed out)"
UNENDED = "a hung-up send's task wasn't ended (timed out)"
UNARMED = "an unused expiry wasn't cleaned up (timed out)"
UNCLEANED = "a cancelled turn's cleanup failed (timed out)"
UNABANDONED = "a cancelled call's task wasn't abandoned (timed out)"
UNWITHDRAWN = "a cancelled wait's task wasn't cancelled (timed out)"


class Unreachable:
    """A store whose calls never return while ``down``, as a blackholed Redis's don't.
    A wait nothing bounds would hang the run, so after ``ENDS`` the calls fail
    instead, and ``gave_up`` says so."""

    def __init__(self) -> None:
        self.down = False
        self.gave_up = asyncio.Event()

    async def hang(self) -> None:
        await self.gave_up.wait()
        raise ConnectionError("redis://user:hunter2@store.example.com is down")


@pytest.fixture
async def unreachable(store, monkeypatch: pytest.MonkeyPatch):
    """``store``'s ``Unreachable``, up until a test sets ``down``; the bound is
    ``BOUND``."""
    monkeypatch.setattr(cleanup, "CLEANUP_TIMEOUT", BOUND)
    state, real = Unreachable(), store._conn

    async def conn() -> Any:
        if state.down:
            await state.hang()
        return await real()

    monkeypatch.setattr(store, "_conn", conn)
    timer = asyncio.get_running_loop().call_later(ENDS - 2, state.gave_up.set)
    yield state
    timer.cancel()
    assert not state.gave_up.is_set(), "a wait on the store had no bound"


def hang_here(
    monkeypatch: pytest.MonkeyPatch, target: Any, name: str, unreachable: Unreachable
) -> asyncio.Event:
    """Where the caller hangs up: in ``target.name``, which sets the event this
    returns and never answers. The store is unreachable from then on."""
    reached = asyncio.Event()

    async def call(*args: Any, **kwargs: Any) -> Any:
        unreachable.down = True
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(target, name, call)
    return reached


def down_from(
    monkeypatch: pytest.MonkeyPatch, target: Any, name: str, unreachable: Unreachable
) -> asyncio.Event:
    """The store is unreachable from the call of ``target.name`` on, that call
    included. Returns an event set as the call starts."""
    reached, real = asyncio.Event(), getattr(target, name)

    async def call(*args: Any, **kwargs: Any) -> Any:
        unreachable.down = True
        reached.set()
        return await real(*args, **kwargs)

    monkeypatch.setattr(target, name, call)
    return reached


def cleanups(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What each cleanup's warning said, in order. Each names a task, and none quotes
    the store's error."""
    assert "hunter2" not in caplog.text
    said = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert all(text.startswith("task tsk_") for text in said), said
    return [text.partition(": ")[2] for text in said]


@pytest.mark.parametrize(
    ("path", "warned"), [("a", [UNFREED, UNABANDONED]), ("b", [UNFREED, UNENDED])]
)
async def test_a_send_cancelled_on_its_claim_ends_with_the_store_down(
    hub, records, monkeypatch, caplog, unreachable, path: str, warned: list[str]
) -> None:
    reached = hang_here(monkeypatch, records, "claim_context", unreachable)
    await hang_up_level(sending(hub, path, message="hi"), reached)
    assert cleanups(caplog) == warned


async def test_a_mail_cancelled_on_its_claim_ends_with_the_store_down(
    app, hub, records, monkeypatch, caplog, unreachable
) -> None:
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/x")
    reached = hang_here(monkeypatch, records, "claim_context", unreachable)
    request = SendRequest(to="ops/x", message="hi")
    await hang_up_level(
        lambda: hub.send(DEFAULT_TENANT, "default/alice", request, wait=0), reached
    )
    assert cleanups(caplog) == [UNFREED, UNARMED, UNENDED]


async def test_a_send_cancelled_before_its_queue_ends_with_the_store_down(
    hub, monkeypatch, caplog, unreachable
) -> None:
    reached = hang_here(monkeypatch, hub, "start", unreachable)
    await hang_up_level(sending(hub, "b", message="hi"), reached)
    assert cleanups(caplog) == [UNENDED]


@pytest.mark.parametrize("how", ["scope", "task"])
async def test_a_working_turn_cancelled_ends_with_the_store_down(
    hub, scripted, monkeypatch, caplog, unreachable, how: str
) -> None:
    """``task`` is Docket's own cancel, a bare ``Task.cancel()``: the deadline is told
    apart from it, so it is logged, and the cancellation goes on."""
    record = await new_task(hub)
    reached = hang_here(monkeypatch, scripted, "send", unreachable)

    def turn() -> Awaitable[TaskRecord]:
        key = turn_key(DEFAULT_TENANT, record.task_id, 1)
        return hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=key)

    if how == "scope":
        await hang_up_level(turn, reached)
    else:
        await hang_up(asyncio.ensure_future(turn()), reached)
    assert cleanups(caplog) == [UNCLEANED]
    assert hub._running == {}


async def test_a_path_a_turn_cancelled_ends_with_the_store_down(
    hub, scripted, monkeypatch, caplog, unreachable
) -> None:
    reached = hang_here(monkeypatch, scripted, "send", unreachable)
    await hang_up_level(sending(hub, "a", message="hi"), reached)
    assert cleanups(caplog) == [UNCLEANED, UNABANDONED]


async def test_the_hubs_cancel_returns_the_turns_record_with_the_store_down(
    hub, records, scripted, bus_of, monkeypatch, caplog, unreachable
) -> None:
    """The cleanup returns a value, and its deadline must not lose it: the record it
    was given, since the ended one couldn't be written."""
    record = await new_task(hub)
    runner = path_a(record.task_id)
    reached = hang_here(monkeypatch, scripted, "send", unreachable)
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=runner)
    )
    await asyncio.wait_for(reached.wait(), ENDS)
    await bus_of.publish(cancel_topic(DEFAULT_TENANT, record.task_id), runner)
    given = await asyncio.wait_for(turn, ENDS)
    assert (given.task_id, given.state) == (record.task_id, TaskState.WORKING)
    assert cleanups(caplog) == [UNCLEANED]


async def test_a_cancelled_turns_ended_record_outlives_a_hung_backend(
    hub, hub2, records, scripted, monkeypatch, caplog, unreachable
) -> None:
    """The store answers and the backend's cancel doesn't: the task was written, so
    the cleanup's deadline still returns it as stored."""
    scripted.gate = asyncio.Event()
    record = await new_task(hub)

    async def never(*args: Any) -> None:
        await unreachable.hang()

    monkeypatch.setattr(scripted, "cancel", never)
    turn = asyncio.ensure_future(
        hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=path_a(record.task_id))
    )
    await until(lambda: scripted.sent)
    await hub2.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    given = await asyncio.wait_for(turn, ENDS)
    assert (given.state, given.runner_key) == (TaskState.CANCELLED, None)
    assert given == await records.get(DEFAULT_TENANT, record.task_id)
    assert cleanups(caplog) == [UNCLEANED]


async def test_a_path_a_wait_on_mail_cancelled_ends_with_the_store_down(
    app, hub, monkeypatch, caplog, unreachable
) -> None:
    from kubed.hotline.caller import Caller
    from kubed.hotline.mcp.tools import deliver

    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/x")
    reached = hang_here(monkeypatch, hub, "hold", unreachable)
    await hang_up_level(
        lambda: deliver(
            hub,
            Caller(agent="alice", tenant=DEFAULT_TENANT),
            Background(),  # type: ignore[arg-type]
            SendRequest(to="ops/x", message="hi"),
            wait_seconds=None,
            via="send_message",
        ),
        reached,
    )
    assert cleanups(caplog) == [UNWITHDRAWN]


async def test_a_held_mail_send_withdraws_on_a_lost_cancel(
    app, hub, records, monkeypatch
) -> None:
    """``tasks/cancel`` lost below the hold still cancels the task, as the sender's
    own end: nothing is mailed back (MCP-44, MAIL-34)."""
    from kubed.hotline.caller import Caller
    from kubed.hotline.mcp.tools import deliver

    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/x")
    waiting = lost_cancel(records, monkeypatch)
    send = asyncio.ensure_future(
        deliver(
            hub,
            Caller(agent="alice", tenant=DEFAULT_TENANT),
            Background(),  # type: ignore[arg-type]
            SendRequest(to="ops/x", message="hi"),
            wait_seconds=None,
            via="send_message",
        )
    )
    await asyncio.wait_for(waiting.wait(), ENDS)
    send.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(send, ENDS)
    page = await hub.list_tasks(
        DEFAULT_TENANT, "default/alice", TaskQuery(agent="ops/x")
    )
    [stored] = page.tasks
    assert stored.state == TaskState.CANCELLED
    assert stored.told == f"cancelled:{stored.turn}"
    assert await records.outcomes(DEFAULT_TENANT, "default/alice") == []


@pytest.mark.parametrize("at", ["accept", "run_turn"])
async def test_a_resumed_leg_cancelled_ends_with_the_store_down(
    hub, scripted, monkeypatch, caplog, unreachable, at: str
) -> None:
    """The leg ``tasks/update`` re-ran, cancelled as its answer is accepted, or before
    its turn's claim."""
    from kubed.hotline.caller import Caller
    from kubed.hotline.mcp import inputs as forms
    from kubed.hotline.mcp.tools import deliver

    asked = await asking_task(hub, scripted)

    class Resumed(Background):
        request_state = forms.ask(asked, "echo").request_state
        input_responses = {  # noqa: RUF012 - read only
            forms.INPUTS: types.ElicitResult(action="accept", content={"in_1": True})
        }

    reached = hang_here(monkeypatch, hub, at, unreachable)
    await hang_up_level(
        lambda: deliver(
            hub,
            Caller(agent="alice", tenant=DEFAULT_TENANT),
            Resumed(),  # type: ignore[arg-type]
            SendRequest(to="assistant", message="hi"),
            wait_seconds=None,
            via="send_message",
        ),
        reached,
    )
    assert cleanups(caplog) == [UNABANDONED]


# The cursor write: its timeout is a store error, so no result is applied over the
# cursor it left behind.

CURSORS = {
    "set_cursor": completed(cursor="r2"),
    "forget_context": completed(forget_context=True),
}


async def unapplied(records: TaskRecords, task_id: str, runner: str) -> None:
    """The task is as the send left it: working under its runner, with no result."""
    stored = await records.get(DEFAULT_TENANT, task_id)
    assert stored is not None
    assert (stored.state, stored.runner_key) == (TaskState.WORKING, runner)
    assert [m.role for m in stored.messages] == ["user"]


@pytest.mark.parametrize("write", CURSORS)
async def test_a_cursor_write_out_of_time_fails_the_turns_work(
    hub, records, scripted, monkeypatch, unreachable, write: str
) -> None:
    """The result is never applied, and the redelivery fails the task without sending
    again (STA-11)."""
    scripted.results = [CURSORS[write]]
    record = await new_task(hub)
    key = turn_key(DEFAULT_TENANT, record.task_id, 1)
    down_from(monkeypatch, records, write, unreachable)

    def turn() -> Awaitable[TaskRecord]:
        return hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=key)

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(asyncio.ensure_future(turn()), ENDS)
    unreachable.down = False
    await unapplied(records, record.task_id, key)
    again = await turn()
    assert (again.state, again.status_message) == (
        TaskState.FAILED,
        "interrupted by a restart; send again",
    )
    assert scripted.sent == ["hello"]


async def test_a_path_a_cursor_write_out_of_time_names_the_task_to_read(
    hub, records, scripted, monkeypatch, unreachable
) -> None:
    scripted.results = [completed(cursor="r2")]
    down_from(monkeypatch, records, "set_cursor", unreachable)
    with pytest.raises(ToolError) as refused:
        await asyncio.wait_for(path_a_send(hub, message="hi"), ENDS)
    unreachable.down = False
    stored = await only(hub)
    assert "TimeoutError" in str(refused.value)
    assert f"a2a://tasks/{stored.task_id}" in str(refused.value)
    assert stored.state == TaskState.WORKING


async def test_a_path_a_call_hung_up_in_its_cursor_write_ends_cancelled(
    hub, records, scripted, monkeypatch, caplog, unreachable
) -> None:
    """The write's ``TimeoutError`` takes the cancellation's place, so the turn's own
    cleanup is skipped, as for any store error there. The next await raises the
    cancellation again, and the task, already sent, is not abandoned."""
    scripted.results = [completed(cursor="r2")]
    reached = down_from(monkeypatch, records, "set_cursor", unreachable)
    await hang_up_level(sending(hub, "a", message="hi"), reached)
    unreachable.down = False
    assert cleanups(caplog) == [UNABANDONED]
    stored = await only(hub)
    assert stored.runner_key is not None
    await unapplied(records, stored.task_id, stored.runner_key)


@pytest.mark.parametrize("how", ["execution", "bus"])
async def test_a_turn_cancelled_in_its_cursor_write_ends_with_the_store_error(
    hub, records, scripted, bus_of, monkeypatch, caplog, unreachable, how: str
) -> None:
    """The same with nothing awaited after the write: the turn ends with the
    ``TimeoutError``, and a caller's cancel recovers the task."""
    scripted.results = [completed(cursor="r2")]
    record = await new_task(hub)
    key = turn_key(DEFAULT_TENANT, record.task_id, 1)
    runner = key if how == "execution" else path_a(record.task_id)
    reached = down_from(monkeypatch, records, "set_cursor", unreachable)

    async def cancel(scope: anyio.CancelScope) -> None:
        await reached.wait()
        if how == "execution":
            scope.cancel()
        else:
            topic = cancel_topic(DEFAULT_TENANT, record.task_id)
            await bus_of.publish(topic, runner)

    with anyio.CancelScope() as scope:
        canceller = asyncio.ensure_future(cancel(scope))
        with pytest.raises(TimeoutError):
            await hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=runner)
    await canceller
    unreachable.down = False
    assert cleanups(caplog) == []
    await unapplied(records, record.task_id, runner)
    assert hub._running == {}
    cancelled = await hub.cancel(DEFAULT_TENANT, "default/alice", record.task_id)
    assert cancelled.state == TaskState.CANCELLED


# ``stop`` with the store or a backend down: one bound over all of it (STA-14).


async def running(hub: Hub, scripted: Any, count: int) -> dict[str, asyncio.Future]:
    """``count`` turns waiting on their backend, by task id."""
    scripted.gate = asyncio.Event()
    turns = {}
    for _ in range(count):
        record = await new_task(hub)
        key = turn_key(DEFAULT_TENANT, record.task_id, 1)
        turns[record.task_id] = asyncio.ensure_future(
            hub.run_turn(DEFAULT_TENANT, record.task_id, 1, runner=key)
        )
    await until(lambda: len(scripted.sent) == count)
    return turns


async def drained(turns: dict[str, asyncio.Future]) -> None:
    for turn in turns.values():
        turn.cancel()
    await asyncio.wait(turns.values(), timeout=ENDS)


def said_at_stop(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize("written", [0, 2])
async def test_stop_gives_up_its_writes_after_one_bound(
    hub, records, scripted, monkeypatch, caplog, unreachable, written: int
) -> None:
    """The store goes away after ``written`` of sixteen writes: ``stop`` returns after one
    bound, not one a task, and says how many tasks it didn't fail."""
    turns = await running(hub, scripted, 16)
    bound = 0.3  # sixteen are 4.8 s: one a task is told from a slow machine
    monkeypatch.setattr(cleanup, "CLEANUP_TIMEOUT", bound)
    real, wrote = records.update, []

    async def update(*args: Any) -> Any:
        unreachable.down = len(wrote) == written
        stored = await real(*args)
        wrote.append(stored)
        return stored

    monkeypatch.setattr(records, "update", update)
    began = monotonic()
    await hub.stop()
    assert bound * 0.9 <= monotonic() - began < bound * 12
    assert said_at_stop(caplog) == [
        f"the stop ran out of time; running tasks not failed: {16 - written}"
    ]
    unreachable.down = False
    monkeypatch.setattr(records, "update", real)
    states = [(await records.get(DEFAULT_TENANT, task_id)).state for task_id in turns]
    assert states == [TaskState.FAILED] * written + [TaskState.WORKING] * (16 - written)
    await drained(turns)


async def test_stop_fails_every_task_before_it_waits_on_a_backend(
    hub, records, scripted, monkeypatch, caplog, unreachable
) -> None:
    """A backend that never answers its cancel uses up the bound, and no task's write
    is lost to it."""
    turns = await running(hub, scripted, 3)

    async def never(*args: Any) -> None:
        await unreachable.hang()

    with monkeypatch.context() as patched:
        patched.setattr(scripted, "cancel", never)
        await hub.stop()
    assert said_at_stop(caplog) == [
        "the stop ran out of time; running tasks not failed: 0"
    ]
    for task_id in turns:
        stored = await records.get(DEFAULT_TENANT, task_id)
        assert stored is not None and stored.state == TaskState.FAILED
    await drained(turns)


# The bound itself.


async def test_a_cleanup_in_time_is_shielded_and_logs_nothing(caplog) -> None:
    done = []
    with anyio.CancelScope() as scope:
        scope.cancel()
        with cleanup.shielded("it wasn't done", "tsk_1"):
            await asyncio.sleep(0.01)
            done.append(True)
        await asyncio.sleep(0)
        done.append("the cancellation was hidden")
    assert done == [True]
    assert scope.cancelled_caught
    assert caplog.records == []


def test_every_shielded_scope_has_a_bound() -> None:
    """A shielded wait on the store goes through ``cleanup.shielded`` or
    ``anyio.fail_after(..., shield=True)``: nothing else can end one. The backends
    shield HTTP calls, which have their own timeouts."""
    import ast
    from pathlib import Path

    import kubed.hotline.hub as package

    root = Path(package.__file__).parents[1]
    bare = [
        f"{path.relative_to(root)}:{node.lineno}"
        for path in sorted(root.rglob("*.py"))
        if "backends" not in path.relative_to(root).parts
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call)
        and ast.unparse(node.func).endswith("CancelScope")
        and (node.args or node.keywords)
    ]
    assert bare == []
