"""``a2a``: an agent on any A2A 1.0 server, kagent's among them, reached over
JSON-RPC from its card (BCK-24 to BCK-26, BCK-38).

An entry names the card, and its agents are configured by hand, as any backend's
are (CFG-15).
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, NamedTuple
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import anyio
import httpx2
from kubed.mcp import ConfigError
from pydantic import Field, SecretStr, ValidationError, field_validator

from ..a2a import wire
from ..a2a.mapping import JSON
from ..a2a.wire import RemoteCard, RemoteInterface
from ..domain import AgentCapabilities, TaskState
from .a2a_hitl import HITL, HUMAN_INPUT, response_of
from .a2a_mapping import (
    CARD_UNREAD,
    NO_INTERFACE,
    NOT_JSON,
    REFUSED,
    REPLY,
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
    Answer,
    Backend,
    BackendConfig,
    BackendTask,
    NoCredential,
    Progress,
    TurnResult,
    UnknownInputError,
    auth_headers,
)
from .errors import retry_after, timed_out, transport_failure
from .mapping import failed
from .outbound import (
    Origin,
    StrangerClient,
    StrangerRefused,
    carries_credentials,
    origin_if_valid,
    origin_of,
)

log = logging.getLogger(__name__)

# What a card_url whose path is empty or "/" is read at (BCK-24).
WELL_KNOWN = "/.well-known/agent-card.json"
# The longest a failed card read waits before it is tried again (BCK-24).
RETRY_CARD = 60.0
# The most of a card's body read: past it, the read fails (BCK-24).
CARD_MAX = 1_048_576
# The most of a JSON-RPC answer's body read: past it, the request fails (BCK-25). An
# answer carries artifacts, so it is larger than a card.
ANSWER_MAX = 8 * 1_048_576

# Seconds a best-effort cancel may take (BCK-16): a module name, so a test can
# shorten it.
CANCEL_TIMEOUT: float = 2.0
# The remote states after which nothing runs to cancel (BCK-16).
_ENDED = frozenset(
    {
        "TASK_STATE_COMPLETED",
        "TASK_STATE_FAILED",
        "TASK_STATE_CANCELED",
        "TASK_STATE_REJECTED",
    }
)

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
    a fixed text, or BCK-14's, never the remote's own words.

    ``again`` marks a failure a check meets as if the job were unfinished (BCK-33):
    a transport error, a timeout, a ``429`` or a ``5xx``, and ``check_after`` is a
    ``429``'s ``Retry-After``."""

    def __init__(
        self, text: str, *, again: bool = False, check_after: float | None = None
    ) -> None:
        super().__init__(text)
        self.again = again
        self.check_after = check_after


@dataclass
class _Held:
    """A card read: the last card read, or None while none ever was, when the next
    read is due, and why the last read failed, if it did."""

    card: RemoteCard | None
    due: float
    failure: str | None = None


class _Read(NamedTuple):
    """What decides how a card is read (BCK-24), so what a kept read is known by: the
    entry, whose credentials go with it, the filled ``card_url``, and a live agent's
    source's origins and networks. Two sources that read a card differently share no
    read."""

    backend: str | None
    card_url: str
    origins: tuple[Origin, ...] | None
    networks: tuple[str, ...] | None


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


def _credentialed(agent: A2AConfig, url: str) -> bool:
    """Whether a request to ``url`` carries the entry's credentials: its origin is
    one of the agent's, a live agent's source's or else ``card_url``'s (BCK-36)."""
    origins = agent.origins
    if origins is None:
        origins = (origin_of(agent.card_url),)
    return carries_credentials(url, origins)


async def _body(response: httpx2.Response, most: int) -> bytes | None:
    """The response's body, decoded and read as it comes, or None as soon as it is past
    ``most`` bytes: a few KiB on the wire may open to gigabytes."""
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > most:
            return None
    return bytes(body)


def card_address(card_url: str) -> str:
    """BCK-24: ``card_url`` as given, or with the well-known path when its own is
    empty or ``/``, as ``a2a-go``'s client reads it."""
    parts = urlsplit(card_url)
    if parts.path in ("", "/"):
        return urlunsplit(parts._replace(path=WELL_KNOWN))
    return card_url


class Answered(NamedTuple):
    """A request's ``result``, and the extensions the request activated (BCK-30)."""

    result: Any
    activated: tuple[str, ...]


def _usable(url: str) -> bool:
    """BCK-24: an absolute ``http://`` or ``https://`` URL with a host, which the
    HTTP client takes."""
    origin = origin_if_valid(url)
    return (
        origin is not None and origin.scheme in ("http", "https") and bool(origin.host)
    )


def _taken(card: RemoteCard) -> RemoteInterface:
    """BCK-24: the card's first JSON-RPC interface of A2A 1.0 whose ``url`` is
    usable.

    Raises:
        RpcFailed: the card offers none, naming each binding and version it did.
    """
    for offered in card.supported_interfaces:
        version = offered.protocol_version or ""
        if (
            offered.protocol_binding == "JSONRPC"
            and (version == "1.0" or version.startswith("1.0."))
            and _usable(offered.url)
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
    capabilities: ClassVar[AgentCapabilities] = AgentCapabilities(approvals=True)

    def __init__(self, client: httpx2.AsyncClient, strangers: StrangerClient) -> None:
        self._client = client
        self._strangers = strangers
        self._cards: dict[_Read, _Held] = {}

    async def interface(self, agent: A2AConfig) -> RemoteInterface:
        """The interface ``agent``'s requests go to (BCK-24), from its card, read
        again once ``card_ttl`` old.

        Raises:
            RpcFailed: the card was never read, or offers no interface Hotline
                speaks.
            NoCredential: a ``headers`` reference found nothing (CFG-23).
        """
        return _taken(await self._held_card(agent))

    async def _held_card(self, agent: A2AConfig) -> RemoteCard:
        """``agent``'s card, from the cache, read again once ``card_ttl`` old
        (BCK-24).

        Raises:
            RpcFailed: the card was never read.
            NoCredential: a ``headers`` reference found nothing (CFG-23).
        """
        key = _Read(agent.backend, agent.card_url, agent.origins, agent.networks)
        now = _clock()
        held = self._cards.get(key)
        if held is None or now >= held.due:
            held = await self._read(agent, held, now)
            self._cards[key] = held
        if held.card is None:
            raise RpcFailed(held.failure or CARD_UNREAD)
        return held.card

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
        """One ``GET`` of the card, within ``timeout``, following no redirect, its
        body read as it comes and stopped past ``CARD_MAX`` (BCK-24). On one of the
        agent's origins it carries the entry's credentials; on any other it goes
        through the outbound guard with none (BCK-36, BCK-37)."""
        url = card_address(agent.card_url)
        if origin_if_valid(url) is None:
            raise _Unread(CARD_UNREAD, "InvalidURL")
        own_origin = False
        try:
            own_origin = _credentialed(agent, url)
            if own_origin:
                client, headers = self._client, credentials(agent)
            else:
                client, headers = self._strangers.client(agent.networks or ()), {}
            with anyio.fail_after(agent.timeout):
                async with client.stream(
                    "GET",
                    url,
                    headers=headers,
                    timeout=agent.timeout,
                    follow_redirects=False,  # BCK-14, whatever the client says
                ) as response:
                    if response.status_code != 200:
                        raise _Unread(CARD_UNREAD, f"HTTP {response.status_code}")
                    body = await _body(response, CARD_MAX)
                    if body is None:
                        raise _Unread(CARD_UNREAD, "TooLarge")
        except StrangerRefused:
            raise _Unread(CARD_UNREAD, "StrangerRefused") from None
        except TimeoutError:
            raise _Unread(timed_out(agent.timeout), "TimeoutError") from None
        except httpx2.TransportError as exc:
            text = transport_failure(exc, quoted=own_origin)
            raise _Unread(text, type(exc).__name__) from None
        except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
            raise _Unread(CARD_UNREAD, type(exc).__name__) from None
        try:
            return RemoteCard.model_validate_json(body)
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
        return await self._send_message(agent, task, text)

    async def answer(
        self,
        agent: A2AConfig,
        task: BackendTask,
        answers: Mapping[str, Answer],
        reason: str | None,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        """BCK-26: the answer to the remote's one open question, ``reply``, sent as
        its text in one ``SendMessage`` on the remote task. ``reason`` adds nothing:
        an open question's answer is the caller's text already. Inputs the remote
        listed are answered by their ids (``_answer_listed``), and a kagent pause in
        ``backend_state`` as BCK-30 says (``_answer_pause``).

        Raises:
            UnknownInputError: an input the pause doesn't have, or one not pending,
                before any request.
        """
        if isinstance(pause := task.backend_state.get("pause"), dict):
            return await self._answer_pause(agent, task, pause, answers, reason)
        if task.backend_state.get("inputs"):
            return await self._answer_listed(agent, task, answers, reason)
        pending = {p.input_id for p in task.pending_inputs}
        for input_id in answers:
            if input_id != REPLY or input_id not in pending:
                raise UnknownInputError(input_id)
        if REPLY not in answers:
            raise UnknownInputError("")
        return await self._send_message(
            agent, task, str(answers[REPLY]), on=task.backend_state.get("task_id")
        )

    async def _answer_listed(
        self,
        agent: A2AConfig,
        task: BackendTask,
        answers: Mapping[str, Answer],
        reason: str | None,
    ) -> TurnResult:
        """BCK-26: the answers to inputs the remote listed, in one ``inputs`` data
        part, with ``reason`` as the text. An input left out is the remote's to keep
        pending. A text never goes alone: another Hotline takes one as accepting
        every input (A2A-9).

        Raises:
            UnknownInputError: an input not pending, or none, before any request.
        """
        pending = {p.input_id for p in task.pending_inputs}
        for input_id in answers:
            if input_id not in pending:
                raise UnknownInputError(input_id)
        if not answers:
            raise UnknownInputError("")
        return await self._send_message(
            agent,
            task,
            reason,
            on=task.backend_state.get("task_id"),
            inputs=answers,
        )

    async def _answer_pause(
        self,
        agent: A2AConfig,
        task: BackendTask,
        pause: dict[str, Any],
        answers: Mapping[str, Answer],
        reason: str | None,
    ) -> TurnResult:
        """BCK-30: the answers join those held for the pause, a rejection's with
        ``reason``. While an id of the pause has none, nothing is sent and the task
        waits on the rest; the answer that completes it sends the one response.

        Raises:
            UnknownInputError: an input not pending, or not the pause's, before any
                request. Nothing held changes.
        """
        pending = {p.input_id for p in task.pending_inputs}
        for input_id in answers:
            if input_id not in pending or input_id not in pause["ids"]:
                raise UnknownInputError(input_id)
        if not answers:
            raise UnknownInputError("")
        held = dict(pause["held"])
        for input_id, value in answers.items():
            given: dict[str, Any] = {"value": value}
            if value is False and isinstance(reason, str) and reason:
                given["reason"] = reason
            held[input_id] = given
        pause = {**pause, "held": held}
        prior = task.backend_state
        if any(input_id not in held for input_id in pause["ids"]):
            return TurnResult(
                state=TaskState.INPUT_REQUIRED,
                pending_inputs=[
                    p for p in task.pending_inputs if p.input_id not in answers
                ],
                backend_state={**prior, "pause": pause},
                cursor=prior.get("cursor"),
            )
        return await self._send_message(
            agent,
            task,
            HUMAN_INPUT,
            on=prior.get("task_id"),
            hitl=response_of(pause),
        )

    async def _send_message(
        self,
        agent: A2AConfig,
        task: BackendTask,
        text: str | None,
        *,
        on: Any = None,
        inputs: Mapping[str, Answer] | None = None,
        hitl: dict[str, Any] | None = None,
    ) -> TurnResult:
        """One ``SendMessage`` of ``text``, on the remote task ``on`` when given
        (BCK-25, BCK-26). With ``sender``, its ``metadata`` names the caller as
        ``<namespace>/<name>``, and nothing else of who sends (BCK-38). ``inputs``
        go before the text, as one data part (BCK-26). ``hitl`` is
        kagent's response to a pause, which the message carries under the
        extension it lists (BCK-30)."""
        prior = task.backend_state
        parts: list[dict[str, Any]] = []
        if inputs is not None:
            parts.append({"data": {"inputs": dict(inputs)}, "mediaType": JSON})
        if text or inputs is None:
            parts.append({"text": text})
        message: dict[str, Any] = {
            "messageId": str(uuid4()),
            "role": "ROLE_USER",
            "parts": parts,
        }
        if cursor := prior.get("cursor"):
            message["contextId"] = cursor
        if on:
            message["taskId"] = on
        if hitl is not None:
            message["extensions"] = [HITL]
            message["metadata"] = {HITL: hitl}
        params: dict[str, Any] = {
            "message": message,
            "configuration": {"returnImmediately": True},
        }
        if agent.sender:
            # Here, not at the top: domain.identity imports the config, which
            # discovers this module while it loads.
            from ..domain.identity import plain

            params["metadata"] = {"hotline_sender": plain(task.caller)}
        try:
            found = await self._rpc(agent, "SendMessage", params)
            answer = _answer_of(found.result)
        except RpcFailed as failure:
            return failed(prior, str(failure))
        return result_of(answer, prior, activated=found.activated)

    async def check(
        self,
        agent: A2AConfig,
        task: BackendTask,
        payload: Mapping[str, Any] | None = None,
    ) -> TurnResult:
        """BCK-33: one ``GetTask`` on the remote task, whose answer maps as a send's
        does (BCK-26). A transport error, a timeout, a ``429`` or a ``5xx`` is
        pending again, a ``429``'s wait as ``check_after``. A failed result is not
        cancelled here: the hub tells ``cancel``. A ``headers`` reference that finds
        nothing raises ``NoCredential``, and the hub checks again (CFG-23)."""
        prior = task.backend_state
        job = prior.get("task_id")
        if not isinstance(job, str) or not job:
            return failed(prior, UNREAD_ANSWER)
        try:
            found = await self._rpc(agent, "GetTask", {"id": job})
            remote = _task_of(found.result)
        except RpcFailed as failure:
            if failure.again:
                log.info("a check of task %s failed; it is checked again", task.task_id)
                return _still(prior, job, failure.check_after)
            return failed(prior, str(failure))
        return result_of(remote, prior, activated=found.activated)

    async def cancel(self, agent: A2AConfig, task: BackendTask) -> None:
        """BCK-16: one ``CancelTask`` on the remote task, within
        ``CANCEL_TIMEOUT``, shielded; whatever it answers is ignored, and it never
        raises. Nothing is sent once the remote state last seen is terminal. A
        process that never read the card reads it first, within the same bound:
        the ``unjob:`` and ``input:`` timers run on any replica (BCK-16)."""
        state = task.backend_state
        job = state.get("task_id")
        if not job or state.get("remote_state") in _ENDED:
            return
        try:
            with anyio.fail_after(CANCEL_TIMEOUT, shield=True):
                await self._rpc(agent, "CancelTask", {"id": job})
        except Exception as exc:  # noqa: BLE001 - a cancel is best effort (BCK-16)
            log.info(
                "task %s: its remote cancel failed (%s)",
                task.task_id,
                type(exc).__name__,
            )

    async def _rpc(
        self, agent: A2AConfig, method: str, params: dict[str, Any]
    ) -> Answered:
        """One JSON-RPC request to the card's interface: its ``result`` (BCK-25),
        and the extensions it activated: kagent's when the card declares it
        (BCK-30), on any interface, as it carries no credential.

        A request to one of the agent's origins goes through the shared client
        with the entry's credentials; one to any other through the outbound guard
        with its networks and none, reading no credential (BCK-36, BCK-37). The body
        of a 2xx is read as it comes and stopped past ``ANSWER_MAX``; any other's is
        not read.

        Raises:
            RpcFailed: the request failed, with the turn's text.
            NoCredential: a ``headers`` reference found nothing (CFG-23).
        """
        card = await self._held_card(agent)
        interface = _taken(card)
        activated = (HITL,) if card.declares(HITL) else ()
        if interface.tenant:
            params = {"tenant": interface.tenant, **params}
        call = {
            "jsonrpc": "2.0",
            "id": str(uuid4()),
            "method": method,
            "params": params,
        }
        ours = {
            "Content-Type": "application/json",
            "A2A-Version": interface.protocol_version or "",
        }
        if activated:
            ours["A2A-Extensions"] = ", ".join(activated)
        own_origin = _credentialed(agent, interface.url)
        if own_origin:
            client, headers = self._client, _over(credentials(agent), ours)
        else:
            client, headers = self._strangers.client(agent.networks or ()), ours
        try:
            with anyio.fail_after(agent.timeout):
                async with client.stream(
                    "POST",
                    interface.url,
                    json=call,
                    headers=headers,
                    timeout=agent.timeout,
                    follow_redirects=False,  # BCK-14, whatever the client says
                ) as response:
                    status = response.status_code
                    good = 200 <= status < 300
                    body = await _body(response, ANSWER_MAX) if good else b""
        except StrangerRefused as refused:
            raise RpcFailed(REFUSED.format(reason=refused.reason)) from None
        except TimeoutError:
            raise RpcFailed(timed_out(agent.timeout), again=True) from None
        except httpx2.TransportError as exc:
            text = transport_failure(exc, quoted=own_origin)
            raise RpcFailed(text, again=True) from None
        except (httpx2.HTTPError, httpx2.InvalidURL):
            raise RpcFailed(UNREAD_ANSWER) from None
        if 300 <= status < 400:
            # BCK-14: never followed.
            raise RpcFailed(
                f"the agent answered HTTP {status}; redirects are not followed"
            )
        if status == 429:
            wait = retry_after(response.headers.get("retry-after"))
            raise RpcFailed(
                f"the agent answered HTTP {status}", again=True, check_after=wait
            )
        if not good:
            raise RpcFailed(f"the agent answered HTTP {status}", again=status >= 500)
        if body is None:
            log.warning(
                "agent %s/%s: its answer could not be read (TooLarge)",
                agent.namespace,
                agent.name,
            )
            raise RpcFailed(UNREAD_ANSWER)
        try:
            found = json.loads(body)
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
        return Answered(found["result"], activated)


def _task_of(result: Any) -> wire.Task:
    """``GetTask``'s result: a task (BCK-26).

    Raises:
        RpcFailed: it is none.
    """
    try:
        return wire.Task.model_validate(result)
    except ValidationError:
        raise RpcFailed(UNREAD_ANSWER) from None


def _still(prior: Mapping[str, Any], job: str, after: float | None) -> TurnResult:
    """A check that learned nothing new: the job runs on, its state as it was
    (BCK-33)."""
    return TurnResult(
        state=TaskState.WORKING,
        backend_state=dict(prior),
        cursor=prior.get("cursor"),
        job=job,
        check_after=after,
    )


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
