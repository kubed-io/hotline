"""Pins on kubed-mcp 0.17 (FastMCP 4.2.11, pydocket 0.36.3): the task facts the hub
and the MCP surface rely on, what agent tools need, what the A2A surface needs
from kubed-mcp and a2a-sdk 1.4, what two replicas in one process need, and sign-in
(each plan's "Task 1 findings": #6's, #33's, #7's, #8's, then #160's).

Each test is one fact. When one fails, upstream moved: read the finding again before
changing the code that relies on it. ``fastmcp.Client`` is the only in-process client
that runs the lifespan; kubed-mcp offers none, so these tests import it directly.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.metadata
import inspect
import json
import os
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import anyio
import httpx2
import kubed.mcp
import kubed.mcp.docs
import kubed.mcp.tasks
import pytest
import yaml
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth.providers import jwt as fastmcp_jwt
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import (
    Component,
    Context,
    Inject,
    Middleware,
    QuickMCP,
    ToolError,
    ToolResult,
    config,
    load_config,
)
from kubed.mcp.auth import OidcAuth, Principal, TokenAuth, principal
from kubed.mcp.bus import Bus
from kubed.mcp.container import WORKER
from kubed.mcp.openapi import Param
from kubed.mcp.plugins import PluginError
from kubed.mcp.protocol import (
    INVALID_PARAMS,
    MCPError,
    TaskConfig,
    TasksExtension,
    types,
)
from kubed.mcp.request import request_values
from kubed.mcp.tasks import Docket, TasksComponent
from pydantic import BaseModel, ConfigDict
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from kubed.hotline.a2a import wire
from kubed.hotline.hub import Hub
from kubed.hotline.main import build, components, create_app
from kubed.hotline.names import SERVER_NAME
from tests.conftest import AGENTS, BACKENDS, REDIS_HOST
from tests.signin import TOKEN, Issuer, bearer, issuer_fixture  # noqa: F401
from tests.streaming_asgi import StreamingASGITransport

TASKS = "io.modelcontextprotocol/tasks"
CAPS = types.CLIENT_CAPABILITIES_META_KEY


def _app(*extra: Component, carry: Any = None) -> QuickMCP:
    """``create_app({})``: ``components()`` holds the ``TasksComponent``, last, after
    ``McpComponent``. A ``carry`` replaces it with one that carries that."""
    parts = components()
    if carry is not None:
        parts = (*parts[:-1], TasksComponent(carry=carry))
    return build(load_config(components=(*parts, *extra), config={}))


class _Added(Component):
    """A component that adds one middleware."""

    def __init__(self, middleware: Middleware) -> None:
        self._middleware = middleware

    def register(self, mcp: QuickMCP, section: Any) -> None:
        mcp.add_middleware(self._middleware)


def _strip_tasks(meta: dict[str, Any] | None) -> None:
    """Remove the per-request tasks opt-in from a lifted ``_meta``, copying what it
    changes."""
    if not meta or not isinstance(meta.get(CAPS), dict):
        return
    caps = dict(meta[CAPS])
    extensions = dict(caps.get("extensions") or {})
    extensions.pop(TASKS, None)
    meta[CAPS] = {**caps, "extensions": extensions}


async def test_a_task_tool_body_has_no_public_execution_key() -> None:
    """Runner key, Branch 2: no public kubed.mcp name or Context attribute gives the
    execution's Docket key ("Path A, path B and the runner key")."""
    seen: dict[str, Any] = {}
    mcp = _app()

    @mcp.tool(task=True)
    async def probe(ctx: Context) -> str:
        seen["attrs"] = [a for a in dir(ctx) if not a.startswith("_")]
        seen["task_id"] = ctx.task_id
        return "ok"

    async with Client(mcp.server) as client:
        await client.call_tool("probe", {})

    def keyish(names: Any) -> list[str]:
        return [n for n in names if "execution" in n.lower() or "key" in n.lower()]

    assert keyish(seen["attrs"]) == []
    assert keyish(dir(kubed.mcp)) == []
    assert kubed.mcp.tasks.__all__ == ["Docket", "TasksComponent", "heartbeat"]
    # The MCP task id is public, but it is not the Docket key (anon:<id>:tool:...).
    assert seen["task_id"] and ":" not in seen["task_id"]


async def test_in_task_is_true_only_in_a_task_execution() -> None:
    """``in_task(ctx)`` is ``ctx.is_background_task`` ("Path A")."""
    seen: dict[str, bool] = {}
    mcp = _app()

    @mcp.tool(task=True)
    async def tasked(ctx: Context) -> str:
        seen["tasked"] = ctx.is_background_task
        return "ok"

    @mcp.tool
    async def plain(ctx: Context) -> str:
        seen["plain"] = ctx.is_background_task
        return "ok"

    async with Client(mcp.server) as client:
        await client.call_tool("tasked", {})
        await client.call_tool("plain", {})

    assert seen == {"tasked": True, "plain": False}


async def test_on_worker_is_false_in_a_request_handler() -> None:
    """``on_worker()`` is ``kubed.mcp.container.WORKER.get() is not None`` ("Caller")."""
    seen: dict[str, bool] = {}
    mcp = _app()

    @mcp.tool(task=True)
    async def tasked() -> str:
        seen["tasked"] = WORKER.get() is not None
        return "ok"

    @mcp.tool
    async def plain() -> str:
        seen["plain"] = WORKER.get() is not None
        return "ok"

    async with Client(mcp.server) as client:
        await client.call_tool("tasked", {})
        await client.call_tool("plain", {})

    assert seen == {"tasked": True, "plain": False}


@pytest.mark.parametrize("before", [True, False])
async def test_a_middleware_added_by_a_component_sees_tools_call_before_the_tasks_extension(
    before: bool,
) -> None:
    """Middleware order: every middleware wraps the tasks extension, wherever its
    component sits; it sees the call's ``CreateTaskResult`` ("Visibility")."""
    results: list[Any] = []

    class Seen(Middleware):
        async def on_call_tool(self, context: Any, call_next: Any) -> Any:
            result = await call_next(context)
            results.append(result)
            return result

    added = _Added(Seen())
    if before:
        mcp = build(load_config(components=(added, *components()), config={}))
    else:
        mcp = _app(added)

    @mcp.tool(task=True)
    async def tasked() -> str:
        return "ok"

    async with Client(mcp.server) as client:
        await client.call_tool("tasked", {})

    assert len(results) == 1
    assert not isinstance(results[0], ToolResult)
    assert type(results[0]).__name__ == "CreateTaskResult"


@pytest.mark.parametrize("tasks_last", [True, False])
def test_a_component_middleware_goes_in_at_its_components_position(
    tasks_last: bool,
) -> None:
    """Middleware order: with ``TasksComponent`` after ``McpComponent``,
    ``HotlineVisibility`` runs before the carry, and first, after it ("Wiring")."""
    tasks = TasksComponent(carry=lambda request: {})
    others = components()[:-1]  # without the composed TasksComponent
    parts = (*others, tasks) if tasks_last else (tasks, *others)
    mcp = build(load_config(components=parts, config={}))
    names = [type(m).__name__ for m in mcp.server.middleware]
    visibility_first = names.index("HotlineVisibility") < names.index("_Carry")
    assert visibility_first is tasks_last
    # kubed-mcp's built-ins come first, ``_Describe`` the last of them.
    assert names.index("_Describe") < min(
        names.index("HotlineVisibility"), names.index("_Carry")
    )


async def test_a_carry_that_raises_fails_the_call_as_an_internal_error() -> None:
    """Why ``HotlineVisibility`` goes before ``_Carry``: any exception in ``carry`` is
    ``MCPError(INTERNAL_ERROR, "the request's carried values failed")`` ("Wiring")."""

    def carry(request: Any) -> dict[str, str | None]:
        raise ValueError("Hotline-Agent must be a slug")

    mcp = _app(carry=carry)

    @mcp.tool
    async def plain() -> str:
        return "ok"

    error = await _call_over_http(mcp, "plain")

    assert isinstance(error, MCPError)
    assert (error.error.code, error.error.message) == (
        types.INTERNAL_ERROR,
        "the request's carried values failed",
    )


async def test_the_tasks_setting_lives_at_the_request_contexts_meta() -> None:
    """MCP-5's field: ``ctx.request_context.meta[CLIENT_CAPABILITIES_META_KEY]
    ["extensions"]["io.modelcontextprotocol/tasks"]``; ``context.message.meta`` lacks it
    and ``client_supports_extension`` ignores a strip ("Visibility")."""
    seen: dict[str, Any] = {}

    class Strip(Middleware):
        async def on_call_tool(self, context: Any, call_next: Any) -> Any:
            ctx = context.fastmcp_context
            meta = ctx.request_context.meta
            seen["field"] = meta[CAPS]["extensions"].get(TASKS)
            seen["message"] = context.message.meta
            _strip_tasks(meta)
            seen["settings"] = ctx.client_extension_settings(TASKS)
            seen["supports"] = ctx.client_supports_extension(TASKS)
            return await call_next(context)

    mcp = _app(_Added(Strip()))

    @mcp.tool(task=True)
    async def tasked(ctx: Context) -> bool:
        return ctx.is_background_task

    async with Client(mcp.server) as client:
        result = await client.call_tool("tasked", {})
        with pytest.raises(ToolError, match="did not run as a task"):
            await call_tool_task(client, "tasked", {})

    assert seen["field"] == {}
    assert not (seen["message"] or {}).get(CAPS)
    assert (seen["settings"], seen["supports"]) == (None, True)
    assert result.data is False


async def test_task_support_is_listed_only_on_the_legacy_era() -> None:
    """``execution.taskSupport`` is on a legacy-era ``tools/list`` only; the tool's
    ``task_config.mode`` holds it (Task 7's listing test)."""
    mcp = _app()

    @mcp.tool(task=TaskConfig(mode="optional"))
    async def tasked() -> str:
        return "ok"

    async def listed(**options: Any) -> Any:
        async with Client(mcp.server, **options) as client:
            tools = (await client.session.list_tools()).tools
        return next(t for t in tools if t.name == "tasked").execution

    assert (await mcp.get_tool("tasked")).task_config.mode == "optional"
    assert await listed() is None
    assert (await listed(mode="legacy")).task_support == "optional"


def test_task_config_poll_interval_is_a_timedelta() -> None:
    """``TaskConfig.poll_interval`` is a ``timedelta`` (Task 7's registration)."""
    config = TaskConfig(mode="optional", poll_interval=timedelta(seconds=2))
    assert config.poll_interval == timedelta(seconds=2)
    assert isinstance(TaskConfig().poll_interval, timedelta)


async def test_a_clients_declared_extensions_are_read_per_request() -> None:
    """Declared extensions: ``ctx.client_extension_settings(TasksExtension.identifier)``
    is not None for a tasks client, on ``tools/list`` too ("Visibility")."""
    seen: list[Any] = []

    class Listed(Middleware):
        async def on_list_tools(self, context: Any, call_next: Any) -> Any:
            ctx = context.fastmcp_context
            seen.append(ctx.client_extension_settings(TasksExtension.identifier))
            return await call_next(context)

    mcp = _app(_Added(Listed()))
    async with Client(mcp.server) as client:
        await client.list_tools()

    assert TasksExtension.identifier == TASKS
    assert seen == [{}]


async def test_the_in_process_client_runs_the_lifespan_and_a_real_docket() -> None:
    """The in-process client: ``fastmcp.Client(mcp.server)`` serves with a Docket, and
    ``call_tool_task`` returns the task's handle (Task 7's path A tests)."""
    mcp = _app()

    @mcp.tool(task=True)
    async def tasked() -> str:
        return "done"

    async with Client(mcp.server) as client:
        docket = await mcp.resolve(Docket)
        task = await call_tool_task(client, "tasked", {})
        result = await task.result()

    assert isinstance(docket, Docket)
    assert task.task_id
    assert result.data == "done"


def _carrying() -> QuickMCP:
    return _app(
        carry=lambda request: {
            "hotline-carried-task": "tsk_carried",
            "hotline-carried-agent": None,
        }
    )


SPOOFED = {"Hotline-Carried-Task": "spoofed", "Hotline-Carried-Agent": "spoofed"}


async def _call_over_http(
    mcp: QuickMCP,
    tool: str,
    *,
    url: str = "http://test/mcp",
    headers: dict[str, str] | None = None,
) -> Exception | None:
    """Call ``tool`` over in-process HTTP at ``url``, the client sending ``headers``
    (by default its own carried names); the call's error, if any."""
    asgi = mcp.server.http_app()

    def factory(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=asgi), **options)

    transport = StreamableHttpTransport(
        url,
        headers=SPOOFED if headers is None else headers,
        httpx_client_factory=factory,
    )
    async with asgi.router.lifespan_context(asgi), Client(transport) as client:
        try:
            await client.call_tool(tool, {})
        except Exception as error:  # noqa: BLE001  # returned for the test to read
            return error
    return None


async def test_a_task_body_reads_the_carried_values_not_the_clients() -> None:
    """``carried_task()``: over HTTP, ``request_values()`` on the worker gives what
    ``carry`` wrote, never what the client sent under that name (MCP-16)."""
    seen: dict[str, Any] = {}
    mcp = _carrying()

    @mcp.tool(task=True)
    async def tasked() -> str:
        seen["values"] = request_values()
        return "ok"

    assert await _call_over_http(mcp, "tasked") is None

    query, headers = seen["values"]
    assert query == {}
    assert headers["hotline-carried-task"] == ["tsk_carried"]
    assert "hotline-carried-agent" not in headers


async def test_a_live_tools_call_sees_the_carried_values_too() -> None:
    """The carry writes on every live HTTP ``tools/call``, tasked or not, so
    ``caller_of`` ignores ``hotline-carried-*`` unless ``on_worker()`` ("Caller")."""
    seen: dict[str, Any] = {}
    mcp = _carrying()

    @mcp.tool
    async def plain() -> str:
        seen["values"] = request_values()
        seen["worker"] = WORKER.get() is not None
        return "ok"

    assert await _call_over_http(mcp, "plain") is None

    _, headers = seen["values"]
    assert headers["hotline-carried-task"] == ["tsk_carried"]
    assert "hotline-carried-agent" not in headers
    assert seen["worker"] is False


def test_the_task_methods_are_get_update_and_cancel() -> None:
    """No ``tasks/result`` method, and no ``call_tool(..., task=True)``: a handle
    comes from ``call_tool_task`` (Task 7's path A tests)."""
    methods = [binding.method for binding in TasksExtension().methods()]
    assert methods == ["tasks/get", "tasks/update", "tasks/cancel"]
    assert "task" not in inspect.signature(Client.call_tool).parameters


async def test_off_http_a_task_body_has_no_request_values() -> None:
    """``carried_task()`` is None on stdio: with no HTTP request there is no snapshot
    ("Path A")."""
    seen: dict[str, Any] = {}
    mcp = _app()

    @mcp.tool(task=True)
    async def tasked() -> str:
        seen["values"] = request_values()
        return "ok"

    async with Client(mcp.server) as client:
        await client.call_tool("tasked", {})

    assert seen == {"values": None}


def _plugin(root: Path) -> Path:
    skill = root / "plugin" / "skills" / "hotline"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: hotline\ndescription: Talk to agents.\n---\n\n# Hotline\n"
    )
    return root / "plugin"


async def test_add_plugin_serves_a_skill_from_a_directory(tmp_path: Path) -> None:
    """MCP-21: ``add_plugin(<dir holding skills/>)`` serves
    ``skill://hotline/hotline/SKILL.md``, and adds no tool."""
    mcp = QuickMCP(SERVER_NAME, config={})
    plugin = mcp.add_plugin(_plugin(tmp_path))

    async with Client(mcp.server) as client:
        tools = await client.list_tools()
        text = (await client.read_resource("skill://hotline/hotline/SKILL.md"))[0].text

    assert plugin.skills == ("skill://hotline/hotline/SKILL.md",)
    assert tools == []
    assert "# Hotline" in text


class _AgentResource(Component):
    """Registers ``agent://{name}`` as ``McpComponent`` did before Task 8."""

    def register(self, mcp: QuickMCP, section: Any) -> None:
        async def agent(name: str) -> dict[str, Any]:
            return {"name": name}

        mcp.resource("agent://{name}", name="agent")(agent)


def test_add_plugin_is_refused_beside_hotlines_agent_resource(tmp_path: Path) -> None:
    """MCP-21 against MCP-19: a server with its own ``agent://`` resource gets no
    plugin (kubed-mcp PLUG-72), and one with a plugin gets no ``agent://``. So
    ``create_app()`` serves no ``agent://``: Hotline's, put back ahead of the plugin
    ``McpComponent`` adds, refuses the app."""
    parts = (_AgentResource(), *components())
    with pytest.raises(PluginError, match=r"agent://\{name\}"):
        build(load_config(components=parts, config={}))

    served = QuickMCP(SERVER_NAME, config={})
    served.add_plugin(_plugin(tmp_path))
    with pytest.raises(ValueError, match="reserved for the plugins"):
        served.resource("agent://{name}")(lambda name: name)


async def test_a_library_miss_is_resource_not_found_with_its_reason() -> None:
    """A hook's ``NotFound()`` is FastMCP's own miss: ``INVALID_PARAMS``,
    "Resource not found: '<uri>'" and ``data={"uri": <uri>}``; ``NotFound(text)``
    adds ": <text>" (``answered``, MCP-19's misses)."""
    from kubed.mcp.resources import Library, NotFound, item

    class Pin(Library):
        """Pins."""

        scheme = "pin-lib"

        @item("plain/{x}", description="A plain miss.")
        async def plain(self, caller: Any, x: str) -> str:
            raise NotFound()

        @item("said/{x}", description="A miss with its reason.")
        async def said(self, caller: Any, x: str) -> str:
            raise NotFound("why")

    mcp = create_app()
    mcp.add_library(Pin())
    async with Client(mcp.server) as client:
        with pytest.raises(MCPError) as plain:
            await client.read_resource("pin-lib://plain/a")
        with pytest.raises(MCPError) as said:
            await client.read_resource("pin-lib://said/a")
    error = plain.value.error
    assert (error.code, error.message, error.data) == (
        INVALID_PARAMS,
        "Resource not found: 'pin-lib://plain/a'",
        {"uri": "pin-lib://plain/a"},
    )
    assert said.value.error.message == "Resource not found: 'pin-lib://said/a': why"


async def test_a_waits_hooks_awaitable_ends_the_read() -> None:
    """RES-16: the awaitable an ``async`` waits hook returns ends a ``?wait=`` read
    when it ends, so ``a2a://tasks/``' wait is capped by ``hub.max_wait`` where it
    is made, and a ``wait_cap`` of 1e12 never binds (Found 5, 6). A hook's None
    reads at once."""
    from kubed.mcp.resources import Library, item

    class Pin(Library):
        """Pins."""

        scheme = "pin-wait"
        wait_cap = 1e12

        @item("x/{n}", description="Waits n tenths of a second.", waits="changes")
        async def x(self, caller: Any, n: str) -> str:
            return n

        async def changes(self, caller: Any, n: str) -> Any:
            return asyncio.sleep(int(n) / 10) if int(n) else None

    mcp = create_app()
    mcp.add_library(Pin())
    loop = asyncio.get_running_loop()
    async with Client(mcp.server) as client:
        started = loop.time()
        await client.read_resource("pin-wait://x/3?wait=60")
        waited = loop.time() - started
        started = loop.time()
        await client.read_resource("pin-wait://x/0?wait=60")
        at_once = loop.time() - started
    assert 0.25 <= waited < 20  # not the minute it was given
    assert at_once < 20


# What agent tools need (#33's "Task 1 findings").


def _target(mcp: QuickMCP, seen: dict[str, Any]) -> None:
    """A throwaway ``send_message``: ``to`` and ``message``, and it may run as a task."""

    @mcp.tool(task=TaskConfig(mode="optional"), annotations={"readOnlyHint": False})
    async def target(to: str, message: str, ctx: Context) -> str:
        seen["tasked"] = ctx.is_background_task
        return f"{to}:{message}"


class _Rename(Middleware):
    """Turns a call of ``alias`` into ``target`` with ``to`` bound, as Task 6's
    ``_rewrite`` does."""

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        message = context.message
        if message.name == "alias":
            arguments = {**(message.arguments or {}), "to": "bound"}
            context = context.copy(
                message=message.model_copy(
                    update={"name": "target", "arguments": arguments}
                )
            )
        return await call_next(context)


async def test_a_middleware_can_rename_a_call_before_the_tasks_extension() -> None:
    """``context.copy(message=context.message.model_copy(update={"name": ...,
    "arguments": ...}))`` in ``on_call_tool`` runs the named tool: FastMCP looks the
    tool up after the chain, and the tasks extension reads the new name, so a tasks
    client gets a task of the registered tool (#33: agent tools)."""
    seen: dict[str, Any] = {}
    mcp = _app(_Added(_Rename()))
    _target(mcp, seen)

    async with Client(mcp.server) as client:
        task = await call_tool_task(client, "alias", {"message": "hi"})
        tasked = (await task.result()).data
        tasked_in_body = seen.pop("tasked")
    async with Client(mcp.server, mode="legacy") as client:
        plain = (await client.call_tool("alias", {"message": "hi"})).data

    assert task.task_id
    assert (tasked, tasked_in_body) == ("bound:hi", True)
    assert (plain, seen["tasked"]) == ("bound:hi", False)


class _Copied(Middleware):
    """Lists a copy of ``target`` as ``alias``, without ``to``, as Task 6's
    ``agent_tool`` does."""

    async def on_list_tools(self, context: Any, call_next: Any) -> Any:
        tools = list(await call_next(context))
        target = next(tool for tool in tools if tool.name == "target")
        parameters = copy.deepcopy(target.parameters)
        del parameters["properties"]["to"]
        parameters["required"].remove("to")
        alias = target.model_copy(
            update={
                "name": "alias",
                "title": "Alias",
                "description": "Sends to the bound agent.",
                "parameters": parameters,
            }
        )
        return [*tools, alias]


async def test_a_listing_may_hold_copies_of_a_registered_tool() -> None:
    """``on_list_tools`` may return ``tool.model_copy(update={"name", "title",
    "description", "parameters"})`` of a registered ``Tool``: it is listed as given,
    with the original's annotations, output schema and task setting, so a
    legacy-era listing shows its ``execution.taskSupport`` (#33: agent tools)."""
    mcp = _app(_Added(_Copied()))
    _target(mcp, {})

    async with Client(mcp.server, mode="legacy") as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
    async with Client(mcp.server) as client:
        modern = {tool.name: tool for tool in await client.list_tools()}

    target, alias = tools["target"], tools["alias"]
    assert (alias.title, alias.description) == ("Alias", "Sends to the bound agent.")
    assert set(alias.input_schema["properties"]) == {"message"}
    assert alias.input_schema["required"] == ["message"]
    assert alias.output_schema == target.output_schema
    assert alias.annotations == target.annotations
    assert alias.execution.task_support == "optional"
    assert modern["alias"].execution is None
    # The registered tool is untouched: the copy's parameters are its own.
    assert "to" in (await mcp.get_tool("target")).parameters["properties"]


class _Lookup(Middleware):
    """Records what the call's server answers for a name, and how many calls ran."""

    def __init__(self) -> None:
        self.found: dict[str, bool] = {}
        self.calls = 0

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        self.calls += 1
        server = context.fastmcp_context.fastmcp
        for name in ("target", "alias", "send_message"):
            self.found[name] = await server.get_tool(name) is not None
        return await call_next(context)


async def test_a_middleware_finds_a_registered_tool_by_name() -> None:
    """``on_call_tool`` reaches the call's server as ``context.fastmcp_context`` and
    its public ``fastmcp``, whose ``get_tool(name)`` is the registered ``Tool`` or
    None, and runs no middleware: how Task 6's ``_rewrite`` tells a registered name
    from an agent tool's (#33: agent tools)."""
    lookup = _Lookup()
    mcp = _app(_Added(lookup))
    _target(mcp, {})

    async with Client(mcp.server) as client:
        await client.call_tool("target", {"to": "a", "message": "hi"})
    direct = await mcp.server.call_tool("target", {"to": "a", "message": "hi"})

    assert lookup.found == {"target": True, "alias": False, "send_message": True}
    # One call each, the lookups included: get_tool reran no on_call_tool.
    assert lookup.calls == 2
    assert direct.structured_content == {"result": "a:hi"}


async def test_a_worker_has_no_query_but_keeps_carried_headers() -> None:
    """On a worker, ``request_values()`` is ``({}, headers)``: the query is lost, the
    client's ``hotline-agents`` and ``hotline-tools`` headers are there, and so is
    what ``carry`` wrote, read from the query while the request was live (#33: the
    caller and the worker)."""
    seen: dict[str, Any] = {}

    def carry(request: Any) -> dict[str, str | None]:
        return {
            "hotline-carried-agents": request.query_params.get("agents"),
            "hotline-carried-tools": request.query_params.get("tools"),
        }

    mcp = _app(carry=carry)

    @mcp.tool(task=True)
    async def tasked() -> str:
        seen["values"] = request_values()
        seen["worker"] = WORKER.get() is not None
        return "ok"

    error = await _call_over_http(
        mcp,
        "tasked",
        url="http://test/mcp?tools=agents&agents=x&agent=foo",
        headers={"Hotline-Agents": "a, ns/b", "Hotline-Tools": "agents"},
    )

    assert error is None
    assert seen["worker"] is True
    query, headers = seen["values"]
    assert query == {}
    assert headers["hotline-agents"] == ["a, ns/b"]
    assert headers["hotline-tools"] == ["agents"]
    assert headers["hotline-carried-agents"] == ["x"]
    assert headers["hotline-carried-tools"] == ["agents"]


async def test_the_config_is_never_reloaded() -> None:
    """kubed-mcp 0.10 loads the config once: ``QuickMCP.config`` has no setter, is
    the same object while serving, and no public name reloads it. So no agent
    appears or goes while serving (#33: MCP-28, ruling 1's exception does not
    apply)."""
    mcp = _app()
    loaded = mcp.config

    async with Client(mcp.server) as client:
        await client.list_tools()
        serving = mcp.config

    assert type(mcp).config.fset is None
    assert serving is loaded
    assert [name for name in dir(mcp) if "reload" in name.lower()] == []


async def test_fastmcp_declares_tools_list_changed() -> None:
    """FastMCP declares ``tools.listChanged``, on both eras, whatever the server
    sends: legacy from its default ``NotificationOptions``, 2026-07-28 from its
    ``subscriptions/listen`` handler. kubed-mcp offers no public way to turn it off
    (#33: ruling 1's "declares no ``tools.listChanged``" can't hold)."""
    mcp = _app()

    async with Client(mcp.server) as client:
        modern = client.server_capabilities.tools
    async with Client(mcp.server, mode="legacy") as client:
        legacy = client.initialize_result.capabilities.tools

    assert (modern.list_changed, legacy.list_changed) == (True, True)


@pytest.mark.filterwarnings("ignore:coroutine .* was never awaited:RuntimeWarning")
async def test_instructions_are_called_sync(caplog: pytest.LogCaptureFixture) -> None:
    """``mcp.instructions(fn)`` calls ``fn(delivery)`` and never awaits it: an async
    ``fn`` gives a coroutine, which is logged at error, and the server's built
    instructions stay. A sync ``fn`` runs inside the handshake, so it reads the
    request (``caller_of()``) and ``mcp.config`` (#33: instructions)."""
    mcp = create_app()
    seen: dict[str, Any] = {}

    async def written(delivery: Any) -> str:
        return "async"

    mcp.instructions(written)
    async with Client(mcp.server) as client:
        async_text = client.instructions

    def read(delivery: Any) -> str:
        seen["values"] = request_values()
        seen["config"] = mcp.config
        return "sync"

    mcp.instructions(read)
    async with Client(mcp.server) as client:
        sync_text = client.instructions

    assert async_text == mcp.server.instructions
    assert "instructions gave coroutine, not a string" in caplog.text
    assert sync_text == "sync"
    assert seen["config"] is mcp.config
    # In-memory: no HTTP request, so no values. Over HTTP they are the handshake's.
    assert seen["values"] is None


class _Refuse(Middleware):
    """Refuses every call and listing as an invalid params error."""

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        raise MCPError(INVALID_PARAMS, "Hotline-Agents item 1 must be …")

    async def on_list_tools(self, context: Any, call_next: Any) -> Any:
        raise MCPError(INVALID_PARAMS, "Hotline-Agents item 1 must be …")


async def test_an_mcp_error_from_on_call_tool_reaches_the_client() -> None:
    """``MCPError(INVALID_PARAMS, text)`` raised in ``on_call_tool`` (or
    ``on_list_tools``) reaches the client as a JSON-RPC error, code -32602, with the
    text as written, never as a tool error (#33: MCP-23's refusals)."""
    mcp = _app(_Added(_Refuse()))
    _target(mcp, {})

    async with Client(mcp.server) as client:
        with pytest.raises(MCPError) as called:
            await client.call_tool("target", {"to": "a", "message": "hi"})
        with pytest.raises(MCPError) as listed:
            await client.list_tools()

    for refused in (called.value.error, listed.value.error):
        assert (refused.code, refused.message) == (
            INVALID_PARAMS,
            "Hotline-Agents item 1 must be …",
        )
    assert INVALID_PARAMS == -32602


# What the A2A surface needs (#7's "Task 1 findings").


class _Named(BaseModel):
    name: str


async def _get(mcp: QuickMCP, *paths: str) -> list[httpx2.Response]:
    """GET each path from ``mcp``'s HTTP app, in-process, with its lifespan."""
    asgi = mcp.server.http_app()
    transport = httpx2.ASGITransport(app=asgi)
    async with (
        asgi.router.lifespan_context(asgi),
        httpx2.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        return [await client.get(path) for path in paths]


def _schema(document: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    """``node``, or the component schema its ``$ref`` names."""
    ref = node.get("$ref", "")
    return document["components"]["schemas"][ref.rpartition("/")[2]] if ref else node


async def test_a_declared_route_documents_its_errors_params_and_resource() -> None:
    """``mcp.route(..., errors={404: text}, parameters=[Param(..., in_="query")],
    mcp_resource=uri)`` serves the handler, and ``/openapi.json`` holds the query
    parameter, ``x-mcp-resource`` and a 404 whose body has ``error`` and ``detail``.
    ``mcp_resource`` only documents: no resource is served at it (A2A-5, MCP-19)."""
    seen: dict[str, Any] = {}
    mcp = create_app()

    @mcp.route(
        "GET",
        "/pin/{ns}/{name}",
        response=_Named,
        errors={404: "No such pin."},
        parameters=[Param("q", in_="query", description="A query.")],
        mcp_resource="pin://{ns}/{name}",
    )
    async def pin_get(request: Request) -> Response:
        """A pin."""
        seen["q"] = request.query_params.get("q")
        return JSONResponse({"name": request.path_params["name"]})

    served, document = await _get(mcp, "/pin/ns/x?q=1", "/openapi.json")
    async with Client(mcp.server) as client:
        with pytest.raises(MCPError) as missing:
            await client.read_resource("pin://ns/x")

    assert (served.status_code, served.json(), seen["q"]) == (200, {"name": "x"}, "1")
    doc = document.json()
    op = doc["paths"]["/pin/{ns}/{name}"]["get"]
    assert op["x-mcp-resource"] == "pin://{ns}/{name}"
    assert {"name": "q", "in": "query", "required": False} | {
        "description": "A query.",
        "schema": {"type": "string"},
    } in op["parameters"]
    not_found = op["responses"]["404"]
    assert not_found["description"] == "No such pin."
    body = _schema(doc, not_found["content"]["application/json"]["schema"])
    assert set(body["properties"]) == {"error", "detail"}
    assert body["required"] == ["error"]
    assert missing.value.error.message == "Resource not found: 'pin://ns/x'"


async def test_responses_documents_a_json_rpc_400() -> None:
    """``responses={400: (text, wire.JsonRpcResponse)}`` documents that model as the
    400's JSON body, a component named after it (A2A-3's 400)."""
    mcp = create_app()

    @mcp.route(
        "POST", "/pin/rpc", responses={400: ("Not JSON-RPC.", wire.JsonRpcResponse)}
    )
    async def pin_rpc(request: Request) -> Response:
        """A JSON-RPC pin."""
        return JSONResponse({})

    (document,) = await _get(mcp, "/openapi.json")

    doc = document.json()
    bad = doc["paths"]["/pin/rpc"]["post"]["responses"]["400"]
    assert bad["description"] == "Not JSON-RPC."
    schema = bad["content"]["application/json"]["schema"]
    assert schema == {"$ref": "#/components/schemas/JsonRpcResponse"}
    body = _schema(doc, schema)
    assert set(body["properties"]) == {"jsonrpc", "id", "result", "error"}


async def test_a_resource_template_segment_matches_no_slash() -> None:
    """A template's ``{namespace}`` matches no ``/``: ``pin://a/b/c`` against
    ``pin://{namespace}/{name}`` is FastMCP's not-found, -32602 (ruling 6: a
    multi-slash address names no agent)."""
    mcp = create_app()

    @mcp.resource("pin://{namespace}/{name}")
    def pin(namespace: str, name: str) -> str:
        return f"{namespace}|{name}"

    async with Client(mcp.server) as client:
        found = (await client.read_resource("pin://a/b"))[0].text
        with pytest.raises(MCPError) as missing:
            await client.read_resource("pin://a/b/c")

    assert found == "a|b"
    error = missing.value.error
    assert (error.code, error.message, error.data) == (
        INVALID_PARAMS,
        "Resource not found: 'pin://a/b/c'",
        {"uri": "pin://a/b/c"},
    )


def test_a2a_is_no_reserved_scheme() -> None:
    """Hotline's library takes ``a2a://`` (MCP-19): kubed-mcp reserves the plugins'
    schemes and MCP Apps' ``ui://``, not it."""
    from kubed.mcp.resources import RESERVED_SCHEMES

    assert "a2a" not in RESERVED_SCHEMES


async def test_a2a_registers_beside_the_plugin() -> None:
    """``create_app()`` carries the ``hotline`` plugin, so ``agent://`` is refused
    (PLUG-72), and the ``a2a://`` library is listed beside it."""
    mcp = create_app()
    with pytest.raises(ValueError, match="reserved for the plugins"):
        mcp.resource("agent://{name}")(lambda name: name)
    async with Client(mcp.server) as client:
        templates = {t.uri_template for t in await client.list_resource_templates()}
    assert "a2a://agents/{namespace}/{name}" in templates


async def test_a_folder_address_with_a_query_is_a_miss() -> None:
    """RES-25: a library address takes no query, so ``a2a://agents`` has no filters
    (MCP-7)."""
    uri = "a2a://agents?status=all"
    async with Client(create_app().server) as client:
        with pytest.raises(MCPError) as missing:
            await client.read_resource(uri)
    assert missing.value.error.message == (
        f"Resource not found: '{uri}': a library address takes no query"
    )


def test_a_special_takes_no_waits() -> None:
    """RES-16: ``special()`` has no ``waits``, so ``a2a://inbox/next``, which waits,
    is an item and not a special (MCP-39). Delete this pin, and the next, when
    kubed-mcp adds waits to a special."""
    from kubed.mcp.resources import special

    with pytest.raises(TypeError, match="waits"):
        special("x/_y", waits="hook")  # type: ignore[call-arg]


async def test_an_unlisted_special_with_a_wait_is_a_miss() -> None:
    """RES-25: ``?wait=`` on an unlisted special is a library address with a query,
    a miss that runs no hook."""
    from kubed.mcp.resources import Library, special

    ran: list[str] = []

    class Pin(Library):
        """Pins."""

        scheme = "pin-special"

        @special("box/_next", listed=False, description="An unlisted special.")
        async def next_one(self, caller: Any) -> str:
            ran.append("next")
            return "next"

    mcp = create_app()
    mcp.add_library(Pin())
    uri = "pin-special://box/_next?wait=5"
    async with Client(mcp.server) as client:
        with pytest.raises(MCPError) as missing:
            await client.read_resource(uri)
        read = await client.read_resource("pin-special://box/_next")
    assert missing.value.error.message == (
        f"Resource not found: '{uri}': a library address takes no query"
    )
    assert ran == ["next"] and read[0].text == "next"


async def test_a_completion_runs_the_collection_hook_without_read_middleware() -> None:
    """kubed-io/quick-mcp#202: ``completion/complete`` runs ``a2a://agents``' hook
    and no ``on_read_resource``, so Hotline's hooks apply the tenant and the selection
    themselves (MCP-23). Delete this pin when #202 lands."""
    seen: list[str] = []

    class Spy(Middleware):
        async def on_read_resource(self, context: Any, call_next: Any) -> Any:
            seen.append(str(context.message.uri))
            return await call_next(context)

    mcp = create_app({"backends": BACKENDS, "agents": AGENTS})
    mcp.add_middleware(Spy())
    async with Client(mcp.server) as client:
        done = await client.complete(
            {"type": "ref/resource", "uri": "a2a://agents/{namespace}/{name}"},
            {"name": "name", "value": ""},
            {"namespace": "default"},
        )
    assert list(done.values) == ["assistant", "reviewer"]
    assert seen == []


# What Hotline writes the gateway prefix around (#66's Found 4, 5 and 7). Each tool
# names an a2a:// address, a scheme the server serves, behind ``p+``.


def _naming(mcp: QuickMCP) -> QuickMCP:
    """``mcp`` with three tools that name ``a2a://x``: one returns it, one raises it,
    and one returns it and may run as a task."""

    @mcp.tool
    async def says() -> str:
        return "read a2a://x"

    @mcp.tool
    async def refuses() -> str:
        raise ToolError("read a2a://x")

    @mcp.tool(task=TaskConfig(mode="optional"))
    async def tasked() -> str:
        return "read a2a://x"

    return mcp


async def test_a_tool_error_s_text_is_written_on_a_direct_call() -> None:
    """kubed-mcp 0.13 (GW-17, quick-mcp#204) writes a direct call's ``ToolError`` as
    it writes its result, so there ``refusals()``' own write is a no-op. Path A's
    error is still Hotline's to write, as its result is (RES-14)."""
    from tests.test_visibility import over_http

    mcp = _naming(create_app())
    async with over_http(mcp, {"Hotline-Resource-Prefix": "p+"}) as client:
        said = await client.call_tool("says", {})
        with pytest.raises(ToolError) as refused:
            await client.call_tool("refuses", {})
    assert said.content[0].text == "read p+a2a://x"
    assert str(refused.value) == "read p+a2a://x"


async def test_a_task_run_result_is_not_written() -> None:
    """RES-14: a result run as an MCP task reaches the client unwritten, so Hotline
    writes a path A result itself (#66's Found 4)."""
    from tests.test_visibility import over_http

    mcp = _naming(create_app())
    async with over_http(mcp, {"Hotline-Resource-Prefix": "p+"}) as client:
        task = await call_tool_task(client, "tasked", {})
        result = await asyncio.wait_for(task.result(), 5)
    assert result.content[0].text == "read a2a://x"


async def test_a_plugin_named_as_the_target_is_not_written() -> None:
    """kubed-io/quick-mcp#205 (#66's Found 7): behind a target named ``hotline``,
    the skill's address stays plain in the instructions, and a read of it misses,
    so tests go behind ``hl+``. Delete this pin when #205 lands."""
    from tests.test_visibility import over_http

    headers = {"Hotline-Resource-Prefix": "hotline+"}
    async with over_http(create_app(), headers) as client:
        told = client.instructions or ""
        with pytest.raises(MCPError):
            await client.read_resource("skill://hotline/hotline/SKILL.md")
    assert "Guide: skill://hotline/hotline/SKILL.md" in told


async def test_a_route_streams_chunk_by_chunk() -> None:
    """Through ``StreamingASGITransport``, a declared route's ``StreamingResponse``
    reaches the client one chunk at a time: the app sends the next only once the
    client has read the last, so a buffering transport would hang (A2A-11's SSE)."""
    mcp = create_app()
    read = [anyio.Event(), anyio.Event()]

    async def events() -> Any:
        for n in range(3):
            yield f"data: {n}\n\n"
            if n < 2:
                await read[n].wait()

    @mcp.route("POST", "/pin/stream")
    async def pin_stream(request: Request) -> Response:
        """A stream."""
        return StreamingResponse(events(), media_type="text/event-stream")

    chunks: list[bytes] = []
    transport = StreamingASGITransport(mcp.server.http_app())
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        with anyio.fail_after(5):
            async with client.stream("POST", "/pin/stream") as response:
                async for chunk in response.aiter_bytes():
                    chunks.append(chunk)
                    if len(chunks) <= len(read):
                        read[len(chunks) - 1].set()

    assert response.headers["content-type"].startswith("text/event-stream")
    assert chunks == [b"data: 0\n\n", b"data: 1\n\n", b"data: 2\n\n"]


@config("pin")
class _PinSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True


class _PinRoutes(Component):
    """Declares a route in ``register`` only when its section is enabled, as
    ``A2AComponent`` does."""

    section = _PinSection

    def register(self, mcp: QuickMCP, section: Any) -> None:
        if not section.enabled:
            return

        @mcp.route("GET", "/pin/on")
        async def pin_on(request: Request) -> Response:
            """On."""
            return JSONResponse({"on": True})


@pytest.mark.parametrize("enabled", [True, False])
async def test_a2a_off_declares_no_a2a_route(enabled: bool) -> None:
    """A route a component declares only when its section says enabled is absent
    from ``/openapi.json`` and a 404 when off, and documented and served when on:
    how ``a2a: {enabled: false}`` drops the A2A paths (A2A-1)."""
    loaded = load_config(
        components=(*components(), _PinRoutes()), config={"pin": {"enabled": enabled}}
    )
    served, document = await _get(build(loaded), "/pin/on", "/openapi.json")

    assert ("/pin/on" in document.json()["paths"]) is enabled
    assert served.status_code == (200 if enabled else 404)


async def test_the_a2a_sdk_client_speaks_1_0() -> None:
    """a2a-sdk 1.4's JSON-RPC client, built from a resolved card, sends
    ``A2A-Version: 1.0`` and PascalCase methods: ``SendMessage``, then
    ``SendStreamingMessage`` with streaming on, ``GetTask`` and ``CancelTask``
    (A2A-3, A2A-4; Task 7's client tests). The card's GET, made before the factory
    exists, carries no version."""
    pytest.importorskip("a2a.client")
    import httpx
    from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
    from a2a.types import (
        CancelTaskRequest,
        GetTaskRequest,
        Message,
        Part,
        Role,
        SendMessageRequest,
    )

    seen: list[tuple[str | None, Any]] = []
    task = {
        "id": "tsk_1",
        "contextId": "ctx_1",
        "status": {"state": "TASK_STATE_WORKING"},
    }
    card = {
        "name": "echo",
        "description": "Echoes.",
        "version": "0.0.0",
        "supportedInterfaces": [
            {
                "url": "http://test/agents/default/echo/a2a",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            }
        ],
        "capabilities": {"streaming": True, "pushNotifications": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [],
    }

    async def agent_card(request: Request) -> Response:
        seen.append((request.headers.get("A2A-Version"), None))
        return JSONResponse(card)

    async def rpc(request: Request) -> Response:
        body = await request.json()
        seen.append((request.headers.get("A2A-Version"), body))
        if body["method"] == "SendStreamingMessage":
            answer = {"jsonrpc": "2.0", "id": body["id"], "result": {"task": task}}

            async def events() -> Any:
                yield f"data: {json.dumps(answer)}\n\n"

            return StreamingResponse(events(), media_type="text/event-stream")
        result = {"task": task} if body["method"] == "SendMessage" else task
        return JSONResponse({"jsonrpc": "2.0", "id": body["id"], "result": result})

    app = Starlette(
        routes=[
            Route("/agents/default/echo/.well-known/agent-card.json", agent_card),
            Route("/agents/default/echo/a2a", rpc, methods=["POST"]),
        ]
    )
    message = Message(role=Role.ROLE_USER, message_id="m1", parts=[Part(text="hi")])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        resolved = await A2ACardResolver(
            http, "http://test/agents/default/echo"
        ).get_agent_card()
        sent = []
        for streaming in (False, True):
            client = ClientFactory(
                ClientConfig(httpx_client=http, streaming=streaming)
            ).create(resolved)
            request = SendMessageRequest(message=message)
            sent += [event async for event in client.send_message(request)]
        got = await client.get_task(GetTaskRequest(id="tsk_1"))
        canceled = await client.cancel_task(CancelTaskRequest(id="tsk_1"))

    assert [event.task.id for event in sent] == ["tsk_1", "tsk_1"]
    assert (got.id, canceled.id) == ("tsk_1", "tsk_1")
    assert seen[0] == (None, None)
    calls = seen[1:]
    assert {version for version, _ in calls} == {"1.0"}
    assert [body["method"] for _, body in calls] == [
        "SendMessage",
        "SendStreamingMessage",
        "GetTask",
        "CancelTask",
    ]
    first = calls[0][1]
    assert first["jsonrpc"] == "2.0"
    assert first["params"] == {
        "message": {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "hi"}]},
        "configuration": {},
    }
    assert calls[2][1]["params"] == {"id": "tsk_1"}


# -- What two replicas need (#8's Task 1 findings)

# The longest a pin waits for a worker; never an assertion on timing.
ENDS = 5.0

needs_redis = pytest.mark.skipif(
    not REDIS_HOST, reason="HOTLINE_TEST_REDIS_HOST is not set"
)


class _Probe:
    """What ``probe`` saw: ``(n, hub)`` per run. ``probe(1)`` holds its worker's
    only slot until ``release`` is set."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.ran: list[tuple[int, Hub]] = []
        self.release = anyio.Event()


_probe = _Probe()


async def probe(n: int, hub: Inject[Hub]) -> None:
    """Docket work: records which app's hub ran it."""
    _probe.ran.append((n, hub))
    if n == 1:
        await _probe.release.wait()


def _replica(config: dict[str, Any]) -> QuickMCP:
    """Hotline's components, with kubed-mcp's ``TasksComponent`` last: one worker slot,
    and ``probe`` registered."""
    parts = (*components()[:-1], TasksComponent(concurrency=1, work=(probe,)))
    return build(load_config(components=parts, config=config))


def _redis_store(prefix: str) -> dict[str, Any]:
    """A store section on the test Redis, under a prefix of its own."""
    port = int(os.environ.get("HOTLINE_TEST_REDIS_PORT") or 6379)
    return {
        "store": {"engine": "redis", "prefix": prefix},
        "redis": {"host": REDIS_HOST, "port": port},
    }


@asynccontextmanager
async def _serving(*apps: QuickMCP) -> AsyncIterator[None]:
    """Every app's lifespan, held at once in this loop."""
    async with AsyncExitStack() as stack:
        for app in apps:
            asgi = app.server.http_app()
            await stack.enter_async_context(asgi.router.lifespan_context(asgi))
        yield


async def _ran(count: int) -> list[tuple[int, Hub]]:
    """``_probe.ran`` once it holds ``count`` runs."""
    async with asyncio.timeout(ENDS):
        while len(_probe.ran) < count:
            await asyncio.sleep(0.01)
    return list(_probe.ran)


async def _hubs_that_ran(a: QuickMCP, b: QuickMCP) -> tuple[set[Hub], set[Hub]]:
    """Serves ``a`` and ``b``, adds ``probe(1)`` on A's Docket and, once it holds its
    worker's only slot, ``probe(2)``: the two apps' hubs, and the hubs that ran them."""
    _probe.reset()
    async with _serving(a, b):
        hubs = {await a.resolve(Hub), await b.resolve(Hub)}
        docket = await a.resolve(Docket)
        try:
            await docket.add(probe)(1)
            await _ran(1)
            await docket.add(probe)(2)
            ran = await _ran(2)
        finally:
            _probe.release.set()
    return hubs, {hub for _, hub in ran}


@needs_redis
async def test_two_apps_on_one_redis_share_one_docket_queue(own_prefix: str) -> None:
    """Two apps on one Redis and ``store.prefix`` share Docket's queue
    (``<prefix>-tasks``), and both lifespans run at once in one loop, each with a
    worker of its own: work added on A's Docket runs on B's worker while A's only
    slot is busy."""
    store = _redis_store(own_prefix)
    hubs, ran_on = await _hubs_that_ran(_replica(store), _replica(store))

    assert ran_on == hubs


async def test_two_apps_on_the_memory_engine_and_one_prefix_share_one_queue() -> None:
    """On the memory engine too, two apps in one loop under one prefix (here the
    default, the server's name) share Docket's queue: Docket keeps one burner-redis
    per ``memory://`` URL and loop, and kubed-mcp names the queue after the prefix."""
    hubs, ran_on = await _hubs_that_ran(_replica({}), _replica({}))

    assert ran_on == hubs


async def test_two_apps_on_the_memory_engine_under_two_prefixes_share_nothing() -> None:
    """Under two prefixes, two apps on the memory engine share no queue: while
    ``probe(1)`` holds A's only slot, ``probe(2)`` added on A's Docket waits for it,
    and B's worker never sees it."""
    _probe.reset()
    a = _replica({"store": {"prefix": f"a-{uuid4().hex}"}})
    b = _replica({"store": {"prefix": f"b-{uuid4().hex}"}})
    async with _serving(a, b):
        hub_a = await a.resolve(Hub)
        docket = await a.resolve(Docket)
        try:
            await docket.add(probe)(1)
            await _ran(1)
            await docket.add(probe)(2)
            await asyncio.sleep(0.5)
            waiting = list(_probe.ran)
        finally:
            _probe.release.set()
        ran = await _ran(2)

    assert [n for n, _ in waiting] == [1]
    assert ran == [(1, hub_a), (2, hub_a)]


@needs_redis
async def test_a_bus_topic_is_a_redis_channel_under_the_prefix(own_prefix: str) -> None:
    """``Bus.publish(T, m)`` publishes ``m`` as JSON on the Redis channel
    ``<store.prefix>:bus:T``, so a plain Redis subscriber hears a cancel."""
    import redis.asyncio

    config = _redis_store(own_prefix)
    channel = f"{config['store']['prefix']}:bus:cancel:task:x"
    app = _replica(config)
    client = redis.asyncio.Redis(host=REDIS_HOST, port=config["redis"]["port"])
    pubsub = client.pubsub()
    try:
        async with _serving(app):
            bus = await app.resolve(Bus)
            await pubsub.subscribe(channel)
            async with asyncio.timeout(ENDS):
                while not await pubsub.get_message(timeout=ENDS):
                    pass  # the subscribe confirmation
            heard = await bus.publish("cancel:task:x", {"reason": "pin"})
            message = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=ENDS
            )
    finally:
        await pubsub.aclose()
        await client.aclose()

    assert heard == 1
    assert message is not None
    assert message["channel"] == channel.encode()
    assert json.loads(message["data"]) == {"reason": "pin"}


def test_the_worker_redelivery_timeout_is_not_public() -> None:
    """kubed-mcp's ``TasksComponent`` takes no redelivery argument: Docket's worker
    keeps the timeout FastMCP's ``DocketSettings`` gives it."""
    parameters = inspect.signature(TasksComponent).parameters

    assert [name for name in parameters if "redeliver" in name] == []


@needs_redis
async def test_fastmcp_s_env_sets_the_redelivery_timeout_a_dead_replica_needs(
    monkeypatch: pytest.MonkeyPatch, own_prefix: str
) -> None:
    """``FASTMCP_DOCKET_REDELIVERY_TIMEOUT`` (an ISO 8601 duration), set before the
    app is built, is the worker's redelivery timeout: kubed-mcp passes none, so
    FastMCP's ``DocketSettings`` reads it. A's lifespan, cancelled until it ends
    (one cancel only drains: Docket waits for its running work), stops renewing
    ``probe(1)``'s lease, and B's worker runs it again."""
    monkeypatch.setenv("FASTMCP_DOCKET_REDELIVERY_TIMEOUT", "PT1S")
    _probe.reset()
    store = _redis_store(own_prefix)
    a, b = _replica(store), _replica(store)
    hub_a, hub_b = await a.resolve(Hub), await b.resolve(Hub)
    served = anyio.Event()

    async def serve_a() -> None:
        async with _serving(a):
            served.set()
            await anyio.sleep_forever()

    serving_a = asyncio.create_task(serve_a())
    try:
        await served.wait()
        await (await a.resolve(Docket)).add(probe)(1)
        await _ran(1)
        async with asyncio.timeout(ENDS):
            while not serving_a.done():
                serving_a.cancel()
                await asyncio.sleep(0.05)
        async with _serving(b):
            try:
                ran = await _ran(2)
            finally:
                _probe.release.set()  # before B's lifespan drains
    finally:
        _probe.release.set()
        serving_a.cancel()
        with suppress(asyncio.CancelledError):
            await serving_a

    assert ran == [(1, hub_a), (1, hub_b)]


# --- Sign-in (#160): kubed-mcp 0.17's TokenAuth and OidcAuth -----------------------


def _signed_in(*parts: Component, **sections: Any) -> QuickMCP:
    """A bare server signing in with ``parts``, ``TokenAuth`` on ``TOKEN`` when none
    are given. ``who`` names ``principal()``'s answer, in a tool and on a route."""
    if not parts:
        parts, sections = (TokenAuth(),), {"auth": {"token": TOKEN}}
    mcp = QuickMCP("pin", components=parts, config=sections)

    @mcp.tool
    def who() -> dict[str, Any]:
        return {"shown": _shown(principal())}

    @mcp.route("GET", "/pin/checked")
    async def pin_checked(request: Request) -> Response:
        """Checked."""
        return JSONResponse(_shown(principal()))

    @mcp.route("GET", "/pin/open", public=True)
    async def pin_open(request: Request) -> Response:
        """Open."""
        return JSONResponse({"open": True})

    return mcp


def _shown(who: Principal | None) -> list[Any]:
    return [None] if who is None else [who.kind, who.subject, who.username]


async def test_a_checked_route_answers_401_bearer() -> None:
    """A route declared without ``public`` refuses a missing or wrong bearer before
    its handler runs, and runs for the token (AUTH-2)."""
    mcp = _signed_in()
    asgi = mcp.server.http_app()
    async with (
        asgi.router.lifespan_context(asgi),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=asgi), base_url="http://test"
        ) as client,
    ):
        none = await client.get("/pin/checked")
        wrong = await client.get("/pin/checked", headers=bearer("wrong"))
        good = await client.get("/pin/checked", headers=bearer(TOKEN))

    for refused in (none, wrong):
        assert refused.status_code == 401
        assert refused.headers["www-authenticate"] == "Bearer"
        assert refused.json() == {"error": "unauthorized", "detail": None}
    assert (good.status_code, good.json()) == (200, ["token", "admin", None])


async def test_a_public_route_runs_without_a_bearer() -> None:
    """``public=True`` skips the check: how the events route stays open (AUTH-2)."""
    [served] = await _get(_signed_in(), "/pin/open")
    assert (served.status_code, served.json()) == (200, {"open": True})


async def test_principal_kinds() -> None:
    """``principal()`` is the token's admin over HTTP, and the anonymous admin over the
    in-memory client, where nothing is checked (AUTH-1)."""
    mcp = _signed_in()
    async with Client(mcp.server) as client:
        in_memory = (await client.call_tool("who", {})).data["shown"]
    asgi = mcp.server.http_app()

    def factory(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=asgi), **options)

    transport = StreamableHttpTransport(
        "http://test/mcp", headers=bearer(TOKEN), httpx_client_factory=factory
    )
    async with asgi.router.lifespan_context(asgi), Client(transport) as client:
        over_http = (await client.call_tool("who", {})).data["shown"]

    assert in_memory == ["anonymous", "anonymous", None]
    assert over_http == ["token", "admin", None]


async def test_a_task_worker_keeps_the_principal_after_expiry(
    issuer: Issuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An MCP task's worker reads the JWT's principal after the JWT expired: kubed-mcp
    carries it, before ``TasksComponent`` as in ``components()`` (its AUTH-12)."""
    gate, seen = asyncio.Event(), []
    mcp = _signed_in(OidcAuth(), TasksComponent(), oidc=issuer.oidc())

    @mcp.tool(task=True)
    async def later() -> bool:
        await gate.wait()
        seen.append(_shown(principal()))
        return True

    jwt = issuer.mint()
    expired = SimpleNamespace(time=lambda: time.time() + 3600)
    asgi = mcp.server.http_app()

    def factory(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=asgi), **options)

    transport = StreamableHttpTransport(
        "http://test/mcp", headers=bearer(jwt), httpx_client_factory=factory
    )
    with anyio.fail_after(20):
        async with asgi.router.lifespan_context(asgi), Client(transport) as client:
            task = await call_tool_task(client, "later")
            # FastMCP's JWT clock only: past exp while the worker runs.
            monkeypatch.setattr(fastmcp_jwt, "time", expired)
            assert await mcp.auth.verify_token(jwt) is None
            gate.set()
            while not seen:
                await asyncio.sleep(0.01)
            monkeypatch.setattr(fastmcp_jwt, "time", time)  # the client polls again
            assert (await task.result()).data is True

    assert seen == [["oidc", "6b0f", "alice"]]


# --- What the docs generator needs (#43's Task 1 findings) -------------------------

APP = "kubed.hotline.main:create_app"
ROOT = Path(__file__).resolve().parent.parent


def _docs(wiki: Path, mode: str) -> int:
    return kubed.mcp.docs.main([APP, mode, "--wiki", str(wiki)])


@pytest.fixture
def written(tmp_path: Path) -> Path:
    """A wiki folder with the three generated pages, never the real wiki/."""
    wiki = tmp_path / "wiki"
    assert _docs(wiki, "--write") == 0
    return wiki


def test_docs_check_is_1_on_a_stale_page_and_0_on_a_fresh_one(
    written: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _docs(written, "--check") == 0
    tools = written / "Tools.md"
    tools.write_text(tools.read_text() + "stale\n")
    altered = tools.read_text()
    capsys.readouterr()
    assert _docs(written, "--check") == 1
    assert "Tools.md" in capsys.readouterr().err
    assert tools.read_text() == altered  # a check writes nothing


def test_docs_appends_notes_after_a_rule(written: Path) -> None:
    (written / "notes").mkdir()
    (written / "notes" / "Endpoints.notes.md").write_text("Operator note.\n")
    assert _docs(written, "--write") == 0
    assert (written / "Endpoints.md").read_text().endswith("\n---\n\nOperator note.\n")
    assert _docs(written, "--check") == 0


def test_the_pages_embed_no_package_version(written: Path) -> None:
    spec = yaml.safe_load((ROOT / "generated" / "openapi.yaml").read_text())
    versions = {spec["info"]["version"], importlib.metadata.version("kubed-hotline")}
    for page in ("Tools.md", "Configuration.md", "Endpoints.md"):
        text = (written / page).read_text()
        for version in versions:
            assert version not in text, f"{page} embeds {version}"


def test_a_server_built_with_no_config_lists_the_a2a_routes(written: Path) -> None:
    spec = yaml.safe_load((ROOT / "generated" / "openapi.yaml").read_text())
    expected = {
        (method.upper(), path)
        for path, item in spec["paths"].items()
        for method in item
        if method in {"get", "put", "post", "delete", "patch", "head", "options"}
    }
    text = (written / "Endpoints.md").read_text()
    headings = {
        tuple(line.removeprefix("## ").split(" ", 1))
        for line in text.splitlines()
        if line.startswith("## ") and line.split(" ")[1].isupper()
    }
    assert headings == expected
    assert "text/event-stream" in text
