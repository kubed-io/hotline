"""``openai_responses``: the OpenAI Responses API, as OpenAI, n8n standalone Agents,
gateways and LiteLLM speak it. Hotline's first backend, registered like any other.

Providers differ, and every difference is a field of the backends entry (CFG-15),
never a check on the URL or the brand. The request, the response mapping and the
approvals are BCK-2 to BCK-18.
"""

from __future__ import annotations

from typing import Any, ClassVar, Literal

import httpx2
from pydantic import Field

from .base import (
    AgentUrl,
    Backend,
    BackendTask,
    HttpBackendConfig,
    Progress,
    TurnResult,
)

Continuity = Literal["previous_response_id", "conversation"]

_ISSUE = "kubed-io/hotline#5"


class OpenAIResponsesConfig(HttpBackendConfig):
    """A connection to a Responses endpoint. An agent may set its own ``model`` and
    ``body``."""

    kind: Literal["openai_responses"]
    continuity: Continuity = Field(
        "previous_response_id",
        description="Which cursor continues a conversation (BCK-4). n8n needs "
        "conversation.",
    )
    approvals_url: AgentUrl | None = Field(
        None, description="Where an n8n approval is answered (BCK-9)."
    )
    conversations_url: AgentUrl | None = Field(
        None,
        description="Where a first turn makes a conversation (BCK-4): OpenAI's "
        "/v1/conversations. n8n needs none.",
    )
    model: str | None = Field(None, description="Sent when set.")
    body: dict[str, Any] = Field(
        default_factory=dict, description="Merged into every request body (BCK-3)."
    )
    stream: bool = Field(False, description="Consume the endpoint's SSE (BCK-5).")

    url_fields: ClassVar[tuple[str, ...]] = (
        "url",
        "approvals_url",
        "conversations_url",
    )


class OpenAIResponsesBackend(Backend[OpenAIResponsesConfig]):
    kind: ClassVar[str] = "openai_responses"
    config = OpenAIResponsesConfig
    agent_fields: ClassVar[tuple[str, ...]] = ("model", "body")

    def __init__(self, client: httpx2.AsyncClient) -> None:
        self._client = client

    async def send(
        self,
        agent: OpenAIResponsesConfig,
        task: BackendTask,
        text: str,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        raise NotImplementedError(f"BCK-2 to BCK-6, BCK-14, BCK-17, BCK-18: {_ISSUE}")

    async def answer(
        self,
        agent: OpenAIResponsesConfig,
        task: BackendTask,
        input_id: str,
        approve: bool,
        reason: str | None,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        raise NotImplementedError(f"BCK-7 to BCK-13: {_ISSUE}")

    async def cancel(self, agent: OpenAIResponsesConfig, task: BackendTask) -> None:
        raise NotImplementedError(f"BCK-16: {_ISSUE}")
