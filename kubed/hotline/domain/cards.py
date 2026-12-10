"""An agent's directory entry (DOM-1 to DOM-3)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from .wakes import WakeView

STRICT = ConfigDict(extra="forbid")

AgentStatus = Literal["online", "busy", "offline"]


class AgentSkill(BaseModel):
    model_config = STRICT

    id: str
    name: str
    description: str
    tags: list[str] = Field(default_factory=list)


class AgentCapabilities(BaseModel):
    """What Hotline offers a caller for this agent, not what its backend does."""

    model_config = STRICT

    streaming: bool = True
    multi_turn: bool = True
    approvals: bool = True
    push_notifications: bool = False


class AgentCard(BaseModel):
    model_config = STRICT

    namespace: str = Field(
        "default", description="The namespace the agent is addressed in."
    )
    name: str
    title: str
    description: str
    kind: str = Field(description="The backend's kind, or member for a live session.")
    status: AgentStatus
    skills: list[AgentSkill]
    capabilities: AgentCapabilities = Field(default_factory=AgentCapabilities)
    labels: dict[str, str] = Field(
        default_factory=dict,
        description="A member's labels, shown and never a credential; none for a "
        "configured agent.",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Display only: never a credential or an internal URL.",
    )
    wake: WakeView | None = Field(
        None, description="A member's wake state (MAIL-8); null when its box has none."
    )
    # Who may send to the agent (TNT-12). Never dumped, never in a schema: no door
    # shows it.
    accepts: SkipJsonSchema[str | None] = Field(None, exclude=True)
    # The title as given, ``""`` when none: ``title`` falls back to the name. The
    # agents index shows it (MCP-7); never dumped, never in a schema.
    given_title: SkipJsonSchema[str] = Field("", exclude=True)
