"""Unit tests for the bootstrap hello-world MCP server and CLI."""

from __future__ import annotations

import httpx
import pytest
from kubed.mcp import load_config

from kubed.hotline import create_app
from kubed.hotline.app import package_version
from kubed.hotline.main import build_parser

pytestmark = pytest.mark.unit


@pytest.fixture
def app():
    return create_app(load_config(environ={}))


async def test_hello_world_tool_is_registered(app) -> None:
    tools = await app.server.list_tools()
    names = [tool.name for tool in tools]
    assert "hello-world" in names


async def test_hello_world_default_and_custom_name(app) -> None:
    default_result = await app.server.call_tool("hello-world", {})
    assert "Hello, world!" in str(default_result)

    named_result = await app.server.call_tool("hello-world", {"name": "hotline"})
    assert "Hello, hotline!" in str(named_result)


def test_create_app_from_env_still_builds() -> None:
    assert create_app().server.name == "hotline"


def test_create_app_uses_the_loaded_config() -> None:
    loaded = load_config(environ={})
    assert create_app(loaded).config is loaded.config


async def test_health_endpoint(app) -> None:
    transport = httpx.ASGITransport(app=app.server.http_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["name"] == "hotline"
    assert body["version"] == package_version()
    assert "service" not in body


async def test_started_is_503_before_lifespan(app) -> None:
    transport = httpx.ASGITransport(app=app.server.http_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/started")).status_code == 503


async def test_probes_once_started(app) -> None:
    asgi = app.server.http_app()
    async with asgi.router.lifespan_context(asgi):
        transport = httpx.ASGITransport(app=asgi)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for path in ("/started", "/health", "/ready", "/openapi.json"):
                response = await client.get(path)
                assert response.status_code == 200, f"GET {path}: {response.status_code} {response.text}"


def test_cli_defaults() -> None:
    args = build_parser().parse_args([])
    assert args.transport == "http"
    assert args.host == "0.0.0.0"
    assert args.port == 8000
    assert args.log_level == "INFO"
