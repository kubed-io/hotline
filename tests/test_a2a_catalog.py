"""The AI Catalog (A2A-24) and its identifiers (A2A-25)."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx2
import pytest
from kubed.mcp import QuickMCP

from kubed.hotline.a2a.mapping import catalog_of, identifier_of
from kubed.hotline.domain import DEFAULT_TENANT, AgentCard
from kubed.hotline.hub import Inboxes
from kubed.hotline.main import create_app
from tests.conftest import AGENTS, BACKENDS

pytestmark = pytest.mark.unit

HUB = "https://hub.example.com"
ENTRY_KEYS = {"identifier", "type", "url", "displayName", "description"}
CATALOG = "/.well-known/ai-catalog.json"
OPS_A = {"name": "a", "namespace": "ops", "description": "Runs ops.", "backend": "main"}
BILLING = {
    "name": "billing",
    "namespace": "ops",
    "description": "Bills.",
    "backend": "main",
    "tenants": ["acme"],
}
# assistant; reviewer, disabled; ops/a; and ops/billing, in acme only.
ROSTER = [*AGENTS, OPS_A, BILLING]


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


# --- The route (A2A-24) ---


async def app_of(agents: list[dict[str, Any]] = ROSTER, **a2a: Any) -> QuickMCP:
    """The app, with ``docs``'s inbox live in ``default``, so its card is online: an
    inbox the catalog leaves out all the same."""
    app = create_app({"backends": BACKENDS, "agents": agents, "a2a": a2a})
    inboxes = await app.resolve(Inboxes)
    await inboxes.touch(DEFAULT_TENANT, "docs")
    await inboxes.read(DEFAULT_TENANT, "docs")
    return app


def client(app: QuickMCP) -> httpx2.AsyncClient:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    return httpx2.AsyncClient(transport=transport, base_url="http://test")


async def get(app: QuickMCP, path: str = CATALOG, **headers: str) -> httpx2.Response:
    async with client(app) as http:
        return await http.get(path, headers=headers)


def identifiers(answer: httpx2.Response) -> list[str]:
    return [entry["identifier"] for entry in answer.json()["entries"]]


async def test_the_catalog_lists_the_tenants_online_configured_agents() -> None:
    answer = await get(await app_of())
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("application/ai-catalog+json")
    body = answer.json()
    assert body["specVersion"] == "0.9"
    assert identifiers(answer) == [
        "urn:air:test:default/assistant:a2a",
        "urn:air:test:ops/a:a2a",
    ]
    assert body["entries"][0] == {
        "identifier": "urn:air:test:default/assistant:a2a",
        "type": "application/a2a-agent-card+json",
        "url": "http://test/agents/default/assistant/.well-known/agent-card.json",
        "displayName": "assistant",
        "description": "A general assistant.",
    }


@pytest.mark.parametrize(
    ("path", "headers"),
    [(f"{CATALOG}?tenant=acme", {}), (CATALOG, {"Hotline-Tenant": "acme"})],
    ids=["query", "header"],
)
async def test_a_tenants_catalog(path: str, headers: dict[str, str]) -> None:
    answer = await get(await app_of(), path, **headers)
    assert identifiers(answer) == [
        "urn:air:test:acme/default/assistant:a2a",
        "urn:air:test:acme/ops/a:a2a",
        "urn:air:test:acme/ops/billing:a2a",
    ]
    assert all(e["url"].endswith("?tenant=acme") for e in answer.json()["entries"])


async def test_each_entry_url_is_its_card() -> None:
    app = await app_of()
    async with client(app) as http:
        for tenant in ("default", "acme"):
            catalog = await http.get(f"{CATALOG}?tenant={tenant}")
            for entry in catalog.json()["entries"]:
                # The url alone, with no tenant header.
                card = await http.get(entry["url"])
                assert card.status_code == 200
                assert card.json()["name"] == entry["displayName"]
                if tenant == "acme":
                    assert card.json()["supportedInterfaces"][0]["tenant"] == "acme"


async def test_a_tenant_with_no_agent_has_no_entries() -> None:
    elsewhere = [{**agent, "tenants": ["acme"]} for agent in ROSTER]
    answer = await get(await app_of(elsewhere))
    assert answer.json() == {"specVersion": "0.9", "entries": []}


async def test_a_bad_tenant_is_a_400() -> None:
    app = await app_of()
    for answer in (
        await get(app, **{"Hotline-Tenant": "Not A Slug"}),
        await get(app, f"{CATALOG}?tenant=Not%20A%20Slug"),
    ):
        assert answer.status_code == 400
        assert answer.json()["error"] == "invalid_request"
        assert "Not A Slug" not in answer.text


async def test_the_catalog_names_no_backend() -> None:
    answer = await get(await app_of())
    for word in ("openai_responses", "agents.example.com", "backend"):
        assert word not in answer.text
    assert all(set(e) == ENTRY_KEYS for e in answer.json()["entries"])


async def test_the_catalog_follows_the_public_url() -> None:
    app = await app_of(public_url="https://Hub.Example.com:8443/hotline/")
    first = (await get(app)).json()["entries"][0]
    assert first["url"] == (
        "https://Hub.Example.com:8443/hotline/agents/default/assistant"
        "/.well-known/agent-card.json"
    )
    assert first["identifier"] == "urn:air:hub.example.com:default/assistant:a2a"
