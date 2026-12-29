"""The config: what each section accepts, and what fails the load."""

from __future__ import annotations

import json
import pathlib
from collections.abc import Mapping, Sequence
from typing import Any

import anyio
import pytest
from kubed.mcp import ConfigError, load_config
from pydantic import SecretStr, ValidationError

from kubed.hotline.backends import (
    AgentAuth,
    AgentEntry,
    BackendConfig,
    BackendRegistry,
    HttpBackendConfig,
    discover,
    resolve,
)
from kubed.hotline.backends.base import ENV_GONE, auth_headers
from kubed.hotline.backends.openai_responses import OpenAIResponsesConfig
from kubed.hotline.backends.registry import UnreadParam
from kubed.hotline.config import (
    A2ASettings,
    HotlineConfig,
    HubSettings,
    MailSettings,
    address,
    canonical,
    display,
    execution_ttl,
    job_timeouts,
    lasting,
)
from kubed.hotline.domain import Selection
from kubed.hotline.main import build, cli, components, create_app
from tests.fakes import load_file
from tests.mock_backends import OpenAIMock
from tests.served import serving

pytestmark = pytest.mark.unit

EXAMPLE = pathlib.Path(__file__).resolve().parent.parent / "examples" / "config.yaml"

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

URL_FIELDS = ["url", "approvals_url", "conversations_url"]
CONVERSATIONS = "https://openai.example.com/v1/conversations"

AGENT: dict[str, Any] = {
    "name": "assistant",
    "description": "General help.",
    "backend": "main",
}


def with_auth(auth: dict[str, Any]) -> dict[str, Any]:
    return {**BACKEND, "auth": auth}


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
        ({"modle": "gpt-5"}, r"backends\[0\]\.openai_responses\.modle"),
        ({"kind": "nonesuch"}, r"backends\[0\]"),
        ({"timeout": 0}, r"backends\[0\]\.openai_responses\.timeout"),
        ({"continuity": "session"}, r"backends\[0\]\.openai_responses\.continuity"),
        ({"name": "Main"}, r"backends\[0\]\.openai_responses\.name"),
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
        ValueError,
        match=rf"backends\[0\]\.openai_responses .*{key} is an agent's, not a backend's",
    ):
        agents(AGENT, backends=[{**BACKEND, **change}])


@pytest.mark.parametrize("continuity", [{}, {"continuity": "previous_response_id"}])
def test_queue_false_needs_conversation_continuity(continuity: dict) -> None:
    """Two open responses would split a ``previous_response_id`` chain (BCK-31)."""
    backend = {**BACKEND, "queue": False, **continuity}
    with pytest.raises(
        ValueError,
        match="backend main: queue: false needs continuity: conversation",
    ):
        agents(AGENT, backends=[backend])


def test_metadata_past_16_pairs_fails_the_load_naming_the_agent() -> None:
    """Hotline's four keys count, but a key the agent shares with them counts once
    (BCK-3)."""
    own = {f"k{i}": "v" for i in range(12)}
    clash = {**own, "hotline_tenant": "x"}
    assert agents({**AGENT, "body": {"metadata": clash}}).agents[0].name == "assistant"
    with pytest.raises(
        ValueError,
        match=r"agent assistant: body\.metadata has more than 16 keys with Hotline's "
        r"four$",
    ):
        agents({**AGENT, "body": {"metadata": {**own, "k12": "v"}}})


def test_metadata_that_is_no_object_fails_the_load() -> None:
    backend = {**BACKEND, "body": {"metadata": "ops"}}
    with pytest.raises(
        ValueError, match=r"backends\[0\].*body\.metadata must be an object"
    ):
        agents(AGENT, backends=[backend])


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


def test_join_and_leave_are_names() -> None:
    """No Hotline tool is named ``join`` or ``leave`` any more: an agent may be, and a
    selection may name one."""
    config = agents({**AGENT, "name": "join"}, {**AGENT, "name": "leave"})
    assert [agent.name for agent in config.agents] == ["join", "leave"]
    [item] = Selection.parse("join").items or ()
    assert item.exact == "default/join"


OIDC = {
    "issuer": "https://id.example.com",
    "audience": "hotline",
    "jwks_uri": "https://id.example.com/jwks",
}


def test_sign_in_takes_the_auth_and_oidc_sections() -> None:
    """CFG-17: kubed-mcp's two sign-in sections, each alone or both."""
    token = create_app({"auth": {"token": "s3cret"}}).config
    assert token.auth.token.get_secret_value() == "s3cret"
    assert create_app({"oidc": OIDC}).config.oidc.audience == "hotline"
    both = create_app({"auth": {"token": "s3cret"}, "oidc": OIDC}).config
    assert (both.auth.token is not None, both.oidc.issuer) == (True, OIDC["issuer"])


def test_an_oidc_section_short_of_its_three_fails_naming_the_missing() -> None:
    with pytest.raises(ValueError) as info:
        create_app({"oidc": {"issuer": "https://id.example.com"}})
    assert "oidc.audience" in str(info.value)
    assert "oidc.jwks_uri" in str(info.value)


def test_a_bad_token_fails_the_load_without_echoing_it() -> None:
    with pytest.raises(ValueError) as info:
        create_app({"auth": {"token": ["s3cret-list"]}})
    assert "auth.token" in str(info.value)
    assert "s3cret-list" not in str(info.value)


def test_a_members_section_fails_the_load(tmp_path) -> None:
    """The section is gone: kubed-mcp refuses it as any unknown section (CFG-4)."""
    file = tmp_path / "config.yaml"
    file.write_text("members:\n  ttl: 300\n")
    with pytest.raises(ValueError) as info:
        load(["--config-file", str(file)])
    assert "members" in str(info.value)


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
        match="agent assistant: stream is not a per-agent setting of openai_responses",
    ):
        agents({**AGENT, "stream": True})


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


def test_the_filled_url_is_checked_and_never_echoed() -> None:
    backend = {**BACKEND, "url": "https://{host}/responses"}
    agent = {**AGENT, "params": {"host": "bot:hunter2@agents.example.com"}}
    with pytest.raises(ValueError, match="agent assistant: url must not embed") as info:
        agents(agent, backends=[backend])
    assert "hunter2" not in str(info.value)


SAS_BACKEND = {**BACKEND, "url": "https://agents.example.com/{name}?sig={sig}"}


def sas_file(tmp_path: pathlib.Path, params: dict[str, Any], **environ: str):
    """The config of ``AGENT`` with ``params`` on ``SAS_BACKEND``, from a file, so a
    ``params`` reference is held (CFG-21)."""
    text = json.dumps(
        {"backends": [SAS_BACKEND], "agents": [{**AGENT, "params": params}]}
    )
    return load_file(tmp_path, text, **environ).config


def test_a_params_env_reference_is_a_secret_and_fills_the_url(tmp_path) -> None:
    config = sas_file(tmp_path, {"sig": "env://SIG"}, SIG="sv=abc")
    sig = config.agents[0].params["sig"]
    assert isinstance(sig, SecretStr)
    assert "sv=abc" not in repr(config)
    resolved = resolve(config.agents[0], config.backends[0])
    assert resolved.url == "https://agents.example.com/assistant?sig=sv=abc"


@pytest.mark.parametrize(
    ("url", "refused"),
    [
        ("https://agents.example.com/r", "params key key is used by no placeholder"),
        (
            "https://agents.example.com/{key}/{other}",
            r"placeholder \{other\} has no value",
        ),
    ],
    ids=["unused-key", "unfilled-placeholder"],
)
def test_held_params_are_still_checked(tmp_path, url: str, refused: str) -> None:
    """A held value fills nothing at load, and is checked as any other (CFG-16)."""
    agent = {**AGENT, "params": {"key": "env://NOPE"}}
    text = json.dumps({"backends": [{**BACKEND, "url": url}], "agents": [agent]})
    with pytest.raises(ConfigError, match=f"agent assistant: {refused}"):
        load_file(tmp_path, text)


def test_a_url_param_is_text(tmp_path) -> None:
    """A value is a reference only when a connection answers its scheme (CFG-21)."""
    config = sas_file(tmp_path, {"sig": "https://example.com/x"})
    assert config.agents[0].params["sig"] == "https://example.com/x"
    resolved = resolve(config.agents[0], config.backends[0])
    assert (
        resolved.url == "https://agents.example.com/assistant?sig=https://example.com/x"
    )


def test_resolve_without_read_reads_nothing(tmp_path) -> None:
    """A ``params`` reference that finds nothing still loads (CFG-21). Unread, it fills
    its placeholder with ``UNREAD``; read, it is ``UnreadParam``, which names no
    reference (CFG-21, CFG-22)."""
    missing = tmp_path / "missing-sig"
    config = sas_file(tmp_path, {"sig": f"file://{missing}"})
    entry, backend = config.agents[0], config.backends[0]
    unread = resolve(entry, backend, read=False)
    assert unread.url == "https://agents.example.com/assistant?sig=unread"
    with pytest.raises(UnreadParam) as refused:
        resolve(entry, backend)
    assert (refused.value.agent, refused.value.key) == ("assistant", "sig")
    assert str(missing) not in str(refused.value)
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_a_params_key_error_names_no_key_or_value() -> None:
    agent = {**AGENT, "params": {"bad key": "sv=abc"}}
    with pytest.raises(ValueError, match="a params key must be") as info:
        agents(agent, backends=[SAS_BACKEND])
    assert "bad key" not in str(info.value)
    assert "sv=abc" not in str(info.value)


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


ITEMS = [
    ("HUB_TASK_TTL", "--hub-task-ttl", "hub", "task_ttl", "90000", 90000),
    ("HUB_CONTEXT_TTL", "--hub-context-ttl", "hub", "context_ttl", "120", 120),
    ("HUB_POLL_INTERVAL", "--hub-poll-interval", "hub", "poll_interval", "0.5", 0.5),
    ("HUB_DEFAULT_WAIT", "--hub-default-wait", "hub", "default_wait", "0", 0.0),
    ("HUB_MAX_WAIT", "--hub-max-wait", "hub", "max_wait", "45", 45.0),
    ("HUB_INPUT_TIMEOUT", "--hub-input-timeout", "hub", "input_timeout", "30", 30),
    (
        "HUB_MAX_RUNNING_TURNS",
        "--hub-max-running-turns",
        "hub",
        "max_running_turns",
        "5",
        5,
    ),
    ("A2A_ENABLED", "--a2a-enabled", "a2a", "enabled", "false", False),
    (
        "A2A_PUBLIC_URL",
        "--a2a-public-url",
        "a2a",
        "public_url",
        "https://hotline.example.com",
        "https://hotline.example.com",
    ),
    (
        "MAIL_ANSWER_TIMEOUT",
        "--mail-answer-timeout",
        "mail",
        "answer_timeout",
        "90",
        90,
    ),
    ("MAIL_INBOX_TTL", "--mail-inbox-ttl", "mail", "inbox_ttl", "60", 60),
]


def test_the_hub_and_a2a_defaults_are_the_specs() -> None:
    config = load()
    assert config.hub.model_dump() == {
        "task_ttl": 86400,
        "context_ttl": 604800,
        "poll_interval": 1.0,
        "default_wait": 30.0,
        "max_wait": 90.0,
        "input_timeout": 1800,
        "max_running_turns": 20,
    }
    assert config.a2a.model_dump() == {
        "enabled": True,
        "public_url": None,
        "default_agent": None,
    }


@pytest.mark.parametrize(("env", "arg", "section", "field", "raw", "value"), ITEMS)
def test_each_item_reads_its_env_var_and_its_flag(
    env: str, arg: str, section: str, field: str, raw: str, value: Any
) -> None:
    # hub.task_ttl must stay over hub.input_timeout (CFG-6), so a small task_ttl is
    # loaded with a smaller one beside it.
    beside = {"HUB_INPUT_TIMEOUT": "1"}
    assert getattr(getattr(load(environ={**beside, env: raw}), section), field) == value
    assert getattr(getattr(load([arg, raw], beside), section), field) == value


def test_a_flag_beats_env_beats_the_file(tmp_path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("hub:\n  max_wait: 50\n")
    file = {"CONFIG_FILE": str(path)}
    assert load(environ=file).hub.max_wait == 50
    both = {**file, "HUB_MAX_WAIT": "60"}
    assert load(environ=both).hub.max_wait == 60
    assert load(["--hub-max-wait", "70"], both).hub.max_wait == 70


def test_every_section_forbids_unknown_keys_and_hides_input() -> None:
    for model in (HotlineConfig, HubSettings, A2ASettings, MailSettings):
        assert model.model_config["extra"] == "forbid", model
        assert model.model_config["hide_input_in_errors"] is True, model


def test_an_unknown_key_fails_naming_it_and_no_value_is_echoed(tmp_path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("hub:\n  task_tll: 5\n  poll_interval: s3cr3t-value\n")
    with pytest.raises(ValueError, match="task_tll") as info:
        load(environ={"CONFIG_FILE": str(path)})
    assert "hub.poll_interval" in str(info.value)
    assert "s3cr3t-value" not in str(info.value)


@pytest.mark.parametrize(
    ("env", "field", "raw"),
    [
        ("HUB_TASK_TTL", "task_ttl", "0"),
        ("HUB_CONTEXT_TTL", "context_ttl", "-1"),
        ("HUB_POLL_INTERVAL", "poll_interval", "0"),
        ("HUB_DEFAULT_WAIT", "default_wait", "-0.5"),
        ("HUB_MAX_RUNNING_TURNS", "max_running_turns", "0"),
    ],
)
def test_an_out_of_range_hub_value_fails_naming_its_item(
    env: str, field: str, raw: str
) -> None:
    with pytest.raises(ValueError, match=rf"hub\.{field} \(env {env}\)"):
        load(environ={env: raw})


@pytest.mark.parametrize(
    "hub",
    [{"default_wait": 100}, {"max_wait": 10}, {"default_wait": 5, "max_wait": 4}],
)
def test_max_wait_below_default_wait_fails(hub: dict) -> None:
    with pytest.raises(ValueError, match="max_wait must be at least default_wait"):
        create_app({"hub": hub})


def test_max_wait_may_equal_default_wait() -> None:
    config = create_app({"hub": {"default_wait": 45, "max_wait": 45}}).config
    assert (config.hub.default_wait, config.hub.max_wait) == (45, 45)


def test_input_timeout_defaults_to_half_an_hour() -> None:
    assert HubSettings().input_timeout == 1800


@pytest.mark.parametrize("bad", [0, 3001])
def test_input_timeout_is_bounded(bad) -> None:
    with pytest.raises(ValidationError):
        HubSettings(input_timeout=bad)


def test_input_timeout_is_under_task_ttl() -> None:
    with pytest.raises(
        ValidationError, match="task_ttl must be greater than input_timeout"
    ):
        HubSettings(task_ttl=600, input_timeout=600)


def test_mail_section_defaults() -> None:
    assert load().mail.model_dump() == {"answer_timeout": 43200, "inbox_ttl": 604800}


@pytest.mark.parametrize(
    "environ",
    [
        # One setting is enough (CFG-20).
        {"MAIL_ANSWER_TIMEOUT": "604800"},
        {"MAIL_ANSWER_TIMEOUT": "2592000"},
        # Every config that loaded before it was still loads.
        {"MAIL_ANSWER_TIMEOUT": "43200", "HUB_TASK_TTL": "46800"},
        {"MAIL_ANSWER_TIMEOUT": "86400", "HUB_TASK_TTL": "90000"},
        {"HUB_TASK_TTL": "7200"},
        {"MAIL_INBOX_TTL": "3600"},
        {"MAIL_INBOX_TTL": "900000"},
    ],
)
def test_no_other_setting_is_checked_against_the_mails(environ) -> None:
    config = load(environ=environ)
    assert config.hub.task_ttl == int(environ.get("HUB_TASK_TTL", 86400))
    assert config.mail.answer_timeout == int(environ.get("MAIL_ANSWER_TIMEOUT", 43200))
    assert config.mail.inbox_ttl == int(environ.get("MAIL_INBOX_TTL", 604800))


@pytest.mark.parametrize(
    ("seconds", "said"),
    [
        (43200, "12 hours"),
        (3600, "1 hour"),
        (86400, "24 hours"),
        (604800, "7 days"),
        (5400, "90 minutes"),
        (60, "1 minute"),
        (90, "90 seconds"),
        (1, "1 second"),
    ],
)
def test_a_time_is_said_in_its_largest_whole_unit(seconds, said) -> None:
    assert lasting(seconds) == said


def test_mail_lifetimes_must_be_positive() -> None:
    for env in ("MAIL_ANSWER_TIMEOUT", "MAIL_INBOX_TTL"):
        with pytest.raises(ValueError, match=rf"mail\.\w+ \(env {env}\)"):
            load(environ={env: "0"})


def test_execution_ttl_outlasts_the_longest_wait() -> None:
    """Mail waits twice, to be read and to be answered (CFG-5)."""
    minute = MailSettings(answer_timeout=60)
    assert execution_ttl(HubSettings(), MailSettings(), [3600.0]) == 90000
    assert execution_ttl(HubSettings(input_timeout=3000), minute, []) == 3720
    assert execution_ttl(HubSettings(), minute, [1.0]) == 3720
    brief = MailSettings(answer_timeout=1)
    assert execution_ttl(HubSettings(), brief, [7200.0]) == 10800
    assert execution_ttl(HubSettings(input_timeout=60), brief, [1.0]) == 3602


def test_task_ttl_must_cover_a_turn() -> None:
    with pytest.raises(
        ValueError, match=r"hub\.task_ttl must be at least the MCP task's execution_ttl"
    ) as refused:
        create_app({"hub": {"task_ttl": 2000}})
    assert "2000" not in str(refused.value)
    assert create_app({"hub": {"task_ttl": 2100}}).config.hub.task_ttl == 2100


def test_an_agents_job_timeout_lengthens_execution_ttl() -> None:
    config = agents({**AGENT, "job_timeout": 10000}, hub={"task_ttl": 86400})
    assert job_timeouts(config) == [10000.0]
    with pytest.raises(
        ValueError,
        match=r"hub\.task_ttl must be at least the MCP task's execution_ttl",
    ):
        agents({**AGENT, "job_timeout": 10000}, hub={"task_ttl": 13000})


def test_an_address_is_namespace_and_name() -> None:
    assert address("assistant") == ("default", "assistant")
    assert address("ops/assistant") == ("ops", "assistant")


def test_default_agent_is_an_address() -> None:
    missing = r"a2a\.default_agent names no configured agent"
    with pytest.raises(ValueError, match=missing):
        agents(AGENT, a2a={"default_agent": "nobody"})
    with pytest.raises(ValueError, match=missing):
        load(environ={"A2A_DEFAULT_AGENT": "assistant"})
    for wanted in ("assistant", "default/assistant"):
        config = agents(AGENT, a2a={"default_agent": wanted})
        assert config.a2a.default_agent == wanted
    ops = {**AGENT, "namespace": "ops"}
    assert agents(ops, a2a={"default_agent": "ops/assistant"}).a2a.enabled
    with pytest.raises(ValueError, match=missing):
        agents(ops, a2a={"default_agent": "assistant"})


@pytest.mark.parametrize(
    "url",
    [
        "hub.example.com",
        "/x",
        "ftp://example.com",
        "https://:8443/x",
        "https://[::1",
        "https://hub.example.com:abc",
    ],
)
def test_a_public_url_that_is_no_absolute_http_url_fails_the_load(url: str) -> None:
    refused = r"a2a\.public_url must be an absolute http:// or https:// URL with a host"
    with pytest.raises(ValueError, match=refused) as failed:
        agents(AGENT, a2a={"public_url": url})
    assert url not in str(failed.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://hub.example.com/hotline",
        "http://127.0.0.1:8000",
        "https://[2001:db8::1]:8443/",
        "",
    ],
)
def test_an_absolute_public_url_loads(url: str) -> None:
    assert agents(AGENT, a2a={"public_url": url}).a2a.public_url == url


def test_a_literal_token_is_a_secret() -> None:
    auth = {"type": "header", "header": "X-Api-Key", "token": "tok-456"}
    token = agents(AGENT, backends=[with_auth(auth)]).backends[0].auth.token
    assert isinstance(token, SecretStr)
    assert token.get_secret_value() == "tok-456"


def from_file(tmp_path: pathlib.Path, auth: dict[str, Any], **environ: str):
    """The config of ``AGENT`` on ``BACKEND`` with ``auth``, loaded from a file, so a
    reference is followed (CFG-21)."""
    text = json.dumps({"backends": [with_auth(auth)], "agents": [AGENT]})
    return load_file(tmp_path, text, **environ).config


def headers_of(config: Any) -> dict[str, str]:
    """What the resolved agent sends (BCK-2), read as a turn reads it."""
    return auth_headers(resolve(config.agents[0], config.backends[0]).auth)


def test_a_token_follows_a_file_and_reads_it_again(tmp_path) -> None:
    """A rotated secret file is seen with no reload (CFG-21)."""
    token = tmp_path / "tok"
    token.write_text("one\n")
    config = from_file(tmp_path, {"type": "bearer", "token": f"file://{token}"})
    assert headers_of(config) == {"Authorization": "Bearer one"}
    token.write_text("two")
    assert headers_of(config) == {"Authorization": "Bearer two"}


def test_an_env_token_is_taken_as_written(tmp_path) -> None:
    auth = {"type": "bearer", "token": "env://TOK"}
    config = from_file(tmp_path, auth, TOK=" tok ")
    assert headers_of(config) == {"Authorization": "Bearer  tok "}


def test_an_env_token_in_hotline_backends_is_followed(tmp_path) -> None:
    backends = json.dumps([with_auth({"type": "bearer", "token": "env://TOK"})])
    text = json.dumps({"agents": [AGENT]})
    loaded = load_file(tmp_path, text, HOTLINE_BACKENDS=backends, TOK="tok-1")
    assert headers_of(loaded.config) == {"Authorization": "Bearer tok-1"}


ENV_FORM = {"type": "bearer", "token": {"env": "SECRET_NAME_ABC"}}
WEBHOOK = {"kind": "webhook", "addresses": "web/*", "url": "https://ci.example.com/"}
EVENTS_ENV_FORM = {**BACKEND, "events_secret": {"env": "SECRET_NAME_ABC"}}
PARAMS_ENV_FORM = {**AGENT, "params": {"sig_key": {"env": "SECRET_NAME_ABC"}}}
HEADERS_ENV_FORM = {
    "name": "main",
    "kind": "a2a",
    "card_url": "https://gateway.example.com/agents/assistant",
    "headers": {"x-user-id": {"env": "SECRET_NAME_ABC"}},
}


@pytest.mark.parametrize(
    ("config", "environ", "field"),
    [
        ({"backends": [with_auth(ENV_FORM)], "agents": [AGENT]}, {}, "auth.token"),
        ({"notifiers": [{**WEBHOOK, "auth": ENV_FORM}]}, {}, "auth.token"),
        (
            {"agents": [AGENT]},
            {"HOTLINE_BACKENDS": json.dumps([with_auth(ENV_FORM)])},
            "auth.token",
        ),
        ({"backends": [EVENTS_ENV_FORM], "agents": [AGENT]}, {}, "events_secret"),
        ({"backends": [BACKEND], "agents": [PARAMS_ENV_FORM]}, {}, "params"),
        ({"backends": [HEADERS_ENV_FORM], "agents": [AGENT]}, {}, "headers"),
    ],
    ids=["backend", "notifier", "hotline-backends", "events-secret", "params", "a2a"],
)
def test_env_form_is_refused(
    tmp_path, config: dict[str, Any], environ: dict[str, str], field: str
) -> None:
    """CFG-22: ``{env: NAME}`` is no longer read, and the refusal quotes nothing."""
    with pytest.raises(ConfigError) as refused:
        load_file(
            tmp_path, json.dumps(config), SECRET_NAME_ABC="sk-live-VALUE", **environ
        )
    assert ENV_GONE in str(refused.value)
    assert field in str(refused.value)
    assert "sig_key" not in str(refused.value)
    assert "SECRET_NAME_ABC" not in str(refused.value)
    assert "sk-live-VALUE" not in str(refused.value)


@pytest.mark.parametrize(
    "auth",
    [
        {"type": "bearer", "token": ""},
        {"type": "bearer", "token": "   "},
        {"type": "bearer"},
        {"type": "header"},
    ],
    ids=["empty", "blank", "absent", "header-absent"],
)
def test_a_blank_literal_token_fails_the_load(tmp_path, auth: dict) -> None:
    needs = rf"backends\[0\]\.openai_responses\.auth.*auth type {auth['type']} needs a token"
    with pytest.raises(ConfigError, match=needs):
        from_file(tmp_path, auth)


def test_the_server_token_reference_must_be_found(tmp_path) -> None:
    """The server's own token is kubed-mcp's: a missing one fails the load."""
    with pytest.raises(ConfigError, match=r"auth\.token"):
        load_file(tmp_path, json.dumps({"auth": {"token": "env://NOPE"}}))


async def test_an_unknown_scheme_is_refused_at_the_start(tmp_path) -> None:
    """CON-6: a token's unknown scheme loads, and fails as serving starts, quoting
    nothing of it."""
    auth = {"type": "bearer", "token": "vault://a/b"}
    text = json.dumps({"backends": [with_auth(auth)], "agents": [AGENT]})
    app = build(load_file(tmp_path, text))
    with pytest.raises(ConfigError) as refused:
        async with serving(app, OpenAIMock()):
            pass
    assert "auth.token" in str(refused.value)
    assert "vault" not in str(refused.value)


@pytest.mark.parametrize("field", URL_FIELDS)
def test_a_url_with_userinfo_fails_without_echoing_it(field: str) -> None:
    url = "https://bot:hunter2@agents.example.com/x"
    with pytest.raises(ValueError, match="put it in auth") as info:
        agents(AGENT, backends=[{**BACKEND, field: url}])
    assert f"backends[0].openai_responses.{field}" in str(info.value)
    assert "hunter2" not in str(info.value)


@pytest.mark.parametrize("field", URL_FIELDS)
@pytest.mark.parametrize(
    "url",
    [
        "agents.example.com/responses",
        "ftp://agents.example.com/r",
        "https:///responses",
    ],
)
def test_a_url_that_is_not_http_fails(field: str, url: str) -> None:
    with pytest.raises(ValueError, match="must be an http or https URL") as info:
        agents(AGENT, backends=[{**BACKEND, field: url}])
    assert f"backends[0].openai_responses.{field}" in str(info.value)


def test_a_placeholder_is_fine_in_a_url_field_and_in_the_host() -> None:
    url = "https://{agent_id}.example.com/{agent_id}/r"
    config = agents(backends=[{**BACKEND, "url": url}])
    assert config.backends[0].url == url


def test_a_conversations_url_is_a_backend_setting_not_an_agents() -> None:
    backend = {**BACKEND, "conversations_url": CONVERSATIONS}
    config = agents(AGENT, backends=[backend])
    assert (
        resolve(config.agents[0], config.backends[0]).conversations_url == CONVERSATIONS
    )
    with pytest.raises(
        ValueError, match="conversations_url is not a per-agent setting"
    ):
        agents({**AGENT, "conversations_url": CONVERSATIONS})


@pytest.mark.parametrize(
    ("secret", "agent", "backend"),
    [
        ("sk-live-OTHERSECRET", {**AGENT, "backend": "sk-live-OTHERSECRET"}, BACKEND),
        ("sk-live-KEY!", {**AGENT, "params": {"sk-live-KEY!": "x"}}, BACKEND),
    ],
    ids=["backend", "params-key"],
)
def test_a_misplaced_secret_is_never_echoed(
    secret: str, agent: dict[str, Any], backend: dict[str, Any]
) -> None:
    """A secret written where a name goes fails on its pattern, quoting nothing."""
    with pytest.raises(ValueError) as info:
        agents(agent, backends=[backend])
    assert secret not in str(info.value)


def test_a_url_urllib_cannot_parse_fails_without_echoing_it() -> None:
    url = "https://bot:hunter2\uff03@agents.example.com/x"
    with pytest.raises(
        ValueError, match=r"backends\[0\]\.openai_responses\.url"
    ) as info:
        agents(AGENT, backends=[{**BACKEND, "url": url}])
    assert "hunter2" not in str(info.value)


def test_the_example_config_loads() -> None:
    environ = {"ASSISTANT_TOKEN": "a", "OPENAI_API_KEY": "b", "RESEARCHER_KEY": "c"}
    config = load(["--config-file", str(EXAMPLE)], environ)
    assert config.transport == "http"
    assert (config.server.host, config.server.port) == ("0.0.0.0", 8000)
    by_name = {b.name: b for b in config.backends}
    assert set(by_name) == {"n8n", "openai", "kagent", "research-a2a"}
    n8n, openai = by_name["n8n"], by_name["openai"]
    assert n8n.continuity == "conversation"
    assert n8n.auth.token.get_secret_value() == "a"
    assert openai.conversations_url.endswith("/v1/conversations?key={key}")
    assert [(a.namespace, a.name) for a in config.agents] == [
        ("default", "assistant"),
        ("default", "ops"),
        ("default", "researcher"),
        ("kagent", "foo"),
    ]
    resolved = {a.name: resolve(a, by_name[a.backend]) for a in config.agents}
    assert resolved["assistant"].approvals_url.endswith("/abc123/approvals")
    assert resolved["ops"].url.endswith("/def456/responses")
    researcher = resolved["researcher"]
    assert (researcher.model, researcher.body["tools"]) == ("gpt-5", [])
    assert researcher.url.endswith("/v1/responses?key=c")
    assert researcher.conversations_url.endswith("/v1/conversations?key=c")
    assert resolved["foo"].card_url.endswith(
        "/agents/kagent/foo/.well-known/agent-card.json"
    )
    assert config.a2a.public_url == "https://hotline.example.com"


def test_hotline_check_loads_the_example() -> None:
    environ = {"ASSISTANT_TOKEN": "a", "OPENAI_API_KEY": "b", "RESEARCHER_KEY": "c"}
    assert cli(["check", "--config-file", str(EXAMPLE)], environ) == 0


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("foo", "default/foo"),
        ("default/foo", "default/foo"),
        ("ops/foo", "ops/foo"),
        ("a/b/c", "a/b/c"),
        ("", "default/"),
    ],
)
def test_canonical_is_address_joined(value: str, expected: str) -> None:
    assert canonical(value) == expected
    assert canonical(canonical(value)) == expected


def test_display_drops_only_the_default_namespace() -> None:
    assert (display("default", "foo"), display("ops", "foo")) == ("foo", "ops/foo")


# ``tenants`` (TNT-5, CFG-8).


def test_tenants_default_to_every_tenant() -> None:
    assert agents(AGENT).agents[0].tenants is None


async def test_agents_in_follows_tenants() -> None:
    from kubed.hotline.backends import BackendRegistry

    app = create_app(
        {
            "backends": [BACKEND],
            "agents": [
                AGENT,
                {**AGENT, "name": "w", "tenants": ["work"]},
                {**AGENT, "name": "wp", "tenants": ["work", "personal"]},
            ],
        }
    )
    registry = await app.resolve(BackendRegistry)

    def names(tenant: str) -> list[str]:
        return [a.name for a in registry.agents_in(tenant)]

    assert names("work") == ["assistant", "w", "wp"]
    assert names("personal") == ["assistant", "wp"]
    assert names("anything") == ["assistant"]


@pytest.mark.parametrize("bad", [["Work"], ["a:b"], [""], ["work", "x" * 65], "work"])
def test_a_bad_tenant_slug_fails_the_load_naming_the_field(bad: Any) -> None:
    with pytest.raises(ValueError, match=r"agents\[0\]\.tenants"):
        agents({**AGENT, "tenants": bad})


def test_an_empty_tenants_list_fails_the_load() -> None:
    with pytest.raises(ValueError, match=r"agents\[0\]\.tenants"):
        agents({**AGENT, "tenants": []})


@pytest.mark.parametrize("tenants", [[], ["Bad Tenant"]])
def test_a_bad_tenants_list_fails_through_the_env_json(tenants: list[str]) -> None:
    with pytest.raises(ValueError, match=r"agents\[0\]\.tenants"):
        load(
            environ={
                "HOTLINE_BACKENDS": json.dumps([BACKEND]),
                "HOTLINE_AGENTS": json.dumps([{**AGENT, "tenants": tenants}]),
            }
        )


# ``accepts`` (TNT-12, CFG-8).


def test_accepts_default_to_every_caller() -> None:
    assert agents(AGENT).agents[0].accepts is None


def test_accepts_load_as_written() -> None:
    text = "*/cluster-*, ops/a"
    assert agents({**AGENT, "accepts": text}).agents[0].accepts == text
    loaded = load(
        environ={
            "HOTLINE_BACKENDS": json.dumps([BACKEND]),
            "HOTLINE_AGENTS": json.dumps([{**AGENT, "accepts": text}]),
        }
    )
    assert loaded.agents[0].accepts == text


@pytest.mark.parametrize("bad", ["ok,Bad", "r=ops/a", ""])
def test_a_bad_accepts_fails_the_load_naming_the_field(bad: str) -> None:
    with pytest.raises(ValueError, match=r"agents\[0\]\.accepts") as refused:
        agents({**AGENT, "accepts": bad})
    for value in ("Bad", "ops/a"):
        assert value not in str(refused.value)


def test_a_label_item_in_accepts_fails_the_load() -> None:
    expected = r"agents\[0\]\.accepts .*item 2 must be"
    with pytest.raises(ValueError, match=expected) as refused:
        agents({**AGENT, "accepts": "ops/*, label:team=x"})
    assert "team" not in str(refused.value)


def test_the_schema_lists_tenants_on_agents(capsys) -> None:
    assert cli(["schema"], {}) == 0
    entry = json.loads(capsys.readouterr().out)["$defs"]["AgentEntry"]
    tenants = entry["properties"]["tenants"]
    assert "tenants" not in entry.get("required", [])
    listed = next(arm for arm in tenants["anyOf"] if arm.get("type") == "array")
    assert listed["items"]["pattern"] and listed["minItems"] == 1
    on_disk = json.loads(
        (EXAMPLE.parent.parent / "generated" / "config.schema.json").read_text()
    )
    assert "tenants" in on_disk["$defs"]["AgentEntry"]["properties"]


def test_the_example_config_lists_tenants_on_one_agent() -> None:
    config = load(["--config-file", str(EXAMPLE)])
    listed = [a for a in config.agents if a.tenants]
    assert len(listed) == 1 and listed[0].tenants


def test_an_agent_sets_its_own_job_timeout_over_its_backends() -> None:
    config = agents(
        n8n("slow", "a", job_timeout=7200),
        n8n("plain", "b"),
        backends=[{**N8N, "job_timeout": 1800}],
    )
    resolved = {
        agent.name: resolve(agent, config.backends[0]) for agent in config.agents
    }
    assert (resolved["slow"].job_timeout, resolved["plain"].job_timeout) == (7200, 1800)
    assert config.backends[0].job_timeout == 1800
    assert agents(n8n("x", "x"), backends=[N8N]).backends[0].job_timeout == 3600


def test_task_ttl_must_outlast_the_default_job_timeout() -> None:
    with pytest.raises(ValueError) as info:
        agents(
            n8n("a", "a"),
            backends=[N8N],
            hub={"task_ttl": 3600},
            mail={"answer_timeout": 60},
        )
    assert str(info.value).endswith(
        "hub.task_ttl must be greater than every job_timeout"
    )


def test_an_agents_job_timeout_must_be_under_the_default_task_ttl() -> None:
    with pytest.raises(
        ValueError, match=r"hub\.task_ttl must be greater than every job_timeout"
    ):
        agents(n8n("a", "a", job_timeout=90000), backends=[N8N])


def test_an_events_secret_that_is_not_base64_fails_without_quoting_it() -> None:
    with pytest.raises(
        ValueError, match="events_secret is not a Standard Webhooks"
    ) as i:
        agents(backends=[{**N8N, "events_secret": "not*base64-s3cr3t!"}])
    assert "s3cr3t" not in str(i.value)
