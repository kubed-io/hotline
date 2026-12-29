"""The ``a2a://`` resource library (MCP-7, MCP-11, MCP-18, MCP-19, MCP-39, MCP-40):
the directory, the cards, who the caller is (``agents/_me``), the caller's tasks and
the caller's inbox.

``A2ALibrary`` is a kubed-mcp ``Library``: kubed-mcp lists its nodes, renders the
folders' indexes and writes a gateway's prefix into its addresses, so nothing here
prefixes text but ``NO_A2A``, a miss's reason, which kubed-mcp leaves unwritten
(GW-11), and a running task's hint (``hints.still_working``), which kubed-mcp's
idempotent write leaves as it is. A description ``resources/list`` serves is
unwritten too, so it names no absolute address. It holds resolvers, not parts, as
``HotlineVisibility`` does, so registration builds nothing and ``mcp.override`` still
swaps a part.

Each hook reads Hotline's caller (``caller_of()``) and ignores kubed-mcp's, which has
no tenant or selection. A folder read and a completion run none of the server's read
middleware (kubed-io/quick-mcp#202), so ``scoped`` applies the tenant and checks the
selection here, on every hook. Every hook body goes through ``answered``: a miss
names nothing, and a store error's text never leaves it.

A task's ``?wait=`` is its waits hook, ``changes``: the task's bus watch
(``Hub.wait``), after the version the hook read and capped at ``hub.max_wait`` there,
because kubed-mcp's per-class ``wait_cap`` cannot carry a server's config.

The inbox is the caller's own name (MCP-39): ``own_inbox`` reads it, and a caller with
no name gets the plain miss. ``Mail`` reads the inbox, its outcomes first (MAIL-34);
nothing here touches the ``Inbox``. ``next``'s ``?wait=`` is its waits hook,
``arrival``. ``_me`` reads ``Mail.waiting``, never an inbox read, so it keeps no name
live (MAIL-30). ``inbox/_listen`` is an inbox read that answers a one-use WebSocket
address (``Listening.grant``, MCP-43), and only over HTTP: off it there is no server
address to give.
"""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import TYPE_CHECKING, Any, TypeVar

from kubed.mcp import gateway
from kubed.mcp.request import get_http_request
from kubed.mcp.resources import Entry, Library, NotFound, collection, item, special
from kubed.mcp.store import StoreConflict, StoreUnavailable

from ..backends.base import SLUG
from ..backends.sanitize import redact
from ..caller import Caller, caller_of
from ..config import display
from ..domain import (
    TERMINAL_STATES,
    AgentCard,
    HotlineError,
    InvalidRequest,
    NotListener,
    TaskNotFound,
    TaskRecord,
    UnknownAgent,
    WatchStopped,
)
from ..domain.identity import shown_name
from ..domain.selection import is_name_part
from ..hub.records import SETTLED
from ..views import MeView, TaskView
from . import hints
from .tools import STORE_BUSY, STORE_DOWN, via_of

if TYPE_CHECKING:
    from ..a2a.service import A2A
    from ..hub import Hub, Listening, Mail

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
    "<description>'. Read _me in this folder for your own name and how many "
    "messages wait for you."
)
ME_DESCRIPTION = (
    "Who you are: {tenant, name, address, sender, waiting}; name null, and text "
    "saying why, when this connection has no name. Reading it keeps no name live."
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
    "Your mail, oldest first: first up to 100 outcomes of your own sends that no call "
    "returned, each the agent it went to and its end, then up to 100 messages "
    "waiting or taken and not answered, each its sender, task and state, never its "
    "text. "
    "Read a row for one, or next in this folder to take the next one."
)
# For the person who attaches the Inbox, added to its row for every client but
# ``visibility.NO_PROMPTS`` (MCP-46).
CHECK_MAIL = "Run the prompt check-mail to read and answer all of it."
MESSAGE_DESCRIPTION = (
    "One message in your inbox, by its task's id: {id, from, sender, task_id, "
    "conversation_id, text, needs_answer}. Reading it takes nothing; unless "
    "needs_answer is false, answer with send_message(to=<its from>, task_id=<its "
    "task_id>, message=...). An outcome of your own send reads {id, from, task_id, "
    "context_id, state, text}, and needs no answer."
)
NEXT_DESCRIPTION = (
    "Takes your next outcome, else your next waiting message: {message, uri, "
    "waiting}, message null when none is left, waiting how many messages still "
    "wait. ?wait=30 waits up to 30 seconds (at most the server's hub.max_wait) for "
    "one; a fraction is written in ms."
)
LISTEN_DESCRIPTION = (
    "A one-use WebSocket address for your inbox, {url, expires_at}: good for one "
    "minute; give url to your monitor."
)
# A message's address, by its task's id.
INBOX = "a2a://inbox"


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
    except (UnknownAgent, TaskNotFound, NotListener):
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


async def scoped(hub: Hub, read: Caller | None = None) -> Caller:
    """The request's caller (``read``, else ``caller_of()``), owned, its selection
    checked whole when it has items (MCP-23): a folder read and a completion run no
    ``HotlineVisibility``. A bad header or selection, or a covered name's caller that
    isn't its listener (``NotListener``, MAIL-26), raises its refusal, for
    ``answered`` to make the miss."""
    who = await hub.directory.own(caller_of() if read is None else read)
    if who.agents.items is not None:
        await hub.directory.select(who.tenant, who.agents)
    return who


async def own_inbox(hub: Hub) -> Caller:
    """The request's caller, whose own name is the inbox it reads (MCP-39): a caller
    with no name raises the plain miss."""
    who = await scoped(hub)
    if not who.named:
        raise NotFound()
    return who


def inbox_entry(record: TaskRecord, sender: str) -> Entry:
    """One ``a2a://inbox`` row: an open mail task's sender, shown as ``sender``
    (MAIL-24), with the user name it signed in as (MCP-39), its task and state,
    never its text, which only a read of the message gives."""
    state = record.state.value
    wants = "" if record.needs_answer else ", needs no answer"
    signed = "" if record.sender is None else f", signed in as {record.sender.username}"
    return Entry(
        f"inbox/{record.task_id}",
        name=sender,
        description=f"From {sender}{signed} (task {record.task_id}, {state}{wants}).",
        mime_type=JSON,
        meta={
            f"{META}/from": sender,
            f"{META}/task_id": record.task_id,
            f"{META}/conversation_id": record.context_id,
            f"{META}/state": state,
        },
    )


def outcome_entry(record: TaskRecord, agent: str) -> Entry:
    """One ``a2a://inbox`` row of an outcome (MAIL-34): named by the agent the task
    went to, shown as ``agent`` (MAIL-24), with its end, never its text."""
    state = record.state.value
    return Entry(
        f"inbox/{record.task_id}",
        name=agent,
        description=f"Outcome from {agent} (task {record.task_id}, {state}).",
        mime_type=JSON,
        meta={
            f"{META}/from": agent,
            f"{META}/task_id": record.task_id,
            f"{META}/context_id": record.context_id,
            f"{META}/state": state,
        },
    )


def agent_entry(card: AgentCard) -> Entry:
    """One ``a2a://agents`` row (Decided 8): named by the address ``to`` takes, its
    status, kind and title (``""`` when none) in ``_meta``."""
    words = " ".join(card.description.split())
    return Entry(
        f"agents/{card.namespace}/{card.name}",
        name=display(card.namespace, card.name),
        description=f"{card.title} ({card.status}). {words}".rstrip(),
        mime_type=JSON,
        meta={
            f"{META}/status": card.status,
            f"{META}/kind": card.kind,
            f"{META}/title": card.given_title,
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
    found. The inbox is the caller's own name, `Hotline-Agent`: a connection with no
    name, and any other name, reads it as plain not found."""

    scheme = "a2a"
    wait_cap = WAIT_CEILING

    def __init__(
        self,
        hub: Callable[[], Awaitable[Hub]],
        a2a: Callable[[], Awaitable[A2A]] | None,
        mail: Callable[[], Awaitable[Mail]],
        listening: Callable[[], Awaitable[Listening]],
    ) -> None:
        self._hub = hub
        self._a2a = a2a
        self._mail = mail
        self._listening = listening

    @collection("agents", name="Agents", description=AGENTS_DESCRIPTION)
    async def agents(self, caller: Any) -> list[Entry]:
        async def listed() -> list[AgentCard]:
            hub = await self._hub()
            who = await scoped(hub)
            return await hub.directory.cards(who.tenant, status="all", scope=who.agents)

        return [agent_entry(card) for card in await answered(listed())]

    @special(
        "agents/_me",
        name="Who am I",
        description=ME_DESCRIPTION,
        mime_type=JSON,
        listed=False,
    )
    async def me(self, caller: Any) -> dict[str, Any]:
        """Who the caller is (MCP-40): ``Mail.waiting`` and no inbox read, so the
        read keeps no name live (MAIL-30). A caller with no name reads nothing from
        the store."""

        async def read() -> dict[str, Any]:
            hub = await self._hub()
            asked = caller_of()
            try:
                who, unnamed = await scoped(hub, asked), None
            except NotListener as refused:
                # MAIL-26: as a caller with no name, with the covered name's words.
                who, unnamed = asked, str(refused)
            name, shown, waiting = None, None, 0
            if who.named and unnamed is None:
                name = shown_name(who.agent)
                shown = (await hub.shown(who.tenant, who.agent))[who.agent]
                waiting = await (await self._mail()).waiting(who.tenant, who.agent)
            view = MeView.of(
                tenant=who.tenant,
                name=name,
                address=shown,
                sender=who.sender,
                waiting=waiting,
                **({} if unnamed is None else {"unnamed": unnamed}),
            )
            return view.model_dump(mode="json", exclude_unset=True)

        return await answered(read())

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
            # A part that is no slug names no agent: the directory isn't asked. The
            # name may be a full address's (MAIL-25).
            if not (_slug(namespace) and is_name_part(name)):
                raise NotFound()
            a2a = await resolve()
            found = await a2a.card(
                who.tenant,
                f"{namespace}/{name}",
                base_url=(a2a.settings.public_url or "").rstrip("/"),
                scope=who.agents,
                caller=who.agent,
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
            shown = await hub.shown(who.tenant, record.agent)
            view = TaskView.of(record, agent=shown[record.agent], via=via)
            shown_view = hints.still_working(view, needs_answer=record.needs_answer)
            return shown_view.model_dump(mode="json")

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
        async def listed() -> list[Entry]:
            hub, mail = await self._hub(), await self._mail()
            who = await own_inbox(hub)
            found = await mail.listing(who.tenant, who.agent)
            # An outcome is from its agent, a message from its sender (MAIL-24).
            ends = {r.task_id for r in found if r.state in TERMINAL_STATES}
            named = [r.agent if r.task_id in ends else r.caller for r in found]
            shown = await hub.shown(who.tenant, *named)
            return [
                outcome_entry(r, shown[n])
                if r.task_id in ends
                else inbox_entry(r, shown[n])
                for r, n in zip(found, named, strict=True)
            ]

        return await answered(listed())

    @item(
        "inbox/{message_id}",
        name="Message",
        description=MESSAGE_DESCRIPTION,
        mime_type=JSON,
    )
    async def message(self, caller: Any, message_id: str) -> dict[str, Any]:
        async def read() -> dict[str, Any]:
            hub, mail = await self._hub(), await self._mail()
            who = await own_inbox(hub)
            found = await mail.message(who.tenant, who.agent, message_id)
            if found is None:
                raise NotFound()
            return found.model_dump(mode="json", by_alias=True)

        return await answered(read())

    @special(
        "inbox/_listen",
        name="Listen",
        description=LISTEN_DESCRIPTION,
        mime_type=JSON,
        listed=False,
    )
    async def listen(self, caller: Any) -> dict[str, Any]:
        """A one-use WebSocket address for the caller's own inbox (MCP-43), in the
        server's public base; the grant keeps the request's prefix for the socket's
        frames. It is an inbox read, so it keeps the name live (MAIL-30). Read off
        HTTP (stdio), it is the plain miss: there is no address to give."""

        async def read() -> dict[str, Any]:
            hub = await self._hub()
            who = await own_inbox(hub)
            try:
                request = get_http_request()
            except RuntimeError:
                raise NotFound() from None
            address = await (await self._listening()).grant(
                who.tenant,
                who.agent,
                prefix=gateway.prefix(),
                base=str(request.base_url),
            )
            return address.model_dump(mode="json")

        return await answered(read())

    @item(
        "inbox/next",
        name="Next message",
        description=NEXT_DESCRIPTION,
        mime_type=JSON,
        waits="arrival",
    )
    async def next_message(self, caller: Any) -> dict[str, Any]:
        """Takes the next outcome, else the next waiting message (MAIL-28, MAIL-34).
        ``uri`` is its own address, which kubed-mcp writes in the request's prefix
        with the rest of the read's text."""

        async def read() -> dict[str, Any]:
            hub, mail = await self._hub(), await self._mail()
            who = await own_inbox(hub)
            given, waiting = await mail.next(who.tenant, who.agent)
            if given is None:
                return {"message": None, "uri": None, "waiting": waiting}
            return {
                "message": given.model_dump(mode="json", by_alias=True),
                "uri": f"{INBOX}/{given.task_id}",
                "waiting": waiting,
            }

        return await answered(read())

    async def arrival(self, caller: Any) -> Awaitable[None] | None:
        """``next``'s ``?wait=`` (MCP-39): None for a caller with no name, a server
        whose ``hub.max_wait`` is 0, or an inbox where a message already waits or an
        outcome is listed (MAIL-34), which reads at once; else ``Mail.arrival``'s
        wait, its failures answered as the read's own."""

        async def read() -> Awaitable[None] | None:
            hub, mail = await self._hub(), await self._mail()
            who = await scoped(hub)
            if not who.named:
                return None
            return await mail.arrival(who.tenant, who.agent)

        waiting = await answered(read())
        return None if waiting is None else answered(waiting)
