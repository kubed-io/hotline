"""The directory: every agent a caller can reach, as cards (DOM-1 to DOM-3).

Today that is the configured agents. Epic 2 adds live peers, which is why reading it
is async and why nothing else builds a card.
"""

from __future__ import annotations

from typing import Literal

from ..backends import AgentEntry, BackendRegistry
from ..config import address, display
from ..domain import (
    AgentCard,
    AgentOffline,
    AgentSkill,
    AgentStatus,
    UnknownAgent,
)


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

    async def cards(
        self,
        *,
        status: AgentStatus | Literal["all"] = "online",
        kind: str | None = None,
    ) -> list[AgentCard]:
        """The cards that match, in config order."""
        return [
            card
            for card in map(self._card, self._backends.agents)
            if status in ("all", card.status) and kind in (None, card.kind)
        ]

    async def card(self, agent: str) -> AgentCard:
        """The card of the agent at the address ``agent``; a bare name is in
        ``default``.

        Raises:
            UnknownAgent: nothing in the directory has that address.
        """
        namespace, name = address(agent)
        for entry in self._backends.agents:
            if (entry.namespace, entry.name) == (namespace, name):
                return self._card(entry)
        available = ", ".join(
            display(card.namespace, card.name) for card in await self.cards()
        )
        raise UnknownAgent(
            f"Unknown agent '{display(namespace, name)}'. "
            f"Available agents: {available or 'none'}. Call list_agents to inspect."
        )

    async def require(self, agent: str) -> AgentCard:
        """``card(agent)``, for an agent that must take a message now (MCP-9).

        Raises:
            UnknownAgent: as ``card``; its text lists the agents there are.
            AgentOffline: the agent is disabled or gone.
        """
        card = await self.card(agent)
        if card.status != "online":
            raise AgentOffline(
                f"Agent '{display(card.namespace, card.name)}' is currently offline."
            )
        return card
