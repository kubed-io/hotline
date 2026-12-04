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

from ..domain import Artifact, DataPart, TaskState, agent_message, new_id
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
_NOT_ARTIFACTS = frozenset(
    {
        "message",
        "reasoning",
        "mcp_list_tools",
        "mcp_approval_request",
        "approval_request",
    }
)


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
    (none here: BCK-7 fills them)."""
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


def _text(item: Mapping[str, Any]) -> str:
    return "".join(
        chunk["text"]
        for chunk in item.get("content") or ()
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
    if status == "incomplete":
        reason = _dict(data.get("incomplete_details")).get("reason")
        return result(TaskState.FAILED, status_message=f"incomplete: {reason}")
    if status != "completed":
        return result(
            TaskState.FAILED,
            status_message="the agent's response has no known status",
        )

    texts: list[str] = []
    artifacts: list[Artifact] = []
    for item in data.get("output") or ():
        if not isinstance(item, Mapping):
            continue
        kind = item.get("type")
        if kind == "message":
            if text := _text(item):
                texts.append(text)
        elif kind not in _NOT_ARTIFACTS:
            artifacts.append(
                Artifact(
                    artifact_id=item.get("id") or new_id("art"),
                    name=kind,
                    parts=[DataPart(data=item, mime_type="application/json")],
                    metadata={"type": kind},
                )
            )
    message = agent_message("\n\n".join(texts)) if texts else None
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
