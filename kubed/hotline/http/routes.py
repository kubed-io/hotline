"""The plain HTTP routes, for callers that speak neither MCP nor A2A (HTTP-2).

``/health`` is kubed-mcp's, from what the components report. Epic 2's ``/peers/*``
and ``/hooks/*`` join this package.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..hub import Hub
from ..upstream.routes import resolve, route
from ..views import AgentList, AgentView

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


def register(mcp: QuickMCP) -> None:
    @route(mcp, "GET", "/agents", response=AgentList, tags=["agents"], public=True)
    async def agents(_request: Request) -> Response:
        """Every agent's card, whatever its status: what ``list_agents`` returns
        with ``status: all``."""
        hub = await resolve(mcp, Hub)
        cards = await hub.directory.cards(status="all")
        body = AgentList(agents=[AgentView.of(card) for card in cards])
        return JSONResponse(body.model_dump(mode="json"))
