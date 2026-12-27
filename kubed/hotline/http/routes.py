"""The plain HTTP routes, for callers that speak neither MCP nor A2A (HTTP-2).

``/health`` is kubed-mcp's, from what the components report. A backend's signed
events are ``events``' (HTTP-7), and the inbox's refusal ``inbox``'s (HTTP-6).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, get_args

from kubed.mcp.openapi import Param
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..caller import selection_of, tenant_of, touching_of
from ..domain import InvalidRequest
from ..hub import Hub
from ..views import AgentList, AgentView
from . import events, inbox
from .params import NAME, NAME_QUERY, TENANT, TENANT_QUERY

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


NAMESPACE = Param("namespace", in_="query", description="Only this namespace's agents.")
AGENTS = Param(
    "Hotline-Agents",
    in_="header",
    description=(
        "A selection in MCP-23's grammar: [alias=]address and glob items, ';' for "
        "AND, ',' or a repeat for OR."
    ),
)
AGENTS_QUERY = Param(
    "agents",
    in_="query",
    description="The selection, where a header can't be sent; repeatable (OR).",
)
STATUS = Param(
    "status",
    in_="query",
    schema=Literal["online", "busy", "offline", "all"],
    description="Only agents with this status. Every agent by default.",
)


def register(mcp: QuickMCP) -> None:
    events.register(mcp)

    @mcp.route(
        "GET",
        "/agents",
        response=AgentList,
        parameters=[
            AGENTS,
            AGENTS_QUERY,
            NAMESPACE,
            STATUS,
            TENANT,
            TENANT_QUERY,
            NAME,
            NAME_QUERY,
        ],
        errors={
            400: (
                "A filter's value, the selection or the tenant isn't one this route "
                "takes."
            )
        },
        tags=["agents"],
    )
    async def agents(request: Request) -> Response:
        """Every agent's card, filtered by selection, namespace and status.

        Whatever its status, unless `status` says otherwise: the rows of `a2a://agents`.
        Inboxes follow the configured agents. A selection (`Hotline-Agents`, else
        `agents`) lists the agents it names, inboxes included; `namespace` and
        `status` filter them further.
        """
        try:
            tenant = tenant_of(request)
            scope = selection_of(request)
        except InvalidRequest as refused:
            return JSONResponse(
                {"error": "invalid_request", "detail": str(refused)}, status_code=400
            )
        status = request.query_params.get("status", "all")
        if status not in get_args(STATUS.schema):
            return JSONResponse(
                {
                    "error": "invalid_request",
                    "detail": "status must be online, busy, offline or all.",
                },
                status_code=400,
            )
        hub = await mcp.resolve(Hub)
        # A request with a name makes its inbox (MAIL-23).
        if (caller := touching_of(request)) is not None:
            caller = await hub.directory.own(caller)
            await hub.touch(caller.tenant, caller)
        if scope.items is not None:
            # The tool names the selection would give are checked as MCP-23 does.
            try:
                await hub.directory.select(tenant, scope)
            except InvalidRequest as refused:
                return JSONResponse(
                    {"error": "invalid_request", "detail": str(refused)},
                    status_code=400,
                )
        cards = await hub.directory.cards(
            tenant,
            status=status,
            scope=scope,
            namespace=request.query_params.get("namespace"),
        )
        body = AgentList(agents=[AgentView.of(card) for card in cards])
        return JSONResponse(body.model_dump(mode="json"))

    inbox.register(mcp)
