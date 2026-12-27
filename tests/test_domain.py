"""The domain's helpers: ids, timestamps and an agent's message."""

from __future__ import annotations

import re
from datetime import datetime

import pytest

from kubed.hotline.a2a.errors import WORDS
from kubed.hotline.domain import (
    AgentCard,
    Given,
    InvalidRequest,
    TaskNotFound,
    TaskRecord,
    TaskState,
    TextPart,
    agent_message,
    new_id,
    utc_now,
)
from kubed.hotline.views import AgentView

pytestmark = pytest.mark.unit

TIMESTAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z"


def test_utc_now_is_iso_8601_ending_in_z() -> None:
    assert re.fullmatch(TIMESTAMP, utc_now())


def test_new_id_is_prefixed_and_unique() -> None:
    first, second = new_id("tsk"), new_id("tsk")
    assert re.fullmatch(r"tsk_[0-9a-f]{32}", first)
    assert first != second


def test_agent_message() -> None:
    message = agent_message("Hello")
    assert message.role == "agent"
    assert message.parts == [TextPart(text="Hello")]
    assert message.message_id.startswith("msg_")
    assert agent_message("x").message_id != agent_message("x").message_id
    assert re.fullmatch(TIMESTAMP, message.created_at)


def test_a_card_has_a_namespace_and_its_view_keeps_it() -> None:
    card = AgentCard(
        name="a",
        title="A",
        description="d",
        kind="openai_responses",
        status="online",
        skills=[],
    )
    assert card.namespace == "default"
    view = AgentView.of(card.model_copy(update={"namespace": "ops"}))
    assert view.namespace == "ops"


def test_utc_now_has_one_width(monkeypatch: pytest.MonkeyPatch) -> None:
    class WholeSecond(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 2, 3, 4, 5, tzinfo=tz)

    monkeypatch.setattr("kubed.hotline.domain.ids.datetime", WholeSecond)
    assert utc_now() == "2026-01-02T03:04:05.000000Z"
    monkeypatch.undo()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", utc_now())


def test_a_worded_error_renders_each_doors_words() -> None:
    e = InvalidRequest.worded(
        "{send} needs {task_id}; {context}.", context=Given("context_id", "c1")
    )
    assert str(e) == "send_message needs task_id; context_id='c1'."
    assert (
        e.text_for(WORDS) == "SendMessage needs message.taskId; message.contextId 'c1'."
    )
    assert isinstance(e, InvalidRequest)


def test_a_plain_error_is_the_same_on_every_door() -> None:
    assert TaskNotFound("Task '{x}' not found.").text_for(WORDS) == (
        "Task '{x}' not found."
    )


@pytest.mark.parametrize("value", ["{send}", "{0}", "}{"])
def test_a_value_is_never_a_placeholder(value: str) -> None:
    e = InvalidRequest.worded(
        "{who}; {ctx}.", who=value, ctx=Given("context_id", value)
    )
    assert str(e) == f"{value}; context_id='{value}'."
    assert e.text_for(WORDS) == f"{value}; message.contextId '{value}'."


def test_rejected_is_a_terminal_state_with_its_wire_names() -> None:
    from kubed.hotline.a2a.mapping import state_of, task_status_of
    from kubed.hotline.domain import TERMINAL_STATES
    from kubed.hotline.domain.states import MCP_TASK_STATUS

    assert TaskState.REJECTED == "rejected"
    assert TaskState.REJECTED in TERMINAL_STATES
    assert MCP_TASK_STATUS[TaskState.REJECTED] == "failed"
    assert state_of("TASK_STATE_REJECTED") == TaskState.REJECTED
    record = TaskRecord(
        task_id="tsk_1",
        context_id="ctx_1",
        tenant="default",
        caller="alice",
        agent="ops/x",
        state=TaskState.REJECTED,
        status_message="not for me",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )
    assert task_status_of(record).state == "TASK_STATE_REJECTED"


def test_a_record_without_a_sender_loads() -> None:
    """A task stored before DOM-8's ``sender`` loads with none."""
    now = utc_now()
    stored = {
        "tenant": "default",
        "task_id": "tsk_old",
        "context_id": "ctx_old",
        "agent": "default/assistant",
        "caller": "default/alice",
        "state": "completed",
        "created_at": now,
        "updated_at": now,
    }
    assert TaskRecord.model_validate(stored).sender is None


def test_told_is_never_shown() -> None:
    """DOM-8: ``told`` is the hub's, never returned to a caller."""
    from kubed.hotline.a2a.mapping import task_of
    from kubed.hotline.views import MessageView, TaskView

    now = utc_now()
    record = TaskRecord(
        tenant="default",
        task_id="tsk_1",
        context_id="ctx_1",
        agent="default/docs",
        caller="default/alice",
        state=TaskState.COMPLETED,
        turn=1,
        told="completed:1",
        box="default/docs",
        created_at=now,
        updated_at=now,
    )
    shown = [
        TaskView.of(record, agent="docs").model_dump_json(),
        task_of(record).model_dump_json(by_alias=True),
        MessageView.of(record, from_="alice").model_dump_json(by_alias=True),
    ]
    for text in shown:
        assert "told" not in text
        assert "completed:1" not in text
