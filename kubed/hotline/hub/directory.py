"""The directory: every agent a caller can reach, as cards (DOM-1 to DOM-3).

Today that is the configured agents. Epic 2 adds live peers, which is why reading it
is async and why nothing else builds a card.
"""

from __future__ import annotations

from typing import Literal

from ..backends import BackendRegistry
from ..domain import AgentCard, AgentStatus

_ISSUE = "kubed-io/hotline#4"


class Directory:
    def __init__(self, backends: BackendRegistry) -> None:
        self._backends = backends

    async def cards(
        self,
        *,
        status: AgentStatus | Literal["all"] = "online",
        kind: str | None = None,
    ) -> list[AgentCard]:
        """The cards that match, in config order."""
        raise NotImplementedError(f"DOM-1 to DOM-3: {_ISSUE}")

    async def card(self, name: str) -> AgentCard:
        """The card of the agent called ``name``.

        Raises:
            UnknownAgent: nothing in the directory has that name.
        """
        raise NotImplementedError(f"DOM-1 to DOM-3: {_ISSUE}")

    async def require(self, name: str) -> AgentCard:
        """``card(name)``, for an agent that must take a message now (MCP-9).

        Raises:
            UnknownAgent: as ``card``; its text lists the agents there are.
            AgentOffline: the agent is disabled or gone.
        """
        raise NotImplementedError(f"MCP-9: {_ISSUE}")
