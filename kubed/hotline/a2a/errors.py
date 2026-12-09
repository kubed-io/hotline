"""A2A's error codes, and which one each hub refusal becomes (#35's split)."""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from kubed.mcp.store import StoreConflict, StoreUnavailable
from pydantic import ValidationError

from ..backends.sanitize import redact
from ..domain import (
    AgentOffline,
    ContextBusy,
    ContextNotFound,
    DecisionRequired,
    HotlineError,
    InvalidRequest,
    NotAccepted,
    TaskNotAcceptingInput,
    TaskNotCancelable,
    TaskNotFound,
    TaskTerminal,
    UnknownAgent,
    Words,
)

log = logging.getLogger(__name__)

# JSON-RPC 2.0
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
# A2A 1.0, section 5.4
TASK_NOT_FOUND = -32001
TASK_NOT_CANCELABLE = -32002
PUSH_NOT_SUPPORTED = -32003
UNSUPPORTED_OPERATION = -32004
VERSION_NOT_SUPPORTED = -32009

# A store or queue failure before any task exists. Once a send has accepted one, the
# text names it to poll (``POLL_*``): sending again would start a second task.
STORE_BUSY = "Hotline's store is busy; try again."
STORE_DOWN = "Hotline's store can't be reached; try again."
FAILED = "Hotline couldn't take the call ({type}); try again."
POLL_BUSY = "Hotline's store is busy; poll GetTask with id '{task_id}'."
POLL_DOWN = "Hotline's store can't be reached; poll GetTask with id '{task_id}'."
POLL_FAILED = (
    "Hotline couldn't finish the call ({type}); poll GetTask with id '{task_id}'."
)
# A stream whose wake-ups stopped: the bus closed as the server stops (A2A-10).
POLL_STOPPED = "Hotline stopped watching the task; poll GetTask with id '{task_id}'."

# A2A's names for what a hub refusal mentions (``HotlineError.worded``).
WORDS = Words(
    send="SendMessage",
    task_id="message.taskId",
    context_id="message.contextId",
    input_id="inputId",
    decision="a decision data part",
    inspect="Call GET /agents",
    page_token="pageToken",
    given="{name} '{value}'",
)

# The first match by isinstance wins, so a subclass goes before its base.
CODES: tuple[tuple[type[HotlineError], int], ...] = (
    (TaskNotFound, TASK_NOT_FOUND),
    (TaskNotCancelable, TASK_NOT_CANCELABLE),
    (UnknownAgent, INVALID_PARAMS),
    (AgentOffline, INVALID_PARAMS),
    (ContextNotFound, INVALID_PARAMS),
    (ContextBusy, INVALID_PARAMS),
    (TaskTerminal, UNSUPPORTED_OPERATION),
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


def invalid_params(invalid: ValidationError, *, under: tuple = ()) -> str:
    """pydantic's own messages, each at its place under ``under``: they never carry
    the input."""
    problems = []
    for problem in invalid.errors(include_url=False, include_input=False):
        where = ".".join(map(str, (*under, *problem["loc"])))
        problems.append(f"{where}: {problem['msg']}" if where else problem["msg"])
    return "Invalid params: " + "; ".join(problems)


def code_of(refused: HotlineError) -> int:
    return next(code for kind, code in CODES if isinstance(refused, kind))


@contextmanager
def refusals(taken: Callable[[], str | None] | None = None) -> Iterator[None]:
    """A hub refusal, as the JSON-RPC error the caller reads: ``mcp/tools.py``'s
    ``refusals`` for A2A.

    A ``HotlineError`` keeps its text, worded in A2A's terms (``WORDS``), under its
    code in ``CODES``. A ``StoreConflict`` that outlasted the store's retries is a
    fixed text: the conflict's own names a key, so neither the error nor the log
    quotes it. Any other failure, a store or a queue that can't be reached included,
    is a fixed text that names at most its type: its own may name a host. Its
    traceback is logged, redacted.

    ``taken`` returns the id of the task the hub accepted, or None before then. With
    an id, the fixed text names it to poll with GetTask; without one, it reads "try
    again". An ``A2AError`` raised inside passes unchanged, and so does a
    ``NotAccepted``: ``rpc.serve`` answers it as the route's 404, as for an agent that
    isn't there (A2A-7).
    """
    try:
        yield
    except NotAccepted:
        raise
    except HotlineError as refused:
        raise A2AError(code_of(refused), refused.text_for(WORDS)) from None
    except A2AError:
        raise
    except StoreConflict:
        log.warning("an A2A call was refused: the store stayed busy (StoreConflict)")
        task_id = taken() if taken is not None else None
        if task_id is not None:
            raise A2AError(INTERNAL_ERROR, POLL_BUSY.format(task_id=task_id)) from None
        raise A2AError(INTERNAL_ERROR, STORE_BUSY) from None
    except Exception as failed:  # noqa: BLE001 - its text may name a host (#35)
        trace = redact("".join(traceback.format_exception(failed)))
        log.error("an A2A call failed\n%s", trace.rstrip("\n"))
        kind = type(failed).__name__
        task_id = taken() if taken is not None else None
        if task_id is not None:
            if isinstance(failed, StoreUnavailable):
                text = POLL_DOWN.format(task_id=task_id)
            else:
                text = POLL_FAILED.format(type=kind, task_id=task_id)
        elif isinstance(failed, StoreUnavailable):
            text = STORE_DOWN
        else:
            text = FAILED.format(type=kind)
        raise A2AError(INTERNAL_ERROR, text) from None
