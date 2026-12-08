"""The plain HTTP routes, for callers that speak neither MCP nor A2A (HTTP-2).

``/health`` is kubed-mcp's, from what the components report. Epic 2's ``/peers/*``
and ``/hooks/*`` join this package.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, get_args

from kubed.mcp.openapi import Param
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..caller import selection_of, tenant_of
from ..domain import InvalidRequest
from ..hub import Hub
from ..views import AgentList, AgentView
from .params import TENANT, TENANT_QUERY

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


NAMESPACE = Param("namespace", in_="query", description="Only this namespace's agents.")
LABEL = Param(
    "label",
    in_="query",
    description="KEY=VALUE, repeatable; every pair must match, a key once (else 400).",
)
AGENTS = Param(
    "Hotline-Agents",
    in_="header",
    description=(
        "A selection in MCP-23's grammar: [alias=]address, globs and label:KEY[=VALUE] "
        "items, ';' for AND, ',' or a repeat for OR."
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
WAKE = Param(
    "wake",
    in_="query",
    schema=Literal["pending", "claimed", "stuck"],
    description=(
        "Only the boxes in this wake state. Open names nobody holds are listed only "
        "with it."
    ),
)


def register(mcp: QuickMCP) -> None:
    @mcp.route(
        "GET",
        "/agents",
        response=AgentList,
        parameters=[
            AGENTS,
            AGENTS_QUERY,
            NAMESPACE,
            STATUS,
            WAKE,
            LABEL,
            TENANT,
            TENANT_QUERY,
        ],
        errors={
            400: (
                "A filter's value, the selection or the tenant isn't one this route "
                "takes."
            )
        },
        tags=["agents"],
        public=True,
    )
    async def agents(request: Request) -> Response:
        """Every agent's card, filtered by selection, namespace, status and label.

        Whatever its status, unless `status` says otherwise: what `list_agents`
        returns. Members follow the configured agents; `label` keeps the members with
        every pair. A selection (`Hotline-Agents`, else `agents`) lists the agents it
        names, members included; `label`, `namespace` and `status` filter them
        further. Each member carries its `wake` state, or null. `wake` keeps only the
        boxes in that state, and then also lists the open names nobody holds that
        have one (offline, no labels): their `wake.member_key` is what a waker
        claims and redrives with. The query is decoded once, so in a URL a literal
        comma in a label value is `%252C` and a literal space `%2520` (`%20` and `+`
        decode to a raw space, which is refused); in the header they are `%2C` and
        `%20`.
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
        wake = request.query_params.get("wake")
        if wake is not None and wake not in get_args(WAKE.schema):
            return JSONResponse(
                {
                    "error": "invalid_request",
                    "detail": "wake must be pending, claimed or stuck.",
                },
                status_code=400,
            )
        labels: dict[str, str] = {}
        for pair in request.query_params.getlist("label"):
            key, equals, value = pair.partition("=")
            if not equals or not key or key in labels:
                return JSONResponse(
                    {"error": "invalid_request", "detail": "label must be KEY=VALUE."},
                    status_code=400,
                )
            labels[key] = value
        hub = await mcp.resolve(Hub)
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
            labels=labels,
            wake=wake,
        )
        body = AgentList(agents=[AgentView.of(card) for card in cards])
        return JSONResponse(body.model_dump(mode="json"))
