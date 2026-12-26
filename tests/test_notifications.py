"""What a presence starts and ends (MAIL-7, MAIL-21, MCP-32): a join and a heartbeat
replace the ``lapse:`` timer, a leave cancels it, and a presence that ends, by a leave or
a lapse, acknowledges what ``a2a://inbox/_next`` gave. And the notifications of mail
that waits for an absent member (MAIL-36 to MAIL-38): repeats, pauses and resumes.

A send goes in through ``Hub.send``, the one entry both the MCP tool and the member
route call; ``FakeDocket`` holds the timers, and a webhook answers on
``httpx2.MockTransport``. The module's app has one notifier, covering ``web/*``: the
``ops/`` members of the presence tests are not covered.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
import httpx2
import pytest
from kubed.mcp.queue import Inbox

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Heartbeat,
    NoScheduler,
    NotificationSeries,
    Registration,
    SendRequest,
    TaskRecord,
    hash_token,
)
from kubed.hotline.domain.commands import RefuseRequest
from kubed.hotline.hub import (
    Hub,
    MemberRecords,
    Members,
    Notifications,
    NotificationTimers,
    TaskRecords,
)
from kubed.hotline.hub.mail import Mail, expire_key
from kubed.hotline.hub.member_records import box_name, next_reader
from kubed.hotline.hub.notifications import lapse_key
from kubed.hotline.hub.records import repeat_key
from tests.fakes import FakeDocket

pytestmark = pytest.mark.unit

LAPSE_MARGIN = 1  # seconds after the presence expires


HOOK_URL = "https://hooks.example.com/agent-mail?key=secret"
WEB_HOOK: dict[str, Any] = {"kind": "webhook", "addresses": "web/*", "url": HOOK_URL}


@pytest.fixture
def app(engine, request):
    """The app, with the notifiers its test gives (``indirect``), else ``WEB_HOOK``."""
    from kubed.hotline.main import create_app
    from tests.conftest import AGENTS, BACKENDS

    notifiers = getattr(request, "param", [WEB_HOOK])
    return create_app(
        {**engine, "backends": BACKENDS, "agents": AGENTS, "notifiers": notifiers}
    )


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


# --- Notifications (MAIL-36 to MAIL-38) ---

T = DEFAULT_TENANT
NOTIFICATION_ID = re.compile(r"ntf_[0-9a-f]{32}")
PAGER_URL = "https://pager.example.com/notify"
CI_URL = "https://ci.example.com/hooks/agent-mail"
# Three entries: the first and the third cover web/x (the third twice over), the
# second does not.
ENTRIES = [
    WEB_HOOK,
    {"kind": "webhook", "addresses": "ops/*", "url": PAGER_URL},
    {"kind": "webhook", "addresses": "web/x, web/*", "url": CI_URL},
]


class Hook:
    """The receiver behind every notifier URL: each request it got, and the statuses
    it answers a URL with, in order (``answers``), 204 once they run out. With
    ``hang`` it never answers in time."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.answers: dict[str, list[int]] = {}
        self.hang = False

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.hang:
            await anyio.sleep(5)
        statuses = self.answers.get(str(request.url), [])
        return httpx2.Response(statuses.pop(0) if statuses else 204)

    @property
    def sent(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


@pytest.fixture
async def hook(app) -> AsyncIterator[Hook]:
    """The network every notifier reaches: the shared client, on ``Hook``."""
    receiver = Hook()
    transport = httpx2.MockTransport(receiver)
    async with httpx2.AsyncClient(transport=transport, follow_redirects=False) as c:
        app.override(httpx2.AsyncClient, c)
        yield receiver


async def absent(service: Members, members: MemberRecords, name: str = "x") -> Any:
    """A member of ``web/``, which the notifier covers, whose presence lapsed."""
    joined = await join(service, name, namespace="web")
    await lapse(members, joined)
    return joined


async def mail_from(hub: Hub, sender: str, to: str = "web/x") -> TaskRecord:
    return await hub.send(T, sender, SendRequest(to=to, message="hi"), wait=0)


async def series_of(app: Any, joined: Any) -> NotificationSeries | None:
    return await (await app.resolve(TaskRecords)).series(T, joined.member_key)


async def first_repeat(app: Any, joined: Any) -> tuple[str, str]:
    """The series' id, and the key of its repeat 0."""
    series = await series_of(app, joined)
    assert series is not None
    nid = series.notification_id
    return nid, repeat_key(T, joined.member_key, nid, 0)


def nth(joined: Any, nid: str, n: int) -> str:
    return repeat_key(T, joined.member_key, nid, n)


def _ours(joined: Any, key: str) -> bool:
    return key.startswith(f"t:{T}:notify:{joined.member_key}:")


def repeats(docket: FakeDocket, joined: Any) -> list[str]:
    """The repeat timers scheduled for ``joined``'s box now."""
    return sorted(k for k in docket.timers if _ours(joined, k))


def queued(docket: FakeDocket, joined: Any) -> list[str]:
    """Every ``add`` of a repeat timer for ``joined``'s box, in order."""
    return [k for k, _ in docket.added if _ours(joined, k)]


def near(when: datetime, at: datetime, seconds: int) -> bool:
    return abs(when - (at + timedelta(seconds=seconds))) < timedelta(seconds=1)


def warnings(caplog: Any) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_mail_to_an_absent_covered_member_queues_repeat_0_and_sends_nothing_in_the_request(
    app, hub, docket, notifications, service, members, hook
) -> None:
    joined = await absent(service, members)
    hook.hang = True
    at = datetime.now(UTC)
    with anyio.fail_after(1):
        await mail_from(hub, "alice")
    _, first = await first_repeat(app, joined)
    assert repeats(docket, joined) == [first]
    assert near(docket.whens[first], at, 0)
    assert hook.requests == []


async def test_repeat_0_carries_mail_37s_payload(
    app, hub, docket, notifications, service, members, hook
) -> None:
    joined = await absent(service, members)
    task = await mail_from(hub, "default/alice")
    nid, first = await first_repeat(app, joined)
    await docket.fire(first)
    [request] = hook.requests
    assert (request.method, str(request.url)) == ("POST", HOOK_URL)
    assert hook.sent == [
        {
            "tenant": "default",
            "address": "web/x",
            "waiting": 1,
            "task_id": task.task_id,
            "from": {"name": "alice", "subject": None, "username": None},
            "notification_id": nid,
            "repeat": 0,
        }
    ]
    assert NOTIFICATION_ID.fullmatch(nid)


async def test_repeats_pause_30_60_120_240_then_300(
    app, hub, docket, notifications, service, members, hook
) -> None:
    joined = await absent(service, members)
    await mail_from(hub, "alice")
    nid, _ = await first_repeat(app, joined)
    for n, pause in enumerate([30, 60, 120, 240, 300, 300]):
        at = datetime.now(UTC)
        await docket.fire(nth(joined, nid, n))
        after = nth(joined, nid, n + 1)
        assert repeats(docket, joined) == [after]
        assert near(docket.whens[after], at, pause), n
    assert [(s["notification_id"], s["repeat"]) for s in hook.sent] == [
        (nid, n) for n in range(6)
    ]


async def test_a_failing_webhook_is_called_again_at_the_next_repeat(
    app, hub, docket, notifications, service, members, hook, caplog, debug_logging
) -> None:
    hook.answers[HOOK_URL] = [503]
    joined = await absent(service, members)
    await mail_from(hub, "alice")
    nid, first = await first_repeat(app, joined)
    # Logging as the server does at --log-level debug.
    debug_logging()
    caplog.set_level(logging.DEBUG)
    await docket.fire(first)
    [warned] = warnings(caplog)
    text = warned.getMessage()
    assert "notifiers[0]" in text and "web/x" in text and "NotifyFailed" in text
    assert warned.exc_info is None
    # The failure's own text ("answered 503") stays out of the warning, and the URL
    # and its token out of every record.
    assert "answered" not in text and "503" not in text
    for secret in ("hooks.example.com", "key=secret"):
        assert secret not in caplog.text
    await docket.fire(nth(joined, nid, 1))
    assert [s["repeat"] for s in hook.sent] == [0, 1]
    assert len(warnings(caplog)) == 1


@pytest.mark.parametrize("app", [ENTRIES], indirect=True, ids=["three entries"])
async def test_each_covering_entry_is_called_once_per_repeat_and_one_failing_spares_the_others(
    app, hub, docket, notifications, service, members, hook, caplog
) -> None:
    hook.answers[HOOK_URL] = [503, 503]
    joined = await absent(service, members)
    await mail_from(hub, "alice")
    nid, first = await first_repeat(app, joined)
    caplog.set_level(logging.WARNING)
    await docket.fire(first)
    assert sorted(str(r.url) for r in hook.requests) == sorted([HOOK_URL, CI_URL])
    await docket.fire(nth(joined, nid, 1))
    assert sorted(str(r.url) for r in hook.requests) == sorted([HOOK_URL, CI_URL] * 2)
    assert [s["repeat"] for s in hook.sent] == [0, 0, 1, 1]
    texts = [r.getMessage() for r in warnings(caplog)]
    assert len(texts) == 2
    assert all("notifiers[0]" in t and "NotifyFailed" in t for t in texts)


async def test_a_second_message_joins_and_raises_waiting_without_a_new_repeat_0(
    app, hub, docket, notifications, service, members, hook
) -> None:
    joined = await absent(service, members)
    oldest = await mail_from(hub, "alice")
    at = datetime.now(UTC)
    await mail_from(hub, "ops/bob")
    _, first = await first_repeat(app, joined)
    # One scheduled repeat 0: the second join's queue under the same key keeps it.
    assert repeats(docket, joined) == [first]
    assert set(queued(docket, joined)) == {first}
    assert docket.whens[first] < at
    await docket.fire(first)
    [sent] = hook.sent
    assert (sent["waiting"], sent["task_id"], sent["from"]["name"]) == (
        2,
        oldest.task_id,
        "alice",
    )


@pytest.mark.usefixtures("racy")
@pytest.mark.parametrize("round_", range(6))
async def test_ten_sends_at_once_queue_one_repeat_0(
    app, hub, docket, notifications, service, members, hook, round_
) -> None:
    joined = await absent(service, members)
    await asyncio.gather(*(mail_from(hub, f"sender-{i}") for i in range(10)))
    _, first = await first_repeat(app, joined)
    # One series, one scheduled repeat 0: every join queues under its one key.
    assert repeats(docket, joined) == [first]
    assert set(queued(docket, joined)) == {first}
    series = await series_of(app, joined)
    assert series is not None and len(series.waiting) == 10


async def test_a_lost_repeat_0_is_queued_again_by_the_next_message(
    app, hub, docket, notifications, service, members, hook, monkeypatch, caplog
) -> None:
    """Docket fails the starting join's queue once: the send still goes, and the
    next message to the absent box queues the series' current repeat, now."""
    joined = await absent(service, members)
    real = docket.add
    failed: list[str] = []

    def add(function: Any, when: Any = None, *, key: str) -> Any:
        if _ours(joined, key) and not failed:
            failed.append(key)

            async def broken(*args: Any) -> None:
                raise RuntimeError("redis.example.com")

            return broken
        return real(function, when, key=key)

    monkeypatch.setattr(docket, "add", add)
    caplog.set_level(logging.WARNING)
    oldest = await mail_from(hub, "alice")
    nid, first = await first_repeat(app, joined)
    assert failed == [first] and repeats(docket, joined) == []
    [warned] = warnings(caplog)
    assert "RuntimeError" in warned.getMessage()
    assert "redis.example.com" not in caplog.text
    at = datetime.now(UTC)
    await mail_from(hub, "ops/bob")
    assert repeats(docket, joined) == [first]
    assert near(docket.whens[first], at, 0)
    await docket.fire(first)
    assert [
        (s["notification_id"], s["repeat"], s["waiting"], s["task_id"])
        for s in hook.sent
    ] == [(nid, 0, 2, oldest.task_id)]


async def taken(app: Any, hub: Hub, docket: FakeDocket, joined: Any, task: Any) -> None:
    mail = await app.resolve(Mail)
    [given] = await mail.take(T, joined.member_key, joined.member_token, count=1)
    assert given["task_id"] == task.task_id


async def refused(
    app: Any, hub: Hub, docket: FakeDocket, joined: Any, task: Any
) -> None:
    await hub.refuse(T, RefuseRequest(task_id=task.task_id, reason="not for me"))


async def expired(
    app: Any, hub: Hub, docket: FakeDocket, joined: Any, task: Any
) -> None:
    docket.provided["mail"] = await app.resolve(Mail)
    await docket.fire(expire_key(T, task.task_id))


@pytest.mark.parametrize("stop", [taken, refused, expired], ids=lambda f: f.__name__)
async def test_a_taken_refused_or_expired_message_stops_the_series(
    app, hub, docket, notifications, service, members, hook, stop
) -> None:
    joined = await absent(service, members)
    task = await mail_from(hub, "alice")
    nid, first = await first_repeat(app, joined)
    await docket.fire(first)
    await stop(app, hub, docket, joined, task)
    # A take proves the member, which renews its presence: absent again, so only
    # the empty box stops the series.
    await lapse(members, joined)
    await docket.fire(nth(joined, nid, 1))
    assert [s["repeat"] for s in hook.sent] == [0]
    assert repeats(docket, joined) == []
    assert await series_of(app, joined) is None


async def test_a_series_left_listing_only_taken_tasks_sends_and_arms_nothing(
    app, hub, docket, notifications, service, members, hook, store, monkeypatch
) -> None:
    """The store failed the take's leave, so the series still lists the task: the
    repeat reads the task, finds nothing waiting, and stops the chain."""
    joined = await absent(service, members)
    task = await mail_from(hub, "alice")
    _, first = await first_repeat(app, joined)
    real = store.update

    async def update(key: str, *args: Any, **kwargs: Any) -> Any:
        if ":notify:" in key:
            raise RuntimeError("redis.example.com")
        return await real(key, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(store, "update", update)
        await taken(app, hub, docket, joined, task)
    await lapse(members, joined)
    series = await series_of(app, joined)
    assert series is not None and series.waiting == [task.task_id]
    await docket.fire(first)
    assert hook.requests == []
    assert repeats(docket, joined) == []


async def test_a_repeat_while_the_member_is_present_sends_and_arms_nothing(
    app, hub, docket, notifications, service, members, hook
) -> None:
    joined = await absent(service, members)
    await mail_from(hub, "alice")
    _, first = await first_repeat(app, joined)
    await beat(service, joined)
    await docket.fire(first)
    assert hook.requests == []
    assert repeats(docket, joined) == []
    series = await series_of(app, joined)
    assert series is not None and series.repeat == 0


@pytest.mark.parametrize("how", ENDINGS)
async def test_a_leave_or_a_lapse_with_mail_waiting_resumes_the_same_series_at_once(
    app, hub, docket, notifications, service, members, hook, how
) -> None:
    joined = await absent(service, members)
    await mail_from(hub, "alice")
    nid, first = await first_repeat(app, joined)
    await docket.fire(first)
    second = nth(joined, nid, 1)
    await beat(service, joined)
    await docket.fire(second)  # while present: nothing
    assert len(hook.sent) == 1 and repeats(docket, joined) == []
    at = datetime.now(UTC)
    if how == "leave":
        await leave(service, joined)
    else:
        await lapse(members, joined)
        await docket.fire(lapse_key(T, joined.member_key))
    assert repeats(docket, joined) == [second]
    assert near(docket.whens[second], at, 0)
    await docket.fire(second)
    assert [(s["notification_id"], s["repeat"]) for s in hook.sent] == [
        (nid, 0),
        (nid, 1),
    ]


async def test_a_member_present_at_landing_that_leaves_sends_repeat_0_at_the_leave(
    app, hub, docket, notifications, service, members, hook
) -> None:
    joined = await join(service, "x", namespace="web")
    task = await mail_from(hub, "alice")
    assert queued(docket, joined) == [] and repeats(docket, joined) == []
    nid, first = await first_repeat(app, joined)
    at = datetime.now(UTC)
    await leave(service, joined)
    assert repeats(docket, joined) == [first]
    assert near(docket.whens[first], at, 0)
    await docket.fire(first)
    assert [(s["notification_id"], s["repeat"], s["task_id"]) for s in hook.sent] == [
        (nid, 0, task.task_id)
    ]


async def test_a_stale_timer_of_an_earlier_series_sends_nothing(
    app, hub, docket, notifications, service, members, hook
) -> None:
    joined = await absent(service, members)
    first_task = await mail_from(hub, "alice")
    old, first = await first_repeat(app, joined)
    await docket.fire(first)
    stale = nth(joined, old, 1)
    await taken(app, hub, docket, joined, first_task)  # nothing waits: it ends
    await lapse(members, joined)
    second_task = await mail_from(hub, "ops/bob")
    new, again = await first_repeat(app, joined)
    assert new != old
    await docket.fire(stale)
    assert len(hook.sent) == 1
    assert repeats(docket, joined) == [again]
    series = await series_of(app, joined)
    assert series is not None and series.repeat == 0
    await docket.fire(again)
    assert [(s["notification_id"], s["repeat"], s["task_id"]) for s in hook.sent] == [
        (old, 0, first_task.task_id),
        (new, 0, second_task.task_id),
    ]


async def test_a_redelivered_timer_sends_nothing_twice(
    app, hub, docket, notifications, service, members, hook
) -> None:
    joined = await absent(service, members)
    await mail_from(hub, "alice")
    nid, first = await first_repeat(app, joined)
    timer = docket.timers[first]
    await docket.fire(first)
    docket.timers[first] = timer  # Docket runs it again
    await docket.fire(first)
    assert [s["repeat"] for s in hook.sent] == [0]
    assert queued(docket, joined) == [first, nth(joined, nid, 1)]


async def test_a_crash_between_arming_and_advancing_loses_one_repeat_not_the_series(
    app, hub, docket, notifications, service, members, hook, monkeypatch, caplog
) -> None:
    """``advance`` raises once (the brief's one patch of Hotline's own code): repeat
    0 has armed repeat 1 and sends nothing; repeat 1 goes out."""
    from tests.test_inbox import failing_once

    monkeypatch.setattr(
        TaskRecords,
        "advance",
        failing_once(TaskRecords.advance, RuntimeError("redis.example.com")),
    )
    joined = await absent(service, members)
    await mail_from(hub, "alice")
    nid, first = await first_repeat(app, joined)
    caplog.set_level(logging.WARNING)
    await docket.fire(first)
    assert hook.requests == []
    assert repeats(docket, joined) == [nth(joined, nid, 1)]
    [warned] = warnings(caplog)
    assert "RuntimeError" in warned.getMessage()
    assert "redis.example.com" not in caplog.text
    await docket.fire(nth(joined, nid, 1))
    assert [(s["notification_id"], s["repeat"]) for s in hook.sent] == [(nid, 1)]
    assert repeats(docket, joined) == [nth(joined, nid, 2)]


async def test_an_uncovered_name_and_a_notice_start_no_series(
    app, hub, docket, notifications, service, members, hook, scripted, inbox
) -> None:
    from tests.test_notices import said

    uncovered = await join(service)  # ops/x
    await lapse(members, uncovered)
    await send(hub, "ops/x")
    assert await inbox.size(box_name(T, uncovered.member_key)) == 1
    assert await series_of(app, uncovered) is None
    assert queued(docket, uncovered) == []

    # A covered, absent member is told its task's outcome by mail (MAIL-22).
    sender = await absent(service, members, "s")
    scripted.results = [said("done")]
    sent = await hub.send(
        T, "web/s", SendRequest(to="assistant", message="hi"), wait=0, bound=True
    )
    await hub.run_turn(T, sent.task_id, 1, runner="r")
    assert await inbox.size(box_name(T, sender.member_key)) == 1
    assert await series_of(app, sender) is None
    assert queued(docket, sender) == []
    assert hook.requests == []


def test_no_docket_means_no_notification_and_no_error(
    app, docket, caplog, capsys
) -> None:
    """``hotline member`` on the store has no Docket. A member present when mail
    landed leaves: the resume has no timer to queue, and says so at DEBUG only."""
    from kubed.mcp.tasks import Docket

    from tests.member_seams import Loop, Setup

    requests: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(204)

    async def prepare() -> Any:
        app.override(Docket, docket)
        transport = httpx2.MockTransport(answer)
        app.override(httpx2.AsyncClient, httpx2.AsyncClient(transport=transport))
        joined = await join(await app.resolve(Members), "x", namespace="web")
        await mail_from(await app.resolve(Hub), "alice")

        async def gone() -> Any:
            raise LookupError("Docket")

        (await app.resolve(NotificationTimers))._docket = gone
        return joined

    loop = Loop()
    try:
        joined = loop.call(prepare())
        env = {
            "HOTLINE_MEMBER_KEY": joined.member_key,
            "HOTLINE_MEMBER_TOKEN": joined.member_token,
        }
        capsys.readouterr()
        caplog.set_level(logging.DEBUG)
        assert Setup(app, "store", loop).cli(["leave"], env) == 0
        assert capsys.readouterr().err == ""
        assert warnings(caplog) == []
        series = loop.call(series_of(app, joined))
        assert series is not None and len(series.waiting) == 1
        assert repeats(docket, joined) == [] and queued(docket, joined) == []
        assert requests == []
    finally:
        loop.close()
