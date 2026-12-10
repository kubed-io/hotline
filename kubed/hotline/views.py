"""Hotline's own JSON: what ``send_message``, a read of ``a2a://tasks/`` and the
plain HTTP routes return. One model per shape, shared by every surface that returns
it, so a tool's output schema and a route's response never drift apart.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .config import address, display
from .domain import (
    AgentCapabilities,
    AgentCard,
    AgentSkill,
    AgentStatus,
    Artifact,
    PendingInput,
    TaskRecord,
    TaskState,
    TextPart,
    WakeView,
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
    labels: dict[str, str] = Field(
        description="A member's labels: shown, never a credential. Empty for a "
        "configured agent."
    )
    wake: WakeView | None = Field(
        description="The box's wake state (MAIL-8), with the member_key a waker "
        "claims and redrives with; null when it has none. Always null for a "
        "configured agent."
    )

    @classmethod
    def of(cls, card: AgentCard) -> AgentView:
        return cls(**card.model_dump(exclude={"metadata"}))


class AgentList(BaseModel):
    model_config = STRICT

    agents: list[AgentView]


class PendingInputView(BaseModel):
    """A pending input as a caller sees it (DOM-7, MCP-11): ``PendingInput``'s
    fields, with the schema of the value that answers it. Not a subclass: the field
    would shadow ``PendingInput.value_schema()``."""

    model_config = STRICT

    input_id: str
    kind: Literal["approval", "question"]
    prompt: str
    options: list[str]
    required: bool
    metadata: dict[str, Any]
    value_schema: dict[str, Any] = Field(
        description="The JSON Schema of the value that answers this input: a "
        "boolean for an approval, one of options for a choice, text for a question."
    )

    @classmethod
    def of(cls, pending: PendingInput) -> PendingInputView:
        return cls(**pending.model_dump(), value_schema=pending.value_schema())


class TaskView(BaseModel):
    """A task as a caller sees it (MCP-11): never its ``backend_state``."""

    model_config = STRICT

    task_id: str
    context_id: str
    agent: str
    state: TaskState
    message: str | None = Field(
        description="The text of the agent's latest message, or null (DOM-10)."
    )
    artifacts: list[Artifact]
    pending_inputs: list[PendingInputView]
    status_message: str | None

    @classmethod
    def of(cls, record: TaskRecord, *, via: str = "send_message") -> TaskView:
        """``record`` as its caller sees it. ``via`` is the tool that answers an
        approval: ``send_message``, or an agent's own tool (#33), which is bound to
        its agent and so takes no ``to``."""
        agent = display(*address(record.agent))
        messages = [m for m in record.messages if m.role == "agent"]
        message = (
            "".join(p.text for p in messages[-1].parts if isinstance(p, TextPart))
            if messages
            else None
        )
        status_message = record.status_message
        if record.state == TaskState.INPUT_REQUIRED:
            target = f"to='{agent}', " if via == "send_message" else ""
            status_message = (
                f"Waiting for approval: call {via}({target}"
                f"task_id='{record.task_id}', decision='approve'|'reject')."
            )
        return cls(
            task_id=record.task_id,
            context_id=record.context_id,
            agent=agent,
            state=record.state,
            message=message,
            artifacts=record.artifacts,
            pending_inputs=[PendingInputView.of(p) for p in record.pending_inputs],
            status_message=status_message,
        )
