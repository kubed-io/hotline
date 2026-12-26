"""What a caller is shown: the tool listing per mode (MCP-4), the tasks switch (MCP-5),
the instructions (MCP-20), ``a2a://tasks/`` (MCP-19) and the hotline skill (MCP-21).

A header is a live HTTP request's, so most of these serve the app over in-process
HTTP (Task 1's findings). FastMCP's ``Client`` declares the tasks extension in every
request's ``_meta``; a legacy-era client declares none.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import Component, Context, Middleware, QuickMCP, ToolError, load_config
from kubed.mcp.protocol import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    MCPError,
    TasksExtension,
    types,
)

from kubed.hotline.caller import BAD_AGENT, Caller, caller_of
from kubed.hotline.domain import DEFAULT_TENANT, InvalidRequest, SendRequest
from kubed.hotline.hub import Hub, TaskRecords, Turns
from kubed.hotline.main import build, components
from kubed.hotline.mcp.instructions import INSTRUCTIONS, OFF, instructions
from kubed.hotline.mcp.membership import MEMBER_TOOLS
from kubed.hotline.mcp.visibility import LISTINGS, _strip_tasks
from tests.fakes import CALLER, Scripted, completed, docketed, naming
from tests.test_caller import _request

pytestmark = pytest.mark.unit

EVERY = ["cancel_task", "join", "leave", "send_message"]
# What a tasks client is shown in the directory mode: it cancels with tasks/cancel.
TASKS_CLIENT = ["join", "leave", "send_message"]
TASKS = TasksExtension.identifier
CAPS = types.CLIENT_CAPABILITIES_META_KEY
ENDS = 5.0


@asynccontextmanager
async def over_http(
    app: QuickMCP,
    headers: dict[str, str | None] | None = None,
    url: str = "http://test/mcp",
    **options: Any,
) -> AsyncIterator[Client]:
    """A client of ``app`` over in-process HTTP at ``url``, sending ``headers``, named
    ``tester`` unless they say otherwise (``tests.fakes.naming``): it binds no port,
    and runs the lifespan with a real Docket."""
    asgi = app.server.http_app()

    def factory(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=asgi), **kwargs)

    transport = StreamableHttpTransport(
        url, headers=naming(headers, url), httpx_client_factory=factory
    )
    async with asgi.router.lifespan_context(asgi), Client(transport, **options) as c:
        yield c


async def listed(client: Client) -> list[str]:
    return sorted(tool.name for tool in await client.list_tools())


@pytest.fixture
def served(app, scripted: Scripted):
    """The app, ``scripted`` answering for every agent."""
    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    app.override(OpenAIResponsesBackend, scripted)
    return app


# tools/list (MCP-4).


VSCODE = "http://test/mcp?client=vscode"  # resources off (DLV-6)
AGENTS_MODE = {"Hotline-Tools": "agents", "Hotline-Agents": "assistant"}


async def test_the_directory_mode_lists_send_message(served) -> None:
    """A tasks client cancels with tasks/cancel: it isn't listed cancel_task."""
    async with over_http(served) as client:
        assert await listed(client) == TASKS_CLIENT


async def test_the_agents_mode_lists_the_agent_tools(served) -> None:
    async with over_http(served, AGENTS_MODE) as client:
        assert await listed(client) == ["assistant", "join", "leave"]


async def test_resources_off_gets_the_resource_tools_in_every_mode(served) -> None:
    """A client that can't read resources reads a2a:// through kubed-mcp's resource
    tools, in the agents mode too: there is no other way to read a task."""
    async with over_http(served, url=VSCODE) as client:
        assert await listed(client) == [
            "join",
            "leave",
            "list_resources",
            "read_resource",
            "send_message",
        ]
    async with over_http(served, AGENTS_MODE, url=VSCODE) as client:
        assert await listed(client) == [
            "assistant",
            "join",
            "leave",
            "list_resources",
            "read_resource",
        ]
    async with over_http(served, {"Hotline-Tools": "off"}, url=VSCODE) as client:
        assert await listed(client) == []


async def test_no_text_names_a_removed_tool(mcp) -> None:
    """MCP-13, MCP-20, MCP-21, MCP-22: every text a model reads names a2a://
    addresses, never list_agents or get_task."""
    import pathlib

    from kubed.hotline.mcp import tools

    skill = (
        pathlib.Path(tools.__file__).parent.parent / "plugin/skills/hotline/SKILL.md"
    ).read_text()
    caller = Caller(agent="alice", tenant=DEFAULT_TENANT)
    written = {mode: write(caller) for mode, write in INSTRUCTIONS.items()}
    send = await mcp.get_tool("send_message")
    texts = {
        **written,
        "skill": skill,
        "send_message": send.description or "",
        "fields": json.dumps(send.parameters),
        "still": tools.STILL_WORKING,
        "polls": tools.POLL_BUSY + tools.POLL_DOWN + tools.POLL_FAILED,
    }
    for name, text in texts.items():
        assert "list_agents" not in text, name
        assert "get_task" not in text, name
    assert "a2a://agents/_index.md" in written["directory"]
    for mode in ("directory", "agents"):
        assert "a2a://tasks/" in written[mode], mode
        assert "cancel_task(task_id)" in written[mode], mode
    assert "a2a://agents/_index.md" in skill and "a2a://tasks/" in skill
    # MCP-21: the skill teaches inputs, cancel_task and the dismissed task, never decision.
    flat_skill = " ".join(skill.split())
    assert "send_message(to, task_id, inputs=" in flat_skill
    assert "`cancel_task(task_id)`" in flat_skill
    assert (
        "A reply with no `inputs`" in flat_skill
        and "accepts every pending input" in flat_skill
    )
    assert (
        "read `a2a://tasks/<task_id>` and answer with `send_message(to, task_id, inputs)`"
        in flat_skill
    )
    assert "decision" not in skill
    assert tools.STILL_WORKING == (
        "Still working; read a2a://tasks/{task_id}?wait=30 for completion."
    )
    assert tools.POLL_BUSY == "Hotline's store is busy; read a2a://tasks/{task_id}."
    assert tools.POLL_DOWN == (
        "Hotline's store can't be reached; read a2a://tasks/{task_id}."
    )
    assert tools.POLL_FAILED == (
        "Hotline couldn't finish the call ({type}); read a2a://tasks/{task_id}."
    )


async def test_no_request_lists_every_tool(mcp) -> None:
    """The wiki generator lists outside any request: every tool."""
    assert sorted(t.name for t in await mcp.server.list_tools()) == EVERY


async def test_directory_lists_every_tool(mcp) -> None:
    for headers in ({}, {"Hotline-Tools": "directory"}):
        async with over_http(mcp, headers, mode="legacy") as client:
            assert await listed(client) == EVERY


async def test_off_lists_none_but_every_tool_still_runs(mcp) -> None:
    """Hidden is not disabled: each call is dispatched to its tool, which answers or
    refuses as it would listed."""
    async with over_http(mcp, {"Hotline-Tools": "off"}) as client:
        assert await listed(client) == []
        result = await client.call_tool(
            "read_resource", {"uri": "a2a://agents/_index.json"}
        )
        with pytest.raises(ToolError) as missing:
            await client.call_tool("cancel_task", {"task_id": "tsk_1"})
        with pytest.raises(ToolError) as unknown:
            await client.call_tool("send_message", {"to": "nobody", "message": "hi"})
    rows = json.loads(result.content[0].text)
    assert [row["name"] for row in rows] == ["assistant", "reviewer", CALLER]
    assert str(missing.value) == "Task 'tsk_1' not found."
    assert str(unknown.value) == (
        "Unknown agent 'nobody'. Available agents: assistant. "
        "Read a2a://agents/_index.md to inspect."
    )


async def test_a_tasks_client_is_not_shown_cancel_task(mcp) -> None:
    """``cancel_task`` stands in for ``tasks/cancel`` (MCP-4): a tasks client, one
    declaring the extension with ``Hotline-Tasks: auto``, isn't shown it; a client
    without the extension, or with ``Hotline-Tasks: off``, is."""
    for headers in ({}, {"Hotline-Tasks": "auto"}):
        async with over_http(mcp, headers) as client:
            assert await listed(client) == TASKS_CLIENT
        async with over_http(mcp, headers, mode="legacy") as client:
            assert await listed(client) == EVERY
    for options in ({}, {"mode": "legacy"}):
        async with over_http(mcp, {"Hotline-Tasks": "off"}, **options) as client:
            assert await listed(client) == EVERY
    # On stdio too: the caller is the default, and the client declares tasks.
    async with Client(mcp.server) as client:
        assert await listed(client) == TASKS_CLIENT


def test_the_listings_per_mode() -> None:
    names = ("send_message", "cancel_task", "read_resource")
    assert LISTINGS["directory"](names, False) == names
    assert LISTINGS["directory"](names, True) == ("send_message", "read_resource")
    assert LISTINGS["off"](names, False) == ()
    assert LISTINGS["off"](names, True) == ()


# A bad header, refused with its own text (MCP-1).


@pytest.mark.parametrize("value", ["a:b", "a b", "a" * 65])
async def test_a_bad_agent_on_a_tasked_send_message_is_refused_with_its_text(
    served, value: str
) -> None:
    """``HotlineVisibility`` runs before the carry, which would make it an internal
    error; the value is never echoed."""
    async with over_http(served, {"Hotline-Agent": value}) as client:
        # The client declares tasks, so this call of an optional-task tool is tasked.
        with pytest.raises(ToolError) as called:
            await client.call_tool("send_message", {"to": "assistant", "message": "hi"})
        with pytest.raises(MCPError) as listing:
            await client.list_tools()
    assert str(called.value) == BAD_AGENT
    assert (listing.value.error.code, listing.value.error.message) == (
        INVALID_REQUEST,
        BAD_AGENT,
    )
    for refused in (str(called.value), listing.value.error.message):
        assert value not in refused


# tools/call and the tasks extension (MCP-5).


async def test_tasks_off_runs_path_b(served, scripted, monkeypatch) -> None:
    """A tasks client with ``Hotline-Tasks: off`` runs in the foreground: the turn is
    queued (path B), never run as the call's own task."""
    queued: list[tuple[str, int]] = []
    real = Turns.enqueue

    async def enqueue(self: Turns, tenant: str, task_id: str, number: int) -> str:
        queued.append((task_id, number))
        return await real(self, tenant, task_id, number)

    monkeypatch.setattr(Turns, "enqueue", enqueue)
    scripted.results = [completed("first"), completed("second")]
    async with over_http(served, {"Hotline-Tasks": "off"}) as client:
        with pytest.raises(ToolError, match="did not run as a task"):
            await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "hi"}
            )
        result = await asyncio.wait_for(
            client.call_tool("send_message", {"to": "assistant", "message": "again"}),
            ENDS,
        )
    out = result.structured_content
    assert (out["state"], out["message"]) == ("completed", "second")
    assert len(queued) == 2


class _Inner(Middleware):
    """Records what the tasks extension will read, inside ``HotlineVisibility``."""

    def __init__(self) -> None:
        self.seen: list[Any] = []

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        ctx = context.fastmcp_context
        self.seen.append(
            (
                ctx.request_context.meta[CAPS]["extensions"].get(TASKS),
                ctx.client_extension_settings(TASKS),
            )
        )
        return await call_next(context)


class _Added(Component):
    def __init__(self, middleware: Middleware) -> None:
        self._middleware = middleware

    def register(self, mcp: QuickMCP, section: Any) -> None:
        mcp.add_middleware(self._middleware)


async def test_visibility_runs_before_the_tasks_extension() -> None:
    """The order (``HotlineVisibility`` before ``_Carry``, and both before the tasks
    extension) and the field it strips (Task 1's findings)."""
    inner = _Inner()
    app = build(load_config(components=(*components(), _Added(inner)), config={}))
    names = [type(m).__name__ for m in app.server.middleware]
    assert names.index("HotlineVisibility") < names.index("_Carry")

    @app.tool(task=True)
    async def probe(ctx: Context) -> bool:
        return ctx.is_background_task

    async with over_http(app, {"Hotline-Tasks": "off"}) as client:
        with pytest.raises(ToolError, match="did not run as a task"):
            await call_tool_task(client, "probe", {})
        foreground = await client.call_tool("probe", {})
    async with over_http(app) as client:
        task = await call_tool_task(client, "probe", {})
        background = await asyncio.wait_for(task.result(), ENDS)
    assert foreground.data is False
    assert background.data is True
    # Stripped for the two calls with tasks off; kept for the tasked one.
    assert inner.seen == [(None, None), (None, None), ({}, {})]


def test_the_strip_copies_the_nested_dicts() -> None:
    """The lifted ``_meta`` is a shallow copy: its nested dicts are the request's own."""
    extensions = {TASKS: {}, "other": {"x": 1}}
    caps = {"extensions": extensions, "sampling": {}}
    meta = {CAPS: caps, "progressToken": 1}
    _strip_tasks(meta)
    assert meta[CAPS] == {"extensions": {"other": {"x": 1}}, "sampling": {}}
    assert caps == {"extensions": extensions, "sampling": {}}
    assert extensions == {TASKS: {}, "other": {"x": 1}}
    assert meta["progressToken"] == 1
    for nothing in (None, {}, {CAPS: None}, {CAPS: {}}):
        _strip_tasks(nothing)


# Instructions (MCP-20).


async def test_instructions_per_mode(mcp) -> None:
    async with over_http(mcp, {"Hotline-Agent": "alice"}) as client:
        directory = client.instructions
    async with over_http(mcp, {"Hotline-Tools": "off"}) as client:
        off = client.instructions
    async with over_http(
        mcp, {"Hotline-Agent": "alice", KEY_HEADER: "mbr_" + "0" * 32}
    ) as client:
        member = client.instructions
    assert directory is not None and member is not None
    assert len(directory) < 800
    assert (
        "send_message(to=<its from>, task_id=<its task_id>, message=...)" in directory
    )
    assert "send_message(to=<its from>, task_id=<its task_id>, message=...)" in member
    assert "a2a://inbox/_next" in member
    assert "no task_id" not in directory and "no task_id" not in member
    for named in (
        "Who you can reach: a2a://agents/_index.md.",
        "send_message",
        "context_id",
        "a2a://tasks/<task_id>?wait=30",
        "your client's task cancel",
    ):
        assert named in directory
    assert "inputs={id: value}" in directory
    assert "a reply without inputs accepts all" in directory
    assert "decision" not in directory
    assert "alice" not in directory and "You are" not in directory
    assert off == OFF
    assert OFF == (
        "Hotline is driven by a plugin in this session; it calls its tools itself."
    )


SIXTEEN = "abcdefghijklmno+"  # MCP-20's prefix room


@pytest.mark.parametrize("tools", ["directory", "agents", "off"])
@pytest.mark.parametrize("member", [False, True])
async def test_the_instructions_fit_behind_a_prefix(mcp, tools, member) -> None:
    """MCP-20: under 800 characters as a client receives them, with the longest
    caller and a 16-character prefix written into each address (DLV-11)."""
    headers = {
        "Hotline-Tools": tools,
        "Hotline-Resource-Prefix": SIXTEEN,
        "Hotline-Agent": f"{'a' * 64}/{'b' * 64}",
    }
    if member:
        headers[KEY_HEADER] = "mbr_" + "0" * 32
    async with over_http(mcp, headers) as client:
        text = client.instructions or ""
    assert len(text) < 800, len(text)
    if tools != "off":
        assert f"{SIXTEEN}a2a://tasks/<task_id>?wait=30" in text
        assert "skill://abcdefghijklmno/hotline/hotline/SKILL.md" in text


@pytest.mark.parametrize("tools", ["directory", "agents", "off"])
@pytest.mark.parametrize("member", [False, True])
@pytest.mark.parametrize("agent", [None, "bob", "ops/bob"])
async def test_the_instructions_never_name_the_caller(
    mcp, tools, member, agent
) -> None:
    """MCP-20 (#118): the handshake names no caller in any mode, since a connection's
    header is not its chat's name, and claims no place to find one; the sending modes
    say who it can reach."""
    headers = {"Hotline-Tools": tools}
    if agent:
        headers["Hotline-Agent"] = agent
    if member:
        headers[KEY_HEADER] = "mbr_" + "0" * 32
    async with over_http(mcp, headers) as client:
        text = client.instructions or ""
    for named in ("You are", "bob", "anonymous", "your name", "ListAgents"):
        assert named not in text, named
    if tools != "off":
        assert "Who you can reach: a2a://agents/_index.md." in text


@pytest.mark.parametrize(
    "headers", [{"Hotline-Agents": "a, ns/b"}, {"Hotline-Agents": "nobody"}, {}]
)
async def test_agents_instructions_name_no_tool(mcp, headers) -> None:
    async with over_http(
        mcp, {"Hotline-Tools": "agents", "Hotline-Agent": "alice", **headers}
    ) as client:
        text = client.instructions
    assert text is not None
    assert len(text) < 800
    assert "alice" not in text
    for held in (
        "Who you can reach: a2a://agents/_index.md. Each tool sends to one agent.",
        "a2a://tasks/<task_id>?wait=30",
        "your client's task cancel",
    ):
        assert held in text
    assert "list_agents" not in text and "get_task" not in text
    assert "send_message" not in text


@pytest.mark.parametrize("selection", ["a:b", "Bad"])
def test_a_bad_selection_gives_the_built_instructions(
    selection: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A malformed ``Hotline-Agents`` gives None, so kubed-mcp's built text stays.
    A well-formed one that conflicts (two aliases for one agent, or one tool name
    given twice) is ``Directory.select``'s to refuse, which ``instructions`` never
    calls, so it gets the agents text."""
    headers = {"Hotline-Tools": "agents", "Hotline-Agents": selection}
    real = caller_of
    monkeypatch.setattr(
        "kubed.hotline.mcp.instructions.caller_of", lambda: real(_request(headers))
    )
    with pytest.raises(InvalidRequest):
        real(_request(headers))
    assert instructions(None) is None


@pytest.mark.parametrize("selection", ["r=a, s=a", "nobody"])
def test_a_conflicting_selection_gets_the_agents_instructions(
    selection: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = {"Hotline-Tools": "agents", "Hotline-Agents": selection}
    real = caller_of
    monkeypatch.setattr(
        "kubed.hotline.mcp.instructions.caller_of", lambda: real(_request(headers))
    )
    assert instructions(None) == INSTRUCTIONS["agents"]()


# a2a://tasks/ (MCP-19).


async def test_a_task_read_hides_backend_state(app, records: TaskRecords) -> None:
    docketed(app)
    hub = await app.resolve(Hub)
    accepted = await hub.accept(
        DEFAULT_TENANT, "default/anonymous", SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    await records.update(
        DEFAULT_TENANT,
        task_id,
        lambda old: old.model_copy(update={"backend_state": {"secret": "s3cr3t"}}),
    )
    async with Client(app.server) as client:
        read = await client.read_resource(f"a2a://tasks/{task_id}")
    body = json.loads(read[0].text)
    assert (body["task_id"], body["state"]) == (task_id, "submitted")
    assert "backend_state" not in body
    assert "s3cr3t" not in read[0].text


@pytest.mark.parametrize("value", ["a:b", "a" * 65])
async def test_a_bad_agent_on_a_task_read_is_refused_with_its_text(
    mcp, value: str
) -> None:
    async with over_http(mcp, {"Hotline-Agent": value}) as client:
        with pytest.raises(MCPError) as refused:
            await client.read_resource("a2a://tasks/tsk_1")
        # Only a2a:// reads the caller: the skill is anyone's.
        skill = await client.read_resource("skill://hotline/hotline/SKILL.md")
    error = refused.value.error
    assert (error.code, error.message) == (INVALID_REQUEST, BAD_AGENT)
    assert value not in error.message
    assert "context_id" in skill[0].text


async def test_a_task_read_is_the_plain_miss_for_another_caller(app) -> None:
    docketed(app)
    hub = await app.resolve(Hub)
    accepted = await hub.accept(
        DEFAULT_TENANT, "alice", SendRequest(to="assistant", message="hi")
    )
    task_id = accepted.record.task_id
    uri = f"a2a://tasks/{task_id}"
    async with Client(app.server) as client:
        with pytest.raises(MCPError) as missing:
            await client.read_resource(uri)
    error = missing.value.error
    assert (error.code, error.message) == (
        INVALID_PARAMS,
        f"Resource not found: {uri!r}",
    )


# The hotline skill (MCP-21).


async def test_the_hotline_skill_is_served(mcp) -> None:
    async with Client(mcp.server) as client:
        text = (await client.read_resource("skill://hotline/hotline/SKILL.md"))[0].text
    assert text.startswith("---\nname: hotline\n")
    for named in ("context_id", "inputs", "a2a://agents", "a2a://tasks/"):
        assert named in text


async def test_agent_uri_is_not_served_beside_the_plugin(mcp) -> None:
    """kubed-mcp's PLUG-72 reserves ``agent://`` for plugins (#7 serves the card under
    another scheme)."""
    async with Client(mcp.server) as client:
        resources = [str(r.uri) for r in await client.list_resources()]
        templates = [t.uri_template for t in await client.list_resource_templates()]
    assert not [uri for uri in (*resources, *templates) if uri.startswith("agent://")]
    assert "a2a://tasks/{task_id}{?wait}" in templates
    assert not [uri for uri in templates if uri.startswith("task://")]
    assert [p.namespace for p in mcp.plugins] == ["hotline"]


# A member (MBR-7): its headers, never its arguments. Its mail is a2a://inbox
# (tests/test_inbox.py).

KEY_HEADER = "Hotline-Member-Key"
TOKEN_HEADER = "Hotline-Member-Token"
NEXT = "a2a://inbox/_next"


async def joined_member(mcp: QuickMCP) -> Any:
    from kubed.hotline.domain import Registration
    from kubed.hotline.hub import Members

    members = await mcp.resolve(Members)
    return await members.register(
        DEFAULT_TENANT, Registration(namespace="ops", name="x")
    )


async def test_a_vscode_query_gets_the_resource_tools(mcp) -> None:
    """kubed-mcp 0.12 names the client from ?client= (its DLV-15 vscode row)."""
    async with over_http(mcp) as plain:
        assert "read_resource" not in await listed(plain)
    async with over_http(mcp, url="http://test/mcp?client=vscode") as vscode:
        assert {"list_resources", "read_resource"} <= set(await listed(vscode))


async def test_no_argument_schema_takes_the_key_or_the_token(mcp) -> None:
    """A client plugin's membership tools take the session's member_id, and nothing
    else takes a member at all (MCP-2, MBR-24)."""
    async with over_http(mcp, {KEY_HEADER: "mbr_1"}, url=VSCODE) as client:
        tools = await client.list_tools()
    schemas = json.dumps([t.input_schema for t in tools]).lower()
    others = json.dumps(
        [t.input_schema for t in tools if t.name not in MEMBER_TOOLS]
    ).lower()
    assert "token" not in schemas and "member_key" not in schemas
    assert "member" not in others


async def test_check_inbox_is_gone(mcp) -> None:
    """#65: the inbox is a2a://inbox, so no mode lists check_inbox, and a member's
    call of it is FastMCP's unknown tool, or in the agents mode the unknown agent."""
    member = await joined_member(mcp)
    creds = {KEY_HEADER: member.member_key, TOKEN_HEADER: member.member_token}
    async with over_http(mcp, creds) as client:
        shown = await listed(client)
        with pytest.raises(ToolError) as unknown:
            await client.call_tool("check_inbox", {})
    async with over_http(mcp, {**creds, "Hotline-Tools": "agents"}, url=VSCODE) as c:
        agents = await listed(c)
        with pytest.raises(ToolError) as no_agent:
            await c.call_tool("check_inbox", {})
    assert shown == TASKS_CLIENT
    assert "check_inbox" not in agents and "read_resource" in agents
    assert str(unknown.value) == "Unknown tool: 'check_inbox'"
    assert str(no_agent.value).startswith("Unknown agent 'check_inbox'.")


async def test_no_text_names_check_inbox(mcp) -> None:
    """MCP-20, MCP-21: a member is told to read a2a://inbox/_next, in both sending
    modes; without the key header the directory mode keeps its answer line and the
    agents mode has none. No text names check_inbox."""
    import pathlib

    from kubed.hotline.mcp import tools

    skill = (
        pathlib.Path(tools.__file__).parent.parent / "plugin/skills/hotline/SKILL.md"
    ).read_text()
    send = await mcp.get_tool("send_message")
    member = {KEY_HEADER: "mbr_1"}
    told: dict[str, str | None] = {}
    for mode in ("directory", "agents", "off"):
        for who, headers in (("member", member), ("caller", {})):
            async with over_http(mcp, {"Hotline-Tools": mode, **headers}) as client:
                told[f"{mode} {who}"] = client.instructions
    texts = {
        **{name: text or "" for name, text in told.items()},
        "skill": skill,
        "send_message": send.description or "",
        "fields": json.dumps(send.parameters),
    }
    for name, text in texts.items():
        assert "check_inbox" not in text, name
    for mode in ("directory", "agents"):
        assert "a2a://inbox/_next" in texts[f"{mode} member"], mode
        assert "a2a://inbox" not in texts[f"{mode} caller"], mode
    assert "- Mail: answer a message with" in texts["directory caller"]
    assert "Mail" not in texts["agents caller"]
    assert texts["off member"] == texts["off caller"] == OFF
    assert "a2a://inbox/_next" in skill and "a2a://inbox/_index.md" in skill
    # MCP-21, MCP-33: the skill names both links a send_message result ends with.
    flat = " ".join(skill.split())
    assert "ends with a link to the task, `a2a://tasks/<task_id>`" in flat
    assert "ends with a link to `a2a://inbox/_next`" in flat
    # kubed-mcp writes no input-schema description, so the address is the tool's
    # description's, and `to` says where a sender comes from in words (#66).
    assert "your inbox" in json.dumps(send.parameters)
    assert "a2a://" not in json.dumps(send.parameters)
    assert "a2a://agents/_index.md" in (send.description or "")
    for mode, write in INSTRUCTIONS.items():
        assert len(write()) < 800, mode
        assert len(write(member=True)) < 800, mode


async def test_a_member_is_told_to_read_next_until_its_message_is_null(mcp) -> None:
    """MCP-32: ``_next`` acknowledges a message only on the read after it, so every
    text that sends a member there says to read until ``message`` is null: that
    read acknowledges the last message and empties the box."""
    import pathlib

    from kubed.hotline.mcp import tools
    from kubed.hotline.mcp.library import NEXT_DESCRIPTION

    skill = (
        pathlib.Path(tools.__file__).parent.parent / "plugin/skills/hotline/SKILL.md"
    ).read_text()
    texts = {"_next": NEXT_DESCRIPTION, "skill": " ".join(skill.split())}
    for mode in ("directory", "agents"):
        headers = {"Hotline-Tools": mode, KEY_HEADER: "mbr_1"}
        async with over_http(mcp, headers) as client:
            texts[mode] = client.instructions or ""
    for name, text in texts.items():
        assert "until its message is null" in text, name


def test_the_token_is_not_in_a_callers_repr() -> None:
    from kubed.hotline.caller import member_of

    request = _request(headers={TOKEN_HEADER: "s3cret", KEY_HEADER: "mbr_1"})
    assert "s3cret" not in repr(caller_of(request))
    assert member_of(request) == ("mbr_1", "s3cret")


# Tenants (TNT-7, MCP-1): the member and the directory are the request's tenant's.

TENANT = "Hotline-Tenant"


async def member_in(mcp: QuickMCP, tenant: str, name: str = "x") -> Any:
    from kubed.hotline.domain import Registration
    from kubed.hotline.hub import Members

    members = await mcp.resolve(Members)
    return await members.register(tenant, Registration(namespace="ops", name=name))


async def test_the_directory_and_the_inbox_are_in_the_callers_tenant(mcp) -> None:
    from kubed.mcp.queue import Inbox

    from kubed.hotline.hub.records import box_name

    work = await member_in(mcp, "work", "w")
    await member_in(mcp, "personal", "p")
    inbox = await mcp.resolve(Inbox)
    await inbox.send(
        box_name("work", work.address), {"task_id": "tsk_gone", "text": "hi"}
    )

    async def agents(headers: dict[str, str]) -> list[str]:
        async with over_http(mcp, headers) as client:
            got = await client.read_resource("a2a://agents/_index.json")
        return [row["uri"].rsplit("/", 1)[1] for row in json.loads(got[0].text)]

    assert "w" in await agents({TENANT: "work"})
    assert "p" not in await agents({TENANT: "work"})
    assert "w" not in await agents({TENANT: "personal"})
    assert "w" not in await agents({})

    creds = {KEY_HEADER: work.member_key, TOKEN_HEADER: work.member_token}
    for headers in ({**creds}, {**creds, TENANT: "personal"}):
        async with over_http(mcp, headers) as client:
            with pytest.raises(MCPError) as missing:
                await client.read_resource(NEXT)
        assert missing.value.error.message == f"Resource not found: '{NEXT}'"
    async with over_http(mcp, {**creds, TENANT: "work"}) as client:
        got = json.loads((await client.read_resource(NEXT))[0].text)
        empty = json.loads((await client.read_resource(NEXT))[0].text)
    assert got["message"]["text"] == "hi"
    assert empty["message"] is None
    assert await inbox.size(box_name("work", work.address)) == 0


async def test_visibility_binds_the_member_in_the_requests_tenant(mcp) -> None:
    work = await member_in(mcp, "work")
    creds = {KEY_HEADER: work.member_key, TOKEN_HEADER: work.member_token}
    # tools/call is strict: another tenant's member is refused, by the same text.
    index = {"uri": "a2a://agents/_index.md"}
    async with over_http(mcp, {**creds, TENANT: "personal"}) as client:
        with pytest.raises(ToolError, match="no such member"):
            await client.call_tool("read_resource", index)
    async with over_http(mcp, creds) as client:
        with pytest.raises(ToolError, match="no such member"):
            await client.call_tool("read_resource", index)
    # tools/list only shapes: it is simply no member there.
    async with over_http(mcp, {**creds, TENANT: "personal"}) as client:
        assert await listed(client) == TASKS_CLIENT
    async with over_http(mcp, {**creds, TENANT: "work"}) as client:
        await client.call_tool("read_resource", index)


async def test_a_bad_tenant_header_is_refused_naming_it(mcp) -> None:
    async with over_http(mcp, {TENANT: "Work"}) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("send_message", {"to": "a", "message": "hi"})
    assert str(refused.value).startswith("Hotline-Tenant must be a slug")
    assert "Work" not in str(refused.value).split("slug", 1)[1]


# A send needs a name (MCP-41, MCP-37); any named request makes its inbox (MAIL-23).

NOT_JOINED_TEXT = (
    "This connection has not joined Hotline. Give its server entry a Hotline-Agent "
    "header, or the hotline plugin its agent option, with a name for this "
    "workspace, then reconnect."
)
# A client that sends no Hotline-Agent (``tests.fakes.naming``).
NO_NAME: dict[str, str | None] = {"Hotline-Agent": None}
AGENT_TOOL = ("assistant", {"message": "hi"}, AGENTS_MODE)
SEND = ("send_message", {"to": "assistant", "message": "hi"}, {})


@pytest.fixture
def added(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """The key of every Docket ``add``, each going on to the real method."""
    from docket import Docket

    keys: list[str | None] = []
    real = Docket.add

    def add(self: Docket, function: Any, when: Any = None, key: Any = None) -> Any:
        keys.append(key)
        return real(self, function, when, key)

    monkeypatch.setattr(Docket, "add", add)
    return keys


async def tasks_of(app: QuickMCP, caller: str) -> Any:
    """The caller index of ``caller`` as the store holds it: None when no task was
    made for it."""
    from kubed.mcp.store import Store

    from kubed.hotline.hub.records import caller_index_key

    return await (await app.resolve(Store)).get(
        caller_index_key(DEFAULT_TENANT, caller)
    )


@pytest.mark.parametrize("call", [SEND, AGENT_TOOL], ids=["send_message", "agent"])
@pytest.mark.parametrize("mode", ["tasks", "legacy"])
async def test_a_send_with_no_name_is_refused(
    served, added: list[str | None], call: Any, mode: str
) -> None:
    name, arguments, headers = call
    options = {"mode": "legacy"} if mode == "legacy" else {}
    async with over_http(served, {**headers, **NO_NAME}, **options) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool(name, arguments)
    assert str(refused.value) == NOT_JOINED_TEXT
    assert await tasks_of(served, "default/anonymous") is None
    assert added == []
    # The same call with a name is written and queued: what the refusal stopped.
    named = {**headers, "Hotline-Agent": "web/code-12"}
    async with over_http(served, named, **options) as client:
        await client.call_tool(name, arguments)
    assert await tasks_of(served, "web/code-12") is not None
    assert added != []


async def test_a_stdio_send_takes_the_processs_name(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An in-process client with no HTTP is stdio's shape: no headers, so the
    process's ``HOTLINE_AGENT`` is the name (MCP-37)."""
    from kubed.hotline.hub import Inboxes

    monkeypatch.delenv("HOTLINE_AGENT", raising=False)
    async with Client(served.server) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool(*SEND[:2])
    assert str(refused.value) == NOT_JOINED_TEXT
    assert await tasks_of(served, "ops/cron") is None
    monkeypatch.setenv("HOTLINE_AGENT", "ops/cron")
    inboxes = await served.resolve(Inboxes)
    assert not await inboxes.exists(DEFAULT_TENANT, "ops/cron")
    async with Client(served.server) as client:
        await client.call_tool(*SEND[:2])
    assert await tasks_of(served, "ops/cron") is not None
    assert await inboxes.exists(DEFAULT_TENANT, "ops/cron")


async def test_anonymous_named_is_no_name(served) -> None:
    """The two default callers are no names, by header as by default (MCP-37)."""
    from kubed.hotline.mcp.visibility import NOT_JOINED

    assert NOT_JOINED == NOT_JOINED_TEXT
    for value in ("anonymous", "default/anonymous", "a2a"):
        async with over_http(served, {"Hotline-Agent": value}) as client:
            with pytest.raises(ToolError) as refused:
                await client.call_tool(*SEND[:2])
        assert str(refused.value) == NOT_JOINED_TEXT, value
    assert await tasks_of(served, "default/anonymous") is None
    assert await tasks_of(served, "default/a2a") is None


async def test_no_name_still_reads_and_cancels(served) -> None:
    async with over_http(served, NO_NAME, mode="legacy") as client:
        index = await client.read_resource("a2a://agents/_index.md")
        with pytest.raises(ToolError) as missing:
            await client.call_tool("cancel_task", {"task_id": "tsk_1"})
    assert "assistant" in index[0].text
    assert str(missing.value) == "Task 'tsk_1' not found."


async def test_the_first_request_makes_the_inbox(mcp) -> None:
    from kubed.hotline.hub import Inboxes

    inboxes = await mcp.resolve(Inboxes)
    assert not await inboxes.exists(DEFAULT_TENANT, "web/code-12")
    async with over_http(mcp, {"Hotline-Agent": "web/code-12"}) as client:
        await client.list_tools()
    assert await inboxes.exists(DEFAULT_TENANT, "web/code-12")
    # No name, or a name refused, makes none.
    async with over_http(mcp, {"Hotline-Agent": "anonymous"}) as client:
        await client.list_tools()
    async with over_http(mcp, {"Hotline-Agent": "ops/x", TENANT: "Work"}) as client:
        with pytest.raises(MCPError):
            await client.list_tools()
    assert await inboxes.listing(DEFAULT_TENANT) == ["web/code-12"]
