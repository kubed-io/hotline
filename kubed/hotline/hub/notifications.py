"""What a member's presence starts and ends (MAIL-7, MAIL-21, MCP-32): the ``lapse:``
timer, and the release of what ``a2a://inbox/_next`` gave when a presence ends. And the
notifications of mail that waits in an inbox nobody reads (MAIL-36 to MAIL-38): a
series starts when mail lands, repeats on keyed Docket timers, pauses while its inbox
is live, and resumes at once when a presence ends.

``Notifications`` never fails what caused it: its own errors are logged by type.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from kubed.mcp.queue import Inbox
from kubed.mcp.tasks import Docket

from ..config import address, display
from ..domain import (
    NoScheduler,
    Notification,
    NotificationSeries,
    Sender,
    TaskRecord,
    tenant_key,
)
from ..notifiers.registry import NotifierRegistry
from .member_records import MemberRecords, next_reader
from .records import InboxRecords, TaskRecords, box_name, repeat_key
from .turns import resolved

log = logging.getLogger(__name__)


def lapse_key(tenant: str, member_key: str) -> str:
    """The Docket key of a member's ``lapse:`` timer, under its tenant (MAIL-16)."""
    return tenant_key(tenant, f"lapse:{member_key}")


# Seconds after the presence expires that its ``lapse:`` timer fires, so the store has
# dropped the presence by then.
LAPSE_MARGIN = 1

# Seconds from repeat ``n`` to the next: ``PAUSES[min(n, 4)]`` (MAIL-36).
PAUSES = (30, 60, 120, 240, 300)


class NotificationTimers:
    """The ``lapse:`` timer and a series' repeat timers on Docket. ``docket`` is lazy:
    Docket resolves only while the server serves (as ``MailTimers``'s does)."""

    def __init__(self, docket: Callable[[], Awaitable[Docket]]) -> None:
        self._docket = docket

    async def replace_lapse(self, tenant: str, key: str, when: datetime) -> None:
        """Queues ``work.lapse`` for ``when`` under ``lapse:<key>``, in place of the
        timer under the key.

        Raises:
            NoScheduler: where Docket does not resolve.
        """
        from . import work

        await (await resolved(self._docket)).replace(
            work.lapse, when=when, key=lapse_key(tenant, key)
        )(tenant, key)

    async def cancel_lapse(self, tenant: str, key: str) -> None:
        """Cancels the ``lapse:`` timer, best effort: where there is no Docket there
        is no timer.

        Raises:
            NoScheduler: never.
        """
        try:
            docket = await resolved(self._docket)
        except NoScheduler:
            return
        await docket.cancel(lapse_key(tenant, key))

    async def queue_repeat(
        self, tenant: str, inbox: str, notification_id: str, n: int, when: datetime
    ) -> None:
        """Queues ``work.notify`` for ``when`` under ``repeat_key``: the series
        ``notification_id``'s repeat ``n``. A timer under the key already is kept.

        Raises:
            NoScheduler: where Docket does not resolve.
        """
        from . import work

        await (await resolved(self._docket)).add(
            work.notify, when=when, key=repeat_key(tenant, inbox, notification_id, n)
        )(tenant, inbox, notification_id, n)

    async def resume_repeat(
        self, tenant: str, inbox: str, notification_id: str, n: int
    ) -> None:
        """Puts the series ``notification_id``'s repeat ``n`` at now, in place of
        the timer under its key, whether or not that one ran.

        Raises:
            NoScheduler: where Docket does not resolve.
        """
        from . import work

        await (await resolved(self._docket)).replace(
            work.notify,
            when=datetime.now(UTC),
            key=repeat_key(tenant, inbox, notification_id, n),
        )(tenant, inbox, notification_id, n)


class Notifications:
    def __init__(
        self,
        records: MemberRecords,
        inbox: Inbox,
        timers: NotificationTimers,
        tasks: TaskRecords,
        notifiers: NotifierRegistry,
        inboxes: InboxRecords,
    ) -> None:
        self._records = records
        self._inbox = inbox
        self._timers = timers
        self._tasks = tasks
        self._notifiers = notifiers
        self._inboxes = inboxes

    # -- a presence that starts or ends (MAIL-7, MAIL-21) -------------------

    async def present(self, tenant: str, key: str, ttl: int) -> None:
        """A presence began or was refreshed for ``ttl`` seconds: the ``lapse:`` timer
        is replaced to fire ``LAPSE_MARGIN`` after the presence expires. Never raises,
        cancellation aside."""
        try:
            when = datetime.now(UTC) + timedelta(seconds=ttl + LAPSE_MARGIN)
            await self._timers.replace_lapse(tenant, key, when)
        except asyncio.CancelledError:
            raise
        except NoScheduler:
            log.debug("member %s: no Docket here, so no lapse timer", key)
        except Exception as exc:  # noqa: BLE001 - the join or heartbeat went well
            log.warning(
                "member %s: its presence wasn't noted (%s)", key, type(exc).__name__
            )

    async def absent(self, tenant: str, key: str) -> None:
        """The member left: its ``lapse:`` timer is cancelled, and what ``_next`` gave
        is acknowledged. Never raises, cancellation aside."""
        try:
            await self._timers.cancel_lapse(tenant, key)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the leave went well
            log.warning(
                "member %s: its lapse wasn't cancelled (%s)", key, type(exc).__name__
            )
        await self._ended(tenant, key)

    async def lapsed(self, tenant: str, key: str) -> None:
        """The ``lapse:`` timer fired: for a member still not present, what ``_next``
        gave is acknowledged; one that is present again is left alone. Never raises,
        cancellation aside."""
        await self._ended(tenant, key)

    async def _ended(self, tenant: str, key: str) -> None:
        try:
            inbox = await self._records.inbox_of(tenant, key)
            if inbox is None:
                return
            (present,) = await self._records.present(tenant, [key])
            if present:
                return
            await self._release_next(tenant, key, inbox)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - what ended the presence went well
            log.warning("member %s: its end wasn't noted (%s)", key, type(exc).__name__)
            return
        await self._resume(tenant, inbox)

    # -- notifications (MAIL-36 to MAIL-38) ----------------------------------

    async def landed(self, record: TaskRecord) -> None:
        """The mail task ``record``'s message is in its box: when a notifier covers
        its name, it joins its inbox's series. While the inbox isn't live, every join
        queues the series' current repeat now: Docket keeps a timer it holds under
        that key already, so this changes nothing but for a timer that was lost (a
        join that started the series and failed or was cancelled before it queued),
        which it rebuilds; repeat ``n`` run again is safe (``repeat``). While the
        inbox is live nothing goes until it is resumed (``_resume``). Never raises,
        cancellation aside."""
        inbox = record.box
        if inbox is None:
            return
        try:
            if not self._notifiers.covers(*address(record.agent)):
                return
            series, _ = await self._tasks.join_series(record)
            if series is None:
                return
            (live,) = await self._inboxes.live(record.tenant, [inbox])
            if live:
                return
            await self._timers.queue_repeat(
                record.tenant,
                inbox,
                series.notification_id,
                series.repeat,
                datetime.now(UTC),
            )
        except asyncio.CancelledError:
            raise
        except NoScheduler:
            log.debug("task %s: no Docket here, so no notification", record.task_id)
        except Exception as exc:  # noqa: BLE001 - the send went well
            log.warning(
                "task %s: its notification series wasn't joined (%s)",
                record.task_id,
                type(exc).__name__,
            )

    async def repeat(
        self, tenant: str, inbox: str, notification_id: str, n: int
    ) -> None:
        """Repeat ``n`` of the series ``notification_id`` of ``inbox`` (MAIL-36,
        MAIL-38). It sends nothing and arms nothing when the series is gone or moved
        on, nothing waits, or the inbox is live. Otherwise it arms repeat ``n + 1``,
        then advances the series by compare-and-set, so a crash between the two
        loses one repeat, never the chain, and a redelivered timer loses the write.
        Then each covering entry is called once. Never raises, cancellation aside."""
        try:
            series = await self._tasks.series(tenant, inbox)
            if (
                series is None
                or series.notification_id != notification_id
                or series.repeat > n
            ):
                return
            waiting = await self._tasks.waiting(series)
            if not waiting:
                return
            (live,) = await self._inboxes.live(tenant, [inbox])
            if live:
                return
            pause = timedelta(seconds=PAUSES[min(n, len(PAUSES) - 1)])
            await self._timers.queue_repeat(
                tenant, inbox, notification_id, n + 1, datetime.now(UTC) + pause
            )
            if await self._tasks.advance(tenant, inbox, notification_id, n) is None:
                return
            notification = _notification(series, waiting, n)
        except asyncio.CancelledError:
            raise
        except NoScheduler:
            log.debug("notification %s: no Docket here, so no repeat", notification_id)
            return
        except Exception as exc:  # noqa: BLE001 - the next repeat tries again
            log.warning(
                "notification %s wasn't repeated (%s)",
                notification_id,
                type(exc).__name__,
            )
            return
        await self._send(series, notification)

    async def _send(
        self, series: NotificationSeries, notification: Notification
    ) -> None:
        """``notification`` through each entry that covers the series' address,
        once. A failure is one WARNING naming the entry's index, the address and the
        failure's type, never a URL, a token or the failure's text, and the others
        still go."""
        for index, _ in self._notifiers.covering(*address(series.address)):
            try:
                await self._notifiers.send(index, notification)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the next repeat tries again
                log.warning(
                    "notifiers[%d]: %s wasn't notified (%s)",
                    index,
                    notification.address,
                    type(exc).__name__,
                )

    async def _resume(self, tenant: str, inbox: str) -> None:
        """A presence ended with mail waiting in ``inbox`` (MAIL-36): unless the inbox
        is still live, the series' current repeat goes now, the same series, the next
        number. Never raises, cancellation aside."""
        try:
            series = await self._tasks.series(tenant, inbox)
            if series is None or not series.waiting:
                return
            (live,) = await self._inboxes.live(tenant, [inbox])
            if live:
                return
            await self._timers.resume_repeat(
                tenant, inbox, series.notification_id, series.repeat
            )
        except asyncio.CancelledError:
            raise
        except NoScheduler:
            log.debug("no Docket here, so no notification")
        except Exception as exc:  # noqa: BLE001 - what ended the presence went well
            log.warning(
                "an inbox's notifications weren't resumed (%s)", type(exc).__name__
            )

    async def _release_next(self, tenant: str, key: str, inbox: str) -> None:
        """A presence ended (MCP-32): what ``a2a://inbox/_next`` gave and the member
        never read past is acknowledged, so its box can empty. Only ``next_reader``'s
        holdings go, never another reader's take. A store failure is one WARNING by
        type, and the end goes on; cancellation aside, never raises. The box is the
        member's inbox's (``MemberRecords.inbox_of``, the bridge Task 6 deletes)."""
        box = box_name(tenant, inbox)
        try:
            held = await self._inbox.pending(box, next_reader(key))
            if held:
                await self._inbox.ack(box, held)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - what ended the presence went well
            log.warning(
                "a presence that ended didn't acknowledge what a2a://inbox/_next "
                "gave (%s)",
                type(exc).__name__,
            )


def _notification(
    series: NotificationSeries, waiting: list[TaskRecord], n: int
) -> Notification:
    """MAIL-37's payload of repeat ``n``: the oldest waiting task and its sender,
    each address as ``display`` writes it (MAIL-2). No caller is signed in, so the
    sender's ``subject`` and ``username`` are null."""
    oldest = waiting[0]
    return Notification(
        tenant=series.tenant,
        address=display(*address(series.address)),
        waiting=len(waiting),
        task_id=oldest.task_id,
        from_=Sender(name=display(*address(oldest.caller))),
        notification_id=series.notification_id,
        repeat=n,
    )
