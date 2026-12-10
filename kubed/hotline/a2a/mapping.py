"""The domain, as A2A 1.0's wire: an agent's card (A2A-5), and a task (A2A-12)."""

from __future__ import annotations

from ..domain import (
    A2A_STATE,
    DEFAULT_TENANT,
    AgentCard,
    Artifact,
    Message,
    Part,
    TaskRecord,
    TaskState,
    TextPart,
)
from . import wire

ROLE: dict[str, wire.RoleName] = {"user": "ROLE_USER", "agent": "ROLE_AGENT"}
# What the status of a task waiting on its caller says, so an A2A client can answer.
AWAITING = (
    "Waiting for input: send a message with this taskId and a data part "
    "{inputs: {<inputId>: <value>}}; a reply without one accepts them all."
)
JSON = "application/json"
MAIL_EXTENSION = "https://github.com/kubed-io/hotline/wiki/Mail"
_STATE: dict[str, TaskState] = {name: state for state, name in A2A_STATE.items()}


def card_of(
    card: AgentCard,
    *,
    base_url: str,
    version: str,
    tenant: str,
    waiting: int | None = None,
) -> wire.AgentCard:
    """The A2A Agent Card of a directory card. Its interface is always the namespaced
    endpoint under ``base_url``, and the domain card's ``metadata`` never reaches the
    wire. A member's card declares the Mail extension with its labels and presence
    (A2A-19), and ``waiting``, the mail in its box now, when given; a configured
    agent's declares none. The card's ``wake`` is not declared: an offline member's
    card is a 404, and a presence clears the wake. Outside ``default`` every interface
    declares ``tenant``, so an A2A client sends it by itself (TNT-10)."""
    extensions = None
    if card.kind == "member":
        params: dict[str, object] = {
            "labels": dict(card.labels),
            "presence": "offline" if card.status == "offline" else "online",
        }
        if waiting is not None:
            params["waiting"] = waiting
        extensions = [wire.AgentExtension(uri=MAIL_EXTENSION, params=params)]
    return wire.AgentCard(
        name=card.title,
        description=card.description,
        version=version,
        supported_interfaces=[
            wire.AgentInterface(
                url=f"{base_url}/agents/{card.namespace}/{card.name}/a2a",
                tenant=None if tenant == DEFAULT_TENANT else tenant,
            )
        ],
        capabilities=wire.AgentCapabilities(
            streaming=card.capabilities.streaming,
            push_notifications=card.capabilities.push_notifications,
            extensions=extensions,
        ),
        skills=[
            wire.AgentSkill(
                id=skill.id,
                name=skill.name,
                description=skill.description,
                tags=list(skill.tags),
            )
            for skill in card.skills
        ],
    )


def part_of(part: Part) -> wire.Part:
    """A domain part as A2A 1.0's: ``text``, or ``data`` with its media type."""
    if isinstance(part, TextPart):
        return wire.Part(text=part.text)
    return wire.Part(data=part.data, media_type=part.mime_type or JSON)


def message_of(message: Message, record: TaskRecord) -> wire.Message:
    return wire.Message(
        message_id=message.message_id,
        role=ROLE[message.role],
        parts=[part_of(p) for p in message.parts],
        context_id=record.context_id,
        task_id=record.task_id,
    )


def artifact_of(artifact: Artifact) -> wire.Artifact:
    return wire.Artifact(
        artifact_id=artifact.artifact_id,
        name=artifact.name,
        parts=[part_of(p) for p in artifact.parts],
        metadata=artifact.metadata or None,
    )


def status_of(record: TaskRecord) -> wire.Message | None:
    """The status message: in ``completed``, the agent's message when it has the last
    word, so a streaming client reads the answer from the final status update; in
    ``input_required``, how to answer and one data part per pending input; otherwise
    the record's ``status_message``, or None."""
    last = record.messages[-1] if record.messages else None
    if (
        record.state == TaskState.COMPLETED
        and last is not None
        and last.role == "agent"
    ):
        return message_of(last, record)
    if record.state == TaskState.INPUT_REQUIRED:
        parts = [wire.Part(text=AWAITING)] + [
            wire.Part(
                data={
                    "inputId": pending.input_id,
                    "kind": pending.kind,
                    "prompt": pending.prompt,
                    "options": list(pending.options),
                    "required": pending.required,
                    "valueSchema": pending.value_schema(),
                },
                media_type=JSON,
            )
            for pending in record.pending_inputs
        ]
    elif record.status_message:
        parts = [wire.Part(text=record.status_message)]
    else:
        return None
    return wire.Message(
        message_id=f"status-{record.task_id}-{record.version}",
        role="ROLE_AGENT",
        parts=parts,
        context_id=record.context_id,
        task_id=record.task_id,
    )


def task_status_of(record: TaskRecord) -> wire.TaskStatus:
    """A task's state, its status message and when it last changed."""
    return wire.TaskStatus(
        state=A2A_STATE[record.state],  # type: ignore[arg-type]
        message=status_of(record),
        timestamp=record.updated_at,
    )


def task_of(
    record: TaskRecord, *, history_length: int | None = None, artifacts: bool = True
) -> wire.Task:
    """A task as A2A 1.0's ``Task``. ``history_length`` keeps the last that many
    messages, every one when None and none at 0. No ``metadata``."""
    messages = record.messages
    if history_length is not None:
        messages = messages[-history_length:] if history_length > 0 else []
    return wire.Task(
        id=record.task_id,
        context_id=record.context_id,
        status=task_status_of(record),
        artifacts=[artifact_of(a) for a in record.artifacts]
        if artifacts and record.artifacts
        else None,
        history=[message_of(m, record) for m in messages] or None,
    )


def state_of(name: wire.TaskStateName) -> TaskState | None:
    """A2A 1.0's state as Hotline's; None for one Hotline never writes."""
    return _STATE.get(name)
