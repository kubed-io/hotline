"""The routes: what ``/openapi.json`` documents, ``base_url``, and the ``/agents``
filters (A2A-1, A2A-2, HTTP-2, HTTP-3)."""

from __future__ import annotations

import pathlib
import tomllib
from datetime import timedelta
from typing import Any

import httpx2
import pytest
from starlette.requests import Request

from kubed.hotline.a2a.routes import base_url
from kubed.hotline.a2a.wire import JsonRpcRequest
from kubed.hotline.config import A2ASettings
from kubed.hotline.domain.commands import RefuseRequest
from kubed.hotline.domain.selection import SHAPE
from kubed.hotline.http.events import EventBody
from kubed.hotline.main import create_app

pytestmark = pytest.mark.unit

BACKENDS: list[dict[str, Any]] = [
    {
        "name": "main",
        "kind": "openai_responses",
        "url": "http://agents.example.com/{namespace}/{name}/responses",
    }
]
ROSTER = [
    {"name": "assistant", "description": "A.", "backend": "main"},
    {"name": "reviewer", "description": "R.", "backend": "main", "enabled": False},
    {"name": "a", "namespace": "ops", "description": "O.", "backend": "main"},
]
A2A_PATHS = {
    "/.well-known/agent-card.json",
    "/.well-known/ai-catalog.json",
    "/agents/{name}/.well-known/agent-card.json",
    "/agents/{namespace}/{name}/.well-known/agent-card.json",
    "/a2a",
    "/agents/{name}/a2a",
    "/agents/{namespace}/{name}/a2a",
}
RPC_PATHS = ("/a2a", "/agents/{name}/a2a", "/agents/{namespace}/{name}/a2a")
# kubed-mcp's own routes: the probes, the document and the config's schema.
KUBED_MCP_PATHS = {
    "/health",
    "/ready",
    "/started",
    "/openapi.json",
    "/openapi.yaml",
    "/config.schema.json",
}
# The keys of a path item that are operations; the rest (parameters, summary,
# servers) are not.
HTTP_METHODS = ("get", "put", "post", "delete", "patch", "options", "head", "trace")
PYPROJECT = pathlib.Path(__file__).resolve().parent.parent / "pyproject.toml"


def client(app) -> httpx2.AsyncClient:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    return httpx2.AsyncClient(transport=transport, base_url="http://test")


def ref(schema: dict) -> str:
    return schema["$ref"].rsplit("/", 1)[-1]


async def test_every_route_is_in_the_openapi_document(http) -> None:
    doc = (await http.get("/openapi.json")).json()
    paths = doc["paths"]
    ours = {p for p in paths if p == "/agents" or p in A2A_PATHS}
    assert ours == A2A_PATHS | {"/agents"}
    for path in RPC_PATHS:
        op = paths[path]["post"]
        body = op["requestBody"]["content"]["application/json"]["schema"]
        assert ref(body) == "JsonRpcRequest"
        for code in ("200", "400"):
            schema = op["responses"][code]["content"]["application/json"]["schema"]
            assert ref(schema) == "JsonRpcResponse"
        given = {(p["name"], p["in"]) for p in op["parameters"] if p["in"] != "path"}
        assert given == {
            ("A2A-Version", "header"),
            ("A2A-Version", "query"),
            ("Hotline-Agent", "header"),
            ("agent", "query"),
            ("Hotline-Tenant", "header"),
            ("tenant", "query"),
        }
        assert "text/event-stream" in op["description"]
    card = paths["/agents/{namespace}/{name}/.well-known/agent-card.json"]["get"]
    assert card["x-mcp-resource"] == "a2a://agents/{namespace}/{name}"


async def test_the_document_names_its_server_license_and_summary(http) -> None:
    """Redocly's recommended rules (HTTP-3): ``servers``, and the distribution's
    license and summary in ``info``."""
    doc = (await http.get("/openapi.json")).json()
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    assert doc["servers"] == [{"url": "/"}]
    assert doc["info"]["license"] == {
        "name": project["license"],
        "identifier": project["license"],
    }
    assert doc["info"]["description"] == project["description"]


def missing_4xx(paths: dict[str, dict]) -> list[str]:
    """``"<METHOD> <path>"`` for each operation with no 4xx response."""
    return [
        f"{method.upper()} {path}"
        for path, item in paths.items()
        for method, op in item.items()
        if method in HTTP_METHODS
        and not any(c.startswith("4") for c in op["responses"])
    ]


async def test_every_hotline_operation_documents_a_4xx(http) -> None:
    """redocly.yaml turns ``operation-4xx-response`` off for kubed-mcp's own routes;
    this holds it for Hotline's."""
    paths = (await http.get("/openapi.json")).json()["paths"]
    ours = {p: item for p, item in paths.items() if p not in KUBED_MCP_PATHS}
    assert ours
    assert missing_4xx(ours) == []


async def test_a_body_with_a_required_field_has_an_example_that_loads(http) -> None:
    """The Endpoints page's curl line sends it; without one the line has no body."""
    doc = (await http.get("/openapi.json")).json()
    bodies = {
        ref(op["requestBody"]["content"]["application/json"]["schema"])
        for item in doc["paths"].values()
        for method, op in item.items()
        if method in HTTP_METHODS and "requestBody" in op
    }
    schemas = doc["components"]["schemas"]
    models = (
        JsonRpcRequest,
        RefuseRequest,
        EventBody,
    )
    needed = {name for name in bodies if schemas[name].get("required")}
    assert needed == {m.__name__ for m in models}
    for model in models:
        examples = schemas[model.__name__].get("examples")
        assert examples, model.__name__
        for example in examples:
            model.model_validate(example)


def test_missing_4xx_reads_only_operations() -> None:
    """A path's ``parameters``, ``summary`` and ``servers`` are not operations."""
    paths = {
        "/a": {
            "parameters": [{"name": "x", "in": "query"}],
            "summary": "s",
            "servers": [],
            "get": {"responses": {"200": {}}},
            "post": {"responses": {"404": {}}},
        }
    }
    assert missing_4xx(paths) == ["GET /a"]


async def test_a2a_off_serves_no_a2a_route() -> None:
    off = create_app(
        {"backends": BACKENDS, "agents": ROSTER, "a2a": {"enabled": False}}
    )
    async with client(off) as http:
        paths = (await http.get("/openapi.json")).json()["paths"]
        assert "/agents" in paths
        assert not A2A_PATHS & set(paths)
        card = await http.get("/agents/assistant/.well-known/agent-card.json")
        catalog = await http.get("/.well-known/ai-catalog.json")
        rpc = await http.post("/a2a", json={})
    assert (card.status_code, catalog.status_code, rpc.status_code) == (404, 404, 404)


@pytest.mark.parametrize(
    ("public_url", "expected"),
    [
        ("https://hub.example.com/hotline/", "https://hub.example.com/hotline"),
        (None, "http://test"),
    ],
)
def test_base_url(public_url: str | None, expected: str) -> None:
    request = Request(
        {
            "type": "http",
            "scheme": "http",
            "server": ("test", 80),
            "path": "/x",
            "headers": [(b"host", b"test")],
            "query_string": b"",
        }
    )
    assert base_url(request, A2ASettings(public_url=public_url)) == expected


async def test_agents_filters_by_namespace_and_status() -> None:
    async with client(create_app({"backends": BACKENDS, "agents": ROSTER})) as http:

        async def listed(query: str) -> list[str]:
            body = (await http.get(f"/agents{query}")).json()
            return [f"{a['namespace']}/{a['name']}" for a in body["agents"]]

        assert await listed("?namespace=ops") == ["ops/a"]
        assert await listed("?status=offline") == ["default/reviewer"]
        assert await listed("?namespace=nobody") == []
        assert await listed("") == ["default/assistant", "default/reviewer", "ops/a"]


@pytest.mark.parametrize(
    ("method", "path", "body", "status", "inbox"),
    [
        ("GET", "/agents", None, 200, None),
        ("GET", "/.well-known/agent-card.json", None, 404, "ops/cron@.a2a"),
        (
            "GET",
            "/agents/assistant/.well-known/agent-card.json",
            None,
            200,
            "ops/cron@.a2a",
        ),
        (
            "GET",
            "/agents/ops/a/.well-known/agent-card.json",
            None,
            200,
            "ops/cron@.a2a",
        ),
        ("GET", "/.well-known/ai-catalog.json", None, 200, "ops/cron@.a2a"),
        (
            "POST",
            "/inbox/refuse",
            {"task_id": "tsk_1", "reason": "No."},
            404,
            None,
        ),
    ],
)
async def test_only_a_card_fetch_with_a_name_makes_its_inbox(
    method: str, path: str, body: dict[str, str] | None, status: int, inbox: str | None
) -> None:
    """MAIL-23: an A2A card fetch with ``Hotline-Agent`` makes its caller's inbox (its
    client is ``a2a``, AUTH-4); a plain route (``inbox`` None) makes none, and
    without the header nothing is made, whatever the route answers."""
    from kubed.hotline.domain import DEFAULT_TENANT
    from kubed.hotline.hub import Inboxes

    app = create_app({"backends": BACKENDS, "agents": ROSTER})
    inboxes = await app.resolve(Inboxes)
    async with client(app) as http:
        assert (await http.request(method, path, json=body)).status_code == status
        assert await inboxes.listing(DEFAULT_TENANT) == []
        named = await http.request(
            method, path, json=body, headers={"Hotline-Agent": "ops/cron"}
        )
        assert named.status_code == status
    if inbox is None:
        assert await inboxes.listing(DEFAULT_TENANT) == []
    else:
        assert await inboxes.exists(DEFAULT_TENANT, inbox)


async def test_agents_refuses_an_unknown_status(http) -> None:
    answer = await http.get("/agents?status=bogus")
    assert answer.status_code == 400
    assert answer.json() == {
        "error": "invalid_request",
        "detail": "status must be online, busy, offline or all.",
    }


async def test_the_tenant_is_a_parameter_of_the_agents_route(http) -> None:
    """TNT-1, HTTP-2: ``Hotline-Tenant`` and ``?tenant=`` on ``/agents``."""
    paths = (await http.get("/openapi.json")).json()["paths"]
    for method, op in paths["/agents"].items():
        if method not in HTTP_METHODS:
            continue
        given = {(p["name"], p["in"]) for p in op["parameters"]}
        assert ("Hotline-Tenant", "header") in given, method
        assert ("tenant", "query") in given, method


async def test_the_tenant_is_a_parameter_of_every_a2a_route(http) -> None:
    """TNT-6, TNT-10: the three cards and the three JSON-RPC endpoints."""
    paths = (await http.get("/openapi.json")).json()["paths"]
    a2a = [p for p in paths if p.endswith(("agent-card.json", "/a2a"))]
    assert len(a2a) == 6, a2a
    for path in a2a:
        for method, op in paths[path].items():
            if method not in HTTP_METHODS:
                continue
            given = {(p["name"], p["in"]) for p in op["parameters"]}
            assert ("Hotline-Tenant", "header") in given, (method, path)
            assert ("tenant", "query") in given, (method, path)


# GET /agents takes the selection (HTTP-2, MCP-23).


async def with_inboxes(*touched: tuple[str, str]) -> Any:
    """The app with each ``(tenant, address)`` inbox made."""
    from kubed.hotline.hub import Inboxes

    app = create_app({"backends": BACKENDS, "agents": ROSTER})
    inboxes = await app.resolve(Inboxes)
    for tenant, address in touched:
        await inboxes.touch(tenant, address)
    return app


async def selected(app: Any, query: str) -> list[str]:
    async with client(app) as http:
        response = await http.get(f"/agents?{query}")
    assert response.status_code == 200, response.text
    return [f"{a['namespace']}/{a['name']}" for a in response.json()["agents"]]


async def test_get_agents_takes_a_selection() -> None:
    app = await with_inboxes(
        ("default", "ops/cluster-a"), ("default", "dev/cluster-b"), ("default", "ops/x")
    )
    assert sorted(await selected(app, "agents=*/cluster-*")) == [
        "dev/cluster-b",
        "ops/cluster-a",
    ]


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        ("agents=Bad", "Hotline-Agents item 1 'Bad' " + SHAPE),
        ("agents=x=assistant,ops/x", None),
    ],
)
async def test_a_bad_selection_is_a_400_with_mcp_23s_text(
    query: str, detail: str | None
) -> None:
    app = await with_inboxes(("default", "ops/x"))
    async with client(app) as http:
        response = await http.get(f"/agents?{query}")
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "invalid_request"
    if detail:
        assert body["detail"] == detail
    else:
        assert body["detail"].startswith("Hotline-Agents")


async def test_get_agents_follows_an_inboxs_liveness(monkeypatch) -> None:
    """HTTP-2, MAIL-30: an inbox read in the last 90 seconds is ``online`` in the
    roster and its ``?status=`` filter, and ``offline`` once that lapses."""
    from kubed.hotline.hub import Inboxes
    from kubed.hotline.hub import records as records_module

    app = await with_inboxes(("default", "docs"))
    await (await app.resolve(Inboxes)).read("default", "docs")

    async def seen() -> tuple[str, bool, bool]:
        async with client(app) as http:
            body = (await http.get("/agents")).json()
            online = (await http.get("/agents?status=online")).json()
            offline = (await http.get("/agents?status=offline")).json()
        [docs] = [a for a in body["agents"] if a["name"] == "docs"]
        return (
            docs["status"],
            "docs" in [a["name"] for a in online["agents"]],
            "docs" in [a["name"] for a in offline["agents"]],
        )

    live = await seen()
    after = records_module.clock() + timedelta(seconds=91)
    monkeypatch.setattr(records_module, "clock", lambda: after)
    lapsed = await seen()
    assert live == ("online", True, False)
    assert lapsed == ("offline", False, True)


async def test_get_agents_selection_is_the_tenants() -> None:
    app = await with_inboxes(("work", "ops/w"), ("personal", "ops/p"))
    assert sorted(await selected(app, "agents=*/*&tenant=work")) == [
        "default/assistant",
        "default/reviewer",
        "ops/a",
        "ops/w",
    ]
