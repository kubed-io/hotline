"""The notifications of mail that waits in an inbox nobody reads (MAIL-36 to MAIL-38):
repeats, pauses while the inbox is live, and resumes at the lapse of its liveness
(MAIL-30), which every inbox read moves.

A send goes in through ``Hub.send``, the one entry both the MCP tool and A2A call; ``FakeDocket`` holds the timers, and a webhook answers on
``httpx2.MockTransport``. The module's app has two webhooks: one covering ``web/*``
and one ``jobs/*``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any

import anyio
import httpx2
import pytest
from kubed.mcp.queue import Inbox

from kubed.hotline.domain import (
    DEFAULT_TENANT,
    NotificationSeries,
    Person,
    SendRequest,
    TaskRecord,
)
from kubed.hotline.domain.commands import RefuseRequest
from kubed.hotline.hub import (
    Hub,
    Inboxes,
    Notifications,
    NotificationTimers,
    TaskRecords,
)
from kubed.hotline.hub import inboxes as inboxes_module
from kubed.hotline.hub import records as records_module
from kubed.hotline.hub.mail import Mail, expire_key
from kubed.hotline.hub.records import box_name, live_key, repeat_key
from kubed.hotline.main import create_app
from tests.conftest import AGENTS, BACKENDS
from tests.fakes import FakeDocket, until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving

pytestmark = pytest.mark.unit


HOOK_URL = "https://hooks.example.com/agent-mail?key=secret"
WEB_HOOK: dict[str, Any] = {"kind": "webhook", "addresses": "web/*", "url": HOOK_URL}
JOBS_URL = "https://hooks.example.com/jobs"
JOBS_HOOK: dict[str, Any] = {"kind": "webhook", "addresses": "jobs/*", "url": JOBS_URL}


@pytest.fixture
def app(engine, request):
    """The app, with the notifiers its test gives (``indirect``), else ``WEB_HOOK`` and
    ``JOBS_HOOK``."""
    notifiers = getattr(request, "param", [WEB_HOOK, JOBS_HOOK])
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
async def inboxes(app) -> Inboxes:
    return await app.resolve(Inboxes)


@pytest.fixture
async def inbox(app) -> Inbox:
    return await app.resolve(Inbox)


async def send(hub: Hub, to: str, tenant: str = DEFAULT_TENANT, text: str = "hi"):
    return await hub.send(tenant, "alice", SendRequest(to=to, message=text), wait=0)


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


# The covered name every test below mails, unused until then (MAIL-41).
WEB = "web/x"


async def mail_from(hub: Hub, sender: str, to: str = WEB) -> TaskRecord:
    return await hub.send(T, sender, SendRequest(to=to, message="hi"), wait=0)


async def series_of(app: Any, inbox: str = WEB) -> NotificationSeries | None:
    return await (await app.resolve(TaskRecords)).series(T, inbox)


async def first_repeat(app: Any, inbox: str = WEB) -> tuple[str, str]:
    """The series' id, and the key of its repeat 0."""
    series = await series_of(app, inbox)
    assert series is not None
    nid = series.notification_id
    return nid, repeat_key(T, inbox, nid, 0)


def nth(nid: str, n: int, inbox: str = WEB) -> str:
    return repeat_key(T, inbox, nid, n)


def _ours(key: str, inbox: str = WEB) -> bool:
    return key.startswith(f"t:{T}:notify:{inbox}:")


def repeats(docket: FakeDocket, inbox: str = WEB) -> list[str]:
    """The repeat timers scheduled for ``inbox`` now."""
    return sorted(k for k in docket.timers if _ours(k, inbox))


def queued(docket: FakeDocket, inbox: str = WEB) -> list[str]:
    """Every ``add`` of a repeat timer for ``inbox``, in order."""
    return [k for k, _ in docket.added if _ours(k, inbox)]


def near(when: datetime, at: datetime, seconds: int) -> bool:
    return abs(when - (at + timedelta(seconds=seconds))) < timedelta(seconds=1)


def warnings(caplog: Any) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def past_live(monkeypatch: Any) -> None:
    """The clock is past every read's liveness (MAIL-30's 90 seconds)."""
    after = records_module.clock() + timedelta(seconds=91)
    monkeypatch.setattr(records_module, "clock", lambda: after)


async def test_mail_to_a_covered_name_queues_repeat_0_and_sends_nothing_in_the_request(
    app, hub, docket, notifications, hook
) -> None:
    hook.hang = True
    at = datetime.now(UTC)
    with anyio.fail_after(1):
        await mail_from(hub, "alice")
    _, first = await first_repeat(app)
    assert repeats(docket) == [first]
    assert near(docket.whens[first], at, 0)
    assert hook.requests == []


async def test_repeat_0_carries_mail_37s_payload(
    app, hub, docket, notifications, hook
) -> None:
    task = await mail_from(hub, "default/alice")
    nid, first = await first_repeat(app)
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


async def test_repeat_0_carries_the_senders_sign_in(
    app, hub, docket, notifications, hook
) -> None:
    """MAIL-37: ``from`` names the oldest waiting message's signed-in sender."""
    dana = Person(subject="u-1", username="dana")
    await hub.send(
        T, "default/alice", SendRequest(to=WEB, message="hi"), wait=0, sender=dana
    )
    _, first = await first_repeat(app)
    await docket.fire(first)
    [sent] = hook.sent
    assert sent["from"] == {"name": "alice", "subject": "u-1", "username": "dana"}


async def test_repeats_pause_30_60_120_240_then_300(
    app, hub, docket, notifications, hook
) -> None:
    await mail_from(hub, "alice")
    nid, _ = await first_repeat(app)
    for n, pause in enumerate([30, 60, 120, 240, 300, 300]):
        at = datetime.now(UTC)
        await docket.fire(nth(nid, n))
        after = nth(nid, n + 1)
        assert repeats(docket) == [after]
        assert near(docket.whens[after], at, pause), n
    assert [(s["notification_id"], s["repeat"]) for s in hook.sent] == [
        (nid, n) for n in range(6)
    ]


async def test_a_failing_webhook_is_called_again_at_the_next_repeat(
    app, hub, docket, notifications, hook, caplog, debug_logging
) -> None:
    hook.answers[HOOK_URL] = [503]
    await mail_from(hub, "alice")
    nid, first = await first_repeat(app)
    # Logging as the server does at --log-level debug.
    debug_logging()
    caplog.set_level(logging.DEBUG)
    await docket.fire(first)
    [warned] = warnings(caplog)
    text = warned.getMessage()
    assert text == f"notifiers[0]: notification {nid} wasn't sent (NotifyFailed)"
    assert warned.exc_info is None
    # The failure's own text ("answered 503") stays out of the warning, and the URL
    # and its token out of every record.
    assert "answered" not in text and "503" not in text
    for secret in ("hooks.example.com", "key=secret"):
        assert secret not in caplog.text
    await docket.fire(nth(nid, 1))
    assert [s["repeat"] for s in hook.sent] == [0, 1]
    assert len(warnings(caplog)) == 1


@pytest.mark.parametrize("app", [ENTRIES], indirect=True, ids=["three entries"])
async def test_each_covering_entry_is_called_once_per_repeat_and_one_failing_spares_the_others(
    app, hub, docket, notifications, hook, caplog
) -> None:
    hook.answers[HOOK_URL] = [503, 503]
    await mail_from(hub, "alice")
    nid, first = await first_repeat(app)
    caplog.set_level(logging.WARNING)
    await docket.fire(first)
    assert sorted(str(r.url) for r in hook.requests) == sorted([HOOK_URL, CI_URL])
    await docket.fire(nth(nid, 1))
    assert sorted(str(r.url) for r in hook.requests) == sorted([HOOK_URL, CI_URL] * 2)
    assert [s["repeat"] for s in hook.sent] == [0, 0, 1, 1]
    texts = [r.getMessage() for r in warnings(caplog)]
    assert len(texts) == 2
    assert all("notifiers[0]" in t and "NotifyFailed" in t for t in texts)


async def test_a_second_message_joins_and_raises_waiting_without_a_new_repeat_0(
    app, hub, docket, notifications, hook
) -> None:
    oldest = await mail_from(hub, "alice")
    at = datetime.now(UTC)
    await mail_from(hub, "ops/bob")
    _, first = await first_repeat(app)
    # One scheduled repeat 0: the second join's queue under the same key keeps it.
    assert repeats(docket) == [first]
    assert set(queued(docket)) == {first}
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
    app, hub, docket, notifications, hook, round_
) -> None:
    await asyncio.gather(*(mail_from(hub, f"sender-{i}") for i in range(10)))
    _, first = await first_repeat(app)
    # One series, one scheduled repeat 0: every join queues under its one key.
    assert repeats(docket) == [first]
    assert set(queued(docket)) == {first}
    series = await series_of(app)
    assert series is not None and len(series.waiting) == 10


async def test_a_lost_repeat_0_is_queued_again_by_the_next_message(
    app, hub, docket, notifications, hook, monkeypatch, caplog
) -> None:
    """Docket fails the starting join's queue once: the send still goes, and the
    next message to the box queues the series' current repeat, now."""
    real = docket.add
    failed: list[str] = []

    def add(function: Any, when: Any = None, *, key: str) -> Any:
        if _ours(key) and not failed:
            failed.append(key)

            async def broken(*args: Any) -> None:
                raise RuntimeError("redis.example.com")

            return broken
        return real(function, when, key=key)

    monkeypatch.setattr(docket, "add", add)
    caplog.set_level(logging.WARNING)
    oldest = await mail_from(hub, "alice")
    nid, first = await first_repeat(app)
    assert failed == [first] and repeats(docket) == []
    [warned] = warnings(caplog)
    assert "RuntimeError" in warned.getMessage()
    assert "redis.example.com" not in caplog.text
    at = datetime.now(UTC)
    await mail_from(hub, "ops/bob")
    assert repeats(docket) == [first]
    assert near(docket.whens[first], at, 0)
    await docket.fire(first)
    assert [
        (s["notification_id"], s["repeat"], s["waiting"], s["task_id"])
        for s in hook.sent
    ] == [(nid, 0, 2, oldest.task_id)]


async def taken(app: Any, hub: Hub, docket: FakeDocket, task: Any) -> None:
    given, _ = await (await app.resolve(Mail)).next(T, WEB)
    assert given is not None and given.task_id == task.task_id


async def refused(app: Any, hub: Hub, docket: FakeDocket, task: Any) -> None:
    await hub.refuse(
        T,
        RefuseRequest(task_id=task.task_id, reason="not for me"),
        subject="",
        sender=None,
    )


async def expired(app: Any, hub: Hub, docket: FakeDocket, task: Any) -> None:
    docket.provided["mail"] = await app.resolve(Mail)
    await docket.fire(expire_key(T, task.task_id))


@pytest.mark.parametrize("stop", [taken, refused, expired], ids=lambda f: f.__name__)
async def test_a_taken_refused_or_expired_message_stops_the_series(
    app, hub, docket, notifications, hook, stop
) -> None:
    task = await mail_from(hub, "alice")
    nid, first = await first_repeat(app)
    await docket.fire(first)
    await stop(app, hub, docket, task)
    await docket.fire(nth(nid, 1))
    assert [s["repeat"] for s in hook.sent] == [0]
    assert repeats(docket) == []
    assert await series_of(app) is None


async def test_a_series_left_listing_only_taken_tasks_sends_and_arms_nothing(
    app, hub, docket, notifications, hook, store, monkeypatch
) -> None:
    """The store failed the take's leave, so the series still lists the task: the
    repeat reads the task, finds nothing waiting, and stops the chain."""
    task = await mail_from(hub, "alice")
    _, first = await first_repeat(app)
    real = store.update

    async def update(key: str, *args: Any, **kwargs: Any) -> Any:
        if ":notify:" in key:
            raise RuntimeError("redis.example.com")
        return await real(key, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(store, "update", update)
        await taken(app, hub, docket, task)
    past_live(monkeypatch)
    series = await series_of(app)
    assert series is not None and series.waiting == [task.task_id]
    await docket.fire(first)
    assert hook.requests == []
    assert repeats(docket) == []


async def test_a_repeat_while_the_inbox_is_live_sends_and_arms_nothing(
    app, hub, docket, notifications, hook
) -> None:
    await mail_from(hub, "alice")
    _, first = await first_repeat(app)
    await (await app.resolve(Inboxes)).read(T, WEB)
    await docket.fire(first)
    assert hook.requests == []
    assert repeats(docket) == []
    series = await series_of(app)
    assert series is not None and series.repeat == 0


async def test_a_stale_timer_of_an_earlier_series_sends_nothing(
    app, hub, docket, notifications, hook, monkeypatch
) -> None:
    first_task = await mail_from(hub, "alice")
    old, first = await first_repeat(app)
    await docket.fire(first)
    stale = nth(old, 1)
    await taken(app, hub, docket, first_task)  # nothing waits: it ends
    past_live(monkeypatch)
    second_task = await mail_from(hub, "ops/bob")
    new, again = await first_repeat(app)
    assert new != old
    await docket.fire(stale)
    assert len(hook.sent) == 1
    assert repeats(docket) == [again]
    series = await series_of(app)
    assert series is not None and series.repeat == 0
    await docket.fire(again)
    assert [(s["notification_id"], s["repeat"], s["task_id"]) for s in hook.sent] == [
        (old, 0, first_task.task_id),
        (new, 0, second_task.task_id),
    ]


async def test_a_redelivered_timer_sends_nothing_twice(
    app, hub, docket, notifications, hook
) -> None:
    await mail_from(hub, "alice")
    nid, first = await first_repeat(app)
    timer = docket.timers[first]
    await docket.fire(first)
    docket.timers[first] = timer  # Docket runs it again
    await docket.fire(first)
    assert [s["repeat"] for s in hook.sent] == [0]
    assert queued(docket) == [first, nth(nid, 1)]


async def test_a_crash_between_arming_and_advancing_loses_one_repeat_not_the_series(
    app, hub, docket, notifications, hook, monkeypatch, caplog
) -> None:
    """``advance`` raises once (the brief's one patch of Hotline's own code): repeat
    0 has armed repeat 1 and sends nothing; repeat 1 goes out."""
    from tests.fakes import failing_once

    monkeypatch.setattr(
        TaskRecords,
        "advance",
        failing_once(TaskRecords.advance, RuntimeError("redis.example.com")),
    )
    await mail_from(hub, "alice")
    nid, first = await first_repeat(app)
    caplog.set_level(logging.WARNING)
    await docket.fire(first)
    assert hook.requests == []
    assert repeats(docket) == [nth(nid, 1)]
    [warned] = warnings(caplog)
    assert "RuntimeError" in warned.getMessage()
    assert "redis.example.com" not in caplog.text
    await docket.fire(nth(nid, 1))
    assert [(s["notification_id"], s["repeat"]) for s in hook.sent] == [(nid, 1)]
    assert repeats(docket) == [nth(nid, 2)]


async def test_an_uncovered_name_starts_no_series(
    app, hub, docket, inboxes, inbox
) -> None:
    await inboxes.touch(T, "ops/x")
    await send(hub, "ops/x")
    assert await inbox.size(box_name(T, "ops/x")) == 1
    assert await series_of(app, "ops/x") is None
    assert queued(docket, "ops/x") == []


async def test_no_docket_means_no_notification_and_no_error(
    app, docket, caplog, capsys, monkeypatch
) -> None:
    """Outside a serving app there is no Docket. Mail lands, its inbox is read, and
    the read's liveness lapses: neither the landing, the read nor the resume has a
    timer to queue, and each says so at DEBUG only."""
    from kubed.mcp.tasks import Docket

    requests: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(204)

    app.override(Docket, docket)
    transport = httpx2.MockTransport(answer)
    app.override(httpx2.AsyncClient, httpx2.AsyncClient(transport=transport))

    async def gone() -> Any:
        raise LookupError("Docket")

    (await app.resolve(NotificationTimers))._docket = gone
    capsys.readouterr()
    caplog.set_level(logging.DEBUG)
    await mail_from(await app.resolve(Hub), "alice")
    await (await app.resolve(Inboxes)).read(T, WEB)
    past_live(monkeypatch)
    await (await app.resolve(Notifications)).lapsed(T, WEB)
    assert capsys.readouterr().err == ""
    assert warnings(caplog) == []
    series = await series_of(app)
    assert series is not None and len(series.waiting) == 1
    assert repeats(docket) == [] and queued(docket) == []
    assert requests == []


# --- Liveness pauses and resumes a series (MAIL-30, MAIL-36) ---

JOBS = "jobs/x"
LAPSE = "t:default:lapse:jobs/x"


async def test_a_live_inbox_pauses_its_series(
    app, hub, docket, notifications, inboxes, hook
) -> None:
    await inboxes.read(T, JOBS)
    task = await mail_from(hub, "alice", to=JOBS)
    series = await series_of(app, JOBS)
    assert series is not None and series.waiting == [task.task_id]
    assert queued(docket, JOBS) == []
    assert repeats(docket, JOBS) == []
    assert LAPSE in docket.timers
    assert hook.requests == []


async def test_the_lapse_resumes_the_series(
    app, hub, docket, notifications, inboxes, store, hook
) -> None:
    await inboxes.read(T, JOBS)
    task = await mail_from(hub, "alice", to=JOBS)
    nid, first = await first_repeat(app, JOBS)
    await store.delete(live_key(T, JOBS))
    at = datetime.now(UTC)
    await docket.fire(LAPSE)
    assert repeats(docket, JOBS) == [first]
    assert near(docket.whens[first], at, 0)
    await docket.fire(first)
    assert [(s["notification_id"], s["repeat"], s["task_id"]) for s in hook.sent] == [
        (nid, 0, task.task_id)
    ]


NOON = datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)


def at(monkeypatch: Any, when: datetime) -> None:
    monkeypatch.setattr(records_module, "clock", lambda: when)


async def test_a_lapse_while_the_inbox_is_live_re_arms_itself(
    app, hub, docket, notifications, inboxes, hook, monkeypatch
) -> None:
    at(monkeypatch, NOON)
    await inboxes.read(T, JOBS)
    await mail_from(hub, "alice", to=JOBS)
    await docket.fire(LAPSE)
    assert docket.whens[LAPSE] == datetime(2026, 12, 26, 12, 1, 31, tzinfo=UTC)
    assert repeats(docket, JOBS) == []
    assert hook.requests == []


async def test_a_lapse_armed_out_of_order_still_resumes_the_series(
    app, hub, docket, notifications, inboxes, hook, monkeypatch
) -> None:
    """Read B kept the later expiry (12:01:40) and armed its lapse, then read A's
    replace (12:01:30) landed last: the lapse that fires while B holds the inbox
    live re-arms at B's expiry, and that one resumes the series."""
    at(monkeypatch, datetime(2026, 12, 26, 12, 0, 10, tzinfo=UTC))
    await inboxes.read(T, JOBS)
    await notifications.seen(T, JOBS, datetime(2026, 12, 26, 12, 1, 30, tzinfo=UTC))
    task = await mail_from(hub, "alice", to=JOBS)
    nid, first = await first_repeat(app, JOBS)
    assert docket.whens[LAPSE] == datetime(2026, 12, 26, 12, 1, 31, tzinfo=UTC)
    at(monkeypatch, datetime(2026, 12, 26, 12, 1, 31, tzinfo=UTC))
    await docket.fire(LAPSE)
    assert docket.whens[LAPSE] == datetime(2026, 12, 26, 12, 1, 41, tzinfo=UTC)
    assert repeats(docket, JOBS) == []
    at(monkeypatch, datetime(2026, 12, 26, 12, 1, 41, tzinfo=UTC))
    await docket.fire(LAPSE)
    assert repeats(docket, JOBS) == [first]
    await docket.fire(first)
    assert [(s["notification_id"], s["repeat"], s["task_id"]) for s in hook.sent] == [
        (nid, 0, task.task_id)
    ]


async def test_a_read_of_an_uncovered_name_arms_no_lapse(
    hub, docket, notifications, inboxes
) -> None:
    await inboxes.read(T, "ops/x")
    assert await inboxes.live(T, ["ops/x"]) == [True]
    assert docket.replaced == []


async def test_a_read_moves_the_lapse(
    hub, docket, notifications, inboxes, monkeypatch
) -> None:
    first = datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(records_module, "clock", lambda: first)
    await inboxes.read(T, JOBS)
    assert docket.whens[LAPSE] == datetime(2026, 12, 26, 12, 1, 31, tzinfo=UTC)
    later = datetime(2026, 12, 26, 12, 0, 10, tzinfo=UTC)
    monkeypatch.setattr(records_module, "clock", lambda: later)
    await inboxes.read(T, JOBS)
    assert docket.replaced == [(LAPSE, ("default", "jobs/x"))] * 2
    assert docket.whens[LAPSE] == datetime(2026, 12, 26, 12, 1, 41, tzinfo=UTC)


async def test_a_send_never_makes_a_name_live(
    app, hub, docket, notifications, inboxes, hook
) -> None:
    await mail_from(hub, "alice", to=JOBS)
    nid, first = await first_repeat(app, JOBS)
    await hub.send(T, JOBS, SendRequest(to="assistant", message="hi"), wait=0)
    assert await inboxes.live(T, [JOBS]) == [False]
    assert LAPSE not in docket.timers
    await docket.fire(first)
    assert [(s["notification_id"], s["repeat"]) for s in hook.sent] == [(nid, 0)]
    assert repeats(docket, JOBS) == [nth(nid, 1, JOBS)]


async def test_a_read_survives_a_failing_lapse_timer(
    hub, docket, notifications, inboxes, monkeypatch, caplog
) -> None:
    def replace(function: Any, when: Any, key: str) -> Any:
        async def broken(*args: Any) -> None:
            raise RuntimeError("redis.example.com")

        return broken

    monkeypatch.setattr(docket, "replace", replace)
    caplog.set_level(logging.WARNING)
    await inboxes.read(T, JOBS)
    assert await inboxes.live(T, [JOBS]) == [True]
    [warned] = warnings(caplog)
    assert "RuntimeError" in warned.getMessage()
    assert "redis.example.com" not in caplog.text


WEBHOOK_TO_MOCK = {
    "kind": "webhook",
    "addresses": "jobs/*",
    "url": "https://hooks.example.com/notify",
}


async def test_liveness_pauses_and_resumes_end_to_end(engine, monkeypatch) -> None:
    """The real composition and its Docket worker, the webhook reaching the mock app.
    Repeat 1 is due 30 s after repeat 0 (MAIL-36), so only the lapse brings it within
    the test's bound."""
    # The one real-time contract here: the read's liveness lasts LIVE_FOR, and the
    # lapse fires LAPSE_MARGIN (1 s) after it, on Docket's own clock.
    monkeypatch.setattr(inboxes_module, "LIVE_FOR", 0.5)
    app = create_app({**config(engine), "notifiers": [WEBHOOK_TO_MOCK]})
    mock = OpenAIMock()

    def notified() -> list[Any]:
        return [s.json for s in mock.requests if s.path == "/notify"]

    async with (
        serving(app, mock) as served,
        served.mcp(mode="legacy") as sender,
        served.mcp({"Hotline-Agent": JOBS}, mode="legacy") as reader,
    ):
        async with asyncio.timeout(ENDS):
            await sender.call_tool(
                "send_message", {"to": JOBS, "message": "hi", "wait_seconds": 0}
            )
            await until(lambda: len(notified()) == 1, timeout=ENDS)
            await reader.read_resource("a2a://inbox/_index.md")
            read_at = monotonic()
            await until(lambda: len(notified()) == 2, timeout=ENDS)
            waited = monotonic() - read_at
            live = await (await app.resolve(Inboxes)).live(T, [JOBS])
    first, second = notified()
    assert (first["address"], first["repeat"]) == ("jobs/x", 0)
    assert (second["notification_id"], second["repeat"]) == (
        first["notification_id"],
        1,
    )
    assert waited >= 1.0
    assert live == [False]


async def test_a_glob_notifier_never_covers_an_identity(engine) -> None:
    """Review Focus 5: coverage is asked of the plain name. ``default/*e`` matches the
    text of ``docs``'s identity from ``vscode`` (``*`` runs over ``@`` and ``.``),
    never ``docs`` itself: mail to it starts no series, while ``joe``'s notifies."""
    glob = {**WEBHOOK_TO_MOCK, "addresses": "default/*e"}
    app = create_app({**config(engine), "notifiers": [glob]})
    mock = OpenAIMock()
    docs = {"Hotline-Agent": "docs", "Hotline-Client": "vscode"}

    def notified() -> list[str]:
        return [s.json["address"] for s in mock.requests if s.path == "/notify"]

    async with (
        serving(app, mock) as served,
        served.mcp(docs, mode="legacy"),
        served.mcp({"Hotline-Agent": "ci"}, mode="legacy") as sender,
    ):
        async with asyncio.timeout(ENDS):
            for to in ("docs", "joe"):
                await sender.call_tool(
                    "send_message", {"to": to, "message": "hi", "wait_seconds": 0}
                )
            await until(lambda: "joe" in notified(), timeout=ENDS)
            series = await series_of(app, "default/docs@.vscode")
    assert series is None
    assert notified() == ["joe"]
