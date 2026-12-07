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
