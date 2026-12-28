"""The ``catalogs`` config (CFG-24) and the whole-URL placeholder (CFG-3, BCK-27)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from kubed.mcp import ConfigError

from kubed.hotline.backends import resolve
from kubed.hotline.backends.registry import UNREAD_URL
from kubed.hotline.config import execution_ttl, job_timeouts
from kubed.hotline.main import create_app
from tests.fakes import load_file

pytestmark = pytest.mark.unit

CATALOG_URL = "https://agents.example.com/.well-known/ai-catalog.json"
TOKEN = "sk-catalog-token"

RESEARCH_A2A: dict[str, Any] = {
    "name": "research-a2a",
    "kind": "a2a",
    "card_url": "{card}",
}

CATALOG: dict[str, Any] = {
    "name": "research",
    "url": CATALOG_URL,
    "backend": "research-a2a",
}

CARD = "https://agents.example.com/a/card.json"

CARDED: dict[str, Any] = {
    "name": "carded",
    "description": "An agent found by its whole card URL.",
    "backend": "research-a2a",
    "params": {"card": CARD},
}


def loaded(*catalogs: dict[str, Any], **sections: Any) -> Any:
    """The config of a server with ``research-a2a`` and ``catalogs``, given in code."""
    config = {"backends": [RESEARCH_A2A], "catalogs": list(catalogs), **sections}
    return create_app(config).config


def refusal(*catalogs: dict[str, Any], **sections: Any) -> str:
    with pytest.raises(ValueError) as info:
        loaded(*catalogs, **sections)
    return str(info.value)


def test_a_catalog_loads_with_its_defaults() -> None:
    (catalog,) = loaded(CATALOG).catalogs
    assert (catalog.every, catalog.networks, catalog.sender) == (300, [], False)
    assert (catalog.tenants, catalog.auth.type) == (None, "none")
    assert catalog.selection.items is None


def test_catalogs_come_from_the_environment(tmp_path) -> None:
    text = json.dumps({"backends": [RESEARCH_A2A]})
    config = load_file(tmp_path, text, HOTLINE_CATALOGS=json.dumps([CATALOG])).config
    assert [catalog.name for catalog in config.catalogs] == ["research"]


@pytest.mark.parametrize(
    "using",
    [{"catalogs": [CATALOG]}, {"agents": [CARDED]}],
    ids=["a-catalog", "an-agent"],
)
def test_a_job_timeout_holds_for_a_catalogs_agents(using: dict[str, Any]) -> None:
    """CFG-5, CFG-15: as for a configured agent, whichever uses the entry."""

    def of(job_timeout: int) -> Any:
        entry = {**RESEARCH_A2A, "job_timeout": job_timeout}
        return create_app({"backends": [entry], **using}).config

    config = of(10800)
    assert execution_ttl(config.hub, config.mail, job_timeouts(config)) == 14400
    with pytest.raises(ValueError, match="must be greater than every job_timeout"):
        of(200_000)


def test_an_entry_nothing_uses_limits_nothing() -> None:
    unused = {**RESEARCH_A2A, "job_timeout": 200_000}
    assert job_timeouts(create_app({"backends": [unused]}).config) == []


def test_every_is_at_least_30() -> None:
    assert "every" in refusal({**CATALOG, "every": 29})
    assert loaded({**CATALOG, "every": 30}).catalogs[0].every == 30


@pytest.mark.parametrize(
    "url",
    [
        "http://agents.example.com/x",
        "https://u:p@agents.example.com/x",
        "https://{host}/x",
        "/x",
    ],
)
def test_a_catalog_url_must_be_https_with_no_userinfo_or_placeholder(url: str) -> None:
    text = refusal({**CATALOG, "url": url})
    assert "catalogs[0].url" in text
    assert url not in text and "u:p" not in text


@pytest.mark.parametrize(
    "url",
    [
        "https://agents.example.com:abc/x",
        "https://agents.example.com:99999/x",
        # An unescaped "/" in a password hides its "@" from the userinfo check.
        "https://bob:hunter2/tail@agents.example.com/c.json",
        "https://agents.example.com/x\n",
        "https://agents.example.com/a b",
        "https://999.1.1.1/",
        "https://xn--bcher-kva..example/c",
        "https://agents.example.com/" + "a" * 70_000,
    ],
    ids=["port", "range", "password", "newline", "space", "ip", "idn", "long"],
)
def test_a_catalog_url_no_client_takes_fails_the_load(url: str) -> None:
    """CFG-24: here, and not with a traceback as the server starts."""
    text = refusal({**CATALOG, "url": url})
    assert "catalogs[0].url" in text and "must be an https URL" in text
    for part in ("example", "hunter2", "abc", "99999", "999.1"):
        assert part not in text


@pytest.mark.parametrize("agents", ["a=research/x", "label:x", "research/x@sub.client"])
def test_a_catalogs_agents_take_no_alias_label_or_full_address(agents: str) -> None:
    text = refusal({**CATALOG, "agents": agents})
    assert "item 1" in text and agents not in text


@pytest.mark.parametrize(
    "change", [{"name": "Research"}, {"tenants": []}, {"tenants": ["Not A Slug"]}]
)
def test_a_catalogs_name_and_tenants_are_slugs(change: dict[str, Any]) -> None:
    field = next(iter(change))
    assert f"catalogs[0].{field}" in refusal({**CATALOG, **change})


def test_a_bad_network_fails_quoting_nothing() -> None:
    text = refusal({**CATALOG, "networks": ["10.0.0.0/8", "not-a-net"]})
    assert "catalogs[0].networks[1]" in text and "not-a-net" not in text


TOKENED = {**CATALOG, "auth": {"type": "bearer", "token": TOKEN}}


@pytest.mark.parametrize(
    ("sections", "expected"),
    [
        (
            {"catalogs": [CATALOG, TOKENED]},
            "catalogs[1] has the name of catalogs[0]",
        ),
        (
            {"catalogs": [{**TOKENED, "name": "default"}]},
            "catalogs[0] can't be named default",
        ),
        (
            {"catalogs": [TOKENED], "agents": [{**CARDED, "namespace": "research"}]},
            "catalogs[0] is named for the namespace of a configured agent",
        ),
        (
            {
                "catalogs": [TOKENED],
                "notifiers": [
                    {
                        "kind": "webhook",
                        "url": "https://hooks.example.com/x",
                        "addresses": "ops/*, research/x",
                    }
                ],
            },
            "notifiers[0].addresses item 2 names an address in the namespace of "
            "catalogs[0]",
        ),
        (
            {"catalogs": [{**TOKENED, "backend": "nope"}]},
            "catalogs[0].backend names no backends entry",
        ),
        (
            {
                "catalogs": [{**TOKENED, "backend": "main"}],
                "backends": [
                    RESEARCH_A2A,
                    {
                        "name": "main",
                        "kind": "openai_responses",
                        "url": "https://agents.example.com/responses",
                    },
                ],
            },
            "catalogs[0].backend names a backend whose kind is not a2a",
        ),
        (
            {
                "catalogs": [TOKENED],
                "backends": [
                    {**RESEARCH_A2A, "card_url": "https://agents.example.com/{name}"}
                ],
            },
            'catalogs[0].backend\'s card_url must be "{card}"',
        ),
    ],
    ids=[
        "two-names",
        "default",
        "agent-namespace",
        "notifier-item",
        "unknown-backend",
        "not-a2a",
        "card-url",
    ],
)
def test_the_load_refuses_what_cfg_24_lists(
    sections: dict[str, Any], expected: str
) -> None:
    text = refusal(**{"backends": [RESEARCH_A2A], **sections})
    assert expected in text
    assert CATALOG_URL not in text and TOKEN not in text


def test_a_whole_url_placeholder_loads_and_resolves() -> None:
    config = loaded(agents=[CARDED])
    assert resolve(config.agents[0], config.backends[0]).card_url == CARD


def test_a_whole_url_placeholder_from_a_reference_loads_unread(tmp_path) -> None:
    agent = {**CARDED, "params": {"card": "env://CARD"}}
    text = json.dumps({"backends": [RESEARCH_A2A], "agents": [agent]})
    config = load_file(tmp_path, text).config
    resolved = resolve(config.agents[0], config.backends[0], read=False)
    assert resolved.card_url == UNREAD_URL


def test_a_placeholder_and_a_newline_is_no_whole_placeholder() -> None:
    text = refusal(backends=[{**RESEARCH_A2A, "card_url": "{card}\n"}])
    assert "card_url" in text


@pytest.mark.parametrize("card", ["not-a-url", "{x}"])
def test_a_whole_url_placeholder_with_a_bad_literal_fails_naming_the_agent(
    card: str,
) -> None:
    with pytest.raises(ConfigError) as info:
        loaded(agents=[{**CARDED, "params": {"card": card}}])
    text = str(info.value)
    assert "agent carded" in text and "card_url" in text
    assert card not in text
