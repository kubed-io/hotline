"""Mail: a message to an inbox, waiting in its box (MAIL-23, MAIL-27), and read by
the inbox's own name (MCP-39, MAIL-28, MAIL-29).

``Mail`` owns kubed-mcp's ``Inbox`` and the ``expire:`` timer. A box is named by its
inbox's address. A mail task runs no turn: it waits ``mail.answer_timeout`` to be
read, then ``mail.answer_timeout`` again to be answered, and fails when either runs
out. Its message is never taken once it is that old, and the task's end never removes
it. The box lives ``mail.inbox_ttl`` after its latest message.

A take restarts the clock, and the record says so: a mail task ``working`` was taken
at its ``updated_at``, as no write but the take stamps one before its end
(``read_until``). So the ``expire:`` timer that was there decides nothing alone. One
that fires early on a taken task, because the take's restart was lost or an older
version took it, arms itself again.

A message's id is its task's id. The folder and a message are read from the
inbox's open mail tasks, not from the box, so a taken message stays in sight until
its task ends; only ``next`` takes from the box, as its one reader ``READER``.

The inbox also holds the outcomes of the name's own tasks that no call returned
(MAIL-34): its outcome list, never its box. The folder lists them before the
messages, and ``next`` takes one (``TaskRecords.take_outcome``) before anything from
the box.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
from kubed.mcp.bus import Bus
from kubed.mcp.queue import Inbox
from kubed.mcp.tasks import Docket

from ..config import HubSettings, MailSettings, canonical
from ..domain import TERMINAL_STATES, NoScheduler, TaskRecord, TaskState, tenant_key
from ..domain.identity import shown_name
from ..views import MessageView, OutcomeView, sent_text
from .inboxes import LIVE_FOR, Inboxes
from .records import TaskRecords, box_name, is_key_safe, landed_topic, own_end
from .turns import resolved

log = logging.getLogger(__name__)

# A box's cap: a send keeps at most this many messages, so a peek of this many reads
# a whole box, which is how ``withdraw`` finds a task's message.
BOX_MAX = 10_000

# The one reader ``next`` takes as: every read of every replica, so an entry one
# read holds is never another's until it has been idle ``RETAKE_IDLE``.
READER = "next"

# Seconds a taken entry waits for its ack before a later ``next`` takes it again: a
# reader that died between its take and its compare-and-set leaves no message
# ``submitted`` and stranded.
RETAKE_IDLE = 30

# The most outcomes, and apart the most messages, the inbox folder lists (MCP-39),
# each oldest first.
INBOX_ROWS = 100

# Seconds between the renewals of a name's liveness while a ``next`` read waits.
RENEW_LIVE = LIVE_FOR / 3

# The states of an open mail task: waiting, or taken and not answered.
OPEN = (TaskState.SUBMITTED, TaskState.WORKING)


def now() -> datetime:
    """Now, by the clock that stamps a record's ``updated_at``, which a taken task's
    time runs from; never ``records.clock``, which is liveness'."""
    return datetime.now(UTC)


def expire_key(tenant: str, task_id: str) -> str:
    """The Docket key of a task's ``expire:`` timer, under its tenant (MAIL-16)."""
    return tenant_key(tenant, f"expire:{task_id}")


def not_read(agent: str) -> str:
    """The reason of a mail task nobody took in time (MAIL-27): ``agent`` is the
    record's agent as it is shown (MAIL-24)."""
    return f"not read by {agent}"


def not_answered(agent: str) -> str:
    """The reason of a mail task taken and not answered in time, as ``not_read``."""
    return f"read by {agent}, not answered"


# The status of a mail task that needed no answer, once taken (MAIL-43).
READ = "read"


class MailTimers:
    """The mail's Docket timers. ``docket`` is lazy: Docket resolves only while the
    server serves (as ``Turns``'s does)."""

    def __init__(self, docket: Callable[[], Awaitable[Docket]]) -> None:
        self._docket = docket

    async def schedule(
        self, tenant: str, task_id: str, box: str, when: datetime
    ) -> None:
        """Queues ``work.expire_mail`` for ``when`` under the tenant's
        ``expire:<task_id>``. A timer under the key already is kept."""
        from . import work

        await (await resolved(self._docket)).add(
            work.expire_mail, when=when, key=expire_key(tenant, task_id)
        )(tenant, task_id, box)

    async def restart(
        self, tenant: str, task_id: str, box: str, when: datetime
    ) -> None:
        """Puts the task's timer at ``when``, in place of the one under its key,
        whether or not that one is running."""
        from . import work

        await (await resolved(self._docket)).replace(
            work.expire_mail, when=when, key=expire_key(tenant, task_id)
        )(tenant, task_id, box)

    async def cancel(self, tenant: str, task_id: str) -> None:
        """Cancels the timer, best effort: one already fired finds nothing to do.
        Outside a serving app there is no Docket and so no timer:
        nothing is cancelled, and nothing is said."""
        try:
            docket = await resolved(self._docket)
        except NoScheduler:
            log.debug("task %s: no Docket here, so no expiry to cancel", task_id)
            return
        await docket.cancel(expire_key(tenant, task_id))


class Mail:
    def __init__(
        self,
        inbox: Inbox,
        records: TaskRecords,
        settings: MailSettings,
        hub: HubSettings,
        timers: MailTimers,
        inboxes: Inboxes,
        bus: Bus,
    ) -> None:
        self._inbox = inbox
        self._records = records
        self._settings = settings
        self._hub = hub
        self._timers = timers
        self._inboxes = inboxes
        self._bus = bus

    async def arm(self, tenant: str, task_id: str, box: str) -> None:
        """Schedules ``expire:<task_id>`` at ``answer_timeout``, before the task
        exists, so a crash at any later point is ended by it (MAIL-27): it fails a task
        still unanswered and touches no message."""
        due = now() + timedelta(seconds=self._settings.answer_timeout)
        await self._timers.schedule(tenant, task_id, box, due)

    def read_until(self, record: TaskRecord) -> datetime:
        """When the taken mail task ``record`` runs out of time to be answered:
        ``answer_timeout`` after its take, which its ``updated_at`` is."""
        taken = datetime.fromisoformat(record.updated_at)
        return taken + timedelta(seconds=self._settings.answer_timeout)

    async def _restart(self, record: TaskRecord) -> None:
        """The clock of ``record``, just taken, restarted. Never raises, cancellation
        aside: the message goes out, and the timer that is there restarts itself."""
        assert record.box is not None  # only mail is taken
        try:
            await self._timers.restart(
                record.tenant, record.task_id, record.box, self.read_until(record)
            )
        except NoScheduler:
            log.debug("task %s: no Docket here, so no expiry", record.task_id)
        except Exception as exc:  # noqa: BLE001 - the message goes out all the same
            log.warning(
                "task %s: its time to answer wasn't restarted (%s)",
                record.task_id,
                type(exc).__name__,
            )

    async def disarm(self, tenant: str, task_id: str) -> None:
        """Cancels ``arm``'s timer when no task was made or it has ended, best
        effort."""
        try:
            await self._timers.cancel(tenant, task_id)
        except Exception as exc:  # noqa: BLE001 - the caller's error is raised
            log.warning(
                "task %s: its expiry wasn't cancelled (%s)",
                task_id,
                type(exc).__name__,
            )

    async def post(self, record: TaskRecord) -> None:
        """Puts the mail task ``record`` in its box (``arm`` came first, then the
        record) (MAIL-23, MAIL-27): the box expires ``inbox_ttl`` after its latest
        message, and the message is never taken once it is ``answer_timeout`` old,
        however busy the box. The message is ``{task_id, context_id, from, text}``,
        ``from`` the sender's plain name: a read shows the task, never the entry
        (MAIL-24).
        Then the inbox is kept (``Inboxes.landed``, which never raises), and the
        landing is published on ``landed_topic``, for a ``next`` read that waits.

        Raises whatever the box or the queue raised. A send that fails leaves no
        message, and its timer is left armed: the caller fails the task at once
        (``NOT_POSTED``), and the timer finds it ended. A publish that fails is one
        warning naming its type: the message is in the box, and a wait ends at its
        own timeout.
        """
        assert record.box is not None  # a caller posts mail tasks only
        await self._inbox.send(
            box_name(record.tenant, record.box),
            {
                "task_id": record.task_id,
                "context_id": record.context_id,
                "from": shown_name(record.caller),
                "text": sent_text(record),
            },
            max_len=BOX_MAX,
            ttl=self._settings.inbox_kept,
            max_age=self._settings.answer_timeout,
        )
        await self._inboxes.landed(record.tenant, record.box)
        try:
            await self._bus.publish(
                landed_topic(record.tenant, record.box), record.task_id
            )
        except Exception as exc:  # noqa: BLE001 - the message is in its box
            log.warning(
                "task %s: its landing wasn't published (%s)",
                record.task_id,
                type(exc).__name__,
            )

    async def expire(self, tenant: str, task_id: str, box: str) -> None:
        """The ``expire:`` timer fired (MAIL-27). A task still ``submitted`` fails as
        ``not_read``, and one taken ``answer_timeout`` ago as ``not_answered``, by
        compare-and-set; a finished or a missing one is left as it is.

        One taken since this timer was armed has time left (``read_until``): it is not
        failed, and the timer is put at the end of that time. The take puts it there
        too, so this counts only when that was lost.

        The message is not this timer's: it is over by its own ``max_age``, taken
        or not, and nothing here acks or removes it.
        """

        # The box is the task's agent, read before the write (MAIL-24).
        shown = (await self._inboxes.shown(tenant, [box]))[box]
        left: list[datetime] = []

        def fail(old: TaskRecord) -> TaskRecord | None:
            left.clear()
            if old.box != box or old.state not in OPEN:
                return None
            reason = not_read(shown)
            if old.state == TaskState.WORKING:
                if (until := self.read_until(old)) > now():
                    left.append(until)
                    return None
                reason = not_answered(shown)
            # ``TaskRecords.update`` takes it off its open list once this write wins.
            return old.model_copy(
                update={
                    "state": TaskState.FAILED,
                    "status_message": reason,
                    "pending_inputs": [],
                }
            )

        await self._records.update(tenant, task_id, fail)
        if left:
            await self._timers.restart(tenant, task_id, box, left[0])

    async def withdraw(self, record: TaskRecord) -> int:
        """Removes the mail task ``record``'s message from its box, taken or not
        (MAIL-35); how many went. Nothing else in the box is touched."""
        assert record.box is not None  # a caller withdraws mail tasks only
        found = await self._inbox.peek(box_name(record.tenant, record.box), BOX_MAX)
        ids = [
            message_id
            for message_id, body in found
            if isinstance(body, dict) and body.get("task_id") == record.task_id
        ]
        if not ids:
            return 0
        return await self._inbox.ack(box_name(record.tenant, record.box), ids)

    # -- reading an inbox by name (MCP-39, MAIL-28, MAIL-29) ------------------
    #
    # The inbox is the caller's own name, an address: the library reads only its own.
    # Each read keeps the name live (``Inboxes.read``, MAIL-30), which never raises.

    async def listing(self, tenant: str, inbox: str) -> list[TaskRecord]:
        """The inbox's outcomes (MAIL-34), then its open mail tasks, waiting or taken
        and not answered (MAIL-29), each oldest first and each at most ``INBOX_ROWS``,
        so a full outcome list never hides the mail. An outcome's task has ended,
        and an open mail task's has not: a name that mailed itself has both under
        one box. Nothing is taken."""
        await self._inboxes.read(tenant, inbox)
        outcomes = await self._records.outcomes(tenant, inbox)
        found = await self._records.inbox_mail(tenant, inbox)
        return [*outcomes[:INBOX_ROWS], *found[:INBOX_ROWS]]

    async def message(
        self, tenant: str, inbox: str, task_id: str
    ) -> MessageView | OutcomeView | None:
        """The message of the task ``task_id`` while it is an open mail task of
        ``inbox``; else its outcome, while the task has ended, was sent by ``inbox``
        and is on its outcome list (MAIL-34); else None. An id no key can hold is
        None before the store is asked. Nothing is taken."""
        await self._inboxes.read(tenant, inbox)
        if not is_key_safe(task_id):
            return None
        inbox = canonical(inbox)
        record = await self._records.get(tenant, task_id)
        if record is None:
            return None
        if record.box == inbox and record.state in OPEN:
            return await self._message(record)
        if record.state not in TERMINAL_STATES or canonical(record.caller) != inbox:
            return None
        if task_id not in await self._records.outcome_ids(tenant, inbox):
            return None
        return await self._outcome(record)

    async def _message(self, record: TaskRecord, *, taken: bool = False) -> MessageView:
        """``record``'s message, from its sender as shown (MAIL-24)."""
        sender = await self._shown(record.tenant, record.caller, taken=taken)
        return MessageView.of(record, from_=sender)

    async def _outcome(self, record: TaskRecord, *, taken: bool = False) -> OutcomeView:
        """``record``'s outcome, from its agent as shown (MAIL-24)."""
        agent = await self._shown(record.tenant, record.agent, taken=taken)
        return OutcomeView.of(record, from_=agent)

    async def _shown(self, tenant: str, identity: str, *, taken: bool) -> str:
        """``identity`` as shown (MAIL-24). After a take that won (``taken``), a
        failure is logged by type and the plain name shown, cancellation aside."""
        if not taken:
            return (await self._inboxes.shown(tenant, [identity]))[identity]
        try:
            return (await self._inboxes.shown(tenant, [identity]))[identity]
        except Exception as exc:  # noqa: BLE001 - the message goes out all the same
            log.warning(
                "an a2a://inbox/next read shows a plain name (%s)", type(exc).__name__
            )
            return shown_name(identity)

    async def waiting(self, tenant: str, inbox: str) -> int:
        """How many of the inbox's mail tasks are still ``submitted``."""
        found = await self._records.inbox_mail(tenant, inbox)
        return sum(1 for record in found if record.state == TaskState.SUBMITTED)

    async def next(
        self, tenant: str, inbox: str
    ) -> tuple[MessageView | OutcomeView | None, int]:
        """Takes the inbox's next message (MAIL-28): its message, or None, and how
        many messages still wait. An outcome comes first (MAIL-34): the oldest is
        taken off its list (``TaskRecords.take_outcome``), once, before anything is
        taken from the box, and its task is not written.

        Each entry is taken as ``READER``, one idle for ``RETAKE_IDLE`` first (a
        reader that died before its ack), then a new one. Its task moves from
        ``submitted`` to ``working`` by compare-and-set, and the entry is acked
        whether that move won or lost. An entry whose task is gone, another inbox's
        or no longer ``submitted``, or that names none, is acked and the next one
        taken, up to the box's size read before the first take.

        A message that needs no answer moves to ``completed`` instead (MAIL-43), and
        its timer is cancelled.

        A move that won restarts the task's clock (``_restart``, MAIL-27), once: no
        other read moves it. Nothing after it fails the read: the restart, its ack and
        its count are logged by type, and the message goes out (a failed count says
        0)."""
        await self._inboxes.read(tenant, inbox)
        inbox = canonical(inbox)
        outcome = await self._records.take_outcome(tenant, inbox)
        if outcome is not None:
            given = await self._outcome(outcome, taken=True)
            return given, await self._waiting_after(tenant, inbox)
        box = box_name(tenant, inbox)
        for _ in range(await self._inbox.size(box)):
            given = await self._inbox.retake(
                box, reader=READER, idle=RETAKE_IDLE, count=1
            )
            if not given:
                given = await self._inbox.take(box, reader=READER, count=1, wait=0)
            if not given:
                break
            [(entry, body)] = given
            started = await self._start(tenant, inbox, body)
            if started is None:
                await self._inbox.ack(box, [entry])
                continue
            if started.state == TaskState.WORKING:
                await self._restart(started)
            else:
                await self.disarm(tenant, started.task_id)
            message = await self._message(started, taken=True)
            return message, await self._after(tenant, inbox, box, entry)
        return None, await self.waiting(tenant, inbox)

    async def _start(self, tenant: str, inbox: str, body: Any) -> TaskRecord | None:
        """The task the entry ``body`` names, moved from ``submitted`` to
        ``working``, or to ``completed`` when it needs no answer (MAIL-43), by
        compare-and-set; None when the move lost, or the entry names
        no task of ``inbox`` that is ``submitted``."""
        task_id = body.get("task_id") if isinstance(body, dict) else None
        if not isinstance(task_id, str) or not is_key_safe(task_id):
            return None
        won: list[TaskRecord] = []

        def start(old: TaskRecord) -> TaskRecord | None:
            won.clear()
            if old.box != inbox or old.state != TaskState.SUBMITTED:
                return None
            if old.needs_answer:
                new = old.model_copy(update={"state": TaskState.WORKING})
            else:
                # Its sender wants nothing back, so its end is never mailed.
                read = {"state": TaskState.COMPLETED, "status_message": READ}
                new = own_end(old.model_copy(update=read))
            won.append(new)
            return new

        written = await self._records.update(tenant, task_id, start)
        return written if won and written is not None else None

    async def _after(self, tenant: str, inbox: str, box: str, entry: str) -> int:
        """After a move that won: acks ``entry`` and counts what waits, each failure
        logged by type and never raised, cancellation aside."""
        try:
            await self._inbox.ack(box, [entry])
        except Exception as exc:  # noqa: BLE001 - the message goes out all the same
            log.warning("an a2a://inbox/next read didn't ack (%s)", type(exc).__name__)
        return await self._waiting_after(tenant, inbox)

    async def _waiting_after(self, tenant: str, inbox: str) -> int:
        """After a take that won: how many messages wait, a failure logged by type
        and counted 0, cancellation aside."""
        try:
            return await self.waiting(tenant, inbox)
        except Exception as exc:  # noqa: BLE001 - the message goes out all the same
            log.warning(
                "an a2a://inbox/next read didn't count what waits (%s)",
                type(exc).__name__,
            )
            return 0

    async def arrival(self, tenant: str, inbox: str) -> Awaitable[None] | None:
        """A ``?wait=`` read of ``next`` (MCP-39): None when a message already waits,
        an outcome is listed (MAIL-34) or ``hub.max_wait`` is 0, so the read answers
        at once; else the wait for one, ``_arriving``."""
        inbox = canonical(inbox)
        if self._hub.max_wait <= 0 or await self._ready(tenant, inbox):
            return None
        return self._arriving(tenant, inbox)

    async def _ready(self, tenant: str, inbox: str) -> bool:
        """Whether ``next`` would give something now: a listed outcome or a waiting
        message. Only the outcome list's ids are read: an id whose task expired
        answers the read at once, and that ``next`` gives null and drops the id, so
        the next wait waits (kubed-mcp runs a waits hook once per read)."""
        if await self._records.outcome_ids(tenant, inbox):
            return True
        return await self.waiting(tenant, inbox) > 0

    async def _arriving(self, tenant: str, inbox: str) -> None:
        """Ends when mail or an outcome lands in the inbox and waits there, at
        ``hub.max_wait``, or when the bus closes. It keeps the name live meanwhile:
        ``Inboxes.read`` at its start and every ``RENEW_LIVE`` seconds (MAIL-30).
        kubed-mcp runs it under the read's own wait and cancels it when that wait
        ends, so the name is held only that long; the read that follows sets its last
        ``LIVE_FOR``."""

        async def check() -> bool | None:
            return True if await self._ready(tenant, inbox) else None

        async def renew() -> None:
            while True:
                await self._inboxes.read(tenant, inbox)
                await anyio.sleep(RENEW_LIVE)

        # A failure of the wait is raised bare after the group, never inside it, where
        # anyio would wrap it in an ``ExceptionGroup`` that ``answered`` can't read as
        # a store failure. Cancellation is not caught.
        failed: list[Exception] = []
        async with anyio.create_task_group() as group:
            group.start_soon(renew)
            try:
                await self._bus.wait_for(
                    landed_topic(tenant, inbox), check, timeout=self._hub.max_wait
                )
            except Exception as exc:  # noqa: BLE001 - raised below, outside the group
                failed.append(exc)
            group.cancel_scope.cancel()
        if failed:
            raise failed[0]
