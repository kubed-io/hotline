"""The plain HTTP routes, for callers that speak neither MCP nor A2A (HTTP-2).

``/health`` is kubed-mcp's, from what the components report. Epic 2's ``/peers/*``
and ``/hooks/*`` join this package.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, get_args

from kubed.mcp.openapi import Param
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..caller import tenant_of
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
STATUS = Param(
    "status",
    in_="query",
    schema=Literal["online", "busy", "offline", "all"],
    description="Only agents with this status. Every agent by default.",
)


def register(mcp: QuickMCP) -> None:
    @mcp.route(
        "GET",
        "/agents",
        response=AgentList,
        parameters=[NAMESPACE, STATUS, LABEL, TENANT, TENANT_QUERY],
        errors={400: "A filter's value or the tenant isn't one this route takes."},
        tags=["agents"],
        public=True,
    )
    async def agents(request: Request) -> Response:
        """Every agent's card, filtered by namespace, status and label.

        Whatever its status, unless `status` says otherwise: what `list_agents`
        returns. Members follow the configured agents; `label` keeps the members with
        every pair.
        """
        try:
            tenant = tenant_of(request)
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
        cards = await hub.directory.cards(
            tenant,
            status=status,
            namespace=request.query_params.get("namespace"),
            labels=labels,
        )
        body = AgentList(agents=[AgentView.of(card) for card in cards])
        return JSONResponse(body.model_dump(mode="json"))
