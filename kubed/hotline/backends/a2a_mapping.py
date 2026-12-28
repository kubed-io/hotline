"""What the ``a2a`` backend says of another server's answers: its texts, word for word
from BCK-24 to BCK-26."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    ValidationError,
)

from ..a2a import wire
from ..a2a.mapping import artifact_from, message_from
from ..domain import Message, PendingInput, TaskState, TextPart
from .a2a_hitl import HITL, Pause, escaped, pause_of
from .base import TurnResult

# BCK-24: a card with no interface Hotline speaks. {offered} lists each binding and
# version the card offered, or "none".
NO_INTERFACE = (
    "the agent's card offers no A2A 1.0 JSON-RPC interface (offered: {offered})"
)
# BCK-24: a card never read, for any answer that is not a card.
CARD_UNREAD = "the agent's card could not be read"
# BCK-25: the guard refused the interface; {reason} is its fixed reason.
REFUSED = "the agent's interface was refused: {reason}"
# BCK-25: a JSON-RPC error, named by its code alone.
RPC_ERROR = "the agent answered an error ({code})"
# BCK-25: a body that is JSON but no answer Hotline reads.
UNREAD_ANSWER = "the agent's response could not be read"
NOT_JSON = "the agent's response is not JSON"
# BCK-26: a remote task that ended without what was asked.
TASK_FAILED = "the agent's task failed"
REJECTED = "the agent rejected the message"
AUTH_REQUIRED = "the agent asked for an authorization Hotline can't give"
# BCK-26: an input-required task with no status text, and its one input's id.
ASKS = "the agent asks for more input"
REPLY = "reply"
# BCK-26: a pause that lists its inputs in a way Hotline can't read. It fails the
# turn: another Hotline takes a text alone as accepting every input (A2A-9).
INPUTS_UNREAD = "the agent's pending inputs could not be read"

# The remote states a turn ends in, as Hotline's (BCK-26). REJECTED and
# AUTH_REQUIRED fail the turn: Hotline's own rejected is a refused message only.
_ENDS: dict[str, TaskState] = {
    "TASK_STATE_COMPLETED": TaskState.COMPLETED,
    "TASK_STATE_FAILED": TaskState.FAILED,
    "TASK_STATE_CANCELED": TaskState.CANCELLED,
    "TASK_STATE_REJECTED": TaskState.FAILED,
    "TASK_STATE_AUTH_REQUIRED": TaskState.FAILED,
}
# A failed turn's text when the remote's status says nothing (BCK-26).
_UNSAID: dict[str, str] = {
    "TASK_STATE_FAILED": TASK_FAILED,
    "TASK_STATE_REJECTED": REJECTED,
}

# The keys of backend_state a fresh answer of the remote replaces: the open remote
# task and whether its pause lists its inputs (BCK-26), and kagent's pause with its
# held answers, which belong to that pause alone (BCK-30).
_TASK_KEYS = ("task_id", "remote_state", "inputs", "pause")


class _Listed(BaseModel):
    """A pending input as another Hotline lists it (A2A-9); an unknown field is
    ignored."""

    model_config = ConfigDict(extra="ignore")

    input_id: StrictStr = Field(alias="inputId", min_length=1)
    kind: Literal["approval", "question"]
    prompt: StrictStr
    options: list[StrictStr] = Field(default_factory=list)
    required: StrictBool = True


class _InputsUnread(Exception):
    """A pause lists its inputs, and one of them can't be read."""


def result_of(
    answer: wire.Task | wire.Message,
    prior: Mapping[str, Any],
    *,
    activated: Collection[str] = (),
) -> TurnResult:
    """The turn another server's answer comes to (BCK-26). ``prior`` is the task's
    ``backend_state``; the result keeps its ``cursor`` unless the answer names
    another context. ``activated`` lists the extensions the request that was
    answered activated (BCK-30)."""
    if isinstance(answer, wire.Message):
        # A message ends the turn, and leaves no remote task open.
        state = {k: v for k, v in prior.items() if k not in _TASK_KEYS}
        cursor = answer.context_id or prior.get("cursor")
        if cursor:
            state["cursor"] = cursor
        return TurnResult(
            state=TaskState.COMPLETED,
            message=message_from(answer),
            backend_state=state,
            cursor=cursor,
        )
    return _task_result(answer, prior, activated)


def _said(message: Message | None) -> str | None:
    """A message's text parts, one per line; None when it says nothing."""
    if message is None:
        return None
    words = "\n".join(p.text for p in message.parts if isinstance(p, TextPart))
    return words or None


def _pause(task: wire.Task, activated: Collection[str]) -> Pause | None:
    """kagent's pause in an input-required task's status message, read only from
    the answer to a request that activated the extension (BCK-30)."""
    message = task.status.message
    if HITL not in activated or message is None or not message.metadata:
        return None
    return pause_of(message.metadata.get(HITL))


def _listed(task: wire.Task) -> list[PendingInput]:
    """The pending inputs an input-required task's status message lists as data
    parts, as another Hotline's does (BCK-26, A2A-9); none when it lists none.

    Raises:
        _InputsUnread: one listed doesn't parse, or two have one id.
    """
    message = task.status.message
    given = [
        part.data
        for part in (message.parts if message else ())
        if isinstance(part.data, dict) and {"inputId", "kind"} <= part.data.keys()
    ]
    try:
        listed = [_Listed.model_validate(data) for data in given]
    except ValidationError:
        # Its text quotes the remote's values.
        raise _InputsUnread from None
    if len({asked.input_id for asked in listed}) < len(listed):
        raise _InputsUnread
    return [
        PendingInput(
            input_id=asked.input_id,
            kind=asked.kind,
            # A question's lines are its own; what is approved hides nothing.
            prompt=escaped(asked.prompt) if asked.kind == "approval" else asked.prompt,
            options=asked.options,
            required=asked.required,
        )
        for asked in listed
    ]


def _task_result(
    task: wire.Task, prior: Mapping[str, Any], activated: Collection[str]
) -> TurnResult:
    """BCK-26: a remote task by its state. Its id and state stay in
    ``backend_state``, its ``contextId`` is the next cursor, and its status
    message and artifacts are the turn's."""
    remote = task.status.state
    state: dict[str, Any] = {
        **{k: v for k, v in prior.items() if k not in _TASK_KEYS},
        "task_id": task.id,
        "remote_state": remote,
    }
    cursor = task.context_id or prior.get("cursor")
    if cursor:
        state["cursor"] = cursor
    message = message_from(task.status.message) if task.status.message else None
    words = _said(message)
    turn: dict[str, Any] = {
        "message": message,
        "artifacts": [artifact_from(a) for a in task.artifacts or []],
        "backend_state": state,
        "cursor": cursor,
    }
    if remote in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"):
        # A pending result: the hub's check: timer follows it (BCK-32).
        return TurnResult(state=TaskState.WORKING, job=task.id, **turn)
    if remote == "TASK_STATE_INPUT_REQUIRED":
        if (pause := _pause(task, activated)) is not None:
            # BCK-30 in place of BCK-26's one open question.
            state["pause"] = pause.state
            return TurnResult(
                state=TaskState.INPUT_REQUIRED, pending_inputs=pause.inputs, **turn
            )
        try:
            listed = _listed(task)
        except _InputsUnread:
            unread = {**turn, "message": None}
            return TurnResult(
                state=TaskState.FAILED, status_message=INPUTS_UNREAD, **unread
            )
        if listed:
            state["inputs"] = True
            # Its text says how to answer the remote, which the caller never does.
            return TurnResult(
                state=TaskState.INPUT_REQUIRED,
                pending_inputs=listed,
                **{**turn, "message": None},
            )
        asked = PendingInput(input_id=REPLY, kind="question", prompt=words or ASKS)
        return TurnResult(
            state=TaskState.INPUT_REQUIRED, pending_inputs=[asked], **turn
        )
    ended = _ENDS[remote]
    if ended is not TaskState.FAILED:
        return TurnResult(state=ended, **turn)
    if remote == "TASK_STATE_AUTH_REQUIRED":
        # Hotline can't give it; the hub cancels the open task (BCK-16).
        return TurnResult(state=ended, status_message=AUTH_REQUIRED, **turn)
    return TurnResult(state=ended, status_message=words or _UNSAID[remote], **turn)
