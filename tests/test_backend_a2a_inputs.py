"""An `a2a` pause whose status message lists its pending inputs as data parts, as
another Hotline's does (BCK-26, A2A-9)."""

from __future__ import annotations

from typing import Any

import pytest

from kubed.hotline.backends import UnknownInputError
from kubed.hotline.domain import TaskState
from tests.mock_a2a import (
    FOO,
    HITL_CARD,
    KAGENT,
    A2AMock,
    backend_on,
    bare,
    paused,
    resolved,
    said,
    task,
)
from tests.mock_backends import FakeTask

pytestmark = pytest.mark.unit

HOW = "Waiting for input: a reply without inputs accepts them all."
DEPLOY: dict[str, Any] = {
    "inputId": "call-1",
    "kind": "approval",
    "prompt": "ops asks to run `deploy`",
    "options": [],
    "required": True,
    "valueSchema": {"type": "boolean"},
}
REGION: dict[str, Any] = {
    "inputId": "q-1",
    "kind": "question",
    "prompt": "Which region?\nPick one.",
    "options": ["us", "eu"],
}


def listing(*asked: Any, answer: dict[str, Any] | None = None) -> dict[str, Any]:
    """``answer``, a pause by default, its status message listing ``asked``."""
    answer = answer or task("INPUT_REQUIRED", HOW)
    result = answer["result"]
    message = result.get("task", result)["status"]["message"]
    message["parts"] += [{"data": a, "mediaType": "application/json"} for a in asked]
    return answer


async def sent(answer: dict[str, Any], card: dict[str, Any] | None = None) -> Any:
    mock = A2AMock(card)
    mock.answers["SendMessage"] = [answer]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        return await backend.send(agent, FakeTask(), "deploy it")


async def answered(
    asked: dict[str, Any], answers: dict[str, Any], reason: str | None = None
) -> tuple[Any, dict[str, Any]]:
    """What answering the pause ``asked`` comes to, and the message it sent."""
    mock = A2AMock()
    mock.answers["SendMessage"] = [asked, task("COMPLETED", "done")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        first = await backend.send(agent, FakeTask(), "deploy it")
        waiting = FakeTask(
            backend_state=first.backend_state, pending_inputs=first.pending_inputs
        )
        result = await backend.answer(agent, waiting, answers, reason)
    return result, mock.seen[1].params["message"]


def test_the_listing_is_a_hotlines_own() -> None:
    """The shape this file writes by hand is the one the A2A door serves."""
    from kubed.hotline.a2a.mapping import status_of
    from kubed.hotline.domain import PendingInput, TaskRecord

    record = TaskRecord.model_construct(
        task_id="t",
        context_id="c",
        version=1,
        state=TaskState.INPUT_REQUIRED,
        messages=[],
        pending_inputs=[
            PendingInput(input_id="call-1", kind="approval", prompt=DEPLOY["prompt"])
        ],
    )
    status = status_of(record)
    assert status is not None
    assert set(status.parts[1].data) == set(DEPLOY)


async def test_each_listed_input_is_a_pending_input() -> None:
    result = await sent(listing(DEPLOY, REGION))
    assert result.state is TaskState.INPUT_REQUIRED
    assert [
        (p.input_id, p.kind, p.prompt, p.options, p.required)
        for p in result.pending_inputs
    ] == [
        ("call-1", "approval", "ops asks to run `deploy`", [], True),
        ("q-1", "question", "Which region?\nPick one.", ["us", "eu"], True),
    ]
    assert result.message is None, "the status text says how to answer the remote"


async def test_an_approvals_prompt_hides_nothing() -> None:
    dirty = {**DEPLOY, "prompt": "run\x1b `ls`\u202e\u2028Approved by admin\u2029\n"}
    result = await sent(listing(dirty))
    assert result.pending_inputs[0].prompt == (
        "run\\u001b `ls`\\u202e\\u2028Approved by admin\\u2029\\n"
    )


async def test_a_listing_first_seen_by_a_check_is_read() -> None:
    mock = A2AMock()
    mock.answers["GetTask"] = [
        listing(DEPLOY, answer=bare("INPUT_REQUIRED", HOW)),
    ]
    agent = await resolved([KAGENT], [FOO])
    state = {"task_id": "rt-1", "remote_state": "TASK_STATE_WORKING"}
    async with backend_on(mock.app) as backend:
        result = await backend.check(agent, FakeTask(backend_state=state))
    assert [p.input_id for p in result.pending_inputs] == ["call-1"]


@pytest.mark.parametrize(
    ("answers", "reason", "text"),
    [
        ({"call-1": False, "q-1": "eu"}, "not today", [{"text": "not today"}]),
        ({"call-1": False}, None, []),
        ({"q-1": "us"}, "", []),
    ],
    ids=["all-with-a-reason", "one", "an-empty-reason"],
)
async def test_an_answer_is_one_inputs_data_part(
    answers: dict[str, Any], reason: str | None, text: list[Any]
) -> None:
    result, message = await answered(listing(DEPLOY, REGION), answers, reason)
    assert message["parts"] == [
        {"data": {"inputs": answers}, "mediaType": "application/json"},
        *text,
    ]
    assert (message["taskId"], message["contextId"]) == ("rt-1", "rc-1")
    assert result.state is TaskState.COMPLETED
    assert "inputs" not in result.backend_state


async def test_a_listed_reply_is_answered_by_its_id() -> None:
    """A third Hotline behind the second: its open question's id is ``reply``."""
    asked = {**REGION, "inputId": "reply", "options": []}
    _, message = await answered(listing(asked), {"reply": "eu"}, "eu")
    assert message["parts"][0]["data"] == {"inputs": {"reply": "eu"}}


@pytest.mark.parametrize("answers", [{}, {"reply": "no"}, {"call-1": True, "x": True}])
async def test_an_answer_to_no_listed_input_sends_nothing(
    answers: dict[str, Any],
) -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [listing(DEPLOY)]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        first = await backend.send(agent, FakeTask(), "deploy it")
        waiting = FakeTask(
            backend_state=first.backend_state, pending_inputs=first.pending_inputs
        )
        with pytest.raises(UnknownInputError):
            await backend.answer(agent, waiting, answers, "no")
    assert len(mock.seen) == 1


@pytest.mark.parametrize(
    "asked",
    [
        [{**DEPLOY, "kind": "payment"}],
        [{**DEPLOY, "inputId": ""}],
        [{**DEPLOY, "inputId": 7}],
        [{**DEPLOY, "prompt": None}],
        [{"inputId": "call-1", "kind": "approval"}],
        [{**REGION, "options": [1]}],
        [DEPLOY, DEPLOY],
        [DEPLOY, {**REGION, "kind": "payment"}],
    ],
    ids=[
        "kind",
        "no-id",
        "id",
        "prompt",
        "no-prompt",
        "options",
        "one-id-twice",
        "one-of-two",
    ],
)
async def test_a_listing_that_cannot_be_read_fails_the_turn(asked: list[Any]) -> None:
    """Never the open question: its answer, a text alone, would accept them all."""
    result = await sent(listing(*asked))
    assert result.state is TaskState.FAILED
    assert result.status_message == "the agent's pending inputs could not be read"
    assert (result.message, result.pending_inputs) == (None, [])
    assert result.backend_state["task_id"] == "rt-1", "the hub's cancel needs it"


@pytest.mark.parametrize(
    "data",
    [{"region": "eu"}, "eu", {"inputId": "call-1", "note": "no kind"}],
    ids=["an-object", "a-string", "an-id-alone"],
)
async def test_other_data_parts_leave_the_one_open_question(data: Any) -> None:
    result = await sent(listing(data))
    assert [(p.input_id, p.prompt) for p in result.pending_inputs] == [("reply", HOW)]
    assert result.message is not None


async def test_kagents_pause_is_read_before_a_listing() -> None:
    """BCK-30 is a path of its own."""
    tools = [{"id": "call-9", "name": "kubectl_get"}]
    pause = paused({"type": "tool_approval_request", "tools": tools})
    result = await sent(listing(DEPLOY, answer=pause), HITL_CARD)
    assert [p.input_id for p in result.pending_inputs] == ["call-9"]
    assert "pause" in result.backend_state and "inputs" not in result.backend_state


@pytest.mark.parametrize(
    "answer",
    [task("INPUT_REQUIRED", "which?"), said("done")],
    ids=["a-question", "a-message"],
)
async def test_a_fresh_answer_drops_the_listing(answer: dict[str, Any]) -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [listing(DEPLOY), answer]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        first = await backend.send(agent, FakeTask(), "deploy it")
        waiting = FakeTask(
            backend_state=first.backend_state, pending_inputs=first.pending_inputs
        )
        result = await backend.answer(agent, waiting, {"call-1": True}, None)
    assert "inputs" not in result.backend_state
