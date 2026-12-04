"""Unit tests for the hotline app (hello-world tool, probes, config) and its kubed.mcp.Cli."""

from __future__ import annotations

import logging
import os
import re
from importlib.metadata import metadata

import httpx
import pytest
from kubed.mcp import load_config

from kubed.hotline import create_app
from kubed.hotline.app import package_version
from kubed.hotline.main import cli

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _restore_root_logging():
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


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


def test_create_app_from_env_still_builds(monkeypatch) -> None:
    for key in list(os.environ):
        if key.startswith(("REDIS_", "STORE_", "TASKS_")):
            monkeypatch.delenv(key)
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
    assert body["components"]["store"] == {"engine": "memory", "prefix": "hotline"}
    assert "service" not in body


async def test_openapi_describes_hotline(app) -> None:
    transport = httpx.ASGITransport(app=app.server.http_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        info = (await client.get("/openapi.json")).json()["info"]
    assert info["title"] == "hotline"
    assert info["version"] == package_version()
    assert info["description"] == metadata("kubed-hotline")["Summary"]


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


def test_cli_version(capsys) -> None:
    assert cli(["--version"]) == 0
    assert capsys.readouterr().out == f"hotline {package_version()}\n"


def test_cli_help(capsys) -> None:
    assert cli(["--help"]) == 0
    out = capsys.readouterr().out
    for row in (
        r"^\s*transport\s+--transport\s+TRANSPORT\s",
        r"^\s*server\.host\s+--host\s+HOST\s",
        r"^\s*server\.port\s+--port\s+PORT\s",
        r"^\s*logging\.level\s+--log-level\s+LOG_LEVEL\s",
    ):
        assert re.search(row, out, re.M), row


def test_cli_check_container_env(capsys) -> None:
    assert cli(["check"], environ={"TRANSPORT": "http", "HOST": "0.0.0.0", "PORT": "8000"}) == 0
    out = capsys.readouterr().out
    assert 'transport="http" (env TRANSPORT)' in out
    assert 'server.host="0.0.0.0" (env HOST)' in out
    assert "server.port=8000 (env PORT)" in out


def test_cli_check_refuses_service_link_redis_port(capsys) -> None:
    assert cli(["check"], environ={"REDIS_PORT": "tcp://10.0.0.11:6379"}) == 2
    assert "REDIS_PORT" in capsys.readouterr().err


def test_cli_check_rejects_bad_transport(capsys) -> None:
    assert cli(["check"], environ={"TRANSPORT": "bogus"}) == 2
    assert "transport" in capsys.readouterr().err


def test_cli_refuses_leftover_store_url(capsys) -> None:
    assert cli(["check"], environ={"STORE_URL": "redis://example.com:6379/0"}) == 2
    err = capsys.readouterr().err
    assert "STORE_URL" in err
    assert "Traceback" not in err


def test_cli_unknown_command(capsys) -> None:
    assert cli(["serv"]) == 2
    err = capsys.readouterr().err
    assert "unknown command 'serv'" in err
    assert "the commands are check, schema and serve" in err
