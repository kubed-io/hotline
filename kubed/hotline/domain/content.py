"""What a task carries: parts, messages, artifacts, pending inputs (DOM-5 to DOM-7)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .ids import new_id, utc_now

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


def agent_message(text: str) -> Message:
    """A message from the agent holding ``text``, with a new id, timestamped now."""
    return Message(
        message_id=new_id("msg"),
        role="agent",
        parts=[TextPart(text=text)],
        created_at=utc_now(),
    )


class Artifact(BaseModel):
    model_config = STRICT

    artifact_id: str
    name: str | None = None
    parts: list[Part]
    metadata: dict[str, Any] = Field(default_factory=dict)


class PendingInput(BaseModel):
    """Something the agent waits on the caller for. A task can carry several (DOM-7).

    ``options`` are a choice's values, empty for an approval or an open question. The
    value an answer gives is described by ``value_schema()``, derived, never stored.
    """

    model_config = STRICT

    input_id: str
    kind: Literal["approval", "question"]
    prompt: str
    options: list[str] = Field(default_factory=list)
    required: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)

    def value_schema(self) -> dict[str, Any]:
        """The JSON Schema of this input's value: a boolean for an approval, one of
        ``options`` for a choice, a string for an open question."""
        if self.kind == "approval":
            return {"type": "boolean", "title": self.prompt}
        if self.options:
            return {"type": "string", "enum": list(self.options), "title": self.prompt}
        return {"type": "string", "title": self.prompt}
