"""The ``members`` config section (CFG-13): what #14 reads, and what fails the load."""

from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest
from kubed.mcp import load_config
from pydantic import SecretStr

from kubed.hotline.config import MembersSettings, NamespaceEntry
from kubed.hotline.main import components, create_app

pytestmark = pytest.mark.unit

EXAMPLE = pathlib.Path(__file__).resolve().parent.parent / "examples" / "config.yaml"


def load(args: list[str] | None = None, environ: dict[str, str] | None = None) -> Any:
    return load_config(
        components=components(), argv=args or [], environ=environ or {}
    ).config


async def test_defaults() -> None:
    app = create_app({})
    members = await app.resolve(MembersSettings)
    assert members.ttl == 300
    assert members.join_ttl == 3600
    assert members.record_ttl == 604800
    assert members.message_ttl is None
    assert members.mail_ttl == 604800
    assert members.answer_timeout == 3600
    assert members.namespaces == []


def test_env_and_flags_name_every_item() -> None:
    config = load(
        environ={
            "MEMBERS_TTL": "60",
            "MEMBERS_NAMESPACES": '[{"name": "ops"}]',
        }
    )
    assert config.members.ttl == 60
    assert [entry.name for entry in config.members.namespaces] == ["ops"]
    assert load(["--members-join-ttl", "7200"]).members.join_ttl == 7200
    assert load(["--members-message-ttl", "100"]).members.message_ttl == 100
    assert load(["--members-answer-timeout", "90"]).members.answer_timeout == 90
    assert load(environ={"MEMBERS_ANSWER_TIMEOUT": "80"}).members.answer_timeout == 80
    assert load(environ={"MEMBERS_MESSAGE_TTL": "70"}).members.message_ttl == 70
    assert load(["--members-ttl", "5"]).members.ttl == 5
    assert load(["--members-record-ttl", "9000"]).members.record_ttl == 9000
    assert load(environ={"MEMBERS_RECORD_TTL": "8000"}).members.record_ttl == 8000


@pytest.mark.parametrize("name", ["Ops", "a/b"])
def test_a_namespace_must_be_a_slug(name: str) -> None:
    with pytest.raises(ValueError) as info:
        load(environ={"MEMBERS_NAMESPACES": f'[{{"name": "{name}"}}]'})
    assert name not in str(info.value)


def test_a_namespace_name_is_unique() -> None:
    with pytest.raises(ValueError, match="two namespaces are named ops"):
        load(environ={"MEMBERS_NAMESPACES": '[{"name": "ops"}, {"name": "ops"}]'})


def test_answer_timeout_must_be_under_task_ttl() -> None:
    with pytest.raises(ValueError) as info:
        load(environ={"HUB_TASK_TTL": "3600"})
    assert "hub.task_ttl" in str(info.value)
    assert "members.answer_timeout" in str(info.value)
    with pytest.raises(ValueError, match=r"members\.answer_timeout"):
        load(environ={"MEMBERS_ANSWER_TIMEOUT": "86400"})
    config = load(environ={"MEMBERS_ANSWER_TIMEOUT": "86400", "HUB_TASK_TTL": "90000"})
    assert config.members.answer_timeout == 86400


def test_message_ttl_is_independent_of_task_ttl() -> None:
    """A message outlives its task: no check ties the two (Decided 5)."""
    config = load(
        environ={"MEMBERS_RECORD_TTL": "1000000", "MEMBERS_MESSAGE_TTL": "900000"}
    )
    assert config.members.message_ttl == 900000


def test_undelivered_ttl_is_gone() -> None:
    assert "undelivered_ttl" not in MembersSettings.model_fields


@pytest.mark.parametrize(
    "env",
    [
        {"MEMBERS_TTL": "0"},
        {"MEMBERS_JOIN_TTL": "-1"},
        {"MEMBERS_MESSAGE_TTL": "0"},
        {"MEMBERS_ANSWER_TIMEOUT": "0"},
    ],
)
def test_ttls_must_be_positive(env: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        load(environ=env)


def test_a_namespace_entry_forbids_unknown_keys() -> None:
    with pytest.raises(ValueError):
        load(environ={"MEMBERS_NAMESPACES": '[{"name": "ops", "nope": 1}]'})


def test_the_example_config_loads_with_a_members_section(monkeypatch) -> None:
    monkeypatch.setenv("ASSISTANT_TOKEN", "a")
    monkeypatch.setenv("OPENAI_API_KEY", "b")
    monkeypatch.setenv("RESEARCHER_KEY", "c")
    config = load(["--config-file", str(EXAMPLE)])
    assert config.members.ttl == 300
    assert [entry.name for entry in config.members.namespaces] == ["ops"]


def test_a_namespace_mailbox_defaults_to_registered_and_can_be_open() -> None:
    config = load(
        environ={
            "MEMBERS_NAMESPACES": '[{"name": "n8n", "mailbox": "open"}, {"name": "ops"}]'
        }
    )
    assert [entry.mailbox for entry in config.members.namespaces] == [
        "open",
        "registered",
    ]


def test_a_mailbox_mode_is_one_of_two() -> None:
    with pytest.raises(ValueError) as info:
        load(environ={"MEMBERS_NAMESPACES": '[{"name": "ops", "mailbox": "closed"}]'})
    assert "members.namespaces" in str(info.value)


def ns_env(wake: dict[str, Any]) -> dict[str, str]:
    return {"MEMBERS_NAMESPACES": json.dumps([{"name": "ops", "wake": wake}])}


def test_a_namespace_has_wake_defaults() -> None:
    for wake in (NamespaceEntry(name="ops").wake, MembersSettings().wake_for("other")):
        assert wake.stuck_after == 900
        assert wake.max_attempts == 5
        assert wake.webhook is None


async def test_wake_settings_are_read_per_namespace(monkeypatch) -> None:
    monkeypatch.setenv("WAKE_TOKEN", "s3cret")
    app = create_app(
        {
            "members": {
                "namespaces": [
                    {
                        "name": "ops",
                        "wake": {
                            "stuck_after": 60,
                            "max_attempts": 2,
                            "webhook": {
                                "url": "https://example.com/wake",
                                "auth": {
                                    "type": "bearer",
                                    "token": {"env": "WAKE_TOKEN"},
                                },
                                "timeout": 3,
                            },
                        },
                    },
                    {"name": "plain"},
                ]
            }
        }
    )
    members = await app.resolve(MembersSettings)
    wake = members.wake_for("ops")
    assert (wake.stuck_after, wake.max_attempts) == (60, 2)
    assert wake.webhook is not None
    assert wake.webhook.url == "https://example.com/wake"
    assert wake.webhook.timeout == 3
    assert members.wake_for("plain").stuck_after == 900
    assert members.wake_for("unlisted").webhook is None

    config = load(environ=ns_env({"stuck_after": 7, "max_attempts": 1}))
    assert config.members.wake_for("ops").stuck_after == 7
    assert config.members.wake_for("ops").max_attempts == 1


@pytest.mark.parametrize("field", ["stuck_after", "max_attempts"])
@pytest.mark.parametrize("value", [0, -1])
def test_stuck_after_and_max_attempts_must_be_positive(field: str, value: int) -> None:
    with pytest.raises(ValueError) as info:
        load(environ=ns_env({field: value}))
    assert field in str(info.value)


@pytest.mark.parametrize(
    ("url", "text"),
    [
        ("ftp://x", "must be an http or https URL"),
        ("https://u:p@example.com", "must not embed a credential"),
        ("example.com", "must be an http or https URL"),
        ("https://example.com/{ns}", "must not hold a placeholder"),
    ],
)
def test_a_webhook_url_is_checked_as_a_backends_is(url: str, text: str) -> None:
    with pytest.raises(ValueError, match=text) as info:
        load(environ=ns_env({"webhook": {"url": url}}))
    assert url not in str(info.value)
    assert "wake.webhook.url" in str(info.value)


def test_a_webhook_token_is_an_env_reference(monkeypatch) -> None:
    webhook = {
        "url": "https://example.com/w",
        "auth": {"type": "bearer", "token": {"env": "WAKE_TOKEN"}},
    }
    monkeypatch.setenv("WAKE_TOKEN", "s3cret")
    token = load(environ=ns_env({"webhook": webhook}))
    token = token.members.wake_for("ops").webhook.auth.token
    assert isinstance(token, SecretStr)
    assert token.get_secret_value() == "s3cret"

    monkeypatch.delenv("WAKE_TOKEN")
    with pytest.raises(ValueError, match="WAKE_TOKEN"):
        load(environ=ns_env({"webhook": webhook}))

    bare = {"url": "https://example.com/w", "auth": {"type": "bearer"}}
    with pytest.raises(ValueError, match="needs a token"):
        load(environ=ns_env({"webhook": bare}))


@pytest.mark.parametrize("timeout", [0, -1])
def test_a_webhook_timeout_is_10_seconds_and_positive(timeout: int) -> None:
    config = load(environ=ns_env({"webhook": {"url": "https://example.com/w"}}))
    assert config.members.wake_for("ops").webhook.timeout == 10
    with pytest.raises(ValueError):
        load(
            environ=ns_env(
                {"webhook": {"url": "https://example.com/w", "timeout": timeout}}
            )
        )
