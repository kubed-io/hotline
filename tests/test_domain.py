"""The domain's helpers: ids, timestamps and an agent's message."""

from __future__ import annotations

import re
from datetime import datetime

import pytest

from kubed.hotline.domain import (
    AgentCard,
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
