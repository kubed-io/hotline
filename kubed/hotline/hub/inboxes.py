"""Inboxes (MAIL-23): a name that is used has one. A touch makes it, an inbox read and
landing mail keep it, and a read keeps it live for ``LIVE_FOR`` seconds (MAIL-30) and
moves its ``lapse:`` timer to the end of that (``Notifications.seen``).

A name a configured agent holds has no inbox, in any tenant, whatever its ``tenants``
(MAIL-15), and neither has a no name (``NO_NAMES``, MCP-41). ``touch``, ``landed``
and ``read`` never fail what called them: a failure is one warning naming its type.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable
from datetime import timedelta
from time import monotonic
from typing import TYPE_CHECKING

from kubed.mcp.auth import OidcSettings

from ..backends.registry import BackendRegistry
from ..config import canonical
from ..domain import NO_NAMES, InboxRecord
from ..domain.identity import full_address, parts, plain, shown_name, user_slug
from . import records
from .notifications import Notifications
from .records import InboxOwner, InboxRecords

if TYPE_CHECKING:
    from ..caller import Caller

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
        oidc: OidcSettings,
    ) -> None:
        self._records = records
        # Beside OIDC a record with no user part shows its ``sub`` (MAIL-24).
        self._oidc = oidc.issuer is not None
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

    def _owner(self, caller: Caller) -> InboxOwner:
        """Who ``caller``'s inbox is (MAIL-24): all None for a plain identity; else
        its user part (``admin`` for the token's admin beside OIDC, none without
        OIDC), its subject's ``sub`` as a slug, and its client."""
        if parts(caller.agent).subject is None:
            return InboxOwner()
        sender = caller.sender
        if sender is None:
            return InboxOwner(None, None, caller.client)
        # kubed-mcp refuses a JWT whose ``sub`` is ``admin``: only the token's is.
        admin = sender.subject == "admin"
        user = None
        if self._oidc:
            user = "admin" if admin else user_slug(sender.username)
        return InboxOwner(user, user_slug(sender.subject), caller.client)

    async def touch(self, tenant: str, caller: Caller | str) -> None:
        """Makes ``caller``'s inbox when it has none, with who it is written in; an
        address alone (a test's seed) writes no owner. Never raises, cancellation
        aside."""
        if isinstance(caller, str):
            address, owner = canonical(caller), None
        else:
            address, owner = caller.agent, self._owner(caller)
        if plain(address) in self._configured or self._written(tenant, address):
            return
        try:
            await self._records.touch(tenant, address, owner=owner)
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
        if plain(address) not in self._configured:
            await self._refresh(tenant, address)

    async def read(self, tenant: str, address: str) -> None:
        """``address``'s inbox was read: its record is written again, and it is live
        for ``LIVE_FOR`` seconds from now, or longer if it already was; its ``lapse:``
        timer follows the expiry kept. Never raises, cancellation aside."""
        address = canonical(address)
        if plain(address) in self._configured:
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
            a
            for a in await self._records.listing(tenant)
            if plain(a) not in self._configured
        ]

    async def named(self, tenant: str, name: str) -> list[str]:
        """The identities of ``name``'s inboxes, most recently made or kept first;
        none for a configured agent's name or a no name."""
        if canonical(name) in self._configured:
            return []
        return [r.address for r in await self._records.named(tenant, name)]

    async def full(self, tenant: str, identities: Iterable[str]) -> dict[str, str]:
        """Each identity's own full address (MAIL-24), whether or not it is shown; a
        plain identity's is its plain name."""
        identities = list(identities)
        named = await self._named(tenant, identities)
        fulls = self._fulls(named)
        return {i: _full(i, fulls) for i in identities}

    async def shown(self, tenant: str, identities: Iterable[str]) -> dict[str, str]:
        """What is shown for each identity (MAIL-24): its plain name while it is its
        name's only inbox, its full address beside another."""
        identities = list(identities)
        named = await self._named(tenant, identities)
        fulls = self._fulls(named)
        shown: dict[str, str] = {}
        for identity in identities:
            others = {r.address for r in named.get(plain(identity), [])} - {identity}
            shown[identity] = _full(identity, fulls) if others else shown_name(identity)
        return shown

    async def _named(
        self, tenant: str, identities: list[str]
    ) -> dict[str, list[InboxRecord]]:
        """The records of the inboxes of each name an identity that isn't plain
        names, read once a name."""
        names = {plain(i) for i in identities if parts(i).subject is not None}
        return {name: await self._records.named(tenant, name) for name in names}

    def _fulls(self, named: dict[str, list[InboxRecord]]) -> dict[str, str]:
        """The full address of every inbox in ``named``, by MAIL-24's collision rule
        within each group of one name and one client."""
        groups: dict[tuple[str, str | None], list[InboxRecord]] = {}
        for found in named.values():
            for r in found:
                name, _, client = parts(r.address)
                groups.setdefault((name, client), []).append(r)
        fulls: dict[str, str] = {}
        for group in groups.values():
            users = Counter(r.user for r in group)
            subbed = {
                r.address
                for r in group
                if (r.user is None and self._oidc) or users[r.user] > 1
            }
            picked = {
                r.address: r.sub if r.address in subbed else r.user for r in group
            }
            counts = Counter(picked.values())
            for r in group:
                part = picked[r.address]
                if r.address in subbed and (part is None or counts[part] > 1):
                    part = parts(r.address).subject
                fulls[r.address] = full_address(
                    shown_name(r.address), part, parts(r.address).client or ""
                )
        return fulls


def _full(identity: str, fulls: dict[str, str]) -> str:
    """``identity``'s full address from ``fulls``: its plain name when it is plain,
    ``<display>@<client>`` when its record is gone."""
    _, subject, client = parts(identity)
    if subject is None:
        return shown_name(identity)
    return fulls.get(identity) or full_address(shown_name(identity), None, client or "")
