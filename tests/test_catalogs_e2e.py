"""Reading another Hotline's catalog, end to end (BCK-40): the served app, a remote that
serves catalogs built as Hotline builds its own, beside an ``A2AMock`` per agent. Nothing
inside Hotline is faked. A test forces a read rather than wait ``every``."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from kubed.mcp import QuickMCP
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from kubed.hotline.a2a.mapping import catalog_of
from kubed.hotline.backends.live import LiveAgent
from kubed.hotline.backends.outbound import StrangerClient
from kubed.hotline.domain import DEFAULT_TENANT, AgentCard
from kubed.hotline.hub import Catalogs, LiveRecords
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_a2a import SOURCE, A2AMock, card_on, served, task
from tests.served import ENDS, config, serving
from tests.stranger import FakeNetwork, FakeResolver

pytestmark = pytest.mark.unit

CATALOG_TOKEN, BACKEND_TOKEN = "catalog-token", "backend-token"
# A host that is neither the catalog's nor any backend's.
ELSEWHERE = "cards.example.net"


def path_of(source: str, name: str) -> str:
    """The path of ``default/<name>`` on the hub the catalog ``source`` reads."""
    return f"/{source}/agents/default/{name}"


def agent_on(source: str, name: str) -> A2AMock:
    """``name``'s card and JSON-RPC interface, on the hub ``source`` reads."""
    path = path_of(source, name)
    return A2AMock(
        card_on(f"{SOURCE}{path}/a2a"),
        card_path=f"{path}/.well-known/agent-card.json",
        rpc_path=f"{path}/a2a",
    )


class Remote:
    """One host with a hub per catalog, each under ``/<catalog name>``: its catalog
    lists ``listed[source]``, and every agent in ``agents`` answers whether listed or
    not."""

    def __init__(self, *sources: str, names: Sequence[str] = ("bubbles",)) -> None:
        self.listed = {source: list(names) for source in sources}
        self.agents = {
            (source, name): agent_on(source, name)
            for source in sources
            for name in ("bubbles", "otter")
        }
        self.tenant = DEFAULT_TENANT
        self.status = 200
        # The headers of each catalog read, in order.
        self.reads: list[dict[str, str]] = []
        routes = [r for mock in self.agents.values() for r in mock.app.routes]
        catalog = Route("/{source}/.well-known/ai-catalog.json", self._catalog)
        self.app = Starlette(routes=[catalog, *routes])

    def release(self) -> None:
        """Nothing to let go."""

    async def _catalog(self, request: Request) -> Response:
        source = request.path_params["source"]
        self.reads.append(dict(request.headers))
        if self.status != 200:
            return Response(status_code=self.status)
        cards = [
            AgentCard(
                name=name,
                title=name,
                description="",
                kind="a2a",
                status="online",
                skills=[],
            )
            for name in self.listed[source]
        ]
        found = catalog_of(cards, base_url=f"{SOURCE}/{source}", tenant=self.tenant)
        return JSONResponse(
            found.model_dump(mode="json", by_alias=True, exclude_none=True)
        )


def app_of(
    store: dict[str, Any],
    *sources: str,
    agents: Sequence[str] = (),
    taken: str | None = None,
    **catalog: Any,
) -> QuickMCP:
    """An app reading the catalog of each of ``sources``, ``catalog`` added to each
    entry and ``taken`` its ``agents``, with a configured agent for each of
    ``agents``."""
    auth = {"type": "bearer", "token": BACKEND_TOKEN}
    backends = [{"name": "hub", "kind": "a2a", "card_url": "{card}", "auth": auth}]
    configured = [
        {
            "name": name,
            "backend": "hub",
            "description": "Configured here.",
            "params": {
                "card": f"{SOURCE}{path_of('research', name)}"
                "/.well-known/agent-card.json"
            },
        }
        for name in agents
    ]
    catalogs = [
        {
            "name": source,
            "url": f"{SOURCE}/{source}/.well-known/ai-catalog.json",
            "auth": {"type": "bearer", "token": CATALOG_TOKEN},
            "backend": "hub",
            "agents": taken,
            **catalog,
        }
        for source in sources
    ]
    return create_app(
        {
            **config(store),
            "backends": backends,
            "agents": configured,
            "catalogs": catalogs,
        }
    )


async def read(app: QuickMCP, remote: Remote, source: str = "research") -> None:
    """Forces a read of ``source``, after the one its timer makes at the start, so
    that one can't land later over a change the test makes."""
    await until(lambda: remote.reads, timeout=ENDS)
    await (await app.resolve(Catalogs)).read(source)


async def index(client: Client) -> str:
    return (await client.read_resource("a2a://agents/_index.md"))[0].text


async def listed(client: Client, address: str, present: bool = True) -> None:
    """Waits for the stored set to reach the registry, as ``present`` says."""

    async def held() -> bool:
        return (address in await index(client)) is present

    await until(held, timeout=ENDS)


async def send(client: Client, to: str) -> dict[str, Any]:
    arguments = {"to": to, "message": "hi", "wait_seconds": ENDS}
    return (await client.call_tool("send_message", arguments)).structured_content


async def test_a_catalogs_agent_answers_through_hotline(engine) -> None:
    remote = Remote("research")
    bubbles = remote.agents["research", "bubbles"]
    bubbles.answers["SendMessage"] = [task("COMPLETED", "pop")]
    app = app_of(engine, "research", agents=["otter"])
    async with serving(app, remote) as hotline, hotline.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            await read(app, remote)
            await listed(client, "research/bubbles")
            sent = await send(client, "research/bubbles")
            own = (await hotline.http.get("/.well-known/ai-catalog.json")).json()
    assert (sent["state"], sent["message"]) == ("completed", "pop")
    assert {r["authorization"] for r in remote.reads} == {f"Bearer {CATALOG_TOKEN}"}
    headers = [*bubbles.card_seen, *(seen.headers for seen in bubbles.seen)]
    assert [s.method for s in bubbles.seen] == ["SendMessage"]
    assert {h["authorization"] for h in headers} == {f"Bearer {BACKEND_TOKEN}"}
    # A2A-24: Hotline's own catalog is its configured agents only.
    assert [e["displayName"] for e in own["entries"]] == ["otter"]
    assert "research" not in str(own)


async def test_an_agent_added_appears_and_a_removed_one_goes(engine) -> None:
    remote = Remote("research")
    app = app_of(engine, "research")
    async with serving(app, remote) as hotline, hotline.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            await read(app, remote)
            await listed(client, "research/bubbles")
            before = await index(client)
            remote.listed["research"].append("otter")
            await read(app, remote)
            await listed(client, "research/otter")
            remote.listed["research"].remove("bubbles")
            await read(app, remote)
            await listed(client, "research/bubbles", present=False)
            assert "research/otter" in await index(client)
            with pytest.raises(ToolError, match="Unknown agent 'research/bubbles'"):
                await send(client, "research/bubbles")
    assert "research/otter" not in before
    assert remote.agents["research", "bubbles"].seen == []


async def test_a_tenants_catalog_is_read(engine) -> None:
    remote = Remote("research")
    remote.tenant = "acme"
    bubbles = remote.agents["research", "bubbles"]
    bubbles.card = card_on(
        f"{SOURCE}{path_of('research', 'bubbles')}/a2a", tenant="acme"
    )
    bubbles.answers["SendMessage"] = [task("COMPLETED", "pop")]
    app = app_of(engine, "research", tenants=["acme"])
    async with serving(app, remote) as hotline, asyncio.timeout(ENDS):
        acme = {"Hotline-Tenant": "acme"}
        async with hotline.mcp(acme, mode="legacy") as client:
            await read(app, remote)
            await listed(client, "research/bubbles")
            sent = await send(client, "research/bubbles")
        async with hotline.mcp(mode="legacy") as client:
            default = await index(client)
            with pytest.raises(ToolError, match="Unknown agent 'research/bubbles'"):
                await send(client, "research/bubbles")
    assert (sent["state"], sent["message"]) == ("completed", "pop")
    assert "research/" not in default
    assert [s.params["tenant"] for s in bubbles.seen] == ["acme"]


class Answering(FakeNetwork):
    """A ``FakeNetwork`` whose connections answer with ``responses``, one each."""

    def __init__(self, *responses: bytes) -> None:
        super().__init__()
        self.responses = list(responses)

    async def connect_tcp(self, *args: Any, **kwargs: Any) -> Any:
        self.response = self.responses.pop(0)
        return await super().connect_tcp(*args, **kwargs)


async def test_a_card_on_another_host_gets_no_credential(engine) -> None:
    card = f"https://{ELSEWHERE}/card.json"
    interface = f"https://{ELSEWHERE}/a2a"
    answer = {"jsonrpc": "2.0", "id": "1", **task("COMPLETED", "far away")}
    network = Answering(served(card_on(interface)), served(answer))
    resolver = FakeResolver({ELSEWHERE: [["8.8.8.8"]] * 2})

    class Elsewhere(Remote):
        async def _catalog(self, request: Request) -> Response:
            self.reads.append(dict(request.headers))
            entry = {
                "identifier": "urn:air:x:default/bubbles:a2a",
                "type": "application/a2a-agent-card+json",
                "url": card,
            }
            return JSONResponse({"specVersion": "1.0", "entries": [entry]})

    remote = Elsewhere("research")
    app = app_of(engine, "research")
    app.override(StrangerClient, StrangerClient(resolve=resolver, network=network))
    async with serving(app, remote) as hotline, hotline.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            await read(app, remote)
            await listed(client, "research/bubbles")
            sent = await send(client, "research/bubbles")
    assert (sent["state"], sent["message"]) == ("completed", "far away")
    written = [stream.written for stream in network.streams]
    assert [w.split(b" ")[:2] for w in written] == [
        [b"GET", b"/card.json"],
        [b"POST", b"/a2a"],
    ]
    for sent_bytes in written:
        assert b"authorization" not in sent_bytes.lower()
        assert BACKEND_TOKEN.encode() not in sent_bytes
        assert CATALOG_TOKEN.encode() not in sent_bytes


async def test_two_catalogs_with_one_agent_name_both_answer(engine) -> None:
    remote = Remote("research", "ops")
    for source in ("research", "ops"):
        remote.agents[source, "bubbles"].answers["SendMessage"] = [
            task("COMPLETED", f"from {source}")
        ]
    app = app_of(engine, "research", "ops")
    async with serving(app, remote) as hotline, hotline.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            sent = {}
            for source in ("research", "ops"):
                await read(app, remote, source)
                await listed(client, f"{source}/bubbles")
                sent[source] = await send(client, f"{source}/bubbles")
    assert {k: v["message"] for k, v in sent.items()} == {
        "research": "from research",
        "ops": "from ops",
    }
    for source in ("research", "ops"):
        seen = remote.agents[source, "bubbles"].seen
        assert [s.method for s in seen] == ["SendMessage"]


async def test_an_agent_a_restart_deselects_is_gone_at_once(engine) -> None:
    """BCK-39: the running config decides, not the set stored under the one before,
    while the catalog is down."""
    remote = Remote("research", names=["bubbles", "otter"])
    remote.status = 500
    stored = [
        LiveAgent(
            name=name,
            backend="hub",
            params={
                "card": f"{SOURCE}{path_of('research', name)}"
                "/.well-known/agent-card.json"
            },
        )
        for name in ("bubbles", "otter")
    ]
    records = await app_of(engine, "research").resolve(LiveRecords)
    await records.replace("research", stored)
    app = app_of(engine, "research", taken="research/otter")
    async with serving(app, remote) as hotline, hotline.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            await read(app, remote)
            await listed(client, "research/otter")
            with pytest.raises(ToolError, match="Unknown agent 'research/bubbles'"):
                await send(client, "research/bubbles")
    bubbles = remote.agents["research", "bubbles"]
    assert (bubbles.card_seen, bubbles.seen) == ([], [])


async def test_a_catalog_that_is_down_never_stops_the_start(engine, caplog) -> None:
    remote = Remote("research")
    remote.status = 500
    remote.agents["research", "otter"].answers["SendMessage"] = [
        task("COMPLETED", "still here")
    ]
    remote.agents["research", "bubbles"].answers["SendMessage"] = [
        task("COMPLETED", "pop")
    ]
    card = f"{SOURCE}{path_of('research', 'bubbles')}/.well-known/agent-card.json"
    records = await app_of(engine, "research").resolve(LiveRecords)
    stored = LiveAgent(name="bubbles", backend="hub", params={"card": card})
    await records.replace("research", [stored])
    app = app_of(engine, "research", agents=["otter"])
    caplog.set_level(logging.WARNING, logger="kubed.hotline.hub.catalogs")
    async with serving(app, remote) as hotline, hotline.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            await read(app, remote)
            configured = await send(client, "otter")
            earlier = await send(client, "research/bubbles")
    assert (configured["message"], earlier["message"]) == ("still here", "pop")
    assert "catalog research: not read (HTTP 500)" in caplog.messages
