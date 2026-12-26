"""A backend's signed events over plain HTTP (HTTP-7, BCK-35).

Outside sign-in (AUTH-2): the sender can't hold Hotline's bearer, and its Standard
Webhooks signature is its proof. The route reads the three headers and the raw body,
and the hub does the rest. No answer quotes the request.
"""

from __future__ import annotations

from time import time
from typing import TYPE_CHECKING, Any

from kubed.mcp.openapi import Param
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..domain import BodyTooLarge, Delivery
from ..hub import Hub
from .errors import refusals

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


# HTTP-7: the most of an event's body the route reads. A body past it, whatever its
# Content-Length says or doesn't, is refused before its signature is checked.
MAX_BODY = 1024 * 1024
TOO_LARGE = "an event's body may be at most 1 MiB"


async def capped(request: Request) -> bytes:
    """The body, read in pieces up to ``MAX_BODY``. ``BodyTooLarge`` past it: a
    ``Content-Length`` over the limit is refused unread, and a missing or false one
    is caught by the count."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY:
        raise BodyTooLarge(TOO_LARGE)
    body = bytearray()
    async for piece in request.stream():
        body += piece
        if len(body) > MAX_BODY:
            raise BodyTooLarge(TOO_LARGE)
    return bytes(body)


WEBHOOK_ID = Param(
    "webhook-id",
    in_="header",
    description="The delivery's id: a repeat of one already read does nothing.",
)
WEBHOOK_TIMESTAMP = Param(
    "webhook-timestamp",
    in_="header",
    description="When it was signed, in whole seconds; within 5 minutes of now.",
)
WEBHOOK_SIGNATURE = Param(
    "webhook-signature",
    in_="header",
    description=(
        "Space-separated v1,<base64> entries: one must be the HMAC-SHA256 of "
        "<webhook-id>.<webhook-timestamp>.<body> under the backend's events_secret."
    ),
)


class EventBody(BaseModel):
    """A backend's event, as OpenAI sends it: its ``type`` and its ``data``."""

    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={
            "examples": [
                {
                    "id": "evt_0123456789abcdef",
                    "object": "event",
                    "created_at": 1767225600,
                    "type": "response.completed",
                    "data": {"id": "resp_0123456789abcdef"},
                }
            ]
        },
    )

    type: str = Field(
        description="response.completed, response.failed, response.incomplete or "
        "response.cancelled are read; any other does nothing."
    )
    data: dict[str, Any] = Field(
        description="The response: its id alone, or the whole response."
    )


class EventRead(BaseModel):
    """An event read, acted on or not."""

    ok: bool = Field(True, description="Always true.")


def register(mcp: QuickMCP) -> None:
    @mcp.route(
        "POST",
        "/backends/{name}/events",
        body=EventBody,
        response=EventRead,
        parameters=[WEBHOOK_ID, WEBHOOK_TIMESTAMP, WEBHOOK_SIGNATURE],
        errors={
            401: "A webhook header is missing, or the signature is wrong or stale.",
            404: "No backend of that name takes events.",
            413: "The body is over 1 MiB.",
            503: "Hotline's store is busy; the sender's retry is read.",
        },
        tags=["backends"],
        public=True,
    )
    async def backend_event(request: Request) -> Response:
        """Takes a backend's signed event about a background job.

        Signed as Standard Webhooks sign one, under the backends entry's
        `events_secret`. An event of an unknown type, a body that is not a JSON
        object, and a repeat of a delivery are read and do nothing. A body over
        1 MiB is refused unread.
        """
        with refusals() as out:
            delivery = Delivery(
                webhook_id=request.headers.get(WEBHOOK_ID.name, ""),
                timestamp=request.headers.get(WEBHOOK_TIMESTAMP.name, ""),
                signature=request.headers.get(WEBHOOK_SIGNATURE.name, ""),
                body=await capped(request),
            )
            hub = await mcp.resolve(Hub)
            await hub.job_event(request.path_params["name"], delivery, now=time())
            out.response = JSONResponse(EventRead().model_dump(mode="json"))
        assert out.response is not None
        return out.response
