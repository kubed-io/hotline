"""The members' control plane over HTTP: register or join, heartbeat, leave (MBR-3,
MBR-20 to MBR-22).

The member token travels in ``Hotline-Member-Token``, never ``Authorization``, which
is the gateway's. A refusal's body is ``{"error", "detail"}`` with a text that quotes
nothing the client sent: no key, name, label or token, and no store detail.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from kubed.mcp.openapi import Param
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..caller import tenant_of
from ..domain import (
    Acked,
    AckRequest,
    Heartbeat,
    Joined,
    MemberSend,
    Registration,
    SendRequest,
    Sent,
    Taken,
    TakeRequest,
    WakeClaim,
    WakeView,
)
from ..hub import Hub, Mail, Members, Wakes
from .errors import read_body, refusals
from .params import TENANT, TENANT_QUERY

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

log = logging.getLogger(__name__)

MEMBER_TOKEN = Param(
    "Hotline-Member-Token",
    in_="header",
    description="The member's current token (MBR-22).",
)


def _token(request: Request) -> str | None:
    return request.headers.get(MEMBER_TOKEN.name) or None


def _sealed(response: Response | None) -> Response:
    """``response`` marked ``no-store``: mail and its refusals are never cached."""
    if response is None:
        raise RuntimeError("a members route ended with no response")
    response.headers["Cache-Control"] = "no-store"
    return response


def register(mcp: QuickMCP) -> None:
    @mcp.route(
        "POST",
        "/members/register",
        body=Registration,
        response=Joined,
        parameters=[TENANT, TENANT_QUERY],
        errors={
            400: "The body isn't a join or a registration, or the tenant isn't a slug.",
            409: "The name is taken, or the member_id is a joined member's.",
            503: "Hotline's store is busy; try again.",
        },
        tags=["members"],
    )
    async def register_member(request: Request) -> Response:
        """Joins a name, or registers a session with its `member_id`.

        Every call mints a new token and returns it once; a holder of the name, or an
        earlier registration of the session, keeps its `member_key` and loses its
        token. Without `member_id` it is a join and `name` is required; with one,
        `harness` is required and `alias` optional.
        """
        with refusals() as out:
            tenant = tenant_of(request)
            reg = await read_body(request, Registration, empty_ok=False)
            members = await mcp.resolve(Members)
            joined = await members.register(tenant, reg)
            out.response = JSONResponse(
                joined.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
            )
        assert out.response is not None
        return out.response

    @mcp.route(
        "POST",
        "/members/{member_key}/heartbeat",
        body=Heartbeat,
        body_required=False,
        responses={204: ("The presence is refreshed.", None)},
        parameters=[MEMBER_TOKEN, TENANT, TENANT_QUERY],
        errors={
            400: "The body isn't a heartbeat, or the tenant isn't a slug.",
            403: "The token is missing, wrong or superseded, or the member left.",
            404: "No such member, or its record expired.",
            409: "That member_id is bound to another member.",
            503: "Hotline's store is busy; try again.",
        },
        tags=["members"],
    )
    async def heartbeat(request: Request) -> Response:
        """Refreshes a member's presence, and may change its title, status or binding.

        A lapsed presence is revived while the record lives. The token is checked
        before the body.
        """
        with refusals() as out:
            tenant = tenant_of(request)
            members = await mcp.resolve(Members)
            key = request.path_params["member_key"]
            await members.authorise(tenant, key, _token(request))
            change = await read_body(request, Heartbeat, empty_ok=True)
            await members.heartbeat(tenant, key, _token(request), change)
            out.response = Response(status_code=204)
        assert out.response is not None
        return out.response

    @mcp.route(
        "DELETE",
        "/members/{member_key}",
        responses={204: ("The member has left; a second leave is the same.", None)},
        parameters=[MEMBER_TOKEN, TENANT, TENANT_QUERY],
        errors={
            400: "The tenant isn't a slug.",
            403: "The token is missing, wrong or superseded.",
            404: "No such member, or its record expired.",
            503: "Hotline's store is busy; try again.",
        },
        tags=["members"],
    )
    async def leave(request: Request) -> Response:
        """Ends a member's presence. Idempotent: leaving again is a 204."""
        with refusals() as out:
            tenant = tenant_of(request)
            members = await mcp.resolve(Members)
            await members.leave(
                tenant, request.path_params["member_key"], _token(request)
            )
            out.response = Response(status_code=204)
        assert out.response is not None
        return out.response

    mail_errors = {
        400: "The body isn't valid for this call, or the tenant isn't a slug.",
        403: "The token is missing, wrong or superseded, or the member left.",
        404: "No such member, or its record expired.",
        503: "Hotline's store is busy; try again.",
    }

    @mcp.route(
        "POST",
        "/members/{member_key}/inbox/take",
        body=TakeRequest,
        body_required=False,
        responses={
            200: ("The messages taken.", Taken),
            204: ("There is no mail.", None),
        },
        parameters=[MEMBER_TOKEN, TENANT, TENANT_QUERY],
        errors=mail_errors,
        tags=["members"],
    )
    async def take(request: Request) -> Response:
        """Takes the member's mail, waiting for some when the box is empty.

        Up to `count` messages come back, and the call waits up to `wait` seconds when
        the box is empty. Mail taken and not acknowledged within 30 seconds is handed
        over again by a later take. Taking starts each message's task.
        """
        with refusals() as out:
            tenant = tenant_of(request)
            ask = await read_body(request, TakeRequest, empty_ok=True)
            mail = await mcp.resolve(Mail)
            key = request.path_params["member_key"]
            got = await mail.take(
                tenant, key, _token(request), count=ask.count, wait=ask.wait
            )
            if got:
                out.response = JSONResponse(
                    # A notice's state and inputs only where it has them (MAIL-22).
                    Taken(messages=got).model_dump(
                        mode="json", by_alias=True, exclude_unset=True
                    )
                )
            else:
                out.response = Response(status_code=204)
        return _sealed(out.response)

    @mcp.route(
        "POST",
        "/members/{member_key}/inbox/ack",
        body=AckRequest,
        response=Acked,
        parameters=[MEMBER_TOKEN, TENANT, TENANT_QUERY],
        errors=mail_errors,
        tags=["members"],
    )
    async def ack(request: Request) -> Response:
        """Acknowledges messages a take returned, removing them from the member's box.

        An id already acknowledged is not counted.
        """
        with refusals() as out:
            tenant = tenant_of(request)
            ask = await read_body(request, AckRequest, empty_ok=False)
            mail = await mcp.resolve(Mail)
            key = request.path_params["member_key"]
            count = await mail.ack(tenant, key, _token(request), ask.ids)
            out.response = JSONResponse(Acked(acked=count).model_dump())
        return _sealed(out.response)

    @mcp.route(
        "POST",
        "/members/{member_key}/send",
        body=MemberSend,
        response=Sent,
        parameters=[MEMBER_TOKEN, TENANT, TENANT_QUERY],
        errors={
            400: "The body isn't a send, its text is blank, or the tenant is no slug.",
            403: "The token is missing, wrong or superseded, or the member left.",
            404: "No such member, agent or conversation.",
            409: "The conversation is busy, or the agent is offline.",
            503: "Hotline's store is busy; try again.",
        },
        tags=["members"],
    )
    async def send(request: Request) -> Response:
        """Sends a message as the member, whose address is the sender.

        A send to an agent whose one open mail task the member holds answers that
        task: it comes back `completed`. Otherwise the message opens a task of its
        own.
        """
        with refusals() as out:
            tenant = tenant_of(request)
            ask = await read_body(request, MemberSend, empty_ok=False)
            members = await mcp.resolve(Members)
            hub = await mcp.resolve(Hub)
            key = request.path_params["member_key"]
            caller = await members.identify(tenant, key, _token(request))
            record = await hub.send(
                tenant,
                caller,
                SendRequest(to=ask.to, message=ask.text, context_id=ask.context_id),
                wait=0,
                bound=True,
                member_key=key,
            )
            out.response = JSONResponse(
                Sent(task_id=record.task_id, state=record.state.value).model_dump()
            )
        return _sealed(out.response)

    wake_errors = {
        400: "The body isn't valid for this call, or the tenant isn't a slug.",
        404: "The box has no wake, or no such box.",
        409: "The wake can't take that: see the detail.",
        503: "Hotline's store is busy, or there is no scheduler; try again.",
    }

    @mcp.route(
        "POST",
        "/members/{member_key}/wake/claim",
        body=WakeClaim,
        response=WakeView,
        parameters=[TENANT, TENANT_QUERY],
        errors={
            **wake_errors,
            409: "The wake is stuck, or has moved on from `attempt`.",
        },
        tags=["members"],
    )
    async def claim_wake(request: Request) -> Response:
        """Answers a box's wake: the waker says it took it, or could not.

        A claim marks the wake `claimed` with `by`, `ref` and `note`; a second claim
        replaces the first's. With `failed` the wake becomes `stuck` and `note` says
        why. With `attempt`, a claim for an attempt that has since been sent again is
        refused. Takes no member token: the key names the box.
        """
        with refusals() as out:
            tenant = tenant_of(request)
            ask = await read_body(request, WakeClaim, empty_ok=False)
            wakes = await mcp.resolve(Wakes)
            key = request.path_params["member_key"]
            view = await wakes.claim(tenant, key, ask)
            out.response = JSONResponse(view.model_dump(mode="json"))
        return _sealed(out.response)

    @mcp.route(
        "POST",
        "/members/{member_key}/wake",
        response=WakeView,
        parameters=[TENANT, TENANT_QUERY],
        errors={
            **wake_errors,
            409: "The agent is present, or the box is empty.",
        },
        tags=["members"],
    )
    async def redrive_wake(request: Request) -> Response:
        """Sends a box's wake again, past `max_attempts`, from any state.

        The wake is attempt `n + 1` (the first with none), `pending`, and a `wake`
        event goes out. Takes no body and no member token.
        """
        with refusals() as out:
            tenant = tenant_of(request)
            wakes = await mcp.resolve(Wakes)
            key = request.path_params["member_key"]
            view = await wakes.redrive(tenant, key)
            out.response = JSONResponse(view.model_dump(mode="json"))
        return _sealed(out.response)
