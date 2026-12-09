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
from kubed.hotline.mcp.visibility import LISTINGS, _strip_tasks
from tests.fakes import Scripted, completed
from tests.test_caller import _request

pytestmark = pytest.mark.unit

ANONYMOUS = "anonymous"
EVERY = ["send_message"]
TASKS = TasksExtension.identifier
CAPS = types.CLIENT_CAPABILITIES_META_KEY
ENDS = 5.0


@asynccontextmanager
async def over_http(
    app: QuickMCP,
    headers: dict[str, str] | None = None,
    url: str = "http://test/mcp",
    **options: Any,
) -> AsyncIterator[Client]:
    """A client of ``app`` over in-process HTTP at ``url``, sending ``headers``: it
    binds no port, and runs the lifespan with a real Docket."""
    asgi = app.server.http_app()

    def factory(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=asgi), **kwargs)

    transport = StreamableHttpTransport(
        url, headers=headers or {}, httpx_client_factory=factory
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
    async with over_http(served) as client:
        assert await listed(client) == ["send_message"]


async def test_the_agents_mode_lists_the_agent_tools(served) -> None:
    async with over_http(served, AGENTS_MODE) as client:
        assert await listed(client) == ["assistant"]


async def test_resources_off_gets_the_resource_tools_in_every_mode(served) -> None:
    """A client that can't read resources reads a2a:// through kubed-mcp's resource
    tools, in the agents mode too: there is no other way to read a task."""
    async with over_http(served, url=VSCODE) as client:
        assert await listed(client) == [
            "list_resources",
            "read_resource",
            "send_message",
        ]
    async with over_http(served, AGENTS_MODE, url=VSCODE) as client:
        assert await listed(client) == ["assistant", "list_resources", "read_resource"]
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
        assert "decision='cancel'" in written[mode], mode
    assert "a2a://agents/_index.md" in skill and "a2a://tasks/" in skill
    assert 'decision="cancel"' in skill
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
    assert sorted(t.name for t in await mcp.server.list_tools()) == sorted(
        [*EVERY, "check_inbox"]
    )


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
            await client.call_tool(
                "send_message",
                {"to": "assistant", "task_id": "tsk_1", "decision": "cancel"},
            )
        with pytest.raises(ToolError) as unknown:
            await client.call_tool("send_message", {"to": "nobody", "message": "hi"})
    rows = json.loads(result.content[0].text)
    assert [row["name"] for row in rows] == ["assistant", "reviewer"]
    assert str(missing.value) == "Task 'tsk_1' not found."
    assert str(unknown.value) == (
        "Unknown agent 'nobody'. Available agents: assistant. "
        "Read a2a://agents/_index.md to inspect."
    )


async def test_a_tasks_client_is_shown_the_same_tools(mcp) -> None:
    """With ``get_task`` gone, a tasks client is shown what any client is: a task is
    read at ``a2a://tasks/`` whoever polls it."""
    for headers in ({}, {"Hotline-Tasks": "auto"}, {"Hotline-Tasks": "off"}):
        async with over_http(mcp, headers) as client:
            assert await listed(client) == EVERY
        async with over_http(mcp, headers, mode="legacy") as client:
            assert await listed(client) == EVERY
    # On stdio too: the caller is the default, and the client declares tasks.
    async with Client(mcp.server) as client:
        assert await listed(client) == EVERY


def test_the_listings_per_mode() -> None:
    names = ("send_message", "check_inbox")
    assert LISTINGS["directory"](names, False) == names
    assert LISTINGS["directory"](names, True) == names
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
    assert directory is not None
    assert len(directory) < 800
    for named in (
        "'alice'",
        "a2a://agents/_index.md",
        "send_message",
        "context_id",
        "a2a://tasks/<task_id>?wait=30",
        "decision='cancel'",
    ):
        assert named in directory
    assert "decision" in directory
    assert off == OFF
    assert OFF == (
        "Hotline is driven by a plugin in this session; it calls its tools itself."
    )
    assert (
        INSTRUCTIONS["directory"](Caller(agent="bob", tenant=DEFAULT_TENANT)).count(
            "'bob'"
        )
        == 1
    )
    assert (
        len(INSTRUCTIONS["directory"](Caller(agent="a" * 64, tenant=DEFAULT_TENANT)))
        < 800
    )


def test_the_instructions_show_the_caller_as_displayed() -> None:
    default = INSTRUCTIONS["directory"](
        Caller(agent="default/bob", tenant=DEFAULT_TENANT)
    )
    assert "You are 'bob'." in default
    other = INSTRUCTIONS["directory"](Caller(agent="ops/bob", tenant=DEFAULT_TENANT))
    assert "You are 'ops/bob'." in other


def test_the_instructions_fit_with_the_longest_address() -> None:
    caller = Caller(agent=f"{'a' * 64}/{'b' * 64}", tenant=DEFAULT_TENANT)
    for mode, write in INSTRUCTIONS.items():
        assert len(write(caller)) < 800, mode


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
    for held in (
        "'alice'",
        "Each tool sends to one agent.",
        "a2a://tasks/<task_id>?wait=30",
        "decision='cancel'",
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
    assert instructions(None) == INSTRUCTIONS["agents"](
        Caller(tools="agents", tenant=DEFAULT_TENANT)
    )


# a2a://tasks/ (MCP-19).


async def test_a_task_read_hides_backend_state(app, records: TaskRecords) -> None:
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
    for named in ("context_id", "decision", "a2a://agents", "a2a://tasks/"):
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


# check_inbox (MBR-7): the member's headers, never its arguments.

KEY_HEADER = "Hotline-Member-Key"
TOKEN_HEADER = "Hotline-Member-Token"
NAMES_BOTH = (
    "check_inbox needs the Hotline-Member-Key and Hotline-Member-Token headers."
)


async def joined_member(mcp: QuickMCP) -> Any:
    from kubed.hotline.domain import Registration
    from kubed.hotline.hub import Members

    members = await mcp.resolve(Members)
    return await members.register(
        DEFAULT_TENANT, Registration(namespace="ops", name="x")
    )


async def test_check_inbox_is_listed_only_with_the_key_header(mcp) -> None:
    async with over_http(mcp, {KEY_HEADER: "mbr_1"}) as client:
        assert await listed(client) == ["check_inbox", "send_message"]
    async with over_http(mcp, {TOKEN_HEADER: "tok"}) as client:
        assert await listed(client) == ["send_message"]
    async with over_http(mcp) as client:
        assert await listed(client) == ["send_message"]
    async with over_http(mcp, {KEY_HEADER: "mbr_1", "Hotline-Tools": "off"}) as client:
        assert await listed(client) == []
    async with over_http(mcp, {KEY_HEADER: "mbr_1", "Hotline-Tools": "agents"}) as c:
        assert "check_inbox" in await listed(c)


async def test_the_key_in_the_query_lists_nothing(mcp) -> None:
    """Only a header carries a member's key: a URL ends up in logs."""
    async with over_http(mcp) as client:
        client.transport.url = "http://test/mcp?member_key=mbr_1"
        assert "check_inbox" not in await listed(client)


async def test_a_vscode_query_gets_the_resource_tools(mcp) -> None:
    """kubed-mcp 0.12 names the client from ?client= (its DLV-15 vscode row)."""
    async with over_http(mcp) as plain:
        assert "read_resource" not in await listed(plain)
    async with over_http(mcp, url="http://test/mcp?client=vscode") as vscode:
        assert {"list_resources", "read_resource"} <= set(await listed(vscode))


async def test_no_argument_schema_takes_the_key_or_the_token(mcp) -> None:
    async with over_http(mcp, {KEY_HEADER: "mbr_1"}) as client:
        tools = {t.name: t for t in await client.list_tools()}
    schema = tools["check_inbox"].input_schema
    assert sorted(schema["properties"]) == ["count", "wait_seconds"]
    assert "token" not in json.dumps([t.input_schema for t in tools.values()]).lower()


async def test_check_inbox_takes_and_acks_in_one_call(mcp) -> None:
    async with over_http(mcp) as sender:
        member = await joined_member(mcp)
        await sender.call_tool(
            "send_message", {"to": "ops/x", "message": "hi", "wait_seconds": 0}
        )
        headers = {KEY_HEADER: member.member_key, TOKEN_HEADER: member.member_token}
        async with over_http(mcp, headers) as client:
            first = await client.call_tool("check_inbox", {})
            second = await client.call_tool("check_inbox", {})
    [got] = first.structured_content["messages"]
    assert (got["from"], got["text"]) == (ANONYMOUS, "hi")
    assert second.structured_content == {"messages": []}


async def test_check_inbox_without_the_headers_names_them(mcp) -> None:
    async with over_http(mcp) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("check_inbox", {})
    assert str(refused.value) == NAMES_BOTH
    async with over_http(mcp, {KEY_HEADER: "mbr_1"}) as client:
        with pytest.raises(ToolError) as half:
            await client.call_tool("check_inbox", {})
    assert str(half.value) == NAMES_BOTH


async def test_check_inbox_with_a_wrong_token_is_the_take_routes_refusal(mcp) -> None:
    member = await joined_member(mcp)
    headers = {KEY_HEADER: member.member_key, TOKEN_HEADER: "badtoken"}
    async with over_http(mcp, headers) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("check_inbox", {})
    assert str(refused.value) == "the member token is missing, wrong or superseded"


def test_the_token_is_not_in_a_callers_repr() -> None:
    from kubed.hotline.caller import member_of

    request = _request(headers={TOKEN_HEADER: "s3cret", KEY_HEADER: "mbr_1"})
    assert "s3cret" not in repr(caller_of(request))
    assert member_of(request) == ("mbr_1", "s3cret")


async def send_hi(sender: Client) -> None:
    await sender.call_tool(
        "send_message", {"to": "ops/x", "message": "hi", "wait_seconds": 0}
    )


async def test_check_inbox_answer_validates_against_its_listed_schema(mcp) -> None:
    import jsonschema

    async with over_http(mcp) as sender:
        member = await joined_member(mcp)
        await send_hi(sender)
        headers = {KEY_HEADER: member.member_key, TOKEN_HEADER: member.member_token}
        async with over_http(mcp, headers) as client:
            tool = next(t for t in await client.list_tools() if t.name == "check_inbox")
            result = await client.call_tool("check_inbox", {})
    schema = tool.output_schema
    assert "from" in json.dumps(schema) and "from_" not in json.dumps(schema)
    jsonschema.validate(result.structured_content, schema)


async def test_a_failure_building_the_answer_leaves_the_mail_for_retake(
    mcp, monkeypatch
) -> None:
    from kubed.hotline.hub import mail as mail_module
    from kubed.hotline.mcp import tools as tools_module

    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)
    real = tools_module.Taken
    calls = []

    def once(**kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return real(**kwargs)

    async with over_http(mcp) as sender:
        member = await joined_member(mcp)
        await send_hi(sender)
        headers = {KEY_HEADER: member.member_key, TOKEN_HEADER: member.member_token}
        async with over_http(mcp, headers) as client:
            monkeypatch.setattr(tools_module, "Taken", once)
            with pytest.raises(ToolError):
                await client.call_tool("check_inbox", {})
            monkeypatch.setattr(tools_module, "Taken", real)
            again = await client.call_tool("check_inbox", {})
    assert [m["text"] for m in again.structured_content["messages"]] == ["hi"]


async def test_check_inbox_is_callable_by_name_in_the_agents_mode(mcp) -> None:
    async with over_http(mcp) as sender:
        member = await joined_member(mcp)
        await send_hi(sender)
        headers = {
            KEY_HEADER: member.member_key,
            TOKEN_HEADER: member.member_token,
            "Hotline-Tools": "agents",
        }
        async with over_http(mcp, headers) as client:
            result = await client.call_tool("check_inbox", {})
    assert [m["text"] for m in result.structured_content["messages"]] == ["hi"]


# Tenants (TNT-7, MCP-1): the member and the directory are the request's tenant's.

TENANT = "Hotline-Tenant"


async def member_in(mcp: QuickMCP, tenant: str, name: str = "x") -> Any:
    from kubed.hotline.domain import Registration
    from kubed.hotline.hub import Members

    members = await mcp.resolve(Members)
    return await members.register(tenant, Registration(namespace="ops", name=name))


async def test_the_directory_and_check_inbox_are_in_the_callers_tenant(mcp) -> None:
    from kubed.mcp.queue import Inbox

    from kubed.hotline.hub.member_records import box_name

    work = await member_in(mcp, "work", "w")
    await member_in(mcp, "personal", "p")
    inbox = await mcp.resolve(Inbox)
    await inbox.send(
        box_name("work", work.member_key), {"task_id": "tsk_gone", "text": "hi"}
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
    async with over_http(mcp, {**creds, TENANT: "work"}) as client:
        got = await client.call_tool("check_inbox", {})
    assert [m["text"] for m in got.structured_content["messages"]] == ["hi"]
    for headers in ({**creds}, {**creds, TENANT: "personal"}):
        async with over_http(mcp, headers) as client:
            with pytest.raises(ToolError, match="no such member"):
                await client.call_tool("check_inbox", {})
    assert await inbox.size(box_name("work", work.member_key)) == 0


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
        assert await listed(client) == ["check_inbox", "send_message"]
    async with over_http(mcp, {**creds, TENANT: "work"}) as client:
        await client.call_tool("read_resource", index)


async def test_a_bad_tenant_header_is_refused_naming_it(mcp) -> None:
    async with over_http(mcp, {TENANT: "Work"}) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool("send_message", {"to": "a", "message": "hi"})
    assert str(refused.value).startswith("Hotline-Tenant must be a slug")
    assert "Work" not in str(refused.value).split("slug", 1)[1]
