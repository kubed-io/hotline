"""A caller cancels a task from any replica (STA-13), and a replica that stops fails
the turns it runs (STA-14)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from kubed.mcp.bus import Bus

from kubed.hotline.backends import BackendRegistry
from kubed.hotline.config import HubSettings
from kubed.hotline.domain import (
    SendRequest,
    TaskNotCancelable,
    TaskNotFound,
    TaskRecord,
    TaskState,
)
from kubed.hotline.hub import Directory, Hub, TaskRecords, Turns, turn_key
from tests.fakes import completed, until
from tests.test_hub_turns import new_task

pytestmark = pytest.mark.unit

# The longest a test waits for a turn that should already be ending.
ENDS = 5.0


def path_a(task_id: str) -> str:
    """Path A's runner key (Branch 2): ``mcp:`` and the carried id."""
    return "mcp:" + task_id


async def held(records: TaskRecords, task_id: str, runner: str) -> TaskRecord:
    """The task, set working under ``runner`` as a claim leaves it."""
    record = await records.update(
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
    )
    assert other is not hub
    return other


# Hub.cancel.


async def test_cancel_a_terminal_task_is_refused(hub, records, scripted) -> None:
    scripted.results = [completed()]
    record = await new_task(hub)
    await hub.run_turn(record.task_id, 1, runner=turn_key(record.task_id, 1))
    with pytest.raises(
        TaskNotCancelable, match=rf"^Task '{record.task_id}' is already completed\.$"
    ):
        await hub.cancel("alice", record.task_id)
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.COMPLETED


async def test_cancel_another_callers_task_is_not_found(hub, records) -> None:
    record = await new_task(hub)
    with pytest.raises(TaskNotFound, match=rf"^Task '{record.task_id}' not found\.$"):
        await hub.cancel("bob", record.task_id)
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.SUBMITTED


async def test_cancel_a_missing_task_is_not_found(hub) -> None:
    with pytest.raises(TaskNotFound, match=r"^Task 'tsk_1' not found\.$"):
        await hub.cancel("alice", "tsk_1")


async def test_cancel_reaches_a_docket_runner(hub, records, scripted, docket) -> None:
    record = await new_task(hub)
    key = turn_key(record.task_id, 1)
    await held(records, record.task_id, key)
    cancelled = await hub.cancel("alice", record.task_id)
    assert cancelled.state == TaskState.CANCELLED
    assert cancelled.status_message == "cancelled by the caller"
    assert cancelled.runner_key == key, "the runner clears its own key"
    assert docket.cancelled == [key]
    assert scripted.cancelled == [], "the runner's cleanup tells the backend"
    assert await records.get(record.task_id) == cancelled


async def test_cancel_with_no_runner_cancels_the_backend(
    hub, records, scripted, docket
) -> None:
    record = await new_task(hub)
    cancelled = await hub.cancel("alice", record.task_id)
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
    await hub.cancel("alice", record.task_id)
    after = await hub.run_turn(record.task_id, 1, runner=turn_key(record.task_id, 1))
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
        cancelled = await hub.cancel("alice", record.task_id)
    assert cancelled.state == TaskState.CANCELLED
    assert "RuntimeError: the backend is down" in caplog.text


async def test_a_path_a_runner_nobody_hears_gets_the_backend_cancelled(
    hub, records, scripted
) -> None:
    """The replica that ran it is gone: no listener hears the cancel, so the hub
    tells the backend itself."""
    record = await new_task(hub)
    await held(records, record.task_id, path_a(record.task_id))
    cancelled = await hub.cancel("alice", record.task_id)
    assert cancelled.state == TaskState.CANCELLED
    assert scripted.cancelled == [record.task_id]


# Cancel from any replica (Branch 2).


async def test_a_second_hub_cancels_a_path_a_turn(hub, hub2, records, scripted) -> None:
    """The fork's proof: hub 2 shares only the store and the bus with hub 1, and
    its cancel ends hub 1's turn, which returns the cancelled record."""
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    runner = path_a(record.task_id)
    turn = asyncio.ensure_future(hub.run_turn(record.task_id, 1, runner=runner))
    await until(lambda: scripted.sent)
    await hub2.cancel("alice", record.task_id)
    done = await asyncio.wait_for(turn, ENDS)
    assert done.state == TaskState.CANCELLED
    assert done.status_message == "cancelled by the caller"
    assert done.runner_key is None
    assert scripted.cancelled == [record.task_id]
    assert await records.get(record.task_id) == done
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

    async def update(task_id: str, change: Any) -> TaskRecord | None:
        stored = await real(task_id, change)
        if not fired and stored is not None and "sent_turn" in stored.backend_state:
            fired.append(True)
            await hub2.cancel("alice", task_id)
        return stored

    monkeypatch.setattr(records, "update", update)
    done = await asyncio.wait_for(hub.run_turn(record.task_id, 1, runner=runner), ENDS)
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
        hub.run_turn(record.task_id, 1, runner=path_a(record.task_id))
    )
    await until(lambda: scripted.sent)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)
    stored = await records.get(record.task_id)
    assert stored is not None
    assert stored.state == TaskState.CANCELLED
    assert stored.runner_key is None
    assert scripted.cancelled == [record.task_id]
    assert hub._running == {}


async def test_a_path_a_turn_that_ends_is_its_result(hub, records, scripted) -> None:
    """The listener changes nothing for a turn nobody cancels."""
    scripted.results = [completed("done")]
    record = await new_task(hub)
    done = await asyncio.wait_for(
        hub.run_turn(record.task_id, 1, runner=path_a(record.task_id)), ENDS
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
        hub.run_turn(record.task_id, 1, runner=path_a(record.task_id)), ENDS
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

    async def update(task_id: str, change: Any) -> TaskRecord | None:
        calls.append(1)
        if len(calls) == 2:  # the mark, after the claim
            return None
        return await real(task_id, change)

    monkeypatch.setattr(records, "update", update)
    with pytest.raises(TaskNotFound):
        await asyncio.wait_for(
            hub.run_turn(record.task_id, 1, runner=path_a(record.task_id)), ENDS
        )


async def test_another_runners_cancel_is_not_this_turns(hub, scripted, bus_of) -> None:
    """A message on the topic that names another runner leaves this turn going."""
    from kubed.hotline.hub.records import cancel_topic

    scripted.gate = asyncio.Event()
    scripted.results = [completed("done")]
    record = await new_task(hub)
    turn = asyncio.ensure_future(
        hub.run_turn(record.task_id, 1, runner=path_a(record.task_id))
    )
    await until(lambda: scripted.sent)
    assert await bus_of.publish(cancel_topic(record.task_id), "mcp:tsk_other") == 1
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
    runner = turn_key(record.task_id, 1) if kind == "docket" else path_a(record.task_id)
    turn = asyncio.ensure_future(hub.run_turn(record.task_id, 1, runner=runner))
    await until(lambda: scripted.sent)
    await hub.stop()
    stored = await records.get(record.task_id)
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
    runner = turn_key(record.task_id, 1) if kind == "docket" else path_a(record.task_id)
    turn = asyncio.ensure_future(hub.run_turn(record.task_id, 1, runner=runner))
    await until(lambda: scripted.sent)
    await hub.stop()
    stopped = await records.get(record.task_id)
    turn.cancel()  # the drain
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)
    stored = await records.get(record.task_id)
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
        hub.run_turn(record.task_id, 1, runner=turn_key(record.task_id, 1))
    )
    await until(lambda: scripted.sent)
    await records.update(
        record.task_id,
        lambda old: old.model_copy(update={"state": TaskState.CANCELLED}),
    )
    await hub.stop()
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.CANCELLED
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)


async def test_stop_with_nothing_running_does_nothing(hub, scripted) -> None:
    await hub.stop()
    assert scripted.cancelled == []


async def test_stop_logs_and_never_raises(
    hub, records, scripted, monkeypatch, caplog
) -> None:
    scripted.gate = asyncio.Event()
    record = await new_task(hub)
    turn = asyncio.ensure_future(
        hub.run_turn(record.task_id, 1, runner=turn_key(record.task_id, 1))
    )
    await until(lambda: scripted.sent)

    async def refuse(agent: Any, task: Any) -> None:
        raise RuntimeError("the backend is down")

    monkeypatch.setattr(scripted, "cancel", refuse)
    with caplog.at_level(logging.WARNING, logger="kubed.hotline.hub.hub"):
        await hub.stop()
    assert "RuntimeError: the backend is down" in caplog.text
    stored = await records.get(record.task_id)
    assert stored is not None and stored.state == TaskState.FAILED
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, ENDS)


async def test_a_new_task_after_a_cancel_starts_on_the_context(hub) -> None:
    """A cancelled task frees its conversation."""
    record = await new_task(hub)
    await hub.cancel("alice", record.task_id)
    follow = await hub.accept(
        "alice",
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

    async def update(task_id: str, change: Any) -> TaskRecord | None:
        stored = await real(task_id, change)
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
    runner = turn_key(record.task_id, 1) if kind == "docket" else path_a(record.task_id)
    fired = after_the_claim(
        monkeypatch, records, lambda task_id: hub.cancel("alice", task_id)
    )
    done = await asyncio.wait_for(hub.run_turn(record.task_id, 1, runner=runner), ENDS)
    assert fired
    assert scripted.sent == []
    assert done.state == TaskState.CANCELLED
    assert done.runner_key is None
    assert await records.get(record.task_id) == done


async def test_a_redelivered_turn_cancelled_before_it_fails_releases_the_runner(
    hub, records, scripted, monkeypatch
) -> None:
    """STA-11's guard finds the cancel first: it fails nothing, and clears the key."""
    record = await new_task(hub)
    key = turn_key(record.task_id, 1)
    await records.update(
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
    after_the_claim(monkeypatch, records, lambda task_id: hub.cancel("alice", task_id))
    done = await hub.run_turn(record.task_id, 1, runner=key)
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
        hub.run_turn(record.task_id, 1, runner=turn_key(record.task_id, 1))
    )
    await until(lambda: scripted.sent)
    await hub.cancel("alice", record.task_id)  # FakeDocket runs nothing to cancel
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
            hub.run_turn(record.task_id, 1, runner=path_a(record.task_id))
        )
        await asyncio.wait_for(writing.wait(), ENDS)
        await hub2.cancel("alice", record.task_id)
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
            await hub.run_turn(record.task_id, 1, runner=turn_key(record.task_id, 1))
        await watcher
        assert scope.cancelled_caught
        done = await records.get(record.task_id)
    ctx = await records.context("alice", "assistant", record.context_id)
    assert ctx is not None and ctx.backend_cursor == "r2"
    assert done is not None
    assert done.state == TaskState.CANCELLED
    assert done.runner_key is None
    assert [m.role for m in done.messages] == ["user"], "the result isn't applied"
