"""Fakes for the backend tests. No network: every host is under example.com."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import anyio
import httpx2
from pydantic import SecretStr
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import (
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Route

from kubed.hotline.backends import AgentAuth, TurnResult
from kubed.hotline.backends.openai_responses import OpenAIResponsesConfig
from kubed.hotline.domain import PendingInput, TextPart
from tests.streaming_asgi import StreamingASGITransport


@dataclass
class FakeTask:
    """The part of a task a backend reads (``backends.BackendTask``)."""

    task_id: str = "tsk_1"
    context_id: str = "ctx_1"
    caller: str = "default/alice"
    tenant: str = "default"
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


@dataclass
class Seen:
    """One request a mock received."""

    method: str
    host: str
    path: str
    headers: dict[str, str]
    json: Any


def client_for(app: Any, streaming: bool = False) -> httpx2.AsyncClient:
    """A client whose every request reaches ``app``. Use it as ``async with``."""
    transport = StreamingASGITransport(app) if streaming else httpx2.ASGITransport(app)
    return httpx2.AsyncClient(transport=transport)


def _error(status: int, code: str, message: str | None = None, **more: Any) -> Response:
    error = {"type": "invalid_request_error", "code": code, **more}
    return JSONResponse({"error": {**error, "message": message or code}}, status)


def _message(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }


def _response(response_id: str, output: list, status: str = "completed", **more: Any):
    return {
        "id": response_id,
        "object": "response",
        "status": status,
        "output": output,
        **more,
    }


class _Mock:
    def __init__(self) -> None:
        self.requests: list[Seen] = []
        self._count = 0

    async def _seen(self, request: Request) -> Any:
        raw = await request.body()
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = None
        self.requests.append(
            Seen(
                method=request.method,
                host=request.url.hostname or "",
                path=request.url.path,
                headers={k.lower(): v for k, v in request.headers.items()},
                json=body,
            )
        )
        return body

    def _next_id(self) -> str:
        self._count += 1
        return f"resp_{self._count}"


class N8nMock(_Mock):
    """An n8n standalone Agent's webhook channel. ``delay`` holds every
    ``POST /responses`` that long."""

    PUBLIC = "https://n8n-public.example.com/agent-webhook/assistant/approvals"

    # The approvals an "email" input asks.
    calls: tuple[str, ...] = ("call-1", "call-2")

    def __init__(self) -> None:
        super().__init__()
        self._turns: dict[str, int] = {}
        self._pending: dict[str, str] = {}
        # The arguments of each gated call, the items an answered approval's
        # response holds before its message, and text added to every message the
        # agent says: a test may set any of them.
        self.arguments: dict[str, Any] = {"to": "ana@example.com"}
        self.answered_items: list[dict[str, Any]] = []
        self.adds = ""
        # How long every ``POST /responses`` is held before it is answered.
        self.delay = 0.0
        base = "/agent-webhook/assistant"
        self.app = Starlette(
            routes=[
                Route(f"{base}/responses", self._responses, methods=["POST"]),
                Route(
                    f"{base}/approvals/{{run}}/{{call}}",
                    self._approval,
                    methods=["POST"],
                ),
            ]
        )

    def release(self) -> None:
        """Nothing to let go: no handler is ever held. ``serving`` calls it."""

    def _refused(self, request: Request) -> Response | None:
        if request.headers.get("authorization") != "Bearer n8n-token":
            return _error(401, "unauthorized")
        return None

    async def _responses(self, request: Request) -> Response:
        body = await self._seen(request)
        if self.delay:
            await anyio.sleep(self.delay)
        if refused := self._refused(request):
            return refused
        if body.get("stream") is True:
            return _error(
                400,
                "unsupported_parameter",
                "Unsupported parameter: stream",
                param="stream",
            )
        conversation = body.get("conversation")
        if conversation is None:
            conversation = f"conv_{len(self._turns) + 1}"
            self._turns[conversation] = 0
        elif conversation not in self._turns:
            return _error(404, "conversation_not_found", "Conversation not found")
        self._turns[conversation] += 1
        if "email" in str(body.get("input")):
            output = [_message(f"I need approval.{self.adds}")]
            for call in self.calls:
                self._pending[call] = conversation
                output.append(self._asks(call))
        else:
            turn = self._turns[conversation]
            output = [_message(f"turn {turn} of {conversation}")]
        return JSONResponse(
            _response(self._next_id(), output, conversation={"id": conversation})
        )

    def _asks(self, call: str) -> dict[str, Any]:
        return {
            "type": "approval_request",
            "id": call,
            "name": "send_email",
            "display_name": "Send email",
            "arguments": self.arguments,
            "supports_session_approval": True,
            "url": f"{self.PUBLIC}/run-1/{call}",
        }

    async def _approval(self, request: Request) -> Response:
        body = await self._seen(request)
        if refused := self._refused(request):
            return refused
        call = request.path_params["call"]
        if request.path_params["run"] != "run-1" or call not in self._pending:
            return _error(404, "approval_not_found", "Approval not found")
        conversation = self._pending.pop(call)
        if body.get("approved"):
            said = f"{call} approved"
        else:
            said = f"{call} rejected: {body.get('reason')}"
        output = [*self.answered_items, _message(f"{said}{self.adds}")]
        return JSONResponse(
            _response(self._next_id(), output, conversation={"id": conversation})
        )


class ReAsk(N8nMock):
    """n8n whose agent asks ``call-1`` alone, then asks ``call-1`` again once its
    first answer is in: a model that numbers its tool calls per run reuses an id."""

    calls = ("call-1",)

    def __init__(self) -> None:
        super().__init__()
        self.asked_again = False

    async def _approval(self, request: Request) -> Response:
        call = request.path_params["call"]
        conversation = self._pending.get(call)
        answered = await super()._approval(request)
        if self.asked_again or call != "call-1" or conversation is None:
            return answered
        self.asked_again = True
        self._pending[call] = conversation
        output = [_message("once more"), self._asks(call)]
        return JSONResponse(
            _response(self._next_id(), output, conversation={"id": conversation})
        )


class OpenAIMock(_Mock):
    """An OpenAI-style Responses endpoint. Build it inside a test: it holds an
    event, which needs a running loop.

    A background create answers ``queued``, and ``GET /v1/responses/{id}`` answers
    ``in_progress`` until ``finish(id)``; a "deploy" asks its approval at once,
    background or not, so the answer's turn is the job. ``script`` makes the next GET answer a
    status of its own, and ``delay`` holds every create and GET that long.
    ``POST /notify`` stands for a notifier's webhook: it is seen and answers 204."""

    def __init__(self, require_auth: bool = True) -> None:
        super().__init__()
        self.require_auth = require_auth
        self.delay = 0.0
        self.arrived = anyio.Event()
        # An input of "gated", or an approval answered with the reason "gated", waits
        # on ``gate`` and is counted in ``waiting`` while it does: a test holds a turn
        # running until it sets ``gate``. An anyio Event can't be reset, so once
        # ``gate`` is set every later "gated" input passes straight through.
        self.gate = anyio.Event()
        self.waiting = 0
        self.released = False
        self._held: set[anyio.CancelScope] = set()
        self.closed = False
        self.cancelled: list[str] = []
        self._chain: dict[str, int] = {}
        # A background response's status, by its id.
        self._jobs: dict[str, str] = {}
        # What the next GETs answer before any job is read: a status and headers.
        self._script: list[tuple[int, dict[str, str]]] = []
        self._conversations: dict[str, int] = {}
        self.app = Starlette(
            routes=[
                Route("/v1/conversations", self._conversation, methods=["POST"]),
                Route("/v1/responses", self._responses, methods=["POST"]),
                Route("/v1/responses/{id}", self._check, methods=["GET"]),
                Route("/v1/responses/{id}/cancel", self._cancel, methods=["POST"]),
                Route("/notify", self._notified, methods=["POST"]),
            ]
        )

    def _refused(self, request: Request) -> Response | None:
        if self.require_auth and request.headers.get("authorization") != (
            "Bearer sk-test"
        ):
            return _error(401, "invalid_api_key")
        return None

    @contextmanager
    def _holding(self) -> Iterator[anyio.CancelScope]:
        """A handler held until the client goes away or ``release()`` lets it go."""
        scope = anyio.CancelScope()
        if self.released:
            scope.cancel()
        self._held.add(scope)
        try:
            with scope:
                yield scope
        finally:
            self._held.discard(scope)

    def finish(self, response_id: str, status: str = "completed") -> None:
        """The background response ``response_id`` is ``status`` from now on."""
        self._jobs[response_id] = status

    def script(self, status: int, headers: dict[str, str] | None = None) -> None:
        """The next GET not yet scripted answers ``status`` with ``headers``: a
        ``3xx`` with no body, anything else an error body."""
        self._script.append((status, headers or {}))

    def release(self) -> None:
        """Lets every held handler go, at a test's end, so the server's teardown
        isn't left waiting on a turn: sets ``gate``, and ends a ``hang`` or a slow
        cancel (each then answers as it would have). It records no cancel and never
        sets ``closed``: those stay what the client did."""
        self.released = True
        self.gate.set()
        for scope in list(self._held):
            scope.cancel()

    async def _hang(self) -> None:
        self.arrived.set()
        with self._holding() as held:
            try:
                await anyio.sleep_forever()
            finally:
                if not held.cancel_called:
                    self.closed = True

    async def _responses(self, request: Request) -> Response:
        body = await self._seen(request)
        if self.delay:
            await anyio.sleep(self.delay)
        given = body.get("input")
        if given == "leak":
            return _error(
                401,
                "invalid_api_key",
                "bad key sk-test for https://bot:pw@openai.example.com",
            )
        if refused := self._refused(request):
            return refused
        if "model" not in body:
            return _error(400, "missing_required_parameter", param="model")
        previous = body.get("previous_response_id")
        if previous is not None and previous not in self._chain:
            return _error(400, "previous_response_not_found")
        conversation = body.get("conversation")
        if conversation is not None and previous is not None:
            return _error(400, "conversation_and_previous_response_id")
        if conversation is not None and conversation not in self._conversations:
            return _error(404, "conversation_not_found")
        response_id = self._next_id()
        self._chain[response_id] = self._chain.get(previous, 0) + 1
        # An approval answered with the reason "gated" waits the same way: a test
        # holds an answered task working.
        gated_answer = isinstance(given, list) and any(
            isinstance(i, dict) and i.get("reason") == "gated" for i in given
        )
        if given == "gated" or gated_answer:
            self.waiting += 1
            try:
                with self._holding():
                    await self.gate.wait()
            finally:
                self.waiting -= 1
        if body.get("stream") is True:
            return StreamingResponse(
                self._stream(response_id, given), media_type="text/event-stream"
            )
        if given == "hang":
            await self._hang()
        if given == "garbage":
            return PlainTextResponse("not json")
        asks = given in ("deploy", "deploy twice") and "tools" in body
        if body.get("background") is True and not asks:
            self._jobs[response_id] = "in_progress"
            return JSONResponse(_response(response_id, [], "queued"))
        if isinstance(given, list):
            answer = next(
                (i for i in given if i.get("type") == "mcp_approval_response"), None
            )
            if answer is not None and "tools" not in body:
                return _error(400, "missing_tools")
            if answer is not None and answer["approve"]:
                call = {"type": "mcp_call", "id": "mcp_1", "name": "deploy"}
                output = [call, _message("deployed")]
            else:
                why = (answer or {}).get("reason", "")
                output = [_message(f"not deployed: {why}")]
            return JSONResponse(_response(response_id, output))
        if asks:
            # "deploy twice" asks two approvals: ``mcpr_<n>`` and ``mcpr_<n>b``.
            ids = [f"mcpr_{self._count}"]
            if given == "deploy twice":
                ids.append(f"mcpr_{self._count}b")
            items = [
                {
                    "type": "mcp_approval_request",
                    "id": item_id,
                    "name": "deploy",
                    "arguments": '{"env": "prod"}',
                    "server_label": "ops",
                }
                for item_id in ids
            ]
            return JSONResponse(_response(response_id, items))
        turn = self._chain[response_id]
        inside = {"conversation": {"id": conversation}} if conversation else {}
        output = [_message(f"turn {turn}")]
        return JSONResponse(_response(response_id, output, **inside))

    async def _conversation(self, request: Request) -> Response:
        await self._seen(request)
        if refused := self._refused(request):
            return refused
        conversation = f"conv_{len(self._conversations) + 1}"
        self._conversations[conversation] = 0
        return JSONResponse({"id": conversation, "object": "conversation"})

    async def _stream(self, response_id: str, given: Any):
        sequence = 0

        def event(kind: str, **fields: Any) -> bytes:
            nonlocal sequence
            data = json.dumps({"type": kind, "sequence_number": sequence, **fields})
            sequence += 1
            return f"event: {kind}\ndata: {data}\n\n".encode()

        started = _response(response_id, [], "in_progress")
        yield event("response.created", response=started)
        if given == "error":
            yield event("error", code="server_error", message="the model is down")
            return
        if given == "noisy":
            yield b": keepalive\n\n"
            yield event(
                "response.queued", response=_response(response_id, [], "queued")
            )
            yield event("response.in_progress", response=started)
            yield event("response.web_search_call.in_progress", item_id="ws_1")
            yield b": keepalive\n\n"
        if given == "fail":
            failed = _response(response_id, [], "failed", error={"message": "boom"})
            yield event("response.failed", response=failed)
            return
        if given == "hang":
            yield event("response.output_text.delta", delta="…")
            await self._hang()
        yield event("response.output_text.delta", delta="Hel")
        if given == "cut":
            return
        yield event("response.output_text.delta", delta="lo")
        item = _message("Hello")
        yield event("response.output_item.done", item=item)
        yield event("response.completed", response=_response(response_id, [item]))

    async def _check(self, request: Request) -> Response:
        await self._seen(request)
        if self.delay:
            await anyio.sleep(self.delay)
        if refused := self._refused(request):
            return refused
        if self._script:
            status, headers = self._script.pop(0)
            if 300 <= status < 400:
                return Response(status_code=status, headers=headers)
            answer = _error(status, f"http_{status}")
            answer.headers.update(headers)
            return answer
        response_id = request.path_params["id"]
        status = self._jobs.get(response_id)
        if status is None:
            return _error(404, "response_not_found")
        output = [_message("done")] if status == "completed" else []
        return JSONResponse(_response(response_id, output, status))

    async def _notified(self, request: Request) -> Response:
        """A notifier's webhook (MAIL-38), pointed at the mock: seen, and answered."""
        await self._seen(request)
        return Response(status_code=204)

    async def _cancel(self, request: Request) -> Response:
        await self._seen(request)
        response_id = request.path_params["id"]
        self.cancelled.append(response_id)
        if response_id == "resp_gone":
            return _error(404, "response_not_found")
        if response_id == "resp_405":
            return PlainTextResponse("Method Not Allowed", 405)
        if response_id == "resp_slow":
            with self._holding():
                await anyio.sleep_forever()
        return JSONResponse(_response(response_id, [], "cancelled"))
