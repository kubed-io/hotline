"""What a presence starts and ends (MAIL-7, MAIL-21, MCP-32): a join and a heartbeat
replace the ``lapse:`` timer, a leave cancels it, and a presence that ends, by a leave or
a lapse, acknowledges what ``a2a://inbox/_next`` gave.

A send goes in through ``Hub.send``, the one entry both the MCP tool and the member
route call; ``FakeDocket`` holds the timers.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from kubed.mcp.queue import Inbox

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Heartbeat,
    NoScheduler,
    Registration,
    SendRequest,
    hash_token,
)
from kubed.hotline.hub import Hub, MemberRecords, Members, Notifications
from kubed.hotline.hub.mail import Mail
from kubed.hotline.hub.member_records import box_name, next_reader
from kubed.hotline.hub.notifications import lapse_key
from tests.fakes import FakeDocket

pytestmark = pytest.mark.unit

LAPSE_MARGIN = 1  # seconds after the presence expires


@pytest.fixture
def app(state):
    return state()


@pytest.fixture
async def notifications(app, docket: FakeDocket) -> Notifications:
    """The service, and the Docket a fired timer gets it from."""
    service = await app.resolve(Notifications)
    docket.provided["notifications"] = service
    return service


@pytest.fixture
async def service(app) -> Members:
    return await app.resolve(Members)


@pytest.fixture
async def inbox(app) -> Inbox:
    return await app.resolve(Inbox)


@pytest.fixture
async def mail(app) -> Mail:
    return await app.resolve(Mail)


async def join(
    service: Members, name: str = "x", namespace: str = "ops", tenant: str = "default"
) -> Any:
    return await service.register(
        tenant, Registration(namespace=namespace, name=name, labels={"team": "a"})
    )


async def leave(service: Members, joined: Any, tenant: str = "default") -> None:
    await service.leave(tenant, joined.member_key, joined.member_token)


async def beat(service: Members, joined: Any, tenant: str = "default") -> None:
    await service.heartbeat(tenant, joined.member_key, joined.member_token, Heartbeat())


async def send(hub: Hub, to: str, tenant: str = DEFAULT_TENANT, text: str = "hi"):
    return await hub.send(tenant, "alice", SendRequest(to=to, message=text), wait=0)


async def lapse(members: MemberRecords, joined: Any) -> None:
    """The presence expires, as the store does it."""
    await members.drop_presence(
        DEFAULT_TENANT, joined.member_key, hash_token(joined.member_token)
    )


# --- The lapse: timer ---


async def test_a_join_and_a_heartbeat_replace_the_lapse_timer(
    hub, docket, notifications, service, app
) -> None:
    settings = (await app.resolve(MemberRecords))._settings
    before = datetime.now(UTC)
    joined = await join(service)
    name = lapse_key(DEFAULT_TENANT, joined.member_key)
    assert name == f"t:default:lapse:{joined.member_key}"
    assert [k for k, _ in docket.replaced] == [name]
    gap = timedelta(seconds=settings.join_ttl + LAPSE_MARGIN)
    assert abs(docket.whens[name] - (before + gap)) < timedelta(seconds=5)
    docket.replaced.clear()
    before = datetime.now(UTC)
    await beat(service, joined)
    gap = timedelta(seconds=settings.ttl + LAPSE_MARGIN)
    assert [k for k, _ in docket.replaced] == [name]
    assert abs(docket.whens[name] - (before + gap)) < timedelta(seconds=5)


async def test_a_leave_cancels_the_lapse(
    hub, docket, notifications, service, members: MemberRecords
) -> None:
    joined = await join(service)
    key = joined.member_key
    await send(hub, "ops/x", text="one")
    await leave(service, joined)
    assert lapse_key(DEFAULT_TENANT, key) in docket.cancelled
    assert lapse_key(DEFAULT_TENANT, key) not in docket.timers


async def test_presence_survives_a_failing_lapse_timer(
    hub, docket, notifications, service, members: MemberRecords, monkeypatch
) -> None:
    async def no_docket() -> Any:
        raise LookupError("no docket")

    monkeypatch.setattr(notifications._timers, "_docket", no_docket)
    joined = await join(service)
    await send(hub, "ops/x")
    await beat(service, joined)
    await leave(service, joined)
    (present,) = await members.present(DEFAULT_TENANT, [joined.member_key])
    assert not present
    record = await members.get(DEFAULT_TENANT, joined.member_key)
    assert record is not None and record.left


async def test_no_docket_is_no_warning_on_a_leave(
    hub, docket, notifications, service, members: MemberRecords, monkeypatch, caplog
) -> None:
    async def no_docket() -> Any:
        raise NoScheduler("there is no scheduler here")

    joined = await join(service)
    await send(hub, "ops/x")
    monkeypatch.setattr(notifications._timers, "_docket", no_docket)
    caplog.set_level(logging.WARNING)
    await beat(service, joined)
    await leave(service, joined)
    assert caplog.records == []
    record = await members.get(DEFAULT_TENANT, joined.member_key)
    assert record is not None and record.left


# --- A presence that ends acknowledges what _next gave (MCP-32) ---

NEXT = "a2a://inbox/_next"
SECRET_URL = "redis://user:pass@db:6379"
ENDINGS = ["leave", "lapse"]
SENDERS = ("alice", "bob", "carol")


def web_of(app: Any) -> Any:
    """The member routes over in-process HTTP: the hooks' and ``hotline member``'s
    way in."""
    import httpx2

    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app.server.http_app()),
        base_url="http://test",
    )


async def absent_with_mail(
    hub: Hub, service: Members, members: MemberRecords, *texts: str
):
    """A hookless member whose presence lapsed, and mail for it. Each message has a
    sender of its own, so an answer to one finds the one task open from it
    (MAIL-33)."""
    joined = await join(service)
    await lapse(members, joined)
    for sender, text in zip(SENDERS[: len(texts)], texts, strict=True):
        await hub.send(
            DEFAULT_TENANT, sender, SendRequest(to="ops/x", message=text), wait=0
        )
    return joined


async def read_and_answer(app: Any, joined: Any) -> dict[str, Any]:
    """The member reads a2a://inbox/_next once and answers its sender over its own MCP
    connection, then stops: it never reads ``_next`` again."""
    import json

    from tests.test_visibility import KEY_HEADER, TOKEN_HEADER, over_http

    headers = {KEY_HEADER: joined.member_key, TOKEN_HEADER: joined.member_token}
    async with over_http(app, headers) as client:
        got = json.loads((await client.read_resource(NEXT))[0].text)
        given = got["message"]
        assert given is not None
        await client.call_tool(
            "send_message", {"to": given["from"], "message": "ok", "wait_seconds": 0}
        )
    return given


async def ends(how: str, app: Any, docket: FakeDocket, joined: Any) -> None:
    """The presence ends: ``hotline member leave`` (the leave route), or the
    ``lapse:`` timer of a presence that expired. The member's read renewed its
    presence (MBR-26), so a lapse is that presence expiring too."""
    from tests.test_visibility import TOKEN_HEADER

    key = joined.member_key
    if how == "leave":
        async with web_of(app) as web:
            left = await web.delete(
                f"/members/{key}", headers={TOKEN_HEADER: joined.member_token}
            )
        assert left.status_code == 204
    else:
        await lapse(await app.resolve(MemberRecords), joined)
        await docket.fire(lapse_key(DEFAULT_TENANT, key))


async def a_hooks_take(
    how: str, app: Any, service: Members, joined: Any, monkeypatch: Any
) -> Any:
    """A hook's take afterwards (the take route), with nothing held back as too
    fresh. A member that left takes as the next session to join its name."""
    from tests.test_visibility import TOKEN_HEADER

    if how == "leave":
        again = await join(service)
        assert again.member_key == joined.member_key
        joined = again
    monkeypatch.setattr("kubed.hotline.hub.mail.RETAKE_IDLE", 0)
    async with web_of(app) as web:
        return await web.post(
            f"/members/{joined.member_key}/inbox/take",
            json={},
            headers={TOKEN_HEADER: joined.member_token},
        )


@pytest.mark.parametrize("how", ENDINGS)
async def test_a_presence_that_ends_acks_what_next_gave(
    app,
    hub,
    docket,
    notifications,
    service,
    inbox,
    members: MemberRecords,
    how,
    monkeypatch,
) -> None:
    """MCP-32: the member read ``_next`` once, answered, and stopped. Its presence
    ending acknowledges that message, so the box is empty and no hook gets the
    message again."""
    joined = await absent_with_mail(hub, service, members, "one")
    key = joined.member_key
    await read_and_answer(app, joined)
    await ends(how, app, docket, joined)
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 0
    taken = await a_hooks_take(how, app, service, joined, monkeypatch)
    assert taken.status_code == 204


@pytest.mark.parametrize("how", ENDINGS)
async def test_a_presence_that_ends_leaves_a_hooks_take_alone(
    app,
    hub,
    docket,
    notifications,
    service,
    inbox,
    mail: Mail,
    members: MemberRecords,
    how,
) -> None:
    """MCP-32: only ``<key>:next``'s holdings go. A message a hook took (the take
    route's reader, the key) stays in the box, held by the hook, after the end."""
    joined = await absent_with_mail(hub, service, members, "one", "two")
    key, box = joined.member_key, box_name(DEFAULT_TENANT, joined.member_key)
    [hooked] = await mail.take(DEFAULT_TENANT, key, joined.member_token, count=1)
    given = await read_and_answer(app, joined)
    assert (hooked["text"], given["text"]) == ("one", "two")
    await ends(how, app, docket, joined)
    assert [m["id"] for m in await mail.peek(DEFAULT_TENANT, key)] == [hooked["id"]]
    assert await inbox.pending(box, key) == [hooked["id"]]
    assert await inbox.pending(box, next_reader(key)) == []


@pytest.mark.parametrize("how", ENDINGS)
async def test_a_store_failure_in_the_leave_ack_never_blocks_the_end(
    app,
    hub,
    docket,
    notifications,
    service,
    inbox,
    members: MemberRecords,
    how,
    monkeypatch,
    caplog,
) -> None:
    """A store that fails the acknowledgement is one WARNING by type, and the
    presence ends all the same: the member has left, and the message waits."""
    from kubed.mcp.store import StoreUnavailable

    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise StoreUnavailable(SECRET_URL)

    joined = await absent_with_mail(hub, service, members, "one")
    key = joined.member_key
    await read_and_answer(app, joined)
    caplog.set_level(logging.WARNING)
    with monkeypatch.context() as patched:
        patched.setattr(Inbox, "pending", fails)
        await ends(how, app, docket, joined)
    [warned] = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert "StoreUnavailable" in warned.getMessage()
    assert "user:pass" not in caplog.text and "db:6379" not in caplog.text
    assert warned.exc_info is None
    record = await members.get(DEFAULT_TENANT, key)
    assert record is not None and record.left == (how == "leave")
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 1


async def test_a_lapse_that_finds_the_presence_still_there_does_nothing(
    app, hub, docket, notifications, service, inbox, members: MemberRecords
) -> None:
    """A ``lapse:`` timer that fires while the member is present again releases
    nothing: what ``_next`` gave stays held."""
    joined = await absent_with_mail(hub, service, members, "one")
    key, box = joined.member_key, box_name(DEFAULT_TENANT, joined.member_key)
    await read_and_answer(app, joined)
    await docket.fire(lapse_key(DEFAULT_TENANT, key))
    (present,) = await members.present(DEFAULT_TENANT, [key])
    assert present
    assert len(await inbox.pending(box, next_reader(key))) == 1
    assert await inbox.size(box) == 1
