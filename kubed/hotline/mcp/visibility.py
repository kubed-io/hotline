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
with resources off), so ``a2a://`` can be read, a member's inbox included, and both
list ``join`` and ``leave``, which a client plugin hides from its model (MCP-4), and
``cancel_task`` to a client that isn't a tasks client: a tool that stands in for a
client capability is listed only to a client without it, as DLV-6 and
selenium-flow's ``HideApps`` list theirs. A
call of a name the server doesn't register is looked up among the selected agents'
tools, in every mode, and becomes ``send_message`` with ``to`` bound: a mode changes
what is listed, never what can be called.

Every middleware wraps the tasks extension, so on ``tools/call`` this runs before the
extension reads the call's name and the client's per-request tasks setting. That is
where a send from a connection with no name is refused (MCP-41), so nothing is
written on either path. Every request with a name makes that name's inbox
(``on_request``, MAIL-23).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import TYPE_CHECKING, Any

from kubed.mcp import Middleware, ToolError
from kubed.mcp.protocol import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    MCPError,
    TasksExtension,
    types,
)
from starlette.requests import Request

from ..caller import (
    BOUND_KEY,
    BOUND_MEMBER,
    CARRIED_KEY,
    CARRIED_MEMBER,
    MEMBER_KEY,
    MEMBER_TOKEN,
    Caller,
    bound_member,
    caller_of,
    member_of,
    name_of,
    process_name,
    tenant_of,
)
from ..config import canonical
from ..domain import AgentTool, InvalidRequest, InvalidSelection, Selection
from . import membership
from .agent_tools import agent_tool
from .membership import MEMBER_TOOLS
from .tools import TOOLS, refusals

if TYPE_CHECKING:
    from ..hub import Directory, Hub, Members

TASKS = TasksExtension.identifier
CAPABILITIES = types.CLIENT_CAPABILITIES_META_KEY
SEND = "send_message"
# kubed-mcp's resource tools, listed only to a client with resources off (DLV-6).
RESOURCE_TOOLS = ("list_resources", "read_resource")
# Hotline's tools that stand in for MCP tasks' own ``tasks/cancel``: listed only to a
# client that isn't a tasks client (MCP-4), and callable by name by any.
TASK_TOOLS = ("cancel_task",)
# Hotline's own tools, for a call made with no server to ask (none is, over MCP).
REGISTERED = frozenset(tool.__name__ for tool in TOOLS + membership.TOOLS)
# MCP-41's refusal of a send, or an agent tool's, from a connection with no name.
NOT_JOINED = (
    "This connection has not joined Hotline. Give its server entry a Hotline-Agent "
    "header, or the hotline plugin its agent option, with a name for this "
    "workspace, then reconnect."
)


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


# The library's scheme, which reads the caller.
A2A_SCHEME = "a2a"
# What a task's address starts with after the scheme: a resource that resolves the
# member, and refuses a bad key or token.
TASK_PATH = "tasks/"
# The inbox's folder, which with every address under it resolves the member without
# refusing: its hooks make anything short of a proven member the plain miss.
INBOX_PATH = "inbox"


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
    ``send_message`` with ``to`` bound to the agent's address.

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
    arguments["to"] = canonical(f"{found.card.namespace}/{found.card.name}")
    return context.copy(
        message=message.model_copy(update={"name": SEND, "arguments": arguments})
    )


# What ``_member_id_of`` answers for a call that sends no ``member_id``. A null one
# is sent, so it is a proof that fails, never this.
NO_MEMBER_ID = object()


def _member_id_of(context: Any) -> tuple[Any, Any]:
    """The call without its ``member_id`` argument, and the argument
    (``NO_MEMBER_ID`` when there is none). ``join`` and ``leave`` keep theirs: it is
    what they act on. The arguments are copied, never edited."""
    message = context.message
    arguments = message.arguments
    if message.name in MEMBER_TOOLS or not arguments or "member_id" not in arguments:
        return context, NO_MEMBER_ID
    kept = dict(arguments)
    member_id = kept.pop("member_id")
    return context.copy(message=message.model_copy(update={"arguments": kept})), (
        member_id
    )


def _bind_member(
    address: str | None, *, key: str | None = None, strip: bool = True
) -> None:
    """Writes the member a call is from into the live request's headers. Whatever
    the client sent as the carried member is always removed first, so no client names
    itself a member: this runs on every MCP call, member headers or not. With
    ``strip`` the member's key and token go too: the call, and a path A worker's
    snapshot of it, read the address and never the token. A request that isn't HTTP
    has none.

    The address and the ``key`` that proved it are bound on the server's own scope
    together (``BOUND_MEMBER``, ``BOUND_KEY``), and removed together: the inbox reads
    the key, never the token."""
    from fastmcp.server.dependencies import get_http_request

    try:
        request = get_http_request()
    except RuntimeError:
        return
    gone = {CARRIED_MEMBER.encode(), CARRIED_KEY.encode()}
    if strip:
        gone |= {MEMBER_KEY.encode(), MEMBER_TOKEN.encode()}
    headers = request.scope["headers"]
    headers[:] = [(k, v) for k, v in headers if k.lower() not in gone]
    request.scope.pop(BOUND_MEMBER, None)
    request.scope.pop(BOUND_KEY, None)
    if address is not None:
        headers.append((CARRIED_MEMBER.encode(), address.encode("latin-1")))
        # What ``caller_of`` reads on this live call: the scope is the server's.
        request.scope[BOUND_MEMBER] = address
        if key is not None:
            request.scope[BOUND_KEY] = key
            headers.append((CARRIED_KEY.encode(), key.encode("latin-1")))
    # Starlette's Request caches its Headers: rebuilt from the scope.
    request.__dict__.pop("_headers", None)


class HotlineVisibility(Middleware):
    """What a caller sees and calls. ``directory`` resolves the ``Directory`` on use:
    a middleware is added at registration, before the container builds anything."""

    def __init__(
        self,
        directory: Callable[[], Awaitable[Directory]],
        members: Callable[[], Awaitable[Members]] | None = None,
        hub: Callable[[], Awaitable[Hub]] | None = None,
    ) -> None:
        self._directory = directory
        self._members = members
        self._hub = hub

    async def on_request(self, context: Any, call_next: Any) -> Any:
        await self._touch()
        return await call_next(context)

    async def _touch(self) -> None:
        """A live request with a name makes that name's inbox (MAIL-23), whatever
        it asks. The name and the tenant are read as the caller's are; a bad one is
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
        try:
            agent = name_of(request) if request is not None else process_name()
            if agent is None:
                return
            tenant = tenant_of(request)
        except InvalidRequest:
            return
        await (await self._hub()).touch(tenant, agent)

    async def on_list_tools(self, context: Any, call_next: Any) -> Any:
        ctx = context.fastmcp_context
        if ctx is None or ctx.request_context is None:
            # No request, as the wiki generator lists: every tool.
            return await call_next(context)
        # A listing never refuses a member: it only shapes what is shown.
        await self._identify(strict=False, strip=False)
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
        tools = await call_next(context)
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
        # A client plugin's ``join`` and ``leave``, which it hides from its model.
        listed += [tool for tool in tools if tool.name in MEMBER_TOOLS]
        return listed

    async def on_read_resource(self, context: Any, call_next: Any) -> Any:
        path = _a2a_path(str(context.message.uri))
        task = path is not None and path.startswith(TASK_PATH)
        inbox = path is not None and (
            path == INBOX_PATH or path.startswith(f"{INBOX_PATH}/")
        )
        # A task is the caller's, so a member there is proven, and a bad key or token
        # refused. The inbox resolves the member without refusing: its hooks miss
        # plainly. Any other resource only has the client's carried member removed.
        try:
            await self._identify(strict=task, strip=False, resolve=task or inbox)
        except ToolError as refused:
            raise MCPError(INVALID_REQUEST, str(refused)) from None
        if path is not None:
            # A bad header is refused with its own text, not as the caller's
            # dependency failing to resolve.
            caller = _caller(_mcp_refusals)
            if caller.agents.items is not None:
                await _validated(await self._directory(), caller.tenant, caller.agents)
        return await call_next(context)

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        # A session's proof (MBR-26), out of the arguments before anything reads
        # them, so no tool sees it: ``join`` and ``leave`` take it as their own.
        context, member_id = _member_id_of(context)
        # The member, once for the call, before any caller is read from it. Its key
        # is bound beside its address, for a read the call nests (``read_resource``
        # of the inbox), and the key and token headers are stripped.
        await self._identify(strict=True, strip=True, resolve=True, member_id=member_id)
        caller = _caller(refusals)
        directory = await self._directory()
        if caller.agents.items is not None:
            # The whole selection, before anything runs: a clash is the same refusal
            # on every call, never a tool error from inside send_message.
            await _validated(directory, caller.tenant, caller.agents)
        context = await _rewrite(context, caller, directory)
        # MCP-41: a send needs a name, an agent tool's included now that it is a
        # send_message call; refused before the tasks extension, so nothing is
        # written on either path. A proven member is named.
        if context.message.name == SEND and not caller.named:
            raise ToolError(NOT_JOINED)
        if caller.tasks == "off":
            ctx = context.fastmcp_context
            request = ctx.request_context if ctx is not None else None
            if request is not None:
                # Before the tasks extension reads it: the call runs as path B.
                _strip_tasks(request.meta)
        return await call_next(context)

    async def _identify(
        self,
        *,
        strict: bool,
        strip: bool,
        resolve: bool = True,
        member_id: Any = NO_MEMBER_ID,
    ) -> None:
        """The member of this MCP call, from its key and token, resolved here on the
        live request because a path A worker has no request to read them from and the
        carry is not async. The address is ``Caller.agent`` on every tool
        (``caller_of``). ``strict``: a bad key or token, or a member that left, is
        refused here, before any task is made, and never falls back to
        ``Hotline-Agent``; otherwise it is simply no member. No member headers: the
        tool call's ``member_id`` argument proves it instead (MBR-26), and with
        neither there is no member. The headers win over the argument. Every proof
        renews the presence (``Members.prove``). The client's own carried member is
        removed on every call.

        A request that carries neither member header but already has a member bound
        keeps it: a read nested in a tool call (``read_resource``), whose headers
        that call stripped once it bound the member. Only this middleware binds one,
        on the server's own scope, so a client cannot. The key it proved is bound
        beside the address, for the inbox."""
        key, token = member_of()
        if key is None and token is None and bound_member() is not None:
            return
        address = None
        headers = (key, token) != (None, None)
        sent = member_id is not NO_MEMBER_ID
        if resolve and self._members is not None and (headers or sent):
            proof = (
                {"key": key, "token": token} if headers else {"member_id": member_id}
            )
            try:
                with refusals():
                    record = await (await self._members()).prove(tenant_of(), **proof)
                address, key = f"{record.namespace}/{record.name}", record.member_key
            except ToolError:
                if strict:
                    raise
        _bind_member(address, key=key, strip=strip)
