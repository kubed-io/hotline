"""The directory: every agent a caller can reach, as cards (DOM-1 to DOM-3).

The configured agents, then the inboxes (MAIL-23). Reading it is async, and nothing else
builds a card.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from typing import TYPE_CHECKING, Literal

from kubed.mcp.auth import OidcSettings

from ..backends import AgentEntry, BackendRegistry
from ..backends.base import SLUG
from ..config import MailSettings, address, canonical, display, lasting
from ..domain import (
    EVERY,
    NO_NAMES,
    NOT_LISTENER,
    AgentCapabilities,
    AgentCard,
    AgentOffline,
    AgentSkill,
    AgentStatus,
    AgentTool,
    InvalidSelection,
    NotAccepted,
    NotListener,
    Selection,
    SelectionItem,
    UnknownAgent,
    accepts_of,
)
from ..domain.identity import listener_part, parts, plain
from ..notifiers.registry import NotifierRegistry
from .inboxes import Inboxes

if TYPE_CHECKING:
    from ..caller import Caller

logger = logging.getLogger(__name__)

# The unknown-agent refusal with no selection (MCP-9), in Words' placeholders.
UNKNOWN_AGENT = "Unknown agent '{agent}'. Available agents: {listed}. {unlisted}"
# Under a selection, which lists the selected inboxes (MCP-24).
UNKNOWN_SELECTED = (
    "Unknown agent '{agent}'. Available agents in this session's Hotline-Agents "
    "selection: {listed}. {inspect} to inspect."
)

# The most live agents the unknown-agent refusal names (BCK-39): a catalog may list
# hundreds.
LIVE_LISTED = 20

# MAIL-25's refusal of a plain name that names several inboxes, in Words'
# placeholders: ``listed`` is their shown full addresses (MAIL-24).
SHARED = "'{agent}' names several inboxes. Send to one of: {listed}."

# An inbox card's description (MAIL-23): ``time`` is ``mail.answer_timeout``.
INBOX = "An inbox; mail waits {time} to be read."

# The longest name a tool may have.
MAX_TOOL = 64

# Hotline's own tools and kubed-mcp's resource tools the agents mode lists (MCP-4):
# an agent tool of one of these names is left out (MCP-25).
OWN_TOOLS = frozenset(
    {"send_message", "cancel_task", "list_resources", "read_resource"}
)


class Directory:
    def __init__(
        self,
        backends: BackendRegistry,
        inboxes: Inboxes,
        notifiers: NotifierRegistry,
        oidc: OidcSettings,
        mail: MailSettings,
    ) -> None:
        self._backends = backends
        self._inboxes = inboxes
        self._notifiers = notifiers
        self._oidc = oidc.issuer is not None
        self._waits = lasting(mail.answer_timeout)

    @staticmethod
    def inbox_card(
        inbox: str, live: bool, shown: str | None = None, *, waits: str
    ) -> AgentCard:
        """The card of the inbox of the identity ``inbox`` (MAIL-23, DOM-1), under
        ``shown``, what is shown for it (MAIL-24; its plain name when not given): a
        ``mail`` skill, as mail is all an inbox takes; ``online`` while it is live.
        ``waits`` is how long its mail waits to be read (``lasting``)."""
        namespace, name = address(shown or plain(inbox))
        description = INBOX.format(time=waits)
        return AgentCard(
            namespace=namespace,
            name=name,
            title=name,
            description=description,
            kind="inbox",
            status="online" if live else "offline",
            skills=[AgentSkill(id="mail", name=name, description=description)],
            capabilities=AgentCapabilities(
                streaming=True, multi_turn=True, approvals=False
            ),
            inbox=canonical(inbox),
        )

    async def _inbox_cards(self, tenant: str, inboxes: list[str]) -> list[AgentCard]:
        """The cards of ``inboxes``, with their liveness, in their order."""
        if not inboxes:
            return []
        live = await self._inboxes.live(tenant, inboxes)
        shown = await self._inboxes.shown(tenant, inboxes)
        return [
            self.inbox_card(inbox, up, shown[inbox], waits=self._waits)
            for inbox, up in zip(inboxes, live, strict=True)
        ]

    async def _reaches(self, tenant: str, namespace: str, name: str) -> list[str]:
        """The inboxes a name an exact item or a lookup gives has: its plain one when a
        notifier covers it (MAIL-41), else the identities of those that exist. A
        configured agent's name, a claimed namespace's (MAIL-42), the two no names
        (``NO_NAMES``, MCP-41) and anything
        not a slug have none, and ask no store."""
        if not (re.fullmatch(SLUG, namespace) and re.fullmatch(SLUG, name)):
            return []
        where = f"{namespace}/{name}"
        if where in NO_NAMES or self._backends.has_no_inbox(where):
            return []
        if self._notifiers.covers(namespace, name):
            return [where]
        return await self._inboxes.named(tenant, where)

    async def own(self, caller: Caller) -> Caller:
        """The caller as it acts: under a name a notifier covers, its plain name, one
        caller whatever its client (MAIL-26, AUTH-3); else as it is. Coverage is asked
        of the plain name, never of the identity. The one check of a covered name,
        called once per door.

        Raises:
            NotListener: with OIDC on, a signed-in caller's subject is no covering
                entry's ``listener``; the admin is refused as anyone else, unless
                ``listener`` is ``admin``.
        """
        if not caller.named:
            return caller
        where = address(caller.name)
        if not self._notifiers.covers(*where):
            return caller
        if not self.listens(caller.name, caller.subject):
            raise NotListener(NOT_LISTENER)
        return caller.model_copy(update={"agent": caller.name})

    def listens(self, name: str, subject: str) -> bool:
        """Whether the subject part ``subject`` (STA-1) is the listener of the plain
        ``name`` (MAIL-26, CFG-19): a covering entry's ``listener`` names it
        (``listener_part``), never by user name. The one listener test, of ``own``
        and a refusal (MAIL-35)."""
        # Without OIDC, or with no sign-in (stdio, AUTH-1, an empty subject part),
        # every caller is the listener: over HTTP with OIDC on, an unsigned request
        # is a 401 first. Only ``anonymous`` has an empty part while kubed-mcp's
        # ``Principal.kind`` is anonymous, token or oidc; a new signed-in kind needs
        # its own part (``identity._SIGNED_IN``), or it would pass here.
        if not self._oidc or not subject:
            return True
        listeners = self._notifiers.listeners(*address(name))
        return subject in {listener_part(listener) for listener in listeners}

    async def resolve(
        self,
        tenant: str,
        to: str,
        *,
        caller: str | None = None,
        scope: Selection = EVERY,
    ) -> str:
        """The identity ``to`` names (MAIL-25): a configured agent's address, a no
        name and a covered name are their plain one; a full address is the inbox whose
        own full address it is (MAIL-24); a plain name is its only inbox, or, of
        several, the one of ``caller``'s (an identity) subject when that subject has
        exactly one; a plain name with none is itself, for ``card`` to judge.
        Under a selection a plain name counts only the inboxes ``scope`` reaches
        (MCP-24); otherwise ``scope`` only words a refusal (``unknown``).

        Raises:
            UnknownAgent: a full address that names no inbox, or a plain name of
                several inboxes that ``caller`` doesn't settle (``SHARED``).
        """
        name, at, _ = to.partition("@")
        namespace, bare = address(name)
        slugs = bool(re.fullmatch(SLUG, namespace) and re.fullmatch(SLUG, bare))
        if at:
            found = await self._reaches(tenant, namespace, bare) if slugs else []
            fulls = await self._inboxes.full(tenant, found)
            wanted = canonical(to)
            for identity in found:
                if canonical(fulls[identity]) == wanted:
                    return identity
            raise await self.unknown(tenant, to, scope, caller=caller)
        found = await self._reaches(tenant, namespace, bare) if slugs else []
        if found and scope.items is not None:
            # Only the inboxes the selection shows count (MCP-24), as ``_given``
            # matches them.
            fulls = await self._inboxes.full(tenant, found)
            found = [
                i
                for i in found
                if scope.matches(*address(plain(i)), canonical(fulls[i]))
            ]
        if len(found) <= 1:
            return found[0] if found else canonical(to)
        subject = None if caller is None else parts(caller).subject
        mine = [i for i in found if subject is not None and parts(i).subject == subject]
        if len(mine) == 1:
            return mine[0]
        shown = await self._inboxes.shown(tenant, found)
        raise UnknownAgent.worded(
            SHARED,
            agent=display(namespace, bare),
            listed=", ".join(shown[i] for i in found),
        )

    def _card(self, entry: AgentEntry) -> AgentCard:
        """One configured agent's card (DOM-1 to DOM-3). Builds no backend. An agent
        that is disabled or unresolved (CFG-23) is ``offline``; an unresolved one's
        ``kind`` and ``stream`` are its backends entry's."""
        named = (entry.name, entry.namespace)
        resolved = self._backends.is_resolved(*named)
        config = (
            self._backends.resolved(*named)
            if resolved
            else self._backends.entry(entry.backend)[0]
        )
        kind = self._backends.kind(*named)
        title = entry.title or entry.name
        skills = entry.skills or [
            AgentSkill(id="default", name=title, description=entry.description)
        ]
        fields = type(config).model_fields
        return AgentCard(
            namespace=entry.namespace,
            name=entry.name,
            title=title,
            description=entry.description,
            kind=config.kind,
            status="online" if entry.enabled and resolved else "offline",
            skills=list(skills),
            capabilities=kind.capabilities.model_copy(update={"streaming": True}),
            accepts=entry.accepts,
            given_title=title,
            metadata=(
                {"backend_streaming": config.stream} if "stream" in fields else {}
            ),
        )

    async def _chosen(
        self, tenant: str, scope: Selection, *, inboxes: bool = True
    ) -> tuple[list[tuple[AgentCard, list[SelectionItem]]], dict[str, str]]:
        """The candidates ``scope`` selects, each with the items that select it, in
        item order (MCP-23, MCP-24), and each inbox's canonical full address by
        identity. With no selection, only the configured and live agents, and no
        item. With items: those agents in ``agents_in``'s order, then the tenant's
        inboxes, most recently kept first, whatever their liveness; then the inbox of
        each exact item that is neither and has one, or that a notifier covers
        (MAIL-41). A glob reaches only the inboxes there are. A full address matches
        an inbox by its own full address, never the shown one (MAIL-25)."""
        configured = list(self._backends.agents_in(tenant))
        cards = list(map(self._card, configured))
        if scope.items is None:
            return [(card, []) for card in cards], {}
        if not inboxes:
            return _given([(card, list(scope.items)) for card in cards], {}), {}
        cards += await self._inbox_cards(tenant, await self._inboxes.listing(tenant))
        candidates = [(card, list(scope.items)) for card in cards]
        known = {_plain(c) for c in cards}
        reached: dict[tuple[str, str], list[SelectionItem]] = {}
        for item in scope.items:
            if item.name is None:
                continue
            where = address(item.name)
            if where in reached:
                reached[where].append(item)
            elif where not in known:
                reached[where] = [item]
        for where, items in reached.items():
            found = await self._reaches(tenant, *where)
            candidates += [
                (card, items) for card in await self._inbox_cards(tenant, found)
            ]
        found = [card.inbox for card, _ in candidates if card.inbox is not None]
        fulls = {
            identity: canonical(full)
            for identity, full in (await self._inboxes.full(tenant, found)).items()
        }
        return _given(candidates, fulls), fulls

    async def _candidates(
        self, tenant: str, scope: Selection, *, inboxes: bool = True
    ) -> list[AgentCard]:
        """The cards ``scope`` selects (``_chosen``), without their items. Under a
        selection, an agent ``select`` leaves out of the listing (its tool is over 64
        characters or one of Hotline's own) is out here too (MCP-25). A clash is not
        refused here: only ``select`` refuses one, and a door that must (MCP-23) calls
        it first."""
        chosen, _ = await self._chosen(tenant, scope, inboxes=inboxes)
        if scope.items is None:
            return [card for card, _ in chosen]
        listed = {i for i, _, _ in self._named(chosen, strict=False)}
        return [card for i, (card, _) in enumerate(chosen) if i in listed]

    async def select(self, tenant: str, scope: Selection) -> list[AgentTool]:
        """The agents ``scope`` selects, each as a tool, configured agents first
        (MCP-23 to MCP-25). Whatever their status counts. With no selection, the
        configured agents only, no live one (BCK-39); any item reaches the live
        agents it selects and the inboxes too.

        A tool is its alias, else its name; an inbox shown by its full address, that
        address with ``/`` written ``__`` and ``@`` and ``.`` written ``_`` (MCP-25).
        A non-aliased tool another shares a name with, or that an alias takes, is
        ``<namespace>__<name>`` when a glob gives it, so an inbox appearing never
        breaks a selection. An inbox's tool sends to its full address (MCP-26).

        Raises:
            InvalidSelection: two items name one agent's tool differently, or two
                exact items give two agents one tool name.
        """
        chosen, fulls = await self._chosen(tenant, scope)
        if scope.items is None:
            claimed = self._backends.claimed
            chosen = [given for given in chosen if given[0].namespace not in claimed]
        tools = []
        for i, tool, _ in self._named(chosen, strict=True):
            card = chosen[i][0]
            to = fulls.get(card.inbox or "") or f"{card.namespace}/{card.name}"
            tools.append(AgentTool(tool=tool, card=card, to=to))
        return tools

    @staticmethod
    def _named(
        chosen: list[tuple[AgentCard, list[SelectionItem]]], *, strict: bool
    ) -> list[tuple[int, str, SelectionItem | None]]:
        """Each listed agent's index in ``chosen``, tool name and giving item. An
        agent whose tool is over 64 characters, or is one of Hotline's own
        (``OWN_TOOLS``), is left out (MCP-25). ``strict`` refuses the clashes
        ``select`` documents, and logs what it leaves out; otherwise the first alias
        and first giver stand."""
        aliases: dict[int, SelectionItem] = {}
        for i, (card, given) in enumerate(chosen):
            for item in given:
                if item.alias is None:
                    continue
                other = aliases.get(i)
                if strict and other is not None and other.alias != item.alias:
                    shown = display(card.namespace, card.name)
                    raise InvalidSelection(
                        f"Hotline-Agents {item.named()} names '{shown}' again as "
                        f"'{item.alias}'; it is '{other.alias}' already."
                    )
                aliases.setdefault(i, item)
        taken = {item.alias for item in aliases.values()}
        # Agents share a name when their tool names are equal (MCP-25).
        shared = Counter(
            _tool(card) for i, (card, _) in enumerate(chosen) if i not in aliases
        )
        # Each tool name, with the item that gives it (None for every agent). An
        # exact item gives its agent's name whatever else shares it.
        tools: list[tuple[int, str, SelectionItem | None]] = []
        for i, (card, given) in enumerate(chosen):
            giver = aliases.get(i) or next(
                (g for g in given if g.exact), given[0] if given else None
            )
            name = _tool(card)
            if i in aliases:
                tool = aliases[i].alias or name
            elif (shared[name] > 1 or name in taken) and (
                giver is None or giver.exact is None
            ):
                tool = f"{card.namespace}__{_written(card.name)}"
            else:
                tool = name
            if i not in aliases and (len(tool) > MAX_TOOL or tool in OWN_TOOLS):
                if strict:
                    _left_out(card, tool)
                continue
            tools.append((i, tool, giver))
        if strict:
            given_by: dict[str, SelectionItem | None] = {}
            for _, tool, giver in sorted(
                tools, key=lambda t: (t[2].position if t[2] else 0, t[0])
            ):
                if tool in given_by:
                    first = given_by[tool]
                    if giver is not None and first is not None:
                        raise InvalidSelection(
                            f"Hotline-Agents {giver.named()} gives the tool name "
                            f"'{tool}', which {first.named()} gives too."
                        )
                given_by.setdefault(tool, giver)
        return tools

    async def _accepting(
        self, tenant: str, cards: list[AgentCard], caller: str
    ) -> list[AgentCard]:
        """The cards whose ``accepts`` take ``caller`` (an identity), by its plain
        address, or by its own full address (``Inboxes.full``, MAIL-25), read only
        when a card has ``accepts`` (TNT-12, TNT-13)."""
        if all(card.accepts is None for card in cards):
            return cards
        namespace, name = address(plain(caller))
        full = canonical((await self._inboxes.full(tenant, [caller]))[caller])
        return [
            card
            for card in cards
            if card.accepts is None
            or accepts_of(card.accepts).matches(namespace, name, full)
        ]

    async def unknown(
        self,
        tenant: str,
        agent: str,
        scope: Selection,
        *,
        caller: str | None = None,
        error: type[UnknownAgent] = UnknownAgent,
    ) -> UnknownAgent:
        """The refusal for an address outside the directory, or outside ``scope``
        (MCP-9, MCP-24). The one place that writes its text. For a ``caller``, the
        agents it lists leave out those whose ``accepts`` refuse it (TNT-13), so a
        refusal and a ghost list the same agents. Of the live agents it lists only
        the first ``LIVE_LISTED``, then how many more there are (BCK-39)."""
        shown = display(*address(agent))
        # Under a selection, the selected inboxes are agents too (MCP-24).
        cards = await self.cards(tenant, scope=scope, inboxes=scope.items is not None)
        if caller is not None:
            cards = await self._accepting(tenant, cards, caller)
        claimed = self._backends.claimed
        named: list[AgentCard] = []
        live = 0
        for card in cards:
            if card.namespace in claimed:
                live += 1
                if live > LIVE_LISTED:
                    continue
            named.append(card)
        online = [display(card.namespace, card.name) for card in named]
        listed = ", ".join(online) or "none"
        if live > LIVE_LISTED:
            listed += f" and {live - LIVE_LISTED} more"
        template = UNKNOWN_AGENT if scope.items is None else UNKNOWN_SELECTED
        return error.worded(template, agent=shown, listed=listed)

    async def cards(
        self,
        tenant: str,
        *,
        status: AgentStatus | Literal["all"] = "online",
        kind: str | None = None,
        scope: Selection = EVERY,
        namespace: str | None = None,
        inboxes: bool = True,
        live: bool = True,
    ) -> list[AgentCard]:
        """The cards that match: the configured agents in config order, then the live
        ones (BCK-39), then the inboxes, most recently kept first. A ``scope`` with
        items selects among them (a covered name too, when an exact item names it);
        ``inboxes=False`` leaves every inbox out, and ``live=False`` every live
        agent. Only ``namespace``'s are kept when it is given."""
        cards = await self._candidates(tenant, scope, inboxes=inboxes)
        if inboxes and scope.items is None and kind in (None, "inbox"):
            cards += await self._inbox_cards(
                tenant, await self._inboxes.listing(tenant)
            )
        claimed = frozenset() if live else self._backends.claimed
        return [
            card
            for card in cards
            if status in ("all", card.status)
            and kind in (None, card.kind)
            and namespace in (None, card.namespace)
            and card.namespace not in claimed
        ]

    async def card(
        self,
        tenant: str,
        agent: str,
        *,
        scope: Selection = EVERY,
        caller: str | None = None,
    ) -> AgentCard:
        """The card of the agent at the address ``agent``, resolved first
        (``resolve``); a bare name is in ``default``. With no selection, a name's
        inbox is found whether or not the index lists it, and so is a name a notifier
        covers. ``caller`` (an identity) settles a shared plain name and words the
        refusal (``unknown``): the card is returned whoever asks, so discovery is not
        narrowed by ``accepts``.

        Raises:
            UnknownAgent: nothing in the directory, or in ``scope``, has that
                address.
        """
        target = await self.resolve(tenant, agent, caller=caller, scope=scope)
        where = address(plain(target))
        for card in await self._candidates(tenant, scope):
            if card.inbox == target or (
                card.inbox is None and (card.namespace, card.name) == where
            ):
                return card
        if scope.items is None and target in await self._reaches(tenant, *where):
            [card] = await self._inbox_cards(tenant, [target])
            return card
        raise await self.unknown(tenant, agent, scope, caller=caller)

    async def require(
        self,
        tenant: str,
        agent: str,
        *,
        scope: Selection = EVERY,
        caller: str | None = None,
    ) -> AgentCard:
        """``card(agent)``, for an agent that must take a message now (MCP-9). An
        inbox takes mail whether or not it is live (MAIL-23), so only a configured
        agent can be offline here.

        With a ``caller``, an agent whose ``accepts`` leave it out is refused as
        ``NotAccepted``, with the text of an agent that is not there (TNT-13). That
        comes before the offline check, so a disabled agent does not tell.

        Raises:
            UnknownAgent: as ``card``; its text lists the agents there are.
            NotAccepted: the agent's ``accepts`` refuse ``caller``.
            AgentOffline: a configured agent is disabled.
        """
        card = await self.card(tenant, agent, scope=scope, caller=caller)
        if caller is not None and not await self._accepting(tenant, [card], caller):
            raise await self.unknown(
                tenant, agent, scope, caller=caller, error=NotAccepted
            )
        return self.online(card)

    @staticmethod
    def online(card: AgentCard) -> AgentCard:
        """``card``, unless it is a disabled configured agent: an inbox takes mail
        whether or not it is live (MAIL-23).

        Raises:
            AgentOffline: a configured agent is disabled.
        """
        if card.status == "offline" and card.kind != "inbox":
            raise AgentOffline(
                f"Agent '{display(card.namespace, card.name)}' is currently offline."
            )
        return card


def _plain(card: AgentCard) -> tuple[str, str]:
    """The ``(namespace, name)`` a card is selected and named by: an inbox's plain
    name, whatever it is shown as (MAIL-25)."""
    return address(plain(card.inbox)) if card.inbox else (card.namespace, card.name)


def _written(name: str) -> str:
    """A shown name part as a tool name: ``@`` and ``.`` written ``_`` (MCP-25)."""
    return name.replace("@", "_").replace(".", "_")


def _tool(card: AgentCard) -> str:
    """The tool name a card is given before any clash (MCP-25): an inbox shown by its
    full address is named by that address, ``/`` written ``__``; any other agent by
    its name."""
    if "@" not in card.name:
        return card.name
    return _written(display(card.namespace, card.name).replace("/", "__"))


def _given(
    candidates: list[tuple[AgentCard, list[SelectionItem]]], fulls: dict[str, str]
) -> list[tuple[AgentCard, list[SelectionItem]]]:
    """Each candidate with the items that match it, ``fulls`` giving an inbox's
    canonical full address (MAIL-25); one no item matches is dropped."""
    chosen = []
    for card, items in candidates:
        full = fulls.get(card.inbox) if card.inbox else None
        given = [item for item in items if item.matches(*_plain(card), full)]
        if given:
            chosen.append((card, given))
    return chosen


def _left_out(card: AgentCard, tool: str) -> None:
    """Logs an agent ``Directory._named`` leaves out (MCP-25). Hotline's own tool
    names have one ``_``, so an inbox that takes one shows no user part; one over 64
    characters is named by its plain name, as its user part may be a ``sub``."""
    shown = display(card.namespace, card.name)
    if tool in OWN_TOOLS:
        logger.warning(
            "agent %s's tool would be %s, one of Hotline's own: give it an alias in "
            "Hotline-Agents",
            shown,
            tool,
        )
    elif "@" in card.name:
        logger.warning(
            "an inbox of %s has a tool name over 64 characters: give it an alias in "
            "Hotline-Agents",
            display(*_plain(card)),
        )
    else:
        # Only a rename passes 64 characters: names are slugs (CFG-8).
        logger.warning(
            "agent %s shares its name with another selected agent, and %s is over "
            "64 characters: give it an alias in Hotline-Agents",
            shown,
            tool,
        )
