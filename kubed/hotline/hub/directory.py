"""The directory: every agent a caller can reach, as cards (DOM-1 to DOM-3).

Today that is the configured agents. Epic 2 adds live peers, which is why reading it
is async and why nothing else builds a card.
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import Literal

from ..backends import AgentEntry, BackendRegistry
from ..config import address, display
from ..domain import (
    EVERY,
    AgentCard,
    AgentOffline,
    AgentSkill,
    AgentStatus,
    AgentTool,
    InvalidSelection,
    Selection,
    SelectionItem,
    UnknownAgent,
)

logger = logging.getLogger(__name__)

# The unknown-agent refusal, in Words' placeholders.
UNKNOWN_AGENT = (
    "Unknown agent '{agent}'. {where}: {listed}. Call {list_agents} to inspect."
)

# The longest name a tool may have.
MAX_TOOL = 64


class Directory:
    def __init__(self, backends: BackendRegistry) -> None:
        self._backends = backends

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
            metadata=(
                {"backend_streaming": resolved.stream} if "stream" in fields else {}
            ),
        )

    async def select(self, scope: Selection) -> list[AgentTool]:
        """The agents ``scope`` selects, each as a tool, in config order (MCP-23 to
        MCP-25). Every configured agent counts, whatever its status.

        Raises:
            InvalidSelection: two items name one agent's tool differently, or give
                two agents one tool name.
        """
        entries = list(self._backends.agents)
        if scope.items is None:
            matched = {i: [] for i in range(len(entries))}
        else:
            matched = {}
            for item in scope.items:
                namespace, name = address(item.selector)
                for i, entry in enumerate(entries):
                    if entry.namespace == namespace and name in ("*", entry.name):
                        matched.setdefault(i, []).append(item)
        aliases: dict[int, SelectionItem] = {}
        for item in scope.items or ():
            for i, entry in enumerate(entries):
                if item.alias is None or item not in matched.get(i, ()):
                    continue
                other = aliases.get(i)
                if other is not None and other.alias != item.alias:
                    shown = display(entry.namespace, entry.name)
                    raise InvalidSelection(
                        f"Hotline-Agents {item.named()} names '{shown}' again as "
                        f"'{item.alias}'; it is '{other.alias}' already."
                    )
                aliases.setdefault(i, item)
        chosen = sorted(matched) if scope.items is not None else range(len(entries))
        shared = Counter(entries[i].name for i in chosen if i not in aliases)
        # Each tool name, with the item that gives it (None for every agent).
        tools: list[tuple[int, str, SelectionItem | None]] = []
        for i in chosen:
            entry = entries[i]
            giver = aliases.get(i) or (matched[i][0] if matched[i] else None)
            if i in aliases:
                tool = aliases[i].alias or entry.name
            elif shared[entry.name] > 1:
                tool = f"{entry.namespace}__{entry.name}"
                if len(tool) > MAX_TOOL:
                    logger.warning(
                        "agent %s shares its name with another selected agent, and "
                        "%s is over 64 characters: give it an alias in Hotline-Agents",
                        display(entry.namespace, entry.name),
                        tool,
                    )
                    continue
            else:
                tool = entry.name
            tools.append((i, tool, giver))
        given: dict[str, SelectionItem | None] = {}
        for _, tool, giver in sorted(
            tools, key=lambda t: (t[2].position if t[2] else 0, t[0])
        ):
            if tool in given:
                first = given[tool]
                if giver is not None and first is not None:
                    raise InvalidSelection(
                        f"Hotline-Agents {giver.named()} gives the tool name "
                        f"'{tool}', which {first.named()} gives too."
                    )
            given.setdefault(tool, giver)
        return [
            AgentTool(tool=tool, card=self._card(entries[i])) for i, tool, _ in tools
        ]

    async def unknown(self, agent: str, scope: Selection) -> UnknownAgent:
        """The refusal for an address outside the directory, or outside ``scope``
        (MCP-9, MCP-24). The one place that writes its text."""
        shown = display(*address(agent))
        online = [
            display(card.namespace, card.name) for card in await self.cards(scope=scope)
        ]
        listed = ", ".join(online) or "none"
        if scope.items is None:
            where = "Available agents"
        else:
            where = "Available agents in this session's Hotline-Agents selection"
        return UnknownAgent.worded(
            UNKNOWN_AGENT, agent=shown, where=where, listed=listed
        )

    async def cards(
        self,
        *,
        status: AgentStatus | Literal["all"] = "online",
        kind: str | None = None,
        scope: Selection = EVERY,
        namespace: str | None = None,
    ) -> list[AgentCard]:
        """The cards that match, in config order; only the selected ones for a
        ``scope``, and only ``namespace``'s when it is given."""
        if scope.items is None:
            cards = map(self._card, self._backends.agents)
        else:
            cards = (chosen.card for chosen in await self.select(scope))
        return [
            card
            for card in cards
            if status in ("all", card.status)
            and kind in (None, card.kind)
            and namespace in (None, card.namespace)
        ]

    async def card(self, agent: str, *, scope: Selection = EVERY) -> AgentCard:
        """The card of the agent at the address ``agent``; a bare name is in
        ``default``.

        Raises:
            UnknownAgent: nothing in the directory, or in ``scope``, has that
                address.
        """
        namespace, name = address(agent)
        for card in await self.cards(status="all", scope=scope):
            if (card.namespace, card.name) == (namespace, name):
                return card
        raise await self.unknown(agent, scope)

    async def require(self, agent: str, *, scope: Selection = EVERY) -> AgentCard:
        """``card(agent)``, for an agent that must take a message now (MCP-9).

        Raises:
            UnknownAgent: as ``card``; its text lists the agents there are.
            AgentOffline: the agent is disabled or gone.
        """
        card = await self.card(agent, scope=scope)
        if card.status != "online":
            raise AgentOffline(
                f"Agent '{display(card.namespace, card.name)}' is currently offline."
            )
        return card
