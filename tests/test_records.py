"""Task and context records in the store (STA-1 to STA-3)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from kubed.mcp.bus import Bus

from kubed.hotline.backends import BackendRegistry
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    ContextRecord,
    InvalidRequest,
    ListenGrant,
    TaskQuery,
    TaskRecord,
    TaskState,
    WatchStopped,
    new_id,
    utc_now,
)
from kubed.hotline.hub import InboxRecords
from kubed.hotline.hub import records as records_module
from kubed.hotline.hub.records import (
    caller_index_key,
    context_index_key,
    is_key_safe,
    listen_key,
    task_key,
)
from kubed.hotline.hub.turns import turn_key
from tests.fakes import closed

pytestmark = pytest.mark.unit

# Every bounded wait in this module: none of them is an assertion on timing.
ENDS = 5.0
# Under this, a call didn't wait the minute it was asked to: room for a machine that pauses.
SOON = 20.0


def task(**overrides: Any) -> TaskRecord:
    now = utc_now()
    fields: dict[str, Any] = {
        "tenant": DEFAULT_TENANT,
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
    assert await records.get(DEFAULT_TENANT, t.task_id) == t
    assert await records.get(DEFAULT_TENANT, "tsk_missing") is None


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
    assert await store.get(caller_index_key(DEFAULT_TENANT, winner.caller)) == [
        [winner.task_id, winner.created_at]
    ]
    assert await store.get(caller_index_key(DEFAULT_TENANT, loser)) is None


async def test_update_raises_version_and_updated_at(records) -> None:
    t = task()
    await records.create(t)
    out = await records.update(
        DEFAULT_TENANT, t.task_id, lambda old: old.model_copy(update={"turn": 1})
    )
    assert out is not None
    assert (out.version, out.turn) == (1, 1)
    assert out.updated_at > t.updated_at
    assert await records.get(DEFAULT_TENANT, t.task_id) == out


async def test_update_returning_none_writes_nothing(records) -> None:
    t = task()
    await records.create(t)
    out = await records.update(DEFAULT_TENANT, t.task_id, lambda old: None)
    assert out == t and out.version == 0
    got = await records.get(DEFAULT_TENANT, t.task_id)
    assert got is not None and got.version == 0


async def test_update_of_a_missing_task_is_none(records) -> None:
    assert await records.update(DEFAULT_TENANT, "tsk_missing", lambda old: old) is None


@pytest.mark.usefixtures("racy")
async def test_racing_writers_lose_no_version(records) -> None:
    t = task()
    await records.create(t)
    await asyncio.gather(
        *(
            records.update(
                DEFAULT_TENANT,
                t.task_id,
                lambda old: old.model_copy(update={"turn": old.turn + 1}),
            )
            for _ in range(8)
        )
    )
    got = await records.get(DEFAULT_TENANT, t.task_id)
    assert got is not None
    assert (got.version, got.turn) == (8, 8)


async def test_progress_sets_the_message_only_while_working(records) -> None:
    w = task(state=TaskState.WORKING)
    done = task(state=TaskState.COMPLETED)
    await records.create(w)
    await records.create(done)
    await records.progress(DEFAULT_TENANT, w.task_id, "half")
    await records.progress(DEFAULT_TENANT, done.task_id, "half")
    got = await records.get(DEFAULT_TENANT, w.task_id)
    assert got is not None
    assert (got.status_message, got.version) == ("half", 1)
    assert await records.get(DEFAULT_TENANT, done.task_id) == done


async def short_lived(app, monkeypatch) -> Any:
    """Records of seconds, built from the app's parts: the load refuses a ``task_ttl``
    under the MCP task's lifetime, which holds a config, not a record store."""
    from kubed.mcp.store import Store

    from kubed.hotline import config
    from kubed.hotline.config import HubSettings, MailSettings
    from kubed.hotline.hub import Jobs, TaskRecords, Turns

    # An open mail task's records outlive its wait by this (MAIL-27).
    monkeypatch.setattr(config, "RESULT_KEPT", 0)
    return TaskRecords(
        await app.resolve(Store),
        await app.resolve(Bus),
        HubSettings(task_ttl=2, context_ttl=1, input_timeout=1),
        MailSettings(answer_timeout=1, inbox_ttl=1),
        await app.resolve(Turns),
        await app.resolve(Jobs),
        await app.resolve(BackendRegistry),
    )


async def test_records_expire(state, monkeypatch) -> None:
    records = await short_lived(state(), monkeypatch)
    t = task()
    await records.create(t)
    await records.put_context(DEFAULT_TENANT, "alice", "assistant", "ctx_1", context())
    assert await records.get(DEFAULT_TENANT, t.task_id) == t
    await asyncio.sleep(3)
    assert await records.get(DEFAULT_TENANT, t.task_id) is None
    assert await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1") is None


async def test_the_indexes_expire_with_their_records(state, monkeypatch) -> None:
    """STA-1/STA-3: an index is written with the TTL of the tasks it lists, so it
    does not outlive them."""
    from kubed.mcp.store import Store

    app = state()
    records = await short_lived(app, monkeypatch)
    store = await app.resolve(Store)
    t = task()
    keys = [
        caller_index_key(DEFAULT_TENANT, "alice"),
        context_index_key(DEFAULT_TENANT, "alice", "default/assistant", "ctx_1"),
    ]
    await records.create(t)
    assert await store.get(task_key(DEFAULT_TENANT, t.task_id)) is not None
    for key in keys:
        assert await store.get(key) is not None, key
    await asyncio.sleep(3)
    assert await store.get(task_key(DEFAULT_TENANT, t.task_id)) is None
    for key in keys:
        assert await store.get(key) is None, key


async def test_the_caller_index_is_capped(records, store, monkeypatch) -> None:
    monkeypatch.setattr(records_module, "CALLER_INDEX_MAX", 3)
    made = [task() for _ in range(5)]
    for t in made:
        await records.create(t)
    index = await store.get(caller_index_key(DEFAULT_TENANT, "alice"))
    assert [e[0] for e in index] == [t.task_id for t in reversed(made[2:])]


async def test_the_context_index_is_capped(records, store, monkeypatch) -> None:
    monkeypatch.setattr(records_module, "CONTEXT_INDEX_MAX", 2)
    made = [task() for _ in range(5)]
    for t in made:
        await records.create(t)
    key = context_index_key(DEFAULT_TENANT, "alice", "default/assistant", "ctx_1")
    assert await store.get(key) == [t.task_id for t in reversed(made[3:])]


async def test_an_expired_task_is_pruned_on_the_next_create(records, store) -> None:
    a, b = task(), task()
    await records.create(a)
    await store.delete(task_key(DEFAULT_TENANT, a.task_id))
    await records.create(b)
    index = await store.get(caller_index_key(DEFAULT_TENANT, "alice"))
    assert [e[0] for e in index] == [b.task_id]
    key = context_index_key(DEFAULT_TENANT, "alice", "default/assistant", "ctx_1")
    assert await store.get(key) == [b.task_id]


@pytest.mark.usefixtures("racy")
async def test_concurrent_creates_lose_no_index_entry(records, store) -> None:
    made = [task() for _ in range(8)]
    await asyncio.gather(*(records.create(t) for t in made))
    index = await store.get(caller_index_key(DEFAULT_TENANT, "alice"))
    assert sorted(e[0] for e in index) == sorted(t.task_id for t in made)
    key = context_index_key(DEFAULT_TENANT, "alice", "default/assistant", "ctx_1")
    assert sorted(await store.get(key)) == sorted(t.task_id for t in made)


async def test_a_found_record_is_indexed_again_under_its_own_caller(
    records, store
) -> None:
    t = task()
    await store.put(task_key(DEFAULT_TENANT, t.task_id), t.model_dump(mode="json"))
    assert await records.create(task(task_id=t.task_id, caller="bob")) == t
    index = await store.get(caller_index_key(DEFAULT_TENANT, "alice"))
    assert [e[0] for e in index] == [t.task_id]
    assert await store.get(caller_index_key(DEFAULT_TENANT, "bob")) is None


async def test_contexts_are_per_caller(records) -> None:
    rec = context()
    await records.put_context(DEFAULT_TENANT, "alice", "assistant", "ctx_1", rec)
    assert await records.context(DEFAULT_TENANT, "bob", "assistant", "ctx_1") is None
    assert await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1") == rec


async def test_a_bare_name_and_its_default_address_are_one_agent(records) -> None:
    rec = context()
    await records.put_context(DEFAULT_TENANT, "alice", "assistant", "ctx_1", rec)
    assert (
        await records.context(DEFAULT_TENANT, "alice", "default/assistant", "ctx_1")
        == rec
    )
    t = task(agent="assistant")
    out = await records.create(t)
    assert out.agent == "default/assistant"
    got = await records.get(DEFAULT_TENANT, t.task_id)
    assert got is not None and got.agent == "default/assistant"


async def test_forget_context_drops_the_record_and_its_index(records, store) -> None:
    await records.create(task())
    await records.put_context(DEFAULT_TENANT, "alice", "assistant", "ctx_1", context())
    key = context_index_key(DEFAULT_TENANT, "alice", "default/assistant", "ctx_1")
    assert await store.get(key) is not None
    await records.forget_context(DEFAULT_TENANT, "alice", "assistant", "ctx_1")
    assert await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1") is None
    assert await store.get(key) is None


async def test_a_write_reaches_a_waiter_through_the_bus(records) -> None:
    t = task()
    await records.create(t)
    start = time.monotonic()
    waiter = asyncio.create_task(
        records.wait(DEFAULT_TENANT, t.task_id, after=0, timeout=60)
    )
    try:
        await asyncio.sleep(0.2)
        await records.update(
            DEFAULT_TENANT, t.task_id, lambda old: old.model_copy(update={"turn": 1})
        )
        got = await waiter
    finally:
        waiter.cancel()
    assert got is not None and got.version == 1
    assert time.monotonic() - start < SOON


async def test_a_wait_times_out_with_the_record_as_it_is(records) -> None:
    t = task()
    await records.create(t)
    start = time.monotonic()
    got = await records.wait(DEFAULT_TENANT, t.task_id, after=0, timeout=0.5)
    assert time.monotonic() - start >= 0.5
    assert got is not None and got.version == 0


async def test_a_waiter_ignores_a_write_it_has_seen(records) -> None:
    t = task(state=TaskState.WORKING)
    await records.create(t)
    await records.progress(DEFAULT_TENANT, t.task_id, "first")
    start = time.monotonic()
    waiter = asyncio.create_task(
        records.wait(DEFAULT_TENANT, t.task_id, after=1, timeout=60)
    )
    try:
        await asyncio.sleep(0.2)
        await records.progress(DEFAULT_TENANT, t.task_id, "second")
        got = await waiter
    finally:
        waiter.cancel()
    assert got is not None and got.version == 2
    assert time.monotonic() - start < SOON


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
    got = await records.wait(DEFAULT_TENANT, task_id, after=after, timeout=60)
    assert time.monotonic() - start < SOON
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
    page = await records.list(DEFAULT_TENANT, "alice", TaskQuery(agent="assistant"))
    assert ids(page) == [m[k].task_id for k in ("done", "a3", "a2", "a1")]
    assert page.total == 4
    assert page.next_page_token == ""
    assert m["bob"].task_id not in ids(page)


async def test_list_filters_by_context_and_state(records) -> None:
    m = await seeded(records)
    page = await records.list(
        DEFAULT_TENANT, "alice", TaskQuery(agent="assistant", context_id="ctx_1")
    )
    assert ids(page) == [m["a3"].task_id, m["a1"].task_id]
    assert page.total == 2
    page = await records.list(
        DEFAULT_TENANT, "alice", TaskQuery(agent="assistant", state=TaskState.COMPLETED)
    )
    assert ids(page) == [m["done"].task_id]
    assert page.total == 1


async def test_list_filters_on_updated_after_before_paging(records) -> None:
    first, second, third = (task(created_at=at(n), updated_at=at(n)) for n in (1, 2, 3))
    for t in (first, second, third):
        await records.create(t)
    # The first is updated last, so its updated_at is the newest.
    await records.update(
        DEFAULT_TENANT, first.task_id, lambda old: old.model_copy(update={})
    )
    bound = datetime.fromisoformat(second.updated_at)

    query = TaskQuery(agent="assistant", updated_after=bound)
    page = await records.list(DEFAULT_TENANT, "alice", query)
    # >= keeps the second, the one at the bound, and is newest-created first.
    assert ids(page) == [third.task_id, second.task_id, first.task_id]
    assert page.total == 3

    seen: list[str] = []
    token = ""
    while True:
        part = await records.list(
            DEFAULT_TENANT,
            "alice",
            query.model_copy(update={"page_size": 1, "page_token": token}),
        )
        assert part.total == 3
        seen += ids(part)
        token = part.next_page_token
        if not token:
            break
    assert seen == ids(page)


async def test_list_takes_a_bare_or_a_qualified_agent(records) -> None:
    m = await seeded(records)
    bare = await records.list(DEFAULT_TENANT, "alice", TaskQuery(agent="assistant"))
    qualified = await records.list(
        DEFAULT_TENANT, "alice", TaskQuery(agent="default/assistant")
    )
    assert bare == qualified
    ops = await records.list(DEFAULT_TENANT, "alice", TaskQuery(agent="ops/assistant"))
    assert ids(ops) == [m["ops"].task_id]


async def test_list_breaks_a_tie_by_task_id(records) -> None:
    made = [task(created_at=at(1), task_id=f"tsk_{c}") for c in "bca"]
    for t in made:
        await records.create(t)
    page = await records.list(DEFAULT_TENANT, "alice", TaskQuery(agent="assistant"))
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
            DEFAULT_TENANT,
            "carol",
            TaskQuery(agent="assistant", page_size=2, page_token=token),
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
    first = await records.list(
        DEFAULT_TENANT, "carol", TaskQuery(agent="assistant", page_size=2)
    )
    assert first.next_page_token != ""
    await store.delete(task_key(DEFAULT_TENANT, first.tasks[-1].task_id))
    second = await records.list(
        DEFAULT_TENANT,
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
        await records.list(
            DEFAULT_TENANT, "alice", TaskQuery(agent="assistant", page_token=token)
        )


async def test_page_size_is_clamped(records, monkeypatch) -> None:
    await five(records)
    one = await records.list(
        DEFAULT_TENANT, "carol", TaskQuery(agent="assistant", page_size=0)
    )
    assert len(one.tasks) == 1 and one.total == 5
    monkeypatch.setattr(records_module, "CALLER_INDEX_MAX", 3)
    capped = await records.list(
        DEFAULT_TENANT, "carol", TaskQuery(agent="assistant", page_size=99)
    )
    assert len(capped.tasks) == 3 and capped.total == 5


async def test_list_reads_a_missing_index_as_empty(records) -> None:
    page = await records.list(DEFAULT_TENANT, "nobody", TaskQuery(agent="assistant"))
    assert (page.tasks, page.total, page.next_page_token) == ([], 0, "")
    page = await records.list(
        DEFAULT_TENANT, "nobody", TaskQuery(agent="assistant", context_id="ctx_9")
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
    page = await records.list(DEFAULT_TENANT, "alice", query)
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
            await store.get(task_key(DEFAULT_TENANT, part))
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
        DEFAULT_TENANT, "alice", "assistant", "ctx_1", task_id="tsk_1", expected=None
    )
    assert claimed is True
    got = await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1")
    assert got is not None
    assert (got.latest_task_id, got.backend_cursor) == ("tsk_1", None)


async def test_claim_context_moves_only_from_the_expected_task(records) -> None:
    rec = ContextRecord(
        latest_task_id="tsk_1", backend_cursor="resp_1", updated_at=at(1)
    )
    await records.put_context(DEFAULT_TENANT, "alice", "assistant", "ctx_1", rec)
    lost = await records.claim_context(
        DEFAULT_TENANT, "alice", "assistant", "ctx_1", task_id="tsk_2", expected="tsk_0"
    )
    assert lost is False
    assert await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1") == rec
    won = await records.claim_context(
        DEFAULT_TENANT, "alice", "assistant", "ctx_1", task_id="tsk_2", expected="tsk_1"
    )
    assert won is True
    got = await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1")
    assert got is not None
    assert (got.latest_task_id, got.backend_cursor) == ("tsk_2", "resp_1")
    assert got.updated_at > rec.updated_at


async def test_claim_context_refuses_a_new_context_that_exists(records) -> None:
    await records.put_context(
        DEFAULT_TENANT, "alice", "assistant", "ctx_1", context("tsk_1")
    )
    lost = await records.claim_context(
        DEFAULT_TENANT, "alice", "assistant", "ctx_1", task_id="tsk_2", expected=None
    )
    assert lost is False
    got = await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1")
    assert got is not None and got.latest_task_id == "tsk_1"


async def test_claim_context_is_true_for_its_own_task(records) -> None:
    rec = context("tsk_2")
    await records.put_context(DEFAULT_TENANT, "alice", "assistant", "ctx_1", rec)
    again = await records.claim_context(
        DEFAULT_TENANT, "alice", "assistant", "ctx_1", task_id="tsk_2", expected="tsk_1"
    )
    assert again is True
    assert await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1") == rec


async def test_set_cursor_keeps_the_latest_task(records) -> None:
    await records.put_context(
        DEFAULT_TENANT, "alice", "assistant", "ctx_1", context("tsk_2")
    )
    await records.set_cursor(
        DEFAULT_TENANT, "alice", "assistant", "ctx_1", "resp_9", task_id="tsk_1"
    )
    got = await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1")
    assert got is not None
    assert (got.latest_task_id, got.backend_cursor) == ("tsk_2", "resp_9")


async def test_set_cursor_creates_a_missing_context(records) -> None:
    await records.set_cursor(
        DEFAULT_TENANT, "alice", "assistant", "ctx_1", "resp_9", task_id="tsk_1"
    )
    got = await records.context(DEFAULT_TENANT, "alice", "assistant", "ctx_1")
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
    assert await records.wait(DEFAULT_TENANT, t.task_id, after=0, timeout=5) == t
    assert reads.count(task_key(DEFAULT_TENANT, t.task_id)) == 1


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
            await records.wait(DEFAULT_TENANT, t.task_id, after=0, timeout=ENDS)
        assert await records.wait(DEFAULT_TENANT, t.task_id, after=0, timeout=0) == t


async def test_a_wait_on_a_real_closed_bus_raises_watch_stopped(
    app, engine, store
) -> None:
    """The premise, against kubed-mcp itself: a ``Bus`` left (as the server's is when
    it stops) answers a wait at once. A bus of its own on the app's engine, so the
    app's bus is left open for teardown."""
    from kubed.mcp.entrypoints import Implementations
    from kubed.mcp.store import Engine

    from kubed.hotline.config import HubSettings, MailSettings
    from kubed.hotline.hub import Jobs, TaskRecords, Turns

    engines = await app.resolve(Implementations[Engine])
    shared = await engines.load(engine["store"]["engine"])
    async with Bus(shared, prefix=engine["store"]["prefix"]) as bus:
        pass
    records = TaskRecords(
        store,
        bus,
        await app.resolve(HubSettings),
        await app.resolve(MailSettings),
        await app.resolve(Turns),
        await app.resolve(Jobs),
        await app.resolve(BackendRegistry),
    )
    t = task()
    await records.create(t)
    async with asyncio.timeout(ENDS):
        with pytest.raises(WatchStopped):
            await records.wait(DEFAULT_TENANT, t.task_id, after=0, timeout=ENDS)


async def test_a_page_token_with_stray_characters_is_refused(records) -> None:
    t = task()
    await records.create(t)
    token = records_module._token(t)
    await records.list(
        DEFAULT_TENANT, "alice", TaskQuery(agent="assistant", page_token=token)
    )
    with pytest.raises(
        InvalidRequest, match="page_token is not one this server issued"
    ):
        await records.list(
            DEFAULT_TENANT,
            "alice",
            TaskQuery(agent="assistant", page_token=token + "!"),
        )


def test_a_task_record_round_trips_its_box() -> None:
    assert task().box is None
    record = task(box="mbr_abc")
    assert TaskRecord.model_validate_json(record.model_dump_json()).box == "mbr_abc"


# --- Tenants (TNT-4, STA-1) ---


async def keys_of(store) -> list[str]:
    return sorted([k async for k in store.keys("")])


async def test_a_task_lives_under_its_tenants_key(records, store) -> None:
    t = task(tenant="work", caller="alice", context_id="ctx_9")
    await records.create(t)
    assert await store.get(f"t:work:task:{t.task_id}") is not None
    assert await store.get("t:work:idx:caller:alice") == [[t.task_id, t.created_at]]
    assert await store.get("t:work:idx:ctx:alice:default/assistant:ctx_9") == [
        t.task_id
    ]
    assert await records.get("work", t.task_id) == t


def test_context_open_and_answer_keys_carry_the_tenant() -> None:
    from kubed.hotline.hub import records as r

    assert r.task_key("work", "tsk_1") == "t:work:task:tsk_1"
    assert r.context_key("work", "alice", "ns/a", "c1") == "t:work:ctx:alice:ns/a:c1"
    assert r.open_key("work", "alice", "ns/a") == "t:work:open:default/alice:ns/a"
    assert r.answer_key("work", "msg_1") == "t:work:ans:msg_1"
    assert r.caller_index_key("work", "alice") == "t:work:idx:caller:alice"
    assert (
        r.context_index_key("work", "alice", "ns/a", "c1")
        == "t:work:idx:ctx:alice:ns/a:c1"
    )


async def test_default_has_the_same_layout(records, store) -> None:
    t = task(tenant="default", box="mbr_1")
    await records.create(t)
    await records.claim_context(
        "default", "alice", "ns/a", "c1", task_id="tsk_1", expected=None
    )
    await records.remember_answer("default", "msg_1", "tsk_1")
    keys = await keys_of(store)
    assert keys
    assert all(k.startswith("t:default:") for k in keys)
    assert f"t:default:task:{t.task_id}" in keys
    assert "t:default:open:default/alice:default/assistant" in keys


async def test_a_task_of_another_tenant_is_missing(records) -> None:
    t = task(tenant="work")
    await records.create(t)
    assert await records.get("work", t.task_id) == t
    assert await records.get("personal", t.task_id) is None
    assert await records.update("personal", t.task_id, lambda old: old) is None
    assert await records.wait("personal", t.task_id, after=0, timeout=0) is None
    page = await records.list("personal", t.caller, TaskQuery(agent=t.agent))
    assert page.tasks == [] and page.total == 0
    assert (await records.list("work", t.caller, TaskQuery(agent=t.agent))).total == 1


async def test_contexts_open_lists_and_answers_are_per_tenant(records) -> None:
    claim = records.claim_context
    assert await claim("work", "a", "ns/x", "c1", task_id="t1", expected=None)
    assert await records.context("personal", "a", "ns/x", "c1") is None
    assert await claim("personal", "a", "ns/x", "c1", task_id="t2", expected=None)
    assert (await records.context("work", "a", "ns/x", "c1")).latest_task_id == "t1"
    assert (await records.context("personal", "a", "ns/x", "c1")).latest_task_id == "t2"
    work = task(tenant="work", caller="a", agent="ns/x", box="mbr_1")
    await records.create(work)
    assert await records.open_tasks("personal", "a", "ns/x") == []
    personal = task(tenant="personal", caller="a", agent="ns/x", box="mbr_1")
    await records.create(personal)
    assert [r.task_id for r in await records.open_tasks("work", "a", "ns/x")] == [
        work.task_id
    ]
    await records.remember_answer("work", "m1", "t1")
    assert await records.answered("personal", "m1") is None
    assert await records.answered("work", "m1") == "t1"


async def test_the_caller_index_and_listing_are_per_tenant(records) -> None:
    mine = [task(tenant="work", caller="alice") for _ in range(3)]
    other = [task(tenant="personal", caller="alice") for _ in range(2)]
    bob = task(tenant="work", caller="bob")
    for t in [*mine, *other, bob]:
        await records.create(t)
    query = TaskQuery(agent="default/assistant", page_size=2)
    work = await records.list("work", "alice", query)
    personal = await records.list("personal", "alice", query)
    assert {t.task_id for t in work.tasks} <= {t.task_id for t in mine}
    assert {t.task_id for t in personal.tasks} == {t.task_id for t in other}
    assert (work.total, personal.total) == (3, 2)
    assert work.next_page_token
    # A token one tenant issued finds nothing of the other's that it didn't issue.
    again = await records.list(
        "personal",
        "alice",
        query.model_copy(update={"page_token": work.next_page_token}),
    )
    assert {t.task_id for t in again.tasks} <= {t.task_id for t in other}
    assert not {t.task_id for t in again.tasks} & {t.task_id for t in mine}
    assert (await records.list("work", "bob", query)).total == 1


async def test_a_record_whose_tenant_differs_reads_as_missing(
    records, store, caplog
) -> None:
    t = task(tenant="personal")
    await store.put(f"t:work:task:{t.task_id}", t.model_dump(mode="json"))
    with caplog.at_level("WARNING"):
        assert await records.get("work", t.task_id) is None
        assert await records.update("work", t.task_id, lambda old: old) is None
    assert caplog.records
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "personal" not in text and t.task_id not in text and "work" not in text
    assert await store.get(f"t:work:task:{t.task_id}") == t.model_dump(mode="json")


async def test_every_key_hotline_writes_is_in_a_tenant(records, store) -> None:
    for tenant in ("work", "personal"):
        await records.create(task(tenant=tenant, box="mbr_1"))
        await records.claim_context(
            tenant, "alice", "ns/a", "c1", task_id="t1", expected=None
        )
        await records.remember_answer(tenant, "m1", "t1")
        await records.index_job("main", f"resp_{tenant}", tenant, "t1")
    await records.first_delivery("main", "msg_1")
    keys = await keys_of(store)
    assert len(keys) > 10
    assert "t:work:open:default/alice:default/assistant" in keys
    # A backend's event keys alone carry no tenant (STA-1, TNT-4): the response index
    # and the delivery note, and nothing else.
    tenantless = [
        k for k in keys if not k.startswith(("t:work:", "t:personal:", "inbox:t:"))
    ]
    assert sorted(tenantless) == [
        "b:main:evt:" + hashlib.sha256(b"msg_1").hexdigest(),
        "b:main:resp:resp_personal",
        "b:main:resp:resp_work",
    ]


async def test_the_response_index_round_trips(records, store) -> None:
    await records.index_job("main", "resp_1", "work", "tsk_1")
    assert await store.get("b:main:resp:resp_1") == {
        "tenant": "work",
        "task_id": "tsk_1",
    }
    assert await records.job_task("main", "resp_1") == ("work", "tsk_1")
    assert await records.job_task("other", "resp_1") is None
    assert await records.job_task("main", "resp_2") is None
    assert await records.job_task("main", "resp 1") is None
    for backend, rest in (("main", "resp:a b"), ("main", "resp:\x00"), ("Main", "x")):
        with pytest.raises(ValueError):
            records_module.backend_key(backend, rest)


@pytest.mark.usefixtures("racy")
async def test_a_context_race_in_one_tenant_leaves_the_other_untouched(
    records,
) -> None:
    won = await asyncio.gather(
        *(
            records.claim_context(
                "work", "a", "ns/x", "c1", task_id=f"t{i}", expected=None
            )
            for i in range(4)
        ),
        records.claim_context(
            "personal", "a", "ns/x", "c1", task_id="p1", expected=None
        ),
    )
    assert won[-1] is True and sum(won[:-1]) == 1
    assert (await records.context("personal", "a", "ns/x", "c1")).latest_task_id == "p1"


async def test_cancel_and_changed_topics_carry_the_tenant(app, records) -> None:
    from kubed.hotline.hub import records as r

    assert r.cancel_topic("work", "tsk_1") == "t:work:cancel:task:tsk_1"
    assert r.topic("work", "news") == "t:work:news"
    assert r.changed_topic("work", "tsk_1") == "changed:t:work:task:tsk_1"
    bus = await app.resolve(Bus)
    t = task(tenant="work")
    await records.create(t)
    async with (
        bus.listen(f"changed:t:work:task:{t.task_id}") as mine,
        bus.listen(f"changed:t:personal:task:{t.task_id}") as theirs,
    ):
        await records.update("work", t.task_id, lambda old: old.model_copy())
        async with asyncio.timeout(ENDS):
            heard = await mine.__anext__()
        assert heard["key"] == f"t:work:task:{t.task_id}"
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.3):
                await theirs.__anext__()


def test_a_task_record_requires_and_round_trips_its_tenant() -> None:
    with pytest.raises(ValueError):
        TaskRecord.model_validate(
            {k: v for k, v in task().model_dump().items() if k != "tenant"}
        )
    t = task(tenant="work")
    assert TaskRecord.model_validate(t.model_dump(mode="json")).tenant == "work"


ASKER, ANSWERER = "ops/x", "default/alice"


def mail(**overrides: Any) -> TaskRecord:
    return task(caller=ASKER, agent="alice", box="mbr_1", **overrides)


def open_key_of() -> str:
    return records_module.open_key(DEFAULT_TENANT, ASKER, ANSWERER)


async def open_ids(records) -> list[str]:
    found = await records.open_tasks(DEFAULT_TENANT, ASKER, ANSWERER)
    return [r.task_id for r in found]


async def end(records, task_id: str) -> None:
    await records.update(
        DEFAULT_TENANT,
        task_id,
        lambda old: old.model_copy(update={"state": TaskState.CANCELLED}),
    )


async def test_a_mail_task_joins_the_open_list_and_leaves_when_it_ends(
    records, store
) -> None:
    a, b = mail(), mail()
    await records.create(a)
    await records.create(b)
    assert await open_ids(records) == [a.task_id, b.task_id]
    await end(records, a.task_id)
    assert await open_ids(records) == [b.task_id]
    await end(records, b.task_id)
    assert await open_ids(records) == []
    assert await store.get(open_key_of()) is None


async def test_a_task_with_no_box_never_joins_the_open_list(records, store) -> None:
    await records.create(task(caller=ASKER, agent="alice"))
    assert await open_ids(records) == []
    assert await store.get(open_key_of()) is None


async def test_the_open_list_skips_and_prunes_ended_ids(records, store) -> None:
    done = mail(state=TaskState.COMPLETED)
    await records.create(done)
    await store.put(open_key_of(), ["tsk_gone", done.task_id], ttl=600)
    fresh = mail()
    await records.create(fresh)
    assert await open_ids(records) == [fresh.task_id]
    assert await store.get(open_key_of()) == [fresh.task_id]


async def test_an_ended_id_in_the_list_is_skipped_by_the_reader(records, store) -> None:
    done = mail(state=TaskState.COMPLETED)
    await records.create(done)
    await store.put(open_key_of(), [done.task_id], ttl=600)
    assert await open_ids(records) == []


async def test_creating_a_mail_task_twice_lists_it_once(records) -> None:
    a = mail()
    await records.create(a)
    await records.create(a)
    assert await open_ids(records) == [a.task_id]


@pytest.mark.usefixtures("racy")
@pytest.mark.parametrize("round_", range(6))
async def test_two_mail_creates_at_once_both_join(records, round_: int) -> None:
    a, b = mail(), mail()
    await asyncio.gather(records.create(a), records.create(b))
    assert sorted(await open_ids(records)) == sorted([a.task_id, b.task_id])


async def test_the_open_list_outlives_both_waits_by_60(app, records) -> None:
    from kubed.mcp.store import Store

    await records.create(mail())
    store = await app.resolve(Store)
    conn = await store._conn()
    ttl = await conn.ttl(store._full(open_key_of()))
    limit = 2 * 43200 + 60  # to be read, then answered, plus 60 s (STA-1)
    assert 0 < ttl <= limit
    assert ttl > limit - 30


async def test_a_failed_drop_does_not_fail_the_update(
    records, store, monkeypatch, caplog
) -> None:
    a = mail()
    await records.create(a)
    real = store.update

    async def update(key, *args, **kwargs):
        if ":open:" in key:
            raise RuntimeError("redis.example.com")
        return await real(key, *args, **kwargs)

    monkeypatch.setattr(store, "update", update)
    with caplog.at_level("WARNING"):
        out = await records.update(
            DEFAULT_TENANT,
            a.task_id,
            lambda old: old.model_copy(update={"state": TaskState.CANCELLED}),
        )
    assert out is not None and out.state == TaskState.CANCELLED
    warned = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1
    assert "RuntimeError" in warned[0].getMessage()
    assert "redis.example.com" not in caplog.text


async def test_the_open_list_is_capped(records, store, monkeypatch) -> None:
    monkeypatch.setattr(records_module, "OPEN_MAX", 3)
    made = [mail() for _ in range(5)]
    for t in made:
        await records.create(t)
    expected = [t.task_id for t in made[2:]]
    assert await store.get(open_key_of()) == expected
    assert await open_ids(records) == expected


async def test_a_failed_join_does_not_fail_the_create(
    records, store, monkeypatch, caplog
) -> None:
    real = store.update

    async def update(key, *args, **kwargs):
        if ":open:" in key:
            raise RuntimeError("redis.example.com")
        return await real(key, *args, **kwargs)

    monkeypatch.setattr(store, "update", update)
    a = mail()
    with caplog.at_level("WARNING"):
        out = await records.create(a)
    assert out.task_id == a.task_id
    assert await records.get(DEFAULT_TENANT, a.task_id) is not None
    warned = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1
    assert "RuntimeError" in warned[0].getMessage()
    assert "redis.example.com" not in caplog.text


# A conversation's queue (STA-17, STA-18).


@pytest.fixture
def queued(app, records, docket):
    """``records``, whose head's leave queues its turns on ``docket``."""
    from kubed.mcp.tasks import Docket

    app.override(Docket, docket)
    return records


def in_queue(**overrides: Any) -> TaskRecord:
    return task(context_id="ctx_q", queue=True, **overrides)


def queue_key_of() -> str:
    return records_module.queue_key(DEFAULT_TENANT, "alice", "assistant", "ctx_q")


async def made(records, count: int) -> list[str]:
    ids = []
    for _ in range(count):
        ids.append((await records.create(in_queue())).task_id)
    return ids


async def end_as(records, task_id: str, state: TaskState = TaskState.COMPLETED):
    return await records.update(
        DEFAULT_TENANT, task_id, lambda old: old.model_copy(update={"state": state})
    )


def turn_of(task_id: str) -> tuple[str, tuple]:
    return (turn_key(DEFAULT_TENANT, task_id, 1), (DEFAULT_TENANT, task_id, 1))


async def test_a_queued_task_joins_its_conversations_queue_at_create(
    queued, store
) -> None:
    a, b = await made(queued, 2)
    assert await store.get(queue_key_of()) == [[a, 1], [b, 1]]


async def test_a_redelivered_create_joins_once(queued, store) -> None:
    a = in_queue()
    await queued.create(a)
    await queued.create(a)
    assert await store.get(queue_key_of()) == [[a.task_id, 1]]


@pytest.mark.parametrize(
    "record", [in_queue(state=TaskState.CANCELLED), task(context_id="ctx_q")]
)
async def test_a_task_created_ended_or_unqueued_joins_no_queue(
    queued, store, record: TaskRecord
) -> None:
    await queued.create(record)
    assert await store.get(queue_key_of()) is None


@pytest.mark.parametrize(
    "ending", [TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED]
)
async def test_an_ending_write_leaves_the_queue_however_it_ends(
    queued, store, ending: TaskState
) -> None:
    a, b = await made(queued, 2)
    await end_as(queued, a, ending)
    assert await store.get(queue_key_of()) == [[b, 1]]
    await end_as(queued, b, ending)
    assert await store.get(queue_key_of()) is None


async def test_a_task_at_an_input_stays_the_head(queued, docket) -> None:
    a, b = await made(queued, 2)
    await end_as(queued, a, TaskState.INPUT_REQUIRED)
    assert await queued.head(DEFAULT_TENANT, "alice", "assistant", "ctx_q") == (a, 1)
    second = await queued.get(DEFAULT_TENANT, b)
    assert second is not None and not await queued.is_head(second)
    assert docket.added == []


async def test_a_reader_skips_a_head_whose_record_is_gone(queued, store) -> None:
    a, b = await made(queued, 2)
    await store.delete(task_key(DEFAULT_TENANT, a))
    assert await queued.head(DEFAULT_TENANT, "alice", "assistant", "ctx_q") == (b, 1)
    second = await queued.get(DEFAULT_TENANT, b)
    assert second is not None and await queued.is_head(second)
    c = (await queued.create(in_queue())).task_id
    assert await store.get(queue_key_of()) == [[b, 1], [c, 1]], "the join prunes"


async def test_a_task_with_no_entry_is_the_head(queued) -> None:
    await made(queued, 1)
    assert await queued.is_head(in_queue())


async def test_a_redelivered_create_joins_when_its_first_join_failed(
    queued, store, monkeypatch, caplog
) -> None:
    real = store.update
    failed: list[str] = []

    async def update(key, *args, **kwargs):
        if ":queue:" in key and not failed:
            failed.append(key)
            raise RuntimeError("redis.example.com")
        return await real(key, *args, **kwargs)

    monkeypatch.setattr(store, "update", update)
    a = in_queue()
    with caplog.at_level("WARNING"):
        await queued.create(a)
    assert await store.get(queue_key_of()) is None
    assert "RuntimeError" in caplog.text and "redis.example.com" not in caplog.text
    await queued.create(a)
    assert await store.get(queue_key_of()) == [[a.task_id, 1]]


async def test_the_heads_leave_queues_the_next_turn_once(queued, docket) -> None:
    a, b, _c = await made(queued, 3)
    await end_as(queued, a)
    assert docket.added == [turn_of(b)]


async def test_a_leave_behind_the_head_queues_nothing(queued, docket, store) -> None:
    a, b = await made(queued, 2)
    await end_as(queued, b, TaskState.CANCELLED)
    assert docket.added == []
    assert await store.get(queue_key_of()) == [[a, 1]]


@pytest.mark.usefixtures("racy")
async def test_a_head_and_its_successor_ending_together_start_the_third(
    queued, docket
) -> None:
    a, b, c = await made(queued, 3)
    await asyncio.gather(end_as(queued, a), end_as(queued, b, TaskState.CANCELLED))
    assert turn_of(c) in docket.added
    assert {key for key, _ in docket.added} <= {turn_of(b)[0], turn_of(c)[0]}


async def test_a_second_write_to_an_ended_task_queues_nothing(queued, docket) -> None:
    a, b = await made(queued, 2)
    await end_as(queued, a)
    await queued.update(
        DEFAULT_TENANT, a, lambda old: old.model_copy(update={"status_message": "x"})
    )
    assert docket.added == [turn_of(b)]


async def test_a_failed_enqueue_never_fails_the_write(records, caplog) -> None:
    """No Docket resolves outside a serving server: the enqueue is ``NoScheduler``."""
    a, _b = await made(records, 2)
    with caplog.at_level("WARNING"):
        ended = await end_as(records, a)
    assert ended is not None and ended.state == TaskState.COMPLETED
    warned = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1
    assert "NoScheduler" in warned[0].getMessage()


@pytest.mark.usefixtures("racy")
@pytest.mark.parametrize("round_", range(6))
async def test_two_creates_racing_both_join(queued, store, round_: int) -> None:
    a, b = in_queue(), in_queue()
    await asyncio.gather(queued.create(a), queued.create(b))
    entries = await store.get(queue_key_of())
    assert sorted(entries) == sorted([[a.task_id, 1], [b.task_id, 1]])


async def test_a_queue_lives_context_ttl(app, queued) -> None:
    from kubed.mcp.store import Store

    from kubed.hotline.config import HubSettings

    await made(queued, 1)
    store = await app.resolve(Store)
    conn = await store._conn()
    ttl = await conn.ttl(store._full(queue_key_of()))
    limit = (await app.resolve(HubSettings)).context_ttl
    assert limit - 30 < ttl <= limit


# ``told``, and the outcome list (DOM-8, MAIL-34, STA-1).

SENDER = "default/alice"
OUTCOMES = "t:default:outcomes:default/alice"


async def sent(records, **overrides: Any) -> TaskRecord:
    """alice's task to ``default/docs``, working at turn 1."""
    fields: dict[str, Any] = {
        "caller": SENDER,
        "agent": "default/docs",
        "state": TaskState.WORKING,
        "turn": 1,
    }
    made = task(**{**fields, **overrides})
    return await records.create(made)


async def returned(
    records, task_id: str, state: TaskState, turn: int, caller: str = SENDER
) -> None:
    await records.returned(DEFAULT_TENANT, caller, task_id, state, turn)


async def told(records, task_id: str) -> str | None:
    stored = await records.get(DEFAULT_TENANT, task_id)
    assert stored is not None
    return stored.told


async def outcome_ids(records) -> list[str]:
    return [r.task_id for r in await records.outcomes(DEFAULT_TENANT, SENDER)]


async def test_an_end_after_a_return_is_mailed_once(app, records, store) -> None:
    t = await sent(records)
    await returned(records, t.task_id, TaskState.WORKING, 1)
    assert await told(records, t.task_id) == "working:1"
    once = await records.get(DEFAULT_TENANT, t.task_id)
    # ``told`` is never shown (DOM-8): its write keeps the shown ``updated_at``.
    assert once is not None
    assert (once.updated_at, once.version) == (t.updated_at, t.version + 1)
    await returned(records, t.task_id, TaskState.WORKING, 1)
    assert await records.get(DEFAULT_TENANT, t.task_id) == once
    bus = await app.resolve(Bus)
    async with bus.listen("t:default:landed:default/alice") as landed:
        await end_as(records, t.task_id)
        async with asyncio.timeout(ENDS):
            assert await landed.__anext__() == t.task_id
    assert await outcome_ids(records) == [t.task_id]
    assert await told(records, t.task_id) == "completed:1"
    await store.delete(OUTCOMES)
    await records.update(
        DEFAULT_TENANT, t.task_id, lambda old: old.model_copy(update={"turn": 1})
    )
    assert await store.get(OUTCOMES) is None


async def test_an_end_while_a_call_waits_is_not_mailed(records, store) -> None:
    t = await sent(records)
    await end_as(records, t.task_id)
    assert await outcome_ids(records) == []
    assert await told(records, t.task_id) is None
    await returned(records, t.task_id, TaskState.COMPLETED, 1)
    assert await outcome_ids(records) == []
    assert await told(records, t.task_id) == "completed:1"
    assert await store.get(OUTCOMES) is None


async def test_a_return_after_the_end_mails_it(records, store) -> None:
    t = await sent(records)
    await end_as(records, t.task_id, TaskState.FAILED)
    await returned(records, t.task_id, TaskState.WORKING, 1)
    assert await outcome_ids(records) == [t.task_id]
    assert await told(records, t.task_id) == "failed:1"
    await store.delete(OUTCOMES)
    await returned(records, t.task_id, TaskState.WORKING, 1)
    assert await store.get(OUTCOMES) is None


async def asked_then_answered(records) -> TaskRecord:
    """A task its call returned at its input at turn 1, now working on the answer's
    turn 2."""
    t = await sent(records, state=TaskState.INPUT_REQUIRED)
    await returned(records, t.task_id, TaskState.INPUT_REQUIRED, 1)
    await records.update(
        DEFAULT_TENANT,
        t.task_id,
        lambda old: old.model_copy(update={"state": TaskState.WORKING, "turn": 2}),
    )
    return t


async def test_an_answers_turn_is_not_mailed_until_returned(records) -> None:
    """Review Focus 1: the answering call returns the end, so nothing is mailed; the
    asking call's ``told`` names the earlier turn."""
    answered = await asked_then_answered(records)
    await end_as(records, answered.task_id)
    assert await outcome_ids(records) == []
    await returned(records, answered.task_id, TaskState.COMPLETED, 2)
    assert await outcome_ids(records) == []
    assert await told(records, answered.task_id) == "completed:2"

    left = await asked_then_answered(records)
    await returned(records, left.task_id, TaskState.WORKING, 2)
    await end_as(records, left.task_id)
    assert await outcome_ids(records) == [left.task_id]
    assert await told(records, left.task_id) == "completed:2"


async def claimed(records, task_id: str, turn: int = 1) -> None:
    await records.update(
        DEFAULT_TENANT,
        task_id,
        lambda old: old.model_copy(update={"state": TaskState.WORKING, "turn": turn}),
    )


async def test_a_submitted_return_covers_the_turn_it_waits_to_run(records) -> None:
    """A task returned ``submitted`` at turn 0, before its claim moved it to turn 1,
    is mailed once its end at turn 1 is, the return before or after that end; a
    ``submitted`` return covers no later turn than that."""
    early = await sent(records, state=TaskState.SUBMITTED, turn=0)
    await returned(records, early.task_id, TaskState.SUBMITTED, 0)
    await claimed(records, early.task_id)
    await end_as(records, early.task_id)
    assert await outcome_ids(records) == [early.task_id]
    assert await told(records, early.task_id) == "completed:1"

    late = await sent(records, state=TaskState.SUBMITTED, turn=0)
    await claimed(records, late.task_id)
    await end_as(records, late.task_id)
    await returned(records, late.task_id, TaskState.SUBMITTED, 0)
    await returned(records, late.task_id, TaskState.SUBMITTED, 0)
    assert await outcome_ids(records) == [early.task_id, late.task_id]
    assert await told(records, late.task_id) == "completed:1"

    answered = await sent(records, state=TaskState.SUBMITTED, turn=0)
    await claimed(records, answered.task_id, turn=2)
    await end_as(records, answered.task_id)
    await returned(records, answered.task_id, TaskState.SUBMITTED, 0)
    assert await outcome_ids(records) == [early.task_id, late.task_id]
    assert await told(records, answered.task_id) is None


async def test_a_stale_return_leaves_a_later_one(records) -> None:
    """A door's return that names an earlier turn than ``told`` already does, such
    as an answer's call recording after a second answer's, changes nothing, so the
    end at the later turn is still mailed."""
    t = await sent(records, turn=2)
    await returned(records, t.task_id, TaskState.WORKING, 3)
    await returned(records, t.task_id, TaskState.WORKING, 2)
    assert await told(records, t.task_id) == "working:3"
    await claimed(records, t.task_id, turn=3)
    await end_as(records, t.task_id)
    assert await outcome_ids(records) == [t.task_id]


async def test_another_callers_return_changes_nothing(records) -> None:
    t = await sent(records)
    await returned(records, t.task_id, TaskState.WORKING, 1, caller="default/docs")
    stored = await records.get(DEFAULT_TENANT, t.task_id)
    assert stored is not None and (stored.told, stored.version) == (None, 0)


@pytest.mark.parametrize(
    "caller", ["default/anonymous", "default/a2a", "default/assistant"]
)
async def test_no_name_and_a_configured_name_get_no_outcome(
    records, store, caller: str
) -> None:
    t = await sent(records, caller=caller)
    await returned(records, t.task_id, TaskState.WORKING, 1, caller=caller)
    await end_as(records, t.task_id)
    assert await told(records, t.task_id) == "completed:1"
    assert await records.outcomes(DEFAULT_TENANT, caller) == []
    key = f"t:default:outcomes:{caller}"
    assert await store.get(key) is None


async def mailed(records) -> str:
    """A task of alice's, returned working, then ended: mailed."""
    t = await sent(records)
    await returned(records, t.task_id, TaskState.WORKING, 1)
    await end_as(records, t.task_id)
    return t.task_id


async def test_the_outcome_list_drops_its_oldest(records, monkeypatch) -> None:
    monkeypatch.setattr(records_module, "OPEN_MAX", 3)
    ids = [await mailed(records) for _ in range(5)]
    assert await outcome_ids(records) == ids[2:]


async def test_the_outcome_list_lives_inbox_ttl(app, records, store) -> None:
    conn = await store._conn()
    limit = 604800  # mail.inbox_ttl's default (STA-1)
    for _ in range(2):
        await mailed(records)
        ttl = await conn.ttl(store._full(OUTCOMES))
        assert limit - 1 <= ttl <= limit


async def test_an_expired_outcome_is_skipped(records, store) -> None:
    gone = await mailed(records)
    await store.delete(task_key(DEFAULT_TENANT, gone))
    assert await outcome_ids(records) == []
    assert await store.get(OUTCOMES) == [gone]
    kept = await mailed(records)
    assert await store.get(OUTCOMES) == [kept]


async def test_a_failed_post_never_fails_the_end(
    records, store, monkeypatch, caplog
) -> None:
    t = await sent(records)
    await returned(records, t.task_id, TaskState.WORKING, 1)
    real = store.update

    async def update(key, *args, **kwargs):
        if ":outcomes:" in key:
            raise RuntimeError("redis.example.com")
        return await real(key, *args, **kwargs)

    monkeypatch.setattr(store, "update", update)
    with caplog.at_level("WARNING"):
        out = await end_as(records, t.task_id)
    assert out is not None and (out.state, out.told) == (
        TaskState.COMPLETED,
        "completed:1",
    )
    warned = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1
    assert "RuntimeError" in warned[0].getMessage()
    assert "redis.example.com" not in caplog.text


@pytest.mark.usefixtures("racy")
async def test_a_racing_end_and_return_mail_once(app, records) -> None:
    """Each round posts once, whichever write wins: the landings heard, closed by a
    publish of our own, are the ids in order, none twice. Every other round starts
    the end first, so each write wins the race in some rounds."""
    bus = await app.resolve(Bus)
    landed = "t:default:landed:default/alice"
    ids = []
    async with bus.listen(landed) as heard:
        for round_ in range(20):
            t = await sent(records)
            ids.append(t.task_id)
            writes = [
                returned(records, t.task_id, TaskState.WORKING, 1),
                end_as(records, t.task_id),
            ]
            await asyncio.gather(*(writes if round_ % 2 else reversed(writes)))
            assert await told(records, t.task_id) == "completed:1"
        await bus.publish(landed, "done")
        posts = []
        async with asyncio.timeout(ENDS):
            async for message in heard:
                if message == "done":
                    break
                posts.append(message)
    assert posts == ids
    assert await outcome_ids(records) == ids


# --- Listen grants (MCP-43, STA-1) ---


def grant_of(identity: str = "default/docs@.other") -> ListenGrant:
    when = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    return ListenGrant(
        tenant=DEFAULT_TENANT, identity=identity, prefix="hl+", expires_at=when
    )


async def test_a_listen_grant_is_taken_once(app) -> None:
    inbox_records = await app.resolve(InboxRecords)
    given = grant_of()
    await inbox_records.grant_listen("ab" * 32, given)
    assert await inbox_records.take_listen(DEFAULT_TENANT, "ab" * 32) == given
    assert await inbox_records.take_listen(DEFAULT_TENANT, "ab" * 32) is None


@pytest.mark.usefixtures("racy")
async def test_two_takes_of_one_grant_race_to_one(app) -> None:
    inbox_records = await app.resolve(InboxRecords)
    await inbox_records.grant_listen("cd" * 32, grant_of())
    taken = await asyncio.gather(
        *(inbox_records.take_listen(DEFAULT_TENANT, "cd" * 32) for _ in range(2))
    )
    assert sorted(t is None for t in taken) == [False, True]


async def test_a_listen_key_is_per_tenant(app) -> None:
    inbox_records = await app.resolve(InboxRecords)
    digest = "ef" * 32
    assert listen_key("acme", digest) == f"t:acme:listen:{digest}"
    assert listen_key(DEFAULT_TENANT, digest) == f"t:default:listen:{digest}"
    await inbox_records.grant_listen(digest, grant_of())
    assert await inbox_records.take_listen("acme", digest) is None
    assert await inbox_records.take_listen(DEFAULT_TENANT, digest) is not None
