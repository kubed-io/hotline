"""The AI Catalog (A2A-24) and its identifiers (A2A-25)."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from kubed.hotline.a2a.mapping import catalog_of, identifier_of
from kubed.hotline.domain import AgentCard

pytestmark = pytest.mark.unit

HUB = "https://hub.example.com"
ENTRY_KEYS = {"identifier", "type", "url", "displayName", "description"}


def card(name: str, namespace: str = "default", **fields: Any) -> AgentCard:
    given = {
        "title": name.title(),
        "description": f"Is {name}.",
        "kind": "openai_responses",
        "status": "online",
        "skills": [],
        **fields,
    }
    return AgentCard(namespace=namespace, name=name, **given)


BUBBLES = card("bubbles", title="Bubbles", description="Blows bubbles.")


def dump(cards: list[AgentCard], tenant: str = "default") -> dict[str, Any]:
    catalog = catalog_of(cards, base_url=HUB, tenant=tenant)
    return catalog.model_dump(mode="json", by_alias=True, exclude_none=True)


def test_an_identifier_in_default() -> None:
    assert (
        identifier_of(HUB, "default", "default", "bubbles")
        == "urn:air:hub.example.com:default/bubbles:a2a"
    )


def test_an_identifier_outside_default_names_its_tenant() -> None:
    assert (
        identifier_of(HUB, "acme", "ops", "a")
        == "urn:air:hub.example.com:acme/ops/a:a2a"
    )
    assert identifier_of(HUB, "default", "ops", "a") != identifier_of(
        HUB, "acme", "ops", "a"
    )


def test_the_publisher_is_the_lowercased_host_without_its_port() -> None:
    assert (
        identifier_of("http://Hub.Example.COM:8443/hotline", "default", "ops", "a")
        == "urn:air:hub.example.com:ops/a:a2a"
    )


@pytest.mark.parametrize(
    "base",
    [
        "https://[2001:db8::1]",
        "https://[2001:DB8::1]:8443",
        "https://[2001:db8::1]:8443/hotline",
    ],
)
def test_an_ipv6_host_writes_its_colons_as_hyphens(base: str) -> None:
    assert (
        identifier_of(base, "default", "default", "bubbles")
        == "urn:air:2001-db8--1:default/bubbles:a2a"
    )


def test_an_entry() -> None:
    assert dump([BUBBLES]) == {
        "specVersion": "0.9",
        "entries": [
            {
                "identifier": "urn:air:hub.example.com:default/bubbles:a2a",
                "type": "application/a2a-agent-card+json",
                "url": (
                    "https://hub.example.com/agents/default/bubbles"
                    "/.well-known/agent-card.json"
                ),
                "displayName": "Bubbles",
                "description": "Blows bubbles.",
            }
        ],
    }


def test_an_entry_outside_default_links_its_tenants_card() -> None:
    (entry,) = dump([BUBBLES], tenant="acme")["entries"]
    assert entry["url"] == (
        "https://hub.example.com/agents/default/bubbles/.well-known/agent-card.json"
        "?tenant=acme"
    )


def test_an_identifier_ignores_what_the_agent_says_and_runs_on() -> None:
    other = card(
        "bubbles",
        title="Soap",
        description="Something else.",
        kind="another_backend",
        skills=[{"id": "s", "name": "S", "description": "A skill."}],
    )
    for tenant in ("default", "acme"):
        ids = [e["identifier"] for e in dump([BUBBLES, other], tenant)["entries"]]
        assert ids[0] == ids[1]


def test_the_order_is_the_cards_and_no_card_is_none() -> None:
    cards = [card("c"), card("a", "ops"), card("b")]
    assert [e["displayName"] for e in dump(cards)["entries"]] == ["C", "A", "B"]
    assert dump([]) == {"specVersion": "0.9", "entries": []}


def test_the_catalog_keeps_the_specs_musts() -> None:
    body = dump([BUBBLES, card("a", "ops"), card("b", "ops")])
    assert re.fullmatch(r"\d+\.\d+", body["specVersion"])
    for entry in body["entries"]:
        assert entry["identifier"] and entry["type"]
        assert ("url" in entry) != ("data" in entry)
        assert set(entry) == ENTRY_KEYS
    identifiers = [e["identifier"] for e in body["entries"]]
    assert len(set(identifiers)) == len(identifiers) == 3
    json.dumps(body, allow_nan=False)
