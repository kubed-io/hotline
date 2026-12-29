"""Hotline's own JSON: what ``send_message``, a read of ``a2a://tasks/`` and the
plain HTTP routes return. One model per shape, shared by every surface that returns
it, so a tool's output schema and a route's response never drift apart.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .domain import (
    NOT_JOINED,
    AgentCapabilities,
    AgentCard,
    AgentSkill,
    AgentStatus,
    Artifact,
    PendingInput,
    Person,
    TaskRecord,
    TaskState,
    TextPart,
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
    def of(
        cls, record: TaskRecord, *, agent: str, via: str = "send_message"
    ) -> TaskView:
        """``record`` as its caller sees it, its agent shown as ``agent`` (MAIL-24).
        ``via`` is the tool that answers an input: ``send_message``, or an agent's
        own tool (#33), which is bound to its agent and so takes no ``to``. In
        ``input_required`` the status message is MCP-11's prompt: one ``inputs``
        entry per pending input, its value what the input takes."""
        message = agent_text(record)
        status_message = record.status_message
        if record.state == TaskState.INPUT_REQUIRED:
            target = f"to='{agent}', " if via == "send_message" else ""
            inputs = ", ".join(
                f"'{p.input_id}': {_takes(p)}" for p in record.pending_inputs
            )
            status_message = (
                f"Waiting for input: call {via}({target}"
                f"task_id='{record.task_id}', inputs={{{inputs}}}); "
                "a reply without inputs accepts them all."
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


def agent_text(record: TaskRecord) -> str | None:
    """The task's ``message`` (DOM-10): the text parts of its latest agent message,
    or None when there is none."""
    messages = [m for m in record.messages if m.role == "agent"]
    if not messages:
        return None
    return "".join(p.text for p in messages[-1].parts if isinstance(p, TextPart))


def sent_text(record: TaskRecord) -> str:
    """The text a mail task was sent with: its user messages' text parts, a line
    each."""
    return "\n".join(
        part.text
        for message in record.messages
        if message.role == "user"
        for part in message.parts
        if isinstance(part, TextPart)
    )


class MessageView(BaseModel):
    """One message of an inbox as its reader sees it (MCP-39): its id is its task's.
    Dumped by alias, so ``from_`` is ``from``."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: str = Field(description="The message's id, its task's id.")
    from_: str = Field(alias="from", description="The sender, to answer to.")
    sender: Person | None = Field(
        description="Who signed in to send it (AUTH-7); null with no sign-in."
    )
    task_id: str
    conversation_id: str = Field(
        description="Which messages belong together. The conversation is the sender's: "
        "send_message takes no such id."
    )
    text: str
    needs_answer: bool = Field(
        description="Whether the sender wants an answer; false for a message that is "
        "over once it is taken (MAIL-43)."
    )

    @classmethod
    def of(cls, record: TaskRecord, *, from_: str) -> MessageView:
        """The mail task ``record``'s message, from its sender shown as ``from_``
        (MAIL-24)."""
        return cls(
            id=record.task_id,
            from_=from_,
            sender=record.sender,
            task_id=record.task_id,
            conversation_id=record.context_id,
            text=sent_text(record),
            needs_answer=record.needs_answer,
        )


class OutcomeView(BaseModel):
    """The outcome of one of the reader's own tasks that no call returned, as its
    inbox gives it (MCP-39, MAIL-34): its id is its task's. Dumped by alias, so
    ``from_`` is ``from``."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: str = Field(description="The outcome's id, its task's id.")
    from_: str = Field(alias="from", description="The agent the task was sent to.")
    task_id: str
    context_id: str
    state: TaskState = Field(description="The task's end (DOM-4).")
    text: str = Field(
        description="The agent's message when the task completed with one, else its "
        "status message; empty when there is none."
    )

    @classmethod
    def of(cls, record: TaskRecord, *, from_: str) -> OutcomeView:
        """The ended task ``record``'s outcome, read as stored, so redacted
        (BCK-15), from its agent shown as ``from_`` (MAIL-24)."""
        text = record.status_message
        if record.state == TaskState.COMPLETED:
            # Mail another message answered has none of its own (MAIL-44).
            text = agent_text(record) or text
        return cls(
            id=record.task_id,
            from_=from_,
            task_id=record.task_id,
            context_id=record.context_id,
            state=record.state,
            text=text or "",
        )


class MeView(BaseModel):
    """Who the caller is (MCP-40): its keys are an interface the plugin reads. Dumped
    with ``exclude_unset``, so ``text`` is there only for a connection with no
    name."""

    model_config = STRICT

    tenant: str
    name: str | None = Field(description="The caller's name; null with no name.")
    address: str | None = Field(description="The address send_message takes for it.")
    sender: Person | None = Field(
        description="Who signed in (AUTH-7); null with no sign-in."
    )
    waiting: int = Field(description="How many of its inbox's messages still wait.")
    text: str | None = None

    @classmethod
    def of(
        cls,
        *,
        tenant: str,
        name: str | None,
        address: str | None,
        sender: Person | None,
        waiting: int,
        unnamed: str = NOT_JOINED,
    ) -> MeView:
        """The caller with the plain name ``name``, shown as ``address`` (MAIL-24),
        or None for no name, whose ``text`` is ``unnamed``: MCP-41's words, a covered
        name's for a caller that isn't its listener (MAIL-26)."""
        if name is None or address is None:
            return cls(
                tenant=tenant,
                name=None,
                address=None,
                sender=sender,
                waiting=0,
                text=unnamed,
            )
        return cls(
            tenant=tenant,
            name=name,
            address=address,
            sender=sender,
            waiting=waiting,
        )


def _takes(pending: PendingInput) -> str:
    """What a pending input takes, as MCP-11's prompt writes it: ``true|false`` for
    an approval, ``'x'|'y'`` for a choice and ``'<text>'`` for an open question. Read
    from its ``value_schema``, the one place a value's shape is decided."""
    schema = pending.value_schema()
    if schema.get("type") == "boolean":
        return "true|false"
    if "enum" in schema:
        return "|".join(f"'{option}'" for option in schema["enum"])
    return "'<text>'"


class ListenAddress(BaseModel):
    """A one-use WebSocket address for the reader's inbox (MCP-43): ``a2a://inbox/
    _listen``'s answer."""

    model_config = STRICT

    url: str = Field(description="The address to open, once.")
    expires_at: datetime = Field(description="When it can no longer be opened.")
