"""``openai_responses``: the OpenAI Responses API, as OpenAI, n8n standalone Agents,
gateways and LiteLLM speak it. Hotline's first backend, registered like any other.

Providers differ, and every difference is a field of the backends entry (CFG-15),
never a check on the URL or the brand. The request, the response mapping and the
approvals are BCK-2 to BCK-18.
"""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar, Literal
from urllib.parse import quote, urlsplit, urlunsplit

import anyio
import httpx2
from kubed.mcp import ConfigError
from pydantic import Field, SecretStr, ValidationInfo, model_validator

from ..domain import PendingInput, TaskState
from .base import (
    AgentUrl,
    Answer,
    Backend,
    BackendTask,
    HttpBackendConfig,
    JobEvent,
    NoCredential,
    Progress,
    TurnResult,
    UnknownInputError,
)
from .base import auth_headers as base_auth_headers
from .mapping import failed, map_error, map_response
from .sanitize import redact

Continuity = Literal["previous_response_id", "conversation"]

# The stream events that carry the finished response (BCK-5).
_FINAL = frozenset({"response.completed", "response.incomplete", "response.failed"})
# The events that carry the response while it starts and runs (BCK-5). Every other
# type, and any keepalive line, is skipped.
_STARTED = frozenset({"response.created", "response.queued", "response.in_progress"})

# The states of a response still running (BCK-18): a pending result.
_UNFINISHED = frozenset({TaskState.SUBMITTED, TaskState.WORKING})
# The results after which the next answer is sent (BCK-11): any other stops them.
_ANSWERED = frozenset({TaskState.COMPLETED, TaskState.INPUT_REQUIRED})

# The event types a background response's end is told by (BCK-35); any other is
# read as nothing.
EVENT_TYPES = frozenset(
    {
        "response.completed",
        "response.failed",
        "response.incomplete",
        "response.cancelled",
    }
)

# The statuses of a response that runs no more: nothing is left to cancel (BCK-16).
_TERMINAL = frozenset({"completed", "incomplete", "failed", "cancelled"})

log = logging.getLogger(__name__)

# Seconds a best-effort cancel of a background response may take (BCK-16). A
# module constant, so a test can shorten it.
CANCEL_TIMEOUT: float = 2.0

# The status of a response whose id no URL can name: nothing could check it.
UNCHECKABLE = "the agent's response id cannot be checked"
# The status of an unfinished response that nothing could check (BCK-18).
UNFOLLOWED = "the agent's response is unfinished and has no id to follow"


def _retry_after(value: str | None) -> float | None:
    """BCK-33: the seconds a 429's ``Retry-After`` asks for: whole seconds, or an
    HTTP date from now (a past one waits nothing). Else None: the hub's own pause.
    Too many digits is inf, which the hub clamps."""
    value = (value or "").strip()
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None  # 3.11 raises OverflowError for a huge year
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)  # "-0000": a date in UTC
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def _join(base: str, tail: str) -> str:
    """``tail``'s path appended to ``base``'s, before both queries (BCK-9, BCK-16,
    BCK-33): ``…/responses?api-version=X`` keeps its query at the end. The tail is
    split by hand: ``urlsplit`` would read ``run:1/c`` as a scheme. No fragment."""
    url = urlsplit(base)
    path, _, query = tail.partition("#")[0].partition("?")
    queries = "&".join(q for q in (url.query, query) if q)
    joined = f"{url.path.rstrip('/')}/{path}"
    return urlunsplit((url.scheme, url.netloc, joined, queries, ""))


def _response_url(agent: OpenAIResponsesConfig, response_id: str) -> str | None:
    """The URL of one response, or None for an id a dot segment would swallow."""
    if response_id in (".", ".."):
        return None
    return _join(agent.url, quote(response_id, safe=""))


@dataclass
class _Seen:
    """What an exchange has learned of its response, for a cancel that comes mid-way
    and for a failure that keeps it."""

    response_id: str | None = None
    # A body or a final event said the response runs no more (BCK-16).
    finished: bool = False
    # The last stream event's sequence_number (BCK-5).
    sequence_number: int | None = None

    def read(self, body: Any) -> None:
        """Note a response body's status: a terminal one finishes the response."""
        if isinstance(body, Mapping) and body.get("status") in _TERMINAL:
            self.finished = True

    def kept(self, state: Mapping[str, Any]) -> dict[str, Any]:
        """``state`` with the response id and the stream's sequence learned so far:
        a failed turn loses neither (BCK-5). The cursor is the state's own."""
        kept = dict(state)
        if self.response_id:
            kept["response_id"] = self.response_id
        if self.sequence_number is not None:
            kept["sequence_number"] = self.sequence_number
        return kept


# Hotline's keys in a request's ``metadata``, and the field's limit on its keys (BCK-3).
METADATA_KEYS = (
    "hotline_context_id",
    "hotline_task_id",
    "hotline_sender",
    "hotline_tenant",
)
METADATA_MAX = 16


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
    metadata: bool = Field(
        True,
        description="Send Hotline's context id, task id, sender and tenant in each "
        "request's metadata (BCK-3).",
    )

    url_fields: ClassVar[tuple[str, ...]] = (
        "url",
        "approvals_url",
        "conversations_url",
    )

    @model_validator(mode="after")
    def _metadata_fits(self) -> Any:
        """BCK-3: ``body.metadata`` is an object, and its distinct keys, Hotline's
        four included unless ``metadata`` is false, are at most 16. Checked on the
        entry and on each resolved agent, whose ``body`` is its own."""
        own = self.body.get("metadata", {})
        if not isinstance(own, dict):
            raise ValueError("body.metadata must be an object")
        keys = set(own) | (set(METADATA_KEYS) if self.metadata else set())
        if len(keys) > METADATA_MAX:
            ours = " with Hotline's four" if self.metadata else ""
            raise ValueError(f"body.metadata has more than {METADATA_MAX} keys{ours}")
        return self

    @model_validator(mode="after")
    def _queue_false_needs_conversation(self, info: ValidationInfo) -> Any:
        """BCK-31: two open responses would split a ``previous_response_id`` chain.
        An entry is checked once, by its own name; ``queue`` is no agent's, so a
        resolved agent has nothing new to check."""
        if (info.context or {}).get("resolving"):
            return self
        if not self.queue and self.continuity != "conversation":
            raise ValueError(
                f"backend {self.name}: queue: false needs continuity: conversation"
            )
        return self


def _token(agent: OpenAIResponsesConfig) -> str | None:
    """The agent's token, as ``_scrub`` takes it out. A reference is read now, and
    one that finds nothing is no token (CFG-21): there is nothing of it to take out,
    and ``_scrub`` never raises."""
    token = agent.auth.token
    if not isinstance(token, SecretStr):
        return None
    try:
        return token.get_secret_value()
    except ConfigError:
        return None


def auth_headers(agent: OpenAIResponsesConfig) -> dict[str, str]:
    """BCK-2: the agent's auth as headers (``base.auth_headers``)."""
    return base_auth_headers(agent.auth)


def _steps(
    approvals: Mapping[str, Any], answers: Mapping[str, Answer]
) -> list[tuple[str, list[tuple[str, Answer]]]]:
    """The requests ``answers`` make, in order: one per ``n8n`` answer, and one for
    every ``openai`` answer, where the first of them is."""
    steps: list[tuple[str, list[tuple[str, Answer]]]] = []
    openai: list[tuple[str, Answer]] | None = None
    for input_id, value in answers.items():
        if approvals[input_id]["kind"] == "n8n":
            steps.append(("n8n", [(input_id, value)]))
            continue
        if openai is None:
            openai = []
            steps.append(("openai", openai))
        openai.append((input_id, value))
    return steps


def request_body(
    agent: OpenAIResponsesConfig,
    input: str | list[dict[str, Any]],
    cursor: str | None,
    task: BackendTask,
) -> dict[str, Any]:
    """BCK-3: the agent's ``body``, then Hotline's keys over it, ``metadata``'s
    included unless the entry turns them off. The body is a deep copy: the resolved
    config shares its nested values with the backends entry."""
    body: dict[str, Any] = copy.deepcopy(agent.body)
    body["input"] = input
    if agent.metadata:
        ours = (task.context_id, task.task_id, task.caller, task.tenant)
        body["metadata"] = {
            **body.get("metadata", {}),
            **dict(zip(METADATA_KEYS, ours, strict=True)),
        }
    if cursor is not None:
        body[agent.continuity] = cursor  # BCK-4: the setting is the key's name
    if agent.model is not None:
        body["model"] = agent.model
    body["stream"] = agent.stream
    return body


def _scrub(agent: OpenAIResponsesConfig, result: TurnResult) -> TurnResult:
    """BCK-15: ``result`` with the agent's token and URL userinfo taken out."""
    if result.status_message is None:
        return result
    secrets = [secret for secret in (_token(agent),) if secret]
    clean = redact(result.status_message, secrets)
    return result.model_copy(update={"status_message": clean})


# The transport errors raised before the request reached the agent (BCK-14).
_UNREACHED = (
    httpx2.ConnectError,
    httpx2.ConnectTimeout,
    httpx2.PoolTimeout,
    httpx2.ProxyError,
    httpx2.UnsupportedProtocol,
)


def _transport_failure(exc: httpx2.TransportError) -> str:
    """BCK-14: a connect that failed, a slow agent, or a connection lost after the
    request. A request the client itself refused (``LocalProtocolError``) is named
    only by its type: its text can only quote what was sent, a header's value, the
    token's included, escaped past any redaction."""
    if isinstance(exc, httpx2.LocalProtocolError):
        return f"the request could not be sent ({type(exc).__name__})"
    if isinstance(exc, _UNREACHED):
        return f"could not reach the agent: {exc}"
    if isinstance(exc, (httpx2.ReadTimeout, httpx2.WriteTimeout)):
        return f"the agent took too long to answer ({type(exc).__name__})"
    return f"lost the connection to the agent: {exc}"


def _working(prior: Mapping[str, Any]) -> TurnResult:
    """A check that learned nothing new: the job runs on, its state as it was."""
    return TurnResult(
        state=TaskState.WORKING,
        backend_state=dict(prior),
        cursor=prior.get("cursor"),
    )


async def _events(response: httpx2.Response) -> AsyncIterator[dict[str, Any]]:
    """Each SSE event's JSON. The type is the JSON's own ``type``: an ``event:``
    line is ignored. ``[DONE]`` ends the stream."""
    data: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            data.append(line[5:].strip())
            continue
        if line.strip() or not data:
            continue
        payload, data = "\n".join(data), []
        if payload == "[DONE]":
            return
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


class OpenAIResponsesBackend(Backend[OpenAIResponsesConfig]):
    kind: ClassVar[str] = "openai_responses"
    config = OpenAIResponsesConfig
    agent_fields: ClassVar[tuple[str, ...]] = (
        "model",
        "body",
        "timeout",
        "job_timeout",
    )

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
        state = task.backend_state
        cursor = state.get("cursor")
        if (
            cursor is None
            and agent.continuity == "conversation"
            and agent.conversations_url
        ):
            # BCK-4: OpenAI never makes a conversation, so the first turn does.
            made = await self._create_conversation(agent, state)
            if isinstance(made, TurnResult):
                return made
            cursor = made
            state = {**state, "cursor": made, "conversation_id": made}
        body = request_body(agent, text, cursor, task)
        return await self._exchange(agent, task, agent.url, body, progress, prior=state)

    async def answer(
        self,
        agent: OpenAIResponsesConfig,
        task: BackendTask,
        answers: Mapping[str, Answer],
        reason: str | None,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        """BCK-10 to BCK-12: ``openai`` answers are one request with an item each,
        ``n8n`` answers one POST each, in ``answers`` order, each threading the
        previous result's state; the answers stop at the first result that is
        neither completed nor waiting on input. Inputs left out stay pending."""
        if not answers:
            raise UnknownInputError("")  # nothing to answer: no request is made
        approvals = task.backend_state.get("approvals", {})
        pending = {p.input_id for p in task.pending_inputs}
        for input_id in answers:
            if input_id not in approvals or input_id not in pending:
                raise UnknownInputError(input_id)  # before any request
        state: Mapping[str, Any] = task.backend_state
        result: TurnResult | None = None
        kept = [p for p in task.pending_inputs if p.input_id not in answers]
        kept_ids = {p.input_id for p in kept}
        fresh: list[PendingInput] = []
        brought: dict[str, Any] = {}
        for kind, step in _steps(approvals, answers):
            if kind == "n8n":
                [(input_id, value)] = step
                result = await self._answer_n8n(
                    agent, task, state, approvals[input_id], value, reason, progress
                )
            else:
                result = await self._answer_openai(
                    agent, task, state, step, reason, progress
                )
            if result.state not in _ANSWERED:
                return result
            state = result.backend_state
            seen = kept_ids | {p.input_id for p in fresh}
            fresh += [p for p in result.pending_inputs if p.input_id not in seen]
            brought |= result.backend_state.get("approvals", {})
        assert result is not None  # ``answers`` isn't empty: one step ran
        if kept or fresh:
            result = result.model_copy(
                update={
                    "state": TaskState.INPUT_REQUIRED,
                    "pending_inputs": kept + fresh,
                    "backend_state": {
                        **result.backend_state,
                        "approvals": {
                            key: value
                            for key, value in approvals.items()
                            if key in kept_ids
                        }
                        | brought,
                    },
                }
            )
        return result

    async def _answer_n8n(
        self,
        agent: OpenAIResponsesConfig,
        task: BackendTask,
        state: Mapping[str, Any],
        entry: Mapping[str, Any],
        value: Answer,
        reason: str | None,
        progress: Progress | None,
    ) -> TurnResult:
        """BCK-11: one ``POST <approvals_url>/<path>``."""
        if agent.approvals_url is None:
            return _scrub(
                agent,
                failed(state, f"agent {agent.name} has no approvals_url to answer on"),
            )
        approve = value is True
        url = _join(agent.approvals_url, entry["path"])
        body: dict[str, Any] = {"approved": approve}
        if not approve and reason:
            body["reason"] = reason  # BCK-11; BCK-13: never a scope
        return await self._exchange(agent, task, url, body, progress, prior=state)

    async def _answer_openai(
        self,
        agent: OpenAIResponsesConfig,
        task: BackendTask,
        state: Mapping[str, Any],
        step: list[tuple[str, Answer]],
        reason: str | None,
        progress: Progress | None,
    ) -> TurnResult:
        """BCK-10: one ``POST <url>`` with an ``mcp_approval_response`` per answer."""
        items: list[dict[str, Any]] = []
        for input_id, value in step:
            item: dict[str, Any] = {
                "type": "mcp_approval_response",
                "approval_request_id": input_id,
                "approve": value is True,
            }
            if reason:
                item["reason"] = reason  # BCK-10: the item's own field
            items.append(item)
        key = "cursor" if agent.continuity == "conversation" else "response_id"
        cursor = state.get(key)
        if not isinstance(cursor, str) or not cursor:
            return _scrub(
                agent,
                failed(
                    state,
                    f"the task has no {agent.continuity} to answer the approval with",
                ),
            )
        body = request_body(agent, items, cursor, task)  # BCK-4: exactly one key
        return await self._exchange(agent, task, agent.url, body, progress, prior=state)

    async def cancel(self, agent: OpenAIResponsesConfig, task: BackendTask) -> None:
        response_id = task.backend_state.get("response_id")
        if agent.body.get("background") is True and response_id:
            await self._post_cancel(agent, response_id)

    async def check(
        self,
        agent: OpenAIResponsesConfig,
        task: BackendTask,
        payload: Mapping[str, Any] | None = None,
    ) -> TurnResult:
        """BCK-33: one ``GET <url>/<response_id>`` within ``timeout``, or, given
        ``payload``, that response mapped with no request (BCK-35).

        Still ``queued`` or ``in_progress``, a ``429``, a ``5xx``, a transport error
        or a timeout is pending again: ``job`` kept, with a ``429``'s wait as
        ``check_after``. Anything else is the turn's result. A failed one is not
        cancelled here: the hub tells ``cancel`` (BCK-33)."""
        prior = task.backend_state
        known = prior.get("response_id")
        response_id = known if isinstance(known, str) and known else None
        if payload is not None:
            seen = _Seen(response_id=response_id)
            result = map_response(agent, payload, prior)
            if isinstance(payload.get("id"), str) and payload["id"]:
                seen.response_id = payload["id"]
            return _scrub(agent, self._pending(agent, result, seen, streamed=False))
        url = None if response_id is None else _response_url(agent, response_id)
        if url is None:
            return _scrub(agent, failed(prior, UNCHECKABLE))
        seen = _Seen(response_id=response_id)
        try:
            with anyio.fail_after(agent.timeout):
                result = await self._request(agent, "GET", url, None, prior, None, seen)
        except (TimeoutError, httpx2.TransportError) as exc:
            # Checked again later, as if unfinished; the job limit bounds it.
            log.info("a check of task %s failed: %s", task.task_id, type(exc).__name__)
            result = _working(prior)
        except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
            # Only the type: the text may quote the URL or the body.
            unread = f"the agent's response could not be read: {type(exc).__name__}"
            result = failed(prior, unread)
        return _scrub(agent, self._pending(agent, result, seen, streamed=False))

    def event(
        self, entry: OpenAIResponsesConfig, body: Mapping[str, Any]
    ) -> JobEvent | None:
        """BCK-35: an event of ``EVENT_TYPES`` names its response by ``data.id``.
        When ``data`` is a whole response (it has ``status`` and ``output``), it is
        the payload, and its ``metadata``'s ``hotline_tenant`` and
        ``hotline_task_id`` name the task (BCK-3). Anything else reads as None."""
        if body.get("type") not in EVENT_TYPES:
            return None
        data = body.get("data")
        if not isinstance(data, Mapping):
            return None
        job = data.get("id")
        if not isinstance(job, str) or not job:
            return None
        if "status" not in data or "output" not in data:
            return JobEvent(job=job)
        metadata = data.get("metadata")
        named = metadata if isinstance(metadata, Mapping) else {}
        tenant, task_id = named.get("hotline_tenant"), named.get("hotline_task_id")
        return JobEvent(
            job=job,
            tenant=tenant if isinstance(tenant, str) and tenant else None,
            task_id=task_id if isinstance(task_id, str) and task_id else None,
            payload=dict(data),
        )

    def _pending(
        self,
        agent: OpenAIResponsesConfig,
        result: TurnResult,
        seen: _Seen,
        *,
        streamed: bool,
    ) -> TurnResult:
        """BCK-18: an unfinished ``result`` as a pending one, its ``job`` the id the
        response gave; failed when nothing could check it (no id, an id no URL can
        name, or a streamed response). Any other result as it is."""
        if result.state not in _UNFINISHED:
            return result
        if streamed or not seen.response_id:
            return failed(seen.kept(result.backend_state), UNFOLLOWED)
        if _response_url(agent, seen.response_id) is None:
            return failed(seen.kept(result.backend_state), UNCHECKABLE)
        state = seen.kept(result.backend_state)
        return result.model_copy(
            update={"job": seen.response_id, "backend_state": state}
        )

    async def _exchange(
        self,
        agent: OpenAIResponsesConfig,
        task: BackendTask,
        url: str,
        body: dict[str, Any],
        progress: Progress | None,
        *,
        prior: Mapping[str, Any] | None = None,
    ) -> TurnResult:
        """One request, as a result with no secret in it. A response still running
        is a pending result at once (BCK-18): nothing waits for it here.

        ``agent.timeout`` covers this one request (BCK-14). httpx2's own timeouts
        don't apply on an ASGI transport, so ``fail_after`` is the limit, and httpx2
        is given the same number for real sockets.
        """
        if prior is None:
            prior = task.backend_state
        seen = _Seen()
        try:
            with anyio.fail_after(agent.timeout):
                result = await self._request(
                    agent, "POST", url, body, prior, progress, seen
                )
            streamed = body.get("stream") is True
            result = self._pending(agent, result, seen, streamed=streamed)
        except TimeoutError:
            result = failed(
                seen.kept(prior),
                f"the agent did not answer within {agent.timeout:g} s",
            )
        except httpx2.TransportError as exc:
            result = failed(seen.kept(prior), _transport_failure(exc))
        except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
            # Only the type: the text may quote the URL or the body.
            result = failed(
                seen.kept(prior),
                f"the agent's response could not be read: {type(exc).__name__}",
            )
        except anyio.get_cancelled_exc_class():
            # BCK-16. _request's finally has already closed the request.
            if agent.body.get("background") is True and seen.response_id:
                with anyio.CancelScope(shield=True):
                    await self._post_cancel(agent, seen.response_id)
            raise
        # BCK-16: a failed turn leaves no background response running.
        if (
            result.state is TaskState.FAILED
            and agent.body.get("background") is True
            and seen.response_id
            and not seen.finished
        ):
            with anyio.CancelScope(shield=True):
                await self._post_cancel(agent, seen.response_id)
        return _scrub(agent, result)

    async def _create_conversation(
        self, agent: OpenAIResponsesConfig, prior: Mapping[str, Any]
    ) -> str | TurnResult:
        """BCK-4: ``POST <conversations_url>``. The new id, or the failed turn."""
        assert agent.conversations_url is not None
        try:
            with anyio.fail_after(agent.timeout):
                response = await self._client.post(
                    agent.conversations_url,
                    json={},
                    headers=auth_headers(agent),
                    timeout=agent.timeout,
                    follow_redirects=False,  # BCK-14, whatever the client says
                )
        except TimeoutError:
            wait = f"the agent did not answer within {agent.timeout:g} s"
            return _scrub(agent, failed(prior, wait))
        except httpx2.TransportError as exc:
            return _scrub(agent, failed(prior, _transport_failure(exc)))
        except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
            unread = f"the agent's response could not be read: {type(exc).__name__}"
            return _scrub(agent, failed(prior, unread))
        if 300 <= response.status_code < 400:
            # BCK-14: never followed.
            why = f"the agent answered HTTP {response.status_code}"
            return _scrub(agent, failed(prior, f"{why}; redirects are not followed"))
        if response.status_code >= 400:
            return _scrub(
                agent, map_error(response.status_code, response.content, prior)
            )
        try:
            made = response.json().get("id")
        except (ValueError, AttributeError):
            made = None
        if not isinstance(made, str) or not made:
            return _scrub(agent, failed(prior, "the agent's conversation has no id"))
        return made

    async def _request(
        self,
        agent: OpenAIResponsesConfig,
        method: str,
        url: str,
        body: dict[str, Any] | None,
        prior: Mapping[str, Any],
        progress: Progress | None,
        seen: _Seen,
    ) -> TurnResult:
        stream = body is not None and body.get("stream") is True
        headers = auth_headers(agent)
        if stream:
            headers["Accept"] = "text/event-stream"
        request = self._client.build_request(
            method, url, json=body, headers=headers, timeout=agent.timeout
        )
        # BCK-14: never followed, whatever the client says.
        response = await self._client.send(request, stream=True, follow_redirects=False)
        try:
            if 300 <= response.status_code < 400:
                # BCK-14: never followed, so no credential goes to another host.
                why = f"the agent answered HTTP {response.status_code}"
                return failed(seen.kept(prior), f"{why}; redirects are not followed")
            if method == "GET" and (
                response.status_code == 429 or response.status_code >= 500
            ):
                # BCK-33: a busy or failing agent is no failure of a check. The job
                # is checked again; a 429's wait is the agent's.
                log.info("a check answered HTTP %s", response.status_code)
                if response.status_code != 429:
                    return _working(prior)
                wait = _retry_after(response.headers.get("retry-after"))
                return _working(prior).model_copy(update={"check_after": wait})
            if response.status_code >= 400:
                return map_error(
                    response.status_code, await response.aread(), seen.kept(prior)
                )
            if stream:
                return await self._read_stream(agent, response, prior, progress, seen)
            try:
                data = json.loads(await response.aread())
            except ValueError:
                data = None
            if not isinstance(data, dict):
                return failed(seen.kept(prior), "the agent's response is not JSON")
            result = map_response(agent, data, prior)
            seen.read(data)
            # The body's own id: backend_state may still hold the previous turn's.
            if isinstance(data.get("id"), str) and data["id"]:
                seen.response_id = data["id"]
            return result
        finally:
            # BCK-16: the request is closed even when this task is being cancelled.
            with anyio.CancelScope(shield=True):
                await response.aclose()

    async def _read_stream(
        self,
        agent: OpenAIResponsesConfig,
        response: httpx2.Response,
        prior: Mapping[str, Any],
        progress: Progress | None,
        seen: _Seen,
    ) -> TurnResult:
        """BCK-5: the stream's events as one result."""
        so_far = ""
        items: list[Any] = []
        async for event in _events(response):
            kind = event.get("type")
            if not isinstance(kind, str):
                kind = None  # skipped, as an unknown type is
            sequence = event.get("sequence_number")
            if isinstance(sequence, int):
                # The cursor for resuming a stream (BCK-5): kept on every result.
                prior = {**prior, "sequence_number": sequence}
                seen.sequence_number = sequence
            if kind in _STARTED:
                started = event.get("response")
                started_id = started.get("id") if isinstance(started, Mapping) else None
                if isinstance(started_id, str) and started_id:
                    seen.response_id = started_id
                seen.read(started)
            elif kind == "response.output_text.delta":
                delta = event.get("delta")
                if not isinstance(delta, str):
                    continue
                so_far += delta
                if progress is not None:
                    await progress(so_far)
            elif kind == "response.output_item.done":
                items.append(event.get("item"))
            elif kind == "error":
                code, message = event.get("code"), event.get("message")
                why = (
                    message
                    if isinstance(message, str) and message
                    else "the agent's stream reported an error"
                )
                has_code = isinstance(code, str) and code
                return failed(seen.kept(prior), f"{code}: {why}" if has_code else why)
            elif kind in _FINAL:
                body = event.get("response")
                # The event itself says the response is done, whatever its body.
                seen.finished = True
                final = dict(body) if isinstance(body, Mapping) else {}
                if not final.get("output"):
                    final["output"] = items
                return map_response(agent, final, prior)
            # Any other event: nothing to keep but the sequence.
        return failed(
            seen.kept(prior), "the agent's stream ended before the response finished"
        )

    async def _post_cancel(
        self, agent: OpenAIResponsesConfig, response_id: str
    ) -> None:
        """Best effort: any status, a transport error, a timeout and a token that
        can't be read (``NoCredential``, before any request) are swallowed."""
        base = _response_url(agent, response_id)
        if base is None:
            # A dot segment would be normalized out of the responses path.
            log.debug("cancel of %r skipped: not a response id", response_id)
            return
        url = _join(base, "cancel")
        try:
            with anyio.fail_after(CANCEL_TIMEOUT):
                response = await self._client.post(
                    url,
                    headers=auth_headers(agent),
                    timeout=CANCEL_TIMEOUT,
                    follow_redirects=False,  # BCK-14, whatever the client says
                )
            log.debug("cancel of %s answered %s", response_id, response.status_code)
        except (
            httpx2.HTTPError,
            httpx2.InvalidURL,
            TimeoutError,
            NoCredential,
        ) as exc:
            log.debug("cancel of %s failed: %s", response_id, type(exc).__name__)
