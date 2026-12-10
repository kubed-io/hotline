"""Path A at an input (MCP-15, MCP-35): the form a parked MCP task asks, and how a
leg that ``tasks/update`` re-ran reads its answer.

A task's pending inputs are one form elicitation, keyed ``inputs`` in the
``InputRequiredResult``: a property per input, its schema the input's
``value_schema()``, so the form's ``content`` is exactly ``send_message``'s
``inputs``. ``request_state`` carries the Hotline task's id and the turn that
asked. fastmcp-tasks ends the leg there, holds no worker, and runs the body again
from the top once the form is answered, with ``ctx.request_state`` and
``ctx.input_responses`` set.

An answer is accepted under ``answer_id``, a hash of the MCP task, the turn that
asked and the inputs it answers, never under the carried id: a re-run leg restores
the original call's snapshot, so the carried id names the first user message, and
an answer under it would read as that message redelivered. The same leg run again
computes the same id and finds its answer; an ask of the same ids at a later turn
is a new answer.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from hashlib import sha256

from kubed.mcp import Context
from kubed.mcp.protocol import types

from ..backends import Answer
from ..config import address, display
from ..domain import DataPart, TaskRecord

# The form's key in ``inputRequests``: fastmcp-tasks hands its answer back under it.
INPUTS = "inputs"

# Decided 6: the form's message.
ASKS = "{agent} asks: {prompts}. (task {task_id})"

# What a resumed task's result says the inputs were answered with (Dr K, 12-10).
ANSWERED = "Answered: inputs={{{answers}}}."


def ask(record: TaskRecord) -> types.InputRequiredResult:
    """The one form ``record``'s pending inputs make, and the state a re-run leg
    resumes from: the task and the turn that asked."""
    agent = display(*address(record.agent))
    pending = record.pending_inputs
    schema = {
        "type": "object",
        "properties": {p.input_id: p.value_schema() for p in pending},
        "required": [p.input_id for p in pending if p.required],
    }
    message = ASKS.format(
        agent=agent,
        prompts="; ".join(p.prompt for p in pending),
        task_id=record.task_id,
    )
    form = types.ElicitRequestFormParams(message=message, requested_schema=schema)
    return types.InputRequiredResult(
        input_requests={INPUTS: types.ElicitRequest(params=form)},
        request_state=json.dumps({"task_id": record.task_id, "turn": record.turn}),
    )


def resumed(ctx: Context) -> tuple[str, int] | None:
    """The Hotline task a leg ``tasks/update`` re-ran is parked on, and the turn
    that asked; None on the call's first leg (or a state this module didn't
    write)."""
    raw = ctx.request_state
    if not raw:
        return None
    try:
        state = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(state, dict):
        return None
    task_id, turn = state.get("task_id"), state.get("turn")
    if not (isinstance(task_id, str) and task_id) or type(turn) is not int:
        return None
    return task_id, turn


def answered(ctx: Context, record: TaskRecord) -> dict[str, Answer]:
    """What the form's answer answers on ``record`` (Decided 7): only the inputs
    ``record`` lists pending. They stay listed while the answer's own turn runs, so
    a leg run again after its accept reads the same answer; a terminal task lists
    none.

    ``accept`` is its ``content``; an input left out stays pending. ``decline``
    answers every pending approval ``false`` and leaves a question pending.
    ``cancel`` answers nothing: it only dismissed the question.
    """
    result = (ctx.input_responses or {}).get(INPUTS)
    if not isinstance(result, types.ElicitResult):
        return {}
    pending = {p.input_id: p for p in record.pending_inputs}
    if result.action == "accept":
        content = result.content or {}
        return {k: v for k, v in content.items() if k in pending}  # type: ignore[misc]
    if result.action == "decline":
        return {k: False for k, p in pending.items() if p.kind == "approval"}
    return {}


def answer_id(mcp_task_id: str, turn: int, keys: Iterable[str]) -> str:
    """The request id an answer is accepted under: the MCP task, the turn that
    asked and the inputs it answers, so a leg run again finds its own answer, and
    an ask of the same ids at a later turn is answered anew."""
    joined = ",".join(sorted(keys))
    hashed = sha256(f"{mcp_task_id}:{turn}:{joined}".encode()).hexdigest()
    return "tsk_" + hashed[:32]


def answers_of(record: TaskRecord, turn: int) -> dict[str, Answer]:
    """What answered the ask at ``turn``: the ``inputs`` data part of the reply
    that starts the next turn, whoever sent it. Empty when nothing has."""
    replies = [m for m in record.messages if m.role == "user"]
    if len(replies) <= turn:
        return {}
    for part in replies[turn].parts:
        if isinstance(part, DataPart) and isinstance(part.data, Mapping):
            given = part.data.get("inputs")
            if isinstance(given, Mapping):
                return dict(given)
    return {}


def said(answers: Mapping[str, Answer]) -> str:
    """``ANSWERED`` for ``answers``, each value as MCP-11's prompt writes one."""
    shown = ", ".join(f"'{key}': {_value(value)}" for key, value in answers.items())
    return ANSWERED.format(answers=shown)


def _value(value: Answer) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return f"'{value}'"
