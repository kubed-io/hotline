"""A Responses API body, and its error, as a turn."""

from __future__ import annotations

import json

import pytest

from kubed.hotline.backends.mapping import approval_path, map_error, map_response
from kubed.hotline.domain import TaskState, TextPart
from tests.mock_backends import n8n_agent, openai_agent, text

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


@pytest.mark.parametrize("status", [{"x": 1}, ["completed"], 7, None])
def test_a_status_that_is_not_text_is_unknown(status) -> None:
    result = map_response(openai_agent(), {**resp(), "status": status}, {})
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's response has no known status",
    )


@pytest.mark.parametrize("kind", [None, "", 5, ["mcp_call"], {"x": 1}])
def test_an_item_whose_type_is_not_text_is_skipped(kind) -> None:
    item = {"id": "it_1", "name": "x"}
    if kind is not None:
        item["type"] = kind
    result = map_response(openai_agent(), resp(output=[item, MSG]), {})
    assert result.state is TaskState.COMPLETED
    assert text(result) == "Hello"
    assert result.artifacts == []
    assert result.pending_inputs == []


@pytest.mark.parametrize("item_id", [None, "", 7, ["a"]])
def test_an_artifact_without_a_text_id_gets_a_fresh_one(item_id) -> None:
    item = {"type": "mcp_call", "name": "deploy"}
    if item_id is not None:
        item["id"] = item_id
    result = map_response(openai_agent(), resp(output=[item]), {})
    assert result.state is TaskState.COMPLETED
    (artifact,) = result.artifacts
    assert artifact.artifact_id.startswith("art_")
    assert artifact.name == "mcp_call"


@pytest.mark.parametrize("output", [5, {"type": "message"}, True])
def test_an_output_that_is_not_a_list_has_no_items(output) -> None:
    result = map_response(openai_agent(), {**resp(), "output": output}, {})
    assert result.state is TaskState.COMPLETED
    assert (result.message, result.artifacts) == (None, [])


@pytest.mark.parametrize("content", [5, True, {"type": "output_text"}])
def test_a_message_whose_content_is_not_a_list_has_no_text(content) -> None:
    item = {**MSG, "content": content}
    result = map_response(openai_agent(), resp(output=[item]), {})
    assert result.state is TaskState.COMPLETED
    assert result.message is None


def test_incomplete_without_a_reason_says_so() -> None:
    for details in ({}, {"reason": None}, {"reason": ""}, {"reason": 3}, "x"):
        result = map_response(
            openai_agent(), resp("incomplete", incomplete_details=details), {}
        )
        assert (result.state, result.status_message) == (
            TaskState.FAILED,
            "the agent's response is incomplete",
        )
    bare = map_response(openai_agent(), resp("incomplete"), {})
    assert bare.status_message == "the agent's response is incomplete"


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


OPENAI_ITEM = {
    "type": "mcp_approval_request",
    "id": "mcpr_1",
    "name": "deploy",
    "arguments": '{"env": "prod"}',
    "server_label": "ops",
}
PUBLIC = "https://n8n-public.example.com/agent-webhook/assistant/approvals"


def n8n_item(i: int, url: str | None = None) -> dict:
    return {
        "type": "approval_request",
        "id": f"call-{i}",
        "name": "send_email",
        "display_name": "Send email",
        "arguments": {"to": "ana@example.com"},
        "supports_session_approval": True,
        "url": url or f"{PUBLIC}/run-7/call-{i}",
    }


def test_each_n8n_approval_is_a_pending_input_and_the_message_is_kept() -> None:
    data = resp(output=[MSG, n8n_item(1), n8n_item(2)], conversation={"id": "conv_1"})
    result = map_response(n8n_agent(), data, {})
    assert result.state is TaskState.INPUT_REQUIRED
    assert text(result) == "Hello"
    assert result.artifacts == []
    first, second = result.pending_inputs
    assert (first.input_id, second.input_id) == ("call-1", "call-2")
    assert (first.kind, first.options, first.required) == ("approval", [], True)
    assert first.value_schema() == {"type": "boolean", "title": first.prompt}
    assert first.prompt == (
        'Assistant asks to run `Send email` with {"to": "ana@example.com"}'
    )
    assert first.metadata == {"tool": "send_email", "session_scope": True}
    assert result.backend_state["approvals"] == {
        "call-1": {"kind": "n8n", "path": "run-7/call-1"},
        "call-2": {"kind": "n8n", "path": "run-7/call-2"},
    }


def test_an_openai_approval_shows_its_json_arguments_as_written() -> None:
    result = map_response(openai_agent(), resp(output=[OPENAI_ITEM]), {})
    (pending,) = result.pending_inputs
    assert pending.prompt == 'Assistant asks to run `deploy` with {"env": "prod"}'
    assert pending.metadata == {"tool": "deploy"}
    assert result.backend_state["approvals"] == {
        "mcpr_1": {"kind": "openai", "path": None}
    }
    bare = resp(output=[{**OPENAI_ITEM, "arguments": ""}])
    (pending,) = map_response(openai_agent(), bare, {}).pending_inputs
    assert pending.prompt == "Assistant asks to run `deploy`"


def test_a_prompt_names_the_agent_by_its_name_without_a_title() -> None:
    untitled = openai_agent(name="ops-bot", title=None)
    (pending,) = map_response(untitled, resp(output=[OPENAI_ITEM]), {}).pending_inputs
    assert pending.prompt.startswith("ops-bot asks to run `deploy`")


def test_approvals_come_before_incomplete() -> None:
    data = resp("incomplete", output=[OPENAI_ITEM], incomplete_details={"reason": "x"})
    assert map_response(openai_agent(), data, {}).state is TaskState.INPUT_REQUIRED


def test_an_n8n_approval_without_approvals_url_fails_naming_the_setting() -> None:
    result = map_response(openai_agent(), resp(output=[n8n_item(1)]), {})
    assert result.state is TaskState.FAILED
    assert "approvals_url" in result.status_message
    assert result.pending_inputs == []
    assert result.backend_state["approvals"] == {}


@pytest.mark.parametrize(
    "url",
    [
        "https://n8n-public.example.com/agent-webhook/assistant/run-7/call-1",
        "https://n8n.example.com/approvals/",
        "https://n8n.example.com/approvals/run-7/../../admin",
        "https://n8n.example.com/approvals/run-7/%2e%2e/admin",
        "https://n8n.example.com/approvals/run-7/call-1\nX-Injected: 1",
        "https://n8n.example.com/approvals/run-7/call-1%0d%0aX-Injected: 1",
        "https://n8n.example.com/approvals/run-7/call-1?sig=%00",
        "https://n8n.example.com/approvals/run-7/call-1\x7f",
        "https://n8n.example.com/approvals/run-7/call-1%7F",
        "https://n8n.example.com/approvals/run-7/call\t1",
    ],
)
def test_an_approval_url_without_a_usable_path_fails(url: str) -> None:
    result = map_response(n8n_agent(), resp(output=[n8n_item(1, url)]), {})
    assert result.state is TaskState.FAILED
    assert "call-1" in result.status_message
    assert result.pending_inputs == []


def test_approval_path() -> None:
    base = "https://x.example.com"
    assert approval_path(f"{base}/agent-webhook/a/approvals/run-7/call-1") == (
        "run-7/call-1"
    )
    assert approval_path(f"{base}/approvals/run/c?sig=1") == "run/c?sig=1"
    assert approval_path(f"{base}/a/run") is None
    assert approval_path(f"{base}/approvals/?sig=1") is None
    assert approval_path(f"{base}/approvals/run/../../x") is None
    assert approval_path(f"{base}/approvals/run/c%0aX: 1") is None
    assert approval_path(f"{base}/approvals/run/c?sig=\x1f") is None
    assert approval_path(f"{base}/approvals/run/c?sig=%7f") is None
    assert approval_path(f"{base}/approvals/run/c%20d") == "run/c%20d"


@pytest.mark.parametrize(
    "agent, item",
    [
        (openai_agent(), {k: v for k, v in OPENAI_ITEM.items() if k != "id"}),
        (n8n_agent(), {k: v for k, v in n8n_item(1).items() if k != "id"}),
        (openai_agent(), {**OPENAI_ITEM, "id": ""}),
        (n8n_agent(), {**n8n_item(1), "id": 7}),
    ],
)
def test_an_approval_without_an_id_fails(agent, item: dict) -> None:
    result = map_response(agent, resp(output=[item]), {})
    assert result.state is TaskState.FAILED
    assert result.status_message == "an approval request has no id"
    assert result.pending_inputs == []
    assert result.backend_state["approvals"] == {}
