"""Fakes for the backend tests. No network: every host is under example.com."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import SecretStr

from kubed.hotline.backends import AgentAuth, TurnResult
from kubed.hotline.backends.openai_responses import OpenAIResponsesConfig
from kubed.hotline.domain import PendingInput, TextPart


@dataclass
class FakeTask:
    """The part of a task a backend reads (``backends.BackendTask``)."""

    task_id: str = "tsk_1"
    backend_state: dict[str, Any] = field(default_factory=dict)
    pending_inputs: list[PendingInput] = field(default_factory=list)


def bearer(token: str) -> AgentAuth:
    return AgentAuth(type="bearer", token=SecretStr(token))


def _resolved(
    entry: dict[str, Any], overrides: dict[str, Any]
) -> OpenAIResponsesConfig:
    """Validated as resolving does: only then may a config carry an agent's title."""
    return OpenAIResponsesConfig.model_validate(
        {**entry, **overrides}, context={"resolving": True}
    )


def openai_agent(**overrides: Any) -> OpenAIResponsesConfig:
    """An agent resolved against an OpenAI-style backend, as ``OpenAIMock`` serves it.

    A resolved config (BCK-27) has a backend's fields and the agent's ``name`` and
    ``title``: no description, which is a card field the backend never sees.
    """
    entry: dict[str, Any] = {
        "name": "assistant",
        "title": "Assistant",
        "kind": "openai_responses",
        "url": "http://openai.example.com/v1/responses",
        "auth": bearer("sk-test"),
    }
    return _resolved(entry, overrides)


def n8n_agent(**overrides: Any) -> OpenAIResponsesConfig:
    """An n8n standalone Agent behind its webhook channel, as ``N8nMock`` serves it."""
    entry: dict[str, Any] = {
        "name": "assistant",
        "title": "Assistant",
        "kind": "openai_responses",
        "url": "http://n8n.example.com/agent-webhook/assistant/responses",
        "continuity": "conversation",
        "approvals_url": "http://n8n.example.com/agent-webhook/assistant/approvals",
        "auth": bearer("n8n-token"),
    }
    return _resolved(entry, overrides)


def text(result: TurnResult) -> str | None:
    """The text of a result's agent message, or None when it has none."""
    if result.message is None:
        return None
    return "".join(p.text for p in result.message.parts if isinstance(p, TextPart))
