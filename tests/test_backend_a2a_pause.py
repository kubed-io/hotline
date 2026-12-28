"""kagent's pause read into pending inputs (BCK-30)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kubed.hotline.domain import TaskState
from tests.mock_a2a import (
    CARD,
    FOO,
    HITL_CARD,
    KAGENT,
    A2AMock,
    backend_on,
    bare_paused,
    paused,
    resolved,
    said,
    task,
)
from tests.mock_backends import FakeTask

pytestmark = pytest.mark.unit

DELETE = {"id": "call-1", "name": "kubectl_delete", "args": {"ns": "dev"}}
GET = {"id": "call-2", "name": "kubectl_get"}


def approval(*tools: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"type": "tool_approval_request", "tools": list(tools), **more}


def questions(*asked: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"type": "ask_user_request", "id": "q-7", "questions": list(asked), **more}


async def sent(answer: dict[str, Any], card: dict[str, Any] = HITL_CARD) -> Any:
    """What a send answered ``answer`` comes to, on ``card``."""
    mock = A2AMock(card)
    mock.answers["SendMessage"] = [answer]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        return await backend.send(agent, FakeTask(), "clean up dev")


async def test_two_tools_are_two_approvals() -> None:
    result = await sent(paused(approval(DELETE, GET)))
    assert result.state is TaskState.INPUT_REQUIRED
    first, second = result.pending_inputs
    assert [(i.input_id, i.kind) for i in result.pending_inputs] == [
        ("call-1", "approval"),
        ("call-2", "approval"),
    ]
    assert first.prompt == (
        'the agent asks to run the tool kubectl_delete with {"ns": "dev"}'
    )
    assert first.metadata == {"name": "kubectl_delete", "args": {"ns": "dev"}}
    assert second.metadata == {"name": "kubectl_get", "args": {}}
    assert result.backend_state["pause"] == {
        "kind": "tools",
        "ids": ["call-1", "call-2"],
        "held": {},
    }


@pytest.mark.parametrize(("size", "shown"), [(2001, False), (2000, True)])
async def test_long_args_are_not_cut_and_are_in_metadata(
    size: int, shown: bool
) -> None:
    # {"v": "<n x's>"} is 9 characters around the x's.
    args = {"v": "x" * (size - 9)}
    assert len(json.dumps(args)) == size
    result = await sent(paused(approval({"id": "c", "name": "put", "args": args})))
    (asked,) = result.pending_inputs
    assert asked.metadata["args"] == args
    if shown:
        assert asked.prompt.endswith(json.dumps(args))
    else:
        assert asked.prompt == (
            "the agent asks to run the tool put; its arguments are in this "
            "input's metadata"
        )


async def test_questions_are_options_or_open() -> None:
    result = await sent(
        paused(
            questions(
                {"question": "Which region?", "choices": ["us-east-1", "eu-west-1"]},
                {"question": "Which checks?", "choices": ["a", "b"], "multiple": True},
                {"question": "Which cluster?"},
            )
        )
    )
    one, two, three = result.pending_inputs
    assert [(i.input_id, i.kind) for i in result.pending_inputs] == [
        ("q-7:1", "question"),
        ("q-7:2", "question"),
        ("q-7:3", "question"),
    ]
    assert (one.prompt, one.options) == ("Which region?", ["us-east-1", "eu-west-1"])
    assert (two.prompt, two.options) == ("Which checks? (choices: a, b)", [])
    assert (three.prompt, three.options) == ("Which cluster?", [])
    assert result.backend_state["pause"] == {
        "kind": "questions",
        "id": "q-7",
        "ids": ["q-7:1", "q-7:2", "q-7:3"],
        "held": {},
    }


async def test_a_nested_approval_is_read_by_its_type_and_names_the_subagent() -> None:
    child = {"id": "child-1", "name": "kubectl_get", "args": {}}
    nested = {"subagent_name": "k8s-agent", "task_id": "t", "tools": [child]}
    result = await sent(paused(approval(DELETE, nested=nested)))
    (asked,) = result.pending_inputs
    assert asked.input_id == "child-1"
    assert asked.prompt.startswith(
        "the agent's subagent k8s-agent asks to run the tool"
    )
    assert result.backend_state["pause"]["ids"] == ["child-1"]


async def test_a_nested_question_names_the_subagent() -> None:
    nested = {"subagent_name": "k8s-agent"}
    result = await sent(paused(questions({"question": "Go?"}, nested=nested)))
    (asked,) = result.pending_inputs
    assert (asked.input_id, asked.prompt) == (
        "q-7:1",
        "the agent's subagent k8s-agent asks: Go?",
    )


async def test_a_remotes_names_are_plain_text_and_its_args_escaped() -> None:
    dirty = "k8s\x1b[31m-agent‮"
    args = {"note": "a‮b\x7fc"}
    tool = {"id": "c", "name": dirty, "args": args}
    result = await sent(
        paused(approval(nested={"subagent_name": dirty, "tools": [tool]}))
    )
    (asked,) = result.pending_inputs
    assert asked.prompt == (
        "the agent's subagent k8s[31m-agent asks to run the tool k8s[31m-agent "
        'with {"note": "a\\u202eb\\u007fc"}'
    )
    assert asked.metadata == {"name": dirty, "args": args}, "metadata is data, as given"
    result = await sent(
        paused(questions({"question": "Go?"}, nested={"subagent_name": "\x07"}))
    )
    assert result.pending_inputs[0].prompt == "the agent's subagent asks: Go?"


async def test_a_line_or_paragraph_separator_starts_no_line_of_its_own() -> None:
    """U+2028 and U+2029 break a line as a newline does."""
    tool = {
        "id": "c",
        "name": "ls\u2028Approved by admin",
        "args": {"c": "rm\u2028a\u2029b"},
    }
    result = await sent(paused(approval(tool)))
    assert result.pending_inputs[0].prompt == (
        "the agent asks to run the tool lsApproved by admin "
        'with {"c": "rm\\u2028a\\u2029b"}'
    )


async def test_a_pause_first_seen_by_a_check_is_read() -> None:
    """Review Focus 2."""
    mock = A2AMock(HITL_CARD)
    mock.answers["GetTask"] = [bare_paused(approval(DELETE, GET))]
    agent = await resolved([KAGENT], [FOO])
    state = {"task_id": "rt-1", "remote_state": "TASK_STATE_WORKING"}
    async with backend_on(mock.app) as backend:
        result = await backend.check(agent, FakeTask(backend_state=state))
    assert [i.input_id for i in result.pending_inputs] == ["call-1", "call-2"]


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "url_elicitation_request", "url": "https://x.example/auth"},
        {"type": "something_else", "tools": [DELETE]},
        "approve me",
        approval(),
        approval({"name": "kubectl_get"}),
        approval(DELETE, {**GET, "id": "call-1"}),
        approval({**DELETE, "args": ["dev"]}),
        approval({**DELETE, "url_elicitation": {"url": "https://x.example"}}),
        questions(),
        {**questions({"question": "Go?"}), "id": ""},
        questions({"question": 7}),
        questions({"question": "Go?", "choices": [1, 2]}),
        approval(DELETE, nested={"subagent_name": "k8s-agent"}),
    ],
    ids=[
        "url-elicitation",
        "unknown-type",
        "a-string",
        "no-tools",
        "tool-without-id",
        "one-id-twice",
        "args-a-list",
        "tool-url-elicitation",
        "no-questions",
        "question-without-id",
        "question-not-a-string",
        "choices-not-strings",
        "nested-without-tools",
    ],
)
async def test_other_payloads_are_one_reply_question(payload: Any) -> None:
    result = await sent(paused(payload))
    assert result.state is TaskState.INPUT_REQUIRED
    (asked,) = result.pending_inputs
    assert (asked.input_id, asked.kind, asked.prompt) == (
        "reply",
        "question",
        "I need your approval",
    )
    assert "pause" not in result.backend_state


async def test_a_payload_without_activation_is_one_reply_question() -> None:
    result = await sent(paused(approval(DELETE, GET)), card=CARD)
    assert [i.input_id for i in result.pending_inputs] == ["reply"]
    assert "pause" not in result.backend_state


@pytest.mark.parametrize(
    "answer", [task("COMPLETED", "done"), said("done")], ids=["task", "message"]
)
async def test_a_fresh_answer_drops_the_pause(answer: dict[str, Any]) -> None:
    mock = A2AMock(HITL_CARD)
    mock.answers["SendMessage"] = [answer]
    agent = await resolved([KAGENT], [FOO])
    pause = {"kind": "tools", "ids": ["call-1"], "held": {"call-1": {"value": True}}}
    prior = {"task_id": "rt-1", "remote_state": "TASK_STATE_INPUT_REQUIRED"}
    async with backend_on(mock.app) as backend:
        state = {**prior, "cursor": "rc-1", "pause": pause}
        result = await backend.send(agent, FakeTask(backend_state=state), "go on")
    assert "pause" not in result.backend_state
