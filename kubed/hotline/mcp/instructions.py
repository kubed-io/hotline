"""The server's instructions, written for the caller that asked (MCP-20).

kubed-mcp calls ``instructions`` inside each ``initialize`` and ``server/discover``,
so ``caller_of()`` reads that request's headers.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..caller import Caller, caller_of, member_of
from ..config import address, display
from ..domain import InvalidRequest

OFF = "Hotline is driven by a plugin in this session; it calls its tools itself."


def _who(caller: Caller, named: bool) -> str:
    """Who the caller is, said only when nothing resolves it later: a connection with
    member headers is a member, whom a tool call resolves (the handshake can't), so
    it is told nothing rather than something wrong."""
    return f" You are '{display(*address(caller.agent))}'." if named else ""


def _directory(caller: Caller, named: bool = True) -> str:
    return (
        f"Hotline lets you message other agents.{_who(caller, named)}\n"
        "Read a2a://agents to see who you can reach, then "
        "send_message(to=<namespace>/<name>, message=...): its reply is in the "
        "result.\n"
        "- context_id: pass the one a message returned to continue it; omit it "
        "for a new conversation.\n"
        "- Approvals: a task in input_required waits on you. Answer it with "
        "send_message(to, task_id, decision='approve' or 'reject').\n"
        "- Mail: answer a message you took with send_message(to=<its from>, "
        "message=...), no task_id.\n"
        "- A task still working returns its task_id: read "
        "a2a://tasks/<task_id>?wait=30; never resend. Cancel one with "
        "decision='cancel'.\n"
        "The full guide: skill://hotline/hotline/SKILL.md"
    )


def _agents(caller: Caller, named: bool = True) -> str:
    return (
        f"Hotline lets you message other agents.{_who(caller, named)}\n"
        "Each tool sends to one agent.\n"
        "- context_id: pass the one a message returned to continue it; omit it "
        "for a new conversation.\n"
        "- Approvals: a task in input_required waits on you. Answer it with the same "
        "tool, passing task_id and decision='approve' or 'reject'.\n"
        "- A task still working returns its task_id: read "
        "a2a://tasks/<task_id>?wait=30; never resend. Cancel one with "
        "decision='cancel'.\n"
        "The full guide: skill://hotline/hotline/SKILL.md"
    )


def _off(caller: Caller, named: bool = True) -> str:
    return OFF


# The instructions for each ``Hotline-Tools`` mode, each under 800 characters.
INSTRUCTIONS: dict[str, Callable[..., str]] = {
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
    # No middleware hook has run in a handshake, so a member's address isn't known
    # here: a connection with a key or a token is not named, whoever it claims to be.
    named = member_of() == (None, None)
    return INSTRUCTIONS[caller.tools](caller, named)
