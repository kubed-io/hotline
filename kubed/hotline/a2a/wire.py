"""A2A 1.0 on the wire: the JSON of ``a2a.proto`` v1.0.1, as pydantic models.

Field names are the proto's, in camelCase on the wire. Only what Hotline reads or
writes is here: no push-notification config, no security schemes.
A part has no ``kind``: it is ``{"text": ...}`` or ``{"data": ..., "mediaType": ...}``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel

PROTOCOL_VERSION = "1.0"
PROTOCOL_BINDING = "JSONRPC"
MODES = ("text/plain", "application/json")


class Wire(BaseModel):
    """camelCase out and in. An unknown field is ignored, as proto3 JSON reads."""

    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="ignore"
    )


TaskStateName = Literal[
    "TASK_STATE_SUBMITTED",
    "TASK_STATE_WORKING",
    "TASK_STATE_COMPLETED",
    "TASK_STATE_FAILED",
    "TASK_STATE_CANCELED",
    "TASK_STATE_INPUT_REQUIRED",
    "TASK_STATE_REJECTED",
    "TASK_STATE_AUTH_REQUIRED",
]
RoleName = Literal["ROLE_USER", "ROLE_AGENT"]


class Part(Wire):
    text: str | None = None
    data: Any | None = None
    media_type: str | None = None
    metadata: dict[str, Any] | None = None


class Message(Wire):
    message_id: str
    role: RoleName
    parts: list[Part]
    context_id: str | None = None
    task_id: str | None = None
    metadata: dict[str, Any] | None = None


class Artifact(Wire):
    artifact_id: str
    parts: list[Part]
    name: str | None = None
    description: str | None = None
    metadata: dict[str, Any] | None = None


class TaskStatus(Wire):
    state: TaskStateName
    message: Message | None = None
    timestamp: str | None = None


class Task(Wire):
    id: str
    status: TaskStatus
    context_id: str | None = None
    artifacts: list[Artifact] | None = None
    history: list[Message] | None = None
    metadata: dict[str, Any] | None = None


# --- Agent Card (A2A-5) ---


class AgentInterface(Wire):
    url: str
    protocol_binding: str = PROTOCOL_BINDING
    protocol_version: str = PROTOCOL_VERSION
    tenant: str | None = None


class AgentExtension(Wire):
    uri: str
    description: str | None = None
    required: bool = False
    params: dict[str, Any] | None = None


class AgentCapabilities(Wire):
    streaming: bool = True
    push_notifications: bool = False
    extensions: list[AgentExtension] | None = None


class AgentSkill(Wire):
    id: str
    name: str
    description: str
    tags: list[str]


class AgentCard(Wire):
    name: str
    description: str
    version: str
    supported_interfaces: list[AgentInterface]
    capabilities: AgentCapabilities
    default_input_modes: list[str] = Field(default_factory=lambda: list(MODES))
    default_output_modes: list[str] = Field(default_factory=lambda: list(MODES))
    skills: list[AgentSkill]


# --- Another server's card, as a client reads it (BCK-24) ---


class RemoteInterface(Wire):
    """An interface another server's card offers. Nothing is defaulted: the
    server's ``AgentInterface`` would take an unnamed binding for JSON-RPC 1.0."""

    url: str
    protocol_binding: str | None = None
    protocol_version: str | None = None
    tenant: str | None = None


class RemoteExtension(Wire):
    """An extension another server's card declares: only its URI is read."""

    uri: str


class RemoteCapabilities(Wire):
    extensions: list[RemoteExtension] = Field(default_factory=list)


class RemoteCard(Wire):
    """Only what a client reads of another server's card."""

    supported_interfaces: list[RemoteInterface] = Field(default_factory=list)
    capabilities: RemoteCapabilities = Field(default_factory=RemoteCapabilities)

    @field_validator("capabilities", mode="wrap")
    @classmethod
    def _or_none(
        cls, value: Any, handler: ValidatorFunctionWrapHandler
    ) -> RemoteCapabilities:
        """BCK-30: ``capabilities`` that don't parse declare nothing, and the card
        is still read."""
        try:
            return handler(value)
        except ValidationError:
            return RemoteCapabilities()

    def declares(self, uri: str) -> bool:
        """Whether the card declares the extension ``uri`` (BCK-30)."""
        return any(e.uri == uri for e in self.capabilities.extensions)


# --- AI Catalog (A2A-24) ---


class CatalogEntry(Wire):
    identifier: str
    type: str
    url: str
    display_name: str
    description: str


class AiCatalog(Wire):
    spec_version: str
    entries: list[CatalogEntry]


# --- Method params and results ---


class SendMessageConfiguration(Wire):
    accepted_output_modes: list[str] | None = None
    history_length: int | None = None
    return_immediately: bool = False


class SendMessageRequest(Wire):
    message: Message
    configuration: SendMessageConfiguration | None = None
    metadata: dict[str, Any] | None = None


class SendMessageResponse(Wire):
    """Hotline always answers with the task, never a bare message (A2A-9)."""

    task: Task


class SendMessageResult(Wire):
    """What another server's ``SendMessage`` answers, as a client reads it
    (BCK-26): a task or a message, exactly one."""

    task: Task | None = None
    message: Message | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> SendMessageResult:
        if (self.task is None) == (self.message is None):
            raise ValueError("a SendMessage result is a task or a message")
        return self


class GetTaskRequest(Wire):
    id: str
    history_length: int | None = None


class ListTasksRequest(Wire):
    context_id: str | None = None
    status: TaskStateName | None = None
    page_size: int | None = None
    page_token: str | None = None
    history_length: int | None = None
    status_timestamp_after: AwareDatetime | None = None
    include_artifacts: bool | None = None


class ListTasksResponse(Wire):
    tasks: list[Task]
    next_page_token: str
    page_size: int
    total_size: int


class CancelTaskRequest(Wire):
    id: str
    metadata: dict[str, Any] | None = None


class SubscribeToTaskRequest(Wire):
    id: str


class TaskStatusUpdateEvent(Wire):
    task_id: str
    context_id: str
    status: TaskStatus
    metadata: dict[str, Any] | None = None


class TaskArtifactUpdateEvent(Wire):
    task_id: str
    context_id: str
    artifact: Artifact
    append: bool = False
    last_chunk: bool = False
    metadata: dict[str, Any] | None = None


class StreamResponse(Wire):
    """One SSE frame: exactly one field is set (A2A-10)."""

    task: Task | None = None
    status_update: TaskStatusUpdateEvent | None = None
    artifact_update: TaskArtifactUpdateEvent | None = None


class Inputs(Wire):
    """The data part that answers a task's pending inputs, by ``inputId`` (A2A-9):
    a boolean for an approval, a string for a question. Its keys are the inputs'
    own ids, never aliased."""

    inputs: dict[str, StrictBool | StrictStr]


# --- JSON-RPC 2.0 ---


class JsonRpcRequest(BaseModel):
    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={
            "examples": [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "SendMessage",
                    "params": {
                        "message": {
                            "role": "ROLE_USER",
                            "messageId": "m1",
                            "parts": [{"text": "Hello"}],
                        }
                    },
                }
            ]
        },
    )

    jsonrpc: Literal["2.0"]
    method: str
    params: dict[str, Any] | None = None
    id: str | int | None = None


class JsonRpcError(BaseModel):
    code: int
    message: str
    # Any JSON value, null included: ``Any | None`` would document an empty ``anyOf``.
    data: Any = None


class JsonRpcResponse(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: str | int | None = None
    result: Any = None  # as JsonRpcError.data
    error: JsonRpcError | None = None
