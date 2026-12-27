"""What Hotline shows for an inbox, and the full address that names it (MAIL-24).

``Addresses`` is the one writer of both, over ``InboxRecords``: ``Inboxes``,
``Notifications`` and every door read it, so nothing else turns an identity into
text.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Iterable

from kubed.mcp.auth import OidcSettings

from ..domain import InboxRecord
from ..domain.identity import full_address, parts, plain, shown_name
from .records import InboxRecords


class Addresses:
    """An inbox's full address and its shown one, read from its name's records."""

    def __init__(self, records: InboxRecords, oidc: OidcSettings) -> None:
        self._records = records
        # Beside OIDC a record with no user part shows its ``sub`` (MAIL-24).
        self._oidc = oidc.issuer is not None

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
        names, read once a name, the names at once."""
        names = list({plain(i) for i in identities if parts(i).subject is not None})
        # ``gather``, not a task group: a failure stays itself, for a door to map.
        found = await asyncio.gather(*(self._records.named(tenant, n) for n in names))
        return dict(zip(names, found, strict=True))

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
            # A record mail recreated without its owner (no ``client``) has none
            # known: it shows ``<name>@<client>``, as a forgotten one does, unless
            # another candidate of the group is that too.
            known = [r for r in group if r.client is not None]
            users = Counter(r.user for r in known)
            subbed = {
                r.address
                for r in known
                if (r.user is None and self._oidc) or users[r.user] > 1
            }
            picked = {
                r.address: r.sub if r.address in subbed else r.user for r in group
            }
            counts = Counter(picked.values())
            for r in group:
                part = picked[r.address]
                shared = counts[part] > 1
                # A part two records still share names neither (MAIL-24), so an
                # address one subject held never passes to another.
                if (
                    (r.address in subbed and part is None)
                    or (shared and part is not None)
                    or (r.client is None and shared)
                ):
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
