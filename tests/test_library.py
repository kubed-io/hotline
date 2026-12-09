"""The ``a2a://`` library (MCP-7, MCP-19, MCP-23): ``a2a://agents``, the directory as a
folder, and ``a2a://agents/{namespace}/{name}``, an agent's card. Read through a
client of the app, in process or over in-process HTTP when a header is the point."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from fastmcp import Client
from kubed.mcp import QuickMCP
from kubed.mcp.protocol import INTERNAL_ERROR, INVALID_PARAMS, MCPError
from kubed.mcp.store import StoreConflict, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT, Registration
from kubed.hotline.hub import Directory, Members
from kubed.hotline.main import create_app
from tests.conftest import AGENTS, BACKENDS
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
        "io.kubed.hotline/labels": {},
    }


async def test_a_rows_name_is_the_address_to_send_to() -> None:
    """A row outside ``default`` is named ``namespace/name``, as ``to`` takes it; a
    member's labels are in its ``_meta``, and a description's whitespace is made
    single spaces."""
    wordy = {**OPS_A, "description": "Line one.\n\n  Line two."}
    app = app_of([*AGENTS, wordy])
    members = await app.resolve(Members)
    await members.register(
        DEFAULT_TENANT,
        Registration(namespace="repo", name="peer", labels={"team": "party"}),
    )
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
        "peer (online). A live session.",
    )
    assert peer["_meta"] == {
        "io.kubed.hotline/status": "online",
        "io.kubed.hotline/kind": "member",
        "io.kubed.hotline/labels": {"team": "party"},
    }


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


async def test_a_card_of_another_tenants_member_is_the_plain_miss() -> None:
    app = app_of()
    members = await app.resolve(Members)
    await members.register("work", Registration(namespace="repo", name="peer"))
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
    members = await app.resolve(Members)
    await members.register(DEFAULT_TENANT, Registration(namespace="repo", name="peer"))
    read = {"uri": "a2a://agents"}

    async with over_http(app, {}) as client:
        mine = await ext_request(client, "resources/directory/read", **read)
        assert await names(client) == ["assistant", "reviewer"]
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
    monkeypatch.setattr(Members, "find", fails)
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
