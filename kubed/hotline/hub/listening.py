"""Listening on request (MCP-43): a one-use WebSocket address for an inbox.

A read of ``a2a://inbox/_listen`` makes a grant, a random 256-bit secret; the store
keeps only its SHA-256, for ``GRANT_FOR`` seconds, and the socket takes it once.
``Listening.listen`` then runs one listen: a frame for what waits at the open, one
per landing, and the name's liveness renewed beside it. This module is the one home
of the frames' and the close reasons' words. An address in them is written as
``<prefix>a2a://``: ``gateway.prefixed`` off a request writes no ``a2a`` address.
"""

from __future__ import annotations

import enum
import hashlib
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from datetime import timedelta

import anyio
from kubed.mcp.bus import Bus

from ..config import A2ASettings, public_base
from ..domain import ListenGrant
from ..domain.tenant import SLUG
from ..views import ListenAddress, MessageView
from . import mail, records
from .inboxes import Inboxes
from .mail import Mail
from .records import GRANT_FOR, InboxRecords, TaskRecords, landed_topic

log = logging.getLogger(__name__)

# A grant: ``lsn_`` and 64 lowercase hex digits. Any other text is unknown before
# the store is asked.
GRANT = re.compile(r"lsn_[0-9a-f]{64}")

INBOX = "a2a://inbox"
# The close of a socket whose grant is unknown, used or expired: no grant was taken,
# so there is no prefix to write.
EXPIRED = f"expired or used: read {INBOX}/_listen again"
# Seconds a listen lasts at most, on ``records.clock()``: the grant is its only
# check (MCP-43's hour). No setting.
LISTEN_FOR = 3600

__all__ = [
    "EXPIRED",
    "GRANT",
    "GRANT_FOR",
    "LISTEN_FOR",
    "Ended",
    "Listening",
    "failed",
    "mail_frame",
    "open_frame",
    "outcome_frame",
    "stopping",
    "time_up",
]


class Ended(enum.Enum):
    """How a listen ended, short of a failure or its client leaving."""

    STOPPED = "stopped"  # the bus closed under it: the server is stopping
    TIME_UP = "time_up"  # it was open ``LISTEN_FOR``


def _at(prefix: str | None) -> str:
    return f"{prefix or ''}{INBOX}"


def _take(prefix: str | None) -> str:
    """What every frame tells its reader to do. Only ``next`` takes, so a message read
    this way is read once; and it is read until null, since one frame may be all that
    a listener sees of several landings, and another listener may have taken them."""
    return f"read {_at(prefix)}/next until its message is null"


def open_frame(messages: int, outcomes: int, prefix: str | None) -> str | None:
    """What waits as a socket opens: the counts that aren't zero, or None."""
    counts = [
        f"{n} {word}{'' if n == 1 else 's'}"
        for n, word in ((messages, "message"), (outcomes, "outcome"))
        if n
    ]
    if not counts:
        return None
    verb = "waits" if messages + outcomes == 1 else "wait"
    return f"{' and '.join(counts)} {verb}: {_take(prefix)}"


def mail_frame(sender: str, prefix: str | None) -> str:
    """A message that landed, from ``sender`` as shown (MAIL-24)."""
    return f"Mail from {sender}: {_take(prefix)}"


def outcome_frame(agent: str, state: str, prefix: str | None) -> str:
    """An outcome that landed (MAIL-34), from ``agent`` as shown."""
    return f"Your message to {agent} ended ({state}): {_take(prefix)}"


def stopping(prefix: str | None) -> str:
    """The close of a listen whose bus closed under it."""
    return f"server stopping: read {_at(prefix)}/_listen again"


def failed(prefix: str | None) -> str:
    """The close of a listen that failed."""
    return f"listening failed: read {_at(prefix)}/_listen again"


def time_up(prefix: str | None) -> str:
    """The close of a listen open ``LISTEN_FOR``."""
    return f"time is up: read {_at(prefix)}/_listen again"


def _digest(grant: str) -> str:
    return hashlib.sha256(grant.encode()).hexdigest()


def _socket_base(base: str) -> str:
    """``base``, an ``http`` or ``https`` URL, as a WebSocket one."""
    scheme, sep, rest = base.partition("://")
    socket = {"http": "ws", "https": "wss"}.get(scheme.lower(), scheme)
    return f"{socket}{sep}{rest}"


class Listening:
    """Makes and takes listen grants, and runs a listen (MCP-43)."""

    def __init__(
        self,
        inbox_records: InboxRecords,
        task_records: TaskRecords,
        inboxes: Inboxes,
        mail: Mail,
        bus: Bus,
        settings: A2ASettings,
    ) -> None:
        self._records = inbox_records
        self._tasks = task_records
        self._inboxes = inboxes
        self._mail = mail
        self._bus = bus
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

    async def listen(
        self, grant: ListenGrant, send: Callable[[str], Awaitable[None]]
    ) -> Ended:
        """Runs a listen to ``grant``'s inbox until it ends, and says how. It
        subscribes first, so nothing lands unheard; then sends what waits, if
        anything does, then one frame per landing. Beside it the name is kept live:
        ``Inboxes.read`` at once and every ``RENEW_LIVE`` seconds (MAIL-30). The
        first renewal due ``LISTEN_FOR`` or more after the open ends the listen
        (``TIME_UP``) instead. Cancellation ends both, and the subscription with
        them. A failure, a ``send``'s included, is raised bare, never as an
        ``ExceptionGroup``."""
        tenant, inbox, prefix = grant.tenant, grant.identity, grant.prefix
        until = records.clock() + timedelta(seconds=LISTEN_FOR)
        ended = [Ended.STOPPED]

        async def renew() -> None:
            while records.clock() < until:
                await self._inboxes.read(tenant, inbox)
                await anyio.sleep(mail.RENEW_LIVE)
            ended[0] = Ended.TIME_UP
            group.cancel_scope.cancel()

        failure: list[Exception] = []
        async with (
            self._bus.listen(landed_topic(tenant, inbox)) as landed,
            anyio.create_task_group() as group,
        ):
            group.start_soon(renew)
            try:
                waiting = await self._mail.waiting(tenant, inbox)
                outcomes = len(await self._tasks.outcomes(tenant, inbox))
                if (opened := open_frame(waiting, outcomes, prefix)) is not None:
                    await send(opened)
                async for task_id in landed:
                    if (frame := await self._frame(grant, task_id)) is not None:
                        await send(frame)
            except Exception as exc:  # noqa: BLE001 - raised below, outside the group
                failure.append(exc)
            group.cancel_scope.cancel()
        if failure:
            raise failure[0]
        return ended[0]

    async def _frame(self, grant: ListenGrant, task_id: object) -> str | None:
        """The frame of a landing: None when it is no message or outcome of the
        inbox now, or when making it failed, which is logged by type."""
        if not isinstance(task_id, str):
            return None
        try:
            found = await self._mail.message(grant.tenant, grant.identity, task_id)
        except Exception as exc:  # noqa: BLE001 - the listen goes on
            log.warning("a listen frame wasn't made (%s)", type(exc).__name__)
            return None
        if found is None:
            return None
        if isinstance(found, MessageView):
            return mail_frame(found.from_, grant.prefix)
        return outcome_frame(found.from_, found.state.value, grant.prefix)
