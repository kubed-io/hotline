"""What a member's presence starts and ends (MAIL-7, MAIL-21, MCP-32): the ``lapse:``
timer, and the release of what ``a2a://inbox/_next`` gave when a presence ends.

``Notifications`` never fails what caused it: its own errors are logged by type.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from kubed.mcp.queue import Inbox
from kubed.mcp.tasks import Docket

from ..domain import NoScheduler, tenant_key
from .member_records import MemberRecords, box_name, next_reader
from .turns import resolved

log = logging.getLogger(__name__)


def lapse_key(tenant: str, member_key: str) -> str:
    """The Docket key of a member's ``lapse:`` timer, under its tenant (MAIL-16)."""
    return tenant_key(tenant, f"lapse:{member_key}")


# Seconds after the presence expires that its ``lapse:`` timer fires, so the store has
# dropped the presence by then.
LAPSE_MARGIN = 1


class NotificationTimers:
    """The ``lapse:`` timer on Docket. ``docket`` is lazy: Docket resolves only while
    the server serves (as ``MailTimers``'s does)."""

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


class Notifications:
    def __init__(
        self,
        records: MemberRecords,
        inbox: Inbox,
        timers: NotificationTimers,
    ) -> None:
        self._records = records
        self._inbox = inbox
        self._timers = timers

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
            member = await self._records.get(tenant, key)
            if member is None:
                return
            (present,) = await self._records.present(tenant, [key])
            if present:
                return
            await self._release_next(tenant, key)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - what ended the presence went well
            log.warning("member %s: its end wasn't noted (%s)", key, type(exc).__name__)

    async def _release_next(self, tenant: str, key: str) -> None:
        """A presence ended (MCP-32): what ``a2a://inbox/_next`` gave and the member
        never read past is acknowledged, so its box can empty. Only ``next_reader``'s
        holdings go, never a hook's take. A store failure is one WARNING by type, and
        the end goes on; cancellation aside, never raises."""
        box = box_name(tenant, key)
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
