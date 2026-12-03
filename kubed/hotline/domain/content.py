"""What a task carries: parts, messages, artifacts, pending inputs (DOM-5 to DOM-7)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

STRICT = ConfigDict(extra="forbid")


class TextPart(BaseModel):
    model_config = STRICT

    kind: Literal["text"] = "text"
    text: str


class DataPart(BaseModel):
    model_config = STRICT

    kind: Literal["data"] = "data"
    data: Any
    mime_type: str | None = None


Part = Annotated[TextPart | DataPart, Field(discriminator="kind")]


class Message(BaseModel):
    model_config = STRICT

    message_id: str
    role: Literal["user", "agent"]
    parts: list[Part]
    created_at: str = Field(description="ISO-8601 UTC.")


class Artifact(BaseModel):
    model_config = STRICT

    artifact_id: str
    name: str | None = None
    parts: list[Part]
    metadata: dict[str, Any] = Field(default_factory=dict)


class PendingInput(BaseModel):
    """Something the agent waits on the caller for. A task can carry several."""

    model_config = STRICT

    input_id: str
    kind: Literal["approval", "question"]
    prompt: str
    options: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
