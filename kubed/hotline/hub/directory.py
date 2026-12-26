"""The directory: every agent a caller can reach, as cards (DOM-1 to DOM-3).

The configured agents, then the inboxes (MAIL-23). Reading it is async, and nothing else
builds a card.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from typing import Literal

from ..backends import AgentEntry, BackendRegistry
from ..backends.base import SLUG
from ..config import address, display
from ..domain import (
    EVERY,
    MEMBER_TOOLS,
    AgentCapabilities,
    AgentCard,
    AgentOffline,
    AgentSkill,
    AgentStatus,
    AgentTool,
    InvalidSelection,
    NotAccepted,
    Selection,
    SelectionItem,
    UnknownAgent,
    accepts_of,
)
from ..notifiers.registry import NotifierRegistry
from .inboxes import Inboxes

logger = logging.getLogger(__name__)

# The unknown-agent refusal, in Words' placeholders.
UNKNOWN_AGENT = "Unknown agent '{agent}'. {where}: {listed}. {inspect} to inspect."

# An inbox card's description (MAIL-23).
INBOX = "An inbox; mail to it waits until it is read."

# The longest name a tool may have.
MAX_TOOL = 64


class Directory:
    def __init__(
        self, backends: BackendRegistry, inboxes: Inboxes, notifiers: NotifierRegistry
    ) -> None:
        self._backends = backends
        self._inboxes = inboxes
        self._notifiers = notifiers

    @staticmethod
    def inbox_card(inbox: str, live: bool) -> AgentCard:
        """An inbox's card (MAIL-23, DOM-1): a ``mail`` skill, as mail is all an
        inbox takes; ``online`` while it is live."""
        namespace, name = address(inbox)
        return AgentCard(
            namespace=namespace,
            name=name,
            title=name,
            description=INBOX,
            kind="inbox",
            status="online" if live else "offline",
            skills=[AgentSkill(id="mail", name=name, description=INBOX)],
            capabilities=AgentCapabilities(
                streaming=True, multi_turn=True, approvals=False
            ),
        )

    async def _inbox_cards(self, tenant: str, inboxes: list[str]) -> list[AgentCard]:
        """The cards of ``inboxes``, with their liveness, in their order."""
        if not inboxes:
            return []
        live = await self._inboxes.live(tenant, inboxes)
        return list(map(self.inbox_card, inboxes, live))

    async def _index(self, tenant: str) -> list[str]:
        """The tenant's inboxes (``Inboxes.listing``) less any named ``join`` or
        ``leave``: no agent has a membership tool's name (MCP-4)."""
        listed = await self._inboxes.listing(tenant)
        return [a for a in listed if address(a)[1] not in MEMBER_TOOLS]

    async def _reaches(self, tenant: str, namespace: str, name: str) -> bool:
        """Whether a name an exact item or a lookup gives has an inbox: one that
        exists, or one a notifier covers (MAIL-41). A configured agent's name, a
        membership tool's and anything not a slug has none, and asks no store."""
        if not (re.fullmatch(SLUG, namespace) and re.fullmatch(SLUG, name)):
            return False
        if name in MEMBER_TOOLS or f"{namespace}/{name}" in self._backends.addresses:
            return False
        return self._notifiers.covers(namespace, name) or await self._inboxes.exists(
            tenant, f"{namespace}/{name}"
        )

    def _card(self, entry: AgentEntry) -> AgentCard:
        """One configured agent's card (DOM-1 to DOM-3). Builds no backend."""
        resolved = self._backends.resolved(entry.name, entry.namespace)
        kind = self._backends.kind(entry.name, entry.namespace)
        title = entry.title or entry.name
        skills = entry.skills or [
            AgentSkill(id="default", name=title, description=entry.description)
        ]
        fields = type(resolved).model_fields
        return AgentCard(
            namespace=entry.namespace,
            name=entry.name,
            title=title,
            description=entry.description,
            kind=resolved.kind,
            status="online" if entry.enabled else "offline",
            skills=list(skills),
            capabilities=kind.capabilities.model_copy(update={"streaming": True}),
            accepts=entry.accepts,
            given_title=title,
            metadata=(
                {"backend_streaming": resolved.stream} if "stream" in fields else {}
            ),
        )

    async def _chosen(
        self, tenant: str, scope: Selection, *, inboxes: bool = True
    ) -> list[tuple[AgentCard, list[SelectionItem]]]:
        """The candidates ``scope`` selects, each with the items that select it, in
        item order (MCP-23, MCP-24). With no selection, only the configured agents,
        and no item. With items: the configured agents in config order, then the
        tenant's inboxes, most recently kept first, whatever their liveness; then the
        inbox of each exact item that is neither and has one, or that a notifier
        covers (MAIL-41). A glob reaches only the inboxes there are."""
        configured = list(self._backends.agents_in(tenant))
        cards = list(map(self._card, configured))
        if scope.items is None:
            return [(card, []) for card in cards]
        if inboxes:
            cards += await self._inbox_cards(tenant, await self._index(tenant))
        chosen = []
        for card in cards:
            given = [
                item for item in scope.items if item.matches(card.namespace, card.name)
            ]
            if given:
                chosen.append((card, given))
        if not inboxes:
            return chosen
        known = {(c.namespace, c.name) for c in cards}
        reached: dict[tuple[str, str], list[SelectionItem]] = {}
        for item in scope.items:
            if item.exact is None:
                continue
            where = address(item.exact)
            if where in reached:
                reached[where].append(item)
            elif where not in known and await self._reaches(tenant, *where):
                reached[where] = [item]
        extra = await self._inbox_cards(tenant, ["/".join(w) for w in reached])
        chosen += list(zip(extra, reached.values(), strict=True))
        return chosen

    async def _candidates(
        self, tenant: str, scope: Selection, *, inboxes: bool = True
    ) -> list[AgentCard]:
        """The cards ``scope`` selects (``_chosen``), without their items. Under a
        selection, an agent ``select`` leaves out of the listing (its renamed tool is
        over 64 characters) is out here too (MCP-25). A clash is not refused here:
        only ``select`` refuses one, and a door that must (MCP-23) calls it first."""
        chosen = await self._chosen(tenant, scope, inboxes=inboxes)
        if scope.items is None:
            return [card for card, _ in chosen]
        listed = {i for i, _, _ in self._named(chosen, strict=False)}
        return [card for i, (card, _) in enumerate(chosen) if i in listed]

    async def select(self, tenant: str, scope: Selection) -> list[AgentTool]:
        """The agents ``scope`` selects, each as a tool, configured agents first
        (MCP-23 to MCP-25). Whatever their status counts. With no selection, the
        configured agents only; any item reaches the inboxes too.

        A tool is its alias, else its name. A non-aliased tool another shares a name
        with, or that an alias takes, is ``<namespace>__<name>`` when a glob gives it,
        so an inbox appearing never breaks a selection.

        Raises:
            InvalidSelection: two items name one agent's tool differently, or two
                exact items give two agents one tool name.
        """
        chosen = await self._chosen(tenant, scope)
        return [
            AgentTool(tool=tool, card=chosen[i][0])
            for i, tool, _ in self._named(chosen, strict=True)
        ]

    @staticmethod
    def _named(
        chosen: list[tuple[AgentCard, list[SelectionItem]]], *, strict: bool
    ) -> list[tuple[int, str, SelectionItem | None]]:
        """Each listed agent's index in ``chosen``, tool name and giving item. An
        agent whose renamed tool is over 64 characters is left out. ``strict``
        refuses the clashes ``select`` documents; otherwise the first alias and
        first giver stand."""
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
        shared = Counter(
            card.name for i, (card, _) in enumerate(chosen) if i not in aliases
        )
        # Each tool name, with the item that gives it (None for every agent). An
        # exact item gives its agent's name whatever else shares it.
        tools: list[tuple[int, str, SelectionItem | None]] = []
        for i, (card, given) in enumerate(chosen):
            giver = aliases.get(i) or next(
                (g for g in given if g.exact), given[0] if given else None
            )
            if i in aliases:
                tool = aliases[i].alias or card.name
            elif (shared[card.name] > 1 or card.name in taken) and (
                giver is None or giver.exact is None
            ):
                tool = f"{card.namespace}__{card.name}"
                if len(tool) > MAX_TOOL:
                    if strict:
                        logger.warning(
                            "agent %s shares its name with another selected agent, "
                            "and %s is over 64 characters: give it an alias in "
                            "Hotline-Agents",
                            display(card.namespace, card.name),
                            tool,
                        )
                    continue
            else:
                tool = card.name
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

    @staticmethod
    def _accepting(cards: list[AgentCard], caller: str) -> list[AgentCard]:
        """The cards whose ``accepts`` take ``caller``, by its address alone
        (TNT-12, TNT-13)."""
        namespace, name = address(caller)
        return [
            card
            for card in cards
            if card.accepts is None or accepts_of(card.accepts).matches(namespace, name)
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
        refusal and a ghost list the same agents."""
        shown = display(*address(agent))
        # Under a selection, the selected inboxes are agents too (MCP-24).
        cards = await self.cards(tenant, scope=scope, inboxes=scope.items is not None)
        if caller is not None:
            cards = self._accepting(cards, caller)
        online = [display(card.namespace, card.name) for card in cards]
        listed = ", ".join(online) or "none"
        if scope.items is None:
            where = "Available agents"
        else:
            where = "Available agents in this session's Hotline-Agents selection"
        return error.worded(UNKNOWN_AGENT, agent=shown, where=where, listed=listed)

    async def cards(
        self,
        tenant: str,
        *,
        status: AgentStatus | Literal["all"] = "online",
        kind: str | None = None,
        scope: Selection = EVERY,
        namespace: str | None = None,
        inboxes: bool = True,
    ) -> list[AgentCard]:
        """The cards that match: the configured agents in config order, then the
        inboxes, most recently kept first. A ``scope`` with items selects among them
        (a covered name too, when an exact item names it); ``inboxes=False`` leaves
        every inbox out. Only ``namespace``'s are kept when it is given."""
        cards = await self._candidates(tenant, scope, inboxes=inboxes)
        if inboxes and scope.items is None and kind in (None, "inbox"):
            cards += await self._inbox_cards(tenant, await self._index(tenant))
        return [
            card
            for card in cards
            if status in ("all", card.status)
            and kind in (None, card.kind)
            and namespace in (None, card.namespace)
        ]

    async def card(
        self,
        tenant: str,
        agent: str,
        *,
        scope: Selection = EVERY,
        caller: str | None = None,
    ) -> AgentCard:
        """The card of the agent at the address ``agent``; a bare name is in
        ``default``. With no selection, a name's inbox is found whether or not the
        index lists it, and so is a name a notifier covers. ``caller`` only words the
        refusal (``unknown``): the card is returned whoever asks, so discovery is not
        narrowed by ``accepts``.

        Raises:
            UnknownAgent: nothing in the directory, or in ``scope``, has that
                address.
        """
        namespace, name = address(agent)
        for card in await self._candidates(tenant, scope):
            if (card.namespace, card.name) == (namespace, name):
                return card
        if scope.items is None and await self._reaches(tenant, namespace, name):
            [card] = await self._inbox_cards(tenant, [f"{namespace}/{name}"])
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
        if caller is not None and not self._accepting([card], caller):
            raise await self.unknown(
                tenant, agent, scope, caller=caller, error=NotAccepted
            )
        if card.status == "offline" and card.kind != "inbox":
            raise AgentOffline(
                f"Agent '{display(card.namespace, card.name)}' is currently offline."
            )
        return card
