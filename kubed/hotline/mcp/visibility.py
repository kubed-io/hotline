"""Which tools a caller is shown, and whether its call may run as an MCP task
(MCP-4, MCP-5)."""

from __future__ import annotations

from typing import Any

from kubed.mcp import Middleware

TASKS_EXTENSION = "io.modelcontextprotocol/tasks"

# What each kind of caller lists (MCP-4). Every tool stays callable by name.
EVERY = ("list_agents", "send_message", "get_task")
WITH_TASKS = ("list_agents", "send_message")
HIDDEN: tuple[str, ...] = ()


class HotlineVisibility(Middleware):
    async def on_list_tools(self, context: Any, call_next: Any) -> Any:
        # TODO(kubed-io/hotline#6): MCP-4. Hotline-Tools: off lists HIDDEN; a client
        # that declares TASKS_EXTENSION, with Hotline-Tasks: auto, lists WITH_TASKS;
        # anyone else, and a listing with no request, lists EVERY.
        return await call_next(context)

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        # TODO(kubed-io/hotline#6): MCP-5. With Hotline-Tasks: off, drop the
        # client's tasks settings for this request before the tasks extension's own
        # on_call_tool reads them, so the call runs as path B.
        return await call_next(context)
