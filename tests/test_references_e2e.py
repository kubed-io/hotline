"""End to end: a backend's token that finds nothing stops only what needs it
(CFG-21, CFG-23). Two backends share one ``OpenAIMock``: ``a``, whose token is a
reference, at ``a.example.com``, and ``b``, whose token is written out, at
``b.example.com``. A request is told apart by its host.

Nothing inside Hotline is faked: the only override is the backend's HTTP client.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import h11
import httpx2
import pytest
from fastmcp import Client
from kubed.mcp import QuickMCP

from kubed.hotline.domain import TaskState
from kubed.hotline.main import build
from tests.fakes import load_file, until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, serving, stored

pytestmark = pytest.mark.unit

NO_CREDENTIAL = "the agent's backend has no credential"
TOKEN = "sk-from-the-file"


def app_of(
    engine: dict[str, Any], tmp_path: Path, token: str, **environ: str
) -> QuickMCP:
    """The app, loaded from ``tmp_path``, of backends ``a`` (its token ``token``)
    and ``b``: ``alpha`` and the background ``alpha-job`` on ``a``, ``beta`` on
    ``b``."""

    def backend(name: str, token: str) -> dict[str, Any]:
        return {
            "name": name,
            "kind": "openai_responses",
            "url": f"http://{name}.example.com/v1/responses",
            "auth": {"type": "bearer", "token": token},
        }

    def agent(name: str, on: str, **more: Any) -> dict[str, Any]:
        return {
            "name": name,
            "description": name,
            "backend": on,
            "model": "gpt-5",
            **more,
        }

    config = {
        **engine,
        "hub": {"default_wait": ENDS, "max_wait": ENDS},
        "backends": [backend("a", token), backend("b", "sk-literal")],
        "agents": [
            agent("alpha", "a"),
            agent("alpha-job", "a", body={"background": True}),
            agent("beta", "b"),
        ],
    }
    return build(load_file(tmp_path, json.dumps(config), **environ))


async def send(client: Client, to: str, wait: float = ENDS) -> dict[str, Any]:
    arguments = {"to": to, "message": "hi", "wait_seconds": wait}
    return (await client.call_tool("send_message", arguments)).structured_content


def of_a(mock: OpenAIMock) -> list[str]:
    """What ``a`` sent the mock: each request's method and ``Authorization``."""
    return [
        f"{r.method} {r.headers.get('authorization')}"
        for r in mock.requests
        if r.host == "a.example.com"
    ]


@pytest.mark.parametrize(
    ("token", "environ"),
    [("file://{tmp}/a", {}), ("env://TOK", {"TOK": "   "})],
    ids=["missing-file", "blank-env"],
)
async def test_a_missing_token_fails_only_its_backends_turn(
    engine, tmp_path, token: str, environ: dict[str, str]
) -> None:
    app = app_of(engine, tmp_path, token.format(tmp=tmp_path), **environ)
    mock = OpenAIMock(require_auth=False)
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            failed = await send(client, "alpha")
            done = await send(client, "beta")
            listed = (await served.http.get("/agents")).json()["agents"]
            health = (await served.http.get("/health")).json()
        sent = of_a(mock)
    assert (failed["state"], failed["status_message"]) == ("failed", NO_CREDENTIAL)
    assert sent == []
    assert done["state"] == "completed"
    assert {a["name"]: a["status"] for a in listed}["alpha"] == "online"
    # kubed-mcp counts a failed read by its top-level item (HLT-11).
    assert health["config"]["failed"] == {"backends": 1}


async def test_a_token_file_that_appears_is_used_next(engine, tmp_path) -> None:
    app = app_of(engine, tmp_path, f"file://{tmp_path}/a")
    mock = OpenAIMock(require_auth=False)
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            failed = await send(client, "alpha")
            (tmp_path / "a").write_text(TOKEN)
            done = await send(client, "alpha")
        sent = of_a(mock)
    assert failed["state"] == "failed"
    assert done["state"] == "completed"
    assert sent == [f"POST Bearer {TOKEN}"]


async def pending(app: QuickMCP, client: Client, tmp_path: Path) -> str:
    """``alpha-job``'s task, its job ``resp_1`` pending, sent while ``a``'s token
    file was there, and the file gone since."""
    token = tmp_path / "a"
    token.write_text(TOKEN)
    task_id = (await send(client, "alpha-job", 0))["task_id"]

    async def held() -> bool:
        return (await stored(app, task_id)).job == "resp_1"

    await until(held, timeout=ENDS)
    token.unlink()
    return task_id


async def test_an_unread_token_check_is_armed_again(
    engine, tmp_path, fast_checks, caplog
) -> None:
    """A check that can't read its token fails no task: it is checked again, and
    once the token is back a later check brings the result (CFG-23)."""
    app = app_of(engine, tmp_path, f"file://{tmp_path}/a")
    mock = OpenAIMock(require_auth=False)
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            task_id = await pending(app, client, tmp_path)
            unread = f"task {task_id}: its job's check failed (NoCredential)"
            await until(lambda: unread in caplog.messages, timeout=ENDS)
            waiting = await stored(app, task_id)
            mock.finish("resp_1")
            (tmp_path / "a").write_text(TOKEN)

            async def completed() -> bool:
                return (await stored(app, task_id)).state == TaskState.COMPLETED

            await until(completed, timeout=ENDS)
    assert (waiting.state, waiting.job) == (TaskState.WORKING, "resp_1")


async def test_a_cancel_without_its_token_sends_nothing(
    engine, tmp_path, caplog
) -> None:
    caplog.set_level(logging.DEBUG, logger="kubed.hotline.backends.openai_responses")
    app = app_of(engine, tmp_path, f"file://{tmp_path}/a")
    mock = OpenAIMock(require_auth=False)
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            task_id = await pending(app, client, tmp_path)
            await client.call_tool("cancel_task", {"task_id": task_id})
            told = "cancel of resp_1 failed: NoCredential"
            await until(lambda: told in caplog.messages, timeout=ENDS)
            record = await stored(app, task_id)
        cancels = list(mock.cancelled)
    assert record.state == TaskState.CANCELLED
    assert cancels == []


def on_the_wire(app: Any) -> Any:
    """``app`` behind the header check a real socket's HTTP/1.1 makes (h11's):
    httpx2's ASGI transport sends any header, and a socket refuses a newline in one
    with ``LocalProtocolError``, quoting the header's value."""

    async def checked(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            try:
                h11.Request(
                    method=scope["method"], target="/", headers=scope["headers"]
                )
            except h11.LocalProtocolError as refused:
                raise httpx2.LocalProtocolError(str(refused)) from None
        await app(scope, receive, send)

    return checked


@pytest.mark.parametrize("token", ["s3cr3t\n", "s3cr3t\nmore"], ids=["end", "inside"])
async def test_a_newline_in_an_env_token_leaks_nothing(
    engine, tmp_path, caplog, token: str
) -> None:
    """A token read as written keeps its newline, which the request refuses, quoting
    the header escaped (Review Focus 1): nothing shown or logged holds the token."""
    caplog.set_level(logging.DEBUG, logger="kubed.hotline")
    app = app_of(engine, tmp_path, "env://TOK", TOK=token)
    mock = OpenAIMock(require_auth=False)
    mock.app = on_the_wire(mock.app)
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            out = await send(client, "alpha")
            record = await stored(app, out["task_id"])
    assert record.state == TaskState.FAILED
    assert "s3cr3t" not in record.model_dump_json()
    assert "s3cr3t" not in json.dumps(out)
    assert "s3cr3t" not in caplog.text
