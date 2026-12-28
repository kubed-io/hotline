"""An `a2a` answer to the remote's question (BCK-26), and who a request says sends
(BCK-38)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kubed.hotline.backends import UnknownInputError
from kubed.hotline.domain import PendingInput, TaskState
from tests.mock_a2a import (
    FOO,
    HITL_CARD,
    HITL_URI,
    KAGENT,
    A2AMock,
    backend_on,
    paused,
    resolved,
    task,
)
from tests.mock_backends import FakeTask, text

pytestmark = pytest.mark.unit

ASKED = PendingInput(input_id="reply", kind="question", prompt="which namespace?")


def waiting(caller: str = "default/alice@sub.claude") -> FakeTask:
    """A task whose remote task rt-1 asks a question."""
    state = {
        "cursor": "rc-1",
        "task_id": "rt-1",
        "remote_state": "TASK_STATE_INPUT_REQUIRED",
    }
    return FakeTask(
        task_id="tsk_hotline_9",
        context_id="ctx_hotline_9",
        caller=caller,
        tenant="work",
        backend_state=state,
        pending_inputs=[ASKED],
    )


async def test_an_answer_is_a_send_message_on_the_task() -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("COMPLETED", "checked kube-system")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.answer(agent, waiting(), {"reply": "yes, go on"}, None)
    (seen,) = mock.seen
    message = seen.params["message"]
    assert seen.method == "SendMessage"
    assert (message["parts"], message["taskId"], message["contextId"]) == (
        [{"text": "yes, go on"}],
        "rt-1",
        "rc-1",
    )
    assert seen.params["configuration"] == {"returnImmediately": True}
    assert (result.state, text(result)) == (TaskState.COMPLETED, "checked kube-system")


async def test_an_answer_to_an_unknown_input_is_refused() -> None:
    mock = A2AMock()
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        with pytest.raises(UnknownInputError):
            await backend.answer(agent, waiting(), {"call-1": True}, None)
    assert (mock.card_reads, mock.seen) == (0, []), "refused before any request"


async def test_with_the_sender_off_nothing_names_who_sends() -> None:
    """BCK-38: no user, subject, identity or inbox, and none of Hotline's ids."""
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("INPUT_REQUIRED", "which?"), task("COMPLETED")]
    agent = await resolved([KAGENT], [FOO])
    pending = waiting()
    async with backend_on(mock.app) as backend:
        await backend.send(agent, pending, "check the pods")
        await backend.answer(agent, pending, {"reply": "kube-system"}, None)
    for seen in mock.seen:
        assert "metadata" not in seen.params
        said = json.dumps([seen.params, seen.headers])
        for told in (
            "alice",
            "sub",
            "claude",
            "work",
            "tsk_hotline_9",
            "ctx_hotline_9",
        ):
            assert told not in said


async def test_with_the_sender_on_metadata_names_the_plain_caller() -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("INPUT_REQUIRED", "which?"), task("COMPLETED")]
    agent = await resolved([KAGENT], [{**FOO, "sender": True}])
    pending = waiting()
    async with backend_on(mock.app) as backend:
        await backend.send(agent, pending, "check the pods")
        await backend.answer(agent, pending, {"reply": "kube-system"}, None)
    assert [s.params["metadata"] for s in mock.seen] == [
        {"hotline_sender": "default/alice"},
        {"hotline_sender": "default/alice"},
    ]


# kagent's pauses (BCK-30).
TOOLS = {
    "type": "tool_approval_request",
    "tools": [
        {"id": "call-1", "name": "kubectl_delete", "args": {"ns": "dev"}},
        {"id": "call-2", "name": "kubectl_get"},
    ],
}
QUESTIONS = {
    "type": "ask_user_request",
    "id": "q-7",
    "questions": [
        {"question": "Which region?", "choices": ["us-east-1", "eu-west-1"]},
        {"question": "Which checks?", "choices": ["a", "b"], "multiple": True},
        {"question": "Which cluster?"},
    ],
}


async def paused_on(backend: Any, agent: Any, mock: A2AMock, payload: Any) -> FakeTask:
    """The task a send answered with kagent's pause leaves; the send is forgotten."""
    mock.answers["SendMessage"] = [paused(payload)]
    sent = await backend.send(agent, FakeTask(), "clean up dev")
    mock.seen.clear()
    return FakeTask(
        backend_state=sent.backend_state, pending_inputs=sent.pending_inputs
    )


def response(seen: Any) -> Any:
    return seen.params["message"]["metadata"][HITL_URI]


async def test_two_tools_two_answers() -> None:
    mock = A2AMock(HITL_CARD)
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        pending = await paused_on(backend, agent, mock, TOOLS)
        half = await backend.answer(agent, pending, {"call-1": False}, "out of scope")
        assert mock.seen == [], "a partial answer sends nothing"
        assert (half.state, half.message, half.artifacts, half.status_message) == (
            TaskState.INPUT_REQUIRED,
            None,
            [],
            None,
        )
        assert [p.input_id for p in half.pending_inputs] == ["call-2"]
        assert half.cursor == "rc-1"
        assert half.backend_state["pause"]["held"] == {
            "call-1": {"value": False, "reason": "out of scope"}
        }
        mock.answers["SendMessage"] = [task("COMPLETED", "done")]
        rest = FakeTask(
            backend_state=half.backend_state, pending_inputs=half.pending_inputs
        )
        done = await backend.answer(agent, rest, {"call-2": True}, None)
    (seen,) = mock.seen
    assert response(seen) == {
        "type": "tool_approval_response",
        "approvals": [
            {"id": "call-1", "approved": False, "rejection_reason": "out of scope"},
            {"id": "call-2", "approved": True},
        ],
    }
    assert (done.state, text(done)) == (TaskState.COMPLETED, "done")
    assert "pause" not in done.backend_state


async def test_the_response_has_kagents_shape() -> None:
    mock = A2AMock(HITL_CARD)
    agent = await resolved([KAGENT], [{**FOO, "sender": True}])
    async with backend_on(mock.app) as backend:
        pending = await paused_on(backend, agent, mock, TOOLS)
        mock.answers["SendMessage"] = [task("COMPLETED")]
        await backend.answer(agent, pending, {"call-1": True, "call-2": True}, None)
    (seen,) = mock.seen
    message = seen.params["message"]
    assert message["extensions"] == [HITL_URI]
    assert message["parts"] == [{"text": "Human input supplied"}]
    assert (message["taskId"], message["contextId"]) == ("rt-1", "rc-1")
    assert seen.params["metadata"] == {"hotline_sender": "default/alice"}
    assert seen.headers["a2a-extensions"] == HITL_URI


async def test_an_approval_carries_no_reason() -> None:
    """Review Focus 4: kagent refuses an approval with a rejection_reason."""
    mock = A2AMock(HITL_CARD)
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        pending = await paused_on(backend, agent, mock, TOOLS)
        mock.answers["SendMessage"] = [task("COMPLETED")]
        await backend.answer(agent, pending, {"call-1": True, "call-2": True}, "go")
    assert "rejection_reason" not in json.dumps(mock.seen[0].params)


async def test_questions_are_answered_in_their_order() -> None:
    mock = A2AMock(HITL_CARD)
    agent = await resolved([KAGENT], [FOO])
    answers = {"q-7:3": "prod", "q-7:1": "us-east-1", "q-7:2": "b"}
    async with backend_on(mock.app) as backend:
        pending = await paused_on(backend, agent, mock, QUESTIONS)
        mock.answers["SendMessage"] = [task("COMPLETED")]
        await backend.answer(agent, pending, answers, None)
    assert response(mock.seen[0]) == {
        "type": "ask_user_response",
        "id": "q-7",
        "answers": [
            {"answer": ["us-east-1"]},
            {"answer": ["b"]},
            {"answer": ["prod"]},
        ],
    }


async def test_a_nested_approval_is_answered_by_its_tools_ids() -> None:
    child = {"id": "child-1", "name": "kubectl_get"}
    nested = {**TOOLS, "nested": {"subagent_name": "k8s-agent", "tools": [child]}}
    mock = A2AMock(HITL_CARD)
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        pending = await paused_on(backend, agent, mock, nested)
        mock.answers["SendMessage"] = [task("COMPLETED")]
        await backend.answer(agent, pending, {"child-1": True}, None)
    assert response(mock.seen[0])["approvals"] == [{"id": "child-1", "approved": True}]


async def test_an_input_named_again_is_refused() -> None:
    """Review Focus 5: refused before any request, and nothing held changes."""
    mock = A2AMock(HITL_CARD)
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        pending = await paused_on(backend, agent, mock, TOOLS)
        half = await backend.answer(agent, pending, {"call-1": False}, None)
        rest = FakeTask(
            backend_state=half.backend_state, pending_inputs=half.pending_inputs
        )
        held = json.dumps(rest.backend_state)
        with pytest.raises(UnknownInputError):
            await backend.answer(agent, rest, {"call-1": True}, None)
    assert (mock.seen, json.dumps(rest.backend_state)) == ([], held)


@pytest.mark.parametrize("named", ["nope", "reply"])
async def test_an_unknown_input_is_refused_before_any_request(named: str) -> None:
    mock = A2AMock(HITL_CARD)
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        pending = await paused_on(backend, agent, mock, TOOLS)
        with pytest.raises(UnknownInputError):
            await backend.answer(agent, pending, {named: True}, None)
    assert mock.seen == []
