"""The inbox over plain HTTP: refusing a message (HTTP-6, MAIL-35).

It needs no name: who signed in alone decides who may refuse (MAIL-35, AUTH-5), so no
``Hotline-Agent`` is read and no inbox is touched. The tenant is the request's (TNT-1).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..caller import sender_of, subject_of, tenant_of
from ..domain import RefuseRequest
from ..hub import Hub
from ..views import TaskView
from .errors import read_body, refusals
from .params import TENANT, TENANT_QUERY

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


def register(mcp: QuickMCP) -> None:
    @mcp.route(
        "POST",
        "/inbox/refuse",
        body=RefuseRequest,
        response=TaskView,
        parameters=[TENANT, TENANT_QUERY],
        errors={
            400: "The body isn't a refusal, its reason is missing, empty or over "
            "1,000 characters, or the tenant isn't a slug.",
            404: "No such mail task, or one the caller may not refuse.",
            409: "The task has ended.",
            503: "Hotline's store is busy; try again.",
        },
        tags=["inbox"],
    )
    async def refuse_message(request: Request) -> Response:
        """Refuses a mail message: its task ends `rejected` with `reason`.

        The sender is told the reason as it is told an answer. Only a mail task that
        has not ended can be refused, by the inbox's own subject from any client, a
        covered inbox's listener, or the admin.
        """
        with refusals() as out:
            tenant = tenant_of(request)
            hub = await mcp.resolve(Hub)
            ask = await read_body(request, RefuseRequest, empty_ok=False)
            record = await hub.refuse(
                tenant, ask, subject=subject_of(), sender=sender_of()
            )
            shown = await hub.shown(tenant, record.agent, soft=True)
            out.response = JSONResponse(
                TaskView.of(record, agent=shown[record.agent]).model_dump(mode="json"),
                headers={"Cache-Control": "no-store"},
            )
        assert out.response is not None
        return out.response
