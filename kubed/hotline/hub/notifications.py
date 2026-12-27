"""The notifications of mail that waits in an inbox nobody reads (MAIL-36 to
MAIL-38): a series starts when mail lands, repeats on keyed Docket timers, pauses
while its inbox is live (MAIL-30), and resumes at once when that liveness lapses,
which the inbox's ``lapse:`` timer catches.

``Notifications`` never fails what caused it: its own errors are logged by type.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from kubed.mcp.tasks import Docket

from ..config import address
from ..domain import (
    NoScheduler,
    Notification,
    NotificationSeries,
    Sender,
    TaskRecord,
    tenant_key,
)
from ..domain.identity import plain
from ..notifiers.registry import NotifierRegistry
from .addresses import Addresses
from .records import InboxRecords, TaskRecords, repeat_key
from .turns import resolved

log = logging.getLogger(__name__)


def lapse_key(tenant: str, inbox: str) -> str:
    """The Docket key of an inbox's ``lapse:`` timer, under its tenant (MAIL-30,
    STA-1)."""
    return tenant_key(tenant, f"lapse:{inbox}")


# Seconds after an inbox's liveness expires that its ``lapse:`` timer fires, so the
# inbox is no longer live by then.
LAPSE_MARGIN = 1

# Seconds from repeat ``n`` to the next: ``PAUSES[min(n, 4)]`` (MAIL-36).
PAUSES = (30, 60, 120, 240, 300)


class NotificationTimers:
    """The ``lapse:`` timer and a series' repeat timers on Docket. ``docket`` is lazy:
    Docket resolves only while the server serves (as ``MailTimers``'s does)."""

    def __init__(self, docket: Callable[[], Awaitable[Docket]]) -> None:
        self._docket = docket

    async def replace_lapse(self, tenant: str, inbox: str, when: datetime) -> None:
        """Queues ``work.lapse`` for ``when`` under ``inbox``'s ``lapse_key``, in
        place of the timer under the key.

        Raises:
            NoScheduler: where Docket does not resolve.
        """
        from . import work

        await (await resolved(self._docket)).replace(
            work.lapse, when=when, key=lapse_key(tenant, inbox)
        )(tenant, inbox)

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
        inboxes: InboxRecords,
        timers: NotificationTimers,
        tasks: TaskRecords,
        notifiers: NotifierRegistry,
        addresses: Addresses,
    ) -> None:
        self._inboxes = inboxes
        self._timers = timers
        self._tasks = tasks
        self._notifiers = notifiers
        self._addresses = addresses

    # -- an inbox's liveness and its lapse (MAIL-30) ------------------------

    async def seen(self, tenant: str, inbox: str, until: datetime) -> None:
        """``inbox`` was read, and is live until ``until``: its ``lapse:`` timer is
        replaced to fire ``LAPSE_MARGIN`` seconds after that. A name no notifier
        covers (asked of its plain name, never the identity) has no series to
        resume, so it gets none. Never raises, cancellation aside."""
        try:
            if not self._notifiers.covers(*address(plain(inbox))):
                return
            when = until + timedelta(seconds=LAPSE_MARGIN)
            await self._timers.replace_lapse(tenant, inbox, when)
        except asyncio.CancelledError:
            raise
        except NoScheduler:
            log.debug("no Docket here, so no lapse timer")
        except Exception as exc:  # noqa: BLE001 - the read went well
            log.warning("an inbox's lapse timer wasn't set (%s)", type(exc).__name__)

    async def lapsed(self, tenant: str, inbox: str) -> None:
        """The ``lapse:`` timer fired: once ``inbox`` is no longer live, its series
        resumes (``_resume``). While it is still live the timer arms itself again at
        the stored expiry, ``LAPSE_MARGIN`` after it: the ``live:`` write and the
        timer's replace are two steps, so an older read's replace may have landed
        last, or a read's replace may never have run. Never raises, cancellation
        aside."""
        try:
            until = await self._inboxes.live_until(tenant, inbox)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the lapse tries nothing else
            log.warning("an inbox's liveness wasn't read (%s)", type(exc).__name__)
            return
        if until is None:
            await self._resume(tenant, inbox)
        else:
            await self.seen(tenant, inbox, until)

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
            if not self._notifiers.covers(*address(plain(record.agent))):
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
        reads its shown addresses (MAIL-24), then advances the series by
        compare-and-set, so a crash or a failed read between loses one repeat, never
        the chain, and a redelivered timer loses the write.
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
            # After the next repeat is queued and before the series advances: a
            # failed read loses this repeat, never the chain.
            shown = await self._addresses.shown(
                tenant, [series.address, waiting[0].caller]
            )
            if await self._tasks.advance(tenant, inbox, notification_id, n) is None:
                return
            notification = _notification(series, waiting, n, shown)
        except asyncio.CancelledError:
            raise
        except NoScheduler:
            log.debug("notification %s: no Docket here, so no repeat", notification_id)
            return
        except Exception as exc:  # noqa: BLE001 - repeat n + 1 tries again if queued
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
        once. A failure is one WARNING naming the entry's index, the notification's
        id and the failure's type, never an address, a URL, a token or the
        failure's text, and the others still go."""
        for index, _ in self._notifiers.covering(*address(plain(series.address))):
            try:
                await self._notifiers.send(index, notification)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the next repeat tries again
                log.warning(
                    "notifiers[%d]: notification %s wasn't sent (%s)",
                    index,
                    notification.notification_id,
                    type(exc).__name__,
                )

    async def _resume(self, tenant: str, inbox: str) -> None:
        """``inbox``'s liveness lapsed with mail waiting (MAIL-36): unless the inbox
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
        except Exception as exc:  # noqa: BLE001 - the lapse tries nothing else
            log.warning(
                "an inbox's notifications weren't resumed (%s)", type(exc).__name__
            )


def _notification(
    series: NotificationSeries,
    waiting: list[TaskRecord],
    n: int,
    shown: dict[str, str],
) -> Notification:
    """MAIL-37's payload of repeat ``n``: the oldest waiting task and its sender,
    each address as ``shown`` (``Addresses.shown``) writes it (MAIL-24), with the
    sender's sign-in, null for a sender with none."""
    oldest = waiting[0]
    person = oldest.sender
    return Notification(
        tenant=series.tenant,
        address=shown[series.address],
        waiting=len(waiting),
        task_id=oldest.task_id,
        from_=Sender(
            name=shown[oldest.caller],
            subject=None if person is None else person.subject,
            username=None if person is None else person.username,
        ),
        notification_id=series.notification_id,
        repeat=n,
    )
