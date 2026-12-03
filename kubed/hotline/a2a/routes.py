"""The A2A routes: an Agent Card and a JSON-RPC endpoint per agent, and the default
agent's at the root (A2A-5 to A2A-8). Registered only when ``a2a.enabled``, so with
it off each path answers 404 (A2A-1).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..upstream.routes import Param, resolve, route
from . import wire
from .service import A2A

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

_ISSUE = "kubed-io/hotline#7"

CARD = "/.well-known/agent-card.json"
VERSION = Param(
    "A2A-Version",
    in_="header",
    required=True,
    description="1.0 or 1.0.x. Anything else, or none, is -32009 (A2A-3).",
)
CALLER = Param(
    "Hotline-Agent",
    in_="header",
    description="The caller. Defaults to a2a (A2A-8).",
)
RPC_ERRORS = {400: "The body isn't a JSON-RPC 2.0 request.", 404: "No such agent."}


def _base_url(request: Request) -> str:
    """``a2a.public_url`` without a trailing slash, or the request's own (A2A-2)."""
    raise NotImplementedError(f"A2A-2: {_ISSUE}")


def register(mcp: QuickMCP) -> None:
    @route(
        mcp,
        "GET",
        f"/agents/{{name}}{CARD}",
        response=wire.AgentCard,
        errors={404: "No such agent, or it is disabled."},
        tags=["a2a"],
        public=True,
    )
    async def agent_card(request: Request) -> Response:
        """An agent's A2A Agent Card."""
        a2a = await resolve(mcp, A2A)
        card = await a2a.card(request.path_params["name"], base_url=_base_url(request))
        return JSONResponse(card.model_dump(mode="json", by_alias=True))

    @route(
        mcp,
        "GET",
        CARD,
        response=wire.AgentCard,
        errors={404: "No default agent."},
        tags=["a2a"],
        public=True,
    )
    async def default_agent_card(request: Request) -> Response:
        """The default agent's Agent Card."""
        raise NotImplementedError(f"A2A-6: {_ISSUE}")

    @route(
        mcp,
        "POST",
        "/agents/{name}/a2a",
        body=wire.JsonRpcRequest,
        response=wire.JsonRpcResponse,
        errors=RPC_ERRORS,
        parameters=[VERSION, CALLER],
        tags=["a2a"],
    )
    async def agent_rpc(request: Request) -> Response:
        """A2A 1.0 over JSON-RPC 2.0, for one agent. A streaming method answers with
        ``text/event-stream``."""
        raise NotImplementedError(f"A2A-3, A2A-4, A2A-7 to A2A-15: {_ISSUE}")

    @route(
        mcp,
        "POST",
        "/a2a",
        body=wire.JsonRpcRequest,
        response=wire.JsonRpcResponse,
        errors=RPC_ERRORS,
        parameters=[VERSION, CALLER],
        tags=["a2a"],
    )
    async def default_agent_rpc(request: Request) -> Response:
        """A2A 1.0 over JSON-RPC 2.0, for the default agent."""
        raise NotImplementedError(f"A2A-6, A2A-7: {_ISSUE}")
