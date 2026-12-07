"""The ``members`` config section (CFG-13): what #14 reads, and what fails the load."""

from __future__ import annotations

import pathlib
from typing import Any

import pytest
from kubed.mcp import load_config

from kubed.hotline.config import MembersSettings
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
    assert members.undelivered_ttl == 43200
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
    assert load(["--members-undelivered-ttl", "100"]).members.undelivered_ttl == 100
    assert load(["--members-ttl", "5"]).members.ttl == 5


@pytest.mark.parametrize("name", ["Ops", "a/b"])
def test_a_namespace_must_be_a_slug(name: str) -> None:
    with pytest.raises(ValueError) as info:
        load(environ={"MEMBERS_NAMESPACES": f'[{{"name": "{name}"}}]'})
    assert name not in str(info.value)


def test_a_namespace_name_is_unique() -> None:
    with pytest.raises(ValueError, match="two namespaces are named ops"):
        load(environ={"MEMBERS_NAMESPACES": '[{"name": "ops"}, {"name": "ops"}]'})


def test_undelivered_ttl_must_be_less_than_task_ttl() -> None:
    with pytest.raises(ValueError) as info:
        load(environ={"MEMBERS_UNDELIVERED_TTL": "86400"})
    assert "members.undelivered_ttl" in str(info.value)
    assert "hub.task_ttl" in str(info.value)
    assert "86400" not in str(info.value)
    config = load(environ={"MEMBERS_UNDELIVERED_TTL": "86400", "HUB_TASK_TTL": "90000"})
    assert config.members.undelivered_ttl == 86400


@pytest.mark.parametrize(
    "env",
    [
        {"MEMBERS_TTL": "0"},
        {"MEMBERS_JOIN_TTL": "-1"},
        {"MEMBERS_UNDELIVERED_TTL": "0"},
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
