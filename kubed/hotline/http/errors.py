"""What the plain routes answer when a call is refused: one table of a refusal's
type to its status and error name, and the body reader (HTTP-3).

A refusal's body is ``{"error", "detail"}`` with a text that quotes nothing the client
sent, and no store detail.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, TypeVar

from kubed.mcp.store import StoreConflict, StoreUnavailable
from pydantic import BaseModel, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..domain import (
    AckRequest,
    AgentOffline,
    ContextBusy,
    ContextNotFound,
    Heartbeat,
    HotlineError,
    InvalidRequest,
    MemberForbidden,
    MemberNotFound,
    MemberSend,
    NameTaken,
    NoScheduler,
    NoWake,
    RefuseRequest,
    Registration,
    TakeRequest,
    TaskNotFound,
    TaskTerminal,
    UnknownAgent,
    WakeClaim,
    WakeConflict,
)

log = logging.getLogger(__name__)

M = TypeVar("M", bound=BaseModel)

BUSY = "Hotline's store is busy; try again."

# The hub's texts for these name what the client sent: the route's are fixed.
FIXED: tuple[tuple[type[Exception], str], ...] = (
    (UnknownAgent, "no such agent"),
    (ContextNotFound, "no such conversation with that agent"),
    (ContextBusy, "the conversation is busy with an earlier task"),
    (AgentOffline, "the agent is offline"),
    (NoScheduler, "the scheduler isn't available; try again."),
    (TaskNotFound, "no such task"),
    (TaskTerminal, "the task has ended"),
)

# One table: a refusal's type to its status and error name. The first match wins, so
# a subclass goes before its parent. A refusal keeps its own text (the hub's are
# fixed), except the store's, which is the fixed ``BUSY``.
REFUSALS: tuple[tuple[type[Exception], int, str], ...] = (
    (MemberNotFound, 404, "not_found"),
    (MemberForbidden, 403, "forbidden"),
    (NameTaken, 409, "conflict"),
    (UnknownAgent, 404, "unknown_agent"),
    (ContextNotFound, 404, "context_not_found"),
    (ContextBusy, 409, "context_busy"),
    (AgentOffline, 409, "agent_offline"),
    (TaskNotFound, 404, "not_found"),
    (TaskTerminal, 409, "task_terminal"),
    (NoWake, 404, "no_wake"),
    (WakeConflict, 409, "wake_conflict"),
    (NoScheduler, 503, "unavailable"),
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
    for kind, text in FIXED:
        if isinstance(refused, kind):
            return text
    return str(refused)


_FIELDS = (
    set(Registration.model_fields)
    | set(Heartbeat.model_fields)
    | set(TakeRequest.model_fields)
    | set(AckRequest.model_fields)
    | set(MemberSend.model_fields)
    | set(WakeClaim.model_fields)
    | set(RefuseRequest.model_fields)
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
                log.info("a route refused a call: %s", type(refused).__name__)
                outcome.response = _body(name, _detail(refused), status)
                return
        raise


async def read_body(request: Request, model: type[M], empty_ok: bool) -> M:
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
