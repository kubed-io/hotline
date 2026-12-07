"""Member records, claims, presence and the roster (MBR-1, MBR-2, MBR-21)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest

from kubed.hotline.domain import (
    Joined,
    MemberRecord,
    hash_token,
    new_id,
    new_token,
    token_matches,
    utc_now,
)
from kubed.hotline.hub import MemberRecords
from kubed.hotline.hub import member_records as module
from kubed.hotline.hub.member_records import member_key_of

pytestmark = pytest.mark.unit

ENDS = 5.0


def member(**overrides: Any) -> MemberRecord:
    now = utc_now()
    fields: dict[str, Any] = {
        "member_key": new_id("mbr"),
        "namespace": "ops",
        "name": "a",
        "token_hash": hash_token("mtk_x"),
        "created_at": now,
        "updated_at": now,
    }
    return MemberRecord(**{**fields, **overrides})


async def live(members: MemberRecords, count: int) -> list[str]:
    """Keys that have records: a claim by a key with none can be taken over."""
    made = [member() for _ in range(count)]
    for m in made:
        await members.write(m)
    return [m.member_key for m in made]


async def test_write_get_and_ttl(state) -> None:
    from kubed.mcp.store import Store

    app = state(members={"ttl": 5, "join_ttl": 7, "undelivered_ttl": 3})
    members = await app.resolve(MemberRecords)
    store = await app.resolve(Store)
    seen: list[tuple[str, Any]] = []
    real = store.update

    async def spy(key: str, fn: Any, **kw: Any) -> Any:
        seen.append((key, kw.get("ttl")))
        return await real(key, fn, **kw)

    store.update = spy  # type: ignore[method-assign]
    m = member()
    await members.write(m)
    assert await members.get(m.member_key) == m
    assert await members.get("mbr_missing") is None
    assert seen == [(member_key_of(m.member_key), 10)]


async def test_presence_lapses_and_the_record_stays(members) -> None:
    m = member()
    await members.write(m)
    await members.set_presence(m.member_key, "h", 1)
    assert await members.present([m.member_key, "mbr_other"]) == [True, False]
    async with asyncio.timeout(ENDS):
        await asyncio.sleep(1.2)
    assert await members.present([m.member_key]) == [False]
    assert await members.get(m.member_key) == m


async def test_drop_presence(members) -> None:
    await members.set_presence("mbr_1", "h1", 60)
    await members.drop_presence("mbr_1", "h1")
    assert await members.present(["mbr_1"]) == [False]


async def test_presence_is_changed_only_by_the_hash_it_holds(members) -> None:
    assert await members.set_presence("mbr_1", "h1", 60)
    assert not await members.set_presence("mbr_1", "h2", 60)
    await members.drop_presence("mbr_1", "h2")
    assert await members.present(["mbr_1"]) == [True]
    assert await members.set_presence("mbr_1", "h1", 60)
    assert await members.set_presence("mbr_1", "h2", 60, takeover=True)
    await members.drop_presence("mbr_1", "h1")
    assert await members.present(["mbr_1"]) == [True]
    await members.drop_presence("mbr_1", "h2")
    assert await members.present(["mbr_1"]) == [False]
    await members.drop_presence("mbr_1", "h2")  # nothing there: no error


async def test_claim_name_gives_one_key(members) -> None:
    k1, k2 = await live(members, 2)
    assert await members.claim_name("ops", "a", k1) == k1
    assert await members.claim_name("ops", "a", k2) == k1
    assert await members.key_of("ops", "a") == k1
    await members.release_name("ops", "a", k2)
    assert await members.key_of("ops", "a") == k1
    await members.release_name("ops", "a", k1)
    assert await members.key_of("ops", "a") is None
    await members.release_name("ops", "a", k1)  # nothing there: no error


@pytest.mark.usefixtures("racy")
async def test_two_joins_of_one_name_make_one_key(members) -> None:
    keys = await live(members, 20)
    async with asyncio.timeout(ENDS):
        got = await asyncio.gather(*(members.claim_name("ops", "a", k) for k in keys))
    assert len(set(got)) == 1
    assert got[0] in keys
    assert await members.key_of("ops", "a") == got[0]


@pytest.mark.usefixtures("racy")
async def test_claim_member_id_is_one_holder_too(members) -> None:
    keys = await live(members, 20)
    async with asyncio.timeout(ENDS):
        got = await asyncio.gather(
            *(members.claim_member_id("claude:s1", k) for k in keys)
        )
    assert len(set(got)) == 1
    assert await members.key_of_member_id("claude:s1") == got[0]
    other = next(k for k in keys if k != got[0])
    await members.release_member_id("claude:s1", other)
    assert await members.key_of_member_id("claude:s1") == got[0]
    await members.release_member_id("claude:s1", got[0])
    assert await members.key_of_member_id("claude:s1") is None


@pytest.mark.usefixtures("racy")
async def test_update_is_a_compare_and_set(members) -> None:
    m = member()
    await members.write(m)

    def add(i: int):
        return lambda old: old.model_copy(
            update={"labels": {**old.labels, f"k{i}": "v"}}
        )

    async with asyncio.timeout(ENDS):
        await asyncio.gather(*(members.update(m.member_key, add(i)) for i in range(8)))
    got = await members.get(m.member_key)
    assert got is not None
    assert len(got.labels) == 8
    assert got.updated_at >= m.updated_at


async def test_update_keeps_on_none_and_misses_without_a_record(members) -> None:
    m = member()
    await members.write(m)
    assert await members.update(m.member_key, lambda old: None) == m
    assert await members.get(m.member_key) == m
    assert await members.update("mbr_missing", lambda old: old) is None


async def test_the_index_adds_first_drops_dead_and_caps(
    members, store, monkeypatch
) -> None:
    made = [member() for _ in range(4)]
    for m in made[:3]:
        await members.write(m)
        await members.index(m.member_key)
    await store.delete(member_key_of(made[1].member_key))
    await members.write(made[3])
    await members.index(made[3].member_key)
    assert await members.listing() == [
        made[3].member_key,
        made[2].member_key,
        made[0].member_key,
    ]
    monkeypatch.setattr(module, "MEMBER_INDEX_MAX", 3)
    extra = member()
    await members.write(extra)
    await members.index(extra.member_key)
    assert await members.listing() == [
        extra.member_key,
        made[3].member_key,
        made[2].member_key,
    ]
    await members.index(made[2].member_key)  # an older entry moves, never doubles
    assert (await members.listing())[0] == made[2].member_key
    assert len(await members.listing()) == 3


def test_token_helpers() -> None:
    assert hash_token("a") == hash_token("a")
    assert re.fullmatch(r"[0-9a-f]{64}", hash_token("a"))
    m = member(token_hash=hash_token("mtk_right"))
    assert token_matches(m, "mtk_right") is True
    assert token_matches(m, None) is False
    assert token_matches(m, "") is False
    assert token_matches(m, "mtk_wrong") is False
    a, b = new_token(), new_token()
    assert a != b
    assert a.startswith("mtk_")


def test_no_module_lists_keys() -> None:
    assert "keys(" not in Path(module.__file__).read_text()


async def test_a_name_claim_is_not_taken_from_a_record_less_holder(members) -> None:
    # A record-less name claim is an open box: its key is adopted (MAIL-6), never
    # replaced. A member id claim still is, as before.
    dead, new = new_id("mbr"), new_id("mbr")
    assert await members.claim_name("ops", "a", dead) == dead  # no record for it
    assert await members.claim_name("ops", "a", new) == dead
    assert await members.adoptable("ops", "a") == dead
    assert await members.key_of("ops", "a") == dead
    assert await members.claim_member_id("claude:s", dead) == dead
    assert await members.claim_member_id("claude:s", new) == new


async def test_a_live_holder_keeps_its_claim(members) -> None:
    live = member()
    await members.write(live)
    assert await members.claim_name("ops", "a", live.member_key) == live.member_key
    assert await members.claim_name("ops", "a", new_id("mbr")) == live.member_key


async def test_refresh_keeps_claims_and_the_roster_past_their_ttl(state) -> None:
    app = state(members={"ttl": 1, "join_ttl": 1, "undelivered_ttl": 1})
    members = await app.resolve(MemberRecords)
    m = member(member_id="claude:s1")
    await members.write(m)
    await members.claim_name(m.namespace, m.name, m.member_key)
    await members.claim_member_id("claude:s1", m.member_key)
    await members.index(m.member_key)
    async with asyncio.timeout(ENDS):
        for _ in range(4):  # 4 x 0.7s: past the 2 s the claims were first written for
            await asyncio.sleep(0.7)
            await members.write(m)
            await members.refresh(m)
    assert await members.key_of("ops", "a") == m.member_key
    assert await members.key_of_member_id("claude:s1") == m.member_key
    assert await members.listing() == [m.member_key]


async def test_refresh_never_takes_a_claim_another_key_holds(members) -> None:
    holder, other = member(member_id="claude:s1"), member()
    await members.write(holder)
    await members.claim_name("ops", "a", holder.member_key)
    await members.claim_member_id("claude:s1", holder.member_key)
    await members.refresh(other.model_copy(update={"member_id": "claude:s1"}))
    assert await members.key_of("ops", "a") == holder.member_key
    assert await members.key_of_member_id("claude:s1") == holder.member_key
    assert await members.listing() == [other.member_key]  # a roster entry only


async def test_refresh_does_not_make_a_claim_that_is_gone(members) -> None:
    m = member()
    await members.refresh(m)
    assert await members.key_of("ops", "a") is None


def test_joined_hides_its_token() -> None:
    joined = Joined(member_key="mbr_1", member_token="mtk_secret", address="ops/a")
    assert "mtk_" not in repr(joined)
    assert "mtk_" not in str(joined)
    assert joined.member_token == "mtk_secret"


async def test_create_writes_only_while_there_is_no_record(members) -> None:
    first, second = member(), member(member_key=new_id("mbr"))
    assert await members.create(first)
    assert not await members.create(first.model_copy(update={"title": "x"}))
    assert (await members.get(first.member_key)).title == first.title
    assert await members.create(second)


async def test_adoptable_is_a_claim_without_a_record(members) -> None:
    live = member()
    await members.write(live)
    await members.claim_name("ops", "a", live.member_key)
    assert await members.adoptable("ops", "a") is None
    assert await members.adoptable("ops", "nobody") is None


@pytest.mark.usefixtures("racy")
async def test_two_open_claims_agree_on_one_key(members) -> None:
    keys = [new_id("mbr") for _ in range(20)]
    async with asyncio.timeout(ENDS):
        got = await asyncio.gather(*(members.claim_open("ops", "a", k) for k in keys))
    assert len(set(got)) == 1
    assert got[0] in keys
