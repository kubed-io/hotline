"""Each configured agent's backend, by the agent's name: what the hub talks to."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

from ..domain import AgentCapabilities
from .base import AgentConfig, Backend, BackendTask, Progress, TurnResult

# Builds a backend class. The component passes the container's own resolver, so a
# backend is built once, with what its __init__ asks for.
Build = Callable[[type[Backend]], Awaitable[Backend]]


@dataclass(frozen=True)
class Line:
    """One agent and the backend that reaches it: ``Backend``'s methods, with the
    agent already given."""

    agent: AgentConfig
    backend: Backend

    @property
    def capabilities(self) -> AgentCapabilities:
        return self.backend.capabilities

    async def send(
        self, task: BackendTask, text: str, *, progress: Progress | None = None
    ) -> TurnResult:
        return await self.backend.send(self.agent, task, text, progress=progress)

    async def answer(
        self,
        task: BackendTask,
        input_id: str,
        approve: bool,
        reason: str | None,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        return await self.backend.answer(
            self.agent, task, input_id, approve, reason, progress=progress
        )

    async def cancel(self, task: BackendTask) -> None:
        await self.backend.cancel(self.agent, task)


class BackendRegistry:
    """The configured agents, each with the backend its ``kind`` names.

    A backend is built on the first use of an agent of its kind, so a kind nobody
    configured is never built.
    """

    def __init__(
        self,
        agents: Sequence[AgentConfig],
        kinds: Mapping[str, type[Backend]],
        build: Build,
    ) -> None:
        self._agents = {agent.name: agent for agent in agents}
        self._kinds = kinds
        self._build = build

    @property
    def agents(self) -> tuple[AgentConfig, ...]:
        return tuple(self._agents.values())

    def kind(self, name: str) -> type[Backend]:
        """The backend class of the agent called ``name``, unbuilt. ``KeyError``."""
        return self._kinds[self._agents[name].kind]

    async def line(self, name: str) -> Line:
        """The agent called ``name`` and its backend, built. ``KeyError``."""
        agent = self._agents[name]
        return Line(agent, await self._build(self._kinds[agent.kind]))
