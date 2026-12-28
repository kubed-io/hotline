"""End to end: a credential that finds nothing stops only what needs it (CFG-21,
CFG-23): a backend's token its backend's requests, a ``params`` value its agent.

For a token, two backends share one ``OpenAIMock``: ``a``, whose token is a
reference, at ``a.example.com``, and ``b``, whose token is written out, at
``b.example.com``. A request is told apart by its host.

Nothing inside Hotline is faked: the only override is the backend's HTTP client.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import h11
import httpx2
import pytest
from fastmcp import Client
from kubed.mcp import QuickMCP, ToolError
from kubed.mcp.protocol import MCPError
from kubed.mcp.tasks import Docket

from kubed.hotline.domain import DEFAULT_TENANT, PendingInput, TaskRecord, TaskState
from kubed.hotline.hub import Hub, Jobs, TaskRecords, check_key
from kubed.hotline.hub import jobs as jobs_module
from kubed.hotline.main import build
from tests.a2a_client import rpc
from tests.fakes import load_file, until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, serving, stored

pytestmark = pytest.mark.unit

NO_CREDENTIAL = "the agent's backend has no credential"
TOKEN = "sk-from-the-file"
LATER = timedelta(minutes=5)


def backend(name: str, token: str, host: str | None = None) -> dict[str, Any]:
    """An ``openai_responses`` entry at ``http://<host>.example.com``, ``host``
    being ``name`` unless given."""
    return {
        "name": name,
        "kind": "openai_responses",
        "url": f"http://{host or name}.example.com/v1/responses",
        "auth": {"type": "bearer", "token": token},
    }


def agent(name: str, on: str, **more: Any) -> dict[str, Any]:
    return {"name": name, "description": name, "backend": on, "model": "gpt-5", **more}


def loaded(
    engine: dict[str, Any],
    tmp_path: Path,
    backends: list[dict[str, Any]],
    agents: list[dict[str, Any]],
    **environ: str,
) -> QuickMCP:
    """The app of ``backends`` and ``agents``, loaded from ``tmp_path``."""
    config = {
        **engine,
        "hub": {"default_wait": ENDS, "max_wait": ENDS},
        "backends": backends,
        "agents": agents,
    }
    return build(load_file(tmp_path, json.dumps(config), **environ))


def app_of(
    engine: dict[str, Any], tmp_path: Path, token: str, **environ: str
) -> QuickMCP:
    """The app, loaded from ``tmp_path``, of backends ``a`` (its token ``token``)
    and ``b``: ``alpha`` and the background ``alpha-job`` on ``a``, ``beta`` on
    ``b``."""
    backends = [backend("a", token), backend("b", "sk-literal")]
    agents = [
        agent("alpha", "a"),
        agent("alpha-job", "a", body={"background": True}),
        agent("beta", "b"),
    ]
    return loaded(engine, tmp_path, backends, agents, **environ)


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


# --- An unresolved agent (CFG-23, DOM-1): a params value read as the server starts ---

OFFLINE = "Agent 'bad' is currently offline."
HELLO = {"message": {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "hi"}]}}
NO_CARD = {"error": "not_found", "detail": "No such agent, or it is offline."}
ASK = TaskRecord(
    tenant=DEFAULT_TENANT,
    task_id="tsk_asked",
    context_id="ctx_1",
    agent="default/bad",
    caller="default/a2a",
    state=TaskState.INPUT_REQUIRED,
    pending_inputs=[PendingInput(input_id="ok", kind="approval", prompt="May I?")],
    created_at="2026-12-06T10:00:00Z",
    updated_at="2026-12-06T10:00:00Z",
)


def deployed(
    engine: dict[str, Any],
    tmp_path: Path,
    deployments: dict[str, str],
    **environ: str,
) -> QuickMCP:
    """The app, loaded from ``tmp_path``, of one backend at
    ``http://{deployment}.example.com``, and an agent per ``deployments`` entry, its
    ``deployment`` param that entry's value."""
    on = backend("h", "sk-literal", host="{deployment}")
    agents = [agent(n, "h", params={"deployment": v}) for n, v in deployments.items()]
    return loaded(engine, tmp_path, [on], agents, **environ)


def logged(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """What Hotline logged. kubed-mcp's own INFO lists where each reference points,
    never what it reads (CON-6)."""
    return [r for r in caplog.records if r.name.startswith("kubed.hotline")]


def warned(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in logged(caplog) if r.levelno == logging.WARNING]


async def statuses(served: Any) -> dict[str, str]:
    """``GET /agents``' status of each configured agent, by name."""
    listed = (await served.http.get("/agents")).json()["agents"]
    return {a["name"]: a["status"] for a in listed if a["kind"] != "inbox"}


@pytest.mark.parametrize("environ", [{}, {"MISSING": "  "}], ids=["unset", "blank"])
async def test_an_unread_param_takes_only_its_agent_offline(
    engine, tmp_path, caplog, environ: dict[str, str]
) -> None:
    """Every door refuses ``bad`` as a disabled agent, an answer to its task
    included, while its endpoint still reads the task (A2A-7); ``good`` works."""
    caplog.set_level(logging.DEBUG, logger="kubed.hotline")
    deployments = {"good": "env://GOOD", "bad": "env://MISSING"}
    app = deployed(engine, tmp_path, deployments, GOOD="good", **environ)
    mock = OpenAIMock(require_auth=False)
    selected = {"Hotline-Agents": "bad,good"}
    answer = {"message": {**HELLO["message"], "messageId": "m2", "taskId": "tsk_asked"}}
    async with serving(app, mock) as served, served.mcp(selected) as client:
        async with asyncio.timeout(ENDS):
            await (await app.resolve(TaskRecords)).create(ASK)
            with pytest.raises(ToolError) as refused:
                await client.call_tool("send_message", {"to": "bad", "message": "hi"})
            with pytest.raises(MCPError) as missed:
                await client.read_resource("a2a://agents/default/bad")
            done = await send(client, "good")
            listed = await statuses(served)
            health = (await served.http.get("/health")).json()
            card = await served.http.get("/agents/bad/.well-known/agent-card.json")
            path = "/agents/bad/a2a"
            sent = (await rpc(served.http, "SendMessage", HELLO, path=path)).json()
            answered = (await rpc(served.http, "SendMessage", answer, path=path)).json()
            read = await rpc(served.http, "GetTask", {"id": "tsk_asked"}, path=path)
        hosts = [r.host for r in mock.requests]
    assert str(refused.value) == OFFLINE
    assert missed.value.error.message == (
        f"Resource not found: 'a2a://agents/default/bad': {OFFLINE}"
    )
    assert done["state"] == "completed"
    assert hosts == ["good.example.com"]
    assert listed == {"good": "online", "bad": "offline"}
    assert health["components"]["agents"] == {
        "good": {"kind": "openai_responses", "status": "online"},
        "bad": {"kind": "openai_responses", "status": "offline"},
    }
    assert (card.status_code, card.json()) == (404, NO_CARD)
    for refusal in (sent, answered):
        assert refusal["error"] == {"code": -32602, "message": OFFLINE}
    assert read.json()["result"]["id"] == "tsk_asked"
    assert warned(caplog) == [
        "agent default/bad: params key deployment could not be read; it is offline "
        "until a restart"
    ]
    assert not [r for r in logged(caplog) if "MISSING" in r.getMessage()]


async def test_the_sole_agent_whose_param_breaks_its_url_still_serves(
    engine, tmp_path, caplog
) -> None:
    """A read value that puts userinfo in the URL leaves the agent unresolved; the
    server serves with no agent online, and the default card is a 404. The start
    reads the value: ``/health``, asked first, already knows."""
    caplog.set_level(logging.DEBUG, logger="kubed.hotline")
    app = deployed(engine, tmp_path, {"bad": "env://H"}, H="user:pw@evil")
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            health = (await served.http.get("/health")).json()
            card = await served.http.get("/.well-known/agent-card.json")
            listed = await statuses(served)
    assert health["components"]["agents"]["bad"]["status"] == "offline"
    assert (card.status_code, card.json()) == (404, NO_CARD)
    assert listed == {"bad": "offline"}
    assert warned(caplog) == [
        "agent default/bad: its params leave a URL that is refused; it is offline "
        "until a restart"
    ]
    assert not [r for r in logged(caplog) if "user:pw" in r.getMessage()]


async def test_the_pending_tasks_of_an_unresolved_agent_fail(
    engine, tmp_path, fast_checks, monkeypatch
) -> None:
    """``bad``'s two working tasks, each holding a job: one's ``check:`` fires on the
    Docket, the other's job limit is fired as the hub's timer does (BCK-33, BCK-34);
    and a submitted task's queued turn."""
    app = deployed(engine, tmp_path, {"bad": "env://MISSING"})
    async with serving(app, OpenAIMock()):
        records, jobs = await app.resolve(TaskRecords), await app.resolve(Jobs)
        hub = await app.resolve(Hub)
        queued = ASK.model_copy(
            update={"task_id": "tsk_queued", "state": TaskState.SUBMITTED}
        )
        await records.create(queued.model_copy(update={"pending_inputs": []}))
        for task_id in ("tsk_check", "tsk_limit"):
            held = ASK.model_copy(
                update={
                    "task_id": task_id,
                    "state": TaskState.WORKING,
                    "job": "resp_1",
                    "turn": 1,
                }
            )
            await records.create(held.model_copy(update={"pending_inputs": []}))
        async with asyncio.timeout(ENDS):
            await jobs.arm(DEFAULT_TENANT, "tsk_check", 1, datetime.now(UTC) + LATER)
            monkeypatch.setattr(jobs_module, "PAUSES", (30.0,))  # a re-arm would last
            limit = await hub.job_lapsed(DEFAULT_TENANT, "tsk_limit", 1)
            await hub.start(DEFAULT_TENANT, "tsk_queued", 1)

            async def failed() -> bool:
                return [
                    (await stored(app, t, "default/a2a")).state
                    for t in ("tsk_check", "tsk_queued")
                ] == [TaskState.FAILED] * 2

            await until(failed, timeout=ENDS)
            checked = await stored(app, "tsk_check", "default/a2a")
            run = await stored(app, "tsk_queued", "default/a2a")
            waiting = (await (await app.resolve(Docket)).snapshot()).future
    assert limit is not None
    assert check_key(DEFAULT_TENANT, "tsk_check", 1) not in [e.key for e in waiting]
    assert (checked.status_message, limit.status_message, run.status_message) == (
        NO_CREDENTIAL,
    ) * 3
