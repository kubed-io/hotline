"""The config: what each section accepts, and what fails the load."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import anyio
import pytest
from kubed.mcp import load_config

from kubed.hotline.backends import (
    AgentAuth,
    AgentEntry,
    BackendConfig,
    BackendRegistry,
    EnvRef,
    HttpBackendConfig,
    discover,
    resolve,
)
from kubed.hotline.backends.openai_responses import OpenAIResponsesConfig
from kubed.hotline.main import cli, components, create_app

pytestmark = pytest.mark.unit

BACKEND: dict[str, Any] = {
    "name": "main",
    "kind": "openai_responses",
    "url": "https://agents.example.com/agent-webhook/assistant/responses",
}

# One n8n connection, serving every n8n Agent by its id (CFG-15).
N8N: dict[str, Any] = {
    "name": "n8n",
    "kind": "openai_responses",
    "url": "https://agents.example.com/agent-webhook/{agent_id}/responses",
    "approvals_url": "https://agents.example.com/agent-webhook/{agent_id}/approvals",
    "continuity": "conversation",
}

AGENT: dict[str, Any] = {
    "name": "assistant",
    "description": "General help.",
    "backend": "main",
}


def load(argv: Sequence[str] = (), environ: Mapping[str, str] | None = None):
    """The config as ``hotline`` loads it, without serving: the call ``Cli`` makes."""
    return load_config(
        components=components(), argv=list(argv), environ=environ or {}
    ).config


def agents(
    *entries: dict[str, Any],
    backends: Sequence[dict[str, Any]] = (BACKEND,),
    **sections: Any,
):
    """The config of a server given ``backends`` and ``entries`` in code."""
    config = {"backends": list(backends), "agents": list(entries), **sections}
    return create_app(config).config


def n8n(name: str, agent_id: str, **more: Any) -> dict[str, Any]:
    return {
        "name": name,
        "description": f"The {name} agent.",
        "backend": "n8n",
        "params": {"agent_id": agent_id},
        **more,
    }


def test_there_are_no_backends_or_agents_by_default() -> None:
    assert (load().backends, load().agents) == ([], [])


def test_backends_and_agents_load_from_env_as_json() -> None:
    config = load(
        environ={
            "HOTLINE_BACKENDS": json.dumps([BACKEND]),
            "HOTLINE_AGENTS": json.dumps([AGENT]),
        }
    )
    assert [backend.name for backend in config.backends] == ["main"]
    assert [agent.name for agent in config.agents] == ["assistant"]


def test_a_backend_takes_its_kinds_model_and_defaults() -> None:
    backend = agents(AGENT).backends[0]
    assert type(backend) is OpenAIResponsesConfig
    assert (backend.continuity, backend.approvals_url, backend.conversations_url) == (
        "previous_response_id",
        None,
        None,
    )
    assert (backend.model, backend.body, backend.stream) == (None, {}, False)
    assert (backend.auth.type, backend.auth.header) == ("none", "Authorization")
    assert backend.timeout == 300


@pytest.mark.parametrize(
    ("change", "where"),
    [
        ({"modle": "gpt-5"}, r"backends\[0\]\.modle"),
        ({"kind": "nonesuch"}, r"backends\[0\]"),
        ({"timeout": 0}, r"backends\[0\]\.timeout"),
        ({"continuity": "session"}, r"backends\[0\]\.continuity"),
        ({"name": "Main"}, r"backends\[0\]\.name"),
    ],
)
def test_a_bad_backend_field_fails_naming_it(change: dict, where: str) -> None:
    with pytest.raises(ValueError, match=where):
        agents(AGENT, backends=[{**BACKEND, **change}])


@pytest.mark.parametrize(
    "change", [{"namespace": "ops"}, {"title": "T"}, {"backend": "x"}]
)
def test_a_backend_refuses_an_agents_fields(change: dict) -> None:
    (key,) = change
    with pytest.raises(
        ValueError, match=rf"backends\[0\] .*{key} is an agent's, not a backend's"
    ):
        agents(AGENT, backends=[{**BACKEND, **change}])


def test_an_agent_takes_the_spec_defaults() -> None:
    agent = agents(AGENT).agents[0]
    assert (agent.title, agent.enabled, agent.skills) == ("assistant", True, [])
    assert (agent.namespace, agent.params) == ("default", {})


def test_a_title_given_is_kept() -> None:
    assert agents({**AGENT, "title": "Assistant"}).agents[0].title == "Assistant"


@pytest.mark.parametrize("name", ["Assistant", "-a", "a-", "a_b", "x" * 65, ""])
def test_a_name_off_the_slug_rule_fails(name: str) -> None:
    with pytest.raises(ValueError, match=r"agents\[0\]\.name"):
        agents({**AGENT, "name": name})


def test_an_agent_must_name_a_configured_backend() -> None:
    with pytest.raises(
        ValueError,
        match="agent assistant names backend nobody, which is not configured",
    ):
        agents({**AGENT, "backend": "nobody"})
    unnamed = {key: value for key, value in AGENT.items() if key != "backend"}
    with pytest.raises(ValueError, match=r"agents\[0\]\.backend"):
        agents(unnamed)


def test_two_backends_with_one_name_fail_naming_it() -> None:
    with pytest.raises(ValueError, match="two backends are named main"):
        agents(AGENT, backends=[BACKEND, BACKEND])


def test_two_agents_with_one_name_fail_naming_it() -> None:
    with pytest.raises(
        ValueError, match="two agents are named assistant in namespace default"
    ):
        agents(AGENT, AGENT)


def test_one_name_in_two_namespaces_is_two_agents() -> None:
    config = agents(AGENT, {**AGENT, "namespace": "ops"})
    assert [(agent.namespace, agent.name) for agent in config.agents] == [
        ("default", "assistant"),
        ("ops", "assistant"),
    ]


def test_an_agent_sets_only_what_its_kind_allows() -> None:
    config = agents({**AGENT, "model": "gpt-5", "body": {"top_p": 1}})
    assert resolve(config.agents[0], config.backends[0]).model == "gpt-5"
    with pytest.raises(
        ValueError,
        match="agent assistant: timeout is not a per-agent setting of openai_responses",
    ):
        agents({**AGENT, "timeout": 5})


def test_the_agents_setting_wins_over_the_backends() -> None:
    backend = {**BACKEND, "model": "gpt-4.1", "body": {"top_p": 1}}
    other = {**AGENT, "name": "other", "model": "gpt-5", "body": {"tools": []}}
    config = agents(AGENT, other, backends=[backend])
    plain = resolve(config.agents[0], config.backends[0])
    assert (plain.model, plain.body) == ("gpt-4.1", {"top_p": 1})
    own = resolve(config.agents[1], config.backends[0])
    assert (own.model, own.body) == ("gpt-5", {"tools": []})
    assert config.backends[0].model == "gpt-4.1"


def test_a_resolved_value_its_model_refuses_fails_naming_the_agent_and_field() -> None:
    entry = AgentEntry.model_validate({**AGENT, "model": 123})
    backend = OpenAIResponsesConfig.model_validate(BACKEND)
    with pytest.raises(ValueError) as info:
        resolve(entry, backend)
    assert str(info.value) == "agent assistant: model Input should be a valid string"


def test_one_backend_serves_many_agents_by_params() -> None:
    config = agents(n8n("assistant", "abc123"), n8n("ops", "def456"), backends=[N8N])
    first = resolve(config.agents[0], config.backends[0])
    second = resolve(config.agents[1], config.backends[0])
    assert first.url.endswith("/abc123/responses")
    assert second.approvals_url.endswith("/def456/approvals")
    assert type(first) is OpenAIResponsesConfig
    assert (first.name, first.title, first.backend) == ("assistant", "assistant", "n8n")
    assert first.continuity == "conversation"
    assert config.backends[0].url.endswith("/{agent_id}/responses")


def test_name_and_namespace_fill_placeholders_after_params() -> None:
    backend = {**BACKEND, "url": "https://agents.example.com/{namespace}/{name}/r"}
    config = agents({**AGENT, "namespace": "ops"}, backends=[backend])
    resolved = resolve(config.agents[0], config.backends[0])
    assert resolved.url == "https://agents.example.com/ops/assistant/r"
    config = agents({**AGENT, "params": {"name": "other"}}, backends=[backend])
    assert resolve(config.agents[0], config.backends[0]).url.endswith("/other/r")


def test_a_placeholder_with_no_value_fails_naming_the_agent_and_key() -> None:
    with pytest.raises(ValueError, match=r"agent assistant: placeholder \{agent_id\}"):
        agents({**AGENT, "backend": "n8n", "params": {}}, backends=[N8N])


def test_a_params_key_no_placeholder_uses_fails_naming_it() -> None:
    with pytest.raises(ValueError, match="agent assistant: params key team is used by"):
        agents({**AGENT, "params": {"team": "ops"}})


@pytest.mark.xfail(strict=True, reason="CFG-3: Task 4")
def test_the_filled_url_is_checked_and_never_echoed() -> None:
    backend = {**BACKEND, "url": "https://{host}/responses"}
    agent = {**AGENT, "params": {"host": "bot:hunter2@agents.example.com"}}
    with pytest.raises(ValueError, match="agent assistant: url must not embed") as info:
        agents(agent, backends=[backend])
    assert "hunter2" not in str(info.value)


def test_the_registry_hands_each_call_the_resolved_config() -> None:
    config = agents(n8n("assistant", "abc123"), n8n("ops", "def456"), backends=[N8N])

    async def build(cls):
        return cls(None)

    registry = BackendRegistry(config.backends, config.agents, discover(), build)
    assert [agent.name for agent in registry.agents] == ["assistant", "ops"]
    assert registry.kind("ops") is discover()["openai_responses"]

    async def main() -> None:
        line = await registry.line("ops")
        assert line.agent.url.endswith("/def456/responses")
        assert line.entry.name == "ops"
        with pytest.raises(KeyError):
            await registry.line("ops", "elsewhere")

    anyio.run(main)


def test_every_backend_model_forbids_unknown_keys_and_hides_input() -> None:
    for model in (
        BackendConfig,
        HttpBackendConfig,
        AgentAuth,
        EnvRef,
        OpenAIResponsesConfig,
        AgentEntry,
    ):
        assert model.model_config["extra"] == "forbid", model
        assert model.model_config["hide_input_in_errors"] is True, model


def test_the_agent_schema_shows_each_kinds_agent_fields(capsys) -> None:
    assert cli(["schema"], {}) == 0
    entry = json.loads(capsys.readouterr().out)["$defs"]["AgentEntry"]
    assert {"model", "body"} <= set(entry["properties"])
    assert "settings" not in entry["properties"]
    assert entry["additionalProperties"] is False


def test_an_agent_entry_round_trips() -> None:
    entry = AgentEntry.model_validate({**AGENT, "model": "gpt-5"})
    again = AgentEntry.model_validate(entry.model_dump())
    assert again == entry
    assert again.settings == {"model": "gpt-5"}
