"""One caller per address, on every door (#60, MCP-1, MCP-2, A2A-8, MBR-7, MAIL-2).

``Hotline-Agent`` (and ``?agent=``) is a name or ``namespace/name``; a bare name is in
``default``. So ``alice`` and ``default/alice`` are one caller and ``ops/alice`` another.
Each test builds its callers through a door (MCP, A2A, the member routes) and reads back
through a door, never through a hub seeded with a bare name. The module takes ``engine``,
so it runs on the memory engine and on Redis.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

import httpx2
import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import ToolError
from kubed.mcp.protocol import MCPError
from kubed.mcp.queue import Inbox
from kubed.mcp.store import Store

from kubed.hotline.caller import BAD_AGENT
from kubed.hotline.config import canonical
from kubed.hotline.domain import DEFAULT_TENANT, Registration, TaskQuery, TaskState
from kubed.hotline.hub import Hub, Members, TaskRecords
from kubed.hotline.hub.member_records import box_name
from tests.a2a_client import rpc
from tests.fakes import completed, wire
from tests.test_agent_tools import over_http
from tests.test_visibility import KEY_HEADER, TOKEN_HEADER

pytestmark = pytest.mark.unit

ENDS = 5.0
AGENT = "Hotline-Agent"
NOT_FOUND = "Resource not found: 'a2a://tasks/{}'"
HELLO = {"message": {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "hi"}]}}
SEND = {"to": "ops/bob", "message": "hi", "wait_seconds": 0}
BAD = [
    "a/b/c",
    "/x",
    "x/",
    "x//y",
    "X/y",
    "x /y",
    "*/x",
    "label:x",
    "claude:abc",
    f"{'a' * 65}/x",
]


@pytest.fixture
def app(state):
    return state()


async def join(app, namespace: str, name: str) -> Any:
    members = await app.resolve(Members)
    return await members.register(
        DEFAULT_TENANT, Registration(namespace=namespace, name=name)
    )


def creds(joined: Any, **more: str) -> dict[str, str]:
    return {KEY_HEADER: joined.member_key, TOKEN_HEADER: joined.member_token, **more}


async def send(app, headers: dict[str, str], to: str = "ops/bob", **more: Any) -> str:
    """One MCP send from ``headers``' connection; returns the task id."""
    async with over_http(app, headers) as client:
        sent = await client.call_tool(
            "send_message", {"to": to, "message": "hi", "wait_seconds": 0, **more}
        )
    return sent.structured_content["task_id"]


async def read_in(client: Any, task_id: str) -> Any:
    """``a2a://tasks/<task_id>`` read on ``client``'s connection."""
    got = await client.read_resource(f"a2a://tasks/{task_id}")
    return json.loads(got[0].text)


async def read(app, headers: dict[str, str], task_id: str) -> Any:
    async with over_http(app, headers) as client:
        return await read_in(client, task_id)


async def cancel(app, headers: dict[str, str], task_id: str) -> Any:
    async with over_http(app, headers) as client:
        got = await client.call_tool("cancel_task", {"task_id": task_id})
    return got.structured_content


async def unseen(app, headers: dict[str, str], task_id: str) -> None:
    async with over_http(app, headers) as client:
        with pytest.raises(MCPError) as refused:
            await client.read_resource(f"a2a://tasks/{task_id}")
    assert refused.value.error.message == NOT_FOUND.format(task_id)


async def take(app, member: Any) -> list[dict[str, Any]]:
    inbox = await app.resolve(Inbox)
    box = box_name(DEFAULT_TENANT, member.member_key)
    return [m for _, m in await inbox.take(box, reader="the-test", count=10)]


# One caller per address.


async def test_a_bare_name_and_its_default_address_are_one_caller(app) -> None:
    await join(app, "ops", "bob")
    task_id = await send(app, {AGENT: "alice"})
    for headers in ({AGENT: "default/alice"}, {AGENT: "alice"}):
        assert (await read(app, headers, task_id))["task_id"] == task_id
    for url in ("agent=default/alice", "agent=alice"):
        async with over_http(app, url=f"http://test/mcp?{url}") as client:
            got = await read_in(client, task_id)
        assert got["task_id"] == task_id
    await unseen(app, {AGENT: "bob"}, task_id)
    await unseen(app, {AGENT: "ops/alice"}, task_id)
    gone = await cancel(app, {AGENT: "default/alice"}, task_id)
    assert gone["state"] == "cancelled"
    assert (await read(app, {AGENT: "alice"}, task_id))["state"] == "cancelled"


async def test_the_open_list_is_one_for_a_bare_name_and_its_default_address(
    app,
) -> None:
    bob = await join(app, "ops", "bob")
    first = await send(app, {AGENT: "alice"})
    second = await send(app, {AGENT: "default/alice"})
    other = await send(app, {AGENT: "ops/alice"})
    hub = await app.resolve(Hub)
    one = await hub.get(DEFAULT_TENANT, "default/alice", first)
    two = await hub.get(DEFAULT_TENANT, "default/alice", second)
    assert (one.state, two.state) == (TaskState.SUBMITTED, TaskState.SUBMITTED)
    records = await app.resolve(TaskRecords)
    listed = await records.open_tasks(DEFAULT_TENANT, "default/alice", "ops/bob")
    assert [r.task_id for r in listed] == [first, second]
    assert await records.open_tasks(DEFAULT_TENANT, "alice", "ops/bob") == listed
    assert (await hub.get(DEFAULT_TENANT, "ops/alice", other)).state == (
        TaskState.SUBMITTED
    )
    assert len(await take(app, bob)) == 3


async def test_a_namespaced_caller_keeps_its_namespace_in_every_key(app) -> None:
    bob = await join(app, "ops", "bob")
    task_id = await send(app, {AGENT: "cluster/cluster-15"})
    store = await app.resolve(Store)
    keys = {k async for k in store.keys("")}
    assert "t:default:idx:caller:cluster/cluster-15" in keys
    assert "t:default:open:cluster/cluster-15:ops/bob" in keys
    assert any(k.startswith("t:default:ctx:cluster/cluster-15:ops/bob:") for k in keys)
    assert not [k for k in keys if re.search(r"(?<!cluster/)cluster-15", k)]
    records = await app.resolve(TaskRecords)
    assert (await records.get(DEFAULT_TENANT, task_id)).caller == "cluster/cluster-15"
    [message] = await take(app, bob)
    assert message["from"] == "cluster/cluster-15"


async def test_a_bare_name_is_stored_in_default(app) -> None:
    await join(app, "ops", "bob")
    task_id = await send(app, {AGENT: "alice"})
    store = await app.resolve(Store)
    keys = {k async for k in store.keys("")}
    assert "t:default:idx:caller:default/alice" in keys
    assert "t:default:open:default/alice:ops/bob" in keys
    assert not [k for k in keys if re.search(r"(?<!default/)alice", k)]
    records = await app.resolve(TaskRecords)
    assert (await records.get(DEFAULT_TENANT, task_id)).caller == "default/alice"


async def test_one_name_in_two_namespaces_is_two_callers(app) -> None:
    await join(app, "ops", "bob")
    callers = ("cluster/x", "actions/x", "x")
    ids = {who: await send(app, {AGENT: who}) for who in callers}
    hub = await app.resolve(Hub)
    for who, task_id in ids.items():
        stored = await hub.get(DEFAULT_TENANT, canonical(who), task_id)
        assert stored.state == TaskState.SUBMITTED
        for other in callers:
            if other != who:
                await unseen(app, {AGENT: other}, task_id)


# Answering.


async def test_a_member_answers_a_namespaced_caller_by_its_from(app) -> None:
    bob = await join(app, "ops", "bob")
    task_id = await send(app, {AGENT: "cluster/cluster-15"})
    [message] = await take(app, bob)
    async with over_http(app, creds(bob)) as client:
        await client.call_tool(
            "send_message",
            {"to": message["from"], "message": "done", "wait_seconds": 0},
        )
    got = await read(app, {AGENT: "cluster/cluster-15"}, task_id)
    assert got["state"] == "completed"
    assert got["message"] == "done"


async def test_a_member_answers_a_bare_caller_by_either_form(app) -> None:
    bob = await join(app, "ops", "bob")
    for form in ("alice", "default/alice"):
        task_id = await send(app, {AGENT: "alice"})
        [message] = await take(app, bob)
        assert message["from"] == "alice"
        async with over_http(app, creds(bob)) as client:
            await client.call_tool(
                "send_message", {"to": form, "message": "ok", "wait_seconds": 0}
            )
        assert (await read(app, {AGENT: "alice"}, task_id))["state"] == "completed"


# A self-asserted address.


async def test_a_self_asserted_address_answers_as_its_member(app) -> None:
    mine = await join(app, "cluster", "cluster-15")
    bob = await join(app, "ops", "bob")
    # bob asks the member; the task waits for its answer.
    async with over_http(app, creds(bob)) as client:
        sent = await client.call_tool(
            "send_message",
            {"to": "cluster/cluster-15", "message": "q", "wait_seconds": 0},
        )
    task_id = sent.structured_content["task_id"]
    assert [m["from"] for m in await take(app, mine)] == ["ops/bob"]
    # A connection that only says who it is answers as that member.
    async with over_http(app, {AGENT: "cluster/cluster-15"}) as client:
        await client.call_tool(
            "send_message", {"to": "ops/bob", "message": "a", "wait_seconds": 0}
        )
        # ... but is not the member for its mail: its inbox is not found.
        with pytest.raises(MCPError) as missing:
            await client.read_resource("a2a://inbox/_next")
    assert missing.value.error.message == "Resource not found: 'a2a://inbox/_next'"
    assert (await read(app, creds(bob), task_id))["state"] == "completed"
    # No message to bob: only the notice of its own task (MAIL-22).
    assert [(m["task_id"], m.get("state")) for m in await take(app, bob)] == [
        (task_id, "completed")
    ]


async def test_a_self_asserted_address_reads_its_members_tasks(app) -> None:
    await join(app, "ops", "bob")
    mine = await join(app, "cluster", "cluster-15")
    task_id = await send(app, creds(mine))
    by_header = await read(app, {AGENT: "cluster/cluster-15"}, task_id)
    assert by_header["task_id"] == task_id
    # The ``?agent=`` form is the same caller.
    async with over_http(
        app, url="http://test/mcp?agent=cluster%2Fcluster-15"
    ) as client:
        got = await read_in(client, task_id)
    assert got["task_id"] == task_id
    await unseen(app, {AGENT: "cluster-15"}, task_id)


# Path A.


@pytest.fixture
def served(app, scripted):
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    return app


async def test_path_a_keeps_the_namespaced_caller(served, scripted) -> None:
    scripted.results = [completed("done")]
    async with over_http(served, {AGENT: "cluster/cluster-15"}) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "hi"}
        )
        out = (await asyncio.wait_for(task.result(), ENDS)).structured_content
    hub = await served.resolve(Hub)
    record = await hub.get(DEFAULT_TENANT, "cluster/cluster-15", out["task_id"])
    assert record.caller == "cluster/cluster-15"
    with pytest.raises(Exception, match="not found"):
        await hub.get(DEFAULT_TENANT, "default/cluster-15", out["task_id"])
    await unseen(served, {AGENT: "cluster-15"}, out["task_id"])


async def test_path_a_takes_a_bare_name_as_default(served, scripted) -> None:
    scripted.results = [completed("done")]
    async with over_http(served, {AGENT: "alice"}) as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "hi"}
        )
        out = (await asyncio.wait_for(task.result(), ENDS)).structured_content
    for who in ("alice", "default/alice"):
        got = await read(served, {AGENT: who}, out["task_id"])
        assert got["task_id"] == out["task_id"]
    await unseen(served, {AGENT: "ops/alice"}, out["task_id"])


# A2A.


@pytest.fixture
async def http(app, hub) -> AsyncIterator[httpx2.AsyncClient]:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def code_of(answer: httpx2.Response) -> tuple[int, str]:
    error = answer.json()["error"]
    return error["code"], error["message"]


async def test_a2a_takes_a_namespaced_caller(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [completed(), completed()]
    sent = await rpc(http, "SendMessage", HELLO, headers={AGENT: "cluster/cluster-15"})
    task_id = sent.json()["result"]["task"]["id"]
    path = "/agents/assistant/a2a"
    got = await rpc(
        http, "GetTask", {"id": task_id}, path=f"{path}?agent=cluster/cluster-15"
    )
    assert got.json()["result"]["id"] == task_id
    quoted = await rpc(
        http, "GetTask", {"id": task_id}, path=f"{path}?agent=cluster%2Fcluster-15"
    )
    assert quoted.json()["result"]["id"] == task_id
    for who in (None, "cluster-15", "default/cluster-15"):
        miss = await rpc(http, "GetTask", {"id": task_id}, headers={AGENT: who})
        assert code_of(miss)[0] == -32001
    # An unnamed client is ``default/a2a``, which ``a2a`` also names.
    mine = await rpc(http, "SendMessage", HELLO)
    mine_id = mine.json()["result"]["task"]["id"]
    for who in (None, "a2a", "default/a2a"):
        found = await rpc(http, "GetTask", {"id": mine_id}, headers={AGENT: who})
        assert found.json()["result"]["id"] == mine_id
    other = await rpc(http, "GetTask", {"id": mine_id}, headers={AGENT: "ops/a2a"})
    assert code_of(other)[0] == -32001


async def test_an_unnamed_mcp_caller_reads_its_own_tasks(app) -> None:
    await join(app, "ops", "bob")
    task_id = await send(app, {})
    for headers in ({}, {AGENT: "anonymous"}, {AGENT: "default/anonymous"}):
        assert (await read(app, headers, task_id))["task_id"] == task_id
    await unseen(app, {AGENT: "a2a"}, task_id)


# A bad address, refused everywhere with the header's name and no echo.


@pytest.mark.parametrize("value", BAD)
async def test_a_bad_address_is_refused_on_mcp_and_writes_nothing(app, value) -> None:
    await join(app, "ops", "bob")
    store = await app.resolve(Store)
    before = {k async for k in store.keys("")}
    for via in ("header", "query"):
        if via == "header":
            opened = over_http(app, {AGENT: value})
        else:
            opened = over_http(
                app, url=f"http://test/mcp?agent={quote(value, safe='')}"
            )
        async with opened as client:
            with pytest.raises(MCPError) as listed:
                await client.list_tools()
            with pytest.raises(ToolError) as sent:
                await client.call_tool("send_message", SEND)
            with pytest.raises(MCPError) as resource:
                await client.read_resource("a2a://tasks/tsk_1")
        assert listed.value.error.message == BAD_AGENT
        assert resource.value.error.message == BAD_AGENT
        assert str(sent.value) == BAD_AGENT
        assert value not in BAD_AGENT
    assert {k async for k in store.keys("")} == before


@pytest.mark.parametrize("value", BAD)
async def test_a_bad_address_is_refused_on_a2a_and_writes_nothing(
    http, hub, app, value
) -> None:
    store = await app.resolve(Store)
    before = {k async for k in store.keys("")}
    by_header = await rpc(http, "SendMessage", HELLO, headers={AGENT: value})
    assert by_header.status_code == 200
    assert code_of(by_header) == (-32602, BAD_AGENT)
    by_query = await rpc(
        http,
        "SendMessage",
        HELLO,
        path=f"/agents/assistant/a2a?agent={quote(value, safe='')}",
    )
    assert code_of(by_query) == (-32602, BAD_AGENT)
    assert {k async for k in store.keys("")} == before


async def test_an_encoded_slash_is_a_slash_only_in_the_query(app) -> None:
    await join(app, "ops", "bob")
    task_id = await send(app, {AGENT: "cluster/x"})
    async with over_http(app, url="http://test/mcp?agent=cluster%2Fx") as client:
        got = await read_in(client, task_id)
    assert got["task_id"] == task_id
    async with over_http(app, {AGENT: "cluster%2Fx"}) as client:
        with pytest.raises(MCPError) as refused:
            await read_in(client, task_id)
    assert refused.value.error.message == BAD_AGENT


@pytest.mark.parametrize("value", BAD)
async def test_a_bad_address_never_reaches_the_member_routes(app, value) -> None:
    """The member routes read only the key and the token: the caller is the member's
    address, so a header they do not read is neither refused nor taken for the sender."""
    await join(app, "ops", "bob")
    sender = await join(app, "ops", "x")
    asgi = app.server.http_app()
    transport = httpx2.ASGITransport(app=asgi)
    async with (
        asgi.router.lifespan_context(asgi),
        httpx2.AsyncClient(transport=transport, base_url="http://test") as web,
    ):
        sent = await web.post(
            f"/members/{sender.member_key}/send",
            json={"to": "ops/bob", "text": "hi"},
            headers={"Hotline-Member-Token": sender.member_token, AGENT: value},
        )
    assert sent.status_code == 200, sent.text
    hub = await app.resolve(Hub)
    page = await hub.list_tasks(DEFAULT_TENANT, "ops/x", TaskQuery(agent="ops/bob"))
    assert [t.caller for t in page.tasks] == ["ops/x"]
