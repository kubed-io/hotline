"""kagent's approvals over the ``a2a`` backend (BCK-30): the extension a card
declares, a pause read into pending inputs, and the response that answers it.

Pure: no I/O and no config. The hub redacts every prompt and ``metadata`` (BCK-15).
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    TypeAdapter,
    ValidationError,
)

from ..domain import PendingInput

# The extension's URI, as a card declares it and a request activates it (BCK-30).
HITL = "https://kagent.dev/extensions/hitl/v1"

# The text part of the message that answers a pause: kagent's own (BCK-30).
HUMAN_INPUT = "Human input supplied"

# Who asks, in a prompt: the agent, or with ``nested`` its subagent (BCK-30).
AGENT = "the agent"
SUBAGENT = "the agent's subagent {name}"
SUBAGENT_UNNAMED = "the agent's subagent"
# A tool approval's prompt; {args} is the arguments' JSON, at most ARGS_SHOWN long.
ASKS_TOOL = "{asker} asks to run the tool {name} with {args}"
# ... and when it is longer: never cut, since a cut could split a secret (BCK-15).
ASKS_TOOL_LONG = (
    "{asker} asks to run the tool {name}; its arguments are in this input's metadata"
)
ARGS_SHOWN = 2000
# A nested question's prompt.
ASKS = "{asker} asks: {question}"
# An open question's choices, after its text.
CHOICES = "{question} (choices: {choices})"

# What a prompt never shows as it is: control and format characters, and the line and
# paragraph separators U+2028 and U+2029, which break a line as a newline does.
_HIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp"})

_TOOLS = "tool_approval_request"
_QUESTIONS = "ask_user_request"


class _Read(BaseModel):
    """Lenient, as ``wire.Wire`` is: an unknown field is ignored."""

    model_config = ConfigDict(extra="ignore")


class _Tool(_Read):
    id: StrictStr = Field(min_length=1)
    name: StrictStr = Field(min_length=1)
    args: dict[str, Any] | None = None
    url_elicitation: Any = None


class _Nested(_Read):
    subagent_name: StrictStr | None = None
    # Read only by a tool approval, which decides on these (BCK-30).
    tools: Any = None


class _ToolRequest(_Read):
    # Read only without ``nested``: with it, the block's own are decided on.
    tools: Any = None
    nested: _Nested | None = None


class _Question(_Read):
    question: StrictStr
    choices: list[StrictStr] | None = None
    multiple: StrictBool | None = None


class _QuestionRequest(_Read):
    id: StrictStr = Field(min_length=1)
    questions: list[_Question] = Field(min_length=1)
    nested: _Nested | None = None


_TOOL_LIST = TypeAdapter(list[_Tool])


@dataclass(frozen=True)
class Pause:
    """A pause read: its pending inputs, and what ``backend_state["pause"]``
    keeps of it."""

    inputs: list[PendingInput]
    state: dict[str, Any]


def pause_of(payload: Any) -> Pause | None:
    """kagent's pause read by its ``type`` (BCK-30); None for a payload of another
    ``type``, or one that doesn't parse."""
    if not isinstance(payload, dict):
        return None
    try:
        if payload.get("type") == _TOOLS:
            return _tools(_ToolRequest.model_validate(payload))
        if payload.get("type") == _QUESTIONS:
            return _questions(_QuestionRequest.model_validate(payload))
    except ValidationError:
        return None
    return None


def _plain(text: str) -> str:
    """A name the remote gives, without its control and format characters and its
    line and paragraph separators (BCK-30)."""
    return "".join(c for c in text if unicodedata.category(c) not in _HIDDEN)


def escaped(text: str) -> str:
    """``text`` with each control and format character, and each line and paragraph
    separator, written as its JSON escape, so what a person approves hides nothing
    (BCK-26, BCK-30)."""
    return "".join(
        json.dumps(c)[1:-1] if unicodedata.category(c) in _HIDDEN else c for c in text
    )


def _shown(args: dict[str, Any]) -> str:
    """A tool's arguments as JSON, ``escaped`` (BCK-30): JSON's own escapes only the
    C0 ones."""
    return escaped(json.dumps(args, ensure_ascii=False))


def _asker(nested: _Nested | None) -> str:
    if nested is None:
        return AGENT
    name = _plain(nested.subagent_name or "").strip()
    return SUBAGENT.format(name=name) if name else SUBAGENT_UNNAMED


def _tools(request: _ToolRequest) -> Pause | None:
    """Each tool decided on is an approval (BCK-30)."""
    given = request.nested.tools if request.nested else request.tools
    if not given:
        return None
    tools = _TOOL_LIST.validate_python(given)
    ids = [tool.id for tool in tools]
    if len(set(ids)) < len(ids) or any(t.url_elicitation is not None for t in tools):
        # A URL elicitation is BCK-26's generic question: approving it would say
        # the person finished a URL they never saw.
        return None
    asker = _asker(request.nested)
    inputs = []
    for tool in tools:
        args = tool.args or {}
        shown = _shown(args)
        name = _plain(tool.name)
        prompt = (
            ASKS_TOOL.format(asker=asker, name=name, args=shown)
            if len(shown) <= ARGS_SHOWN
            else ASKS_TOOL_LONG.format(asker=asker, name=name)
        )
        inputs.append(
            PendingInput(
                input_id=tool.id,
                kind="approval",
                prompt=prompt,
                metadata={"name": tool.name, "args": args},
            )
        )
    return Pause(inputs, {"kind": "tools", "ids": ids, "held": {}})


def _questions(request: _QuestionRequest) -> Pause:
    """Each question is a question, ``<request id>:<n>`` (BCK-30)."""
    inputs = []
    for n, asked in enumerate(request.questions, start=1):
        choices = asked.choices or []
        open_ = bool(asked.multiple) or not choices
        text = asked.question
        if open_ and choices:
            text = CHOICES.format(question=text, choices=", ".join(choices))
        if request.nested is not None:
            text = ASKS.format(asker=_asker(request.nested), question=text)
        inputs.append(
            PendingInput(
                input_id=f"{request.id}:{n}",
                kind="question",
                prompt=text,
                options=[] if open_ else list(choices),
            )
        )
    ids = [i.input_id for i in inputs]
    return Pause(
        inputs, {"kind": "questions", "id": request.id, "ids": ids, "held": {}}
    )


def response_of(pause: Mapping[str, Any]) -> dict[str, Any]:
    """The ``metadata[HITL]`` of the message that answers ``pause``, once every id
    of it is held (BCK-30): each answer in the pause's order, a rejection's reason
    only on a rejection, since kagent refuses an approval that carries one."""
    held = pause["held"]
    if pause["kind"] == "tools":
        approvals = []
        for input_id in pause["ids"]:
            given = held[input_id]
            approval: dict[str, Any] = {"id": input_id, "approved": given["value"]}
            if given["value"] is False and given.get("reason"):
                approval["rejection_reason"] = given["reason"]
            approvals.append(approval)
        return {"type": "tool_approval_response", "approvals": approvals}
    return {
        "type": "ask_user_response",
        "id": pause["id"],
        "answers": [{"answer": [held[i]["value"]]} for i in pause["ids"]],
    }
