"""A Responses API body, or its HTTP error, as a ``TurnResult`` (BCK-6, BCK-17).

The mapping is pure: no client, no store, no clock but the ids it mints. It lives
apart from the ``openai_responses`` backend so that the first exchange, a poll
(BCK-18) and an answered approval all read a response the same way, and so that it
is tested on bodies alone. A message carries only what the agent said, never the
request or a credential.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from ..domain import (
    Artifact,
    DataPart,
    PendingInput,
    TaskState,
    agent_message,
    new_id,
)
from .base import TurnResult

if TYPE_CHECKING:  # openai_responses imports this module
    from .openai_responses import OpenAIResponsesConfig

_STATES = {
    "queued": TaskState.SUBMITTED,
    "in_progress": TaskState.WORKING,
    "cancelled": TaskState.CANCELLED,
}

# Items that are not artifacts: text is read from messages, the rest is the agent's
# own bookkeeping. Approval items (BCK-7) are a pending input, never an artifact.
_APPROVALS = frozenset({"mcp_approval_request", "approval_request"})
_NOT_ARTIFACTS = _APPROVALS | {"message", "reasoning", "mcp_list_tools"}


def failed(prior: Mapping[str, Any], message: str) -> TurnResult:
    """A failed turn, which loses neither the state nor the cursor."""
    return TurnResult(
        state=TaskState.FAILED,
        status_message=message,
        backend_state=dict(prior),
        cursor=prior.get("cursor"),
    )


def _dict(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _conversation_id(data: Mapping[str, Any]) -> str | None:
    conversation = data.get("conversation")
    if isinstance(conversation, str):
        return conversation or None
    found = _dict(conversation).get("id")
    return found if isinstance(found, str) and found else None


def _state(
    agent: OpenAIResponsesConfig, data: Mapping[str, Any], prior: Mapping[str, Any]
) -> dict[str, Any]:
    """``prior`` with this body's ids, the cursor, and the approvals of this result
    (none until BCK-7 fills them)."""
    state = dict(prior)
    response_id = data.get("id")
    if isinstance(response_id, str) and response_id:
        state["response_id"] = response_id
    else:
        response_id = None
    conversation_id = _conversation_id(data)
    if conversation_id:
        state["conversation_id"] = conversation_id
    named = response_id if agent.continuity == "previous_response_id" else None
    if agent.continuity == "conversation":
        named = conversation_id
    if named:
        state["cursor"] = named
    state["approvals"] = {}
    return state


def _has_control(text: str) -> bool:
    return any(ord(char) < 0x20 or ord(char) == 0x7F for char in text)


def approval_path(url: str) -> str | None:
    """BCK-9: what follows the first ``/approvals/`` of an n8n item's ``url``, query
    included. ``None`` when there is no such segment, nothing follows it, a path
    segment is ``..`` (however it is encoded), or it holds a control character, raw
    or percent-encoded: the url itself is never called."""
    _, found, rest = url.partition("/approvals/")
    if not found or _has_control(rest) or _has_control(unquote(rest)):
        return None
    path = rest.split("?", 1)[0].split("#", 1)[0]
    if not path:
        return None
    decoded = unquote(path).replace("\\", "/")
    if ".." in decoded.split("/"):
        return None
    return rest


def _prompt(agent: OpenAIResponsesConfig, item: Mapping[str, Any]) -> str:
    shown = item.get("display_name") or item.get("name")
    prompt = f"{agent.title or agent.name} asks to run `{shown}`"
    arguments = item.get("arguments")
    if not arguments:
        return prompt
    args = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return f"{prompt} with {args}"


def _approvals(
    agent: OpenAIResponsesConfig, items: list[Mapping[str, Any]]
) -> tuple[list[PendingInput], dict[str, Any], str | None]:
    """BCK-7 to BCK-9: the pending inputs of the approval items, what answering them
    needs, and the failure that stops them, if any."""
    pending: list[PendingInput] = []
    approvals: dict[str, Any] = {}
    for item in items:
        input_id = item.get("id")
        if not isinstance(input_id, str) or not input_id:
            return [], {}, "an approval request has no id"
        metadata: dict[str, Any] = {"tool": item.get("name")}
        if item.get("type") == "approval_request":
            if not agent.approvals_url:
                return (
                    [],
                    {},
                    f"agent {agent.name} sent an approval request but has no "
                    "approvals_url to answer it on",
                )
            url = item.get("url")
            path = approval_path(url) if isinstance(url, str) else None
            if path is None:
                return (
                    [],
                    {},
                    f"approval request {input_id} has no usable /approvals/ path",
                )
            metadata["session_scope"] = item.get("supports_session_approval")
            approvals[input_id] = {"kind": "n8n", "path": path}
        else:
            approvals[input_id] = {"kind": "openai", "path": None}
        pending.append(
            PendingInput(
                input_id=input_id,
                kind="approval",
                prompt=_prompt(agent, item),
                options=["approve", "reject"],
                metadata=metadata,
            )
        )
    return pending, approvals, None


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _kind(item: Mapping[str, Any]) -> str | None:
    """An item's ``type``, or None when it is not a non-empty string."""
    kind = item.get("type")
    return kind if isinstance(kind, str) and kind else None


def _text(item: Mapping[str, Any]) -> str:
    return "".join(
        chunk["text"]
        for chunk in _list(item.get("content"))
        if isinstance(chunk, Mapping)
        and chunk.get("type") == "output_text"
        and isinstance(chunk.get("text"), str)
    )


def map_response(
    agent: OpenAIResponsesConfig, data: Mapping[str, Any], prior: Mapping[str, Any]
) -> TurnResult:
    """BCK-6: a response body as a turn. Every result carries the new state and
    cursor."""
    state = _state(agent, data, prior)
    cursor = state.get("cursor")

    def result(task_state: TaskState, **fields: Any) -> TurnResult:
        return TurnResult(
            state=task_state, backend_state=state, cursor=cursor, **fields
        )

    status = data.get("status")
    if not isinstance(status, str):
        status = None  # not a status at all: unknown, below
    if status in _STATES:
        return result(_STATES[status])
    if status == "failed":
        message = _dict(data.get("error")).get("message")
        return result(
            TaskState.FAILED,
            status_message=message
            if isinstance(message, str) and message
            else "the agent's response failed",
        )
    if status not in ("completed", "incomplete"):
        return result(
            TaskState.FAILED,
            status_message="the agent's response has no known status",
        )

    # An item with no usable type is neither text, an artifact nor an approval.
    items = [
        i for i in _list(data.get("output")) if isinstance(i, Mapping) and _kind(i)
    ]
    asks = [i for i in items if _kind(i) in _APPROVALS]
    texts: list[str] = []
    artifacts: list[Artifact] = []
    for item in items:
        kind = _kind(item)
        if kind == "message":
            if text := _text(item):
                texts.append(text)
        elif kind not in _NOT_ARTIFACTS:
            item_id = item.get("id")
            artifacts.append(
                Artifact(
                    artifact_id=item_id
                    if isinstance(item_id, str) and item_id
                    else new_id("art"),
                    name=kind,
                    parts=[DataPart(data=item, mime_type="application/json")],
                    metadata={"type": kind},
                )
            )
    message = agent_message("\n\n".join(texts)) if texts else None
    if asks:
        pending, approvals, failure = _approvals(agent, asks)
        if failure:
            return result(TaskState.FAILED, status_message=failure)
        state["approvals"] = approvals
        return result(TaskState.INPUT_REQUIRED, message=message, pending_inputs=pending)
    if status == "incomplete":
        reason = _dict(data.get("incomplete_details")).get("reason")
        return result(
            TaskState.FAILED,
            status_message=f"incomplete: {reason}"
            if isinstance(reason, str) and reason
            else "the agent's response is incomplete",
        )
    return result(TaskState.COMPLETED, message=message, artifacts=artifacts)


def map_error(status_code: int, body: bytes, prior: Mapping[str, Any]) -> TurnResult:
    """BCK-6 and BCK-17: an HTTP error as a failed turn. Only the error's code and
    message are quoted, never the body."""
    try:
        error = json.loads(body).get("error")
    except (ValueError, AttributeError):
        error = None
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str) or not message:
        return failed(prior, f"the agent answered HTTP {status_code}")
    code = error.get("code")
    if not isinstance(code, str) or not code:
        return failed(prior, message)
    if status_code == 404 and code == "conversation_not_found":
        return TurnResult(
            state=TaskState.FAILED,
            status_message=(
                "the agent no longer has this conversation "
                "(conversation_not_found): start a new conversation"
            ),
            forget_context=True,
        )
    return failed(prior, f"{code}: {message}")
