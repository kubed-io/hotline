"""``a2a``: an agent on any A2A 1.0 server, kagent's among them, reached over
JSON-RPC from its card (BCK-24 to BCK-26, BCK-38).

An entry names the card, and its agents are configured by hand, as any backend's
are (CFG-15).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, Literal

import httpx2
from pydantic import Field, SecretStr, field_validator

from ..domain import AgentCapabilities
from .base import (
    ENV_GONE,
    STRICT,
    AgentAuth,
    AgentUrl,
    Backend,
    BackendConfig,
    BackendTask,
    Progress,
    TurnResult,
)
from .outbound import StrangerClient


class A2AConfig(BackendConfig):
    """A connection to an A2A server, found from a card (CFG-15). It is
    ``HttpBackendConfig`` without ``url``: the card says where to send."""

    model_config = STRICT

    kind: Literal["a2a"]
    card_url: AgentUrl = Field(
        description="The agent's card, or a base URL it is found under (BCK-24)."
    )
    auth: AgentAuth = Field(default_factory=AgentAuth)
    timeout: float = Field(300, gt=0, description="Seconds per HTTP request.")
    card_ttl: int = Field(
        3600,
        gt=0,
        description="Seconds a card read is used before it is read again (BCK-24).",
    )
    # kubed.mcp.Field refuses json_schema_extra, so "references" is written here as
    # AgentEntry.params writes it.
    headers: dict[str, str | SecretStr] = Field(
        default_factory=dict,
        description="Sent wherever auth is (BCK-24, BCK-25): each value as written, "
        "or a reference (env://NAME, file://PATH) read each time it is sent.",
        json_schema_extra={"references": "optional"},
    )
    sender: bool = Field(False, description="Tell the remote who sends (BCK-38).")

    url_fields: ClassVar[tuple[str, ...]] = ("card_url",)

    @field_validator("headers", mode="before")
    @classmethod
    def _no_env_form(cls, headers: Any) -> Any:
        """CFG-22: a ``{env: NAME}`` value is refused at the field, so the error
        names ``headers`` and never the key or the value."""
        if isinstance(headers, Mapping) and any(
            isinstance(value, Mapping) for value in headers.values()
        ):
            raise ValueError(ENV_GONE)
        return headers


class A2ABackend(Backend[A2AConfig]):
    kind: ClassVar[str] = "a2a"
    config = A2AConfig
    agent_fields: ClassVar[tuple[str, ...]] = ("timeout", "job_timeout", "sender")
    # BCK-30 is not built: kagent's approvals are not offered yet.
    capabilities: ClassVar[AgentCapabilities] = AgentCapabilities(approvals=False)

    def __init__(self, client: httpx2.AsyncClient, strangers: StrangerClient) -> None:
        self._client = client
        self._strangers = strangers

    async def send(
        self,
        agent: A2AConfig,
        task: BackendTask,
        text: str,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        raise NotImplementedError("BCK-24, BCK-25, BCK-26: kubed-io/hotline#24")
