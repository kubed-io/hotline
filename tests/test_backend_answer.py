"""Answering an agent's approval requests: one or more inputs per answer (BCK-10 to
BCK-12)."""

from __future__ import annotations

import pytest

from kubed.hotline.backends import TurnResult, UnknownInputError
from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend
from kubed.hotline.domain import PendingInput, TaskState
from tests.mock_backends import (
    FakeTask,
    N8nMock,
    OpenAIMock,
    client_for,
    n8n_agent,
    openai_agent,
    text,
)

pytestmark = pytest.mark.unit

TOOL = {
    "type": "mcp",
    "server_label": "ops",
    "server_url": "https://ops.example.com/mcp",
    "require_approval": "always",
}


def waiting(result: TurnResult) -> FakeTask:
    """The task as the hub would store it after ``result``."""
    return FakeTask(
        backend_state=result.backend_state, pending_inputs=result.pending_inputs
    )


async def test_n8n_answers_go_to_approvals_url_never_the_item_url() -> None:
    mock, agent = N8nMock(), n8n_agent()
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        asked = await backend.send(agent, FakeTask(), "send an email")
        await backend.answer(agent, waiting(asked), {"call-1": True}, None)
    sent = mock.requests[-1]
    assert (sent.host, sent.path) == (
        "n8n.example.com",
        "/agent-webhook/assistant/approvals/run-1/call-1",
    )
    assert sent.json == {"approved": True}
    assert sent.headers["authorization"] == "Bearer n8n-token"
    assert all(r.host != "n8n-public.example.com" for r in mock.requests)


async def test_one_of_two_answered_stays_input_required_until_the_last() -> None:
    mock, agent = N8nMock(), n8n_agent()
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        asked = await backend.send(agent, FakeTask(), "send an email")
        one = await backend.answer(agent, waiting(asked), {"call-1": True}, None)
        last = await backend.answer(agent, waiting(one), {"call-2": False}, "not today")
    assert one.state is TaskState.INPUT_REQUIRED
    assert text(one) == "call-1 approved"
    assert [p.input_id for p in one.pending_inputs] == ["call-2"]
    assert set(one.backend_state["approvals"]) == {"call-2"}
    assert last.state is TaskState.COMPLETED
    assert text(last) == "call-2 rejected: not today"
    assert last.pending_inputs == []
    assert mock.requests[-1].json == {"approved": False, "reason": "not today"}


async def test_n8n_answers_are_one_post_each_in_order() -> None:
    """BCK-11: one POST per answer, in ``answers`` order, each threading the
    previous result's state."""
    mock, agent = N8nMock(), n8n_agent()
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        asked = await backend.send(agent, FakeTask(), "send an email")
        done = await backend.answer(
            agent, waiting(asked), {"call-2": False, "call-1": True}, "not that one"
        )
    sent = [r for r in mock.requests if "/approvals/" in r.path]
    assert [(r.path.rsplit("/", 1)[1], r.json) for r in sent] == [
        ("call-2", {"approved": False, "reason": "not that one"}),
        ("call-1", {"approved": True}),
    ]
    assert done.state is TaskState.COMPLETED
    assert done.pending_inputs == []
    assert done.backend_state["cursor"] == asked.backend_state["cursor"]


async def test_an_n8n_answer_that_fails_stops_the_rest() -> None:
    mock, agent = N8nMock(), n8n_agent()
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        stale = waiting(await backend.send(agent, FakeTask(), "send an email"))
        await backend.answer(agent, stale, {"call-1": True}, None)
        again = await backend.answer(
            agent, stale, {"call-1": True, "call-2": True}, None
        )
    sent = [r.path.rsplit("/", 1)[1] for r in mock.requests if "/approvals/" in r.path]
    assert sent == ["call-1", "call-1"], "call-2 is never sent"
    assert again.state is TaskState.FAILED
    assert again.status_message.startswith("approval_not_found: ")


async def test_a_reason_goes_only_with_a_rejection() -> None:
    mock, agent = N8nMock(), n8n_agent()
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        asked = await backend.send(agent, FakeTask(), "send an email")
        await backend.answer(agent, waiting(asked), {"call-1": True}, "looks fine")
    assert mock.requests[-1].json == {"approved": True}


async def test_openai_answers_resend_tools_and_continue_the_response() -> None:
    mock, agent = OpenAIMock(), openai_agent(model="gpt-5", body={"tools": [TOOL]})
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        asked = await backend.send(agent, FakeTask(), "deploy")
        done = await backend.answer(agent, waiting(asked), {"mcpr_1": True}, None)
    assert asked.state is TaskState.INPUT_REQUIRED
    sent = mock.requests[-1].json
    assert sent["previous_response_id"] == asked.backend_state["response_id"]
    assert (sent["tools"], sent["model"]) == ([TOOL], "gpt-5")
    assert sent["metadata"]["hotline_task_id"] == "tsk_1", "an answer carries it too"
    assert sent["input"] == [
        {
            "type": "mcp_approval_response",
            "approval_request_id": "mcpr_1",
            "approve": True,
        }
    ], "no reason key when none was given"
    assert done.state is TaskState.COMPLETED
    assert text(done) == "deployed"
    assert done.artifacts[0].name == "mcp_call"
    assert agent.body == {"tools": [TOOL]}, "the resolved config is never changed"


async def test_openai_answers_are_one_request_with_an_item_each_in_order() -> None:
    """BCK-10: one request carries one ``mcp_approval_response`` per answer, in
    ``answers`` order."""
    mock, agent = OpenAIMock(), openai_agent(model="gpt-5", body={"tools": [TOOL]})
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        asked = await backend.send(agent, FakeTask(), "deploy twice")
        ids = [p.input_id for p in asked.pending_inputs]
        done = await backend.answer(
            agent, waiting(asked), {ids[1]: False, ids[0]: True}, "half"
        )
    assert len(ids) == 2
    assert len(mock.requests) == 2
    assert mock.requests[-1].json["input"] == [
        {
            "type": "mcp_approval_response",
            "approval_request_id": ids[1],
            "approve": False,
            "reason": "half",
        },
        {
            "type": "mcp_approval_response",
            "approval_request_id": ids[0],
            "approve": True,
            "reason": "half",
        },
    ]
    assert done.state is TaskState.COMPLETED


async def test_an_openai_rejection_carries_the_reason_on_the_response_item() -> None:
    mock, agent = OpenAIMock(), openai_agent(model="gpt-5", body={"tools": [TOOL]})
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        asked = await backend.send(agent, FakeTask(), "deploy")
        done = await backend.answer(
            agent, waiting(asked), {"mcpr_1": False}, "too risky"
        )
    assert mock.requests[-1].json["input"] == [
        {
            "type": "mcp_approval_response",
            "approval_request_id": "mcpr_1",
            "approve": False,
            "reason": "too risky",
        }
    ], "BCK-10: reason is the item's own field, not a second item"
    assert text(done) == "not deployed: too risky"


async def test_an_openai_answer_under_conversation_never_sends_both_cursors() -> None:
    mock = OpenAIMock()
    agent = openai_agent(
        model="gpt-5",
        body={"tools": [TOOL]},
        continuity="conversation",
        conversations_url="http://openai.example.com/v1/conversations",
    )
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        asked = await backend.send(agent, FakeTask(), "deploy")
        done = await backend.answer(agent, waiting(asked), {"mcpr_1": True}, None)
    sent = mock.requests[-1].json
    assert sent["conversation"] == "conv_1"
    assert "previous_response_id" not in sent
    assert done.state is TaskState.COMPLETED


async def test_an_input_that_is_not_pending_raises_without_calling_the_agent() -> None:
    mock, agent = N8nMock(), n8n_agent()
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        asked = await backend.send(agent, FakeTask(), "send an email")
        with pytest.raises(UnknownInputError):
            await backend.answer(agent, waiting(asked), {"call-9": True}, None)
    assert len(mock.requests) == 1


@pytest.mark.parametrize(
    "answers",
    [{"call-1": True, "call-9": True}, {"call-9": True, "call-1": True}, {}],
    ids=["last", "first", "none"],
)
async def test_an_unknown_id_among_answers_raises_before_any_request(
    answers: dict[str, bool],
) -> None:
    mock, agent = N8nMock(), n8n_agent()
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        asked = await backend.send(agent, FakeTask(), "send an email")
        with pytest.raises(UnknownInputError):
            await backend.answer(agent, waiting(asked), answers, None)
    assert len(mock.requests) == 1


async def test_answering_an_answered_approval_again_fails() -> None:
    mock, agent = N8nMock(), n8n_agent()
    async with client_for(mock.app) as client:
        backend = OpenAIResponsesBackend(client)
        stale = waiting(await backend.send(agent, FakeTask(), "send an email"))
        await backend.answer(agent, stale, {"call-1": True}, None)
        again = await backend.answer(agent, stale, {"call-1": True}, None)
    assert again.state is TaskState.FAILED
    assert again.status_message.startswith("approval_not_found: ")


@pytest.mark.parametrize(
    ("continuity", "kept"),
    [("previous_response_id", "cursor"), ("conversation", "response_id")],
)
async def test_an_openai_answer_without_its_cursor_fails_without_a_request(
    continuity: str, kept: str
) -> None:
    mock = OpenAIMock()
    agent = openai_agent(model="gpt-5", body={"tools": [TOOL]}, continuity=continuity)
    pending = PendingInput(
        input_id="mcpr_1", kind="approval", prompt="deploy?", options=["approve"]
    )
    task = FakeTask(
        backend_state={
            kept: "x",
            "approvals": {"mcpr_1": {"kind": "openai", "path": None}},
        },
        pending_inputs=[pending],
    )
    async with client_for(mock.app) as client:
        result = await OpenAIResponsesBackend(client).answer(
            agent, task, {"mcpr_1": True}, None
        )
    assert result.state is TaskState.FAILED
    assert result.status_message == (
        f"the task has no {continuity} to answer the approval with"
    )
    assert mock.requests == []
