"""The Agent Cards: one per agent, the default agent's at the root, and
``a2a://agents/{namespace}/{name}`` (A2A-2, A2A-5, A2A-6, MCP-19), and that a
multi-slash address reaches nothing."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from kubed.mcp import QuickMCP
from kubed.mcp.protocol import INVALID_PARAMS, MCPError

from kubed.hotline.config import address
from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Directory, Inboxes
from kubed.hotline.main import create_app
from kubed.hotline.names import package_version
from tests.conftest import AGENTS, BACKENDS

pytestmark = pytest.mark.unit

PUBLIC = "https://hub.example.com"
OPS_A = {"name": "a", "namespace": "ops", "description": "Runs ops.", "backend": "main"}
ROSTER = [*AGENTS, OPS_A]
NO_AGENT = {"error": "not_found", "detail": "No such agent, or it is disabled."}
NO_DEFAULT = {"error": "not_found", "detail": "No default agent."}


def app_of(agents: list[dict[str, Any]] = ROSTER, **a2a: Any) -> QuickMCP:
    return create_app({"backends": BACKENDS, "agents": agents, "a2a": a2a})


def client(app: QuickMCP) -> httpx2.AsyncClient:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    return httpx2.AsyncClient(transport=transport, base_url="http://test")


def card_path(address: str) -> str:
    return f"/agents/{address}/.well-known/agent-card.json"


def expected(url: str) -> dict[str, Any]:
    return {
        "name": "assistant",
        "description": "A general assistant.",
        "version": package_version(),
        "supportedInterfaces": [
            {
                "url": url,
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            }
        ],
        "capabilities": {"streaming": True, "pushNotifications": False},
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": [
            {
                "id": "default",
                "name": "assistant",
                "description": "A general assistant.",
                "tags": [],
            }
        ],
    }


async def get_card(app: QuickMCP, path: str) -> httpx2.Response:
    async with client(app) as http:
        return await http.get(path)


async def read_card(app: QuickMCP, uri: str) -> dict[str, Any]:
    async with Client(app.server) as mcp:
        contents = await mcp.read_resource(uri)
    return json.loads(contents[0].text)


@asynccontextmanager
async def over_http(app: QuickMCP, headers: dict[str, str]) -> AsyncIterator[Client]:
    """A client of ``app`` over in-process HTTP, sending ``headers``."""
    asgi = app.server.http_app()

    def factory(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=asgi), **kwargs)

    transport = StreamableHttpTransport(
        "http://test/mcp", headers=headers, httpx_client_factory=factory
    )
    async with asgi.router.lifespan_context(asgi), Client(transport) as c:
        yield c


# --- The HTTP cards (A2A-2, A2A-5) ---


async def test_a_card_has_every_field_a2a_requires() -> None:
    answer = await get_card(app_of(public_url=PUBLIC), card_path("assistant"))
    assert answer.status_code == 200
    assert answer.json() == expected(f"{PUBLIC}/agents/default/assistant/a2a")


async def test_the_namespaced_card_is_the_same() -> None:
    app = app_of(public_url=PUBLIC)
    bare = await get_card(app, card_path("assistant"))
    namespaced = await get_card(app, card_path("default/assistant"))
    assert namespaced.status_code == 200
    assert namespaced.json() == bare.json()

    ops = await get_card(app, card_path("ops/a"))
    assert ops.status_code == 200
    [interface] = ops.json()["supportedInterfaces"]
    assert interface["url"] == f"{PUBLIC}/agents/ops/a/a2a"


async def test_the_card_uses_the_requests_base_url() -> None:
    answer = await get_card(app_of(), card_path("assistant"))
    [interface] = answer.json()["supportedInterfaces"]
    assert interface["url"].startswith("http://test/agents/default/assistant/a2a")


@pytest.mark.parametrize("agent", ["nobody", "reviewer", "default/reviewer"])
async def test_an_unknown_or_disabled_card_is_404(agent: str) -> None:
    answer = await get_card(app_of(), card_path(agent))
    assert (answer.status_code, answer.json()) == (404, NO_AGENT)


async def test_the_root_card_is_the_default_agent() -> None:
    root = "/.well-known/agent-card.json"

    chosen = await get_card(app_of(default_agent="ops/a"), root)
    assert chosen.status_code == 200
    assert chosen.json() == (await get_card(app_of(), card_path("ops/a"))).json()

    sole = await get_card(app_of([AGENTS[0]]), root)
    assert sole.status_code == 200
    assert sole.json() == expected("http://test/agents/default/assistant/a2a")

    two = await get_card(app_of(AGENTS), root)
    assert (two.status_code, two.json()) == (404, NO_DEFAULT)

    # The sole agent is the default at any status: a disabled one's card is the 404.
    disabled = await get_card(app_of([AGENTS[1]]), root)
    assert (disabled.status_code, disabled.json()) == (404, NO_AGENT)


async def test_the_card_has_no_metadata() -> None:
    app = app_of()
    domain = await (await app.resolve(Directory)).card(DEFAULT_TENANT, "assistant")
    assert "backend_streaming" in domain.metadata
    answer = await get_card(app, card_path("assistant"))
    assert "metadata" not in answer.json()
    assert "metadata" not in await read_card(app, "a2a://agents/default/assistant")


async def test_an_inbox_card_is_served_on_a2a() -> None:
    app = app_of()
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "docs")
    answer = await get_card(app, card_path("docs"))
    assert answer.status_code == 200
    assert answer.json()["capabilities"] == {
        "streaming": True,
        "pushNotifications": False,
    }


# --- Multi-slash addresses (ruling 6) ---


async def test_multi_slash_addresses_reach_nothing() -> None:
    app = app_of(
        [
            {"name": "c", "description": "C.", "backend": "main"},
            {"name": "b", "namespace": "a", "description": "B.", "backend": "main"},
        ]
    )
    assert address("a/b/c") == ("a/b", "c")

    # Starlette's own answer when no route matches: a handler's 404 is JSON, so
    # this tells a path that reached no route from one a route refused.
    body = {"jsonrpc": "2.0", "id": 1, "method": "GetTask", "params": {"id": "x"}}
    async with client(app) as http:
        card = await http.get(card_path("a/b/c"))
        rpc = await http.post(
            "/agents/a/b/c/a2a", json=body, headers={"A2A-Version": "1.0"}
        )
    for answer in (card, rpc):
        assert (answer.status_code, answer.text) == (404, "Not Found")
        assert answer.headers["content-type"].startswith("text/plain")

    async with Client(app.server) as mcp:
        with pytest.raises(MCPError) as raised:
            await mcp.read_resource("a2a://agents/a/b/c")
    error = raised.value.error
    assert (error.code, error.message) == (
        INVALID_PARAMS,
        "Resource not found: 'a2a://agents/a/b/c'",
    )


# --- a2a://agents/{namespace}/{name} (MCP-19) ---


@pytest.mark.parametrize(
    ("public_url", "url"),
    [
        (None, "/agents/default/assistant/a2a"),
        (PUBLIC, f"{PUBLIC}/agents/default/assistant/a2a"),
    ],
)
async def test_card_resource_is_the_http_card(public_url: str | None, url: str) -> None:
    app = app_of(public_url=public_url)
    http = (await get_card(app, card_path("assistant"))).json()
    http["supportedInterfaces"][0]["url"] = url
    assert await read_card(app, "a2a://agents/default/assistant") == http
    assert http == expected(url)


@pytest.mark.parametrize(
    ("uri", "text"),
    [
        # An unknown agent's miss names nothing; a disabled one's says why.
        ("a2a://agents/default/nobody", "Resource not found: '{uri}'"),
        (
            "a2a://agents/default/reviewer",
            "Resource not found: '{uri}': Agent 'reviewer' is currently offline.",
        ),
    ],
)
async def test_card_resource_refuses_unknown_and_disabled(uri: str, text: str) -> None:
    async with Client(app_of().server) as mcp:
        with pytest.raises(MCPError) as raised:
            await mcp.read_resource(uri)
    error = raised.value.error
    assert (error.code, error.message) == (INVALID_PARAMS, text.format(uri=uri))


async def test_card_resource_is_scoped() -> None:
    uri = "a2a://agents/default/assistant"
    async with over_http(app_of(), {"Hotline-Agents": "reviewer"}) as mcp:
        with pytest.raises(MCPError) as raised:
            await mcp.read_resource(uri)
    error = raised.value.error
    assert (error.code, error.message) == (
        INVALID_PARAMS,
        f"Resource not found: '{uri}'",
    )


# --- A card per tenant (TNT-10, TNT-11, A2A-5) ---

WORK, PERSONAL = "work", "personal"
ROOT = "/.well-known/agent-card.json"
BAD_TENANT = {"Hotline-Tenant": "Not A Slug"}


def tenants_in(card: Any) -> list[Any]:
    """Every ``tenant`` value anywhere in the card JSON."""
    found: list[Any] = []
    if isinstance(card, dict):
        for key, value in card.items():
            if key == "tenant":
                found.append(value)
            found += tenants_in(value)
    elif isinstance(card, list):
        for value in card:
            found += tenants_in(value)
    return found


async def get_in(app: QuickMCP, path: str, **headers: str) -> httpx2.Response:
    async with client(app) as http:
        return await http.get(path, headers=headers)


async def test_a_default_card_declares_no_tenant() -> None:
    app = app_of()
    for path in (card_path("assistant"), card_path("ops/a")):
        plain = await get_in(app, path)
        named = await get_in(app, path, **{"Hotline-Tenant": DEFAULT_TENANT})
        assert tenants_in(plain.json()) == [] and "tenant" not in plain.text
        assert named.json() == plain.json()


@pytest.mark.parametrize("how", ["header", "query"])
async def test_a_card_outside_default_declares_its_tenant(how: str) -> None:
    app = app_of()
    path = card_path("assistant")
    if how == "header":
        answer = await get_in(app, path, **{"Hotline-Tenant": WORK})
    else:
        answer = await get_in(app, f"{path}?tenant={WORK}")
    assert answer.status_code == 200
    card = answer.json()
    assert [i["tenant"] for i in card["supportedInterfaces"]] == [WORK]
    assert card["supportedInterfaces"][0]["url"] == (
        "http://test/agents/default/assistant/a2a"
    )


async def test_a_card_resource_declares_the_callers_tenant() -> None:
    app = app_of(public_url=PUBLIC)
    async with over_http(app, {"Hotline-Tenant": WORK}) as mcp:
        contents = await mcp.read_resource("a2a://agents/default/assistant")
    card = json.loads(contents[0].text)
    assert [i["tenant"] for i in card["supportedInterfaces"]] == [WORK]
    async with over_http(app, {}) as mcp:
        contents = await mcp.read_resource("a2a://agents/default/assistant")
    assert tenants_in(json.loads(contents[0].text)) == []


async def test_one_card_per_agent_per_tenant() -> None:
    app = app_of()
    work = (
        await get_in(app, card_path("assistant"), **{"Hotline-Tenant": WORK})
    ).json()
    personal = (
        await get_in(app, card_path("assistant"), **{"Hotline-Tenant": PERSONAL})
    ).json()
    assert work != personal
    for card in (work, personal):
        card["supportedInterfaces"][0].pop("tenant")
    assert work == personal == expected("http://test/agents/default/assistant/a2a")


async def test_a_card_of_another_tenants_agent_is_404() -> None:
    from kubed.hotline.domain import Registration
    from kubed.hotline.hub import Members

    app = app_of()
    members = await app.resolve(Members)
    await members.register(WORK, Registration(namespace="repo", name="cluster-1"))
    path = card_path("repo/cluster-1")
    seen = await get_in(app, path, **{"Hotline-Tenant": WORK})
    assert seen.status_code == 200
    assert [i["tenant"] for i in seen.json()["supportedInterfaces"]] == [WORK]
    for headers in ({"Hotline-Tenant": PERSONAL}, {}):
        gone = await get_in(app, path, **headers)
        assert (gone.status_code, gone.json()) == (404, NO_AGENT)


@pytest.mark.parametrize("path", [card_path("assistant"), card_path("ops/a"), ROOT])
async def test_a_bad_tenant_on_a_card_fetch_is_a_400(path: str) -> None:
    app = app_of(default_agent="assistant")
    for answer in (
        await get_in(app, path, **BAD_TENANT),
        await get_in(app, f"{path}?tenant=Not%20A%20Slug"),
    ):
        assert answer.status_code == 400
        body = answer.json()
        assert body["error"] == "invalid_request"
        assert "Not A Slug" not in answer.text


async def test_the_root_card_and_endpoint_use_the_tenants_default_agent() -> None:
    from kubed.hotline.domain import Registration
    from kubed.hotline.hub import Members

    # a2a.default_agent names one agent for every tenant.
    chosen = app_of(default_agent="ops/a")
    card = await get_in(chosen, ROOT, **{"Hotline-Tenant": WORK})
    assert card.status_code == 200
    [interface] = card.json()["supportedInterfaces"]
    assert (interface["url"], interface["tenant"]) == (
        "http://test/agents/ops/a/a2a",
        WORK,
    )
    # The sole agent is counted in the request's tenant: a member only in work makes
    # work's second agent, so work has no default and personal has the sole one.
    app = app_of([AGENTS[0]])
    members = await app.resolve(Members)
    await members.register(WORK, Registration(namespace="repo", name="cluster-1"))
    personal = await get_in(app, ROOT, **{"Hotline-Tenant": PERSONAL})
    assert personal.status_code == 200
    assert personal.json()["supportedInterfaces"][0]["tenant"] == PERSONAL
    # Configured agents are in every tenant, so the sole configured agent still is
    # the sole agent of work: a member is not counted.
    work = await get_in(app, ROOT, **{"Hotline-Tenant": WORK})
    assert work.status_code == 200
