"""Hotline's own JSON: what ``list_agents``, ``send_message``, ``get_task`` and the
plain HTTP routes return. One model per shape, shared by every surface that returns
it, so a tool's output schema and a route's response never drift apart.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .domain import (
    AgentCapabilities,
    AgentCard,
    AgentSkill,
    AgentStatus,
    Artifact,
    PendingInput,
    TaskRecord,
    TaskState,
)

STRICT = ConfigDict(extra="forbid")


class AgentView(BaseModel):
    """An agent's card as a caller sees it: DOM-1 without ``metadata``."""

    model_config = STRICT

    namespace: str = Field(description="The namespace the agent is addressed in.")
    name: str
    title: str
    description: str
    kind: str
    status: AgentStatus
    skills: list[AgentSkill]
    capabilities: AgentCapabilities

    @classmethod
    def of(cls, card: AgentCard) -> AgentView:
        return cls(**card.model_dump(exclude={"metadata"}))


class AgentList(BaseModel):
    model_config = STRICT

    agents: list[AgentView]


class TaskView(BaseModel):
    """A task as a caller sees it (MCP-11): never its ``backend_state``."""

    model_config = STRICT

    task_id: str
    context_id: str
    agent: str
    state: TaskState
    reply: str | None = Field(
        description="The text of the agent's latest message, or null (DOM-10)."
    )
    artifacts: list[Artifact]
    pending_inputs: list[PendingInput]
    status_message: str | None

    @classmethod
    def of(cls, record: TaskRecord) -> TaskView:
        raise NotImplementedError("MCP-11, DOM-10: kubed-io/hotline#6")
