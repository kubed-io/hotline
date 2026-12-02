"""Unit tests for the bootstrap hello-world MCP server and CLI."""

from __future__ import annotations

import httpx
import pytest

from kubed.hotline import create_app
from kubed.hotline.main import build_parser

pytestmark = pytest.mark.unit


async def test_hello_world_tool_is_registered() -> None:
    app = create_app()
    tools = await app.server.list_tools()
    names = [tool.name for tool in tools]
    assert "hello-world" in names


async def test_hello_world_default_and_custom_name() -> None:
    app = create_app()
    default_result = await app.server.call_tool("hello-world", {})
    assert "Hello, world!" in str(default_result)

    named_result = await app.server.call_tool("hello-world", {"name": "hotline"})
    assert "Hello, hotline!" in str(named_result)


async def test_health_endpoint() -> None:
    app = create_app()
    asgi = app.server.http_app()
    transport = httpx.ASGITransport(app=asgi)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "hotline"
    assert isinstance(body["version"], str) and body["version"]


def test_cli_defaults() -> None:
    args = build_parser().parse_args([])
    assert args.transport == "http"
    assert args.host == "0.0.0.0"
    assert args.port == 8000
    assert args.log_level == "INFO"
