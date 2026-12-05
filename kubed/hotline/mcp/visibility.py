"""Which tools a caller is shown, and whether its call may run as an MCP task
(MCP-4, MCP-5).

``HotlineVisibility`` reads the caller first, on ``tools/list`` and on ``tools/call``,
so a bad ``Hotline-*`` header is refused with its own text. Its component sits before
``TasksComponent``, whose carry would turn the same refusal into an internal error.
Every middleware wraps the tasks extension, so on ``tools/call`` it runs before the
extension reads the client's per-request tasks setting. It reads the caller on
``resources/read`` too, so ``task://`` is the caller's own.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from kubed.mcp import Middleware, ToolError
from kubed.mcp.protocol import (
    INTERNAL_ERROR,
    INVALID_REQUEST,
    MCPError,
    TasksExtension,
    types,
)

from ..caller import caller_of
from .resources import TASK_URI
from .tools import refusals

TASKS = TasksExtension.identifier
CAPABILITIES = types.CLIENT_CAPABILITIES_META_KEY


def _directory(names: tuple[str, ...], tasks_client: bool) -> tuple[str, ...]:
    """Every tool. A tasks client polls a task through the extension, so it is not
    shown ``get_task``, which it may still call."""
    return tuple(name for name in names if not (tasks_client and name == "get_task"))


def _agents(names: tuple[str, ...], tasks_client: bool) -> tuple[str, ...]:
    """A tool per agent the caller may reach."""
    raise NotImplementedError("MCP-4, MCP-25: kubed-io/hotline#33")


def _off(names: tuple[str, ...], tasks_client: bool) -> tuple[str, ...]:
    """Nothing: a plugin drives Hotline, and calls its tools by name."""
    return ()


# What each ``Hotline-Tools`` mode lists (MCP-4), given the tools served and whether
# the caller polls tasks through the extension. Every tool stays callable by name.
LISTINGS: dict[str, Callable[[tuple[str, ...], bool], tuple[str, ...]]] = {
    "directory": _directory,
    "agents": _agents,
    "off": _off,
}


def _rewrite(context: Any) -> Any:
    """The call as Hotline runs it: as it came, until #33 maps an agent's own tool to
    ``send_message``."""
    return context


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


# What a task:// URI starts with: the one resource that reads the caller.
TASK_SCHEME = TASK_URI.split("{", 1)[0]


@contextmanager
def _mcp_refusals() -> Iterator[None]:
    """``refusals()`` outside ``tools/call``: a tool error there reaches the client as
    an internal error, so the refusal is an ``MCPError`` that keeps its text."""
    try:
        with refusals():
            yield
    except ToolError as refused:
        raise MCPError(INVALID_REQUEST, str(refused)) from None


@contextmanager
def _blanks() -> Iterator[None]:
    """A blank's text, to the client: as the HTTP door's 501, it names its issue."""
    try:
        yield
    except NotImplementedError as blank:
        raise MCPError(INTERNAL_ERROR, str(blank)) from None


class HotlineVisibility(Middleware):
    async def on_list_tools(self, context: Any, call_next: Any) -> Any:
        ctx = context.fastmcp_context
        if ctx is None or ctx.request_context is None:
            # No request, as the wiki generator lists: every tool.
            return await call_next(context)
        with _mcp_refusals():
            caller = caller_of()
        tasks_client = (
            caller.tasks == "auto" and ctx.client_extension_settings(TASKS) is not None
        )
        tools = await call_next(context)
        with _blanks():
            shown = set(
                LISTINGS[caller.tools](tuple(t.name for t in tools), tasks_client)
            )
        return [tool for tool in tools if tool.name in shown]

    async def on_read_resource(self, context: Any, call_next: Any) -> Any:
        if str(context.message.uri).startswith(TASK_SCHEME):
            # task:// is the caller's: a bad header is refused with its own text, not
            # as the caller's dependency failing to resolve.
            with _mcp_refusals():
                caller_of()
        return await call_next(context)

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        context = _rewrite(context)
        with refusals():
            caller = caller_of()
        if caller.tasks == "off":
            ctx = context.fastmcp_context
            request = ctx.request_context if ctx is not None else None
            if request is not None:
                # Before the tasks extension reads it: the call runs as path B.
                _strip_tasks(request.meta)
        return await call_next(context)
