"""A Responses API body, and its error, as a turn."""

from __future__ import annotations

import json

import pytest
from mock_backends import n8n_agent, openai_agent

from kubed.hotline.backends.mapping import map_error, map_response
from kubed.hotline.domain import TaskState, TextPart

pytestmark = pytest.mark.unit

MSG = {
    "type": "message",
    "id": "msg_a",
    "role": "assistant",
    "content": [
        {"type": "output_text", "text": "Hel"},
        {"type": "output_text", "text": "lo"},
    ],
}


def resp(status: str = "completed", output: tuple | list = (), **extra) -> dict:
    return {
        "id": "resp_1",
        "object": "response",
        "status": status,
        "output": list(output),
        **extra,
    }


def test_completed_joins_message_text_and_keeps_tool_items_as_artifacts() -> None:
    bye = {**MSG, "id": "msg_b", "content": [{"type": "output_text", "text": "Bye"}]}
    call = {"type": "mcp_call", "id": "mcp_1", "name": "deploy", "output": "ok"}
    tools = {"type": "mcp_list_tools", "id": "mcpl_1", "server_label": "docs"}
    reasoning = {"type": "reasoning", "id": "rs_1"}
    result = map_response(
        openai_agent(), resp(output=[reasoning, tools, MSG, call, bye]), {}
    )
    assert result.state is TaskState.COMPLETED
    assert result.message.parts == [TextPart(text="Hello\n\nBye")]
    (artifact,) = result.artifacts
    assert (artifact.artifact_id, artifact.name) == ("mcp_1", "mcp_call")
    assert artifact.metadata == {"type": "mcp_call"}
    assert (artifact.parts[0].data, artifact.parts[0].mime_type) == (
        call,
        "application/json",
    )


def test_completed_with_no_message_has_none() -> None:
    result = map_response(openai_agent(), resp(), {})
    assert result.state is TaskState.COMPLETED
    assert result.message is None


@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("queued", TaskState.SUBMITTED),
        ("in_progress", TaskState.WORKING),
        ("cancelled", TaskState.CANCELLED),
    ],
)
def test_status_maps_to_state(status: str, state: TaskState) -> None:
    result = map_response(openai_agent(), resp(status), {})
    assert result.state is state
    assert result.backend_state["response_id"] == "resp_1"


def test_incomplete_and_failed_carry_their_reason() -> None:
    details = {"reason": "max_output_tokens"}
    incomplete = map_response(
        openai_agent(), resp("incomplete", incomplete_details=details), {}
    )
    assert (incomplete.state, incomplete.status_message) == (
        TaskState.FAILED,
        "incomplete: max_output_tokens",
    )
    error = {"code": "server_error", "message": "boom"}
    failed = map_response(openai_agent(), resp("failed", error=error), {})
    assert (failed.state, failed.status_message) == (TaskState.FAILED, "boom")


def test_an_unknown_status_fails() -> None:
    result = map_response(openai_agent(), resp("paused"), {})
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's response has no known status",
    )


def test_the_cursor_follows_continuity() -> None:
    data = resp(output=[MSG], conversation={"id": "conv_1"})
    stale = {"approvals": {"old": {"kind": "openai", "path": None}}}
    by_id = map_response(openai_agent(), data, stale)
    assert by_id.cursor == "resp_1"
    assert by_id.backend_state == {
        "cursor": "resp_1",
        "response_id": "resp_1",
        "conversation_id": "conv_1",
        "approvals": {},
    }
    assert map_response(n8n_agent(), data, {}).cursor == "conv_1"
    as_string = resp(output=[MSG], conversation="conv_2")
    assert map_response(n8n_agent(), as_string, {}).cursor == "conv_2"
    kept = map_response(n8n_agent(), resp(output=[MSG]), {"cursor": "conv_0"})
    assert kept.cursor == "conv_0"
    assert kept.backend_state["cursor"] == "conv_0"


def test_an_error_body_fails_with_its_code_and_message_and_keeps_the_state() -> None:
    error = {
        "type": "invalid_request_error",
        "code": "unsupported_parameter",
        "param": "stream",
        "message": "Unsupported parameter: stream",
    }
    body = json.dumps({"error": error}).encode()
    result = map_error(400, body, {"cursor": "conv_1"})
    assert result.state is TaskState.FAILED
    assert not result.forget_context
    assert result.status_message == (
        "unsupported_parameter: Unsupported parameter: stream"
    )
    assert (result.backend_state, result.cursor) == ({"cursor": "conv_1"}, "conv_1")


def test_a_lost_conversation_tells_the_caller_to_start_over() -> None:
    error = {"code": "conversation_not_found", "message": "Conversation not found"}
    body = json.dumps({"error": error}).encode()
    result = map_error(404, body, {"cursor": "conv_gone"})
    assert result.state is TaskState.FAILED
    assert result.forget_context
    assert (result.backend_state, result.cursor) == ({}, None)
    assert "start a new conversation" in result.status_message


def test_a_non_json_error_names_the_status() -> None:
    result = map_error(502, b"<html>Bad Gateway</html>", {})
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent answered HTTP 502",
    )
