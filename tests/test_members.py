"""The Members service: register, join, heartbeat, bind, leave, find (MBR-1, MBR-2,
MBR-15 to MBR-17, MBR-20 to MBR-22, MAIL-15)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from kubed.mcp.store import Store
from pydantic import ValidationError

from kubed.hotline.domain import (
    Heartbeat,
    InvalidRequest,
    Joined,
    MemberForbidden,
    MemberNotFound,
    NameTaken,
    Registration,
    slug_of,
)
from kubed.hotline.hub import MemberRecords, Members
from kubed.hotline.hub.member_records import presence_key

pytestmark = pytest.mark.unit

ENDS = 5.0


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
        Registration(namespace="selenium-flow", name="code-245", labels=labels)
    )
    assert isinstance(got, Joined)
    assert got.address == "selenium-flow/code-245"
    assert got.member_key.startswith("mbr_")
    assert got.member_token.startswith("mtk_")
    found = await service.find("selenium-flow", "code-245")
    assert found is not None
    assert found.online
    assert found.record.status == "online"
    assert found.record.labels == labels
    assert found.record.joined is True
    assert got.member_token not in found.record.model_dump_json()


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
    got = await service.register(join())
    assert (presence_key(got.member_key), 50) in seen
    seen.clear()
    await service.heartbeat(got.member_key, got.member_token, Heartbeat())
    assert (presence_key(got.member_key), 5) in seen


async def test_a_join_to_a_held_name_takes_it_over(service, members) -> None:
    first = await service.register(join(labels={"a": "1"}, member_id=None))
    await service.heartbeat(first.member_key, first.member_token, Heartbeat())
    # bind an id, then be replaced
    await service.heartbeat(
        first.member_key, first.member_token, Heartbeat(member_id="claude:s1")
    )
    second = await service.register(join(labels={"b": "2"}))
    assert second.member_key == first.member_key
    assert second.member_token != first.member_token
    found = await service.find("ops", "code-1")
    assert found is not None
    assert found.record.labels == {"b": "2"}
    assert found.record.member_id is None
    assert await members.key_of_member_id("claude:s1") is None
    with pytest.raises(MemberForbidden):
        await service.heartbeat(first.member_key, first.member_token, Heartbeat())
    await service.heartbeat(second.member_key, second.member_token, Heartbeat())


async def test_register_derives_a_name(service) -> None:
    got = await service.register(session("claude:a", title="Fix the login bug!"))
    assert got.address == "ops/fix-the-login-bug"
    plain = await service.register(session("claude:b"))
    ns, name = plain.address.split("/")
    assert ns == "ops"
    assert name.startswith("claude-ops-") and len(name) == len("claude-ops-") + 4
    empty = await service.register(
        Registration(namespace="ops", member_id="agy:c", harness="agy", title="!!!")
    )
    assert empty.address.startswith("ops/agy-ops-")
    again = await service.register(session("claude:d", title="Fix the login bug!"))
    assert again.address.startswith("ops/fix-the-login-bug-")
    assert len(again.address) == len("ops/fix-the-login-bug-") + 4
    taken = await service.register(session("claude:e", alias="fix-the-login-bug-x"))
    assert taken.address == "ops/fix-the-login-bug-x"
    with pytest.raises(NameTaken):
        await service.register(session("claude:f", alias="fix-the-login-bug"))
    same = await service.register(session("claude:a", alias="fix-the-login-bug"))
    assert same.address == "ops/fix-the-login-bug"


async def test_a_re_register_keeps_key_and_name_and_mints_a_token(service) -> None:
    first = await service.register(session(title="Work"))
    second = await service.register(session())
    assert second.member_key == first.member_key
    assert second.address == first.address
    assert second.member_token != first.member_token
    with pytest.raises(MemberForbidden):
        await service.heartbeat(first.member_key, first.member_token, Heartbeat())
    renamed = await service.register(session(alias="new-name"))
    assert renamed.member_key == first.member_key
    assert renamed.address == "ops/new-name"
    assert await service.find("ops", "work") is None
    member = await service.find("ops", "new-name")
    assert member is not None and member.record.member_key == first.member_key
    # the old name is free again
    other = await service.register(session("claude:other", alias="work"))
    assert other.address == "ops/work"


async def test_a_configured_agents_name_is_taken(service) -> None:
    for name in ("assistant", "reviewer"):
        with pytest.raises(NameTaken):
            await service.register(join(name, namespace="default"))
        with pytest.raises(NameTaken):
            await service.register(session("claude:s", namespace="default", alias=name))
    assert (await service.register(join("assistant", namespace="ops"))).address == (
        "ops/assistant"
    )
    derived = await service.register(
        session("claude:t", namespace="default", title="assistant")
    )
    assert derived.address.startswith("default/assistant-")


async def test_heartbeat_updates_title_and_status_and_revives(state) -> None:
    app = state(members={"ttl": 1, "join_ttl": 1, "undelivered_ttl": 1})
    service = await app.resolve(Members)
    got = await service.register(join())
    await service.heartbeat(
        got.member_key, got.member_token, Heartbeat(title="T", status="busy")
    )
    found = await service.find("ops", "code-1")
    assert found is not None
    assert (found.record.title, found.record.status, found.online) == (
        "T",
        "busy",
        True,
    )
    async with asyncio.timeout(ENDS):
        await asyncio.sleep(1.2)
    lapsed = await service.find("ops", "code-1")
    assert lapsed is not None and not lapsed.online
    await service.heartbeat(got.member_key, got.member_token, Heartbeat())
    revived = await service.find("ops", "code-1")
    assert revived is not None and revived.online
    assert revived.record.title == "T"


async def test_heartbeat_on_an_expired_record_is_not_found(
    state, members: MemberRecords
) -> None:
    app = state(members={"ttl": 1, "join_ttl": 1, "undelivered_ttl": 1})
    service = await app.resolve(Members)
    records = await app.resolve(MemberRecords)
    got = await service.register(join())
    async with asyncio.timeout(ENDS):
        await asyncio.sleep(2.3)
    with pytest.raises(MemberNotFound):
        await service.heartbeat(got.member_key, got.member_token, Heartbeat())
    assert await records.get(got.member_key) is None
    assert await records.present([got.member_key]) == [False]
    assert await service.find("ops", "code-1") is None
    with pytest.raises(MemberNotFound):
        await service.heartbeat("mbr_unknown", "mtk_x", Heartbeat())
    del members


@pytest.mark.parametrize("which", ["none", "empty", "other"])
async def test_heartbeat_with_the_wrong_or_no_token_is_forbidden(
    service, which: str
) -> None:
    mine = await service.register(join())
    other = await service.register(join("code-2"))
    token = {"none": None, "empty": "", "other": other.member_token}[which]
    with pytest.raises(MemberForbidden):
        await service.heartbeat(mine.member_key, token, Heartbeat())
    with pytest.raises(MemberForbidden):
        await service.leave(mine.member_key, token)


async def test_binding(service, members) -> None:
    one = await service.register(join("one"))
    two = await service.register(join("two"))
    await service.heartbeat(
        one.member_key, one.member_token, Heartbeat(member_id="claude:s1")
    )
    assert await members.key_of_member_id("claude:s1") == one.member_key
    with pytest.raises(NameTaken):
        await service.heartbeat(
            two.member_key, two.member_token, Heartbeat(member_id="claude:s1")
        )
    await service.heartbeat(
        one.member_key, one.member_token, Heartbeat(member_id="claude:s2")
    )
    assert await members.key_of_member_id("claude:s1") is None
    assert await members.key_of_member_id("claude:s2") == one.member_key
    reg = await service.register(session("claude:r"))
    with pytest.raises(InvalidRequest):
        await service.heartbeat(
            reg.member_key, reg.member_token, Heartbeat(member_id="claude:other")
        )
    await service.heartbeat(
        reg.member_key, reg.member_token, Heartbeat(member_id="claude:r")
    )


async def test_leave(service, members) -> None:
    got = await service.register(join())
    await service.leave(got.member_key, got.member_token)
    found = await service.find("ops", "code-1")
    assert found is not None
    assert not found.online and found.record.left is True
    assert await members.present([got.member_key]) == [False]
    await service.leave(got.member_key, got.member_token)  # a second leave: a no-op
    with pytest.raises(MemberForbidden):
        await service.heartbeat(got.member_key, got.member_token, Heartbeat())
    with pytest.raises(MemberNotFound):
        await service.leave("mbr_unknown", got.member_token)
    again = await service.register(join())
    assert again.member_key == got.member_key
    back = await service.find("ops", "code-1")
    assert back is not None and back.record.left is False and back.online


async def test_roster_is_newest_first_and_skips_expired_records(state) -> None:
    app = state(members={"ttl": 1, "join_ttl": 1, "undelivered_ttl": 1})
    service = await app.resolve(Members)
    old = await service.register(join("old"))
    async with asyncio.timeout(ENDS):
        await asyncio.sleep(2.3)
    await service.register(join("one"))
    await service.register(join("two"))
    names = [m.record.name for m in await service.roster()]
    assert names == ["two", "one"]
    assert old.member_key not in [m.record.member_key for m in await service.roster()]


async def test_find_is_none_for_an_unknown_name(service) -> None:
    assert await service.find("ops", "nobody") is None


@pytest.mark.usefixtures("racy")
async def test_concurrent_joins_of_one_name_make_one_key(service, members) -> None:
    async with asyncio.timeout(ENDS * 3):
        got = await asyncio.gather(*(service.register(join()) for _ in range(12)))
    assert {g.member_key for g in got} == {got[0].member_key}
    key = got[0].member_key
    works: list[bool] = []
    for g in got:
        try:
            await service.heartbeat(key, g.member_token, Heartbeat())
            works.append(True)
        except MemberForbidden:
            works.append(False)
    assert works.count(True) == 1
    assert [m.record.member_key for m in await service.roster()] == [key]
    assert await members.key_of("ops", "code-1") == key


@pytest.mark.usefixtures("racy")
async def test_concurrent_registers_of_one_alias_leave_one_winner(
    service, members
) -> None:
    async with asyncio.timeout(ENDS * 3):
        got = await asyncio.gather(
            *(
                service.register(session(f"claude:s{i}", alias="the-one"))
                for i in range(10)
            ),
            return_exceptions=True,
        )
    won = [g for g in got if isinstance(g, Joined)]
    assert len(won) == 1
    assert all(isinstance(g, NameTaken) for g in got if not isinstance(g, Joined))
    roster = await service.roster()
    assert [m.record.member_key for m in roster] == [won[0].member_key]
    assert await members.key_of("ops", "the-one") == won[0].member_key


@pytest.mark.usefixtures("racy")
async def test_concurrent_registers_of_one_session_make_one_key(service) -> None:
    async with asyncio.timeout(ENDS * 3):
        got = await asyncio.gather(*(service.register(session()) for _ in range(8)))
    assert len({g.member_key for g in got}) == 1
    assert len({g.address for g in got}) == 1
    assert len(await service.roster()) == 1


async def test_a_join_of_a_held_name_leaves_no_orphan(service, members) -> None:
    first = await service.register(join())
    await service.register(join())
    await service.register(join())
    assert [m.record.member_key for m in await service.roster()] == [first.member_key]
    assert await members.key_of("ops", "code-1") == first.member_key
