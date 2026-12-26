"""The inbox over plain HTTP: refusing a message (HTTP-6, MAIL-35).

It needs no member: the caller is whoever the gateway admits. The tenant is the
request's (TNT-1).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..caller import name_of, tenant_of
from ..domain import RefuseRequest
from ..hub import Hub
from ..views import TaskView
from .errors import read_body, refusals
from .params import NAME, NAME_QUERY, TENANT, TENANT_QUERY

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


def register(mcp: QuickMCP) -> None:
    @mcp.route(
        "POST",
        "/inbox/refuse",
        body=RefuseRequest,
        response=TaskView,
        parameters=[TENANT, TENANT_QUERY, NAME, NAME_QUERY],
        errors={
            400: "The body isn't a refusal, its reason is missing, empty or over "
            "1,000 characters, or the tenant isn't a slug.",
            404: "No such mail task.",
            409: "The task has ended.",
            503: "Hotline's store is busy; try again.",
        },
        tags=["inbox"],
    )
    async def refuse_message(request: Request) -> Response:
        """Refuses a mail message: its task ends `rejected` with `reason`.

        The sender is told the reason as it is told an answer. Only a mail task that
        has not ended can be refused.
        """
        with refusals() as out:
            tenant = tenant_of(request)
            hub = await mcp.resolve(Hub)
            # A request with a name makes its inbox (MAIL-23).
            if (agent := name_of(request)) is not None:
                await hub.touch(tenant, agent)
            ask = await read_body(request, RefuseRequest, empty_ok=False)
            record = await hub.refuse(tenant, ask)
            out.response = JSONResponse(
                TaskView.of(record).model_dump(mode="json"),
                headers={"Cache-Control": "no-store"},
            )
        assert out.response is not None
        return out.response
