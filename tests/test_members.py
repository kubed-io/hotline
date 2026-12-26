"""The Members service: register, join, heartbeat, bind, leave, find (MBR-1, MBR-2,
MBR-15 to MBR-17, MBR-20 to MBR-22, MAIL-15)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from kubed.mcp.store import Store, StoreConflict, StoreUnavailable
from pydantic import ValidationError

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Heartbeat,
    InvalidRequest,
    Joined,
    MemberForbidden,
    MemberNotFound,
    NameTaken,
    Registration,
    hash_token,
    new_id,
    slug_of,
    token_matches,
)
from kubed.hotline.hub import Directory, MemberRecords, Members
from kubed.hotline.hub import members as members_module
from kubed.hotline.hub.member_records import presence_key
from tests.conftest import covering

pytestmark = pytest.mark.unit

ENDS = 5.0


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(members_module, "BACKOFF", (0,) * members_module.ATTEMPTS)


@pytest.fixture
async def service(app) -> Members:
    return await app.resolve(Members)


def join(name: str = "code-1", namespace: str = "ops", **kw: Any) -> Registration:
    return Registration(namespace=namespace, name=name, **kw)


def session(
    member_id: str = "claude:s1", namespace: str = "ops", **kw: Any
) -> Registration:
    return Registration(
        namespace=namespace, member_id=member_id, harness="claude", **kw
    )


SECRET = "secret"
BAD: list[dict[str, Any]] = [
    {"namespace": "ops"},
    {"namespace": "ops", "name": "a", "alias": "b"},
    {"namespace": "ops", "member_id": "claude:s", "harness": "claude", "name": "a"},
    {"namespace": "ops", "name": "Ops" + SECRET},
    {"namespace": "ops", "name": "a/b" + SECRET},
    {"namespace": "ops", "name": "a" * 65},
    {"namespace": "Ops" + SECRET, "name": "a"},
    {"namespace": "ops", "member_id": "claude:a b" + SECRET, "harness": "claude"},
    {"namespace": "ops", "member_id": "agy:x" + SECRET, "harness": "claude"},
    {"namespace": "ops", "member_id": "claude:" + "x" * 201, "harness": "claude"},
    {"namespace": "ops", "member_id": "claude:s"},
    {"namespace": "ops", "name": "a", "harness": "Claude" + SECRET},
    {"namespace": "ops", "name": "a", "labels": {f"k{i}": SECRET for i in range(33)}},
    {"namespace": "ops", "name": "a", "labels": {"-x" + SECRET: "v"}},
    {"namespace": "ops", "name": "a", "labels": {"k": SECRET * 100}},
    {"namespace": "ops", "name": "a", "labels": {"k" + SECRET: 5}},
    {"namespace": "ops", "name": "a", "labels": {"k": "a\n" + SECRET}},
    {"namespace": "ops", "name": "a", "status": "offline"},
    {"namespace": "ops", "name": "a", SECRET: 1},
    {"namespace": "ops", "name": "a", "title": "a\x07" + SECRET},
]


@pytest.mark.parametrize("fields", BAD)
def test_a_bad_registration_is_refused_without_quoting(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as caught:
        Registration(**fields)
    assert SECRET not in str(caught.value)


def test_heartbeat_is_strict() -> None:
    with pytest.raises(ValidationError):
        Heartbeat(status="offline")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Heartbeat(nope=1)  # type: ignore[call-arg]


def test_slug_of() -> None:
    assert slug_of("Fix the login bug!") == "fix-the-login-bug"
    assert slug_of("!!!") == ""
    assert len(slug_of("a" * 100)) == 64
    assert not slug_of("a" * 63 + " b").endswith("-")


async def test_join_holds_a_name_and_returns_credentials(service: Members) -> None:
    labels = {"role": "code", "number": "245"}
    got = await service.register(
        DEFAULT_TENANT,
        Registration(namespace="selenium-flow", name="code-245", labels=labels),
    )
    assert isinstance(got, Joined)
    assert got.address == "selenium-flow/code-245"
    assert got.member_key.startswith("mbr_")
    assert got.member_token.startswith("mtk_")
    found = await service.find(DEFAULT_TENANT, "selenium-flow", "code-245")
    assert found is not None
    assert found.online
    assert found.record.status == "online"
    assert found.record.labels == labels
    assert found.record.joined is True
    assert got.member_token not in found.record.model_dump_json()


async def test_a_join_keeps_its_accepts_and_a_rejoin_replaces_them(
    service: Members, app
) -> None:
    directory = await app.resolve(Directory)
    await service.register(DEFAULT_TENANT, join("x", accepts="*/cluster-*"))
    found = await service.find(DEFAULT_TENANT, "ops", "x")
    assert found is not None
    assert found.record.accepts == "*/cluster-*"
    assert directory.member_card(found).accepts == "*/cluster-*"
    await service.register(DEFAULT_TENANT, join("x", accepts="ops/*"))
    found = await service.find(DEFAULT_TENANT, "ops", "x")
    assert found is not None and found.record.accepts == "ops/*"
    await service.register(DEFAULT_TENANT, join("x"))
    found = await service.find(DEFAULT_TENANT, "ops", "x")
    assert found is not None and found.record.accepts is None
    assert directory.member_card(found).accepts is None


async def test_a_registration_keeps_its_accepts(service: Members) -> None:
    got = await service.register(DEFAULT_TENANT, session(accepts="label:team=party"))
    ns, name = got.address.split("/")
    found = await service.find(DEFAULT_TENANT, ns, name)
    assert found is not None and found.record.accepts == "label:team=party"
    again = await service.register(DEFAULT_TENANT, session())
    found = await service.find(DEFAULT_TENANT, *again.address.split("/"))
    assert found is not None and found.record.accepts is None


async def test_a_heartbeat_keeps_accepts(service: Members) -> None:
    got = await service.register(DEFAULT_TENANT, join(accepts="ops/*"))
    await service.heartbeat(
        DEFAULT_TENANT, got.member_key, got.member_token, Heartbeat(title="New")
    )
    found = await service.find(DEFAULT_TENANT, "ops", "code-1")
    assert found is not None
    assert (found.record.title, found.record.accepts) == ("New", "ops/*")


async def test_a_join_first_ttl_is_join_ttl_then_ttl(state) -> None:
    app = state(members={"ttl": 5, "join_ttl": 50})
    service = await app.resolve(Members)
    store = await app.resolve(Store)
    seen: list[tuple[str, Any]] = []
    real = store.update

    async def spy(key: str, fn: Any, **kw: Any) -> Any:
        seen.append((key, kw.get("ttl")))
        return await real(key, fn, **kw)

    store.update = spy  # type: ignore[method-assign]
    got = await service.register(DEFAULT_TENANT, join())
    assert (presence_key(DEFAULT_TENANT, got.member_key), 50) in seen
    seen.clear()
    await service.heartbeat(
        DEFAULT_TENANT, got.member_key, got.member_token, Heartbeat()
    )
    assert (presence_key(DEFAULT_TENANT, got.member_key), 5) in seen


async def test_a_join_to_a_held_name_takes_it_over(service, members) -> None:
    first = await service.register(
        DEFAULT_TENANT, join(labels={"a": "1"}, member_id=None)
    )
    await service.heartbeat(
        DEFAULT_TENANT, first.member_key, first.member_token, Heartbeat()
    )
    # bind an id, then be replaced
    await service.heartbeat(
        DEFAULT_TENANT,
        first.member_key,
        first.member_token,
        Heartbeat(member_id="claude:s1"),
    )
    second = await service.register(DEFAULT_TENANT, join(labels={"b": "2"}))
    assert second.member_key == first.member_key
    assert second.member_token != first.member_token
    found = await service.find(DEFAULT_TENANT, "ops", "code-1")
    assert found is not None
    assert found.record.labels == {"b": "2"}
    assert found.record.member_id is None
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:s1") is None
    with pytest.raises(MemberForbidden):
        await service.heartbeat(
            DEFAULT_TENANT, first.member_key, first.member_token, Heartbeat()
        )
    await service.heartbeat(
        DEFAULT_TENANT, second.member_key, second.member_token, Heartbeat()
    )


async def test_register_derives_a_name(service) -> None:
    got = await service.register(
        DEFAULT_TENANT, session("claude:a", title="Fix the login bug!")
    )
    assert got.address == "ops/fix-the-login-bug"
    plain = await service.register(DEFAULT_TENANT, session("claude:b"))
    ns, name = plain.address.split("/")
    assert ns == "ops"
    assert name.startswith("claude-ops-") and len(name) == len("claude-ops-") + 4
    empty = await service.register(
        DEFAULT_TENANT,
        Registration(namespace="ops", member_id="agy:c", harness="agy", title="!!!"),
    )
    assert empty.address.startswith("ops/agy-ops-")
    again = await service.register(
        DEFAULT_TENANT, session("claude:d", title="Fix the login bug!")
    )
    assert again.address.startswith("ops/fix-the-login-bug-")
    assert len(again.address) == len("ops/fix-the-login-bug-") + 4
    taken = await service.register(
        DEFAULT_TENANT, session("claude:e", alias="fix-the-login-bug-x")
    )
    assert taken.address == "ops/fix-the-login-bug-x"
    with pytest.raises(NameTaken):
        await service.register(
            DEFAULT_TENANT, session("claude:f", alias="fix-the-login-bug")
        )
    same = await service.register(
        DEFAULT_TENANT, session("claude:a", alias="fix-the-login-bug")
    )
    assert same.address == "ops/fix-the-login-bug"


async def test_a_re_register_keeps_key_and_name_and_mints_a_token(service) -> None:
    first = await service.register(DEFAULT_TENANT, session(title="Work"))
    second = await service.register(DEFAULT_TENANT, session())
    assert second.member_key == first.member_key
    assert second.address == first.address
    assert second.member_token != first.member_token
    with pytest.raises(MemberForbidden):
        await service.heartbeat(
            DEFAULT_TENANT, first.member_key, first.member_token, Heartbeat()
        )
    renamed = await service.register(DEFAULT_TENANT, session(alias="new-name"))
    assert renamed.member_key == first.member_key
    assert renamed.address == "ops/new-name"
    assert await service.find(DEFAULT_TENANT, "ops", "work") is None
    member = await service.find(DEFAULT_TENANT, "ops", "new-name")
    assert member is not None and member.record.member_key == first.member_key
    # the old name is free again
    other = await service.register(
        DEFAULT_TENANT, session("claude:other", alias="work")
    )
    assert other.address == "ops/work"


async def test_a_configured_agents_name_is_taken(service) -> None:
    for name in ("assistant", "reviewer"):
        with pytest.raises(NameTaken):
            await service.register(DEFAULT_TENANT, join(name, namespace="default"))
        with pytest.raises(NameTaken):
            await service.register(
                DEFAULT_TENANT, session("claude:s", namespace="default", alias=name)
            )
    assert (
        await service.register(DEFAULT_TENANT, join("assistant", namespace="ops"))
    ).address == ("ops/assistant")
    derived = await service.register(
        DEFAULT_TENANT, session("claude:t", namespace="default", title="assistant")
    )
    assert derived.address.startswith("default/assistant-")


async def test_heartbeat_updates_title_and_status_and_revives(state) -> None:
    app = state(members={"ttl": 1, "join_ttl": 1, "record_ttl": 62, "message_ttl": 60})
    service = await app.resolve(Members)
    got = await service.register(DEFAULT_TENANT, join())
    await service.heartbeat(
        DEFAULT_TENANT,
        got.member_key,
        got.member_token,
        Heartbeat(title="T", status="busy"),
    )
    found = await service.find(DEFAULT_TENANT, "ops", "code-1")
    assert found is not None
    assert (found.record.title, found.record.status, found.online) == (
        "T",
        "busy",
        True,
    )
    async with asyncio.timeout(ENDS):
        await asyncio.sleep(1.2)
    lapsed = await service.find(DEFAULT_TENANT, "ops", "code-1")
    assert lapsed is not None and not lapsed.online
    await service.heartbeat(
        DEFAULT_TENANT, got.member_key, got.member_token, Heartbeat()
    )
    revived = await service.find(DEFAULT_TENANT, "ops", "code-1")
    assert revived is not None and revived.online
    assert revived.record.title == "T"


async def test_heartbeat_on_an_expired_record_is_not_found(
    state, members: MemberRecords
) -> None:
    app = state(members={"ttl": 1, "join_ttl": 1, "record_ttl": 2, "message_ttl": 1})
    service = await app.resolve(Members)
    records = await app.resolve(MemberRecords)
    got = await service.register(DEFAULT_TENANT, join())
    async with asyncio.timeout(ENDS):
        await asyncio.sleep(2.3)
    with pytest.raises(MemberNotFound):
        await service.heartbeat(
            DEFAULT_TENANT, got.member_key, got.member_token, Heartbeat()
        )
    assert await records.get(DEFAULT_TENANT, got.member_key) is None
    assert await records.present(DEFAULT_TENANT, [got.member_key]) == [False]
    assert await service.find(DEFAULT_TENANT, "ops", "code-1") is None
    with pytest.raises(MemberNotFound):
        await service.heartbeat(DEFAULT_TENANT, "mbr_unknown", "mtk_x", Heartbeat())
    del members


@pytest.mark.parametrize("which", ["none", "empty", "other"])
async def test_heartbeat_with_the_wrong_or_no_token_is_forbidden(
    service, which: str
) -> None:
    mine = await service.register(DEFAULT_TENANT, join())
    other = await service.register(DEFAULT_TENANT, join("code-2"))
    token = {"none": None, "empty": "", "other": other.member_token}[which]
    with pytest.raises(MemberForbidden):
        await service.heartbeat(DEFAULT_TENANT, mine.member_key, token, Heartbeat())
    with pytest.raises(MemberForbidden):
        await service.leave(DEFAULT_TENANT, mine.member_key, token)


async def test_binding(service, members) -> None:
    one = await service.register(DEFAULT_TENANT, join("one"))
    two = await service.register(DEFAULT_TENANT, join("two"))
    await service.heartbeat(
        DEFAULT_TENANT,
        one.member_key,
        one.member_token,
        Heartbeat(member_id="claude:s1"),
    )
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:s1") == one.member_key
    with pytest.raises(NameTaken):
        await service.heartbeat(
            DEFAULT_TENANT,
            two.member_key,
            two.member_token,
            Heartbeat(member_id="claude:s1"),
        )
    await service.heartbeat(
        DEFAULT_TENANT,
        one.member_key,
        one.member_token,
        Heartbeat(member_id="claude:s2"),
    )
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:s1") is None
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:s2") == one.member_key
    reg = await service.register(DEFAULT_TENANT, session("claude:r"))
    with pytest.raises(InvalidRequest):
        await service.heartbeat(
            DEFAULT_TENANT,
            reg.member_key,
            reg.member_token,
            Heartbeat(member_id="claude:other"),
        )
    await service.heartbeat(
        DEFAULT_TENANT,
        reg.member_key,
        reg.member_token,
        Heartbeat(member_id="claude:r"),
    )


async def test_leave(service, members) -> None:
    got = await service.register(DEFAULT_TENANT, join())
    await service.leave(DEFAULT_TENANT, got.member_key, got.member_token)
    found = await service.find(DEFAULT_TENANT, "ops", "code-1")
    assert found is not None
    assert not found.online and found.record.left is True
    assert await members.present(DEFAULT_TENANT, [got.member_key]) == [False]
    await service.leave(
        DEFAULT_TENANT, got.member_key, got.member_token
    )  # a second leave: a no-op
    with pytest.raises(MemberForbidden):
        await service.heartbeat(
            DEFAULT_TENANT, got.member_key, got.member_token, Heartbeat()
        )
    with pytest.raises(MemberNotFound):
        await service.leave(DEFAULT_TENANT, "mbr_unknown", got.member_token)
    again = await service.register(DEFAULT_TENANT, join())
    assert again.member_key == got.member_key
    back = await service.find(DEFAULT_TENANT, "ops", "code-1")
    assert back is not None and back.record.left is False and back.online


async def test_roster_is_newest_first_and_skips_expired_records(state) -> None:
    app = state(members={"ttl": 1, "join_ttl": 1, "record_ttl": 2, "message_ttl": 1})
    service = await app.resolve(Members)
    old = await service.register(DEFAULT_TENANT, join("old"))
    async with asyncio.timeout(ENDS):
        await asyncio.sleep(2.3)
    await service.register(DEFAULT_TENANT, join("one"))
    await service.register(DEFAULT_TENANT, join("two"))
    names = [m.record.name for m in await service.roster(DEFAULT_TENANT)]
    assert names == ["two", "one"]
    assert old.member_key not in [
        m.record.member_key for m in await service.roster(DEFAULT_TENANT)
    ]


async def test_find_is_none_for_an_unknown_name(service) -> None:
    assert await service.find(DEFAULT_TENANT, "ops", "nobody") is None


@pytest.mark.usefixtures("racy")
async def test_concurrent_joins_of_one_name_make_one_key(service, members) -> None:
    async with asyncio.timeout(ENDS * 3):
        got = await asyncio.gather(
            *(service.register(DEFAULT_TENANT, join()) for _ in range(12))
        )
    assert {g.member_key for g in got} == {got[0].member_key}
    key = got[0].member_key
    works: list[bool] = []
    for g in got:
        try:
            await service.heartbeat(DEFAULT_TENANT, key, g.member_token, Heartbeat())
            works.append(True)
        except MemberForbidden:
            works.append(False)
    assert works.count(True) == 1
    assert [m.record.member_key for m in await service.roster(DEFAULT_TENANT)] == [key]
    assert await members.key_of(DEFAULT_TENANT, "ops", "code-1") == key


@pytest.mark.usefixtures("racy")
async def test_concurrent_registers_of_one_alias_leave_one_winner(
    service, members
) -> None:
    async with asyncio.timeout(ENDS * 3):
        got = await asyncio.gather(
            *(
                service.register(
                    DEFAULT_TENANT, session(f"claude:s{i}", alias="the-one")
                )
                for i in range(10)
            ),
            return_exceptions=True,
        )
    won = [g for g in got if isinstance(g, Joined)]
    assert len(won) == 1
    assert all(isinstance(g, NameTaken) for g in got if not isinstance(g, Joined))
    roster = await service.roster(DEFAULT_TENANT)
    assert [m.record.member_key for m in roster] == [won[0].member_key]
    assert await members.key_of(DEFAULT_TENANT, "ops", "the-one") == won[0].member_key


@pytest.mark.usefixtures("racy")
async def test_concurrent_registers_of_one_session_make_one_key(service) -> None:
    async with asyncio.timeout(ENDS * 3):
        got = await asyncio.gather(
            *(service.register(DEFAULT_TENANT, session()) for _ in range(8))
        )
    assert len({g.member_key for g in got}) == 1
    assert len({g.address for g in got}) == 1
    assert len(await service.roster(DEFAULT_TENANT)) == 1


async def test_a_join_of_a_held_name_leaves_no_orphan(service, members) -> None:
    first = await service.register(DEFAULT_TENANT, join())
    await service.register(DEFAULT_TENANT, join())
    await service.register(DEFAULT_TENANT, join())
    assert [m.record.member_key for m in await service.roster(DEFAULT_TENANT)] == [
        first.member_key
    ]
    assert await members.key_of(DEFAULT_TENANT, "ops", "code-1") == first.member_key


# -- deterministic interleavings: one call runs to completion inside another's step --


def around(obj: Any, method: str, run: Any, *, after: bool = False, when: Any = None):
    """The first matching call of ``obj.method`` runs ``run()`` to completion just
    before it (or, with ``after``, just after it)."""
    real = getattr(obj, method)
    fired: list[int] = []

    async def wrapper(*args: Any, **kw: Any) -> Any:
        hit = not fired and (when is None or when(*args, **kw))
        if hit:
            fired.append(1)
            if not after:
                await run()
        result = await real(*args, **kw)
        if hit and after:
            await run()
        return result

    setattr(obj, method, wrapper)


def spy_writes(members: MemberRecords) -> list[str]:
    """The key of every record ``members.write`` is given, candidates included."""
    written: list[str] = []
    real = members.write

    async def write(record: Any) -> Any:
        written.append(record.member_key)
        return await real(record)

    members.write = write  # type: ignore[method-assign]
    return written


async def test_a_leave_inside_a_heartbeat_leaves_no_present_left_member(
    service, members
) -> None:
    got = await service.register(DEFAULT_TENANT, join())
    around(
        members,
        "update",
        lambda: service.leave(DEFAULT_TENANT, got.member_key, got.member_token),
    )
    with pytest.raises(MemberForbidden):
        await service.heartbeat(
            DEFAULT_TENANT, got.member_key, got.member_token, Heartbeat()
        )
    record = await members.get(DEFAULT_TENANT, got.member_key)
    assert record is not None and record.left
    assert await members.present(DEFAULT_TENANT, [got.member_key]) == [False]


async def test_a_leave_after_a_heartbeats_write_drops_the_presence(
    service, members
) -> None:
    got = await service.register(DEFAULT_TENANT, join())
    around(
        members,
        "set_presence",
        lambda: service.leave(DEFAULT_TENANT, got.member_key, got.member_token),
    )
    await service.heartbeat(
        DEFAULT_TENANT, got.member_key, got.member_token, Heartbeat()
    )
    record = await members.get(DEFAULT_TENANT, got.member_key)
    assert record is not None and record.left
    assert await members.present(DEFAULT_TENANT, [got.member_key]) == [False]


async def test_a_stale_leave_cannot_end_a_newer_join(service, members) -> None:
    first = await service.register(DEFAULT_TENANT, join())
    out: dict[str, Joined] = {}

    async def second() -> None:
        out["j"] = await service.register(DEFAULT_TENANT, join())

    around(members, "update", second)
    with pytest.raises(MemberForbidden):
        await service.leave(DEFAULT_TENANT, first.member_key, first.member_token)
    new = out["j"]
    record = await members.get(DEFAULT_TENANT, new.member_key)
    assert record is not None and not record.left
    assert await members.present(DEFAULT_TENANT, [new.member_key]) == [True]
    await service.heartbeat(
        DEFAULT_TENANT, new.member_key, new.member_token, Heartbeat()
    )


async def test_a_join_between_a_stale_leaves_write_and_its_presence_drop(
    service, members
) -> None:
    first = await service.register(DEFAULT_TENANT, join())
    out: dict[str, Joined] = {}

    async def second() -> None:
        out["j"] = await service.register(DEFAULT_TENANT, join())

    around(members, "drop_presence", second)
    await service.leave(DEFAULT_TENANT, first.member_key, first.member_token)
    new = out["j"]
    assert new.member_key == first.member_key
    record = await members.get(DEFAULT_TENANT, new.member_key)
    assert record is not None and not record.left
    assert await members.present(DEFAULT_TENANT, [new.member_key]) == [True]
    await service.heartbeat(
        DEFAULT_TENANT, new.member_key, new.member_token, Heartbeat()
    )


async def test_a_join_between_a_stale_heartbeats_write_and_its_presence(
    state,
) -> None:
    app = state(members={"ttl": 1, "join_ttl": 60})
    service = await app.resolve(Members)
    members = await app.resolve(MemberRecords)
    first = await service.register(DEFAULT_TENANT, join())
    out: dict[str, Joined] = {}

    async def second() -> None:
        out["j"] = await service.register(DEFAULT_TENANT, join())

    around(members, "set_presence", second)
    await service.heartbeat(
        DEFAULT_TENANT, first.member_key, first.member_token, Heartbeat()
    )
    new = out["j"]
    async with asyncio.timeout(ENDS):
        await asyncio.sleep(1.2)  # past ttl: the join's own 60 s must still hold
    assert await members.present(DEFAULT_TENANT, [new.member_key]) == [True]


def nth(n: int) -> Any:
    """An ``around`` ``when`` that matches the ``n``-th call only."""
    calls: list[int] = []

    def when(*_: Any, **__: Any) -> bool:
        calls.append(1)
        return len(calls) == n

    return when


async def holder(store: Store, key: str) -> str | None:
    """The token hash the member's presence holds, or None when it has none."""
    value = await store.get(presence_key(DEFAULT_TENANT, key))
    return None if value is None else value["token_hash"]


async def stale_presence(service: Members, members: MemberRecords):
    """Two joins of a held name race: the older's presence write lands after the
    newer join is done, so the record holds the newer token and the presence the
    older's (#52). ``(older, newer)``."""
    await service.register(DEFAULT_TENANT, join())
    out: dict[str, Joined] = {}

    async def newer() -> None:
        out["j"] = await service.register(DEFAULT_TENANT, join())

    around(members, "set_presence", newer)
    older = await service.register(DEFAULT_TENANT, join())
    return older, out["j"]


async def test_racing_joins_can_leave_the_older_tokens_presence(
    service, members, store
) -> None:
    older, newer = await stale_presence(service, members)
    record = await members.get(DEFAULT_TENANT, newer.member_key)
    assert record is not None and token_matches(record, newer.member_token)
    assert await holder(store, newer.member_key) == hash_token(older.member_token)


async def test_a_heartbeat_takes_back_a_stale_presence(service, members, store) -> None:
    _, newer = await stale_presence(service, members)
    await service.heartbeat(
        DEFAULT_TENANT, newer.member_key, newer.member_token, Heartbeat()
    )
    assert await holder(store, newer.member_key) == hash_token(newer.member_token)


async def test_a_heartbeat_taking_back_a_stale_presence_keeps_a_newer_joins(
    service, members, store
) -> None:
    """Three joins race (#52): the newest lands between the heartbeat's read of the
    record and its takeover, which must not write over the newest join's presence."""
    _, newer = await stale_presence(service, members)
    out: dict[str, Joined] = {}

    async def newest() -> None:
        out["j"] = await service.register(DEFAULT_TENANT, join())

    around(members, "get", newest, after=True, when=nth(2))  # authorise is the 1st
    await service.heartbeat(
        DEFAULT_TENANT, newer.member_key, newer.member_token, Heartbeat()
    )
    latest = out["j"]
    assert await members.present(DEFAULT_TENANT, [latest.member_key]) == [True]
    assert await holder(store, latest.member_key) == hash_token(latest.member_token)
    await service.heartbeat(
        DEFAULT_TENANT, latest.member_key, latest.member_token, Heartbeat()
    )


async def test_a_leave_after_racing_joins_ends_the_presence(service, members) -> None:
    """The presence holds the older join's hash (#52): the newest token's leave
    still ends it."""
    _, newer = await stale_presence(service, members)
    await service.leave(DEFAULT_TENANT, newer.member_key, newer.member_token)
    record = await members.get(DEFAULT_TENANT, newer.member_key)
    assert record is not None and record.left
    assert await members.present(DEFAULT_TENANT, [newer.member_key]) == [False]


@pytest.mark.parametrize("step", ["update", "get"])
@pytest.mark.parametrize("stale", [False, True])
async def test_a_join_inside_a_leave_keeps_its_presence(
    service, members, store, stale: bool, step: str
) -> None:
    """A join lands right after the leave's write, or right after its read of the
    record: its presence is a newer holder's, never one the leave may drop as
    stale."""
    if stale:
        _, first = await stale_presence(service, members)
    else:
        first = await service.register(DEFAULT_TENANT, join())
    out: dict[str, Joined] = {}

    async def second() -> None:
        out["j"] = await service.register(DEFAULT_TENANT, join())

    # The leave's first get is authorise's; its second reads the record back.
    around(members, step, second, after=True, when=nth(1 if step == "update" else 2))
    await service.leave(DEFAULT_TENANT, first.member_key, first.member_token)
    new = out["j"]
    record = await members.get(DEFAULT_TENANT, new.member_key)
    assert record is not None and not record.left
    assert await holder(store, new.member_key) == hash_token(new.member_token)


async def consistent(
    service: Members, members: MemberRecords, key: str, grant: str
) -> bool:
    """The member ended one way or the other, with nothing stray: online, its
    presence its record's token's and the join's grant good; or left, with no
    presence and the grant a miss. True when online."""
    record = await members.get(DEFAULT_TENANT, key)
    assert record is not None
    holding = await members.presence_holder(DEFAULT_TENANT, key)
    if record.left:
        assert holding is None
        with pytest.raises(MemberNotFound):
            await service.redeem(DEFAULT_TENANT, grant)
        return False
    assert holding == record.token_hash
    assert (await service.redeem(DEFAULT_TENANT, grant)).member_key == key
    return True


async def joined_again(service: Members, member_id: str) -> tuple[Joined, str]:
    """A join by ``member_id`` as the MCP ``join`` makes it: the registration, then
    the first read address's grant for its token."""
    got = await service.register(DEFAULT_TENANT, session(member_id))
    grant = await service.grant(
        DEFAULT_TENANT, got.member_key, hash_token(got.member_token)
    )
    return got, grant


async def test_a_leave_between_a_joins_write_and_its_presence_leaves_none(
    service, members
) -> None:
    """``leave`` by ``member_id`` reads the newest record, so it can land after a
    join's write and before that join's presence (MBR-25): the member is left, and
    the join's presence must not outlive it."""
    first = await service.register(DEFAULT_TENANT, session())
    around(
        members,
        "set_presence",
        lambda: service.leave_member(DEFAULT_TENANT, "claude:s1"),
    )
    got, grant = await joined_again(service, "claude:s1")
    assert got.member_key == first.member_key
    assert not await consistent(service, members, first.member_key, grant)


@pytest.mark.usefixtures("racy")
@pytest.mark.parametrize(
    ("join_waits", "leave_waits"),
    [(0, n) for n in range(0, 48, 4)] + [(n, 0) for n in range(4, 24, 4)],
)
async def test_a_leave_racing_a_join_of_one_member_id_ends_consistent(
    service, members, join_waits: int, leave_waits: int
) -> None:
    """Review Focus 3's other side: a ``leave`` and a ``join`` by one ``member_id``
    at once, at many interleavings. Either may win; either way nothing is left
    behind."""
    first = await service.register(DEFAULT_TENANT, session())

    async def after(waits: int, call: Any) -> Any:
        for _ in range(waits):
            await asyncio.sleep(0)
        return await call()

    async with asyncio.timeout(ENDS):
        (got, grant), _ = await asyncio.gather(
            after(join_waits, lambda: joined_again(service, "claude:s1")),
            after(
                leave_waits, lambda: service.leave_member(DEFAULT_TENANT, "claude:s1")
            ),
        )
    assert got.member_key == first.member_key
    await consistent(service, members, first.member_key, grant)


async def test_a_stale_heartbeat_binds_nothing_on_a_newer_join(
    service, members
) -> None:
    first = await service.register(DEFAULT_TENANT, join())

    async def second() -> None:
        await service.register(DEFAULT_TENANT, join())

    around(members, "update", second)
    with pytest.raises(MemberForbidden):
        await service.heartbeat(
            DEFAULT_TENANT,
            first.member_key,
            first.member_token,
            Heartbeat(member_id="claude:stale"),
        )
    record = await members.get(DEFAULT_TENANT, first.member_key)
    assert record is not None and record.member_id is None
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:stale") is None


async def test_a_join_of_the_old_name_during_a_rename_keeps_the_old_name(
    service, members
) -> None:
    first = await service.register(DEFAULT_TENANT, session(alias="old"))
    out: dict[str, Joined] = {}

    async def joiner() -> None:
        out["j"] = await service.register(DEFAULT_TENANT, join("old"))

    around(members, "update", joiner)  # between the new claim and the record write
    renamed = await service.register(DEFAULT_TENANT, session(alias="new"))
    joined = out["j"]
    assert joined.address == "ops/old"
    assert await members.key_of(DEFAULT_TENANT, "ops", "old") == joined.member_key
    record = await members.get(DEFAULT_TENANT, joined.member_key)
    assert record is not None and record.name == "old" and record.joined
    # the session got the name it asked for, under a key of its own
    assert renamed.address == "ops/new"
    assert renamed.member_key != joined.member_key
    assert await members.key_of(DEFAULT_TENANT, "ops", "new") == renamed.member_key
    assert first.member_key == joined.member_key
    await service.heartbeat(
        DEFAULT_TENANT, joined.member_key, joined.member_token, Heartbeat()
    )


async def test_a_join_between_a_registers_claim_and_write_wins_cleanly(
    service, members
) -> None:
    out: dict[str, Joined] = {}

    async def joiner() -> None:
        out["j"] = await service.register(DEFAULT_TENANT, join("x"))

    around(members, "update", joiner)
    with pytest.raises(NameTaken):
        await service.register(DEFAULT_TENANT, session("claude:e", alias="x"))
    joined = out["j"]
    record = await members.get(DEFAULT_TENANT, joined.member_key)
    assert record is not None and record.joined and record.name == "x"
    assert await members.key_of(DEFAULT_TENANT, "ops", "x") == joined.member_key
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:e") is None


async def test_an_abandoned_registration_leaves_an_adopted_record(
    service, members
) -> None:
    await service.register(DEFAULT_TENANT, join("taken"))
    out: dict[str, Joined] = {}

    async def adopter() -> None:
        out["r2"] = await service.register(
            DEFAULT_TENANT, session("claude:m", alias="free")
        )

    around(
        members,
        "claim_name",
        adopter,
        when=lambda tenant, ns, name, key, **kw: name == "taken",
    )
    with pytest.raises(NameTaken):
        await service.register(DEFAULT_TENANT, session("claude:m", alias="taken"))
    adopted = out["r2"]
    assert await members.get(DEFAULT_TENANT, adopted.member_key) is not None
    assert (
        await members.key_of_member_id(DEFAULT_TENANT, "claude:m") == adopted.member_key
    )
    await service.heartbeat(
        DEFAULT_TENANT, adopted.member_key, adopted.member_token, Heartbeat()
    )


async def test_a_register_of_a_bound_joined_member_is_refused(service, members) -> None:
    job = await service.register(
        DEFAULT_TENANT, join("code-245", namespace="selenium-flow")
    )
    await service.heartbeat(
        DEFAULT_TENANT,
        job.member_key,
        job.member_token,
        Heartbeat(member_id="claude:b"),
    )
    before = await members.get(DEFAULT_TENANT, job.member_key)
    with pytest.raises(NameTaken) as caught:
        await service.register(
            DEFAULT_TENANT, session("claude:b", namespace="other", title="Some")
        )
    assert "heartbeats with that member's token" in str(caught.value)
    assert await members.get(DEFAULT_TENANT, job.member_key) == before
    assert (
        await members.key_of(DEFAULT_TENANT, "selenium-flow", "code-245")
        == job.member_key
    )
    assert await members.key_of(DEFAULT_TENANT, "other", "some") is None
    await service.heartbeat(
        DEFAULT_TENANT, job.member_key, job.member_token, Heartbeat()
    )
    await service.leave(DEFAULT_TENANT, job.member_key, job.member_token)


async def losers_leave_nothing(members: MemberRecords, written: list[str], winner: str):
    for key in written:
        if key != winner:
            assert await members.get(DEFAULT_TENANT, key) is None, (
                "a candidate record was left behind"
            )


async def test_a_join_that_loses_its_claim_adopts_the_winner_and_leaves_no_record(
    service, members
) -> None:
    written = spy_writes(members)

    async def rival() -> None:
        await service.register(DEFAULT_TENANT, join())

    around(members, "claim_name", rival)  # the rival wins before the first claims
    got = await service.register(DEFAULT_TENANT, join())
    assert len(written) == 2
    assert await members.key_of(DEFAULT_TENANT, "ops", "code-1") == got.member_key
    assert [m.record.member_key for m in await service.roster(DEFAULT_TENANT)] == [
        got.member_key
    ]
    await losers_leave_nothing(members, written, got.member_key)


async def test_a_join_whose_claim_is_won_is_a_holder_for_a_joiner_right_after(
    service, members
) -> None:
    written = spy_writes(members)
    out: dict[str, Joined] = {}

    async def rival() -> None:
        out["r"] = await service.register(DEFAULT_TENANT, join())

    # The rival runs just after the first join's claim: its record must be there.
    around(members, "claim_name", rival, after=True)
    got = await service.register(DEFAULT_TENANT, join())
    assert out["r"].member_key == got.member_key
    assert len(written) == 1
    assert [m.record.member_key for m in await service.roster(DEFAULT_TENANT)] == [
        got.member_key
    ]


async def test_a_session_that_loses_its_id_claim_adopts_the_winner(
    service, members
) -> None:
    written = spy_writes(members)

    async def rival() -> None:
        await service.register(DEFAULT_TENANT, session())

    around(members, "claim_member_id", rival)
    got = await service.register(DEFAULT_TENANT, session())
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:s1") == got.member_key
    assert len(await service.roster(DEFAULT_TENANT)) == 1
    await losers_leave_nothing(members, written, got.member_key)


async def test_a_session_whose_id_claim_is_won_is_a_holder_right_after(
    service, members
) -> None:
    out: dict[str, Joined] = {}

    async def rival() -> None:
        out["r"] = await service.register(DEFAULT_TENANT, session())

    around(members, "claim_member_id", rival, after=True)
    got = await service.register(DEFAULT_TENANT, session())
    assert out["r"].member_key == got.member_key
    assert len(await service.roster(DEFAULT_TENANT)) == 1


async def test_a_register_that_loses_its_alias_leaves_no_record(
    service, members
) -> None:
    written = spy_writes(members)
    won = await service.register(DEFAULT_TENANT, session("claude:a", alias="the-one"))
    with pytest.raises(NameTaken):
        await service.register(DEFAULT_TENANT, session("claude:b", alias="the-one"))
    assert len(written) == 2
    await losers_leave_nothing(members, written, won.member_key)
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:b") is None


@pytest.mark.parametrize("failing", ["claim_name", "claim_member_id"])
@pytest.mark.parametrize("kind", ["join", "session"])
async def test_a_claim_that_raises_leaves_no_record(
    service, members, failing: str, kind: str
) -> None:
    if kind == "join" and failing == "claim_member_id":
        pytest.skip("a join claims no id")
    written = spy_writes(members)

    async def boom(*args: Any, **kw: Any) -> Any:
        raise StoreConflict("lost")

    setattr(members, failing, boom)
    reg = join() if kind == "join" else session()
    with pytest.raises(StoreConflict):
        await service.register(DEFAULT_TENANT, reg)
    assert written
    await losers_leave_nothing(members, written, "")


async def test_a_busy_store_is_a_store_conflict_not_a_409(service, members) -> None:
    await service.register(DEFAULT_TENANT, join())

    async def boom(*args: Any, **kw: Any) -> Any:
        raise StoreConflict("lost")

    members.update = boom  # type: ignore[method-assign]
    with pytest.raises(StoreConflict):
        await service.register(DEFAULT_TENANT, join())


async def test_an_explicit_configured_alias_is_refused_before_any_write(
    service, members
) -> None:
    written = spy_writes(members)
    with pytest.raises(NameTaken):
        await service.register(
            DEFAULT_TENANT, session("claude:q", namespace="default", alias="assistant")
        )
    assert written == []
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:q") is None


async def test_the_roster_moves_a_rejoin_first_and_prunes_dead_keys(state) -> None:
    app = state(members={"ttl": 1, "join_ttl": 1, "record_ttl": 2, "message_ttl": 1})
    service = await app.resolve(Members)
    records = await app.resolve(MemberRecords)
    dead = await service.register(DEFAULT_TENANT, join("dead"))
    async with asyncio.timeout(ENDS):
        await asyncio.sleep(2.3)
    a = await service.register(DEFAULT_TENANT, join("a"))
    await service.register(DEFAULT_TENANT, join("b"))
    await service.register(DEFAULT_TENANT, join("a"))
    assert [m.record.name for m in await service.roster(DEFAULT_TENANT)] == ["a", "b"]
    assert await records.listing(DEFAULT_TENANT) == [
        a.member_key,
        (await service.find(DEFAULT_TENANT, "ops", "b")).record.member_key,
    ]
    assert dead.member_key not in await records.listing(DEFAULT_TENANT)


async def test_a_join_of_the_old_name_inside_a_rename_is_refused_not_taken(
    service, members
) -> None:
    await service.register(DEFAULT_TENANT, session(alias="old"))
    seen: dict[str, Any] = {}

    async def joiner() -> None:
        # The record already says "new"; the claim on "old" is not yet released.
        try:
            await service.register(DEFAULT_TENANT, join("old"))
        except StoreConflict as lost:
            seen["error"] = lost

    around(members, "release_name", joiner)
    renamed = await service.register(DEFAULT_TENANT, session(alias="new"))
    assert isinstance(seen.get("error"), StoreConflict)
    record = await members.get(DEFAULT_TENANT, renamed.member_key)
    assert record is not None
    assert (record.name, record.member_id, record.joined) == (
        "new",
        "claude:s1",
        False,
    )
    # the rename finished: "old" is free, and a join of it makes a key of its own
    assert await members.key_of(DEFAULT_TENANT, "ops", "old") is None
    later = await service.register(DEFAULT_TENANT, join("old"))
    assert later.member_key != renamed.member_key


async def test_a_failed_release_of_the_old_name_is_retried_not_reported(
    service, members
) -> None:
    await service.register(DEFAULT_TENANT, session(alias="old"))
    real = members.release_name
    failures: list[int] = []

    async def flaky(*args: Any, **kw: Any) -> Any:
        if not failures:
            failures.append(1)
            raise StoreConflict("lost")
        return await real(*args, **kw)

    members.release_name = flaky  # type: ignore[method-assign]
    renamed = await service.register(DEFAULT_TENANT, session(alias="new"))
    assert renamed.address == "ops/new"
    assert await members.key_of(DEFAULT_TENANT, "ops", "old") is None
    later = await service.register(DEFAULT_TENANT, join("old"))
    assert later.member_key != renamed.member_key


async def test_a_rename_that_cannot_release_never_reports_success(
    service, members
) -> None:
    await service.register(DEFAULT_TENANT, session(alias="old"))

    async def broken(*args: Any, **kw: Any) -> Any:
        raise StoreConflict("lost")

    members.release_name = broken  # type: ignore[method-assign]
    with pytest.raises(StoreConflict):
        await service.register(DEFAULT_TENANT, session(alias="new"))


async def test_a_register_whose_final_write_fails_leaves_no_record_or_claim(
    service, members
) -> None:
    written = spy_writes(members)
    real = members.update

    async def down(*args: Any, **kw: Any) -> Any:
        raise StoreUnavailable("down")

    members.update = down  # type: ignore[method-assign]
    with pytest.raises(StoreUnavailable):
        await service.register(DEFAULT_TENANT, session("claude:m2", alias="m2"))
    members.update = real  # type: ignore[method-assign]
    assert written
    await losers_leave_nothing(members, written, "")
    assert await members.key_of(DEFAULT_TENANT, "ops", "m2") is None
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:m2") is None
    assert (
        await service.register(DEFAULT_TENANT, session("claude:m2", alias="m2"))
    ).address == ("ops/m2")


async def test_a_stale_bind_does_not_lock_the_session_out(service, members) -> None:
    job = await service.register(DEFAULT_TENANT, join())
    await service.heartbeat(
        DEFAULT_TENANT,
        job.member_key,
        job.member_token,
        Heartbeat(member_id="claude:x"),
    )

    async def takeover() -> None:
        await service.register(DEFAULT_TENANT, join())

    # A takeover join lands inside a heartbeat that re-binds the id it already had.
    around(members, "claim_member_id", takeover)
    with pytest.raises(MemberForbidden):
        await service.heartbeat(
            DEFAULT_TENANT,
            job.member_key,
            job.member_token,
            Heartbeat(member_id="claude:x"),
        )
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:x") is None
    got = await service.register(DEFAULT_TENANT, session("claude:x", title="Work"))
    assert got.address == "ops/work"


async def test_a_left_joined_member_frees_its_sessions_register(
    service, members
) -> None:
    """A joined member that left holds its session's member_id no longer: the
    session registers as itself, not a BOUND 409 until the record expires (#53)."""
    job = await service.register(DEFAULT_TENANT, join())
    await service.heartbeat(
        DEFAULT_TENANT,
        job.member_key,
        job.member_token,
        Heartbeat(member_id="claude:l"),
    )
    await service.leave(DEFAULT_TENANT, job.member_key, job.member_token)
    got = await service.register(DEFAULT_TENANT, session("claude:l", title="Work"))
    assert got.address == "ops/work" and got.member_key != job.member_key
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:l") == got.member_key
    left = await service.find(DEFAULT_TENANT, "ops", "code-1")
    assert left is not None and left.record.left  # its name and mail stay
    assert left.record.member_key == job.member_key
    again = await service.register(DEFAULT_TENANT, session("claude:l", title="Work"))
    assert again.member_key == got.member_key  # the session's own, from now on


async def test_a_double_register_with_two_aliases_keeps_its_name_claim(
    service, members
) -> None:
    """Two registrations of one session renaming at once: the one whose record names
    a held name keeps it, whichever finishes its rename last (#53)."""
    await service.register(DEFAULT_TENANT, session(alias="a"))
    seen: dict[str, Joined] = {}

    async def back_to_a() -> None:
        # The first rename wrote "b" and has yet to release "a".
        seen["a"] = await service.register(DEFAULT_TENANT, session(alias="a"))

    around(members, "release_name", back_to_a, when=lambda *a, **kw: a[2] == "a")
    to_b = await service.register(DEFAULT_TENANT, session(alias="b"))
    key = to_b.member_key
    assert seen["a"].member_key == key
    record = await members.get(DEFAULT_TENANT, key)
    assert record is not None and record.name == "a"
    assert await members.key_of(DEFAULT_TENANT, "ops", "a") == key
    assert await members.key_of(DEFAULT_TENANT, "ops", "b") is None
    found = await service.find(DEFAULT_TENANT, "ops", "a")
    assert found is not None and found.record.member_key == key


async def test_a_register_inside_its_sessions_bind_registers_beside_it(
    service, members
) -> None:
    """The BOUND ruling: an id is bound once the joined record carries it, so a
    register that lands between a bind's claim and its write is not refused. It
    makes the session a member of its own, and the joined member keeps its name and
    token; a session's hooks bind or register, never both (MBR-16)."""
    job = await service.register(DEFAULT_TENANT, join())
    seen: dict[str, Joined] = {}

    async def register() -> None:
        seen["reg"] = await service.register(
            DEFAULT_TENANT, session("claude:in", title="Work")
        )

    around(members, "claim_member_id", register, after=True)
    await service.heartbeat(
        DEFAULT_TENANT,
        job.member_key,
        job.member_token,
        Heartbeat(member_id="claude:in"),
    )
    reg = seen["reg"]
    assert reg.address == "ops/work" and reg.member_key != job.member_key
    assert await members.key_of_member_id(DEFAULT_TENANT, "claude:in") == reg.member_key
    assert await members.key_of(DEFAULT_TENANT, "ops", "code-1") == job.member_key
    await service.heartbeat(
        DEFAULT_TENANT, job.member_key, job.member_token, Heartbeat()
    )


async def test_a_renewal_that_a_leave_overtook_leaves_no_presence(
    service: Members, members
) -> None:
    """A proof read the record, then a leave landed before its renewal: the
    renewal's write is taken back, so a left member never shows online (MBR-26)."""
    reg = await service.register(DEFAULT_TENANT, session("claude:in", title="Work"))
    record = await members.get(DEFAULT_TENANT, reg.member_key)
    await service.leave(DEFAULT_TENANT, reg.member_key, reg.member_token)
    await service.renew(record)
    assert await members.present(DEFAULT_TENANT, [reg.member_key]) == [False]


@pytest.mark.parametrize("key", ["a b", "\x00", "k" * 5000, "mbr_" + "a" * 31])
async def test_a_malformed_key_is_not_found(service: Members, key: str) -> None:
    with pytest.raises(MemberNotFound) as lost:
        await service.heartbeat(DEFAULT_TENANT, key, "t", Heartbeat())
    assert str(lost.value) == "no such member"
    with pytest.raises(MemberNotFound):
        await service.leave(DEFAULT_TENANT, key, "t")


# -- boxes (MAIL-4, MAIL-6, MAIL-15) -------------------------------------------

COVERED = {"message_ttl": 60}


async def test_registered_box_is_a_members_key_online_or_not(service: Members) -> None:
    got = await service.register(DEFAULT_TENANT, join("code-1"))
    assert await service.box_for(DEFAULT_TENANT, "ops", "code-1") == got.member_key
    await service.leave(
        DEFAULT_TENANT, got.member_key, got.member_token
    )  # left, record lives
    assert await service.box_for(DEFAULT_TENANT, "ops", "code-1") == got.member_key
    sess = await service.register(DEFAULT_TENANT, session("claude:b1"))
    name = sess.address.split("/")[1]
    assert await service.box_for(DEFAULT_TENANT, "ops", name) == sess.member_key


async def test_registered_box_is_none_without_a_member(service: Members) -> None:
    assert await service.box_for(DEFAULT_TENANT, "ops", "nobody") is None
    assert await service.box_for(DEFAULT_TENANT, "unlisted", "nobody") is None
    assert await service.box_for(DEFAULT_TENANT, "ops", "Not Valid") is None


async def test_a_covered_box_gives_one_key_until_it_expires(state) -> None:
    app = state(notifiers=covering("ops"), members={**COVERED, "message_ttl": 1})
    service = await app.resolve(Members)
    key = await service.box_for(DEFAULT_TENANT, "ops", "future")
    assert key is not None and key.startswith("mbr_")
    assert await service.box_for(DEFAULT_TENANT, "ops", "future") == key
    assert (
        await service.find(DEFAULT_TENANT, "ops", "future") is None
    )  # a box, not a member
    await asyncio.sleep(1.2)
    assert await service.box_for(DEFAULT_TENANT, "ops", "future") != key


async def test_a_covered_box_is_refreshed_by_each_call(state, store: Store) -> None:
    app = state(notifiers=covering("ops"), members={**COVERED, "message_ttl": 2})
    service = await app.resolve(Members)
    key = await service.box_for(DEFAULT_TENANT, "ops", "future")
    await asyncio.sleep(1.2)
    assert await service.box_for(DEFAULT_TENANT, "ops", "future") == key
    await asyncio.sleep(1.2)  # 2.4s since the first, 1.2 since the refresh
    assert await service.box_for(DEFAULT_TENANT, "ops", "future") == key


async def test_a_covered_box_is_none_for_bad_names_and_configured_agents(state) -> None:
    service = await state(members=COVERED, notifiers=covering("ops")).resolve(Members)
    assert await service.box_for(DEFAULT_TENANT, "ops", "Not Valid") is None
    assert await service.box_for(DEFAULT_TENANT, "ops", "a" * 65) is None
    assert await service.box_for(DEFAULT_TENANT, "other", "future") is None  # uncovered
    default = await state(notifiers=covering("default")).resolve(Members)
    assert (
        await default.box_for(DEFAULT_TENANT, "default", "assistant") is None
    )  # configured
    assert (
        await default.box_for(DEFAULT_TENANT, "default", "reviewer") is None
    )  # disabled too
    assert await default.find(DEFAULT_TENANT, "default", "assistant") is None


@pytest.mark.parametrize("name", ["join", "leave"])
async def test_a_covered_box_is_none_for_a_member_tools_name(state, name: str) -> None:
    """Nobody can join as ``join`` or ``leave`` (MAIL-15), so no box waits for it."""
    service = await state(members=COVERED, notifiers=covering("ops")).resolve(Members)
    assert await service.box_for(DEFAULT_TENANT, "ops", name) is None
    assert not await service.would_box(DEFAULT_TENANT, "ops", name)


async def test_a_join_adopts_a_covered_names_key_with_a_new_token(state) -> None:
    service = await state(members=COVERED, notifiers=covering("ops")).resolve(Members)
    key = await service.box_for(DEFAULT_TENANT, "ops", "future")
    got = await service.register(DEFAULT_TENANT, join("future"))
    assert got.member_key == key
    found = await service.find(DEFAULT_TENANT, "ops", "future")
    assert found is not None and found.record.member_key == key and found.online
    assert await service.box_for(DEFAULT_TENANT, "ops", "future") == key
    assert (
        await service.register(DEFAULT_TENANT, join("future")) is not None
    )  # a rejoin: same key
    assert (await service.box_for(DEFAULT_TENANT, "ops", "future")) == key


async def test_a_registration_adopts_a_covered_names_key(state) -> None:
    service = await state(members=COVERED, notifiers=covering("ops")).resolve(Members)
    key = await service.box_for(DEFAULT_TENANT, "ops", "future")
    got = await service.register(DEFAULT_TENANT, session("claude:o1", alias="future"))
    assert got.member_key == key
    other = await service.box_for(DEFAULT_TENANT, "ops", "fix-login")
    got = await service.register(
        DEFAULT_TENANT, session("claude:o2", title="Fix login")
    )
    assert got.address == "ops/fix-login" and got.member_key == other


async def test_box_for_never_shortens_a_members_claim(state, store: Store) -> None:
    app = state(
        notifiers=covering("ops"), members={**COVERED, "ttl": 5, "join_ttl": 50}
    )
    service = await app.resolve(Members)
    got = await service.register(DEFAULT_TENANT, join("code-1"))
    seen: list[tuple[str, Any]] = []
    real = store.update

    async def spy(key: str, fn: Any, **kw: Any) -> Any:
        seen.append((key, kw.get("ttl")))
        return await real(key, fn, **kw)

    store.update = spy  # type: ignore[method-assign]
    assert await service.box_for(DEFAULT_TENANT, "ops", "code-1") == got.member_key
    assert seen == []  # nothing written for a member that has a record


@pytest.mark.usefixtures("racy")
async def test_two_box_for_calls_of_one_covered_name_agree(state) -> None:
    service = await state(members=COVERED, notifiers=covering("ops")).resolve(Members)
    async with asyncio.timeout(ENDS):
        got = await asyncio.gather(
            *(service.box_for(DEFAULT_TENANT, "ops", "future") for _ in range(8))
        )
    assert len(set(got)) == 1 and got[0] is not None


@pytest.mark.usefixtures("racy")
async def test_a_join_racing_box_for_ends_with_one_key(state) -> None:
    service = await state(members=COVERED, notifiers=covering("ops")).resolve(Members)
    async with asyncio.timeout(ENDS):
        keys, joined = await asyncio.gather(
            asyncio.gather(
                *(service.box_for(DEFAULT_TENANT, "ops", "future") for _ in range(4))
            ),
            service.register(DEFAULT_TENANT, join("future")),
        )
    final = await service.box_for(DEFAULT_TENANT, "ops", "future")
    assert final == joined.member_key
    # A box_for that ran first handed out the key the join adopted, and one that ran
    # after gives the member's: never a third.
    assert set(keys) <= {joined.member_key}


@pytest.mark.usefixtures("racy")
async def test_two_joins_adopting_one_open_key_leave_one_member(state) -> None:
    service = await state(members=COVERED, notifiers=covering("ops")).resolve(Members)
    key = await service.box_for(DEFAULT_TENANT, "ops", "future")
    async with asyncio.timeout(ENDS):
        got = await asyncio.gather(
            *(service.register(DEFAULT_TENANT, join("future")) for _ in range(4)),
        )
    assert {g.member_key for g in got} == {key}
    found = await service.find(DEFAULT_TENANT, "ops", "future")
    assert found is not None
    tokens = [g.member_token for g in got]
    assert sum(1 for t in tokens if token_matches(found.record, t)) == 1


# -- a failed adoption keeps the box ------------------------------------------


def _name_ttls(store: Store) -> list[Any]:
    seen: list[Any] = []
    real = store.update

    async def spy(key: str, fn: Any, **kw: Any) -> Any:
        if key.startswith("t:default:name:"):
            seen.append(kw.get("ttl"))
        return await real(key, fn, **kw)

    store.update = spy  # type: ignore[method-assign]
    return seen


async def test_a_join_failing_after_adopting_keeps_the_covered_box(
    state, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = state(notifiers=covering("ops"), members={**COVERED, "message_ttl": 60})
    store = await app.resolve(Store)
    service = await app.resolve(Members)
    records = await app.resolve(MemberRecords)
    key = await service.box_for(DEFAULT_TENANT, "ops", "future")
    real = records.claim_name

    async def boom(*args: Any) -> str:
        await real(*args)  # the claim is rewritten with the record's TTL, then fails
        raise RuntimeError("down")

    monkeypatch.setattr(records, "claim_name", boom)
    ttls = _name_ttls(store)
    with pytest.raises(RuntimeError):
        await service.register(DEFAULT_TENANT, join("future"))
    monkeypatch.undo()
    assert ttls[-1] <= 60
    assert await service.find(DEFAULT_TENANT, "ops", "future") is None
    assert await service.box_for(DEFAULT_TENANT, "ops", "future") == key
    assert (await service.register(DEFAULT_TENANT, join("future"))).member_key == key


async def test_a_registration_failing_after_adopting_keeps_the_covered_box(
    state, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = state(notifiers=covering("ops"), members={**COVERED, "message_ttl": 60})
    store = await app.resolve(Store)
    service = await app.resolve(Members)
    key = await service.box_for(DEFAULT_TENANT, "ops", "future")

    async def boom(*args: Any, **kw: Any) -> Any:
        raise RuntimeError("down")

    monkeypatch.setattr(service, "_update_if", boom)
    ttls = _name_ttls(store)
    with pytest.raises(RuntimeError):
        await service.register(DEFAULT_TENANT, session("claude:f1", alias="future"))
    monkeypatch.undo()
    assert ttls[-1] <= 60
    assert await service.find(DEFAULT_TENANT, "ops", "future") is None
    assert await service.box_for(DEFAULT_TENANT, "ops", "future") == key
    assert (await service.register(DEFAULT_TENANT, join("future"))).member_key == key


async def test_a_crashed_claim_only_join_does_not_block_the_name(
    service: Members, members: MemberRecords
) -> None:
    ghost = new_id("mbr")
    await members.claim_name(
        DEFAULT_TENANT, "ops", "x", ghost
    )  # claim written, no record
    assert (
        await service.box_for(DEFAULT_TENANT, "ops", "x") is None
    )  # registered: no box
    assert (await service.register(DEFAULT_TENANT, join("x"))).member_key == ghost


async def test_renaming_a_member_onto_a_covered_box_is_name_taken(state) -> None:
    service = await state(members=COVERED, notifiers=covering("ops")).resolve(Members)
    await service.register(DEFAULT_TENANT, session("claude:r1", alias="before"))
    assert await service.box_for(DEFAULT_TENANT, "ops", "future") is not None
    with pytest.raises(NameTaken):
        await service.register(DEFAULT_TENANT, session("claude:r1", alias="future"))


# --- Tenants (TNT-4, TNT-7, MBR-15, MBR-20) ---


async def test_the_same_name_in_two_tenants_is_two_members(service) -> None:
    work = await service.register("work", join("cluster-1", namespace="repo"))
    personal = await service.register("personal", join("cluster-1", namespace="repo"))
    assert work.member_key != personal.member_key
    assert work.address == personal.address == "repo/cluster-1"
    for tenant, joined in (("work", work), ("personal", personal)):
        found = await service.find(tenant, "repo", "cluster-1")
        assert found is not None and found.record.member_key == joined.member_key
        assert found.record.tenant == tenant
        assert await service.box_for(tenant, "repo", "cluster-1") == joined.member_key
        assert [m.record.member_key for m in await service.roster(tenant)] == [
            joined.member_key
        ]
    assert await service.find("acme", "repo", "cluster-1") is None
    assert await service.roster("acme") == []


async def test_a_key_and_token_are_good_only_in_their_tenant(service) -> None:
    work = await service.register("work", join("cluster-1"))
    await service.register("personal", join("cluster-1"))
    before = [await service.roster(t) for t in ("work", "personal")]
    calls = (
        service.authorise("personal", work.member_key, work.member_token),
        service.identify("personal", work.member_key, work.member_token),
        service.heartbeat(
            "personal", work.member_key, work.member_token, Heartbeat(title="x")
        ),
        service.leave("personal", work.member_key, work.member_token),
    )
    for call in calls:
        with pytest.raises(MemberNotFound, match=r"^no such member$"):
            await call
    after = [await service.roster(t) for t in ("work", "personal")]
    assert after == before
    assert not any(m.record.left or m.record.title for ms in after for m in ms)
    assert await service.identify("work", work.member_key, work.member_token) == (
        "ops/cluster-1"
    )


async def test_a_join_in_one_tenant_never_replaces_the_other(service) -> None:
    work = await service.register("work", join("cluster-1"))
    personal = await service.register("personal", join("cluster-1"))
    again = await service.register("work", join("cluster-1"))
    assert again.member_key == work.member_key
    assert again.member_token != work.member_token
    # The personal member's token is still its own.
    await service.heartbeat(
        "personal", personal.member_key, personal.member_token, Heartbeat()
    )
    with pytest.raises(MemberForbidden):
        await service.heartbeat("work", work.member_key, work.member_token, Heartbeat())


async def test_a_configured_agent_holds_its_name_only_in_its_tenants(service) -> None:
    # agents_in returns every agent until Task 6, so the name is held in both.
    for tenant in ("work", "personal"):
        with pytest.raises(NameTaken):
            await service.register(tenant, join("assistant", namespace="default"))


async def test_a_covered_name_in_two_tenants_is_two_boxes(state) -> None:
    app = state(notifiers=covering("open"))
    service = await app.resolve(Members)
    work = await service.box_for("work", "open", "anyone")
    personal = await service.box_for("personal", "open", "anyone")
    assert work and personal and work != personal
    assert await service.box_for("work", "open", "anyone") == work
    assert await service.would_box("work", "open", "other")
