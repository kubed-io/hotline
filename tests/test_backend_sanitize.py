"""Redaction, and the fakes the backend tests share."""

from __future__ import annotations

import pytest
from mock_backends import FakeTask, n8n_agent, openai_agent

from kubed.hotline.backends import BackendTask
from kubed.hotline.backends.openai_responses import OpenAIResponsesConfig
from kubed.hotline.backends.sanitize import redact

pytestmark = pytest.mark.unit


def test_redact_strips_userinfo_and_secrets() -> None:
    text = "POST https://bot:hunter2@agents.example.com/r failed: tok-123 (tok-123)"
    assert redact(text, ["tok-123"]) == (
        "POST https://***@agents.example.com/r failed: *** (***)"
    )


def test_redact_takes_the_longest_secret_first() -> None:
    assert redact("key abc-123", ["abc", "abc-123"]) == "key ***"


def test_redact_leaves_other_text_and_ignores_an_empty_secret() -> None:
    assert redact("nothing here") == "nothing here"
    assert redact("x", [""]) == "x"


def test_the_fakes_are_what_a_backend_is_handed() -> None:
    assert isinstance(FakeTask(), BackendTask)
    for agent in (openai_agent(), n8n_agent(stream=True)):
        assert type(agent) is OpenAIResponsesConfig
        assert agent.auth.token.get_secret_value()
        assert agent.title == "Assistant", "only resolving sets an agent's title"
    assert n8n_agent().continuity == "conversation"
    assert openai_agent(model="gpt-5").model == "gpt-5"
    assert openai_agent(title=None).title is None
