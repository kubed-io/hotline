"""The A2A routes: an Agent Card and a JSON-RPC endpoint per agent, and the default
agent's at the root (A2A-5 to A2A-8). Registered only when ``a2a.enabled``, so with
it off each path answers 404 (A2A-1).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kubed.mcp.openapi import Param
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..config import A2ASettings
from ..domain import AgentOffline, UnknownAgent
from . import rpc, wire
from .service import A2A

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

CARD = "/.well-known/agent-card.json"
_VERSION_DOC = "1.0 or 1.0.x; one of the header or the query is required."
VERSION = Param("A2A-Version", in_="header", description=_VERSION_DOC)
VERSION_QUERY = Param("A2A-Version", in_="query", description=_VERSION_DOC)
CALLER = Param(
    "Hotline-Agent",
    in_="header",
    description="The caller. Defaults to a2a (A2A-8).",
)
CALLER_QUERY = Param(
    "agent",
    in_="query",
    description="The caller, where a header can't be sent. Defaults to a2a (A2A-8).",
)

NO_AGENT = "No such agent, or it is disabled."
NO_DEFAULT = "No default agent."
BAD_RPC = (
    "The body isn't JSON, or isn't a JSON-RPC 2.0 request.",
    wire.JsonRpcResponse,
)


def base_url(request: Request, settings: A2ASettings) -> str:
    """``a2a.public_url`` without a trailing slash, or the request's own (A2A-2)."""
    if settings.public_url:
        return settings.public_url.rstrip("/")
    return str(request.base_url).rstrip("/")


def not_found(detail: str) -> Response:
    """The 404 of a card route: a fixed text, never a list of agents."""
    return JSONResponse({"error": "not_found", "detail": detail}, status_code=404)


def register(mcp: QuickMCP) -> None:
    async def serve_card(request: Request, agent: str) -> Response:
        a2a = await mcp.resolve(A2A)
        try:
            card = await a2a.card(agent, base_url=base_url(request, a2a.settings))
        except (UnknownAgent, AgentOffline):
            return not_found(NO_AGENT)
        return JSONResponse(
            card.model_dump(mode="json", by_alias=True, exclude_none=True)
        )

    @mcp.route(
        "GET",
        f"/agents/{{namespace}}/{{name}}{CARD}",
        response=wire.AgentCard,
        errors={404: NO_AGENT},
        mcp_resource="card://{namespace}/{name}",
        tags=["a2a"],
        public=True,
    )
    async def namespaced_agent_card(request: Request) -> Response:
        """An agent's A2A Agent Card, by namespace and name."""
        path = request.path_params
        return await serve_card(request, f"{path['namespace']}/{path['name']}")

    @mcp.route(
        "GET",
        f"/agents/{{name}}{CARD}",
        response=wire.AgentCard,
        errors={404: NO_AGENT},
        tags=["a2a"],
        public=True,
    )
    async def agent_card(request: Request) -> Response:
        """An agent's A2A Agent Card, in the default namespace."""
        return await serve_card(request, request.path_params["name"])

    @mcp.route(
        "GET",
        CARD,
        response=wire.AgentCard,
        errors={404: NO_DEFAULT},
        tags=["a2a"],
        public=True,
    )
    async def default_agent_card(request: Request) -> Response:
        """The default agent's A2A Agent Card."""
        agent = await (await mcp.resolve(A2A)).default_agent()
        if agent is None:
            return not_found(NO_DEFAULT)
        return await serve_card(request, agent)

    @mcp.route(
        "POST",
        "/agents/{namespace}/{name}/a2a",
        body=wire.JsonRpcRequest,
        response=wire.JsonRpcResponse,
        responses={400: BAD_RPC},
        errors={404: "No such agent."},
        parameters=[VERSION, VERSION_QUERY, CALLER, CALLER_QUERY],
        tags=["a2a"],
    )
    async def namespaced_agent_rpc(request: Request) -> Response:
        """A2A 1.0 over JSON-RPC 2.0.

        SendStreamingMessage and SubscribeToTask answer `text/event-stream`, each
        event's data one JSON-RPC response whose result is a StreamResponse.
        """
        path = request.path_params
        return await rpc.serve(mcp, request, f"{path['namespace']}/{path['name']}")

    @mcp.route(
        "POST",
        "/agents/{name}/a2a",
        body=wire.JsonRpcRequest,
        response=wire.JsonRpcResponse,
        responses={400: BAD_RPC},
        errors={404: "No such agent."},
        parameters=[VERSION, VERSION_QUERY, CALLER, CALLER_QUERY],
        tags=["a2a"],
    )
    async def agent_rpc(request: Request) -> Response:
        """A2A 1.0 over JSON-RPC 2.0.

        SendStreamingMessage and SubscribeToTask answer `text/event-stream`, each
        event's data one JSON-RPC response whose result is a StreamResponse.
        """
        return await rpc.serve(mcp, request, request.path_params["name"])

    @mcp.route(
        "POST",
        "/a2a",
        body=wire.JsonRpcRequest,
        response=wire.JsonRpcResponse,
        responses={400: BAD_RPC},
        errors={404: NO_DEFAULT},
        parameters=[VERSION, VERSION_QUERY, CALLER, CALLER_QUERY],
        tags=["a2a"],
    )
    async def default_agent_rpc(request: Request) -> Response:
        """A2A 1.0 over JSON-RPC 2.0.

        SendStreamingMessage and SubscribeToTask answer `text/event-stream`, each
        event's data one JSON-RPC response whose result is a StreamResponse.
        """
        agent = await (await mcp.resolve(A2A)).default_agent()
        if agent is None:
            return not_found(NO_DEFAULT)
        return await rpc.serve(mcp, request, agent)
