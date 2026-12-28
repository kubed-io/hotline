"""``a2a``: an agent on any A2A 1.0 server, kagent's among them, reached over
JSON-RPC from its card (BCK-24 to BCK-26, BCK-38).

An entry names the card, and its agents are configured by hand, as any backend's
are (CFG-15).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import anyio
import httpx2
from kubed.mcp import ConfigError
from pydantic import Field, SecretStr, ValidationError, field_validator

from ..a2a import wire
from ..a2a.wire import RemoteCard, RemoteInterface
from ..domain import AgentCapabilities
from .a2a_mapping import (
    CARD_UNREAD,
    NO_INTERFACE,
    NOT_JSON,
    REFUSED,
    RPC_ERROR,
    UNREAD_ANSWER,
    result_of,
)
from .base import (
    ENV_GONE,
    NO_CREDENTIAL,
    STRICT,
    AgentAuth,
    AgentUrl,
    Backend,
    BackendConfig,
    BackendTask,
    NoCredential,
    Progress,
    TurnResult,
    auth_headers,
)
from .errors import timed_out, transport_failure
from .mapping import failed
from .outbound import StrangerClient, StrangerRefused, carries_credentials, origin_of

log = logging.getLogger(__name__)

# What a card_url whose path is empty or "/" is read at (BCK-24).
WELL_KNOWN = "/.well-known/agent-card.json"
# The longest a failed card read waits before it is tried again (BCK-24).
RETRY_CARD = 60.0

# The clock of the card cache, in seconds: a module name, so a test can move it.
_clock = time.monotonic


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


class RpcFailed(Exception):
    """A request that failed its turn. Its text is the turn's ``status_message``:
    a fixed text, or BCK-14's, never the remote's own words."""


@dataclass
class _Held:
    """A card read: the last card read, or None while none ever was, when the next
    read is due, and why the last read failed, if it did."""

    card: RemoteCard | None
    due: float
    failure: str | None = None


class _Unread(Exception):
    """A card read that failed: ``text`` for the turn, ``kind`` for the log."""

    def __init__(self, text: str, kind: str) -> None:
        super().__init__(text)
        self.text = text
        self.kind = kind


def _over(given: Mapping[str, str], ours: Mapping[str, str]) -> dict[str, str]:
    """``ours`` over ``given``, a key of ``given`` dropped whatever its case
    (BCK-25)."""
    names = {name.lower() for name in ours}
    return {
        **{name: value for name, value in given.items() if name.lower() not in names},
        **ours,
    }


def credentials(agent: A2AConfig) -> dict[str, str]:
    """The entry's ``headers``, each reference read now, with its ``auth`` header
    over them (BCK-24, BCK-25).

    Raises:
        NoCredential: a reference found nothing (CFG-23). Nothing is sent.
    """
    headers: dict[str, str] = {}
    for name, value in agent.headers.items():
        if isinstance(value, SecretStr):
            try:
                value = value.get_secret_value()
            except ConfigError:
                # Its text names the reference: none of it goes on.
                raise NoCredential(NO_CREDENTIAL) from None
        headers[name] = value
    return _over(headers, auth_headers(agent.auth))


def card_address(card_url: str) -> str:
    """BCK-24: ``card_url`` as given, or with the well-known path when its own is
    empty or ``/``, as ``a2a-go``'s client reads it."""
    parts = urlsplit(card_url)
    if parts.path in ("", "/"):
        return urlunsplit(parts._replace(path=WELL_KNOWN))
    return card_url


def _taken(card: RemoteCard) -> RemoteInterface:
    """BCK-24: the card's first JSON-RPC interface of A2A 1.0.

    Raises:
        RpcFailed: the card offers none, naming each binding and version it did.
    """
    for offered in card.supported_interfaces:
        version = offered.protocol_version or ""
        if offered.protocol_binding == "JSONRPC" and (
            version == "1.0" or version.startswith("1.0.")
        ):
            return offered
    named = [
        " ".join(part for part in (i.protocol_binding, i.protocol_version) if part)
        for i in card.supported_interfaces
        if i.protocol_binding
    ]
    raise RpcFailed(NO_INTERFACE.format(offered=", ".join(named) or "none"))


class A2ABackend(Backend[A2AConfig]):
    kind: ClassVar[str] = "a2a"
    config = A2AConfig
    agent_fields: ClassVar[tuple[str, ...]] = ("timeout", "job_timeout", "sender")
    # BCK-30 is not built: kagent's approvals are not offered yet.
    capabilities: ClassVar[AgentCapabilities] = AgentCapabilities(approvals=False)

    def __init__(self, client: httpx2.AsyncClient, strangers: StrangerClient) -> None:
        self._client = client
        self._strangers = strangers
        # Each entry's card reads, by its name and filled card_url: two entries
        # with one card_url and their own credentials each read their own.
        self._cards: dict[tuple[str | None, str], _Held] = {}

    async def interface(self, agent: A2AConfig) -> RemoteInterface:
        """The interface ``agent``'s requests go to (BCK-24), from its card, read
        again once ``card_ttl`` old.

        Raises:
            RpcFailed: the card was never read, or offers no interface Hotline
                speaks.
            NoCredential: a ``headers`` reference found nothing (CFG-23).
        """
        key = (agent.backend, agent.card_url)
        now = _clock()
        held = self._cards.get(key)
        if held is None or now >= held.due:
            held = await self._read(agent, held, now)
            self._cards[key] = held
        if held.card is None:
            raise RpcFailed(held.failure or CARD_UNREAD)
        return _taken(held.card)

    async def _read(self, agent: A2AConfig, held: _Held | None, now: float) -> _Held:
        """A read of the card: the new card, or the last one kept and the next read
        put off (BCK-24). The failure is logged by its type."""
        try:
            card = await self._card(agent)
        except _Unread as unread:
            log.warning(
                "agent %s/%s: its card could not be read (%s)",
                agent.namespace,
                agent.name,
                unread.kind,
            )
            due = now + min(RETRY_CARD, agent.card_ttl)
            return _Held(held.card if held else None, due, unread.text)
        return _Held(card, now + agent.card_ttl)

    async def _card(self, agent: A2AConfig) -> RemoteCard:
        """One ``GET`` of the card, on ``card_url``'s own origin with the entry's
        credentials, within ``timeout``, following no redirect (BCK-24)."""
        headers = credentials(agent)
        try:
            with anyio.fail_after(agent.timeout):
                response = await self._client.get(
                    card_address(agent.card_url),
                    headers=headers,
                    timeout=agent.timeout,
                    follow_redirects=False,  # BCK-14, whatever the client says
                )
        except TimeoutError:
            raise _Unread(timed_out(agent.timeout), "TimeoutError") from None
        except httpx2.TransportError as exc:
            raise _Unread(transport_failure(exc), type(exc).__name__) from None
        except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
            raise _Unread(CARD_UNREAD, type(exc).__name__) from None
        if response.status_code != 200:
            raise _Unread(CARD_UNREAD, f"HTTP {response.status_code}")
        try:
            return RemoteCard.model_validate_json(response.content)
        except ValidationError:
            raise _Unread(CARD_UNREAD, "ValidationError") from None

    async def send(
        self,
        agent: A2AConfig,
        task: BackendTask,
        text: str,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        """A turn: one ``SendMessage``, its context the cursor (BCK-25)."""
        prior = task.backend_state
        message: dict[str, Any] = {
            "messageId": str(uuid4()),
            "role": "ROLE_USER",
            "parts": [{"text": text}],
        }
        if cursor := prior.get("cursor"):
            message["contextId"] = cursor
        params = {"message": message, "configuration": {"returnImmediately": True}}
        try:
            found = await self._rpc(agent, "SendMessage", params)
            answer = _answer_of(found)
        except RpcFailed as failure:
            return failed(prior, str(failure))
        return result_of(answer, prior)

    async def _rpc(self, agent: A2AConfig, method: str, params: dict[str, Any]) -> Any:
        """One JSON-RPC request to the card's interface: its ``result`` (BCK-25).

        A request to ``card_url``'s origin goes through the shared client with the
        entry's credentials; one to any other through the outbound guard with
        none, reading no credential (BCK-36, BCK-37).

        Raises:
            RpcFailed: the request failed, with the turn's text.
            NoCredential: a ``headers`` reference found nothing (CFG-23).
        """
        interface = await self.interface(agent)
        if interface.tenant:
            params = {"tenant": interface.tenant, **params}
        body = {
            "jsonrpc": "2.0",
            "id": str(uuid4()),
            "method": method,
            "params": params,
        }
        ours = {
            "Content-Type": "application/json",
            "A2A-Version": interface.protocol_version or "",
        }
        if carries_credentials(interface.url, [origin_of(agent.card_url)]):
            client, headers = self._client, _over(credentials(agent), ours)
        else:
            client, headers = self._strangers.client(), ours
        try:
            with anyio.fail_after(agent.timeout):
                response = await client.post(
                    interface.url,
                    json=body,
                    headers=headers,
                    timeout=agent.timeout,
                    follow_redirects=False,  # BCK-14, whatever the client says
                )
        except StrangerRefused as refused:
            raise RpcFailed(REFUSED.format(reason=refused.reason)) from None
        except TimeoutError:
            raise RpcFailed(timed_out(agent.timeout)) from None
        except httpx2.TransportError as exc:
            raise RpcFailed(transport_failure(exc)) from None
        except (httpx2.HTTPError, httpx2.InvalidURL):
            raise RpcFailed(UNREAD_ANSWER) from None
        status = response.status_code
        if 300 <= status < 400:
            # BCK-14: never followed.
            raise RpcFailed(
                f"the agent answered HTTP {status}; redirects are not followed"
            )
        if not 200 <= status < 300:
            raise RpcFailed(f"the agent answered HTTP {status}")
        try:
            found = response.json()
        except ValueError:
            raise RpcFailed(NOT_JSON) from None
        if not isinstance(found, dict):
            raise RpcFailed(UNREAD_ANSWER)
        error = found.get("error")
        if isinstance(error, dict) and type(error.get("code")) is int:
            # The code alone: the remote's message may quote anything (BCK-25).
            raise RpcFailed(RPC_ERROR.format(code=error["code"]))
        if "result" not in found:
            raise RpcFailed(UNREAD_ANSWER)
        return found["result"]


def _answer_of(result: Any) -> wire.Task | wire.Message:
    """``SendMessage``'s result: a task or a message (BCK-26).

    Raises:
        RpcFailed: it is neither.
    """
    try:
        found = wire.SendMessageResult.model_validate(result)
    except ValidationError:
        raise RpcFailed(UNREAD_ANSWER) from None
    return found.task or found.message  # type: ignore[return-value]
