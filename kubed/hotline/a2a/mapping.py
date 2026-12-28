"""The domain, as A2A 1.0's wire: an agent's card (A2A-5), a task (A2A-12), and the
AI Catalog of a tenant's agents (A2A-24, A2A-25)."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urlsplit

from ..domain import (
    A2A_STATE,
    DEFAULT_TENANT,
    AgentCard,
    Artifact,
    DataPart,
    Message,
    Part,
    TaskRecord,
    TaskState,
    TextPart,
    utc_now,
)
from . import wire

ROLE: dict[str, wire.RoleName] = {"user": "ROLE_USER", "agent": "ROLE_AGENT"}
# What the status of a task waiting on its caller says, so an A2A client can answer.
AWAITING = (
    "Waiting for input: send a message with this taskId and a data part "
    "{inputs: {<inputId>: <value>}}; a reply without one accepts them all."
)
JSON = "application/json"
_STATE: dict[str, TaskState] = {name: state for state, name in A2A_STATE.items()}
# An agent's card, under its namespaced path or the root: the card routes and the
# catalog's entries share it.
CARD = "/.well-known/agent-card.json"
CARD_TYPE = "application/a2a-agent-card+json"
CATALOG_TYPE = "application/ai-catalog+json"
CATALOG_VERSION = "0.9"


def card_of(
    card: AgentCard, *, base_url: str, version: str, tenant: str
) -> wire.AgentCard:
    """The A2A Agent Card of a directory card. Its interface is always the namespaced
    endpoint under ``base_url``, and the domain card's ``metadata`` never reaches the
    wire. No card declares an extension. Outside ``default`` every interface declares
    ``tenant``, so an A2A client sends it by itself (TNT-10)."""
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


def identifier_of(base_url: str, tenant: str, namespace: str, name: str) -> str:
    """A catalog entry's identifier (A2A-25). ``hostname`` lowercases the host and
    drops its port and an IPv6 literal's brackets; a colon would split the URN."""
    publisher = (urlsplit(base_url).hostname or "").replace(":", "-")
    path = f"{namespace}/{name}"
    if tenant != DEFAULT_TENANT:
        path = f"{tenant}/{path}"
    return f"urn:air:{publisher}:{path}:a2a"


def catalog_of(
    cards: Sequence[AgentCard], *, base_url: str, tenant: str
) -> wire.AiCatalog:
    """The AI Catalog of ``cards``, in their order (A2A-24). It lists every card it is
    given: the caller chooses them."""
    query = "" if tenant == DEFAULT_TENANT else f"?tenant={tenant}"
    return wire.AiCatalog(
        spec_version=CATALOG_VERSION,
        entries=[
            wire.CatalogEntry(
                identifier=identifier_of(base_url, tenant, card.namespace, card.name),
                type=CARD_TYPE,
                url=f"{base_url}/agents/{card.namespace}/{card.name}{CARD}{query}",
                display_name=card.title,
                description=card.description,
            )
            for card in cards
        ],
    )


def part_of(part: Part) -> wire.Part:
    """A domain part as A2A 1.0's: ``text``, or ``data`` with its media type."""
    if isinstance(part, TextPart):
        return wire.Part(text=part.text)
    return wire.Part(data=part.data, media_type=part.mime_type or JSON)


def part_from(part: wire.Part) -> Part | None:
    """Another server's part as a domain one: ``text``, or ``data`` with its media
    type; None for a part with neither, such as a file, which is left out
    (BCK-26)."""
    if part.text is not None:
        return TextPart(text=part.text)
    if part.data is not None:
        return DataPart(data=part.data, mime_type=part.media_type)
    return None


def message_from(message: wire.Message) -> Message:
    """Another server's message as the agent's, by its own id, timestamped now
    (BCK-26)."""
    parts = [found for p in message.parts if (found := part_from(p)) is not None]
    return Message(
        message_id=message.message_id,
        role="agent",
        parts=parts,
        created_at=utc_now(),
    )


def artifact_from(artifact: wire.Artifact) -> Artifact:
    """Another server's artifact as the turn's, its parts mapped as a message's
    are (BCK-26)."""
    parts = [found for p in artifact.parts if (found := part_from(p)) is not None]
    return Artifact(
        artifact_id=artifact.artifact_id,
        name=artifact.name,
        parts=parts,
        metadata=artifact.metadata or {},
    )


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
