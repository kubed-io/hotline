"""Inboxes (MAIL-23): a name that is used has one. A touch makes it, an inbox read and
landing mail keep it, and a read keeps it live for ``LIVE_FOR`` seconds (MAIL-30) and
moves its ``lapse:`` timer to the end of that (``Notifications.seen``).

A name a configured agent holds has no inbox, in any tenant, whatever its ``tenants``
(MAIL-15), and neither has a no name (``NO_NAMES``, MCP-41). ``touch``, ``landed``
and ``read`` never fail what called them: a failure is one warning naming its type.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from time import monotonic

from ..backends.registry import BackendRegistry
from ..config import canonical
from ..domain import NO_NAMES
from . import records
from .notifications import Notifications
from .records import InboxRecords

log = logging.getLogger(__name__)

# Seconds a replica leaves an inbox record unwritten after it wrote it.
TOUCH_EVERY = 60
# Names the throttle remembers; it forgets them all at once past this.
TOUCHED_MAX = 10_000
# Seconds an inbox read keeps its name live (MAIL-30).
LIVE_FOR = 90


class Inboxes:
    """The inboxes of every tenant, over ``InboxRecords``. The record writes are
    throttled per replica, from a map of monotonic times; liveness is not."""

    def __init__(
        self,
        records: InboxRecords,
        backends: BackendRegistry,
        notifications: Notifications,
    ) -> None:
        self._records = records
        # The names that have no inbox: the configured agents' and the no names.
        self._configured = backends.addresses | NO_NAMES
        self._notifications = notifications
        self._touched: dict[tuple[str, str], float] = {}

    def _written(self, tenant: str, address: str) -> bool:
        """Whether this replica wrote ``address``'s record under ``TOUCH_EVERY``
        seconds ago."""
        last = self._touched.get((tenant, address))
        return last is not None and monotonic() - last < TOUCH_EVERY

    def _mark(self, tenant: str, address: str) -> None:
        if len(self._touched) >= TOUCHED_MAX:
            self._touched.clear()
        self._touched[(tenant, address)] = monotonic()

    async def touch(self, tenant: str, address: str) -> None:
        """Makes ``address``'s inbox when it has none. Never raises, cancellation
        aside."""
        address = canonical(address)
        if address in self._configured or self._written(tenant, address):
            return
        try:
            await self._records.touch(tenant, address)
        except Exception as exc:  # noqa: BLE001 - what touched it went well
            log.warning("an inbox wasn't touched (%s)", type(exc).__name__)
            return
        self._mark(tenant, address)

    async def _refresh(self, tenant: str, address: str) -> None:
        if self._written(tenant, address):
            return
        try:
            await self._records.refresh(tenant, address)
        except Exception as exc:  # noqa: BLE001 - what refreshed it went well
            log.warning("an inbox wasn't kept (%s)", type(exc).__name__)
            return
        self._mark(tenant, address)

    async def landed(self, tenant: str, address: str) -> None:
        """Mail landed in ``address``'s inbox: its record is written again, which
        resets its TTL. Never raises, cancellation aside."""
        address = canonical(address)
        if address not in self._configured:
            await self._refresh(tenant, address)

    async def read(self, tenant: str, address: str) -> None:
        """``address``'s inbox was read: its record is written again, and it is live
        for ``LIVE_FOR`` seconds from now, or longer if it already was; its ``lapse:``
        timer follows the expiry kept. Never raises, cancellation aside."""
        address = canonical(address)
        if address in self._configured:
            return
        await self._refresh(tenant, address)
        until = records.clock() + timedelta(seconds=LIVE_FOR)
        try:
            kept = await self._records.set_live(tenant, address, until)
        except Exception as exc:  # noqa: BLE001 - the read went well
            log.warning("an inbox wasn't made live (%s)", type(exc).__name__)
            return
        await self._notifications.seen(tenant, address, kept)

    async def live(self, tenant: str, addresses: list[str]) -> list[bool]:
        """Whether each of ``addresses`` is live."""
        return await self._records.live(tenant, [canonical(a) for a in addresses])

    async def exists(self, tenant: str, address: str) -> bool:
        """Whether ``address`` has an inbox."""
        [found] = await self._records.exists(tenant, [canonical(address)])
        return found

    async def listing(self, tenant: str) -> list[str]:
        """The tenant's inboxes, most recently made or kept first, without a
        configured agent's name or a no name."""
        return [
            a for a in await self._records.listing(tenant) if a not in self._configured
        ]
