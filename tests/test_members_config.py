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
    assert members.record_ttl == 604800


def test_env_and_flags_name_every_item() -> None:
    assert load(environ={"MEMBERS_TTL": "60"}).members.ttl == 60
    assert load(["--members-join-ttl", "7200"]).members.join_ttl == 7200
    assert load(["--members-ttl", "5"]).members.ttl == 5
    assert load(["--members-record-ttl", "9000"]).members.record_ttl == 9000
    assert load(environ={"MEMBERS_RECORD_TTL": "8000"}).members.record_ttl == 8000


def test_undelivered_ttl_is_gone() -> None:
    assert "undelivered_ttl" not in MembersSettings.model_fields


@pytest.mark.parametrize(
    "env",
    [
        {"MEMBERS_TTL": "0"},
        {"MEMBERS_JOIN_TTL": "-1"},
    ],
)
def test_ttls_must_be_positive(env: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        load(environ=env)


def test_the_example_config_loads_with_a_members_section(monkeypatch) -> None:
    monkeypatch.setenv("ASSISTANT_TOKEN", "a")
    monkeypatch.setenv("OPENAI_API_KEY", "b")
    monkeypatch.setenv("RESEARCHER_KEY", "c")
    config = load(["--config-file", str(EXAMPLE)])
    assert config.members.ttl == 300


def test_a_config_with_a_removed_namespaces_key_fails_to_load(tmp_path) -> None:
    """The key is gone (CFG-13): a leftover one is an unknown key, as any is (CFG-1)."""
    file = tmp_path / "config.yaml"
    file.write_text("members:\n  namespaces:\n  - name: ops\n")
    with pytest.raises(ValueError) as info:
        load(["--config-file", str(file)])
    assert "namespaces" in str(info.value)
