"""Accept lists on every door, end to end (A2A-7, MBR-5, MCP-30): the real composition,
its lifespan and Docket worker. A caller an agent's ``accepts`` refuse reads exactly
what it reads for an agent that isn't there, on the MCP tools, the members route and
A2A; an answer always lands; and only a member bound by its key and token lends its
labels. The module takes ``engine``, so it runs on the memory engine and, with a Redis
at hand, on Redis too."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from kubed.mcp import QuickMCP, ToolError

from kubed.hotline.hub import Hub, Mail, Members
from kubed.hotline.main import create_app
from kubed.hotline.member_cli import run
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, Served, config, serving

pytestmark = pytest.mark.unit

KEY = "Hotline-Member-Key"
TOKEN = "Hotline-Member-Token"
CLUSTER = "*/cluster-*"
GHOST_TEXT = {"error": "unknown_agent", "detail": "no such agent"}
NO_AGENT = {"error": "not_found", "detail": "No such agent."}
NO_DEFAULT = {"error": "not_found", "detail": "No default agent."}
PARTY = {"team": "party"}


def build(engine: dict[str, Any]) -> QuickMCP:
    return create_app({**config(engine), "members": {}})


async def join(
    served: Served,
    address: str,
    *,
    accepts: str | None = None,
    labels: dict[str, str] | None = None,
) -> dict[str, str]:
    """Joins ``address`` over HTTP; its key and token, as headers too."""
    namespace, name = address.split("/")
    body: dict[str, Any] = {"namespace": namespace, "name": name}
    if accepts is not None:
        body["accepts"] = accepts
    if labels:
        body["labels"] = labels
    reply = await served.http.post("/members/register", json=body)
    assert reply.status_code == 200, reply.text
    joined = reply.json()
    return {KEY: joined["member_key"], TOKEN: joined["member_token"]}


def sent(to: str, text: str = "hi") -> dict[str, Any]:
    return {"to": to, "message": text, "wait_seconds": 0}


def rpc(method: str, text: str = "hello", id: int = 1) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": id,
        "method": method,
        "params": {
            "message": {
                "messageId": f"m{id}",
                "role": "ROLE_USER",
                "parts": [{"text": text}],
            },
            "configuration": {"returnImmediately": True},
        },
    }


async def a2a(
    served: Served, path: str, method: str, caller: str | None, **more: Any
) -> Any:
    headers = {"A2A-Version": "1.0"}
    if caller:
        headers["Hotline-Agent"] = caller
    return await served.http.post(path, json=rpc(method, **more), headers=headers)


async def refused_mcp(
    served: Served, headers: dict[str, str], tool: str, args: dict[str, Any]
) -> str:
    async with served.mcp(headers, mode="legacy") as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool(tool, args)
    return str(refused.value)


async def test_mcp_send_reads_as_a_ghost(engine) -> None:
    app = create_app(
        {
            **config(engine),
            "agents": [
                *config(engine)["agents"],
                {
                    "name": "guarded",
                    "description": "Takes only the cluster.",
                    "backend": "openai",
                    "model": "gpt-5",
                    "accepts": CLUSTER,
                },
            ],
        }
    )
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            headers = {"Hotline-Agent": "ops/y"}
            refused = await refused_mcp(
                served, headers, "send_message", sent("guarded")
            )
            ghost = await refused_mcp(served, headers, "send_message", sent("ghost"))
    assert "Unknown agent 'guarded'" in refused
    assert refused.replace("'guarded'", "'ghost'") == ghost


async def test_the_agents_mode_tool_reads_as_a_ghost(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            await join(served, "ops/x", accepts=CLUSTER)
            headers = {
                "Hotline-Tools": "agents",
                "Hotline-Agents": "*/*",
                "Hotline-Agent": "ops/y",
            }
            refused = await refused_mcp(served, headers, "x", {"message": "hi"})
            ghost = await refused_mcp(served, headers, "ghost", {"message": "hi"})
    assert "Unknown agent 'ops/x'" in refused
    assert refused.replace("'ops/x'", "'ghost'") == ghost


async def test_the_members_route_reads_as_a_ghost(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            await join(served, "ops/x", accepts=CLUSTER)
            sender = await join(served, "ops/y")
            replies = []
            for to in ("ops/x", "ops/ghost"):
                replies.append(
                    await served.http.post(
                        f"/members/{sender[KEY]}/send",
                        json={"to": to, "text": "hi"},
                        headers={TOKEN: sender[TOKEN]},
                    )
                )
    assert [r.status_code for r in replies] == [404, 404]
    assert [r.json() for r in replies] == [GHOST_TEXT, GHOST_TEXT]


@pytest.mark.parametrize("method", ["SendMessage", "SendStreamingMessage"])
async def test_a2a_send_reads_as_a_ghost(engine, method: str) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            await join(served, "ops/x", accepts=CLUSTER)
            refused = await a2a(served, "/agents/ops/x/a2a", method, "ops/y")
            ghost = await a2a(served, "/agents/ops/ghost/a2a", method, "ops/y")
            card = await served.http.get("/agents/ops/x/.well-known/agent-card.json")
    assert (refused.status_code, refused.json()) == (404, NO_AGENT)
    assert (ghost.status_code, ghost.json()) == (404, NO_AGENT)
    assert card.status_code == 200


async def test_a2a_default_endpoint_refusal_is_no_default(engine) -> None:
    app = create_app(
        {
            **config(engine),
            "agents": [
                {
                    "name": "guarded",
                    "description": "Takes only the cluster.",
                    "backend": "openai",
                    "model": "gpt-5",
                    "accepts": CLUSTER,
                }
            ],
        }
    )
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            refused = await a2a(served, "/a2a", "SendMessage", "ops/y")
            accepted = await a2a(served, "/a2a", "SendMessage", "cluster/cluster-1")
    assert (refused.status_code, refused.json()) == (404, NO_DEFAULT)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["result"]["task"]["id"]


@pytest.mark.parametrize("door", ["mcp", "a2a", "members"])
async def test_an_answer_lands_through_every_door(engine, door: str) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            asker = await join(served, "ops/x", accepts=CLUSTER)
            answerer = await join(served, "ops/y")
            asked = await served.http.post(
                f"/members/{asker[KEY]}/send",
                json={"to": "ops/y", "text": "question"},
                headers={TOKEN: asker[TOKEN]},
            )
            assert asked.status_code == 200, asked.text
            task_id = asked.json()["task_id"]
            if door == "mcp":
                async with served.mcp(answerer, mode="legacy") as client:
                    done = (
                        await client.call_tool("send_message", sent("ops/x", "answer"))
                    ).structured_content
                state = done["state"]
                landed = done["task_id"]
            elif door == "a2a":
                reply = await a2a(
                    served, "/agents/ops/x/a2a", "SendMessage", "ops/y", text="answer"
                )
                assert reply.status_code == 200, reply.text
                task = reply.json()["result"]["task"]
                state, landed = task["status"]["state"], task["id"]
            else:
                reply = await served.http.post(
                    f"/members/{answerer[KEY]}/send",
                    json={"to": "ops/x", "text": "answer"},
                    headers={TOKEN: answerer[TOKEN]},
                )
                assert reply.status_code == 200, reply.text
                state, landed = reply.json()["state"], reply.json()["task_id"]
    assert landed == task_id
    assert state in ("completed", "TASK_STATE_COMPLETED")


async def test_an_accepted_caller_still_sends_through_every_door(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            await join(served, "ops/x", accepts=CLUSTER)
            async with served.mcp(
                {"Hotline-Agent": "cluster/cluster-15"}, mode="legacy"
            ) as client:
                over_mcp = (
                    await client.call_tool("send_message", sent("ops/x"))
                ).structured_content
            over_a2a = await a2a(
                served, "/agents/ops/x/a2a", "SendMessage", "cluster/cluster-15"
            )
    assert over_mcp["state"] == "submitted"
    assert over_a2a.status_code == 200, over_a2a.text
    assert over_a2a.json()["result"]["task"]["status"]["state"] == (
        "TASK_STATE_SUBMITTED"
    )


async def test_only_a_bound_member_lends_its_labels(engine) -> None:
    """R2 end to end: the labels of ``ops/p`` count over its key and token, on the
    members route and MCP, and not for a bare ``Hotline-Agent`` address."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            await join(served, "ops/x", accepts="label:team=party")
            party = await join(served, "ops/p", labels=PARTY)
            routed = await served.http.post(
                f"/members/{party[KEY]}/send",
                json={"to": "ops/x", "text": "hi"},
                headers={TOKEN: party[TOKEN]},
            )
            async with served.mcp(party, mode="legacy") as client:
                bound = (
                    await client.call_tool("send_message", sent("ops/x"))
                ).structured_content
            asserted = await refused_mcp(
                served, {"Hotline-Agent": "ops/p"}, "send_message", sent("ops/x")
            )
            over_a2a = await a2a(served, "/agents/ops/x/a2a", "SendMessage", "ops/p")
    assert routed.status_code == 200, routed.text
    assert bound["state"] == "submitted"
    assert "Unknown agent 'ops/x'" in asserted
    assert (over_a2a.status_code, over_a2a.json()) == (404, NO_AGENT)


class OnLoop:
    """A hub service as the CLI's own thread sees it: each call hops to ``loop``."""

    def __init__(self, service: Any, loop: asyncio.AbstractEventLoop) -> None:
        self._service, self._loop = service, loop

    def __getattr__(self, name: str) -> Callable[..., Any]:
        method = getattr(self._service, name)

        async def call(*args: Any, **kwargs: Any) -> Any:
            return await asyncio.wrap_future(
                asyncio.run_coroutine_threadsafe(method(*args, **kwargs), self._loop)
            )

        return call


class Bridge(httpx2.BaseTransport):
    """A synchronous client's way into the served app, from a thread: each request
    hops to ``loop`` and goes through ``served.http``."""

    def __init__(self, served: Served, loop: asyncio.AbstractEventLoop) -> None:
        self._served, self._loop = served, loop

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        content = request.read()

        async def call() -> httpx2.Response:
            got = await self._served.http.request(
                request.method,
                str(request.url),
                headers=request.headers,
                content=content,
            )
            return httpx2.Response(
                got.status_code, headers=got.headers, content=got.content
            )

        future = asyncio.run_coroutine_threadsafe(call(), self._loop)
        return future.result(ENDS)


async def member_send(
    served: Served,
    mode: str,
    held: dict[str, str],
    to: str,
    text: str,
    capfd: Any,
) -> tuple[int, str, str]:
    """``hotline member send`` as the member holding ``held``: its exit code, stdout
    and stderr, run on a thread so the served app keeps its loop."""
    loop = asyncio.get_running_loop()
    environ = {"HOTLINE_MEMBER_KEY": held[KEY], "HOTLINE_MEMBER_TOKEN": held[TOKEN]}
    argv = ["send", to, text]
    if mode == "http":
        code = await asyncio.to_thread(
            run,
            argv,
            {**environ, "HOTLINE_URL": "http://test"},
            None,
            client_factory=lambda **kw: httpx2.Client(
                transport=Bridge(served, loop), **kw
            ),
        )
    else:
        app = served.app
        members = OnLoop(await app.resolve(Members), loop)
        mail = OnLoop(await app.resolve(Mail), loop)
        hub = OnLoop(await app.resolve(Hub), loop)
        code = await asyncio.to_thread(
            run,
            argv,
            environ,
            None,
            members_of=lambda: _ready(members),
            mail_of=lambda: _ready(mail),
            hub_of=lambda: _ready(hub),
        )
    out, err = capfd.readouterr()
    return code, out, err


async def _ready(service: Any) -> Any:
    return service


@pytest.mark.parametrize("mode", ["http", "store"])
async def test_member_send_reads_as_a_ghost_and_an_answer_lands(
    engine, mode: str, capfd
) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            asker = await join(served, "ops/x", accepts=CLUSTER)
            answerer = await join(served, "ops/y")
            asked = await served.http.post(
                f"/members/{asker[KEY]}/send",
                json={"to": "ops/y", "text": "question"},
                headers={TOKEN: asker[TOKEN]},
            )
            answered = await member_send(served, mode, answerer, "ops/x", "hi", capfd)
    # ops/x asked first, so ops/y's send is the answer, though ops/x refuses ops/y.
    assert asked.status_code == 200, asked.text
    code, out, err = answered
    assert (code, err) == (0, "")
    done = json.loads(out)
    assert done == {"task_id": asked.json()["task_id"], "state": "completed"}


@pytest.mark.parametrize("mode", ["http", "store"])
async def test_member_send_to_a_refusing_agent_reads_as_a_ghost(
    engine, mode: str, capfd
) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            await join(served, "ops/x", accepts=CLUSTER)
            sender = await join(served, "ops/y")
            refused = await member_send(served, mode, sender, "ops/x", "hi", capfd)
            ghost = await member_send(served, mode, sender, "ops/ghost", "hi", capfd)
    assert refused[0] == ghost[0] == 1
    assert refused[1:] == ghost[1:]
    assert "no such agent" in refused[2]


@pytest.mark.parametrize("mode", ["http", "store"])
async def test_member_send_is_admitted_by_its_label(engine, mode: str, capfd) -> None:
    """R2 on the CLI: a member that proves itself by key and token lends its labels,
    whether it goes through the route or the store."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            await join(served, "ops/x", accepts="label:team=party")
            sender = await join(served, "ops/p", labels=PARTY)
            sent_ = await member_send(served, mode, sender, "ops/x", "hi", capfd)
    code, out, err = sent_
    assert (code, err) == (0, "")
    assert json.loads(out)["state"] == "submitted"
