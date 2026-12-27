"""The A2A routes: an Agent Card and a JSON-RPC endpoint per agent, the default
agent's at the root (A2A-5 to A2A-8), and the AI Catalog of a tenant's agents
(A2A-24). Registered only when ``a2a.enabled``, so with it off each path answers 404
(A2A-1).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from kubed.mcp.openapi import Param
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..caller import A2A_CLIENT, tenant_of, touching_of
from ..config import A2ASettings, public_base
from ..domain import AgentOffline, InvalidRequest, NotListener, UnknownAgent
from ..http.params import (
    A2A_TENANT,
    A2A_TENANT_QUERY,
    NAME,
    NAME_QUERY,
    TENANT,
    TENANT_QUERY,
)
from ..hub import Hub
from . import rpc, wire
from .mapping import CARD, CATALOG_TYPE
from .rpc import NO_DEFAULT, not_found
from .service import A2A

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

_VERSION_DOC = "1.0 or 1.0.x; one of the header or the query is required."
VERSION = Param("A2A-Version", in_="header", description=_VERSION_DOC)
VERSION_QUERY = Param("A2A-Version", in_="query", description=_VERSION_DOC)
CALLER = Param(
    "Hotline-Agent",
    in_="header",
    description=(
        "The caller: a name, or namespace/name; a bare name is in default. "
        "Defaults to a2a (A2A-8)."
    ),
)
CALLER_QUERY = Param(
    "agent",
    in_="query",
    description=(
        "The caller, where a header can't be sent: a name, or namespace/name; a bare "
        "name is in default. Defaults to a2a (A2A-8)."
    ),
)

# A card route's 404. An RPC route's is ``rpc.NO_RPC_AGENT``.
NO_AGENT = "No such agent, or it is disabled."
BAD_TENANT_CARD = "The tenant isn't a slug."
BAD_RPC = (
    "The body isn't JSON, or isn't a JSON-RPC 2.0 request.",
    wire.JsonRpcResponse,
)


class CardRequest(NamedTuple):
    """A card fetch's tenant, and its caller's identity: None for a no name or a bad
    name, which a card fetch never refuses (MAIL-25)."""

    tenant: str
    identity: str | None


def base_url(request: Request, settings: A2ASettings) -> str:
    """``a2a.public_url`` without a trailing slash, or the request's own (A2A-2)."""
    return public_base(settings, str(request.base_url))


def register(mcp: QuickMCP) -> None:
    async def card_request_or_400(request: Request) -> CardRequest | Response:
        """The request's tenant and its caller's identity, or the 400 a bad tenant
        is (TNT-11). A request with a name then makes that
        name's inbox (MAIL-23). A card reads the name for nothing else, so a bad
        ``Hotline-Agent``, or a covered name's caller that isn't its listener (MAIL-26),
        is no touch and no identity, never a refusal."""
        try:
            tenant = tenant_of(request)
        except InvalidRequest as refused:
            body = {"error": "invalid_request", "detail": str(refused)}
            return JSONResponse(body, status_code=400)
        if (caller := touching_of(request, client=A2A_CLIENT)) is None:
            return CardRequest(tenant, None)
        hub = await mcp.resolve(Hub)
        try:
            caller = await hub.directory.own(caller)
        except NotListener:
            # MAIL-26: as a bad name, no touch and no identity.
            return CardRequest(tenant, None)
        await hub.touch(caller.tenant, caller)
        return CardRequest(tenant, caller.agent)

    async def serve_card(request: Request, agent: str, read: CardRequest) -> Response:
        """The card at ``agent``, a full address or a plain name the caller's
        identity settles (MAIL-25); anything else is the one 404."""
        a2a = await mcp.resolve(A2A)
        try:
            card = await a2a.card(
                read.tenant,
                agent,
                base_url=base_url(request, a2a.settings),
                caller=read.identity,
            )
        except (UnknownAgent, AgentOffline):
            return not_found(NO_AGENT)
        return JSONResponse(
            card.model_dump(mode="json", by_alias=True, exclude_none=True)
        )

    @mcp.route(
        "GET",
        f"/agents/{{namespace}}/{{name}}{CARD}",
        response=wire.AgentCard,
        errors={400: BAD_TENANT_CARD, 404: NO_AGENT},
        parameters=[TENANT, TENANT_QUERY, NAME, NAME_QUERY],
        mcp_resource="a2a://agents/{namespace}/{name}",
        tags=["a2a"],
    )
    async def namespaced_agent_card(request: Request) -> Response:
        """An agent's A2A Agent Card, by namespace and name."""
        read = await card_request_or_400(request)
        if isinstance(read, Response):
            return read
        path = request.path_params
        return await serve_card(request, f"{path['namespace']}/{path['name']}", read)

    @mcp.route(
        "GET",
        f"/agents/{{name}}{CARD}",
        response=wire.AgentCard,
        errors={400: BAD_TENANT_CARD, 404: NO_AGENT},
        parameters=[TENANT, TENANT_QUERY, NAME, NAME_QUERY],
        tags=["a2a"],
    )
    async def agent_card(request: Request) -> Response:
        """An agent's A2A Agent Card, in the default namespace."""
        read = await card_request_or_400(request)
        if isinstance(read, Response):
            return read
        return await serve_card(request, request.path_params["name"], read)

    @mcp.route(
        "GET",
        CARD,
        response=wire.AgentCard,
        errors={400: BAD_TENANT_CARD, 404: NO_DEFAULT},
        parameters=[TENANT, TENANT_QUERY, NAME, NAME_QUERY],
        tags=["a2a"],
    )
    async def default_agent_card(request: Request) -> Response:
        """The default agent's A2A Agent Card."""
        read = await card_request_or_400(request)
        if isinstance(read, Response):
            return read
        agent = await (await mcp.resolve(A2A)).default_agent(read.tenant)
        if agent is None:
            return not_found(NO_DEFAULT)
        return await serve_card(request, agent, read)

    @mcp.route(
        "GET",
        "/.well-known/ai-catalog.json",
        response=wire.AiCatalog,
        errors={400: BAD_TENANT_CARD},
        parameters=[TENANT, TENANT_QUERY, NAME, NAME_QUERY],
        tags=["a2a"],
    )
    async def ai_catalog(request: Request) -> Response:
        """The tenant's configured agents as an AI Catalog, each a link to its card."""
        read = await card_request_or_400(request)
        if isinstance(read, Response):
            return read
        a2a = await mcp.resolve(A2A)
        catalog = await a2a.catalog(
            read.tenant, base_url=base_url(request, a2a.settings)
        )
        return JSONResponse(
            catalog.model_dump(mode="json", by_alias=True, exclude_none=True),
            media_type=CATALOG_TYPE,
        )

    @mcp.route(
        "POST",
        "/agents/{namespace}/{name}/a2a",
        body=wire.JsonRpcRequest,
        response=wire.JsonRpcResponse,
        responses={400: BAD_RPC},
        errors={404: rpc.NO_RPC_AGENT},
        parameters=[
            VERSION,
            VERSION_QUERY,
            CALLER,
            CALLER_QUERY,
            A2A_TENANT,
            A2A_TENANT_QUERY,
        ],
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
        errors={404: rpc.NO_RPC_AGENT},
        parameters=[
            VERSION,
            VERSION_QUERY,
            CALLER,
            CALLER_QUERY,
            A2A_TENANT,
            A2A_TENANT_QUERY,
        ],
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
        parameters=[
            VERSION,
            VERSION_QUERY,
            CALLER,
            CALLER_QUERY,
            A2A_TENANT,
            A2A_TENANT_QUERY,
        ],
        tags=["a2a"],
    )
    async def default_agent_rpc(request: Request) -> Response:
        """A2A 1.0 over JSON-RPC 2.0.

        SendStreamingMessage and SubscribeToTask answer `text/event-stream`, each
        event's data one JSON-RPC response whose result is a StreamResponse.
        """
        return await rpc.serve(mcp, request, default=True)
