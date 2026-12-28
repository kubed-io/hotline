"""The live models: a source, and a live agent's text as a stranger's (BCK-39)."""

from __future__ import annotations

import logging

import pytest
from pydantic import SecretStr, ValidationError

from kubed.hotline.backends import AgentEntry, BackendConfig, BackendRegistry, discover
from kubed.hotline.backends.live import LiveAgent, LiveSource, LiveSources, entry_of
from kubed.hotline.backends.openai_responses import (
    OpenAIResponsesBackend,
    OpenAIResponsesConfig,
)
from kubed.hotline.backends.outbound import Origin
from kubed.hotline.backends.registry import resolve
from kubed.hotline.main import create_app
from kubed.hotline.notifiers import NotifierRegistry
from tests.conftest import covering

pytestmark = pytest.mark.unit


def agent(**fields: object) -> LiveAgent:
    return LiveAgent.model_validate({"name": "x", "backend": "llm", **fields})


def test_a_strangers_text_is_stripped_and_cut():
    assert agent(title="a\x07b" + "c" * 300).title == "ab" + "c" * 198
    assert agent(description="x\ny").description == "x y"
    assert len(agent(description="d" * 1500).description) == 1000


def test_skills_and_tags_are_cut():
    skill = {
        "id": "i" * 300,
        "name": "n" * 300,
        "description": "d" * 1500,
        "tags": {f"t{i}\x07" + "g" * 300 for i in range(25)},
    }
    kept = agent(skills=(dict(skill) for _ in range(25))).skills
    assert len(kept) == 20
    assert len(kept[0].tags) == 20
    assert all(tag.startswith("t") and len(tag) <= 200 for tag in kept[0].tags)
    assert not any("\x07" in tag for tag in kept[0].tags)
    assert len(kept[0].id) == 200
    assert len(kept[0].name) == 200
    assert len(kept[0].description) == 1000


def test_a_title_of_control_characters_is_none():
    assert agent(title="\x01\x02").title is None


def test_a_name_must_be_a_slug():
    with pytest.raises(ValidationError):
        agent(name="Not A Slug")
    with pytest.raises(ValidationError):
        agent(backend="a b")


def test_params_are_plain_text():
    with pytest.raises(ValidationError):
        agent(params={"host": SecretStr("x")})
    with pytest.raises(ValidationError) as bad:
        agent(params={"k\x07": "v"})
    assert "k\x07" not in str(bad.value)
    assert agent(params={"host": "env://HOME"}).params == {"host": "env://HOME"}


def test_sources_refuse_a_shared_name_or_namespace():
    with pytest.raises(ValueError, match="cat"):
        LiveSources(
            (
                LiveSource("cat", "cat-ns", None, ()),
                LiveSource("cat", "other", None, ()),
            )
        )
    with pytest.raises(ValueError, match="ns"):
        LiveSources((LiveSource("a", "ns", None, ()), LiveSource("b", "ns", None, ())))


def test_a_source_never_claims_default():
    with pytest.raises(ValueError):
        LiveSource("cat", "default", None, ())


def test_a_source_has_tenants_or_none():
    with pytest.raises(ValueError):
        LiveSource("cat", "cat", (), ())


def test_an_entry_takes_the_sources_namespace_and_tenants():
    entry = entry_of(
        LiveSource("cat", "cat", ("acme",), ()), LiveAgent(name="x", backend="llm")
    )
    assert entry.namespace == "cat"
    assert entry.tenants == ["acme"]
    assert entry.enabled
    assert entry.accepts is None
    assert entry.title == "x"


ORIGINS = (Origin("https", "api.example.com", 443),)


def llm() -> OpenAIResponsesConfig:
    return OpenAIResponsesConfig.model_validate(
        {"name": "llm", "kind": "openai_responses", "url": "https://{host}/v1"}
    )


def registry(
    source: LiveSource | None = None, agents: list[AgentEntry] | None = None
) -> BackendRegistry:
    async def build(cls):
        raise AssertionError("nothing is built")

    given = (
        agents
        if agents is not None
        else [
            AgentEntry(
                name="assistant",
                description="d",
                backend="llm",
                params={"host": "a.example.com"},
            )
        ]
    )
    return BackendRegistry(
        [llm()],
        given,
        discover(),
        build,
        LiveSources((source or LiveSource("cat", "cat", None, ORIGINS),)),
    )


def live(**fields: object) -> LiveAgent:
    return LiveAgent.model_validate(
        {"name": "x", "backend": "llm", "params": {"host": "api.example.com"}, **fields}
    )


def test_a_live_agent_is_looked_up_as_a_configured_one():
    reg = registry()
    reg.replace_live("cat", [live()])

    assert reg.kind("x", "cat") is OpenAIResponsesBackend
    assert reg.is_resolved("x", "cat")
    assert reg.resolved("x", "cat").name == "x"
    names = [(e.namespace, e.name) for e in reg.agents_in("default")]
    assert names == [("default", "assistant"), ("cat", "x")]
    assert [e.name for e in reg.agents] == ["assistant"]


def test_a_live_agent_is_in_its_sources_tenants_only():
    reg = registry(LiveSource("cat", "cat", ("acme",), ORIGINS))
    reg.replace_live("cat", [live()])

    assert [e.name for e in reg.agents_in("default")] == ["assistant"]
    assert [e.name for e in reg.agents_in("acme")] == ["assistant", "x"]


def test_a_replaced_set_drops_who_left():
    reg = registry()
    reg.replace_live("cat", [live()])
    reg.replace_live("cat", [])

    with pytest.raises(KeyError):
        reg.resolved("x", "cat")
    assert [e.name for e in reg.agents_in("default")] == ["assistant"]


def test_an_agent_on_an_unknown_backend_is_left_out_once(caplog):
    reg = registry()
    stray = live(backend="nowhere")
    with caplog.at_level(logging.WARNING):
        reg.replace_live("cat", [stray])
        first = [r for r in caplog.records if r.levelno == logging.WARNING]
        caplog.clear()
        reg.replace_live("cat", [stray])

    assert len(first) == 1
    assert first[0].args == ("cat", "x")
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]
    with pytest.raises(KeyError):
        reg.kind("x", "cat")


def test_a_failed_resolution_is_left_out(caplog):
    reg = registry()
    with caplog.at_level(logging.WARNING):
        reg.replace_live(
            "cat", [live(params={"host": "h.example.com", "sekret": "s3cr3t-value"})]
        )

    records = [r for r in caplog.records if r.levelno == logging.WARNING]
    warnings = [r.getMessage() for r in records]
    assert len(warnings) == 1
    assert records[0].args == ("cat", "x")
    assert "s3cr3t-value" not in warnings[0] and "sekret" not in warnings[0]
    assert "h.example.com" not in warnings[0]
    with pytest.raises(KeyError):
        reg.resolved("x", "cat")


def test_a_live_agents_origins_are_its_sources():
    reg = registry()
    reg.replace_live("cat", [live(params={"host": "evil.example.net"})])

    got = reg.resolved("x", "cat")
    assert got.origins == (Origin("https", "api.example.com", 443),)
    assert got.url == "https://evil.example.net/v1"


def test_a_reference_in_params_is_text(caplog):
    reg = registry()
    with caplog.at_level(logging.WARNING):
        reg.replace_live("cat", [live(params={"host": "env://HOME"})])

    assert reg.resolved("x", "cat").url == "https://env://HOME/v1"
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_a_configured_agent_has_no_origins():
    reg = registry()
    assert reg.resolved("assistant").origins is None
    entry = AgentEntry(
        name="a", description="d", backend="llm", params={"host": "h.example.com"}
    )
    assert resolve(entry, llm(), discover()).origins is None


def test_origins_are_refused_on_a_backends_entry():
    with pytest.raises(ValidationError, match="origins is an agent's"):
        BackendConfig.model_validate(
            {"name": "b", "kind": "x", "origins": [("https", "a.example.com", 443)]}
        )


def test_a_source_may_not_claim_a_configured_namespace():
    ops = AgentEntry(
        name="a",
        description="d",
        namespace="ops",
        backend="llm",
        params={"host": "h.example.com"},
    )
    with pytest.raises(ValueError, match="ops") as bad:
        registry(LiveSource("cat", "ops", None, ORIGINS), [ops])
    assert "h.example.com" not in str(bad.value)


def test_claimed_and_has_no_inbox():
    reg = registry()

    assert reg.claimed == {"cat"}
    assert reg.has_no_inbox("cat/anything")
    assert reg.has_no_inbox("default/assistant")
    assert not reg.has_no_inbox("default/alice")


async def test_the_container_hands_the_sources_on():
    app = create_app(
        {
            "backends": [
                {
                    "name": "llm",
                    "kind": "openai_responses",
                    "url": "https://x.example.com/v1",
                }
            ],
            "agents": [],
            "notifiers": covering("cat", "web"),
        }
    )
    app.override(LiveSources, LiveSources((LiveSource("cat", "cat", None, ORIGINS),)))

    assert (await app.resolve(BackendRegistry)).claimed == {"cat"}
    notifiers = await app.resolve(NotifierRegistry)
    assert not notifiers.covers("cat", "x")
    assert notifiers.covers("web", "x")
