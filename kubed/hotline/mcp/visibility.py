"""Which tools a caller is shown, what its call runs, and whether it may run as an MCP
task (MCP-4, MCP-5, MCP-23, MCP-25 to MCP-27).

``HotlineVisibility`` reads the caller first, on ``tools/list``, ``tools/call`` and an
``a2a://`` read, so a bad ``Hotline-*`` header is refused with its own text. A bad
``Hotline-Agents`` selection, whether its grammar or two items that clash, is invalid
params on all of them, in every mode (MCP-23). A folder read and a
completion of ``a2a://`` run no read middleware: the library's hooks refuse there.
Its component sits before ``TasksComponent``, whose carry would turn a refusal into an
internal error.

``directory`` and ``off`` list from ``LISTINGS``. The ``agents`` mode lists one tool per
selected agent, a copy of ``send_message`` without ``to`` (``agent_tools``). Both
sending modes list kubed-mcp's resource tools when it delivers them (DLV-6: a client
with resources off), so ``a2a://`` can be read, the inbox included, and both list
``cancel_task`` to a client that isn't a tasks client: a tool that stands in for a
client capability is listed only to a client without it, as DLV-6 and
selenium-flow's ``HideApps`` list theirs. A call of a name the server doesn't register
is looked up among the selected agents' tools, in every mode, and becomes
``send_message`` with ``to`` bound: a mode changes what is listed, never what can be
called.

Every middleware wraps the tasks extension, so on ``tools/call`` this runs before the
extension reads the call's name and the client's per-request tasks setting. That is
where a send from a connection with no name is refused (MCP-41), so nothing is
written on either path. Every request with a name makes that name's inbox
(``on_request``, MAIL-23).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import TYPE_CHECKING, Any

from kubed.mcp import Middleware, ToolError, delivery
from kubed.mcp.protocol import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    MCPError,
    TasksExtension,
    types,
)
from starlette.requests import Request

from ..caller import Caller, caller_of, touching_of
from ..domain import (
    NOT_JOINED,
    AgentTool,
    InvalidSelection,
    NotListener,
    Selection,
)
from . import hints
from .agent_tools import agent_tool
from .instructions import resource_tool_words
from .tools import TOOLS, refusals

if TYPE_CHECKING:
    from ..hub import Directory, Hub

TASKS = TasksExtension.identifier
CAPABILITIES = types.CLIENT_CAPABILITIES_META_KEY
SEND = "send_message"
# kubed-mcp's resource tools, listed only to a client with resources off (DLV-6).
RESOURCE_TOOLS = ("list_resources", "read_resource")
# Hotline's tools that stand in for MCP tasks' own ``tasks/cancel``: listed only to a
# client that isn't a tasks client (MCP-4), and callable by name by any.
TASK_TOOLS = ("cancel_task",)
# Hotline's own tools, for a call made with no server to ask (none is, over MCP).
REGISTERED = frozenset(tool.__name__ for tool in TOOLS)


def _directory(names: tuple[str, ...], tasks_client: bool) -> tuple[str, ...]:
    """Every tool, but ``TASK_TOOLS`` for a tasks client, which cancels with
    ``tasks/cancel``."""
    if tasks_client:
        return tuple(name for name in names if name not in TASK_TOOLS)
    return names


def _off(names: tuple[str, ...], tasks_client: bool) -> tuple[str, ...]:
    """Nothing: a plugin drives Hotline, and calls its tools by name."""
    return ()


# What ``directory`` and ``off`` list (MCP-4), given the tools served and whether the
# caller polls tasks through the extension. The ``agents`` mode lists the selected
# agents' tools, which ``HotlineVisibility`` builds. Every tool stays callable by name.
LISTINGS: dict[str, Callable[[tuple[str, ...], bool], tuple[str, ...]]] = {
    "directory": _directory,
    "off": _off,
}


def _strip_tasks(meta: dict[str, Any] | None) -> None:
    """Remove the per-request tasks opt-in from a request's lifted ``_meta`` (MCP-5).

    ``meta`` is a shallow copy of the request's ``_meta``: its nested dicts are the
    request's own, so they are replaced with copies that lack the entry, never edited.
    """
    if not meta or not isinstance(caps := meta.get(CAPABILITIES), Mapping):
        return
    extensions = caps.get("extensions")
    if not isinstance(extensions, Mapping) or TASKS not in extensions:
        return
    meta[CAPABILITIES] = {
        **caps,
        "extensions": {k: v for k, v in extensions.items() if k != TASKS},
    }


# The clients known to show their model the server's instructions.
TELLS = frozenset({"claude-ai"})


def _described(tools: Sequence[Any], caller: Caller) -> list[Any]:
    """``tools``, with kubed-mcp's resource tools described as Hotline's (MCP-46), each
    a copy: the registered one is every request's. A client in ``TELLS`` has read as
    much in the instructions, so its tools stay as they are."""
    if caller.client in TELLS:
        return list(tools)
    words = resource_tool_words(caller.tools)
    return [
        tool.model_copy(update={"description": words[tool.name]})
        if tool.name in words
        else tool
        for tool in tools
    ]


# The media type of a folder's row, as kubed-mcp lists it.
FOLDER = "inode/directory"
# The library's scheme, which reads the caller.
A2A_SCHEME = "a2a"


def _a2a_path(uri: str) -> str | None:
    """What follows ``a2a://`` in ``uri``, or None for another scheme. The scheme is
    matched in any case, as kubed-mcp serves it."""
    scheme, sep, rest = uri.strip().partition("://")
    return rest if sep and scheme.lower() == A2A_SCHEME else None


@contextmanager
def _mcp_refusals() -> Iterator[None]:
    """``refusals()`` outside ``tools/call``: a tool error there reaches the client as
    an internal error, so the refusal is an ``MCPError`` that keeps its text."""
    try:
        with refusals():
            yield
    except ToolError as refused:
        raise MCPError(INVALID_REQUEST, str(refused)) from None


def _invalid_params(refused: InvalidSelection) -> MCPError:
    """A bad selection, as the client reads it on every request (MCP-23)."""
    return MCPError(INVALID_PARAMS, str(refused))


def _caller(refusing: Callable[[], AbstractContextManager[None]]) -> Caller:
    """The request's caller. A bad selection is invalid params; any other bad header
    is refused by ``refusing``, as #6 maps it. The selection is caught first and
    raised outside ``refusing``, which would make it a tool error."""
    try:
        return caller_of()
    except InvalidSelection as refused:
        raise _invalid_params(refused) from None
    except Exception:
        with refusing():
            raise


async def _validated(
    directory: Directory, tenant: str, scope: Selection
) -> list[AgentTool]:
    """``directory.select(scope)``, two items that clash refused as invalid params."""
    try:
        return await directory.select(tenant, scope)
    except InvalidSelection as refused:
        raise _invalid_params(refused) from None


async def _registered(context: Any, name: str) -> bool:
    """Whether the server serves ``name`` as a tool of its own: FastMCP's public
    ``get_tool``, on the call's server. It runs no middleware."""
    ctx = context.fastmcp_context
    if ctx is None:
        return name in REGISTERED
    return await ctx.fastmcp.get_tool(name) is not None


async def _rewrite(context: Any, caller: Caller, directory: Directory) -> Any:
    """The call as Hotline runs it (MCP-27). A registered name is left alone. Any
    other is looked up among the selected agents' tools, in every mode, and becomes
    ``send_message`` with ``to`` bound to the agent's address, an inbox's full one.

    Raises:
        ToolError: an agent tool was passed ``to``, or, in the ``agents`` mode, the
            name is no selected agent's tool (the unknown-agent text). In another
            mode an unknown name goes on, to FastMCP's unknown-tool error.
    """
    message = context.message
    name = message.name
    if await _registered(context, name):
        return context
    with refusals():
        found = next(
            (
                s
                for s in await directory.select(caller.tenant, caller.agents)
                if s.tool == name
            ),
            None,
        )
        if found is None:
            if caller.tools == "agents":
                raise await directory.unknown(
                    caller.tenant, name, caller.agents, caller=caller.agent
                )
            return context
    arguments = dict(message.arguments or {})
    if "to" in arguments:
        raise ToolError(f"{name} sends only to its own agent; it takes no 'to'.")
    # An inbox's own full address, which reaches it however its name is shown
    # (MCP-26, MAIL-25).
    arguments["to"] = found.to
    return context.copy(
        message=message.model_copy(update={"name": SEND, "arguments": arguments})
    )


class HotlineVisibility(Middleware):
    """What a caller sees and calls. ``directory`` resolves the ``Directory`` on use:
    a middleware is added at registration, before the container builds anything."""

    def __init__(
        self,
        directory: Callable[[], Awaitable[Directory]],
        hub: Callable[[], Awaitable[Hub]] | None = None,
    ) -> None:
        self._directory = directory
        self._hub = hub

    async def on_request(self, context: Any, call_next: Any) -> Any:
        await self._touch()
        return await call_next(context)

    async def _touch(self) -> None:
        """A live request with a name makes its caller's inbox (MAIL-23), whatever
        it asks (``touching_of``, then ``Directory.own``). The name and the tenant are
        read as the caller's are; a bad one is
        no touch, never a refusal here: the request's own handling refuses it. A
        path A worker has no live request and touches nothing; stdio's is the
        process's ``HOTLINE_AGENT``, when it names one."""
        from kubed.mcp.request import get_http_request, request_values

        if self._hub is None:
            return
        request: Request | None = None
        try:
            request = get_http_request()
        except RuntimeError:  # no live HTTP request
            if request_values() is not None:  # a worker's carry
                return
        caller = touching_of(request)
        if caller is None:
            return
        hub = await self._hub()
        try:
            caller = await hub.directory.own(caller)
        except NotListener:
            return  # MAIL-26: a refused caller touches no inbox
        await hub.touch(caller.tenant, caller)

    async def on_list_tools(self, context: Any, call_next: Any) -> Any:
        ctx = context.fastmcp_context
        if ctx is None or ctx.request_context is None:
            # No request, as the wiki generator lists: every tool.
            return await call_next(context)
        caller = _caller(_mcp_refusals)
        directory = await self._directory()
        # The whole selection is validated before anything runs, in every mode, and
        # the agents mode lists it: with no selection, that is every agent.
        selected: list[AgentTool] = []
        if caller.agents.items is not None or caller.tools == "agents":
            selected = await _validated(directory, caller.tenant, caller.agents)
        tasks_client = (
            caller.tasks == "auto" and ctx.client_extension_settings(TASKS) is not None
        )
        tools = _described(await call_next(context), caller)
        if caller.tools != "agents":
            shown = set(
                LISTINGS[caller.tools](tuple(t.name for t in tools), tasks_client)
            )
            return [tool for tool in tools if tool.name in shown]
        send = next((tool for tool in tools if tool.name == SEND), None)
        listed = [agent_tool(send, s) for s in selected] if send else []
        # What kubed-mcp listed of its resource tools: a task is read through them
        # when resources are off.
        listed += [tool for tool in tools if tool.name in RESOURCE_TOOLS]
        if not tasks_client:
            listed += [tool for tool in tools if tool.name in TASK_TOOLS]
        return listed

    async def on_list_resources(self, context: Any, call_next: Any) -> Any:
        """A client with resources off is listed no folder (MCP-46): a person there
        attaches a listed resource by reading it, and a folder's address has no text.
        ``read_resource``'s description names the folders' indexes instead."""
        rows = await call_next(context)
        if context.fastmcp_context is None or delivery.current().resources != "off":
            return rows
        return [row for row in rows if row.to_mcp_resource().mime_type != FOLDER]

    async def on_read_resource(self, context: Any, call_next: Any) -> Any:
        if _a2a_path(str(context.message.uri)) is not None:
            # A bad header is refused with its own text, not as the caller's
            # dependency failing to resolve.
            caller = _caller(_mcp_refusals)
            if caller.agents.items is not None:
                await _validated(await self._directory(), caller.tenant, caller.agents)
        return await call_next(context)

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        directory = await self._directory()
        caller = _caller(refusals)
        try:
            caller, unheard = await directory.own(caller), None
        except NotListener as refused:
            # MCP-41, MAIL-26: refused below if it sends; cancel_task's body and the
            # library refuse the rest.
            unheard = str(refused)
        if caller.agents.items is not None:
            # The whole selection, before anything runs: a clash is the same refusal
            # on every call, never a tool error from inside send_message.
            await _validated(directory, caller.tenant, caller.agents)
        context = await _rewrite(context, caller, directory)
        # MCP-41: a send needs a name, and a covered one its listener (MAIL-26), an
        # agent tool's included now that it is a send_message call. The first
        # refusals of a send once it is one, and before the tasks extension, so
        # nothing is written on either path.
        if context.message.name == SEND and not caller.named:
            raise ToolError(NOT_JOINED)
        if context.message.name == SEND and unheard is not None:
            raise ToolError(hints.written(unheard))  # names _me (GW-11)
        if caller.tasks == "off":
            ctx = context.fastmcp_context
            request = ctx.request_context if ctx is not None else None
            if request is not None:
                # Before the tasks extension reads it: the call runs as path B.
                _strip_tasks(request.meta)
        return await call_next(context)
