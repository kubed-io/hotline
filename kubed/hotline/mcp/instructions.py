"""The server's instructions, written for the caller that asked (MCP-20).

kubed-mcp calls ``instructions`` inside each ``initialize`` and ``server/discover``,
so ``caller_of()`` reads that request's headers.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..caller import Caller, caller_of
from ..domain import InvalidRequest

OFF = "Hotline is driven by a plugin in this session; it calls its tools itself."


def _directory(caller: Caller) -> str:
    return (
        f"Hotline lets you message other agents. You are '{caller.agent}'.\n"
        "Call list_agents to see who you can reach, then "
        "send_message(to=<name>, message=...): the agent's reply comes back in the "
        "result.\n"
        "- context_id: pass the one a reply returned to continue that conversation; "
        "omit it to start a new one.\n"
        "- Approvals: a task in input_required waits on you. Answer it with "
        "send_message(to, task_id, decision='approve' or 'reject').\n"
        "- get_task: a reply still working comes back with its task_id. Poll it with "
        "get_task(task_id, wait_seconds=...); never send the message again.\n"
        "The full guide: skill://hotline/hotline/SKILL.md"
    )


def _agents(caller: Caller) -> str:
    return (
        f"Hotline lets you message other agents. You are '{caller.agent}'.\n"
        "Each tool except get_task sends to one agent.\n"
        "- context_id: pass the one a reply returned to continue that conversation; "
        "omit it to start a new one.\n"
        "- Approvals: a task in input_required waits on you. Answer it with the same "
        "tool, passing task_id and decision='approve' or 'reject'.\n"
        "- get_task: a reply still working comes back with its task_id. Poll it with "
        "get_task(task_id, wait_seconds=...); never send the message again.\n"
        "The full guide: skill://hotline/hotline/SKILL.md"
    )


def _off(caller: Caller) -> str:
    return OFF


# The instructions for each ``Hotline-Tools`` mode, each under 800 characters.
INSTRUCTIONS: dict[str, Callable[[Caller], str]] = {
    "directory": _directory,
    "agents": _agents,
    "off": _off,
}


def instructions(_delivery: Any) -> str | None:
    """The instructions for the caller of this handshake. A bad ``Hotline-*`` header
    gives None, the server's built instructions: the caller's first listing or call
    is refused with the header named."""
    try:
        caller = caller_of()
    except InvalidRequest:
        return None
    return INSTRUCTIONS[caller.tools](caller)
