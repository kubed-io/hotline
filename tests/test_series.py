"""The notification series (STA-1's ``notify:`` row, MAIL-36): one record per inbox
listing its mail tasks still ``submitted``. A task joins when its message lands
and leaves on the write that moves it out of ``submitted``; an emptied series is
deleted, and the next task starts a new one."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest

from kubed.hotline import domain
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Registration,
    SendRequest,
    TaskRecord,
    TaskState,
    new_id,
    utc_now,
)
from kubed.hotline.domain.commands import RefuseRequest
from kubed.hotline.hub import Hub, Mail, Members
from kubed.hotline.hub import records as records_module
from tests.conftest import covering

pytestmark = pytest.mark.unit

T = DEFAULT_TENANT
BOX = "default/x"
NOTIFICATION_ID = re.compile(r"ntf_[0-9a-f]{32}")


@pytest.fixture
def app(state):
    return state(
        mail={"inbox_ttl": 120, "answer_timeout": 60}, notifiers=covering("jobs")
    )


def mail(box: str = BOX, **overrides: Any) -> TaskRecord:
    """A mail task to ``default/x`` in ``box``, still ``submitted``."""
    now = utc_now()
    fields: dict[str, Any] = {
        "tenant": T,
        "task_id": new_id("tsk"),
        "context_id": new_id("ctx"),
        "agent": "x",
        "caller": "ops/alice",
        "state": TaskState.SUBMITTED,
        "box": box,
        "created_at": now,
        "updated_at": now,
    }
    return TaskRecord(**{**fields, **overrides})


async def landed(records, **overrides: Any) -> TaskRecord:
    """A mail task, created."""
    return await records.create(mail(**overrides))


async def listed(records, box: str = BOX) -> list[str] | None:
    """The ids the box's series lists, or None when there is none."""
    series = await records.series(T, box)
    return None if series is None else list(series.waiting)


async def test_the_first_waiting_task_starts_a_series_and_the_next_joins_it(
    records, monkeypatch
) -> None:
    a = await landed(records, task_id="tsk_a")
    b = await landed(records, task_id="tsk_b")
    first, started = await records.join_series(a)
    assert started is True
    assert first.tenant == T
    assert first.address == BOX
    assert NOTIFICATION_ID.fullmatch(first.notification_id)
    assert first.repeat == 0
    assert first.waiting == [a.task_id]
    second, started = await records.join_series(b)
    assert started is False
    assert second.notification_id == first.notification_id
    assert second.repeat == 0
    assert second.waiting == [a.task_id, b.task_id]
    assert await records.series(T, BOX) == second
    assert [r.task_id for r in await records.waiting(second)] == [
        a.task_id,
        b.task_id,
    ]
    # Capped as the open list is: the oldest ids are dropped, and the series stays.
    monkeypatch.setattr(records_module, "OPEN_MAX", 3)
    for task_id in ("tsk_c", "tsk_d", "tsk_e"):
        later, started = await records.join_series(
            await landed(records, task_id=task_id)
        )
        assert started is False
    assert later.notification_id == first.notification_id
    assert later.waiting == ["tsk_c", "tsk_d", "tsk_e"]
    assert await records.series(T, BOX) == later


async def test_a_join_twice_lists_the_task_once(records) -> None:
    a = await landed(records)
    first, _ = await records.join_series(a)
    again, started = await records.join_series(a)
    assert started is False
    assert again == first
    assert again.waiting == [a.task_id]


async def test_a_join_for_a_task_taken_since_it_landed_lists_nothing(records) -> None:
    """A take can land between the post and the join: the join reads the task
    again, and lists nothing for one no longer ``submitted``."""
    a = await landed(records)
    await records.update(
        T, a.task_id, lambda old: old.model_copy(update={"state": TaskState.WORKING})
    )
    assert await records.join_series(a) == (None, False)
    assert await records.series(T, BOX) is None
    b = await landed(records)
    series, started = await records.join_series(b)
    assert started is True
    assert await records.join_series(a) == (None, False)
    assert await records.series(T, BOX) == series


async def register(app) -> tuple[str, str]:
    members = await app.resolve(Members)
    joined = await members.register(T, Registration(namespace="ops", name="x"))
    return joined.member_key, joined.member_token


async def take(app, hub: Hub, key: str, token: str, task_id: str) -> None:
    given, _ = await (await app.resolve(Mail)).next(T, "ops/x")
    assert given is not None and given.task_id == task_id


async def answer(app, hub: Hub, key: str, token: str, task_id: str) -> None:
    request = SendRequest(to="alice", message="done", task_id=task_id)
    await hub.send(T, "ops/x", request, wait=0)


async def refuse(app, hub: Hub, key: str, token: str, task_id: str) -> None:
    await hub.refuse(T, RefuseRequest(task_id=task_id, reason="not for me"))


async def cancel(app, hub: Hub, key: str, token: str, task_id: str) -> None:
    await hub.cancel(T, "alice", task_id)


async def expire(app, hub: Hub, key: str, token: str, task_id: str) -> None:
    await (await app.resolve(Mail)).expire(T, task_id, "ops/x")


@pytest.mark.parametrize(
    ("writer", "ends"),
    [
        (take, TaskState.WORKING),
        (answer, TaskState.COMPLETED),
        (refuse, TaskState.REJECTED),
        (cancel, TaskState.CANCELLED),
        (expire, TaskState.FAILED),
    ],
    ids=["taken", "answered", "refused", "cancelled", "expired"],
)
async def test_a_task_leaves_when_it_stops_being_submitted(
    app, hub: Hub, records, writer, ends: TaskState
) -> None:
    key, token = await register(app)
    asked = [
        await hub.send(T, "alice", SendRequest(to="ops/x", message=text), wait=0)
        for text in ("first", "second")
    ]
    for record in asked:
        await records.join_series(await records.get(T, record.task_id))
    first, second = (r.task_id for r in asked)
    assert await listed(records, "ops/x") == [first, second]
    await writer(app, hub, key, token, first)
    stored = await records.get(T, first)
    assert stored is not None and stored.state == ends
    assert await listed(records, "ops/x") == [second]
    # Taken it is still open; any ending leaves the inbox's mail list.
    left = [r.task_id for r in await records.inbox_mail(T, "ops/x")]
    assert left == ([first, second] if ends == TaskState.WORKING else [second])


async def test_a_write_that_keeps_a_task_submitted_keeps_it_listed(records) -> None:
    a = await landed(records)
    await records.join_series(a)
    await records.update(
        T, a.task_id, lambda old: old.model_copy(update={"status_message": "still"})
    )
    assert await listed(records) == [a.task_id]


async def test_an_emptied_series_is_deleted_and_the_next_task_starts_a_new_id(
    records, store
) -> None:
    a = await landed(records)
    before, _ = await records.join_series(a)
    await records.update(
        T, a.task_id, lambda old: old.model_copy(update={"state": TaskState.WORKING})
    )
    assert await records.series(T, BOX) is None
    assert await store.get(f"t:{T}:notify:{BOX}") is None
    b = await landed(records)
    after, started = await records.join_series(b)
    assert started is True
    assert NOTIFICATION_ID.fullmatch(after.notification_id)
    assert after.notification_id != before.notification_id
    assert (after.repeat, after.waiting) == (0, [b.task_id])


def stored_series(waiting: list[str], **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "tenant": T,
        "address": BOX,
        "notification_id": "ntf_old",
        "repeat": 3,
        "waiting": waiting,
    }
    return domain.NotificationSeries(**{**fields, **overrides}).model_dump(mode="json")


async def test_a_join_drops_ids_no_longer_submitted(records, store) -> None:
    taken = await landed(records, state=TaskState.WORKING)
    ended = await landed(records, state=TaskState.COMPLETED)
    waits = await landed(records)
    key = f"t:{T}:notify:{BOX}"
    await store.put(
        key, stored_series(["tsk_gone", taken.task_id, ended.task_id, waits.task_id])
    )
    fresh = await landed(records)
    series, started = await records.join_series(fresh)
    assert started is False
    assert (series.notification_id, series.repeat) == ("ntf_old", 3)
    assert series.waiting == [waits.task_id, fresh.task_id]
    assert await records.series(T, BOX) == series


async def test_a_join_that_finds_none_left_starts_a_new_series(records, store) -> None:
    taken = await landed(records, state=TaskState.WORKING)
    key = f"t:{T}:notify:{BOX}"
    await store.put(key, stored_series(["tsk_gone", taken.task_id]))
    fresh = await landed(records)
    series, started = await records.join_series(fresh)
    assert started is True
    assert NOTIFICATION_ID.fullmatch(series.notification_id)
    assert (series.repeat, series.waiting) == (0, [fresh.task_id])


async def test_waiting_skips_an_id_no_longer_submitted(records, store) -> None:
    taken = await landed(records, state=TaskState.WORKING)
    waits = await landed(records)
    await store.put(
        f"t:{T}:notify:{BOX}",
        stored_series(["tsk_gone", taken.task_id, waits.task_id]),
    )
    series = await records.series(T, BOX)
    assert series is not None
    assert [r.task_id for r in await records.waiting(series)] == [waits.task_id]


async def test_advance_moves_only_the_series_and_repeat_it_names(records) -> None:
    other_box = "default/y"
    mine, _ = await records.join_series(await landed(records))
    theirs, _ = await records.join_series(await landed(records, box=other_box))
    nid = mine.notification_id

    moved = await records.advance(T, BOX, nid, 0)
    assert moved is not None and moved.repeat == 1
    assert (await records.series(T, BOX)).repeat == 1
    # Repeat 0 went out already: a redelivered timer 0 loses.
    assert await records.advance(T, BOX, nid, 0) is None
    # Another series' id loses.
    assert await records.advance(T, BOX, theirs.notification_id, 1) is None
    assert await records.advance(T, BOX, "ntf_" + "0" * 32, 1) is None
    assert (await records.series(T, BOX)).repeat == 1
    # A timer past a lost write still moves it (Decided 3's crash).
    moved = await records.advance(T, BOX, nid, 2)
    assert moved is not None and moved.repeat == 3
    assert moved.waiting == mine.waiting
    assert moved.notification_id == nid
    # The other box's series never moved, and a box with none gets none.
    assert await records.series(T, other_box) == theirs
    assert await records.advance(T, "default/z", nid, 0) is None
    assert await records.series(T, "default/z") is None


@pytest.mark.usefixtures("racy")
@pytest.mark.parametrize("round_", range(6))
async def test_ten_tasks_landing_at_once_start_one_series(records, round_) -> None:
    made = [await landed(records) for _ in range(10)]
    joined = await asyncio.gather(*(records.join_series(t) for t in made))
    assert [started for _, started in joined].count(True) == 1
    assert len({series.notification_id for series, _ in joined}) == 1
    assert sorted(await listed(records)) == sorted(t.task_id for t in made)


async def test_the_series_lives_answer_timeout_plus_60(app, records, store) -> None:
    await records.join_series(await landed(records))
    conn = await store._conn()
    ttl = await conn.ttl(store._full(f"t:{T}:notify:{BOX}"))
    limit = 60 + 60
    assert 0 < ttl <= limit
    assert ttl > limit - 30


async def test_a_failed_leave_does_not_fail_the_write(
    records, store, monkeypatch, caplog
) -> None:
    a = await landed(records)
    await records.join_series(a)
    real = store.update

    async def update(key, *args, **kwargs):
        if ":notify:" in key:
            raise RuntimeError("redis.example.com")
        return await real(key, *args, **kwargs)

    monkeypatch.setattr(store, "update", update)
    with caplog.at_level("WARNING"):
        out = await records.update(
            T,
            a.task_id,
            lambda old: old.model_copy(update={"state": TaskState.WORKING}),
        )
    assert out is not None and out.state == TaskState.WORKING
    warned = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1
    assert "RuntimeError" in warned[0].getMessage()
    assert "redis.example.com" not in caplog.text


def test_the_keys_are_built_under_the_tenant() -> None:
    assert records_module.series_key("work", BOX) == f"t:work:notify:{BOX}"
    assert (
        records_module.repeat_key("work", BOX, "ntf_1", 4)
        == f"t:work:notify:{BOX}:ntf_1:4"
    )


async def test_a_series_is_keyed_by_its_inbox(hub: Hub, store, docket) -> None:
    record = await hub.send(T, "alice", SendRequest(to="jobs/x", message="hi"), wait=0)
    stored = await store.get(records_module.series_key("default", "jobs/x"))
    series = domain.NotificationSeries.model_validate(stored)
    assert (series.address, series.waiting) == ("jobs/x", [record.task_id])
    repeat = records_module.repeat_key("default", "jobs/x", series.notification_id, 0)
    assert repeat in docket.timers
