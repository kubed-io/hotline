"""A pending result leaves its task working and lets go of its worker (BCK-32, STA-1,
STA-11, STA-19, DOM-8)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from kubed.hotline.backends import TurnResult
from kubed.hotline.domain import DEFAULT_TENANT, TaskRecord, TaskState
from kubed.hotline.hub import Hub, turn_key
from tests.fakes import FakeDocket, new_task, until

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


async def test_the_index_names_the_pending_task(hub, records, scripted) -> None:
    scripted.results = [pending_result()]
    record = await new_task(hub)
    await run(hub, record.task_id)
    assert await records.job_task("main", "resp_1") == (DEFAULT_TENANT, record.task_id)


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
