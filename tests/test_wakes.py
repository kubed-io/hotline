"""The first wake (MAIL-7, MAIL-8, MAIL-9, MAIL-18, MAIL-20, MAIL-21): mail that lands in
a box nobody is present for sends one wake event, arms ``stuck:`` before the state is
written, and nothing repeats it until the box is stuck and more mail redrives it.

A send goes in through ``Hub.send``, the one entry both the MCP tool and the member
route call; ``FakeDocket`` holds the timers and a spy on ``Bus.publish`` hears the wakes.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from kubed.mcp.bus import Bus
from kubed.mcp.queue import Inbox

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Heartbeat,
    NoScheduler,
    Registration,
    SendRequest,
    TaskState,
    WakeClaim,
    hash_token,
)
from kubed.hotline.hub import Hub, MemberRecords, Members, Wakes
from kubed.hotline.hub.mail import Mail
from kubed.hotline.hub.member_records import box_name, next_reader
from kubed.hotline.hub.records import topic
from kubed.hotline.hub.wakes import lapse_key, stuck_key
from tests.fakes import FakeDocket, fire_stuck

pytestmark = pytest.mark.unit

ENDS = 5.0
AFTER = 900  # members.namespaces[].wake.stuck_after, the default


@pytest.fixture
def app(state):
    return state(
        members={
            "namespaces": [
                {"name": "open", "mailbox": "open"},
                {"name": "capped", "wake": {"max_attempts": 2}},
            ]
        }
    )


@pytest.fixture
async def wakes(app, docket: FakeDocket) -> Wakes:
    """The service, and the Docket a fired timer gets it from."""
    service = await app.resolve(Wakes)
    docket.provided["wakes"] = service
    return service


@pytest.fixture
async def service(app) -> Members:
    return await app.resolve(Members)


@pytest.fixture
async def inbox(app) -> Inbox:
    return await app.resolve(Inbox)


@pytest.fixture
async def heard(app, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Every ``Bus.publish`` as ``(topic, message)``, in order; each goes on."""
    calls: list[tuple[str, Any]] = []
    real = Bus.publish

    async def spy(self: Bus, name: str, message: Any) -> int:
        calls.append((name, message))
        return await real(self, name, message)

    monkeypatch.setattr(Bus, "publish", spy)
    return calls


def wakes_on(heard: list[tuple[str, Any]], tenant: str = DEFAULT_TENANT, name="wake"):
    return [m for t, m in heard if t == topic(tenant, name)]


async def join(
    service: Members, name: str = "x", namespace: str = "ops", tenant: str = "default"
) -> Any:
    return await service.register(
        tenant, Registration(namespace=namespace, name=name, labels={"team": "a"})
    )


async def leave(service: Members, joined: Any, tenant: str = "default") -> None:
    await service.leave(tenant, joined.member_key, joined.member_token)


async def send(hub: Hub, to: str, tenant: str = DEFAULT_TENANT, text: str = "hi"):
    return await hub.send(tenant, "alice", SendRequest(to=to, message=text), wait=0)


# --- The first wake ---


async def test_mail_to_an_absent_member_publishes_one_wake(
    hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    await leave(service, joined)
    before = datetime.now(UTC)
    task = await send(hub, "ops/x")
    assert task.state == TaskState.SUBMITTED
    key = joined.member_key
    [event] = wakes_on(heard)
    assert event == {
        "tenant": "default",
        "member_key": key,
        "agent": "ops/x",
        "namespace": "ops",
        "name": "x",
        "labels": {"team": "a"},
        "task_id": task.task_id,
        "message_id": task.messages[0].message_id,
        "waiting": 1,
        "attempt": 1,
    }
    assert event["message_id"].startswith("msg_")
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None
    assert (record.state, record.attempt, record.waiting) == ("pending", 1, 1)
    when = docket.whens[stuck_key(DEFAULT_TENANT, key, 1)]
    since = datetime.fromisoformat(record.since)
    assert abs((when - since) - timedelta(seconds=AFTER)) < timedelta(seconds=5)
    assert before + timedelta(seconds=AFTER) <= when


async def test_mail_to_an_open_name_wakes_with_no_labels(
    hub, docket, wakes, members: MemberRecords, heard
) -> None:
    task = await send(hub, "open/ghost")
    [event] = wakes_on(heard)
    assert event["agent"] == "open/ghost"
    assert (event["namespace"], event["name"]) == ("open", "ghost")
    assert event["labels"] == {}
    assert event["task_id"] == task.task_id
    record = await members.wake(DEFAULT_TENANT, event["member_key"])
    assert record is not None and record.state == "pending"
    assert stuck_key(DEFAULT_TENANT, event["member_key"], 1) in docket.whens


async def test_mail_to_a_present_member_wakes_nobody(
    hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    await send(hub, "ops/x")
    assert wakes_on(heard) == []
    assert await members.wake(DEFAULT_TENANT, joined.member_key) is None
    assert not any(":stuck:" in k for k, _ in docket.replaced)


@pytest.mark.parametrize("phase", ["pending", "claimed"])
async def test_more_mail_to_a_pending_or_claimed_box_raises_waiting_and_sends_nothing(
    hub, docket, wakes, service, members: MemberRecords, heard, phase
) -> None:
    joined = await join(service)
    await leave(service, joined)
    key = joined.member_key
    await send(hub, "ops/x", text="one")
    if phase == "claimed":
        await members.update_wake(
            DEFAULT_TENANT,
            key,
            lambda old: old.model_copy(update={"state": "claimed", "by": "w"}),
        )
    second = await send(hub, "ops/x", text="two")
    third = await send(hub, "ops/x", text="three")
    assert len(wakes_on(heard)) == 1
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None
    assert (record.state, record.attempt, record.waiting) == (phase, 1, 3)
    assert record.task_id == third.task_id and record.task_id != second.task_id
    assert [k for k, _ in docket.replaced if ":stuck:" in k] == [
        stuck_key(DEFAULT_TENANT, key, 1)
    ]


async def test_a_send_to_a_configured_agent_publishes_no_wake(
    hub, docket, wakes, members: MemberRecords, heard
) -> None:
    await send(hub, "assistant")
    assert wakes_on(heard) == []
    assert not any(":stuck:" in k for k, _ in docket.replaced)


# --- Stuck ---


async def test_the_stuck_timer_marks_a_pending_box_stuck_once(
    app, hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    await leave(service, joined)
    key = joined.member_key
    await send(hub, "ops/x")
    name = stuck_key(DEFAULT_TENANT, key, 1)
    function, args = docket.timers[name]
    await fire_stuck(app, docket, key)
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None and record.state == "stuck"
    [event] = wakes_on(heard, name="wake.stuck")
    assert event["member_key"] == key
    assert (event["agent"], event["namespace"], event["name"]) == ("ops/x", "ops", "x")
    assert event["labels"] == {"team": "a"}
    assert event["wake"]["state"] == "stuck"
    assert event["wake"]["attempt"] == 1
    docket.timers[name] = (function, args)
    await docket.fire(name)
    assert len(wakes_on(heard, name="wake.stuck")) == 1


async def test_a_stuck_timer_of_another_attempt_does_nothing(
    hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    await leave(service, joined)
    key = joined.member_key
    await send(hub, "ops/x")
    await wakes.stuck(DEFAULT_TENANT, key, 2)
    await wakes.stuck(DEFAULT_TENANT, "mbr_" + "0" * 32, 1)
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None and record.state == "pending"
    assert wakes_on(heard, name="wake.stuck") == []


async def test_mail_to_a_stuck_box_redrives_until_max_attempts(
    app, hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service, namespace="capped")
    await leave(service, joined)
    key = joined.member_key
    await send(hub, "capped/x")
    await fire_stuck(app, docket, key)
    again = await send(hub, "capped/x", text="again")
    first, second = wakes_on(heard)
    assert (first["attempt"], second["attempt"]) == (1, 2)
    assert second["task_id"] == again.task_id
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None and (record.state, record.attempt) == ("pending", 2)
    assert stuck_key(DEFAULT_TENANT, key, 2) in docket.whens
    await fire_stuck(app, docket, key, 2)
    before = (await members.wake(DEFAULT_TENANT, key)).waiting
    await send(hub, "capped/x", text="more")
    assert len(wakes_on(heard)) == 2
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None
    assert (record.state, record.attempt, record.waiting) == ("stuck", 2, before + 1)
    assert len(wakes_on(heard, name="wake.stuck")) == 2


async def test_racing_mail_sends_one_wake(
    hub, docket, wakes, service, members: MemberRecords, heard, racy
) -> None:
    joined = await join(service)
    await leave(service, joined)
    async with asyncio.timeout(ENDS):
        await asyncio.gather(
            *(send(hub, "ops/x", text=f"m{n}") for n in range(5)),
        )
    assert len(wakes_on(heard)) == 1
    record = await members.wake(DEFAULT_TENANT, joined.member_key)
    assert record is not None and record.waiting == 5


async def test_mail_that_landed_with_the_first_is_counted_once(
    hub, docket, wakes, service, members: MemberRecords, heard, monkeypatch
) -> None:
    """Two messages are both in the box before either send reaches ``Wakes``: the first
    wake's ``waiting`` is the box's size, and the second send must not count its message
    again (two replicas racing)."""
    joined = await join(service)
    await leave(service, joined)
    real = Wakes.landed
    landed: list[object] = []
    both = asyncio.Event()

    async def landed_after_both(self: Wakes, record: Any) -> None:
        landed.append(record)
        if len(landed) == 2:
            both.set()
        await both.wait()
        await real(self, record)

    monkeypatch.setattr(Wakes, "landed", landed_after_both)
    async with asyncio.timeout(ENDS):
        await asyncio.gather(send(hub, "ops/x", text="a"), send(hub, "ops/x", text="b"))
    assert len(wakes_on(heard)) == 1
    record = await members.wake(DEFAULT_TENANT, joined.member_key)
    assert record is not None and record.waiting == 2


# --- A wake never fails what caused it ---


async def test_the_stuck_timer_is_armed_before_the_state(
    hub, docket, wakes, service, members: MemberRecords, heard, monkeypatch, inbox
) -> None:
    joined = await join(service)
    await leave(service, joined)
    key = joined.member_key

    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the store is down")

    monkeypatch.setattr(MemberRecords, "update_wake", boom)
    task = await send(hub, "ops/x")
    assert task.state == TaskState.SUBMITTED
    name = stuck_key(DEFAULT_TENANT, key, 1)
    assert name in docket.whens
    monkeypatch.undo()
    assert await members.wake(DEFAULT_TENANT, key) is None
    await docket.fire(name)
    assert await members.wake(DEFAULT_TENANT, key) is None
    assert wakes_on(heard) == [] and wakes_on(heard, name="wake.stuck") == []


async def test_a_wake_failure_never_fails_the_send(
    hub, docket, wakes, service, inbox, members, monkeypatch, caplog
) -> None:
    joined = await join(service)
    await leave(service, joined)
    key = joined.member_key
    caplog.set_level(logging.WARNING)

    async def bus_down(self: Bus, name: str, message: Any) -> int:
        raise ConnectionError("secret-host.example")

    monkeypatch.setattr(Bus, "publish", bus_down)
    task = await send(hub, "ops/x", text="one")
    assert task.state == TaskState.SUBMITTED
    assert "ConnectionError" in caplog.text
    assert "secret-host" not in caplog.text
    monkeypatch.undo()
    await members.clear_wake(DEFAULT_TENANT, key)

    async def no_docket(*args: Any, **kwargs: Any) -> None:
        raise NoScheduler("there is no scheduler here")

    from kubed.hotline.hub.wakes import WakeTimers

    monkeypatch.setattr(WakeTimers, "arm_stuck", no_docket)
    task = await send(hub, "ops/x", text="two")
    assert task.state == TaskState.SUBMITTED
    # No Docket is no wake and no error: nothing is logged above debug.
    assert "NoScheduler" not in caplog.text
    assert await members.wake(DEFAULT_TENANT, key) is None
    named = box_name(DEFAULT_TENANT, key)
    assert await inbox.size(named) == 2


async def test_a_wake_is_heard_only_on_its_tenants_topic(
    hub, docket, wakes, service, app, heard
) -> None:
    bus = await app.resolve(Bus)
    joined = await join(service, tenant="work")
    await service.leave("work", joined.member_key, joined.member_token)
    async with (
        bus.listen(topic("work", "wake")) as mine,
        bus.listen(topic("personal", "wake")) as theirs,
    ):
        await send(hub, "ops/x", tenant="work")
        async with asyncio.timeout(ENDS):
            event = await mine.__anext__()
        assert event["tenant"] == "work"
        assert event["member_key"] == joined.member_key
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.3):
                await theirs.__anext__()
    assert [t for t, _ in heard if t.endswith(":wake")] == ["t:work:wake"]
    assert stuck_key("work", joined.member_key, 1) in docket.whens


# --- A presence that starts or ends ---

LAPSE_MARGIN = 1  # seconds after the presence expires


@pytest.fixture
async def mail(app) -> Mail:
    return await app.resolve(Mail)


async def beat(service: Members, joined: Any, tenant: str = "default") -> None:
    await service.heartbeat(tenant, joined.member_key, joined.member_token, Heartbeat())


async def lapse(members: MemberRecords, joined: Any) -> None:
    """The presence expires, as the store does it."""
    await members.drop_presence(
        DEFAULT_TENANT, joined.member_key, hash_token(joined.member_token)
    )


async def test_a_join_and_a_heartbeat_replace_the_lapse_timer(
    hub, docket, wakes, service, app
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


async def test_a_leave_with_mail_waiting_wakes_and_cancels_the_lapse(
    hub, docket, wakes, service, members: MemberRecords, heard, inbox
) -> None:
    joined = await join(service)
    key = joined.member_key
    await send(hub, "ops/x", text="one")
    await send(hub, "ops/x", text="two")
    assert wakes_on(heard) == []
    await leave(service, joined)
    assert lapse_key(DEFAULT_TENANT, key) in docket.cancelled
    [event] = wakes_on(heard)
    assert event["task_id"] is None and event["message_id"] is None
    assert event["member_key"] == key and event["agent"] == "ops/x"
    assert (event["waiting"], event["attempt"]) == (2, 1)
    assert event["labels"] == {"team": "a"}
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None and record.state == "pending"
    name = stuck_key(DEFAULT_TENANT, key, 1)
    assert name in docket.whens


async def test_a_leave_with_an_empty_box_wakes_nobody(
    hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    await leave(service, joined)
    assert wakes_on(heard) == []
    assert await members.wake(DEFAULT_TENANT, joined.member_key) is None


async def test_a_lapse_with_mail_waiting_wakes(
    hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    key = joined.member_key
    await send(hub, "ops/x")
    await lapse(members, joined)
    assert wakes_on(heard) == []
    await docket.fire(lapse_key(DEFAULT_TENANT, key))
    [event] = wakes_on(heard)
    assert (event["task_id"], event["message_id"]) == (None, None)
    assert event["waiting"] == 1 and event["member_key"] == key
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None and record.state == "pending"


async def test_a_lapse_that_finds_the_presence_still_there_does_nothing(
    hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    await send(hub, "ops/x")
    await docket.fire(lapse_key(DEFAULT_TENANT, joined.member_key))
    assert wakes_on(heard) == []
    assert await members.wake(DEFAULT_TENANT, joined.member_key) is None


async def test_a_lapse_with_an_empty_box_wakes_nobody(
    hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    await lapse(members, joined)
    await docket.fire(lapse_key(DEFAULT_TENANT, joined.member_key))
    assert wakes_on(heard) == []


async def test_a_heartbeat_racing_a_lapse_never_wakes_a_present_member(
    hub, docket, wakes, service, members: MemberRecords, heard, racy
) -> None:
    joined = await join(service)
    key = joined.member_key
    await send(hub, "ops/x")
    await lapse(members, joined)
    async with asyncio.timeout(ENDS):
        await asyncio.gather(
            docket.fire(lapse_key(DEFAULT_TENANT, key)), beat(service, joined)
        )
    (present,) = await members.present(DEFAULT_TENANT, [key])
    assert present
    # A wake heard is fine only if the box was cleared by the presence after it.
    assert await members.wake(DEFAULT_TENANT, key) is None
    assert docket.replaced and docket.replaced[-1][0] == lapse_key(DEFAULT_TENANT, key)
    assert lapse_key(DEFAULT_TENANT, key) in docket.timers


def once(obj: Any, method: str, run: Any, *, nth: int = 1, after: bool = False):
    """The ``nth`` call of ``obj.method`` runs ``run()`` to completion just before it
    (or, with ``after``, just after it); every other call just goes on."""
    real = getattr(obj, method)
    calls: list[int] = []

    async def wrapper(*args: Any, **kw: Any) -> Any:
        calls.append(1)
        hit = len(calls) == nth
        if hit and not after:
            await run()
        result = await real(*args, **kw)
        if hit and after:
            await run()
        return result

    setattr(obj, method, wrapper)


async def stale_presence(service: Members, members: MemberRecords) -> Any:
    """Two joins of a held name race, and the older's presence write lands after
    the newer join is done: the presence holds the older token's hash (#52). The
    newer join."""
    await join(service)
    out: dict[str, Any] = {}

    async def newer() -> None:
        out["j"] = await join(service)

    once(members, "set_presence", newer)
    await join(service)
    return out["j"]


async def test_a_leave_after_racing_joins_wakes_once(
    hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    newer = await stale_presence(service, members)
    await send(hub, "ops/x")
    assert wakes_on(heard) == []
    await leave(service, newer)
    [event] = wakes_on(heard)
    assert event["member_key"] == newer.member_key and event["waiting"] == 1


async def test_a_heartbeat_racing_a_newer_join_sends_no_wake(
    hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    """Three joins race (#52): the heartbeat taking back the stale presence must not
    leave the newest join absent, so mail to it wakes nobody."""
    newer = await stale_presence(service, members)
    out: dict[str, Any] = {}

    async def newest() -> None:
        out["j"] = await join(service)

    once(members, "get", newest, nth=2, after=True)  # authorise is the 1st
    await beat(service, newer)
    await send(hub, "ops/x")
    assert wakes_on(heard) == []
    assert await members.wake(DEFAULT_TENANT, out["j"].member_key) is None


async def test_a_wake_written_as_a_presence_begins_is_cleared(
    hub, docket, wakes, service, members: MemberRecords, heard, monkeypatch
) -> None:
    """The presence begins between the absence check and the write."""
    joined = await join(service)
    key = joined.member_key
    await send(hub, "ops/x")
    await lapse(members, joined)
    real = MemberRecords.update_wake

    async def late(self: MemberRecords, tenant: str, k: str, change: Any) -> Any:
        written = await real(self, tenant, k, change)
        await beat(service, joined)
        return written

    monkeypatch.setattr(MemberRecords, "update_wake", late)
    await docket.fire(lapse_key(DEFAULT_TENANT, key))
    monkeypatch.undo()
    assert wakes_on(heard) == []
    assert await members.wake(DEFAULT_TENANT, key) is None


@pytest.mark.parametrize("how", ["join", "heartbeat"])
async def test_becoming_present_clears_the_wake(
    hub, docket, wakes, service, members: MemberRecords, heard, how
) -> None:
    joined = await join(service)
    key = joined.member_key
    await send(hub, "ops/x")
    await lapse(members, joined)
    await docket.fire(lapse_key(DEFAULT_TENANT, key))
    assert await members.wake(DEFAULT_TENANT, key) is not None
    if how == "join":
        await join(service)
    else:
        await beat(service, joined)
    assert await members.wake(DEFAULT_TENANT, key) is None


async def test_acking_the_last_message_clears_the_wake(
    hub, docket, wakes, service, mail: Mail, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    key, token = joined.member_key, joined.member_token
    await send(hub, "ops/x", text="one")
    await send(hub, "ops/x", text="two")
    await lapse(members, joined)
    await docket.fire(lapse_key(DEFAULT_TENANT, key))
    assert await members.wake(DEFAULT_TENANT, key) is not None
    first, second = await mail.take(DEFAULT_TENANT, key, token, count=2)
    assert await mail.ack(DEFAULT_TENANT, key, token, [first["id"]]) == 1
    assert await members.wake(DEFAULT_TENANT, key) is not None
    assert await mail.ack(DEFAULT_TENANT, key, token, [second["id"]]) == 1
    assert await members.wake(DEFAULT_TENANT, key) is None


async def test_reading_next_until_null_clears_the_wake(
    app, hub, docket, wakes, service, inbox, members: MemberRecords, heard
) -> None:
    """MCP-32, MAIL-8: a member woken for its mail reads a2a://inbox/_next until its
    message is null. Its first read proves it here and renews its presence (MBR-26),
    which clears the wake; the null read acknowledges the last message, so the box
    is empty and the leave after it sends no second wake."""
    import json

    from tests.test_visibility import KEY_HEADER, TOKEN_HEADER, over_http

    joined = await join(service)
    key = joined.member_key
    await send(hub, "ops/x", text="one")
    await send(hub, "ops/x", text="two")
    await lapse(members, joined)
    await docket.fire(lapse_key(DEFAULT_TENANT, key))
    assert len(wakes_on(heard)) == 1
    headers = {KEY_HEADER: key, TOKEN_HEADER: joined.member_token}
    read: list[Any] = []
    states = []
    async with over_http(app, headers) as client:
        while not read or read[-1]["message"] is not None:
            got = await client.read_resource("a2a://inbox/_next")
            read.append(json.loads(got[0].text))
            wake = await members.wake(DEFAULT_TENANT, key)
            states.append(None if wake is None else wake.state)
    assert [r["message"] and r["message"]["text"] for r in read] == ["one", "two", None]
    # The member is present from its first read: no wake stands while it reads.
    assert states == [None, None, None]
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 0
    await leave(service, joined)
    assert len(wakes_on(heard)) == 1
    assert await members.wake(DEFAULT_TENANT, key) is None


# --- A presence that ends acknowledges what _next gave (MCP-32, MAIL-8) ---

NEXT = "a2a://inbox/_next"
SECRET_URL = "redis://user:pass@db:6379"
ENDINGS = ["leave", "lapse"]


def web_of(app: Any) -> Any:
    """The member routes over in-process HTTP: the hooks' and ``hotline member``'s
    way in."""
    import httpx2

    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app.server.http_app()),
        base_url="http://test",
    )


async def woken(hub: Hub, service: Members, members: MemberRecords, *texts: str):
    """A hookless member whose presence lapsed, and mail for it that sent a wake.
    Each message has a sender of its own, so an answer to one finds the one task
    open from it (MAIL-33)."""
    joined = await join(service)
    await lapse(members, joined)
    for sender, text in zip(SENDERS[: len(texts)], texts, strict=True):
        await hub.send(
            DEFAULT_TENANT, sender, SendRequest(to="ops/x", message=text), wait=0
        )
    return joined


SENDERS = ("alice", "bob", "carol")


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
    wakes,
    service,
    inbox,
    members: MemberRecords,
    heard,
    how,
    monkeypatch,
) -> None:
    """MCP-32, MAIL-8: the member read ``_next`` once, answered, and stopped. Its
    presence ending acknowledges that message, so the box is empty, the wake is
    cleared, no second wake is sent, and no hook gets the message again."""
    joined = await woken(hub, service, members, "one")
    key = joined.member_key
    assert len(wakes_on(heard)) == 1
    await read_and_answer(app, joined)
    # The read renewed the presence (MBR-26): the member is here, so no wake stands.
    assert await members.wake(DEFAULT_TENANT, key) is None
    await ends(how, app, docket, joined)
    assert await inbox.size(box_name(DEFAULT_TENANT, key)) == 0
    assert await members.wake(DEFAULT_TENANT, key) is None
    assert len(wakes_on(heard)) == 1
    taken = await a_hooks_take(how, app, service, joined, monkeypatch)
    assert taken.status_code == 204


@pytest.mark.parametrize("how", ENDINGS)
async def test_a_presence_that_ends_leaves_a_hooks_take_alone(
    app,
    hub,
    docket,
    wakes,
    service,
    inbox,
    mail: Mail,
    members: MemberRecords,
    heard,
    how,
) -> None:
    """MCP-32: only ``<key>:next``'s holdings go. A message a hook took (the take
    route's reader, the key) stays in the box, held by the hook, after the end."""
    joined = await woken(hub, service, members, "one", "two")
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
    wakes,
    service,
    inbox,
    members: MemberRecords,
    heard,
    how,
    monkeypatch,
    caplog,
) -> None:
    """A store that fails the acknowledgement is one WARNING by type, and the
    presence ends all the same: the member has left, and the message waits."""
    from kubed.mcp.store import StoreUnavailable

    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise StoreUnavailable(SECRET_URL)

    joined = await woken(hub, service, members, "one")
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


async def test_taken_unacked_mail_still_wakes(
    hub, docket, wakes, service, mail: Mail, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    key, token = joined.member_key, joined.member_token
    await send(hub, "ops/x")
    [taken] = await mail.take(DEFAULT_TENANT, key, token)
    assert taken["text"] == "hi"
    await leave(service, joined)
    [event] = wakes_on(heard)
    assert event["waiting"] == 1


@pytest.mark.parametrize("failing", ["docket", "bus"])
async def test_presence_survives_a_failing_wake(
    hub, docket, wakes, service, members: MemberRecords, heard, monkeypatch, failing
) -> None:
    async def down(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("secret-host.example")

    async def no_docket() -> Any:
        raise LookupError("no docket")

    if failing == "docket":
        monkeypatch.setattr(wakes._timers, "_docket", no_docket)
    else:
        monkeypatch.setattr(Bus, "publish", down)
    joined = await join(service)
    await send(hub, "ops/x")
    await beat(service, joined)
    await leave(service, joined)
    (present,) = await members.present(DEFAULT_TENANT, [joined.member_key])
    assert not present
    record = await members.get(DEFAULT_TENANT, joined.member_key)
    assert record is not None and record.left
    if failing == "docket":
        assert await members.wake(DEFAULT_TENANT, joined.member_key) is None
        assert wakes_on(heard) == []


# --- Final review: timers and states around the wake ---


async def test_a_new_absence_has_a_stuck_timer_of_its_own(
    app, hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    """Attempts restart at 1 once a presence clears the wake, but the first absence's
    ``stuck:<key>:1`` is still queued: the new absence's timer replaces it."""
    joined = await join(service)
    key = joined.member_key
    name = stuck_key(DEFAULT_TENANT, key, 1)
    await leave(service, joined)
    await send(hub, "ops/x", text="first")
    assert name in docket.whens
    docket.whens[name] = datetime.now(UTC) + timedelta(seconds=10)
    again = await join(service)
    assert again.member_key == key
    await send(hub, "ops/x", text="second")
    await leave(service, again)
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None and (record.state, record.attempt) == ("pending", 1)
    since = datetime.fromisoformat(record.since)
    assert abs(docket.whens[name] - (since + timedelta(seconds=AFTER))) < timedelta(
        seconds=5
    )
    # The old timer's due time comes, and it ends nothing.
    assert wakes_on(heard, name="wake.stuck") == []


async def test_a_stuck_timer_that_fires_before_its_wake_is_due_rearms(
    app, hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    await leave(service, joined)
    key = joined.member_key
    await send(hub, "ops/x")
    name = stuck_key(DEFAULT_TENANT, key, 1)
    docket.whens[name] = datetime.now(UTC) - timedelta(seconds=1)
    await wakes.stuck(DEFAULT_TENANT, key, 1)
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None and record.state == "pending"
    assert wakes_on(heard, name="wake.stuck") == []
    since = datetime.fromisoformat(record.since)
    assert abs(docket.whens[name] - (since + timedelta(seconds=AFTER))) < timedelta(
        seconds=5
    )


async def test_the_stuck_timer_marks_a_claimed_box_stuck(
    app, hub, docket, wakes, service, members: MemberRecords, heard
) -> None:
    joined = await join(service)
    await leave(service, joined)
    key = joined.member_key
    await send(hub, "ops/x")
    await wakes.claim(DEFAULT_TENANT, key, WakeClaim(by="waker", attempt=1))
    await fire_stuck(app, docket, key)
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None and (record.state, record.by) == ("stuck", "waker")
    [event] = wakes_on(heard, name="wake.stuck")
    assert event["wake"]["state"] == "stuck" and event["wake"]["attempt"] == 1
    assert [e["attempt"] for e in wakes_on(heard)] == [1]


async def test_a_presence_ending_while_a_send_wakes_keeps_the_sends_ids(
    app, hub, docket, wakes, service, members: MemberRecords, heard, monkeypatch
) -> None:
    """A leave that read no wake record finds the send's at its write: it sends
    nothing and leaves the record's task and message ids as the send wrote them."""
    joined = await join(service)
    key = joined.member_key
    await send(hub, "ops/x", text="waiting")
    real = MemberRecords.wake
    raced: list[Any] = []

    async def racing(self: MemberRecords, tenant: str, k: str) -> Any:
        found = await real(self, tenant, k)
        if not raced:
            raced.append(None)
            raced[0] = await send(hub, "ops/x", text="racing")
        return found

    monkeypatch.setattr(MemberRecords, "wake", racing)
    await leave(service, joined)
    monkeypatch.undo()
    [sent] = raced
    [event] = wakes_on(heard)
    assert event["task_id"] == sent.task_id
    record = await members.wake(DEFAULT_TENANT, key)
    assert record is not None
    assert (record.task_id, record.message_id) == (
        sent.task_id,
        sent.messages[0].message_id,
    )
    assert record.waiting == 2


async def test_a_redrive_racing_mail_on_a_stuck_box_publishes_distinct_attempts(
    app, hub, docket, wakes, service, members: MemberRecords, heard, monkeypatch
) -> None:
    joined = await join(service)
    await leave(service, joined)
    key = joined.member_key
    await send(hub, "ops/x", text="one")
    await fire_stuck(app, docket, key)
    real = MemberRecords.wake
    raced: list[Any] = []

    async def racing(self: MemberRecords, tenant: str, k: str) -> Any:
        found = await real(self, tenant, k)
        if not raced:
            raced.append(True)
            await send(hub, "ops/x", text="two")  # redrives as attempt 2
        return found

    monkeypatch.setattr(MemberRecords, "wake", racing)
    await wakes.redrive(DEFAULT_TENANT, key)
    monkeypatch.undo()
    attempts = [e["attempt"] for e in wakes_on(heard)]
    assert attempts == [1, 2, 3]


async def test_no_docket_is_no_wake_and_no_warning_on_a_leave(
    hub, docket, wakes, service, members: MemberRecords, heard, monkeypatch, caplog
) -> None:
    from kubed.hotline.hub.wakes import WakeTimers

    async def no_docket(*args: Any, **kwargs: Any) -> None:
        raise NoScheduler("there is no scheduler here")

    joined = await join(service)
    await send(hub, "ops/x")
    monkeypatch.setattr(WakeTimers, "arm_stuck", no_docket)
    caplog.set_level(logging.WARNING)
    await leave(service, joined)
    assert caplog.records == []
    assert wakes_on(heard) == []
    assert await members.wake(DEFAULT_TENANT, joined.member_key) is None


async def test_a_wake_that_runs_out_of_attempts_logs_one_warning(
    hub, docket, wakes, service, members: MemberRecords, heard, monkeypatch, caplog
) -> None:
    from kubed.hotline.domain import WakeRecord

    joined = await join(service)
    key = joined.member_key
    await leave(service, joined)
    stale = WakeRecord(
        tenant=DEFAULT_TENANT,
        member_key=key,
        agent="ops/x",
        state="stuck",
        since="2026-01-01T00:00:00.000000Z",
        attempt=1,
        waiting=1,
    )

    async def behind(self: MemberRecords, tenant: str, k: str) -> Any:
        return stale

    monkeypatch.setattr(MemberRecords, "wake", behind)
    caplog.set_level(logging.WARNING)
    await send(hub, "ops/x", text="more")
    monkeypatch.undo()
    assert await members.wake(DEFAULT_TENANT, key) is None
    mine = [r for r in caplog.records if key in r.getMessage()]
    [record] = mine
    assert record.levelno == logging.WARNING
    assert "hi" not in record.getMessage().split(key)[1]
