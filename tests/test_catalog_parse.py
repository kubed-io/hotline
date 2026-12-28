"""A catalog's document, entries and names (BCK-40), parsed into live agents."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kubed.hotline.backends.catalog import (
    ENTRIES_MAX,
    CatalogEntry,
    CatalogRead,
    CatalogUnread,
    parse_catalog,
)
from kubed.hotline.backends.live import LiveAgent
from kubed.hotline.hub import records

pytestmark = pytest.mark.unit

A2A = "application/a2a-agent-card+json"
URL = "https://agents.example.com/agents/default/x/.well-known/agent-card.json"


def card(identifier: str | None = None, url: str = URL, **more: Any) -> dict:
    """An A2A entry, ``identifier`` left out when None."""
    named = {} if identifier is None else {"identifier": identifier}
    return {**named, "type": A2A, "url": url, **more}


def parse(body: bytes, agents: str | None = None) -> CatalogRead:
    """``body`` as the catalog ``research``, on the backend ``research-a2a``."""
    catalog = CatalogEntry(
        name="research",
        url="https://agents.example.com/.well-known/ai-catalog.json",
        backend="research-a2a",
        agents=agents,
    )
    return parse_catalog(body, catalog)


def read(*entries: Any, agents: str | None = None) -> CatalogRead:
    body = {"specVersion": "0.9", "entries": list(entries)}
    return parse(json.dumps(body).encode(), agents)


def names(parsed: CatalogRead) -> list[str]:
    return [agent.name for agent in parsed.agents]


def test_hotlines_own_form_names_by_identifier() -> None:
    other = "https://h.example.com/agents/acme/bubbles/.well-known/agent-card.json"
    parsed = read(
        card(
            "urn:air:hotline.example.com:default/bubbles:a2a",
            displayName="Bubbles",
            description="Blows bubbles.",
        ),
        card("urn:air:hotline.example.com:acme/default/bubbles-2:a2a", url=other),
    )
    assert parsed.agents == (
        LiveAgent(
            name="bubbles",
            title="Bubbles",
            description="Blows bubbles.",
            backend="research-a2a",
            params={"card": URL},
        ),
        LiveAgent(name="bubbles-2", backend="research-a2a", params={"card": other}),
    )
    assert parsed.skipped == {}


@pytest.mark.parametrize(
    "entry, name",
    [
        ({"identifier": "id-1", "displayName": " Code  Review!! "}, "code-review"),
        ({"displayName": "x" * 62 + " " + "y" * 37}, "x" * 62),
        # An identifier with no name part, or an empty segment: the display name.
        ({"identifier": "urn:air:example.com", "displayName": "Otter"}, "otter"),
        ({"identifier": "urn:air:h:team/:a2a", "displayName": "Otter"}, "otter"),
    ],
)
def test_names_are_slugged(entry: dict, name: str) -> None:
    assert names(read(card(**entry))) == [name]


def test_text_is_cleaned_cut_or_left_out() -> None:
    parsed = read(
        card("urn:air:h:x:a2a", displayName=5, description=["x"]),
        card(
            "urn:air:h:y:a2a",
            displayName="\ud800Bub\u200bbles",
            description="d" * 1500,
        ),
    )
    assert [(agent.title, agent.description) for agent in parsed.agents] == [
        (None, ""),
        ("Bubbles", "d" * 1000),
    ]


def test_only_a2a_cards_of_the_ai_catalog_example_are_taken() -> None:
    """AI Catalog 0.9's own four-entry example, and three entries no object."""
    parsed = read(
        {
            "identifier": "urn:air:example.com:code-review:skill",
            "displayName": "Code Review Assistant",
            "type": "application/agent-skills+zip",
            "url": "https://skills.example.com/code-review/skill.zip",
        },
        {
            "identifier": "urn:air:example.com:weather:mcp",
            "type": "application/mcp-server-card+json",
            "url": "https://api.example.com/mcp/server-card",
        },
        {
            "identifier": "urn:air:example.com:research:a2a",
            "type": A2A,
            "url": "https://agents.example.com/researchAssistant",
        },
        {
            "identifier": "urn:air:example.com:productivity-plugin:plugin",
            "displayName": "Productivity Plugin",
            "type": "application/agent-plugins+zip",
            "url": "https://plugins.example.com/productivity.zip",
        },
        "x",
        5,
        None,
    )
    assert names(parsed) == ["research"]
    assert parsed.skipped == {"type": 6}


@pytest.mark.parametrize(
    "entry, reason",
    [
        (card("urn:air:h:x:a2a", url="http://agents.example.com/x"), "url"),
        (card("urn:air:h:x:a2a", url="https://u:p@agents.example.com/x"), "url"),
        (card("urn:air:h:x:a2a", url="https:///x"), "url"),
        # A URL a live agent's params would clean, so another one.
        (card("urn:air:h:x:a2a", url="https://agents.example.com/a\u200bb"), "url"),
        # A host whose IDN label the client can't read.
        (card("urn:air:h:x:a2a", url="https://xn--bcher-kva..example/c"), "url"),
        (card("did:web:example.com"), "name"),
        (card(displayName="!!!"), "name"),
    ],
)
def test_an_entry_is_skipped(entry: dict, reason: str) -> None:
    parsed = read(entry)
    assert (parsed.agents, parsed.skipped) == ((), {reason: 1})


@pytest.mark.parametrize(
    "first, second",
    [
        # Two versions of one agent, as AI Catalog's own example lists it.
        ("urn:air:acme.com:finance:agent", "urn:air:acme.com:finance:agent"),
        # Another Hotline's two namespaces.
        ("urn:air:h:default/x:a2a", "urn:air:h:team/x:a2a"),
    ],
)
def test_a_name_taken_twice_keeps_the_first(first: str, second: str) -> None:
    parsed = read(card(first), card(second, url=URL + "?v=2"))
    assert [agent.params["card"] for agent in parsed.agents] == [URL]
    assert parsed.skipped == {"taken": 1}


def test_the_agents_selection_filters() -> None:
    parsed = read(
        card("urn:air:h:default/alpha:a2a"),
        card("urn:air:h:default/bubbles:a2a"),
        agents="research/b*",
    )
    assert names(parsed) == ["bubbles"]
    assert parsed.skipped == {"unselected": 1}


def test_at_most_500_entries_are_read_in_order() -> None:
    parsed = read(*(card(f"urn:air:h:a{i}:a2a") for i in range(600)))
    assert names(parsed) == [f"a{i}" for i in range(500)]
    assert parsed.skipped == {"over": 100}
    assert ENTRIES_MAX == records.LIVE_MAX


@pytest.mark.parametrize(
    "body, kind",
    [
        (b"<html>", "NotJson"),
        (b"[" * 100_000, "NotJson"),
        (b"[]", "NotACatalog"),
        (b'{"specVersion": "v1", "entries": []}', "NotACatalog"),
        (b'{"specVersion": "0.9", "entries": {}}', "NotACatalog"),
    ],
)
def test_what_is_not_a_catalog_is_refused(body: bytes, kind: str) -> None:
    with pytest.raises(CatalogUnread) as refused:
        parse(body)
    assert refused.value.kind == kind


def test_members_it_does_not_know_are_ignored() -> None:
    parsed = parse(b'{"specVersion": "1.2", "entries": [], "host": {}}')
    assert (parsed.agents, parsed.skipped) == ((), {})
