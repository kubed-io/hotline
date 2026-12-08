"""Task and context records in the store (STA-1 to STA-3)."""

from __future__ import annotations

import asyncio
import base64
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from kubed.mcp.bus import Bus

from kubed.hotline.domain import (
    ContextRecord,
    InvalidRequest,
    TaskQuery,
    TaskRecord,
    TaskState,
    WatchStopped,
    new_id,
    utc_now,
)
from kubed.hotline.hub import records as records_module
from kubed.hotline.hub.records import (
    caller_index_key,
    context_index_key,
    is_key_safe,
    task_key,
)
from tests.fakes import closed

pytestmark = pytest.mark.unit

# Every bounded wait in this module: none of them is an assertion on timing.
ENDS = 5.0


def task(**overrides: Any) -> TaskRecord:
    now = utc_now()
    fields: dict[str, Any] = {
        "task_id": new_id("tsk"),
        "context_id": "ctx_1",
        "agent": "default/assistant",
        "caller": "alice",
        "state": TaskState.SUBMITTED,
        "created_at": now,
        "updated_at": now,
    }
    return TaskRecord(**{**fields, **overrides})


def context(task_id: str = "tsk_1") -> ContextRecord:
    return ContextRecord(latest_task_id=task_id, updated_at=utc_now())


async def test_create_then_get_round_trips(records) -> None:
    t = task()
    await records.create(t)
    assert await records.get(t.task_id) == t
    assert await records.get("tsk_missing") is None


async def test_create_returns_the_record_already_there(records) -> None:
    first = task()
    await records.create(first)
    second = await records.create(first.model_copy(update={"state": TaskState.WORKING}))
    assert second == first
    assert second.state == TaskState.SUBMITTED
    assert second.version == 0


@pytest.mark.usefixtures("racy")
async def test_racing_creates_keep_one_record(records, store) -> None:
    a = task(caller="alice")
    b = task(task_id=a.task_id, caller="bob")
    ra, rb = await asyncio.gather(records.create(a), records.create(b))
    assert ra == rb
    assert ra in (a, b)
    loser = "bob" if ra.caller == "alice" else "alice"
    winner = ra
    assert await store.get(caller_index_key(winner.caller)) == [
        [winner.task_id, winner.created_at]
    ]
    assert await store.get(caller_index_key(loser)) is None


async def test_update_raises_version_and_updated_at(records) -> None:
    t = task()
    await records.create(t)
    out = await records.update(
        t.task_id, lambda old: old.model_copy(update={"turn": 1})
    )
    assert out is not None
    assert (out.version, out.turn) == (1, 1)
    assert out.updated_at > t.updated_at
    assert await records.get(t.task_id) == out


async def test_update_returning_none_writes_nothing(records) -> None:
    t = task()
    await records.create(t)
    out = await records.update(t.task_id, lambda old: None)
    assert out == t and out.version == 0
    got = await records.get(t.task_id)
    assert got is not None and got.version == 0


async def test_update_of_a_missing_task_is_none(records) -> None:
    assert await records.update("tsk_missing", lambda old: old) is None


@pytest.mark.usefixtures("racy")
async def test_racing_writers_lose_no_version(records) -> None:
    t = task()
    await records.create(t)
    await asyncio.gather(
        *(
            records.update(
                t.task_id, lambda old: old.model_copy(update={"turn": old.turn + 1})
            )
            for _ in range(8)
        )
    )
    got = await records.get(t.task_id)
    assert got is not None
    assert (got.version, got.turn) == (8, 8)


async def test_progress_sets_the_message_only_while_working(records) -> None:
    w = task(state=TaskState.WORKING)
    done = task(state=TaskState.COMPLETED)
    await records.create(w)
    await records.create(done)
    await records.progress(w.task_id, "half")
    await records.progress(done.task_id, "half")
    got = await records.get(w.task_id)
    assert got is not None
    assert (got.status_message, got.version) == ("half", 1)
    assert await records.get(done.task_id) == done


async def test_records_expire(state) -> None:
    from kubed.hotline.hub import TaskRecords

    records = await state(
        task_ttl=2, context_ttl=1, members={"answer_timeout": 1}
    ).resolve(TaskRecords)
    t = task()
    await records.create(t)
    await records.put_context("alice", "assistant", "ctx_1", context())
    assert await records.get(t.task_id) == t
    await asyncio.sleep(3)
    assert await records.get(t.task_id) is None
    assert await records.context("alice", "assistant", "ctx_1") is None


async def test_the_indexes_expire_with_their_records(state) -> None:
    """STA-1/STA-3: an index is written with the TTL of the tasks it lists, so it
    does not outlive them."""
    from kubed.mcp.store import Store

    from kubed.hotline.hub import TaskRecords

    app = state(task_ttl=2, context_ttl=1, members={"answer_timeout": 1})
    records = await app.resolve(TaskRecords)
    store = await app.resolve(Store)
    t = task()
    keys = [
        caller_index_key("alice"),
        context_index_key("alice", "default/assistant", "ctx_1"),
    ]
    await records.create(t)
    assert await store.get(task_key(t.task_id)) is not None
    for key in keys:
        assert await store.get(key) is not None, key
    await asyncio.sleep(3)
    assert await store.get(task_key(t.task_id)) is None
    for key in keys:
        assert await store.get(key) is None, key


async def test_the_caller_index_is_capped(records, store, monkeypatch) -> None:
    monkeypatch.setattr(records_module, "CALLER_INDEX_MAX", 3)
    made = [task() for _ in range(5)]
    for t in made:
        await records.create(t)
    index = await store.get(caller_index_key("alice"))
    assert [e[0] for e in index] == [t.task_id for t in reversed(made[2:])]


async def test_the_context_index_is_capped(records, store, monkeypatch) -> None:
    monkeypatch.setattr(records_module, "CONTEXT_INDEX_MAX", 2)
    made = [task() for _ in range(5)]
    for t in made:
        await records.create(t)
    key = context_index_key("alice", "default/assistant", "ctx_1")
    assert await store.get(key) == [t.task_id for t in reversed(made[3:])]


async def test_an_expired_task_is_pruned_on_the_next_create(records, store) -> None:
    a, b = task(), task()
    await records.create(a)
    await store.delete(task_key(a.task_id))
    await records.create(b)
    index = await store.get(caller_index_key("alice"))
    assert [e[0] for e in index] == [b.task_id]
    key = context_index_key("alice", "default/assistant", "ctx_1")
    assert await store.get(key) == [b.task_id]


@pytest.mark.usefixtures("racy")
async def test_concurrent_creates_lose_no_index_entry(records, store) -> None:
    made = [task() for _ in range(8)]
    await asyncio.gather(*(records.create(t) for t in made))
    index = await store.get(caller_index_key("alice"))
    assert sorted(e[0] for e in index) == sorted(t.task_id for t in made)
    key = context_index_key("alice", "default/assistant", "ctx_1")
    assert sorted(await store.get(key)) == sorted(t.task_id for t in made)


async def test_a_found_record_is_indexed_again_under_its_own_caller(
    records, store
) -> None:
    t = task()
    await store.put(task_key(t.task_id), t.model_dump(mode="json"))
    assert await records.create(task(task_id=t.task_id, caller="bob")) == t
    index = await store.get(caller_index_key("alice"))
    assert [e[0] for e in index] == [t.task_id]
    assert await store.get(caller_index_key("bob")) is None


async def test_contexts_are_per_caller(records) -> None:
    rec = context()
    await records.put_context("alice", "assistant", "ctx_1", rec)
    assert await records.context("bob", "assistant", "ctx_1") is None
    assert await records.context("alice", "assistant", "ctx_1") == rec


async def test_a_bare_name_and_its_default_address_are_one_agent(records) -> None:
    rec = context()
    await records.put_context("alice", "assistant", "ctx_1", rec)
    assert await records.context("alice", "default/assistant", "ctx_1") == rec
    t = task(agent="assistant")
    out = await records.create(t)
    assert out.agent == "default/assistant"
    got = await records.get(t.task_id)
    assert got is not None and got.agent == "default/assistant"


async def test_forget_context_drops_the_record_and_its_index(records, store) -> None:
    await records.create(task())
    await records.put_context("alice", "assistant", "ctx_1", context())
    key = context_index_key("alice", "default/assistant", "ctx_1")
    assert await store.get(key) is not None
    await records.forget_context("alice", "assistant", "ctx_1")
    assert await records.context("alice", "assistant", "ctx_1") is None
    assert await store.get(key) is None


async def test_a_write_wakes_a_waiter_through_the_bus(records) -> None:
    t = task()
    await records.create(t)
    start = time.monotonic()
    waiter = asyncio.create_task(records.wait(t.task_id, after=0, timeout=5))
    try:
        await asyncio.sleep(0.2)
        await records.update(t.task_id, lambda old: old.model_copy(update={"turn": 1}))
        got = await waiter
    finally:
        waiter.cancel()
    assert got is not None and got.version == 1
    assert time.monotonic() - start < 2.5


async def test_a_wait_times_out_with_the_record_as_it_is(records) -> None:
    t = task()
    await records.create(t)
    start = time.monotonic()
    got = await records.wait(t.task_id, after=0, timeout=0.5)
    assert time.monotonic() - start >= 0.5
    assert got is not None and got.version == 0


async def test_a_waiter_ignores_a_write_it_has_seen(records) -> None:
    t = task(state=TaskState.WORKING)
    await records.create(t)
    await records.progress(t.task_id, "first")
    start = time.monotonic()
    waiter = asyncio.create_task(records.wait(t.task_id, after=1, timeout=5))
    try:
        await asyncio.sleep(0.2)
        await records.progress(t.task_id, "second")
        got = await waiter
    finally:
        waiter.cancel()
    assert got is not None and got.version == 2
    assert time.monotonic() - start < 2.5


@pytest.mark.parametrize("case", ["missing", "completed", "input_required", "past"])
async def test_wait_returns_at_once_when_there_is_nothing_to_wait_for(
    records, case: str
) -> None:
    if case == "missing":
        task_id, after, expected = "tsk_missing", 0, None
    else:
        state = {
            "completed": TaskState.COMPLETED,
            "input_required": TaskState.INPUT_REQUIRED,
            "past": TaskState.WORKING,
        }[case]
        t = task(state=state, version=3 if case == "past" else 0)
        await records.create(t)
        task_id, after, expected = t.task_id, 2 if case == "past" else 0, t
    start = time.monotonic()
    got = await records.wait(task_id, after=after, timeout=5)
    assert time.monotonic() - start < 0.5
    assert got == expected


def at(n: int) -> str:
    return f"2026-01-01T00:00:{n:02d}.000000Z"


async def seeded(records) -> dict[str, TaskRecord]:
    """Alice's five tasks, oldest first, and one of bob's."""
    made = {
        "a1": task(created_at=at(1), context_id="ctx_1"),
        "a2": task(created_at=at(2), context_id="ctx_2"),
        "ops": task(created_at=at(3), agent="ops/assistant"),
        "a3": task(created_at=at(4), context_id="ctx_1"),
        "done": task(created_at=at(5), state=TaskState.COMPLETED, context_id="ctx_2"),
        "bob": task(created_at=at(6), caller="bob"),
    }
    for t in made.values():
        await records.create(t)
    return made


def ids(page) -> list[str]:
    return [t.task_id for t in page.tasks]


async def test_list_is_newest_first_and_counts_every_match(records) -> None:
    m = await seeded(records)
    page = await records.list("alice", TaskQuery(agent="assistant"))
    assert ids(page) == [m[k].task_id for k in ("done", "a3", "a2", "a1")]
    assert page.total == 4
    assert page.next_page_token == ""
    assert m["bob"].task_id not in ids(page)


async def test_list_filters_by_context_and_state(records) -> None:
    m = await seeded(records)
    page = await records.list("alice", TaskQuery(agent="assistant", context_id="ctx_1"))
    assert ids(page) == [m["a3"].task_id, m["a1"].task_id]
    assert page.total == 2
    page = await records.list(
        "alice", TaskQuery(agent="assistant", state=TaskState.COMPLETED)
    )
    assert ids(page) == [m["done"].task_id]
    assert page.total == 1


async def test_list_filters_on_updated_after_before_paging(records) -> None:
    first, second, third = (task(created_at=at(n), updated_at=at(n)) for n in (1, 2, 3))
    for t in (first, second, third):
        await records.create(t)
    # The first is updated last, so its updated_at is the newest.
    await records.update(first.task_id, lambda old: old.model_copy(update={}))
    bound = datetime.fromisoformat(second.updated_at)

    query = TaskQuery(agent="assistant", updated_after=bound)
    page = await records.list("alice", query)
    # >= keeps the second, the one at the bound, and is newest-created first.
    assert ids(page) == [third.task_id, second.task_id, first.task_id]
    assert page.total == 3

    seen: list[str] = []
    token = ""
    while True:
        part = await records.list(
            "alice", query.model_copy(update={"page_size": 1, "page_token": token})
        )
        assert part.total == 3
        seen += ids(part)
        token = part.next_page_token
        if not token:
            break
    assert seen == ids(page)


async def test_list_takes_a_bare_or_a_qualified_agent(records) -> None:
    m = await seeded(records)
    bare = await records.list("alice", TaskQuery(agent="assistant"))
    qualified = await records.list("alice", TaskQuery(agent="default/assistant"))
    assert bare == qualified
    ops = await records.list("alice", TaskQuery(agent="ops/assistant"))
    assert ids(ops) == [m["ops"].task_id]


async def test_list_breaks_a_tie_by_task_id(records) -> None:
    made = [task(created_at=at(1), task_id=f"tsk_{c}") for c in "bca"]
    for t in made:
        await records.create(t)
    page = await records.list("alice", TaskQuery(agent="assistant"))
    assert ids(page) == ["tsk_c", "tsk_b", "tsk_a"]


async def five(records) -> list[TaskRecord]:
    """Carol's five tasks for assistant, newest first."""
    made = [task(caller="carol", created_at=at(n)) for n in range(1, 6)]
    for t in made:
        await records.create(t)
    return made[::-1]


async def test_list_pages_by_token(records) -> None:
    expected = await five(records)
    seen: list[str] = []
    sizes: list[int] = []
    token = ""
    while True:
        page = await records.list(
            "carol", TaskQuery(agent="assistant", page_size=2, page_token=token)
        )
        assert page.total == 5
        sizes.append(len(page.tasks))
        seen += ids(page)
        token = page.next_page_token
        if not token:
            break
    assert sizes == [2, 2, 1]
    assert seen == [t.task_id for t in expected]


async def test_a_page_continues_past_an_expired_task(records, store) -> None:
    expected = await five(records)
    first = await records.list("carol", TaskQuery(agent="assistant", page_size=2))
    assert first.next_page_token != ""
    await store.delete(task_key(first.tasks[-1].task_id))
    second = await records.list(
        "carol",
        TaskQuery(agent="assistant", page_size=2, page_token=first.next_page_token),
    )
    assert ids(second) == [expected[2].task_id, expected[3].task_id]


@pytest.mark.parametrize(
    "token",
    [
        "nope",
        base64.urlsafe_b64encode(b"not json").decode(),
        base64.urlsafe_b64encode(b"\xff\xfe").decode(),
        base64.urlsafe_b64encode(b'{"a": 1}').decode(),
        base64.urlsafe_b64encode(b'["a"]').decode(),
        base64.urlsafe_b64encode(b'["a", "b", "c"]').decode(),
        base64.urlsafe_b64encode(b'["a", 1]').decode(),
        base64.urlsafe_b64encode(b"[" * 100_000).decode(),
    ],
)
async def test_a_forged_page_token_is_refused(records, token: str) -> None:
    await seeded(records)
    with pytest.raises(
        InvalidRequest, match="page_token is not one this server issued"
    ):
        await records.list("alice", TaskQuery(agent="assistant", page_token=token))


async def test_page_size_is_clamped(records, monkeypatch) -> None:
    await five(records)
    one = await records.list("carol", TaskQuery(agent="assistant", page_size=0))
    assert len(one.tasks) == 1 and one.total == 5
    monkeypatch.setattr(records_module, "CALLER_INDEX_MAX", 3)
    capped = await records.list("carol", TaskQuery(agent="assistant", page_size=99))
    assert len(capped.tasks) == 3 and capped.total == 5


async def test_list_reads_a_missing_index_as_empty(records) -> None:
    page = await records.list("nobody", TaskQuery(agent="assistant"))
    assert (page.tasks, page.total, page.next_page_token) == ([], 0, "")
    page = await records.list(
        "nobody", TaskQuery(agent="assistant", context_id="ctx_9")
    )
    assert page.total == 0


@pytest.mark.parametrize("context_id", [" ", "a b", "x\x07"])
async def test_list_reads_a_context_no_key_can_hold_as_empty(
    records, context_id: str
) -> None:
    """Dr K on PR #39: no conversation is under such an id, so none of its tasks;
    never the store's ValueError."""
    await records.create(task())
    query = TaskQuery(agent="assistant", context_id=context_id)
    page = await records.list("alice", query)
    assert (page.tasks, page.total, page.next_page_token) == ([], 0, "")


# Control characters, every Unicode space, the invisible characters that are not
# spaces, and ordinary ones. Lone surrogates are left out: no JSON parse at either
# front door lets one through.
NEAR_SPACES = [
    *map(chr, range(0x21)),
    *map(chr, range(0x7F, 0xA1)),
    "\u1680",
    *map(chr, range(0x2000, 0x200B)),
    "\u2028",
    "\u2029",
    "\u202f",
    "\u205f",
    "\u3000",
    "\u00ad",
    "\u180e",
    "\u200b",
    "\u200c",
    "\u200d",
    "\u2060",
    "\ufeff",
    *"a:/-_.~é€😀",
]


async def test_is_key_safe_is_the_stores_own_rule(store) -> None:
    """Fix round 1: ``is_key_safe`` matches kubed-mcp's store, read through its public
    ``get`` on the engine under test, so a change to the store's rule fails here."""
    disagree = []
    for c in NEAR_SPACES:
        part = f"a{c}b"
        try:
            await store.get(task_key(part))
        except ValueError:
            taken = False
        else:
            taken = True
        if is_key_safe(part) != taken:
            disagree.append((hex(ord(c)), taken))
    assert disagree == []
    assert not is_key_safe("")


def test_no_module_lists_store_keys() -> None:
    root = Path(records_module.__file__).parents[2]
    pattern = re.compile(r"\.keys\(\s*['\"]|store\.keys\(")
    hits = [str(p) for p in root.rglob("*.py") if pattern.search(p.read_text())]
    assert hits == []


async def test_claim_context_creates_a_new_context(records) -> None:
    claimed = await records.claim_context(
        "alice", "assistant", "ctx_1", task_id="tsk_1", expected=None
    )
    assert claimed is True
    got = await records.context("alice", "assistant", "ctx_1")
    assert got is not None
    assert (got.latest_task_id, got.backend_cursor) == ("tsk_1", None)


async def test_claim_context_moves_only_from_the_expected_task(records) -> None:
    rec = ContextRecord(
        latest_task_id="tsk_1", backend_cursor="resp_1", updated_at=at(1)
    )
    await records.put_context("alice", "assistant", "ctx_1", rec)
    lost = await records.claim_context(
        "alice", "assistant", "ctx_1", task_id="tsk_2", expected="tsk_0"
    )
    assert lost is False
    assert await records.context("alice", "assistant", "ctx_1") == rec
    won = await records.claim_context(
        "alice", "assistant", "ctx_1", task_id="tsk_2", expected="tsk_1"
    )
    assert won is True
    got = await records.context("alice", "assistant", "ctx_1")
    assert got is not None
    assert (got.latest_task_id, got.backend_cursor) == ("tsk_2", "resp_1")
    assert got.updated_at > rec.updated_at


async def test_claim_context_refuses_a_new_context_that_exists(records) -> None:
    await records.put_context("alice", "assistant", "ctx_1", context("tsk_1"))
    lost = await records.claim_context(
        "alice", "assistant", "ctx_1", task_id="tsk_2", expected=None
    )
    assert lost is False
    got = await records.context("alice", "assistant", "ctx_1")
    assert got is not None and got.latest_task_id == "tsk_1"


async def test_claim_context_is_true_for_its_own_task(records) -> None:
    rec = context("tsk_2")
    await records.put_context("alice", "assistant", "ctx_1", rec)
    again = await records.claim_context(
        "alice", "assistant", "ctx_1", task_id="tsk_2", expected="tsk_1"
    )
    assert again is True
    assert await records.context("alice", "assistant", "ctx_1") == rec


async def test_set_cursor_keeps_the_latest_task(records) -> None:
    await records.put_context("alice", "assistant", "ctx_1", context("tsk_2"))
    await records.set_cursor("alice", "assistant", "ctx_1", "resp_9", task_id="tsk_1")
    got = await records.context("alice", "assistant", "ctx_1")
    assert got is not None
    assert (got.latest_task_id, got.backend_cursor) == ("tsk_2", "resp_9")


async def test_set_cursor_creates_a_missing_context(records) -> None:
    await records.set_cursor("alice", "assistant", "ctx_1", "resp_9", task_id="tsk_1")
    got = await records.context("alice", "assistant", "ctx_1")
    assert got is not None
    assert (got.latest_task_id, got.backend_cursor) == ("tsk_1", "resp_9")


async def test_wait_on_a_settled_task_reads_it_once(records, monkeypatch) -> None:
    t = task(state=TaskState.COMPLETED)
    await records.create(t)
    reads: list[str] = []
    real_get = records._store.get

    async def counting_get(key: str, *args: Any, **kwargs: Any) -> Any:
        reads.append(key)
        return await real_get(key, *args, **kwargs)

    monkeypatch.setattr(records._store, "get", counting_get)
    assert await records.wait(t.task_id, after=0, timeout=5) == t
    assert reads.count(task_key(t.task_id)) == 1


async def test_a_wait_on_a_closed_bus_raises_watch_stopped(
    records, monkeypatch
) -> None:
    """A None from the bus well inside the wait, the record unchanged, is a closed
    bus, never a wait that ran out. A wait of 0 never raises."""
    t = task()
    await records.create(t)
    monkeypatch.setattr(Bus, "wait_for", closed)
    async with asyncio.timeout(ENDS):
        with pytest.raises(WatchStopped):
            await records.wait(t.task_id, after=0, timeout=ENDS)
        assert await records.wait(t.task_id, after=0, timeout=0) == t


async def test_a_wait_on_a_real_closed_bus_raises_watch_stopped(
    app, engine, store
) -> None:
    """The premise, against kubed-mcp itself: a ``Bus`` left (as the server's is when
    it stops) answers a wait at once. A bus of its own on the app's engine, so the
    app's bus is left open for teardown."""
    from kubed.mcp.entrypoints import Implementations
    from kubed.mcp.store import Engine

    from kubed.hotline.config import HubSettings, MembersSettings
    from kubed.hotline.hub import TaskRecords

    engines = await app.resolve(Implementations[Engine])
    shared = await engines.load(engine["store"]["engine"])
    async with Bus(shared, prefix=engine["store"]["prefix"]) as bus:
        pass
    records = TaskRecords(
        store,
        bus,
        await app.resolve(HubSettings),
        await app.resolve(MembersSettings),
    )
    t = task()
    await records.create(t)
    async with asyncio.timeout(ENDS):
        with pytest.raises(WatchStopped):
            await records.wait(t.task_id, after=0, timeout=ENDS)


async def test_a_page_token_with_stray_characters_is_refused(records) -> None:
    t = task()
    await records.create(t)
    token = records_module._token(t)
    await records.list("alice", TaskQuery(agent="assistant", page_token=token))
    with pytest.raises(
        InvalidRequest, match="page_token is not one this server issued"
    ):
        await records.list(
            "alice", TaskQuery(agent="assistant", page_token=token + "!")
        )


def test_a_task_record_round_trips_its_box() -> None:
    assert task().box is None
    record = task(box="mbr_abc")
    assert TaskRecord.model_validate_json(record.model_dump_json()).box == "mbr_abc"
