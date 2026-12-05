"""A2A's error codes, and which one each hub refusal becomes."""

from __future__ import annotations

from ..domain import (
    AgentOffline,
    ContextBusy,
    ContextNotFound,
    DecisionRequired,
    HotlineError,
    InvalidRequest,
    TaskNotAcceptingInput,
    TaskNotCancelable,
    TaskNotFound,
    UnknownAgent,
)

# JSON-RPC 2.0
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
# A2A 1.0, section 5.4
TASK_NOT_FOUND = -32001
TASK_NOT_CANCELABLE = -32002
UNSUPPORTED_OPERATION = -32004
VERSION_NOT_SUPPORTED = -32009

# The first match by isinstance wins, so a subclass goes before its base.
CODES: tuple[tuple[type[HotlineError], int], ...] = (
    (TaskNotFound, TASK_NOT_FOUND),
    (TaskNotCancelable, TASK_NOT_CANCELABLE),
    (UnknownAgent, INVALID_PARAMS),
    (AgentOffline, INVALID_PARAMS),
    (ContextNotFound, INVALID_PARAMS),
    (ContextBusy, INVALID_PARAMS),
    (TaskNotAcceptingInput, INVALID_PARAMS),
    (DecisionRequired, INVALID_PARAMS),
    (InvalidRequest, INVALID_PARAMS),
    (HotlineError, INTERNAL_ERROR),
)


class A2AError(Exception):
    """A JSON-RPC error to answer with."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def code_of(refused: HotlineError) -> int:
    return next(code for kind, code in CODES if isinstance(refused, kind))
