"""A mock A2A 1.0 server: one agent's card, and its JSON-RPC interface.

Every body it serves is literal ProtoJSON a test writes from a2a.proto v1.0, never
dumped from ``kubed.hotline.a2a.wire``, so a wire model that drifts from the proto
fails a test. Reach it with ``tests.mock_backends.client_for(mock.app)``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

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

# An answer: a JSON-RPC ``{"result": ...}`` or ``{"error": ...}``, a raw
# ``(status, body)``, or a callable given the params that returns one of those.
Answer = dict[str, Any] | tuple[int, Any] | Callable[[dict[str, Any]], Any]


@dataclass
class Seen:
    """One JSON-RPC request the mock took."""

    method: str
    params: dict[str, Any]
    headers: dict[str, str]


def _raw(status: int, body: Any) -> Response:
    if isinstance(body, (bytes, str)):
        return Response(body, status)
    return JSONResponse(body, status)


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
        self.card_seen.append(dict(request.headers))
        if isinstance(self.card, tuple):
            return _raw(*self.card)
        return JSONResponse(self.card)

    async def _rpc(self, request: Request) -> Response:
        call = json.loads(await request.body())
        method, params = call["method"], call.get("params", {})
        self.seen.append(Seen(method, params, dict(request.headers)))
        queued = self.answers.get(method) or []
        if not queued:
            return _raw(500, {"unexpected": method})
        answer = queued.pop(0)
        if callable(answer):
            answer = answer(params)
        if isinstance(answer, tuple):
            return _raw(*answer)
        return JSONResponse({"jsonrpc": "2.0", "id": call.get("id"), **answer})
