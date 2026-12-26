"""The ``a2a://`` resource library (MCP-7, MCP-11, MCP-18, MCP-19, MCP-34): the
directory, the cards, the caller's tasks and a member's inbox.

``A2ALibrary`` is a kubed-mcp ``Library``: kubed-mcp lists its nodes, renders the
folders' indexes and writes a gateway's prefix into its addresses, so nothing here
prefixes text but ``NO_A2A``, a miss's reason, which kubed-mcp leaves unwritten
(GW-11). A description ``resources/list`` serves is unwritten too, so it names no
absolute address. It holds resolvers, not parts, as ``HotlineVisibility`` does, so
registration builds nothing and ``mcp.override`` still swaps a part.

Each hook reads Hotline's caller (``caller_of()``) and ignores kubed-mcp's, which has
no tenant, selection or bound member. A folder read and a completion run none of the
server's read middleware (kubed-io/quick-mcp#202), so ``scoped`` applies the tenant
and checks the selection here, on every hook. Every hook body goes through
``answered``: a miss names nothing, and a store error's text never leaves it.

A task's ``?wait=`` is its waits hook, ``changes``: the task's bus watch
(``Hub.wait``), after the version the hook read and capped at ``hub.max_wait`` there,
because kubed-mcp's per-class ``wait_cap`` cannot carry a server's config.

The inbox is a member's (MCP-34): ``inbox_key`` proves it from the key
``HotlineVisibility`` bound on this request, else from the key and token headers, and
anything less is the plain miss. ``Mail`` reads the box for that key; nothing here
touches the ``Inbox``.
"""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import TYPE_CHECKING, Any, TypeVar

from kubed.mcp.resources import Entry, Library, NotFound, collection, item, special
from kubed.mcp.store import StoreConflict, StoreUnavailable
from pydantic import ValidationError

from ..backends.base import SLUG
from ..backends.sanitize import redact
from ..caller import Caller, bound_key, caller_of, member_of
from ..config import display
from ..domain import (
    AgentCard,
    HotlineError,
    InvalidRequest,
    MailMessage,
    MemberForbidden,
    MemberNotFound,
    TaskNotFound,
    TaskRecord,
    UnknownAgent,
    WatchStopped,
)
from ..hub.mail import MESSAGE_ID
from ..hub.members import GRANT
from ..hub.records import SETTLED
from ..views import TaskView
from . import hints
from .tools import STORE_BUSY, STORE_DOWN, via_of

if TYPE_CHECKING:
    from ..a2a.service import A2A
    from ..hub import Hub, Mail

log = logging.getLogger(__name__)

T = TypeVar("T")

JSON = "application/json"
# The namespace of Hotline's own ``_meta`` keys on a row (RES-22).
META = "io.kubed.hotline"
# kubed-mcp's cut on a ``?wait=``, set so it never binds: the waits hook caps a wait
# at ``hub.max_wait``, which kubed-mcp's per-class cap cannot carry (Decided 1).
WAIT_CEILING = 1e12
NO_A2A = (
    "A2A is not served here (a2a.enabled is false); a2a://agents/_index.md lists the "
    "agents."
)

AGENTS_DESCRIPTION = (
    "The agents you can send a message to, every status: each row's name is the "
    "address send_message takes as `to`, its description '<title> (<status>). "
    "<description>', or '<title> (<status>, wake <state>). <description>' for a "
    "member whose box has a wake."
)
CARD_DESCRIPTION = (
    "An agent's A2A Agent Card, as GET /agents/<namespace>/<name>/.well-known/"
    "agent-card.json serves it."
)
TASK_DESCRIPTION = (
    "A task you sent, as send_message returned it. ?wait=30 waits up to 30 seconds "
    "(at most the server's hub.max_wait) for its next change; a fraction is written "
    "in ms."
)

# Relative: kubed-mcp serves a ``resources/list`` description unwritten, so an
# absolute address here would miss behind a gateway.
INBOX_DESCRIPTION = (
    "Your mail as a member, oldest first, at most 100 rows: each row is a message's "
    "sender and task, never its text. Read a row for one message, or _next in this "
    "folder to take them in order."
)
MESSAGE_DESCRIPTION = (
    "One message in your inbox, {id, from, task_id, context_id, text}. Reading it "
    "acknowledges nothing; answer with send_message(to=<its from>, "
    "task_id=<its task_id>, message=...)."
)
NEXT_DESCRIPTION = (
    "Takes your next message: each read acknowledges the one it gave you before, then "
    "answers {message, uri, remaining, inbox}. Read it until its message is null, "
    "which acknowledges the last one. remaining counts mail taken elsewhere too, such "
    "as by a hook, so it can stay above 0 with no message. Never listed; it answers "
    "at once and takes no ?wait=."
)
# The inbox's folder by the address that reads: ``a2a://inbox`` itself is a miss.
INBOX = "a2a://inbox"
INBOX_INDEX = f"{INBOX}/_index.md"
# The cursor, read by the member's headers: its own next address.
NEXT = f"{INBOX}/_next"


# The loggers whose records can quote a read's URI (MCP-36): FastMCP's DEBUG line of
# each read and each call's arguments, its ``Error reading resource '<uri>'``, a
# provider's failed lookup, kubed-mcp's library reads, and ``answered``'s traceback.
# A read that fails before its take leaves its grant live, so the grant is masked
# wherever it shows. A filter sees only its own logger's records, so each is named as
# its module logs, never by its module path: kubed-mcp's ``_libraries`` logs on
# ``kubed.mcp.resources``.
GRANT_LOGGERS = (
    "fastmcp.server.server",
    "fastmcp.server.mixins.mcp_operations",
    "fastmcp.server.providers.aggregate",
    "kubed.mcp.resources",
    log.name,
)
MASKED_GRANT = "nxt_***"


def _masked(text: str) -> str:
    return GRANT.sub(MASKED_GRANT, text)


def mask_grants(record: logging.LogRecord) -> bool:
    """A log filter: every grant in a record's message and traceback written
    ``nxt_***``. It never drops a record. A traceback that masking changed is kept as
    text only, so no handler renders the exception again."""
    try:
        message = record.getMessage()
    except Exception:  # noqa: BLE001 - a broken record is the handler's to report
        return True
    masked = _masked(message)
    if masked != message:
        record.msg, record.args = masked, None
    if record.exc_info or record.exc_text:
        text = record.exc_text or logging.Formatter().formatException(
            record.exc_info  # type: ignore[arg-type]
        )
        masked = _masked(text)
        if masked != text:
            record.exc_text, record.exc_info = masked, None
    return True


class HookFailed(Exception):
    """A hook's fault of ours, with no text and no cause: kubed-mcp logs what a hook
    raises with its traceback, and ``answered`` has logged the fault, redacted."""


async def answered(read: Awaitable[T]) -> T:
    """``read``, its refusals as the misses a client reads (Decided 6, 7).

    A bad header or selection is the miss with its text. An agent or a task out of
    scope, or absent, is the plain miss, the same bytes whichever it is. Any other
    refusal in scope (a disabled agent) says why. A store that stays busy or can't be
    reached is a fixed miss, logged as one line naming its type: its own text may
    name a host (MCP-22). Anything else is logged redacted and is an internal error
    that carries no text.
    """
    failure: BaseException | None = None
    try:
        return await read
    except NotFound:
        raise
    except InvalidRequest as refused:
        raise NotFound(str(refused)) from None
    except (UnknownAgent, TaskNotFound, MemberNotFound, MemberForbidden):
        raise NotFound() from None
    except HotlineError as refused:
        raise NotFound(str(refused)) from None
    except StoreConflict:
        log.warning("an a2a:// read was refused: the store stayed busy (StoreConflict)")
        raise NotFound(STORE_BUSY) from None
    except StoreUnavailable:
        log.warning(
            "an a2a:// read was refused: the store can't be reached (StoreUnavailable)"
        )
        raise NotFound(STORE_DOWN) from None
    except Exception as exc:  # noqa: BLE001 - logged redacted below, raised bare
        failure = exc
    # Outside the ``except``, so nothing raised here chains the failure: kubed-mcp
    # logs a hook's exception with its traceback, chain included.
    trace = redact("".join(traceback.format_exception(failure)))
    log.error("an a2a:// read failed\n%s", trace.rstrip("\n"))
    raise HookFailed


async def scoped(hub: Hub) -> Caller:
    """The request's caller, its selection checked whole when it has items (MCP-23):
    a folder read and a completion run no ``HotlineVisibility``. A bad header or
    selection raises its refusal, for ``answered`` to make the miss."""
    who = caller_of()
    if who.agents.items is not None:
        await hub.directory.select(who.tenant, who.agents)
    return who


async def inbox_key(hub: Hub, mail: Mail) -> tuple[Caller, str]:
    """The request's caller and the member key whose box it reads (MCP-34): the key
    ``HotlineVisibility`` proved on this request (``bound_key()``, a read nested in a
    tool call included), else the key and token headers, proven here. A missing,
    partial or wrong proof, a member that left, or another tenant's key raises a
    ``Member*`` refusal, which ``answered`` makes the plain miss. The token goes
    straight to ``Mail.prove`` and nowhere else."""
    who = await scoped(hub)
    key = bound_key()
    if key is None:
        key, token = member_of()
        if key is None or token is None:
            raise NotFound()
        await mail.prove(who.tenant, key, token)
    return who, key


def parsed(message: dict[str, Any]) -> dict[str, Any] | None:
    """``message`` as a read answers it, ``MailMessage`` by alias, or None for a box
    entry that is no message Hotline wrote (no string ``task_id``), logged as one line
    naming only its id. Its fields, which the parse error would quote, are never
    logged."""
    try:
        found: MailMessage | None = MailMessage(**message)
    except ValidationError:
        found = None
    if found is None:
        # Outside the ``except``, so the line carries no parse error as its context.
        log.warning(
            "inbox entry %s is no Hotline message; read as not found", message["id"]
        )
        return None
    # A notice's state and inputs only where it has them (MAIL-22).
    return found.model_dump(mode="json", by_alias=True, exclude_unset=True)


def cursor(
    given: dict[str, Any] | None, remaining: int, following: str
) -> dict[str, Any]:
    """A ``_next`` answer (MCP-32): the message given, its address, how many more,
    the folder, and ``next``, the address to read after it (MCP-36). kubed-mcp writes
    each address in the request's prefix."""
    # An entry that is no message is a miss: the next read acks it.
    message = None if given is None else wired(given)
    return {
        "message": message,
        "uri": None if message is None else f"{INBOX}/{message['id']}",
        "remaining": remaining,
        "inbox": INBOX_INDEX,
        "next": following,
    }


def wired(message: dict[str, Any]) -> dict[str, Any]:
    """``parsed``'s message; an entry that is no message is the plain miss."""
    found = parsed(message)
    if found is None:
        raise NotFound()
    return found


def inbox_entry(message: dict[str, Any]) -> Entry:
    """One ``a2a://inbox`` row (Decided 3) for a ``parsed`` message: its sender and
    task, never its text, which only a read of the message gives."""
    sender = message["from"] or "unknown"
    return Entry(
        f"inbox/{message['id']}",
        name=sender,
        description=f"From {sender} (task {message['task_id']}).",
        mime_type=JSON,
        meta={
            f"{META}/from": message["from"],
            f"{META}/task_id": message["task_id"],
            f"{META}/context_id": message["context_id"],
        },
    )


def agent_entry(card: AgentCard) -> Entry:
    """One ``a2a://agents`` row (Decided 8): named by the address ``to`` takes, its
    status, kind, labels, wake and title (``""`` when none) in ``_meta``. A member's
    wake (MAIL-8) is in its description too, as ``GET /agents`` shows it in
    ``wake``."""
    words = " ".join(card.description.split())
    state = (
        card.status if card.wake is None else f"{card.status}, wake {card.wake.state}"
    )
    return Entry(
        f"agents/{card.namespace}/{card.name}",
        name=display(card.namespace, card.name),
        description=f"{card.title} ({state}). {words}".rstrip(),
        mime_type=JSON,
        meta={
            f"{META}/status": card.status,
            f"{META}/kind": card.kind,
            f"{META}/labels": dict(card.labels),
            f"{META}/title": card.given_title,
            f"{META}/wake": None
            if card.wake is None
            else card.wake.model_dump(mode="json"),
        },
    )


def _slug(value: str) -> bool:
    return re.fullmatch(SLUG, value) is not None


async def _changed(hub: Hub, who: Caller, record: TaskRecord) -> None:
    """Ends at the task's next version after ``record``'s, or at ``hub.max_wait``
    (Decided 1, 3). The bus closing (the server stopping) or the task expiring ends it
    too: the read after it answers with the task as it is, or with the plain miss."""

    async def waited() -> None:
        with suppress(WatchStopped, TaskNotFound):
            await hub.wait(
                who.tenant,
                who.agent,
                record.task_id,
                after=record.version,
                timeout=hub.settings.max_wait,
            )

    await answered(waited())


class A2ALibrary(Library):
    """`a2a://`: the agents you can reach, their A2A Agent Cards, your tasks and mail.

    Every read is in the request's tenant and `Hotline-Agents` selection, and a task is
    only its caller's. A miss names nothing: an agent or a task that is absent, in
    another tenant, outside the selection or another caller's reads as plain not
    found. The inbox is a member's, proven by its `Hotline-Member-Key` and
    `Hotline-Member-Token`: to anyone else it is plain not found."""

    scheme = "a2a"
    wait_cap = WAIT_CEILING

    def __init__(
        self,
        hub: Callable[[], Awaitable[Hub]],
        a2a: Callable[[], Awaitable[A2A]] | None,
        mail: Callable[[], Awaitable[Mail]],
    ) -> None:
        self._hub = hub
        self._a2a = a2a
        self._mail = mail

    @collection("agents", name="Agents", description=AGENTS_DESCRIPTION)
    async def agents(self, caller: Any) -> list[Entry]:
        async def listed() -> list[AgentCard]:
            hub = await self._hub()
            who = await scoped(hub)
            return await hub.directory.cards(who.tenant, status="all", scope=who.agents)

        return [agent_entry(card) for card in await answered(listed())]

    @item(
        "agents/{namespace}/{name}",
        name="Agent Card",
        description=CARD_DESCRIPTION,
        mime_type=JSON,
    )
    async def card(self, caller: Any, namespace: str, name: str) -> dict[str, Any]:
        resolve = self._a2a

        async def read() -> dict[str, Any]:
            hub = await self._hub()
            who = await scoped(hub)
            if resolve is None:
                raise NotFound(hints.written(NO_A2A))
            # A part that is no slug names no agent: the directory isn't asked.
            if not (_slug(namespace) and _slug(name)):
                raise NotFound()
            a2a = await resolve()
            found = await a2a.card(
                who.tenant,
                f"{namespace}/{name}",
                base_url=(a2a.settings.public_url or "").rstrip("/"),
                scope=who.agents,
            )
            return found.model_dump(mode="json", by_alias=True, exclude_none=True)

        return await answered(read())

    @item(
        "tasks/{task_id}",
        name="Task",
        description=TASK_DESCRIPTION,
        mime_type=JSON,
        waits="changes",
    )
    async def task(self, caller: Any, task_id: str) -> dict[str, Any]:
        async def read() -> dict[str, Any]:
            hub = await self._hub()
            who = await scoped(hub)
            record = await hub.get(who.tenant, who.agent, task_id)
            via = await via_of(hub, who, record.agent)
            return TaskView.of(record, via=via).model_dump(mode="json")

        return await answered(read())

    async def changes(self, caller: Any, task_id: str) -> Awaitable[None] | None:
        """The task's ``?wait=`` (MCP-18): None for a settled task or a server whose
        ``hub.max_wait`` is 0, which reads at once; else the wait for its next
        version, from the version read here, so no write in between is missed."""

        async def read() -> tuple[Hub, Caller, TaskRecord]:
            hub = await self._hub()
            who = await scoped(hub)
            return hub, who, await hub.get(who.tenant, who.agent, task_id)

        hub, who, record = await answered(read())
        if record.state in SETTLED or hub.settings.max_wait <= 0:
            return None
        return _changed(hub, who, record)

    @collection("inbox", name="Inbox", description=INBOX_DESCRIPTION)
    async def inbox(self, caller: Any) -> list[Entry]:
        async def listed() -> list[dict[str, Any]]:
            hub, mail = await self._hub(), await self._mail()
            who, key = await inbox_key(hub, mail)
            return await mail.peek(who.tenant, key)

        # An entry that is no message is no row, as its read is the plain miss.
        found = [parsed(message) for message in await answered(listed())]
        return [inbox_entry(message) for message in found if message is not None]

    @item(
        "inbox/{message_id}",
        name="Message",
        description=MESSAGE_DESCRIPTION,
        mime_type=JSON,
    )
    async def message(self, caller: Any, message_id: str) -> dict[str, Any]:
        if GRANT.fullmatch(message_id):
            # A one-use read address, not a message (MCP-36): ids never collide.
            return await self._granted(message_id)

        async def read() -> dict[str, Any]:
            # An id no box can hold names no message: the member isn't asked.
            if not MESSAGE_ID.fullmatch(message_id):
                raise NotFound()
            hub, mail = await self._hub(), await self._mail()
            who, key = await inbox_key(hub, mail)
            found = await mail.message(who.tenant, key, message_id)
            if found is None:
                raise NotFound()
            return wired(found)

        return await answered(read())

    @special(
        "inbox/_next",
        name="Next message",
        description=NEXT_DESCRIPTION,
        mime_type=JSON,
        listed=False,
    )
    async def next_message(self, caller: Any) -> dict[str, Any]:
        """The cursor (MCP-32): ``Mail.next`` acks what the last ``_next`` read gave,
        then gives the next message, and the answer names the folder by its index."""

        async def read() -> dict[str, Any]:
            hub, mail = await self._hub(), await self._mail()
            who, key = await inbox_key(hub, mail)
            given, remaining = await mail.next(who.tenant, key)
            return cursor(given, remaining, NEXT)

        return await answered(read())

    async def _granted(self, grant: str) -> dict[str, Any]:
        """A read by a one-use address (MCP-36): the grant is the proof, and the read
        spends it before anything else. Then ``_next``'s read of the member's box,
        whose ``next`` is the following address. A malformed, spent, stale or other
        tenant's grant, or a member that has left, is the plain miss."""

        async def read() -> dict[str, Any]:
            hub, mail = await self._hub(), await self._mail()
            who = await scoped(hub)
            key, following = await mail.redeem(who.tenant, grant)
            given, remaining = await mail.next(who.tenant, key)
            return cursor(given, remaining, f"{INBOX}/{following}")

        return await answered(read())
