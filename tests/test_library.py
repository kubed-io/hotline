"""The ``a2a://`` library (MCP-7, MCP-19, MCP-23): ``a2a://agents``, the directory as a
folder, and ``a2a://agents/{namespace}/{name}``, an agent's card. Read through a
client of the app, in process or over in-process HTTP when a header is the point."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from fastmcp import Client
from kubed.mcp import QuickMCP
from kubed.mcp.protocol import INTERNAL_ERROR, INVALID_PARAMS, MCPError
from kubed.mcp.store import StoreConflict, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Directory, Inboxes
from kubed.hotline.main import create_app
from tests.conftest import AGENTS, BACKENDS
from tests.fakes import CALLER, docketed
from tests.test_visibility import over_http

pytestmark = pytest.mark.unit

INDEX_MD = "a2a://agents/_index.md"
INDEX_JSON = "a2a://agents/_index.json"
TEMPLATE = "a2a://agents/{namespace}/{name}"
OPS_A = {"name": "a", "namespace": "ops", "description": "Runs ops.", "backend": "main"}
SECRET_URL = "redis://user:pass@db.example.com:6379"


def app_of(agents: list[dict[str, Any]] = AGENTS, **config: Any) -> QuickMCP:
    return create_app({"backends": BACKENDS, "agents": agents, **config})


async def read_text(client: Client, uri: str) -> str:
    return (await client.read_resource(uri))[0].text


async def miss(client: Client, uri: str) -> Any:
    """The error a read of ``uri`` answers with."""
    with pytest.raises(MCPError) as raised:
        await client.read_resource(uri)
    return raised.value.error


async def ext_request(client: Client, method: str, **params: Any) -> dict[str, Any]:
    """An extension method (``resources/directory/read``) sent as is."""
    from kubed.mcp.protocol import RequestParams, types
    from pydantic import ConfigDict, TypeAdapter

    class Params(RequestParams):
        model_config = ConfigDict(extra="allow")

    return await client.session.send_request(
        types.Request(method=method, params=Params(**params)), TypeAdapter(dict)
    )


async def names(client: Client, namespace: str = "default") -> list[str]:
    """The completion of ``{name}`` under ``namespace`` in the card's template."""
    done = await client.complete(
        {"type": "ref/resource", "uri": TEMPLATE},
        {"name": "name", "value": ""},
        {"namespace": namespace},
    )
    return list(done.values)


# --- The folder (MCP-7) ---


async def test_the_folder_lists_every_agent_with_its_status(app) -> None:
    async with Client(app.server) as client:
        index = await read_text(client, INDEX_MD)
        listed = json.loads(await read_text(client, INDEX_JSON))
    assert "a2a://agents/default/assistant" in index
    assert "assistant (online). A general assistant." in index
    assert TEMPLATE in index  # the template line
    # The disabled agent is listed too (every status), its status in _meta.
    rows = {row["uri"]: row for row in listed}
    assert set(rows) == {
        "a2a://agents/default/assistant",
        "a2a://agents/default/reviewer",
    }
    reviewer = rows["a2a://agents/default/reviewer"]
    assert reviewer["name"] == "reviewer"
    assert reviewer["description"] == "reviewer (offline). Reviews pull requests."
    assert reviewer["mimeType"] == "application/json"
    assert reviewer["_meta"] == {
        "io.kubed.hotline/status": "offline",
        "io.kubed.hotline/kind": "openai_responses",
        "io.kubed.hotline/title": "reviewer",
    }


async def test_a_rows_name_is_the_address_to_send_to() -> None:
    """A row outside ``default`` is named ``namespace/name``, as ``to`` takes it; an
    inbox's kind is in its ``_meta``, and a description's whitespace is made
    single spaces."""
    wordy = {**OPS_A, "description": "Line one.\n\n  Line two."}
    app = app_of([*AGENTS, wordy])
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "repo/peer")
    async with Client(app.server) as client:
        listed = json.loads(await read_text(client, INDEX_JSON))
    rows = {row["uri"]: row for row in listed}
    ops = rows["a2a://agents/ops/a"]
    assert (ops["name"], ops["description"]) == (
        "ops/a",
        "a (online). Line one. Line two.",
    )
    peer = rows["a2a://agents/repo/peer"]
    assert (peer["name"], peer["description"]) == (
        "repo/peer",
        "peer (offline). An inbox; mail to it waits until it is read.",
    )
    assert peer["_meta"] == {
        "io.kubed.hotline/status": "offline",
        "io.kubed.hotline/kind": "inbox",
        "io.kubed.hotline/title": "",
    }


async def test_an_inbox_row_follows_its_liveness(monkeypatch) -> None:
    """MCP-7, MAIL-30: an inbox read in the last 90 seconds is ``online``, and back to
    ``offline`` once that lapses."""
    from kubed.hotline.hub import records as records_module

    app = app_of()
    inboxes = await app.resolve(Inboxes)
    await inboxes.touch(DEFAULT_TENANT, "docs")
    await inboxes.read(DEFAULT_TENANT, "docs")

    async def row() -> tuple[str, str, str]:
        async with Client(app.server) as client:
            listed = json.loads(await read_text(client, INDEX_JSON))
        [docs] = [r for r in listed if r["uri"] == "a2a://agents/default/docs"]
        meta = docs["_meta"]
        status, kind = meta["io.kubed.hotline/status"], meta["io.kubed.hotline/kind"]
        return status, kind, docs["description"].split(".")[0]

    live = await row()
    after = records_module.clock() + timedelta(seconds=91)
    monkeypatch.setattr(records_module, "clock", lambda: after)
    lapsed = await row()
    assert live == ("online", "inbox", "docs (online)")
    assert lapsed == ("offline", "inbox", "docs (offline)")


# --- The card (MCP-19, A2A-5) ---


@pytest.mark.parametrize(
    ("public_url", "url"),
    [
        (None, "/agents/default/assistant/a2a"),
        (
            "https://hub.example.com",
            "https://hub.example.com/agents/default/assistant/a2a",
        ),
    ],
)
async def test_the_card_is_the_a2a_card(public_url: str | None, url: str) -> None:
    import httpx2

    app = app_of(a2a={"public_url": public_url})
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as http:
        served = (
            await http.get("/agents/default/assistant/.well-known/agent-card.json")
        ).json()
    served["supportedInterfaces"][0]["url"] = url
    async with Client(app.server) as client:
        read = json.loads(await read_text(client, "a2a://agents/default/assistant"))
    assert read == served
    assert "metadata" not in read


async def test_a_card_outside_the_selection_misses_like_an_absent_one() -> None:
    app = app_of([*AGENTS, OPS_A])
    async with over_http(app, {"Hotline-Agents": "assistant"}) as client:
        outside = await miss(client, "a2a://agents/ops/a")
        absent = await miss(client, "a2a://agents/ops/nobody")
        read = await read_text(client, "a2a://agents/default/assistant")
    assert json.loads(read)["name"] == "assistant"
    assert (outside.code, outside.message) == (
        INVALID_PARAMS,
        "Resource not found: 'a2a://agents/ops/a'",
    )
    assert (absent.code, absent.message) == (
        INVALID_PARAMS,
        "Resource not found: 'a2a://agents/ops/nobody'",
    )


async def test_a_card_of_another_tenants_inbox_is_the_plain_miss() -> None:
    app = app_of()
    await (await app.resolve(Inboxes)).touch("work", "repo/peer")
    async with over_http(app, {"Hotline-Tenant": "work"}) as client:
        assert "peer" in await read_text(client, "a2a://agents/repo/peer")
    async with over_http(app, {}) as client:
        error = await miss(client, "a2a://agents/repo/peer")
    assert error.message == "Resource not found: 'a2a://agents/repo/peer'"


async def test_a_disabled_agents_card_says_it_is_offline() -> None:
    async with Client(app_of().server) as client:
        error = await miss(client, "a2a://agents/default/reviewer")
    assert (error.code, error.message) == (
        INVALID_PARAMS,
        "Resource not found: 'a2a://agents/default/reviewer': "
        "Agent 'reviewer' is currently offline.",
    )


async def test_with_a2a_off_the_card_misses_and_the_folder_lists() -> None:
    from kubed.hotline.mcp.library import NO_A2A

    app = app_of(a2a={"enabled": False})
    async with Client(app.server) as client:
        error = await miss(client, "a2a://agents/default/assistant")
        index = await read_text(client, INDEX_MD)
    assert error.message == (
        f"Resource not found: 'a2a://agents/default/assistant': {NO_A2A}"
    )
    assert "a2a://agents/default/assistant" in index


@pytest.mark.parametrize(
    "uri",
    [
        "a2a://agents/Ops/x",
        "a2a://agents/a%20b/x",
        "a2a://agents/default/x_y",
        "a2a://agents/a/b/c",
    ],
)
async def test_a_card_address_that_names_no_agent_is_the_plain_miss(uri: str) -> None:
    async with Client(app_of().server) as client:
        error = await miss(client, uri)
    assert (error.code, error.message) == (
        INVALID_PARAMS,
        f"Resource not found: '{uri}'",
    )


async def test_a_card_read_refuses_a_bad_header_with_its_text() -> None:
    async with over_http(app_of(), {"Hotline-Agents": "a,,="}) as client:
        error = await miss(client, "a2a://agents/default/assistant")
    assert error.code == INVALID_PARAMS
    assert error.message.startswith("Hotline-Agents item 2 '='")


# --- Directory reads and completions (MCP-23) ---


async def test_a_directory_read_and_completion_keep_the_tenant_and_selection() -> None:
    app = app_of()
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "repo/peer")
    read = {"uri": "a2a://agents"}

    async with over_http(app, {}) as client:
        mine = await ext_request(client, "resources/directory/read", **read)
        # The caller's own name is an inbox too (MAIL-23).
        assert await names(client) == ["assistant", "reviewer", CALLER]
        assert await names(client, "repo") == ["peer"]
    assert "a2a://agents/repo/peer" in {row["uri"] for row in mine["resources"]}

    async with over_http(app, {"Hotline-Tenant": "other"}) as client:
        theirs = await ext_request(client, "resources/directory/read", **read)
        assert await names(client, "repo") == []
    assert "a2a://agents/repo/peer" not in {row["uri"] for row in theirs["resources"]}

    async with over_http(app, {"Hotline-Agents": "assistant"}) as client:
        selected = await ext_request(client, "resources/directory/read", **read)
        assert await names(client) == ["assistant"]
    assert [row["uri"] for row in selected["resources"]] == [
        "a2a://agents/default/assistant"
    ]


@pytest.mark.parametrize(
    ("headers", "text"),
    [
        ({"Hotline-Agents": "a,,="}, "Hotline-Agents item 2 '='"),
        ({"Hotline-Agents": "x=assistant,y=assistant"}, "Hotline-Agents item 2"),
        ({"Hotline-Tenant": "Not A Slug"}, "Hotline-Tenant"),
    ],
)
async def test_a_bad_header_on_a_directory_read_or_completion_is_refused(
    headers: dict[str, str], text: str
) -> None:
    async with over_http(app_of(), headers) as client:
        with pytest.raises(MCPError) as raised:
            await ext_request(client, "resources/directory/read", uri="a2a://agents")
        assert await names(client) == []
        index = await miss(client, INDEX_MD)
    error = raised.value.error
    assert error.code == INVALID_PARAMS
    assert error.message.startswith(f"Directory not found: {text}")
    # A resources/read is refused first by HotlineVisibility, as every read is.
    assert index.message.startswith(text)


# --- A store that fails (MCP-22) ---


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (StoreUnavailable(SECRET_URL), "Hotline's store can't be reached; try again."),
        (StoreConflict(SECRET_URL), "Hotline's store is busy; try again."),
    ],
)
async def test_a_store_failure_under_the_folder_is_a_fixed_miss(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    text: str,
) -> None:
    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise failure

    app = app_of()
    monkeypatch.setattr(Directory, "cards", fails)
    caplog.set_level(logging.DEBUG)
    async with Client(app.server) as client:
        folder = await miss(client, INDEX_MD)
        card = await miss(client, "a2a://agents/default/nobody")
    assert folder.message == f"Resource not found: '{INDEX_MD}': {text}"
    assert card.message == f"Resource not found: 'a2a://agents/default/nobody': {text}"
    logged = "\n".join(r.getMessage() + str(r.exc_info) for r in caplog.records)
    assert type(failure).__name__ in logged
    assert "user:pass" not in caplog.text and "db.example.com" not in caplog.text
    assert "user:pass" not in logged and "db.example.com" not in logged


async def test_any_other_failure_is_an_internal_error_with_no_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"lost {SECRET_URL}")

    app = app_of()
    monkeypatch.setattr(Directory, "cards", fails)
    caplog.set_level(logging.DEBUG)
    async with Client(app.server) as client:
        error = await miss(client, INDEX_MD)
    assert error.code == INTERNAL_ERROR
    assert "lost" not in error.message and "user:pass" not in error.message
    assert "RuntimeError" in caplog.text
    assert "user:pass" not in caplog.text


# --- A task (MCP-11, MCP-18, MCP-19) ---

ANONYMOUS = "default/anonymous"  # every in-process read's caller
ENDS = 5.0
# Under this, a call didn't wait the minute it was asked to: room for a machine that pauses.
SOON = 20.0
VSCODE = "http://test/mcp?client=vscode"  # resources off: the resource tools (DLV-6)


def task_uri(task_id: str, wait: str | None = None) -> str:
    return f"a2a://tasks/{task_id}" + (f"?wait={wait}" if wait is not None else "")


async def read_task(
    client: Client, task_id: str, wait: str | None = None
) -> dict[str, Any]:
    return json.loads(await read_text(client, task_uri(task_id, wait)))


@asynccontextmanager
async def two_connections(
    app: QuickMCP, headers: tuple[dict[str, str], ...], url: str = VSCODE
) -> AsyncIterator[tuple[Client, ...]]:
    """Clients of ``app`` over in-process HTTP, one per ``headers``, under one lifespan:
    separate connections to the same server. Each is a client without tasks, so its
    send is path B and returns with the mail waiting (as an MCP task it would hold)."""
    import httpx2
    from fastmcp.client.transports import StreamableHttpTransport

    asgi = app.server.http_app()

    def factory(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=asgi), **kwargs)

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(asgi.router.lifespan_context(asgi))
        clients = [
            await stack.enter_async_context(
                Client(
                    StreamableHttpTransport(
                        url, headers=sent, httpx_client_factory=factory
                    ),
                    mode="legacy",
                )
            )
            for sent in headers
        ]
        yield tuple(clients)


async def accepted(app: QuickMCP, caller: str = ANONYMOUS) -> str:
    """A submitted task of ``caller``'s, its id."""
    from kubed.hotline.domain import SendRequest
    from kubed.hotline.hub import Hub

    docketed(app)
    hub = await app.resolve(Hub)
    done = await hub.accept(
        DEFAULT_TENANT, caller, SendRequest(to="assistant", message="hi")
    )
    return done.record.task_id


async def working(app: QuickMCP, caller: str = ANONYMOUS) -> str:
    """A task of ``caller``'s, working: a wait on it waits."""
    from kubed.hotline.domain import TaskState
    from kubed.hotline.hub import TaskRecords

    task_id = await accepted(app, caller)
    records = await app.resolve(TaskRecords)
    await records.update(
        DEFAULT_TENANT,
        task_id,
        lambda old: old.model_copy(update={"state": TaskState.WORKING, "turn": 1}),
    )
    return task_id


async def timed(client: Client, task_id: str, wait: str) -> tuple[Any, float]:
    import time

    started = time.monotonic()
    read = await read_task(client, task_id, wait)
    return read, time.monotonic() - started


async def test_a_task_reads_as_the_send_result_says_it(app) -> None:
    task_id = await accepted(app)
    async with Client(app.server) as client:
        read = await read_task(client, task_id)
    assert (read["task_id"], read["state"], read["agent"]) == (
        task_id,
        "submitted",
        "assistant",
    )
    assert "backend_state" not in read and "caller" not in read
    # MCP-18: a task still running says to read it again, as the send's result does.
    assert read["status_message"] == (
        f"Still working; read a2a://tasks/{task_id}?wait=30 for completion."
    )


async def test_a_task_waiting_for_approval_says_how_to_answer(app) -> None:
    from kubed.hotline.domain import TaskState
    from kubed.hotline.hub import TaskRecords
    from tests.fakes import pending

    task_id = await accepted(app)
    records = await app.resolve(TaskRecords)
    await records.update(
        DEFAULT_TENANT,
        task_id,
        lambda old: old.model_copy(
            update={
                "state": TaskState.INPUT_REQUIRED,
                "pending_inputs": pending("in_1"),
            }
        ),
    )
    async with Client(app.server) as client:
        read = await read_task(client, task_id)
    assert read["status_message"] == (
        f"Waiting for input: call send_message(to='assistant', "
        f"task_id='{task_id}', inputs={{'in_1': true|false}}); "
        "a reply without inputs accepts them all."
    )


async def timed_miss(client: Client, uri: str) -> tuple[Any, float]:
    import time

    started = time.monotonic()
    error = await miss(client, uri)
    return error, time.monotonic() - started


@pytest.mark.parametrize("wait", [None, "60"])
async def test_another_callers_task_is_the_plain_miss(app, wait: str | None) -> None:
    """With ``?wait=`` too, the miss is the ``changes`` hook's, at once: a working
    task of another caller's never waits, so timing tells nothing either."""
    task_id = await working(app, "default/alice")
    async with Client(app.server) as client:
        theirs, elapsed = await timed_miss(client, task_uri(task_id, wait))
        absent = await miss(client, task_uri("tsk_absent", wait))
    assert (theirs.code, theirs.message) == (
        INVALID_PARAMS,
        f"Resource not found: '{task_uri(task_id, wait)}'",
    )
    assert absent.message == f"Resource not found: '{task_uri('tsk_absent', wait)}'"
    assert elapsed < SOON


@pytest.mark.parametrize("wait", [None, "60"])
async def test_another_tenants_task_is_the_plain_miss(app, wait: str | None) -> None:
    task_id = await working(app)
    async with over_http(app, {"Hotline-Tenant": "work"}) as client:
        error, elapsed = await timed_miss(client, task_uri(task_id, wait))
    assert error.message == f"Resource not found: '{task_uri(task_id, wait)}'"
    assert elapsed < SOON


@pytest.mark.parametrize("task_id", ["a%20b", "x%07", "%20"])
async def test_an_id_no_key_can_hold_is_the_plain_miss(
    app, caplog: pytest.LogCaptureFixture, task_id: str
) -> None:
    caplog.set_level(logging.DEBUG)
    async with Client(app.server) as client:
        error = await miss(client, task_uri(task_id))
    assert error.code == INVALID_PARAMS
    assert error.message.startswith("Resource not found: ")
    assert ": " not in error.message.removeprefix("Resource not found: ")
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_a_wait_ends_on_the_next_write(app) -> None:
    import asyncio

    from kubed.hotline.hub import TaskRecords

    task_id = await working(app)
    records = await app.resolve(TaskRecords)

    async def keep_writing() -> None:
        """Again and again: a write that lands before the read ends no wait."""
        while True:
            await asyncio.sleep(0.1)
            await records.update(
                DEFAULT_TENANT,
                task_id,
                lambda old: old.model_copy(update={"status_message": "halfway"}),
            )

    async with Client(app.server) as client:
        writer = asyncio.create_task(keep_writing())
        try:
            read, elapsed = await timed(client, task_id, "60")
        finally:
            writer.cancel()
    assert (read["state"], read["status_message"]) == (
        "working",
        f"halfway. Still working; read a2a://tasks/{task_id}?wait=30 for completion.",
    )
    assert elapsed < SOON


async def test_a_wait_is_capped_by_hub_max_wait(state) -> None:
    app = state(max_wait=1, default_wait=1)
    task_id = await working(app)
    async with Client(app.server) as client:
        read, elapsed = await timed(client, task_id, "60")
    assert read["state"] == "working"
    assert 0.9 <= elapsed < SOON


async def test_max_wait_zero_reads_at_once(state) -> None:
    app = state(max_wait=0, default_wait=0)
    task_id = await working(app)
    async with Client(app.server) as client:
        read, elapsed = await timed(client, task_id, "60")
    assert read["state"] == "working"
    assert elapsed < SOON


async def test_a_settled_task_reads_at_once_with_a_wait(app) -> None:
    from kubed.hotline.domain import TaskState
    from kubed.hotline.hub import TaskRecords

    task_id = await accepted(app)
    records = await app.resolve(TaskRecords)
    await records.update(
        DEFAULT_TENANT,
        task_id,
        lambda old: old.model_copy(update={"state": TaskState.COMPLETED}),
    )
    async with Client(app.server) as client:
        read, elapsed = await timed(client, task_id, "60")
    assert read["state"] == "completed"
    assert elapsed < SOON


async def test_a_fraction_reads_at_once_and_ms_waits(app) -> None:
    task_id = await working(app)
    async with Client(app.server) as client:
        _, fraction = await timed(client, task_id, "60.5")
        _, millis = await timed(client, task_id, "300ms")
    assert fraction < SOON
    assert 0.25 <= millis < SOON


async def test_a_closed_bus_returns_the_task_as_it_read_it(
    app, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from kubed.mcp.bus import Bus

    from tests.fakes import closed

    task_id = await accepted(app)
    monkeypatch.setattr(Bus, "wait_for", closed)
    async with Client(app.server) as client, asyncio.timeout(ENDS):
        read = await read_task(client, task_id, "5")
    assert (read["task_id"], read["state"]) == (task_id, "submitted")


async def test_a_task_that_expires_under_a_wait_is_the_plain_miss(state) -> None:
    import asyncio

    from kubed.mcp.store import Store

    from kubed.hotline.hub.records import task_key

    app = state(max_wait=1, default_wait=1)
    task_id = await working(app)
    store = await app.resolve(Store)

    async def expire_later() -> None:
        await asyncio.sleep(0.1)
        await store.delete(task_key(DEFAULT_TENANT, task_id))

    expiry = asyncio.ensure_future(expire_later())
    async with Client(app.server) as client:
        error = await miss(client, task_uri(task_id, "5"))
    await expiry
    assert (error.code, error.message) == (
        INVALID_PARAMS,
        f"Resource not found: '{task_uri(task_id, '5')}'",
    )


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (StoreUnavailable(SECRET_URL), "Hotline's store can't be reached; try again."),
        (StoreConflict(SECRET_URL), "Hotline's store is busy; try again."),
    ],
)
async def test_a_store_failure_under_a_task_read_is_a_fixed_miss(
    app,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    text: str,
) -> None:
    from kubed.hotline.hub import TaskRecords

    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise failure

    task_id = await accepted(app)
    monkeypatch.setattr(TaskRecords, "get", fails)
    caplog.set_level(logging.DEBUG)
    async with Client(app.server) as client:
        error = await miss(client, task_uri(task_id, "5"))
    assert error.message == f"Resource not found: '{task_uri(task_id, '5')}': {text}"
    assert "user:pass" not in caplog.text and "db.example.com" not in caplog.text


async def test_a_task_read_names_the_agent_tool_in_the_agents_mode(app) -> None:
    from kubed.hotline.domain import TaskState
    from kubed.hotline.hub import TaskRecords
    from tests.fakes import pending

    task_id = await accepted(app)
    records = await app.resolve(TaskRecords)
    await records.update(
        DEFAULT_TENANT,
        task_id,
        lambda old: old.model_copy(
            update={
                "state": TaskState.INPUT_REQUIRED,
                "pending_inputs": pending("in_1"),
            }
        ),
    )
    # The task is anonymous's: the reader sends no name.
    headers = {
        "Hotline-Tools": "agents",
        "Hotline-Agents": "helper=assistant",
        "Hotline-Agent": None,
    }
    async with over_http(app, headers) as client:
        read = await read_task(client, task_id)
    assert read["status_message"] == (
        f"Waiting for input: call helper(task_id='{task_id}', "
        "inputs={'in_1': true|false}); a reply without inputs accepts them all."
    )


async def raw_read(client: Client, uri: str) -> Any:
    """The error a ``resources/read`` of ``uri`` answers with, ``uri`` sent as written:
    fastmcp's ``Client`` would lowercase its scheme first."""
    with pytest.raises(MCPError) as raised:
        await ext_request(client, "resources/read", uri=uri)
    return raised.value.error


async def test_a_clashing_selection_is_refused_whatever_the_schemes_case() -> None:
    headers = {"Hotline-Agents": "x=assistant,y=assistant"}
    async with over_http(app_of(), headers) as client:
        lower = await raw_read(client, "a2a://agents/_index.md")
        upper = await raw_read(client, "A2A://agents/_index.md")
    assert lower.message.startswith("Hotline-Agents item 2")
    assert (upper.code, upper.message) == (lower.code, lower.message)
