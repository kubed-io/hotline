"""A task record as A2A 1.0's ``Task``: states, roles, parts and ids (A2A-12)."""

from __future__ import annotations

from typing import Any

import pytest

from kubed.hotline.a2a import mapping, wire
from kubed.hotline.domain import (
    A2A_STATE,
    DEFAULT_TENANT,
    AgentCard,
    Artifact,
    DataPart,
    Message,
    TaskRecord,
    TaskState,
    TextPart,
)
from tests.fakes import pending

pytestmark = pytest.mark.unit

CREATED = "2026-12-06T10:00:00Z"
UPDATED = "2026-12-06T10:00:05Z"
IDS = {"contextId": "ctx_1", "taskId": "tsk_1"}


def record_of(**fields: Any) -> TaskRecord:
    return TaskRecord(
        **{
            "tenant": DEFAULT_TENANT,
            "task_id": "tsk_1",
            "context_id": "ctx_1",
            "agent": "default/assistant",
            "caller": "a2a",
            "state": TaskState.COMPLETED,
            "version": 3,
            "created_at": CREATED,
            "updated_at": UPDATED,
            **fields,
        }
    )


def dumped(model: wire.Wire) -> dict[str, Any]:
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)


COMPLETED = record_of(
    status_message="done",
    messages=[
        Message(
            message_id="msg_1",
            role="user",
            parts=[TextPart(text="hi")],
            created_at=CREATED,
        ),
        Message(
            message_id="msg_2",
            role="agent",
            parts=[TextPart(text="hello"), DataPart(data={"n": 1})],
            created_at=UPDATED,
        ),
    ],
    artifacts=[
        Artifact(
            artifact_id="art_1",
            name="file_search_call",
            parts=[DataPart(data={"q": "x"}, mime_type="application/json")],
            metadata={"type": "file_search_call"},
        )
    ],
)
USER = {
    "messageId": "msg_1",
    "role": "ROLE_USER",
    "parts": [{"text": "hi"}],
    **IDS,
}
AGENT = {
    "messageId": "msg_2",
    "role": "ROLE_AGENT",
    "parts": [{"text": "hello"}, {"data": {"n": 1}, "mediaType": "application/json"}],
    **IDS,
}
ARTIFACT = {
    "artifactId": "art_1",
    "name": "file_search_call",
    "parts": [{"data": {"q": "x"}, "mediaType": "application/json"}],
    "metadata": {"type": "file_search_call"},
}


def test_task_of() -> None:
    assert dumped(mapping.task_of(COMPLETED)) == {
        "id": "tsk_1",
        "contextId": "ctx_1",
        # A completed task's status is the agent's message, as the history's.
        "status": {
            "state": "TASK_STATE_COMPLETED",
            "message": AGENT,
            "timestamp": UPDATED,
        },
        "artifacts": [ARTIFACT],
        "history": [USER, AGENT],
    }

    assert dumped(mapping.task_of(COMPLETED, history_length=1))["history"] == [AGENT]
    assert "history" not in dumped(mapping.task_of(COMPLETED, history_length=0))
    assert "artifacts" not in dumped(mapping.task_of(COMPLETED, artifacts=False))
    assert "artifacts" not in dumped(mapping.task_of(record_of()))


@pytest.mark.parametrize("state", list(TaskState))
def test_every_state_is_a2a_s(state: TaskState) -> None:
    task = mapping.task_of(record_of(state=state))
    assert task.status.state == A2A_STATE[state]
    assert mapping.state_of(task.status.state) == state


def test_status_of_input_required() -> None:
    inputs = pending("in_1", "in_2")
    inputs[1] = inputs[1].model_copy(update={"kind": "question", "options": ["a"]})
    record = record_of(
        state=TaskState.INPUT_REQUIRED, status_message="ignored", pending_inputs=inputs
    )
    assert dumped(mapping.status_of(record)) == {
        "messageId": "status-tsk_1-3",
        "role": "ROLE_AGENT",
        "parts": [
            {
                "text": "Waiting for input: send a message with this taskId and a "
                "data part {inputs: {<inputId>: <value>}}; a reply without one "
                "accepts them all."
            },
            {
                "data": {
                    "inputId": "in_1",
                    "kind": "approval",
                    "prompt": "May I?",
                    "options": [],
                    "required": True,
                    "valueSchema": {"type": "boolean", "title": "May I?"},
                },
                "mediaType": "application/json",
            },
            {
                "data": {
                    "inputId": "in_2",
                    "kind": "question",
                    "prompt": "May I?",
                    "options": ["a"],
                    "required": True,
                    "valueSchema": {"type": "string", "enum": ["a"], "title": "May I?"},
                },
                "mediaType": "application/json",
            },
        ],
        **IDS,
    }


def test_status_of_is_none_without_a_message() -> None:
    assert mapping.status_of(record_of(state=TaskState.WORKING)) is None


def test_a_completed_status_is_the_agent_s_message() -> None:
    """A streaming client reads the answer from the final status update, as
    a2a-sdk's own server sends it: the agent's last message, its id kept."""
    assert dumped(mapping.status_of(COMPLETED)) == AGENT
    # Even a history_length that drops the history keeps the message in the status.
    task = dumped(mapping.task_of(COMPLETED, history_length=0))
    assert task["status"]["message"] == AGENT


@pytest.mark.parametrize(
    ("status_message", "parts"),
    [
        pytest.param("done", [{"text": "done"}], id="its-status-message"),
        pytest.param(None, None, id="none"),
    ],
)
def test_a_completed_status_without_the_agent_s_last_word(
    status_message: str | None, parts: list | None
) -> None:
    """A completed record whose last message is the user's has no message to show:
    its ``status_message`` as one text part, or None."""
    record = COMPLETED.model_copy(
        update={"status_message": status_message, "messages": COMPLETED.messages[:1]}
    )
    status = mapping.status_of(record)
    if parts is None:
        assert status is None
    else:
        assert dumped(status) == {
            "messageId": "status-tsk_1-3",
            "role": "ROLE_AGENT",
            "parts": parts,
            **IDS,
        }


@pytest.mark.parametrize("state", [s for s in TaskState if s != TaskState.COMPLETED])
def test_only_completed_shows_the_agent_s_message(state: TaskState) -> None:
    record = COMPLETED.model_copy(
        update={"state": state, "status_message": "note", "pending_inputs": []}
    )
    status = dumped(mapping.status_of(record))
    assert status["messageId"] != "msg_2"
    if state != TaskState.INPUT_REQUIRED:
        assert status["parts"] == [{"text": "note"}]


@pytest.mark.parametrize("name", ["TASK_STATE_REJECTED", "TASK_STATE_AUTH_REQUIRED"])
def test_states_hotline_never_writes_map_to_none(name: wire.TaskStateName) -> None:
    assert mapping.state_of(name) is None


def directory_card(**fields: Any) -> AgentCard:
    return AgentCard(
        **{
            "namespace": "default",
            "name": "assistant",
            "title": "assistant",
            "description": "A general assistant.",
            "kind": "configured",
            "status": "online",
            "skills": [],
            **fields,
        }
    )


def test_a_card_in_default_declares_no_tenant() -> None:
    card = mapping.card_of(
        directory_card(), base_url="http://x", version="1", tenant=DEFAULT_TENANT
    )
    assert "tenant" not in str(dumped(card))
    assert card.supported_interfaces[0].tenant is None


def test_a_card_in_a_tenant_declares_it_on_every_interface() -> None:
    card = mapping.card_of(
        directory_card(), base_url="http://x", version="1", tenant="work"
    )
    assert [i.tenant for i in card.supported_interfaces] == ["work"]
    [interface] = dumped(card)["supportedInterfaces"]
    assert interface["tenant"] == "work"
    assert interface["url"] == "http://x/agents/default/assistant/a2a"
