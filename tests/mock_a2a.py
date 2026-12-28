"""A mock A2A 1.0 server: one agent's card, and its JSON-RPC interface.

Every body it serves is literal ProtoJSON a test writes from a2a.proto v1.0, never
dumped from ``kubed.hotline.a2a.wire``, so a wire model that drifts from the proto
fails a test. Reach it with ``tests.mock_backends.client_for(mock.app)``.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from kubed.hotline.backends import BackendRegistry
from kubed.hotline.backends.a2a import A2ABackend, A2AConfig
from kubed.hotline.backends.base import AgentEntry
from kubed.hotline.backends.outbound import StrangerClient, origin_of
from kubed.hotline.backends.registry import resolve
from kubed.hotline.main import build, create_app
from tests.fakes import load_file
from tests.mock_backends import client_for

CARD_PATH = "/kagent/agents/kagent/foo/.well-known/agent-card.json"
RPC_URL = "https://gateway.example.com/kagent/api/a2a/kagent/foo/"

# A card as kagent serves one: its JSON-RPC interface first, and no tenant.
CARD: dict[str, Any] = {
    "name": "foo",
    "description": "Runs cluster checks.",
    "version": "0.1.0",
    "supportedInterfaces": [
        {"url": RPC_URL, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    ],
    "capabilities": {"streaming": True},
    "defaultInputModes": ["text"],
    "defaultOutputModes": ["text"],
    "skills": [],
}

# kagent's approvals extension (BCK-30), written out: a drifted constant fails a test.
HITL_URI = "https://kagent.dev/extensions/hitl/v1"
# CARD as kagent serves it for an agent with approvals: it declares the extension.
HITL_CARD: dict[str, Any] = {
    **CARD,
    "capabilities": {
        "streaming": True,
        "extensions": [
            {"uri": HITL_URI, "description": "Human-in-the-loop tool approvals"}
        ],
    },
}

# CFG-15's kagent entry, with credentials, and its agent kagent/foo.
KAGENT: dict[str, Any] = {
    "name": "kagent",
    "kind": "a2a",
    "card_url": "https://gateway.example.com/kagent/agents/{namespace}/{name}"
    "/.well-known/agent-card.json",
    "auth": {"type": "bearer", "token": "kagent-token"},
    "headers": {"x-user-id": "hotline"},
}
FOO: dict[str, Any] = {
    "namespace": "kagent",
    "name": "foo",
    "description": "Runs cluster checks.",
    "backend": "kagent",
}

# A host other than card_url's: an interface there goes through the outbound guard.
ELSEWHERE = "agents.elsewhere.example"

# A catalog's origin, where its live agents' credentials go (BCK-36), and the mock's
# interface on it.
SOURCE = "https://agents.example.com"
SOURCE_RPC = f"{SOURCE}/kagent/api/a2a/kagent/foo/"


def card_on(url: str, **more: Any) -> dict[str, Any]:
    """CARD, its one interface at ``url``."""
    interface = {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    return {**CARD, "supportedInterfaces": [{**interface, **more}]}


def said(words: str, context_id: str | None = "ctx-remote-1") -> dict[str, Any]:
    """A JSON-RPC answer whose result is the agent's message."""
    message: dict[str, Any] = {
        "messageId": "m-1",
        "role": "ROLE_AGENT",
        "parts": [{"text": words}],
    }
    if context_id is not None:
        message["contextId"] = context_id
    return {"result": {"message": message}}


def task(state: str, words: str | None = None, **more: Any) -> dict[str, Any]:
    """A JSON-RPC answer whose result is the remote task ``rt-1`` in ``state``,
    its status message saying ``words`` when given, as SendMessage answers one."""
    status: dict[str, Any] = {"state": f"TASK_STATE_{state}"}
    if words is not None:
        status["message"] = {
            "messageId": "m-1",
            "role": "ROLE_AGENT",
            "parts": [{"text": words}],
        }
    return {
        "result": {
            "task": {"id": "rt-1", "contextId": "rc-1", "status": status, **more}
        }
    }


def bare(state: str, words: str | None = None) -> dict[str, Any]:
    """A JSON-RPC answer whose result is the bare remote task rt-1, as GetTask and
    CancelTask answer one."""
    return {"result": task(state, words)["result"]["task"]}


def paused(
    payload: Any, words: str = "I need your approval", state: str = "INPUT_REQUIRED"
) -> dict[str, Any]:
    """``task(state, words)`` whose status message is kagent's pause: it lists the
    extension and holds ``payload`` under its URI (BCK-30)."""
    answer = task(state, words)
    message = answer["result"]["task"]["status"]["message"]
    message["extensions"] = [HITL_URI]
    message["metadata"] = {HITL_URI: payload}
    return answer


def bare_paused(payload: Any, **more: Any) -> dict[str, Any]:
    """``paused`` as GetTask answers it: the bare task."""
    return {"result": paused(payload, **more)["result"]["task"]}


def http(answer: dict[str, Any]) -> bytes:
    """``answer`` as the raw HTTP response a stranger's server writes."""
    return served({"jsonrpc": "2.0", "id": "1", **answer})


def served(found: dict[str, Any]) -> bytes:
    """``found`` as the raw HTTP response a stranger's server writes."""
    body = json.dumps(found).encode()
    head = (
        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    )
    return head.encode() + body


async def resolved(
    backends: list[dict[str, Any]],
    agents: list[dict[str, Any]],
    name: str = "foo",
    *,
    tmp_path: Path | None = None,
    **environ: str,
) -> A2AConfig:
    """The agent ``kagent/<name>`` as the registry resolves it: from a config file
    under ``tmp_path`` when given, so its references are read (CFG-21)."""
    config = {"backends": backends, "agents": agents}
    app = (
        create_app(config)
        if tmp_path is None
        else build(load_file(tmp_path, json.dumps(config), **environ))
    )
    agent = (await app.resolve(BackendRegistry)).resolved(name, "kagent")
    assert isinstance(agent, A2AConfig)
    return agent


def live(
    card_url: str, networks: tuple[str, ...] = (), source: str = SOURCE
) -> A2AConfig:
    """``kagent/foo`` as a catalog's live agent: KAGENT's credentials, its card at
    ``card_url``, and ``source``'s origin and ``networks`` (BCK-36, BCK-37)."""
    backend = A2AConfig.model_validate({**KAGENT, "card_url": "{card}"})
    entry = AgentEntry.model_validate({**FOO, "params": {"card": card_url}})
    agent = resolve(entry, backend, origins=(origin_of(source),), networks=networks)
    assert isinstance(agent, A2AConfig)
    return agent


@asynccontextmanager
async def backend_on(
    app: Any, strangers: StrangerClient | None = None
) -> AsyncIterator[A2ABackend]:
    """An ``a2a`` backend whose shared client reaches ``app``."""
    async with client_for(app) as client:
        yield A2ABackend(client, strangers or StrangerClient())


# An answer: a JSON-RPC ``{"result": ...}`` or ``{"error": ...}``, a raw
# ``(status, body)`` or ``(status, body, headers)``, or a callable given the params
# that returns one of those, or awaits it.
Answer = dict[str, Any] | tuple[int, Any] | Callable[[dict[str, Any]], Any]


@dataclass
class Seen:
    """One JSON-RPC request the mock took."""

    method: str
    params: dict[str, Any]
    headers: dict[str, str]


def _headers(request: Request) -> dict[str, str]:
    """Each header by its lowercase name, every value it was sent with joined by
    ", ", so a header sent twice shows."""
    return {name: ", ".join(request.headers.getlist(name)) for name in request.headers}


def _raw(status: int, body: Any, headers: dict[str, str] | None = None) -> Response:
    if isinstance(body, (bytes, str)):
        return Response(body, status, headers=headers)
    return JSONResponse(body, status, headers=headers)


class A2AMock:
    """``card`` is served at ``card_path``: a dict is a card, a ``(status, body)``
    a raw answer. ``answers`` holds the next answers of each method, in order."""

    def __init__(
        self,
        card: dict[str, Any] | tuple[int, Any] | None = None,
        *,
        card_path: str = CARD_PATH,
        rpc_path: str = "/kagent/api/a2a/kagent/foo/",
    ) -> None:
        self.card: dict[str, Any] | tuple[int, Any] = CARD if card is None else card
        self.answers: dict[str, list[Answer]] = {}
        self.seen: list[Seen] = []
        # The headers of each card read, in order.
        self.card_seen: list[dict[str, str]] = []
        self.app = Starlette(
            routes=[
                Route(card_path, self._card, methods=["GET"]),
                Route(rpc_path, self._rpc, methods=["POST"]),
            ]
        )

    @property
    def card_reads(self) -> int:
        return len(self.card_seen)

    def release(self) -> None:
        """Nothing to let go: no handler is ever held. ``serving`` calls it."""

    async def _card(self, request: Request) -> Response:
        self.card_seen.append(_headers(request))
        if isinstance(self.card, tuple):
            return _raw(*self.card)
        return JSONResponse(self.card)

    async def _rpc(self, request: Request) -> Response:
        call = json.loads(await request.body())
        method, params = call["method"], call.get("params", {})
        self.seen.append(Seen(method, params, _headers(request)))
        queued = self.answers.get(method) or []
        if not queued:
            return _raw(500, {"unexpected": method})
        answer = queued.pop(0)
        if callable(answer):
            answer = answer(params)
            if inspect.isawaitable(answer):
                answer = await answer
        if isinstance(answer, tuple):
            return _raw(*answer)
        return JSONResponse({"jsonrpc": "2.0", "id": call.get("id"), **answer})
