"""Listening on request (MCP-43): a one-use WebSocket address for an inbox.

A read of ``a2a://inbox/_listen`` makes a grant, a random 256-bit secret; the store
keeps only its SHA-256, for ``GRANT_FOR`` seconds, and the socket takes it once.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta

from ..config import A2ASettings, public_base
from ..domain import ListenGrant
from ..domain.tenant import SLUG
from ..views import ListenAddress
from . import records
from .inboxes import Inboxes
from .records import GRANT_FOR, InboxRecords

# A grant: ``lsn_`` and 64 lowercase hex digits. Any other text is unknown before
# the store is asked.
GRANT = re.compile(r"lsn_[0-9a-f]{64}")

__all__ = ["GRANT", "GRANT_FOR", "Listening"]


def _digest(grant: str) -> str:
    return hashlib.sha256(grant.encode()).hexdigest()


def _socket_base(base: str) -> str:
    """``base``, an ``http`` or ``https`` URL, as a WebSocket one."""
    scheme, sep, rest = base.partition("://")
    socket = {"http": "ws", "https": "wss"}.get(scheme.lower(), scheme)
    return f"{socket}{sep}{rest}"


class Listening:
    """Makes and takes listen grants (MCP-43)."""

    def __init__(
        self, inbox_records: InboxRecords, inboxes: Inboxes, settings: A2ASettings
    ) -> None:
        self._records = inbox_records
        self._inboxes = inboxes
        self._settings = settings

    async def grant(
        self, tenant: str, identity: str, *, prefix: str | None, base: str
    ) -> ListenAddress:
        """A new grant to ``identity``'s inbox, kept for ``GRANT_FOR`` seconds, and
        its address under the server's public base (``public_base`` of ``base``, the
        request's own). Asking is an inbox read (MAIL-30): the name is kept live."""
        await self._inboxes.read(tenant, identity)
        grant = "lsn_" + secrets.token_hex(32)
        expires_at = records.clock() + timedelta(seconds=GRANT_FOR)
        kept = ListenGrant(
            tenant=tenant, identity=identity, prefix=prefix, expires_at=expires_at
        )
        await self._records.grant_listen(_digest(grant), kept)
        root = _socket_base(public_base(self._settings, base))
        return ListenAddress(
            url=f"{root}/inbox/listen/{tenant}/{grant}", expires_at=expires_at
        )

    async def take(self, tenant: str, grant: str) -> ListenGrant | None:
        """The grant ``grant`` in ``tenant``, taken so no one takes it again; None for
        text that is no grant, a tenant that is no slug, or a grant unknown, used or
        expired. A store failure is raised."""
        if GRANT.fullmatch(grant) is None or re.fullmatch(SLUG, tenant) is None:
            return None
        taken = await self._records.take_listen(tenant, _digest(grant))
        if taken is None or taken.expires_at <= records.clock():
            return None
        return taken
