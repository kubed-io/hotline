"""A box's wake (MAIL-7 to MAIL-9, MAIL-18, MAIL-20, MAIL-21): one event when mail
lands in a box nobody is present for, and the ``stuck:`` timer that says nobody took it.

``Wakes`` owns a box's wake. The record is changed only by compare-and-set, and the
write that moves a box into ``pending`` is the one that publishes, so two racing sends
publish one wake. A wake never fails what caused it: its own errors are logged by type.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from kubed.mcp.bus import Bus
from kubed.mcp.queue import Inbox
from kubed.mcp.tasks import Docket

from ..config import MembersSettings, address
from ..domain import (
    TaskRecord,
    WakeEvent,
    WakeRecord,
    WakeView,
    tenant_key,
    utc_now,
)
from .member_records import MemberRecords, box_name
from .records import topic
from .turns import resolved

log = logging.getLogger(__name__)

WAKE = "wake"
WAKE_STUCK = "wake.stuck"

# Passes ``landed`` makes when the record changes under it between its read and its
# write; each pass reads what the last one lost to.
ATTEMPTS = 5


def stuck_key(tenant: str, member_key: str, attempt: int) -> str:
    """The Docket key of a wake attempt's ``stuck:`` timer, under its tenant
    (MAIL-16)."""
    return tenant_key(tenant, f"stuck:{member_key}:{attempt}")


class WakeTimers:
    """The wake's Docket timers. ``docket`` is lazy: Docket resolves only while the
    server serves (as ``MailTimers``'s does)."""

    def __init__(self, docket: Callable[[], Awaitable[Docket]]) -> None:
        self._docket = docket

    async def ready(self) -> None:
        """Raises ``NoScheduler`` where Docket can't be had."""
        await resolved(self._docket)

    async def arm_stuck(
        self, tenant: str, key: str, attempt: int, when: datetime
    ) -> None:
        """Queues ``work.wake_stuck`` for ``when`` under ``stuck:<key>:<attempt>``. A
        timer under the key already is kept.

        Raises:
            NoScheduler: where Docket does not resolve.
        """
        from . import work

        await (await resolved(self._docket)).add(
            work.wake_stuck, when=when, key=stuck_key(tenant, key, attempt)
        )(tenant, key, attempt)


class Wakes:
    def __init__(
        self,
        records: MemberRecords,
        inbox: Inbox,
        bus: Bus,
        settings: MembersSettings,
        timers: WakeTimers,
    ) -> None:
        self._records = records
        self._inbox = inbox
        self._bus = bus
        self._settings = settings
        self._timers = timers

    async def landed(self, record: TaskRecord) -> None:
        """Mail ``record`` has landed in its box (MAIL-7, MAIL-18). A present member
        or a box of a configured agent (MAIL-20) is left alone; no wake record sends
        attempt 1; ``pending`` or ``claimed`` counts the mail in ``waiting``; ``stuck``
        below ``max_attempts`` is sent again as attempt ``n + 1``, and at the cap counts
        the mail. Never raises, cancellation aside."""
        if record.box is None:
            return
        try:
            await self._landed(record, record.box)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the send that caused it went well
            log.warning(
                "task %s: its wake wasn't sent (%s)", record.task_id, type(exc).__name__
            )

    async def _landed(self, record: TaskRecord, key: str) -> None:
        tenant = record.tenant
        (present,) = await self._records.present(tenant, [key])
        if present:
            return
        namespace, name = address(record.agent)
        settings = self._settings.wake_for(namespace)
        message_id = next(
            (m.message_id for m in record.messages if m.role == "user"), None
        )
        for _ in range(ATTEMPTS):
            old = await self._records.wake(tenant, key)
            attempt = 0
            if old is None:
                attempt = 1
            elif old.state == "stuck" and old.attempt < settings.max_attempts:
                attempt = old.attempt + 1
            since = utc_now()
            if attempt:
                # The timer first, so a crash after the write is ended by it.
                when = datetime.now(UTC) + timedelta(seconds=settings.stuck_after)
                await self._timers.arm_stuck(tenant, key, attempt, when)
            outcome: list[str] = []
            size = await self._inbox.size(box_name(tenant, key))

            def change(
                stored: WakeRecord | None,
                attempt: int = attempt,
                since: str = since,
                outcome: list[str] = outcome,
                size: int = size,
            ) -> WakeRecord | None:
                outcome.clear()
                latest = {"task_id": record.task_id, "message_id": message_id}
                if stored is None or (
                    stored.state == "stuck" and stored.attempt < settings.max_attempts
                ):
                    expected = 1 if stored is None else stored.attempt + 1
                    if attempt != expected:
                        outcome.append("again")
                        return None
                    outcome.append("sent")
                    return WakeRecord(
                        tenant=tenant,
                        member_key=key,
                        agent=record.agent,
                        state="pending",
                        since=since,
                        attempt=attempt,
                        waiting=max(size, 1),
                        **latest,
                    )
                outcome.append("counted")
                return stored.model_copy(
                    update={"waiting": stored.waiting + 1, **latest}
                )

            written = await self._records.update_wake(tenant, key, change)
            if outcome == ["again"]:
                continue
            if outcome == ["sent"] and written is not None:
                await self._publish(tenant, key, written, record, namespace, name)
            return

    async def _labels(self, tenant: str, key: str) -> dict[str, str]:
        member = await self._records.get(tenant, key)
        return {} if member is None else dict(member.labels)

    async def _publish(
        self,
        tenant: str,
        key: str,
        wake: WakeRecord,
        record: TaskRecord,
        namespace: str,
        name: str,
    ) -> None:
        event = WakeEvent(
            tenant=tenant,
            member_key=key,
            agent=wake.agent,
            namespace=namespace,
            name=name,
            labels=await self._labels(tenant, key),
            task_id=wake.task_id,
            message_id=wake.message_id,
            waiting=wake.waiting,
            attempt=wake.attempt,
        )
        await self._bus.publish(topic(tenant, WAKE), event.model_dump(mode="json"))

    async def stuck(self, tenant: str, key: str, attempt: int) -> None:
        """The ``stuck:<key>:<attempt>`` timer fired (MAIL-9): a wake still ``pending``
        on that attempt becomes ``stuck`` and ``wake.stuck`` is published, once; any
        other wake, or none, is left as it is."""
        moved: list[bool] = []

        def mark(old: WakeRecord | None) -> WakeRecord | None:
            moved.clear()
            if old is None or old.state != "pending" or old.attempt != attempt:
                return None
            moved.append(True)
            return old.model_copy(update={"state": "stuck"})

        written = await self._records.update_wake(tenant, key, mark)
        if moved and written is not None:
            await self.publish_stuck(tenant, written)

    async def publish_stuck(self, tenant: str, wake: WakeRecord) -> None:
        """``wake.stuck`` for a wake that has just moved into ``stuck``."""
        namespace, name = address(wake.agent)
        await self._bus.publish(
            topic(tenant, WAKE_STUCK),
            {
                "tenant": tenant,
                "member_key": wake.member_key,
                "agent": wake.agent,
                "namespace": namespace,
                "name": name,
                "labels": await self._labels(tenant, wake.member_key),
                "wake": WakeView.of(wake).model_dump(mode="json"),
            },
        )
