"""The members' control plane over HTTP: register or join, heartbeat, leave (MBR-3,
MBR-20 to MBR-22).

The member token travels in ``Hotline-Member-Token``, never ``Authorization``, which
is the gateway's. A refusal's body is ``{"error", "detail"}`` with a text that quotes
nothing the client sent: no key, name, label or token, and no store detail.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from kubed.mcp.openapi import Param
from kubed.mcp.store import StoreConflict, StoreUnavailable
from pydantic import BaseModel, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..domain import (
    Acked,
    AckRequest,
    Heartbeat,
    HotlineError,
    InvalidRequest,
    Joined,
    MemberForbidden,
    MemberNotFound,
    NameTaken,
    Registration,
    ReplyRequest,
    Taken,
    TakeRequest,
    TaskNotFound,
    TaskTerminal,
)
from ..hub import Mail, Members

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

log = logging.getLogger(__name__)

M = TypeVar("M", bound=BaseModel)

MEMBER_TOKEN = Param(
    "Hotline-Member-Token",
    in_="header",
    description="The member's current token (MBR-22).",
)
BUSY = "Hotline's store is busy; try again."

# One table: a refusal's type to its status and error name. The first match wins, so
# a subclass goes before its parent. A refusal keeps its own text (the hub's are
# fixed), except the store's, which is the fixed ``BUSY``.
REFUSALS: tuple[tuple[type[Exception], int, str], ...] = (
    (MemberNotFound, 404, "not_found"),
    (MemberForbidden, 403, "forbidden"),
    (NameTaken, 409, "conflict"),
    (TaskTerminal, 409, "conflict"),
    (TaskNotFound, 404, "task_not_found"),
    (InvalidRequest, 400, "invalid_request"),
    (ValidationError, 400, "invalid_request"),
    (StoreConflict, 503, "unavailable"),
    (StoreUnavailable, 503, "unavailable"),
)


def _body(error: str, detail: str, status: int) -> JSONResponse:
    return JSONResponse({"error": error, "detail": detail}, status_code=status)


def _detail(refused: Exception) -> str:
    """The text of a refusal. A validation error is each error's location (only the
    model's own field names) and message, never its input."""
    if isinstance(refused, ValidationError):
        parts = []
        for found in refused.errors(include_input=False, include_url=False):
            where = ".".join(str(p) for p in found["loc"] if p in _FIELDS)
            parts.append(f"{where}: {found['msg']}" if where else found["msg"])
        return "; ".join(parts) or "the request is not valid"
    if isinstance(refused, StoreConflict | StoreUnavailable):
        return BUSY
    return str(refused)


_FIELDS = (
    set(Registration.model_fields)
    | set(Heartbeat.model_fields)
    | set(TakeRequest.model_fields)
    | set(AckRequest.model_fields)
    | set(ReplyRequest.model_fields)
)


@dataclass
class Outcome:
    response: Response | None = None


@contextmanager
def refusals() -> Iterator[Outcome]:
    """Runs a handler's body; a refusal becomes ``outcome.response``, so no handler
    has a try ladder of its own. Logged at INFO by type only."""
    outcome = Outcome()
    try:
        yield outcome
    except (HotlineError, ValidationError, StoreConflict, StoreUnavailable) as refused:
        for kind, status, name in REFUSALS:
            if isinstance(refused, kind):
                log.info("a members route refused a call: %s", type(refused).__name__)
                outcome.response = _body(name, _detail(refused), status)
                return
        raise


async def _read(request: Request, model: type[M], empty_ok: bool) -> M:
    """The body as ``model``. A body that isn't JSON, or isn't an object, is a 400."""
    raw = await request.body()
    if empty_ok and not raw.strip():
        return model.model_validate({})
    try:
        data: Any = json.loads(raw)
    except (ValueError, RecursionError):
        raise InvalidRequest("the body is not JSON") from None
    if not isinstance(data, dict):
        raise InvalidRequest("the body is not a JSON object")
    return model.model_validate(data)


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
        errors={
            400: "The body isn't a join or a registration.",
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
            reg = await _read(request, Registration, empty_ok=False)
            members = await mcp.resolve(Members)
            joined = await members.register(reg)
            out.response = JSONResponse(
                joined.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
            )
        assert out.response is not None
        return out.response

    @mcp.route(
        "POST",
        "/members/{member_key}/heartbeat",
        body=Heartbeat,
        responses={204: ("The presence is refreshed.", None)},
        parameters=[MEMBER_TOKEN],
        errors={
            400: "The body isn't a heartbeat.",
            403: "The token is missing, wrong or superseded, or the member left.",
            404: "No such member, or its record expired.",
            409: "That member_id is bound to another member.",
            503: "Hotline's store is busy; try again.",
        },
        tags=["members"],
    )
    async def heartbeat(request: Request) -> Response:
        """Refreshes a member's presence, and may change its title, status or binding.

        The body may be empty. A lapsed presence is revived while the record lives.
        """
        with refusals() as out:
            change = await _read(request, Heartbeat, empty_ok=True)
            members = await mcp.resolve(Members)
            key = request.path_params["member_key"]
            await members.heartbeat(key, _token(request), change)
            out.response = Response(status_code=204)
        assert out.response is not None
        return out.response

    @mcp.route(
        "DELETE",
        "/members/{member_key}",
        responses={204: ("The member has left; a second leave is the same.", None)},
        parameters=[MEMBER_TOKEN],
        errors={
            403: "The token is missing, wrong or superseded.",
            404: "No such member, or its record expired.",
            503: "Hotline's store is busy; try again.",
        },
        tags=["members"],
    )
    async def leave(request: Request) -> Response:
        """Ends a member's presence. Idempotent: leaving again is a 204."""
        with refusals() as out:
            members = await mcp.resolve(Members)
            await members.leave(request.path_params["member_key"], _token(request))
            out.response = Response(status_code=204)
        assert out.response is not None
        return out.response

    mail_errors = {
        400: "The body isn't valid for this call.",
        403: "The token is missing, wrong or superseded, or the member left.",
        404: "No such member, or its record expired.",
        503: "Hotline's store is busy; try again.",
    }

    @mcp.route(
        "POST",
        "/members/{member_key}/inbox/take",
        body=TakeRequest,
        responses={
            200: ("The messages taken.", Taken),
            204: ("There is no mail.", None),
        },
        parameters=[MEMBER_TOKEN],
        errors=mail_errors,
        tags=["members"],
    )
    async def take(request: Request) -> Response:
        """Takes the member's mail, waiting for some when the box is empty.

        Up to `count` messages come back, and the call waits up to `wait` seconds when
        the box is empty. The body may be empty. Mail taken and not acknowledged
        within 30 seconds is handed over again by a later take. Taking starts each
        message's task.
        """
        with refusals() as out:
            ask = await _read(request, TakeRequest, empty_ok=True)
            mail = await mcp.resolve(Mail)
            key = request.path_params["member_key"]
            got = await mail.take(key, _token(request), count=ask.count, wait=ask.wait)
            if got:
                out.response = JSONResponse(
                    Taken(messages=got).model_dump(mode="json", by_alias=True)
                )
            else:
                out.response = Response(status_code=204)
        return _sealed(out.response)

    @mcp.route(
        "POST",
        "/members/{member_key}/inbox/ack",
        body=AckRequest,
        response=Acked,
        parameters=[MEMBER_TOKEN],
        errors=mail_errors,
        tags=["members"],
    )
    async def ack(request: Request) -> Response:
        """Acknowledges messages a take returned, removing them from the member's box.

        An id already acknowledged is not counted.
        """
        with refusals() as out:
            ask = await _read(request, AckRequest, empty_ok=False)
            mail = await mcp.resolve(Mail)
            key = request.path_params["member_key"]
            count = await mail.ack(key, _token(request), ask.ids)
            out.response = JSONResponse(Acked(acked=count).model_dump())
        return _sealed(out.response)

    @mcp.route(
        "POST",
        "/members/{member_key}/reply",
        body=ReplyRequest,
        responses={204: ("The task is completed with the reply.", None)},
        parameters=[MEMBER_TOKEN],
        errors={
            **mail_errors,
            404: "No such member (`not_found`), or no such task (`task_not_found`).",
            409: "The task has ended.",
        },
        tags=["members"],
    )
    async def reply(request: Request) -> Response:
        """Completes one of the member's mail tasks with `text`, taken or not."""
        with refusals() as out:
            ask = await _read(request, ReplyRequest, empty_ok=False)
            mail = await mcp.resolve(Mail)
            key = request.path_params["member_key"]
            await mail.reply(key, _token(request), ask.task_id, ask.text)
            out.response = Response(status_code=204)
        return _sealed(out.response)
