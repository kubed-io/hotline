"""A mail task's clock (MAIL-27): ``mail.answer_timeout`` to be read, and the same
again to be answered, from its take. The ``expire:`` timer, the record and the lists
last as long, whatever ``hub.task_ttl`` says (MAIL-16, CFG-20)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from kubed.mcp.store import Store

from kubed.hotline.config import MailSettings
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    SendRequest,
    TaskRecord,
    TaskState,
    TaskTerminal,
)
from kubed.hotline.hub import Hub, Inboxes, Mail, TaskRecords
from kubed.hotline.hub import mail as mail_module
from kubed.hotline.hub import records as records_module
from kubed.hotline.hub.mail import expire_key
from kubed.hotline.hub.records import (
    caller_index_key,
    context_key,
    inbox_mail_key,
    open_key,
    task_key,
)
from kubed.hotline.main import create_app
from tests.fakes import FakeDocket, seconds_left, until, wire
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, serving
from tests.test_mail_e2e import build, opened, take
from tests.test_visibility import over_http

pytestmark = pytest.mark.unit

BOX = "ops/x"
HOUR = 3600
LIMIT = 12 * HOUR  # mail.answer_timeout's default
WEEK = 7 * 24 * HOUR
NOT_READ = "not read by ops/x"
NOT_ANSWERED = "read by ops/x, not answered"


class Clock:
    """The hub's time, moved by hand; ``sent`` is when it starts."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sent = self.now = datetime.now(UTC)
        monkeypatch.setattr(mail_module, "now", lambda: self.now)
        monkeypatch.setattr(
            records_module,
            "utc_now",
            lambda: self.now.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        )

    def at(self, seconds: float) -> None:
        """``seconds`` after the send."""
        self.now = self.sent + timedelta(seconds=seconds)

    def after(self, when: datetime) -> float:
        return (when - self.sent).total_seconds()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
async def mail(app, hub: Hub, docket: FakeDocket) -> Mail:
    """The app's ``Mail``, its inbox ``ops/x`` made and its timers wired."""
    found = await app.resolve(Mail)
    wire(docket, hub, found)
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, BOX)
    return found


async def sent(hub: Hub) -> TaskRecord:
    return await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to=BOX, message="hi"), wait=0
    )


async def answered(hub: Hub, task_id: str) -> TaskRecord:
    return await hub.send(
        DEFAULT_TENANT,
        BOX,
        SendRequest(to="alice", message="done", task_id=task_id),
        wait=0,
    )


async def taken(mail: Mail) -> str | None:
    message, _ = await mail.next(DEFAULT_TENANT, BOX)
    return None if message is None else message.task_id


async def held(records: TaskRecords, task_id: str) -> TaskRecord:
    record = await records.get(DEFAULT_TENANT, task_id)
    assert record is not None
    return record


@pytest.mark.parametrize("read_after", [HOUR, 9 * HOUR, 12 * HOUR - 60])
async def test_a_read_leaves_the_full_time_to_answer(
    hub: Hub, mail: Mail, docket, clock: Clock, read_after: int
) -> None:
    """The issue's table: it was 11 hours, 3 hours and a minute."""
    record = await sent(hub)
    key = expire_key(DEFAULT_TENANT, record.task_id)
    assert abs(clock.after(docket.whens[key]) - LIMIT) < 1
    clock.at(read_after)
    assert await taken(mail) == record.task_id
    assert clock.after(docket.whens[key]) == read_after + LIMIT
    clock.at(read_after + LIMIT - 1)
    done = await answered(hub, record.task_id)
    assert done.state == TaskState.COMPLETED
    assert key not in docket.timers


async def test_mail_nobody_takes_ends_as_not_read(
    hub: Hub, mail: Mail, records, docket, clock: Clock
) -> None:
    record = await sent(hub)
    clock.at(LIMIT)
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    ended = await held(records, record.task_id)
    assert (ended.state, ended.status_message) == (TaskState.FAILED, NOT_READ)


async def test_mail_taken_and_not_answered_ends_as_read(
    hub: Hub, mail: Mail, records, docket, clock: Clock
) -> None:
    record = await sent(hub)
    clock.at(HOUR)
    await taken(mail)
    clock.at(HOUR + LIMIT)
    await docket.fire(expire_key(DEFAULT_TENANT, record.task_id))
    ended = await held(records, record.task_id)
    assert (ended.state, ended.status_message) == (TaskState.FAILED, NOT_ANSWERED)
    with pytest.raises(TaskTerminal):
        await answered(hub, record.task_id)


async def test_only_the_take_restarts_the_clock(
    hub: Hub, mail: Mail, docket, clock: Clock
) -> None:
    """Looking at the inbox or at a message moves nothing, before or after it, and
    nor does the note of what a call returned."""
    record = await sent(hub)
    key = expire_key(DEFAULT_TENANT, record.task_id)
    first = docket.whens[key]
    clock.at(HOUR)
    await mail.listing(DEFAULT_TENANT, BOX)
    await mail.message(DEFAULT_TENANT, BOX, record.task_id)
    assert docket.whens[key] == first
    await taken(mail)
    second = docket.whens[key]
    clock.at(5 * HOUR)
    await mail.listing(DEFAULT_TENANT, BOX)
    await mail.message(DEFAULT_TENANT, BOX, record.task_id)
    assert await taken(mail) is None
    now = await hub.get(DEFAULT_TENANT, "alice", record.task_id)
    await hub.returned(DEFAULT_TENANT, "alice", now)
    assert docket.whens[key] == second
    # The timer agrees: fired early, it goes back to the same time.
    await docket.fire(key)
    assert docket.whens[key] == second


async def test_the_old_timer_never_fails_a_message_just_taken(
    hub: Hub, mail: Mail, records, docket, clock: Clock, monkeypatch, caplog
) -> None:
    """The take's restart is lost (a crash, a busy Docket, a reader on the version
    before): the message still goes out, and the timer that was there restarts."""
    record = await sent(hub)
    key = expire_key(DEFAULT_TENANT, record.task_id)

    def busy(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("redis.example.com")

    clock.at(LIMIT - 60)
    with monkeypatch.context() as broken:
        broken.setattr(docket, "replace", busy)
        assert await taken(mail) == record.task_id
    assert "redis.example.com" not in caplog.text
    assert abs(clock.after(docket.whens[key]) - LIMIT) < 1
    clock.at(LIMIT)
    await docket.fire(key)
    assert (await held(records, record.task_id)).state == TaskState.WORKING
    assert clock.after(docket.whens[key]) == LIMIT - 60 + LIMIT
    clock.at(LIMIT - 60 + LIMIT)
    await docket.fire(key)
    assert (await held(records, record.task_id)).status_message == NOT_ANSWERED


@pytest.mark.usefixtures("racy")
@pytest.mark.parametrize("round_", range(6))
async def test_a_timer_that_fires_during_the_take_and_the_take_agree(
    hub: Hub, mail: Mail, records, docket, clock: Clock, round_: int
) -> None:
    """The state decides: a message given out is never failed by the old timer, and
    one the timer failed is never given."""
    record = await sent(hub)
    key = expire_key(DEFAULT_TENANT, record.task_id)
    clock.at(LIMIT)

    async def fire() -> None:
        for _ in range(round_ * 3):
            await asyncio.sleep(0)
        await docket.fire(key)

    async with asyncio.timeout(ENDS):
        given, _ = await asyncio.gather(taken(mail), fire())
    now = await held(records, record.task_id)
    if given is None:
        assert (now.state, now.status_message) == (TaskState.FAILED, NOT_READ)
    else:
        assert now.state == TaskState.WORKING
        assert clock.after(docket.whens[key]) == 2 * LIMIT


# --- What is kept for as long ---


@pytest.fixture
def patient(state) -> Any:
    """A week for mail, and nothing else set."""
    return state(mail={"answer_timeout": WEEK})


async def test_a_weeks_mail_keeps_its_records_and_an_ended_one_doesnt(
    patient, scripted, docket
) -> None:
    from kubed.mcp.tasks import Docket

    patient.override(Docket, docket)
    hub, mail = await patient.resolve(Hub), await patient.resolve(Mail)
    await (await patient.resolve(Inboxes)).touch(DEFAULT_TENANT, BOX)
    record = await sent(hub)
    task = task_key(DEFAULT_TENANT, record.task_id)
    once = [task, caller_index_key(DEFAULT_TENANT, "alice")]
    twice = [
        open_key(DEFAULT_TENANT, "alice", BOX),
        inbox_mail_key(DEFAULT_TENANT, BOX),
        context_key(DEFAULT_TENANT, "alice", BOX, record.context_id),
    ]
    for key in once:
        assert await seconds_left(patient, key) > WEEK, key
    for key in twice:
        assert await seconds_left(patient, key) > 2 * WEEK, key
    # As if most of the week had gone: the take starts it over.
    await (await patient.resolve(Store)).touch(task, 60)
    assert await taken(mail) == record.task_id
    assert await seconds_left(patient, task) > WEEK
    await answered(hub, record.task_id)
    day = patient.config.hub.task_ttl
    assert day - 30 < await seconds_left(patient, task) <= day


async def test_a_turns_record_keeps_the_task_ttl(patient, scripted, docket) -> None:
    from kubed.mcp.tasks import Docket

    from tests.fakes import new_task

    patient.override(Docket, docket)
    hub = await patient.resolve(Hub)
    record = await new_task(hub)
    task = task_key(DEFAULT_TENANT, record.task_id)
    day = patient.config.hub.task_ttl
    assert await seconds_left(patient, task) <= day
    await hub.cancel(DEFAULT_TENANT, "alice", record.task_id)
    assert day - 30 < await seconds_left(patient, task) <= day


def test_a_box_lives_as_long_as_its_mail_waits() -> None:
    assert MailSettings(answer_timeout=HOUR, inbox_ttl=60).inbox_kept == HOUR
    assert MailSettings(answer_timeout=60, inbox_ttl=HOUR).inbox_kept == HOUR


@pytest.mark.parametrize(
    ("limit", "said"), [(None, "12 hours"), (WEEK, "7 days"), (5400, "90 minutes")]
)
async def test_the_directory_and_both_skills_say_the_configured_time(
    limit: int | None, said: str
) -> None:
    app = create_app({} if limit is None else {"mail": {"answer_timeout": limit}})
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, BOX)
    async with over_http(app) as client:
        for uri, times in (
            ("a2a://agents/_index.md", 2),  # the reader has an inbox too
            ("skill://hotline/hotline/SKILL.md", 2),
            ("skill://hotline/listen/SKILL.md", 1),
        ):
            text = (await client.read_resource(uri))[0].text
            assert text.count(said) == times, uri
            assert said == "12 hours" or "12 hours" not in text, uri


# --- On the real worker ---


async def test_a_message_read_late_is_answered_after_its_first_time_is_up(
    engine,
) -> None:
    """The real Docket: its ``replace`` moves the timer the send armed."""
    app = build(engine, {"answer_timeout": 3}, default_wait=0.1)
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as c:
        async with asyncio.timeout(ENDS):
            docs = await opened(app, "default/docs@.other")
            result = await c.call_tool("send_message", {"to": "docs", "message": "hi"})
            task_id = result.structured_content["task_id"]
            await asyncio.sleep(2)
            [message] = await take(app, docs)
            await asyncio.sleep(2)
            hub = await app.resolve(Hub)
            done = await hub.send(
                DEFAULT_TENANT,
                docs,
                SendRequest(to=message["from"], message="late", task_id=task_id),
                wait=0,
            )
    assert done.state == TaskState.COMPLETED


async def test_a_restart_between_the_read_and_the_answer_keeps_the_clock(
    engine,
) -> None:
    """The second server on the same store ends the task the first one's reader took,
    after the time to answer and not the time to read."""
    first, second = (build(engine, {"answer_timeout": 2}) for _ in range(2))
    async with serving(first, OpenAIMock()):
        docs = await opened(first, "default/docs@.other")
        hub = await first.resolve(Hub)
        ask = SendRequest(to="docs", message="hi")
        record = await hub.send(DEFAULT_TENANT, "default/bob@.other", ask, wait=0)
        await asyncio.sleep(1)
        await take(first, docs)
        read = await held(await first.resolve(TaskRecords), record.task_id)
    async with serving(second, OpenAIMock()):
        records = await second.resolve(TaskRecords)

        async def ended() -> bool:
            return (await held(records, record.task_id)).state == TaskState.FAILED

        await until(ended, timeout=ENDS)
        over = await held(records, record.task_id)
    waited = datetime.fromisoformat(over.updated_at) - datetime.fromisoformat(
        read.updated_at
    )
    assert waited >= timedelta(seconds=2)
    assert over.status_message == "read by docs, not answered"
