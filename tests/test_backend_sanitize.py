"""Redaction, and the fakes the backend tests share."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import BaseModel, SecretStr

from kubed.hotline.backends import BackendTask
from kubed.hotline.backends.openai_responses import OpenAIResponsesConfig
from kubed.hotline.backends.sanitize import redact, redact_data, secrets_of
from tests.fakes import load_file
from tests.mock_backends import FakeTask, bearer, n8n_agent, openai_agent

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


def test_redact_data_redacts_every_string_and_keeps_the_rest() -> None:
    data = {"url": "https://u:p@h", "deep": [{"k": "tok-1"}, 2, None], "ok": True}
    assert redact_data(data, iter(["tok-1"])) == {
        "url": "https://***@h",
        "deep": [{"k": "***"}, 2, None],
        "ok": True,
    }


def test_the_fakes_are_what_a_backend_is_handed() -> None:
    assert isinstance(FakeTask(), BackendTask)
    for agent in (openai_agent(), n8n_agent(stream=True)):
        assert type(agent) is OpenAIResponsesConfig
        assert agent.auth.token.get_secret_value()
        assert agent.title == "Assistant", "only resolving sets an agent's title"
    assert n8n_agent().continuity == "conversation"
    assert openai_agent(model="gpt-5").model == "gpt-5"
    assert openai_agent(title=None).title is None


def test_secrets_of_finds_nested_secret_strs() -> None:
    assert secrets_of(openai_agent(auth=bearer("sk-1"))) == ["sk-1"]


def test_secrets_of_walks_lists_and_dicts() -> None:
    class Inner(BaseModel):
        key: SecretStr
        note: str = "public"

    class Outer(BaseModel):
        plain: str = "x"
        one: Inner
        many: list[Inner]
        named: dict[str, SecretStr]
        empty: SecretStr | None = None

    model = Outer(
        one=Inner(key=SecretStr("a")),
        many=[Inner(key=SecretStr("b")), Inner(key=SecretStr("a"))],
        named={"k": SecretStr("c")},
    )
    assert secrets_of(model) == ["a", "b", "c"]
    assert secrets_of(Inner(key=SecretStr(""))) == []


def referenced(tmp_path: Path, **environ: str) -> BaseModel:
    """A backends entry whose token is ``env://TOK``, loaded from a file (CFG-21)."""
    backend = {
        "name": "main",
        "kind": "openai_responses",
        "url": "https://agents.example.com/responses",
        "auth": {"type": "bearer", "token": "env://TOK"},
    }
    text = json.dumps({"backends": [backend]})
    return load_file(tmp_path, text, **environ).config.backends[0]


def test_secrets_of_skips_a_reference_that_finds_nothing(tmp_path) -> None:
    assert secrets_of(referenced(tmp_path)) == []


def test_secrets_of_gives_a_referenced_secret(tmp_path) -> None:
    assert secrets_of(referenced(tmp_path, TOK="tok-1")) == ["tok-1"]
