"""The domain's helpers: ids, timestamps and an agent's message."""

from __future__ import annotations

import re

import pytest

from kubed.hotline.domain import TextPart, agent_message, new_id, utc_now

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
