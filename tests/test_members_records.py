"""Member records, claims, presence and the roster (MBR-1, MBR-2, MBR-21)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Joined,
    MemberRecord,
    WakeRecord,
    hash_token,
    new_id,
    new_token,
    token_matches,
    utc_now,
)
from kubed.hotline.hub import MemberRecords
from kubed.hotline.hub import member_records as module
from kubed.hotline.hub.member_records import member_key_of, wake_index_key, wake_key

pytestmark = pytest.mark.unit

ENDS = 5.0


def member(**overrides: Any) -> MemberRecord:
    now = utc_now()
    fields: dict[str, Any] = {
        "tenant": DEFAULT_TENANT,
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

    app = state(members={"ttl": 5, "join_ttl": 7, "record_ttl": 11})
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
    assert await members.get(DEFAULT_TENANT, m.member_key) == m
    assert await members.get(DEFAULT_TENANT, "mbr_missing") is None
    assert seen == [(member_key_of(DEFAULT_TENANT, m.member_key), 11)]


async def test_presence_lapses_and_the_record_stays(members) -> None:
    m = member()
    await members.write(m)
    await members.set_presence(DEFAULT_TENANT, m.member_key, "h", 1)
    assert await members.present(DEFAULT_TENANT, [m.member_key, "mbr_other"]) == [
        True,
        False,
    ]
    async with asyncio.timeout(ENDS):
        await asyncio.sleep(1.2)
    assert await members.present(DEFAULT_TENANT, [m.member_key]) == [False]
    assert await members.get(DEFAULT_TENANT, m.member_key) == m


async def test_drop_presence(members) -> None:
    await members.set_presence(DEFAULT_TENANT, "mbr_1", "h1", 60)
    await members.drop_presence(DEFAULT_TENANT, "mbr_1", "h1")
    assert await members.present(DEFAULT_TENANT, ["mbr_1"]) == [False]


async def test_presence_is_changed_only_by_the_hash_it_holds(members) -> None:
    assert await members.set_presence(DEFAULT_TENANT, "mbr_1", "h1", 60)
    assert not await members.set_presence(DEFAULT_TENANT, "mbr_1", "h2", 60)
    await members.drop_presence(DEFAULT_TENANT, "mbr_1", "h2")
    assert await members.present(DEFAULT_TENANT, ["mbr_1"]) == [True]
    assert await members.set_presence(DEFAULT_TENANT, "mbr_1", "h1", 60)
    assert await members.set_presence(DEFAULT_TENANT, "mbr_1", "h2", 60, takeover=True)
    await members.drop_presence(DEFAULT_TENANT, "mbr_1", "h1")
    assert await members.present(DEFAULT_TENANT, ["mbr_1"]) == [True]
    await members.drop_presence(DEFAULT_TENANT, "mbr_1", "h2")
    assert await members.present(DEFAULT_TENANT, ["mbr_1"]) == [False]
    await members.drop_presence(
        DEFAULT_TENANT, "mbr_1", "h2"
    )  # nothing there: no error


async def test_a_stale_hash_is_written_over_or_dropped_only_when_held(members) -> None:
    assert await members.presence_holder(DEFAULT_TENANT, "mbr_1") is None
    assert await members.set_presence(DEFAULT_TENANT, "mbr_1", "h1", 60, stale="h0")
    assert not await members.set_presence(DEFAULT_TENANT, "mbr_1", "h2", 60, stale="h3")
    assert await members.presence_holder(DEFAULT_TENANT, "mbr_1") == "h1"
    assert await members.set_presence(DEFAULT_TENANT, "mbr_1", "h2", 60, stale="h1")
    assert await members.presence_holder(DEFAULT_TENANT, "mbr_1") == "h2"
    await members.drop_presence(DEFAULT_TENANT, "mbr_1", "h1", stale="h3")
    assert await members.present(DEFAULT_TENANT, ["mbr_1"]) == [True]
    await members.drop_presence(DEFAULT_TENANT, "mbr_1", "h1", stale="h2")
    assert await members.presence_holder(DEFAULT_TENANT, "mbr_1") is None


async def aged_presence(store: Any, key: str, token_hash: str, at: str) -> None:
    await store.update(
        module.presence_key(DEFAULT_TENANT, key),
        lambda _: {"at": at, "token_hash": token_hash},
        create=True,
        ttl=60,
    )


async def test_renew_presence_writes_a_lapsed_or_old_one_only(members, store) -> None:
    """MBR-26: a renewal writes a presence that is gone, or its own a minute old and
    more; never a fresh one, and never another hash's."""
    renew = members.renew_presence
    assert await renew(DEFAULT_TENANT, "mbr_1", "h1", 60, 60)  # lapsed: written
    assert not await renew(DEFAULT_TENANT, "mbr_1", "h1", 60, 60)  # fresh: kept
    await aged_presence(store, "mbr_1", "h1", "2026-01-01T00:00:00.000000Z")
    assert await renew(DEFAULT_TENANT, "mbr_1", "h1", 60, 60)  # old: written
    assert not await renew(DEFAULT_TENANT, "mbr_1", "h1", 60, 60)
    await aged_presence(store, "mbr_1", "h2", "2026-01-01T00:00:00.000000Z")
    assert not await renew(DEFAULT_TENANT, "mbr_1", "h1", 60, 60)  # a newer join's
    assert await members.presence_holder(DEFAULT_TENANT, "mbr_1") == "h2"
    await aged_presence(store, "mbr_1", "h1", "not a time")
    assert await renew(DEFAULT_TENANT, "mbr_1", "h1", 60, 60)  # unreadable: old


async def test_racing_renewals_write_once(members, racy) -> None:
    """Review Focus 5: proofs that race on a lapsed presence write it once."""
    async with asyncio.timeout(ENDS):
        wrote = await asyncio.gather(
            *(
                members.renew_presence(DEFAULT_TENANT, "mbr_1", "h1", 60, 60)
                for _ in range(5)
            )
        )
    assert sorted(wrote) == [False] * 4 + [True]


def test_a_grant_is_keyed_by_its_hash_under_its_tenant() -> None:
    import hashlib

    grant = "nxt_" + "ab" * 16
    digest = hashlib.sha256(grant.encode()).hexdigest()
    assert module.grant_key("acme", grant) == f"t:acme:grant:{digest}"
    assert grant not in module.grant_key("acme", grant)


async def test_a_grant_is_taken_once(members) -> None:
    grant = "nxt_" + "cd" * 16
    await members.put_grant(DEFAULT_TENANT, grant, "mbr_1", "h1")
    assert await members.take_grant("other", grant) is None
    assert await members.take_grant(DEFAULT_TENANT, grant) == {
        "member_key": "mbr_1",
        "token_hash": "h1",
    }
    assert await members.take_grant(DEFAULT_TENANT, grant) is None


async def test_a_grant_is_redeemed_once(members, racy) -> None:
    """Two takes of one grant at once: exactly one gets it."""
    grant = "nxt_" + "ef" * 16
    await members.put_grant(DEFAULT_TENANT, grant, "mbr_1", "h1")
    async with asyncio.timeout(ENDS):
        got = await asyncio.gather(
            members.take_grant(DEFAULT_TENANT, grant),
            members.take_grant(DEFAULT_TENANT, grant),
        )
    assert sorted(got, key=lambda g: g is None) == [
        {"member_key": "mbr_1", "token_hash": "h1"},
        None,
    ]


async def test_claim_name_gives_one_key(members) -> None:
    k1, k2 = await live(members, 2)
    assert await members.claim_name(DEFAULT_TENANT, "ops", "a", k1) == k1
    assert await members.claim_name(DEFAULT_TENANT, "ops", "a", k2) == k1
    assert await members.key_of(DEFAULT_TENANT, "ops", "a") == k1
    await members.release_name(DEFAULT_TENANT, "ops", "a", k2)
    assert await members.key_of(DEFAULT_TENANT, "ops", "a") == k1
    await members.release_name(DEFAULT_TENANT, "ops", "a", k1)
    assert await members.key_of(DEFAULT_TENANT, "ops", "a") is None
    await members.release_name(
        DEFAULT_TENANT, "ops", "a", k1
    )  # nothing there: no error


@pytest.mark.usefixtures("racy")
async def test_two_joins_of_one_name_make_one_key(members) -> None:
    keys = await live(members, 20)
    async with asyncio.timeout(ENDS):
        got = await asyncio.gather(
            *(members.claim_name(DEFAULT_TENANT, "ops", "a", k) for k in keys)
        )
    assert len(set(got)) == 1
    assert got[0] in keys
    assert await members.key_of(DEFAULT_TENANT, "ops", "a") == got[0]


@pytest.mark.usefixtures("racy")
async def test_claim_member_id_is_one_holder_too(members) -> None:
    keys = await live(members, 20)
    async with asyncio.timeout(ENDS):
        got = await asyncio.gather(
            *(members.claim_member_id(DEFAULT_TENANT, "claude:s1", k) for k in keys)
        )
    assert len(set(got)) == 1
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:s1") == got[0]
    other = next(k for k in keys if k != got[0])
    await members.release_member_id(DEFAULT_TENANT, "claude:s1", other)
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:s1") == got[0]
    await members.release_member_id(DEFAULT_TENANT, "claude:s1", got[0])
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:s1") is None


@pytest.mark.usefixtures("racy")
async def test_update_is_a_compare_and_set(members) -> None:
    m = member()
    await members.write(m)

    def add(i: int):
        return lambda old: old.model_copy(
            update={"labels": {**old.labels, f"k{i}": "v"}}
        )

    async with asyncio.timeout(ENDS):
        await asyncio.gather(
            *(members.update(DEFAULT_TENANT, m.member_key, add(i)) for i in range(8))
        )
    got = await members.get(DEFAULT_TENANT, m.member_key)
    assert got is not None
    assert len(got.labels) == 8
    assert got.updated_at >= m.updated_at


async def test_update_keeps_on_none_and_misses_without_a_record(members) -> None:
    m = member()
    await members.write(m)
    assert await members.update(DEFAULT_TENANT, m.member_key, lambda old: None) == m
    assert await members.get(DEFAULT_TENANT, m.member_key) == m
    assert await members.update(DEFAULT_TENANT, "mbr_missing", lambda old: old) is None


async def test_the_index_adds_first_drops_dead_and_caps(
    members, store, monkeypatch
) -> None:
    made = [member() for _ in range(4)]
    for m in made[:3]:
        await members.write(m)
        await members.index(DEFAULT_TENANT, m.member_key)
    await store.delete(member_key_of(DEFAULT_TENANT, made[1].member_key))
    await members.write(made[3])
    await members.index(DEFAULT_TENANT, made[3].member_key)
    assert await members.listing(DEFAULT_TENANT) == [
        made[3].member_key,
        made[2].member_key,
        made[0].member_key,
    ]
    monkeypatch.setattr(module, "MEMBER_INDEX_MAX", 3)
    extra = member()
    await members.write(extra)
    await members.index(DEFAULT_TENANT, extra.member_key)
    assert await members.listing(DEFAULT_TENANT) == [
        extra.member_key,
        made[3].member_key,
        made[2].member_key,
    ]
    await members.index(
        DEFAULT_TENANT, made[2].member_key
    )  # an older entry moves, never doubles
    assert (await members.listing(DEFAULT_TENANT))[0] == made[2].member_key
    assert len(await members.listing(DEFAULT_TENANT)) == 3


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
    assert (
        await members.claim_name(DEFAULT_TENANT, "ops", "a", dead) == dead
    )  # no record for it
    assert await members.claim_name(DEFAULT_TENANT, "ops", "a", new) == dead
    assert await members.adoptable(DEFAULT_TENANT, "ops", "a") == dead
    assert await members.key_of(DEFAULT_TENANT, "ops", "a") == dead
    assert await members.claim_member_id(DEFAULT_TENANT, "claude:s", dead) == dead
    assert await members.claim_member_id(DEFAULT_TENANT, "claude:s", new) == new


async def test_a_live_holder_keeps_its_claim(members) -> None:
    live = member()
    await members.write(live)
    assert (
        await members.claim_name(DEFAULT_TENANT, "ops", "a", live.member_key)
        == live.member_key
    )
    assert (
        await members.claim_name(DEFAULT_TENANT, "ops", "a", new_id("mbr"))
        == live.member_key
    )


async def test_refresh_keeps_claims_and_the_roster_past_their_ttl(state) -> None:
    app = state(members={"ttl": 1, "join_ttl": 1, "record_ttl": 2, "message_ttl": 1})
    members = await app.resolve(MemberRecords)
    m = member(member_id="claude:s1")
    await members.write(m)
    await members.claim_name(DEFAULT_TENANT, m.namespace, m.name, m.member_key)
    await members.claim_member_id(DEFAULT_TENANT, "claude:s1", m.member_key)
    await members.index(DEFAULT_TENANT, m.member_key)
    async with asyncio.timeout(ENDS):
        for _ in range(4):  # 4 x 0.7s: past the 2 s the claims were first written for
            await asyncio.sleep(0.7)
            await members.write(m)
            await members.refresh(m)
    assert await members.key_of(DEFAULT_TENANT, "ops", "a") == m.member_key
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:s1") == m.member_key
    assert await members.listing(DEFAULT_TENANT) == [m.member_key]


async def test_refresh_never_takes_a_claim_another_key_holds(members) -> None:
    holder, other = member(member_id="claude:s1"), member()
    await members.write(holder)
    await members.claim_name(DEFAULT_TENANT, "ops", "a", holder.member_key)
    await members.claim_member_id(DEFAULT_TENANT, "claude:s1", holder.member_key)
    await members.refresh(other.model_copy(update={"member_id": "claude:s1"}))
    assert await members.key_of(DEFAULT_TENANT, "ops", "a") == holder.member_key
    assert (
        await members.key_of_member_id(DEFAULT_TENANT, "claude:s1") == holder.member_key
    )
    assert await members.listing(DEFAULT_TENANT) == [
        other.member_key
    ]  # a roster entry only


async def test_refresh_does_not_make_a_claim_that_is_gone(members) -> None:
    m = member()
    await members.refresh(m)
    assert await members.key_of(DEFAULT_TENANT, "ops", "a") is None


def test_joined_hides_its_token() -> None:
    joined = Joined(member_key="mbr_1", member_token="mtk_secret", address="ops/a")
    assert "mtk_" not in repr(joined)
    assert "mtk_" not in str(joined)
    assert joined.member_token == "mtk_secret"


async def test_create_writes_only_while_there_is_no_record(members) -> None:
    first, second = member(), member(member_key=new_id("mbr"))
    assert await members.create(first)
    assert not await members.create(first.model_copy(update={"title": "x"}))
    assert (await members.get(DEFAULT_TENANT, first.member_key)).title == first.title
    assert await members.create(second)


async def test_adoptable_is_a_claim_without_a_record(members) -> None:
    live = member()
    await members.write(live)
    await members.claim_name(DEFAULT_TENANT, "ops", "a", live.member_key)
    assert await members.adoptable(DEFAULT_TENANT, "ops", "a") is None
    assert await members.adoptable(DEFAULT_TENANT, "ops", "nobody") is None


@pytest.mark.usefixtures("racy")
async def test_two_open_claims_agree_on_one_key(members) -> None:
    keys = [new_id("mbr") for _ in range(20)]
    async with asyncio.timeout(ENDS):
        got = await asyncio.gather(
            *(members.claim_open(DEFAULT_TENANT, "ops", "a", k) for k in keys)
        )
    assert len(set(got)) == 1
    assert got[0] in keys


# --- Tenants (TNT-4, MBR-15, STA-1) ---


def test_member_name_presence_and_id_keys_carry_the_tenant() -> None:
    assert module.member_key_of("work", "mbr_1") == "t:work:member:mbr_1"
    assert module.presence_key("work", "mbr_1") == "t:work:presence:mbr_1"
    assert module.name_key("work", "ops", "a") == "t:work:name:ops/a"
    assert module.member_id_key("work", "id1") == "t:work:mid:id1"


def test_the_roster_index_is_the_tenants_own() -> None:
    assert module.member_index_key("work") == "t:work:idx:members"
    assert module.member_index_key("default") == "t:default:idx:members"
    assert module.box_name("work", "mbr_1") == "t:work:mbr_1"
    assert not hasattr(module, "INDEX")


async def test_a_member_lives_under_its_tenants_key(members, store) -> None:
    m = member(tenant="work")
    await members.write(m)
    await members.claim_name("work", "ops", "a", m.member_key)
    await members.index("work", m.member_key)
    assert await store.get(f"t:work:member:{m.member_key}") is not None
    assert await store.get("t:work:name:ops/a") == {"key": m.member_key}
    assert await store.get("t:work:idx:members") == [m.member_key]
    assert [k async for k in store.keys("") if not k.startswith("t:work:")] == []


async def test_default_member_layout(members, store) -> None:
    m = member(tenant="default")
    await members.write(m)
    await members.set_presence("default", m.member_key, "h", 60)
    await members.index("default", m.member_key)
    keys = [k async for k in store.keys("")]
    assert keys and all(k.startswith("t:default:") for k in keys)


async def test_one_tenants_member_is_not_in_another(members) -> None:
    m = member(tenant="work", member_id="id1")
    await members.write(m)
    await members.claim_name("work", "ops", "a", m.member_key)
    await members.claim_member_id("work", "id1", m.member_key)
    await members.set_presence("work", m.member_key, "h", 60)
    await members.index("work", m.member_key)
    assert await members.get("work", m.member_key) == m
    assert await members.get("personal", m.member_key) is None
    assert await members.get_many("personal", [m.member_key]) == [None]
    assert await members.key_of("personal", "ops", "a") is None
    assert await members.key_of_member_id("personal", "id1") is None
    assert await members.present("personal", [m.member_key]) == [False]
    assert await members.listing("personal") == []
    assert await members.listing("work") == [m.member_key]
    other = member(tenant="personal")
    await members.write(other)
    assert await members.claim_name("work", "ops", "b", "k1") == "k1"
    assert await members.claim_name("personal", "ops", "b", "k2") == "k2"
    assert await members.claim_name("work", "ops", "b", "k3") == "k1"
    assert await members.update("personal", m.member_key, lambda old: old) is None


async def test_a_member_whose_tenant_differs_reads_as_missing(
    members, store, caplog
) -> None:
    m = member(tenant="personal")
    await store.put(f"t:work:member:{m.member_key}", m.model_dump(mode="json"))
    with caplog.at_level("WARNING"):
        assert await members.get("work", m.member_key) is None
        assert await members.get_many("work", [m.member_key]) == [None]
        assert await members.update("work", m.member_key, lambda old: old) is None
    assert caplog.records
    text = " ".join(r.getMessage() for r in caplog.records)
    assert not {"personal", "work", m.member_key} & set(text.split())
    assert "personal" not in text and m.member_key not in text


@pytest.mark.usefixtures("racy")
async def test_two_tenants_claim_one_name_without_seeing_each_other(members) -> None:
    mine = await live_in(members, "work", 3)
    theirs = await live_in(members, "personal", 3)
    won = await asyncio.gather(
        *(members.claim_name("work", "ops", "n", k) for k in mine),
        *(members.claim_name("personal", "ops", "n", k) for k in theirs),
    )
    assert len(set(won[:3])) == 1 and won[0] in mine
    assert len(set(won[3:])) == 1 and won[3] in theirs


async def live_in(members: MemberRecords, tenant: str, count: int) -> list[str]:
    made = [member(tenant=tenant) for _ in range(count)]
    for m in made:
        await members.write(m)
    return [m.member_key for m in made]


def test_a_member_record_requires_and_round_trips_its_tenant() -> None:
    with pytest.raises(ValueError):
        MemberRecord.model_validate(
            {k: v for k, v in member().model_dump().items() if k != "tenant"}
        )
    m = member(tenant="work")
    assert MemberRecord.model_validate(m.model_dump(mode="json")).tenant == "work"


def wake_of(
    tenant: str = DEFAULT_TENANT, key: str = "mbr_a", **overrides: Any
) -> WakeRecord:
    fields: dict[str, Any] = {
        "tenant": tenant,
        "member_key": key,
        "agent": "ops/a",
        "state": "pending",
        "since": utc_now(),
        "attempt": 1,
        "waiting": 1,
    }
    return WakeRecord(**{**fields, **overrides})


def test_wake_keys_carry_the_tenant() -> None:
    assert wake_key("work", "mbr_1") == "t:work:wake:mbr_1"
    assert wake_index_key("work") == "t:work:idx:wakes"


async def test_a_wake_lives_under_its_tenants_key(members, store) -> None:
    key = new_id("mbr")
    got = await members.update_wake("work", key, lambda old: wake_of("work", key))
    assert got == wake_of("work", key, since=got.since)
    assert await store.get(f"t:work:wake:{key}") is not None
    assert await store.get("t:work:idx:wakes") == [key]
    assert [k async for k in store.keys("") if not k.startswith("t:work:")] == []
    other = new_id("mbr")
    await members.update_wake("work", other, lambda old: wake_of("work", other))
    assert await members.wake_listing("work") == [other, key]
    assert await members.wake_listing("personal") == []


async def test_update_wake_creates_changes_and_keeps(members, store) -> None:
    key = new_id("mbr")
    seen: list[WakeRecord | None] = []

    def create(old: WakeRecord | None) -> WakeRecord | None:
        seen.append(old)
        return wake_of(key=key)

    made = await members.update_wake(DEFAULT_TENANT, key, create)
    assert seen == [None] and made is not None and made.waiting == 1
    bumped = await members.update_wake(
        DEFAULT_TENANT, key, lambda old: old.model_copy(update={"waiting": 2})
    )
    assert bumped is not None and bumped.waiting == 2
    kept = await members.update_wake(DEFAULT_TENANT, key, lambda old: None)
    assert kept == bumped
    assert await members.wake(DEFAULT_TENANT, key) == bumped
    assert await members.wakes(DEFAULT_TENANT, [key, "mbr_none"]) == [bumped, None]
    nothing = new_id("mbr")
    assert await members.update_wake(DEFAULT_TENANT, nothing, lambda old: None) is None
    assert await members.wake(DEFAULT_TENANT, nothing) is None
    assert await store.get(wake_key(DEFAULT_TENANT, nothing)) is None
    assert nothing not in await members.wake_listing(DEFAULT_TENANT)


async def test_a_wake_lives_message_ttl_from_its_last_write(state) -> None:
    from kubed.mcp.store import Store

    app = state(members={"ttl": 5, "join_ttl": 7, "message_ttl": 3})
    members = await app.resolve(MemberRecords)
    store = await app.resolve(Store)
    seen: list[tuple[str, Any]] = []
    real = store.update

    async def spy(key: str, fn: Any, **kw: Any) -> Any:
        seen.append((key, kw.get("ttl")))
        return await real(key, fn, **kw)

    store.update = spy  # type: ignore[method-assign]
    await members.update_wake(DEFAULT_TENANT, "mbr_a", lambda old: wake_of())
    assert (wake_key(DEFAULT_TENANT, "mbr_a"), 3) in seen
    assert (wake_index_key(DEFAULT_TENANT), 3) in seen


async def test_a_wake_of_another_tenant_is_missing(members, store, caplog) -> None:
    key = new_id("mbr")
    await members.update_wake("work", key, lambda old: wake_of("work", key))
    assert await members.wake("personal", key) is None
    assert await members.wakes("personal", [key]) == [None]
    foreign = wake_of("personal", key)
    await store.put(f"t:work:wake:{key}", foreign.model_dump(mode="json"))
    with caplog.at_level("WARNING"):
        assert await members.wake("work", key) is None
        assert await members.wakes("work", [key]) == [None]
        seen: list[Any] = []
        await members.update_wake("work", key, lambda old: seen.append(old))
        assert seen == [None]
    text = " ".join(r.getMessage() for r in caplog.records)
    assert caplog.records
    assert "personal" not in text and "work" not in text and key not in text


async def test_clear_wake_deletes_it_and_the_listing_drops_it_on_the_next_write(
    members, store
) -> None:
    first, second = new_id("mbr"), new_id("mbr")
    await members.update_wake(DEFAULT_TENANT, first, lambda old: wake_of(key=first))
    await members.clear_wake(DEFAULT_TENANT, first)
    assert await members.wake(DEFAULT_TENANT, first) is None
    assert await store.get(wake_key(DEFAULT_TENANT, first)) is None
    assert await members.wake_listing(DEFAULT_TENANT) == [first]
    await members.update_wake(DEFAULT_TENANT, second, lambda old: wake_of(key=second))
    assert await members.wake_listing(DEFAULT_TENANT) == [second]
    await members.clear_wake(DEFAULT_TENANT, "mbr_never")


@pytest.mark.usefixtures("racy")
async def test_racing_wake_writes_lose_nothing(members) -> None:
    key = new_id("mbr")
    await members.update_wake(
        DEFAULT_TENANT, key, lambda old: wake_of(key=key, waiting=0)
    )

    def add(old: WakeRecord | None) -> WakeRecord:
        assert old is not None
        return old.model_copy(update={"waiting": old.waiting + 1})

    async with asyncio.timeout(ENDS):
        await asyncio.gather(
            *(members.update_wake(DEFAULT_TENANT, key, add) for _ in range(10))
        )
    got = await members.wake(DEFAULT_TENANT, key)
    assert got is not None and got.waiting == 10
    assert await members.wake_listing(DEFAULT_TENANT) == [key]
