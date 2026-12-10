"""The server's instructions, written for the caller that asked (MCP-20).

kubed-mcp calls ``instructions`` inside each ``initialize`` and ``server/discover``,
so ``caller_of()`` reads that request's headers, and gives it what the request
resolved: its ``extensions`` say whether the client declares MCP tasks.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kubed.mcp.protocol import TasksExtension

from ..caller import Caller, caller_of, member_of
from ..config import address, display
from ..domain import InvalidRequest

OFF = "Hotline is driven by a plugin in this session; it calls its tools itself."

# The Mail line (MCP-20): a member reads its inbox's cursor; any other caller of the
# directory mode only answers what it was sent.
MEMBER_MAIL = (
    "- Mail: read a2a://inbox/_next until its message is null; each read acknowledges "
    "the one before. Answer each with send_message(to=<its from>, message=...), no "
    "task_id.\n"
)
CALLER_MAIL = (
    "- Mail: answer a message with send_message(to=<its from>, message=...), no "
    "task_id.\n"
)
# Both sending modes' lines on a conversation and on a task still working.
CONTEXT = "- context_id: pass a message's to continue it; omit to start anew.\n"
# The Input line (MCP-20): answer with ``inputs``; a reply without any accepts every
# pending input (MCP-35).
INPUT = (
    "- Input: answer input_required with {call}; a reply without inputs accepts all.\n"
)
WORKING = (
    "- A task still working: read a2a://tasks/<task_id>?wait=30, never resend; "
    "cancel it with {cancel}.\n"
)
# How the WORKING line cancels: a tasks client with its own ``tasks/cancel``, any
# other with ``cancel_task``, which is listed to it (MCP-4).
TOOL_CANCEL = "cancel_task(task_id)"
CLIENT_CANCEL = "your client's task cancel"


def _working(tasks: bool) -> str:
    return WORKING.format(cancel=CLIENT_CANCEL if tasks else TOOL_CANCEL)


def _who(caller: Caller, named: bool) -> str:
    """Who the caller is, said only when nothing resolves it later: a connection with
    member headers is a member, whom a tool call resolves (the handshake can't), so
    it is told nothing rather than something wrong."""
    return f" You are '{display(*address(caller.agent))}'." if named else ""


def _mail(member: bool) -> str:
    """The Mail line: the inbox's cursor for a connection with the member key header,
    else the directory mode's answer line."""
    return MEMBER_MAIL if member else CALLER_MAIL


def _directory(
    caller: Caller, named: bool = True, member: bool = False, tasks: bool = False
) -> str:
    return (
        f"Hotline lets you message other agents.{_who(caller, named)}\n"
        "Read a2a://agents/_index.md for who you can reach, then "
        "send_message(to=<namespace>/<name>, message=...): its reply is in the "
        "result.\n"
        f"{CONTEXT}"
        f"{INPUT.format(call='send_message(to, task_id, inputs={id: value})')}"
        f"{_mail(member)}"
        f"{_working(tasks)}"
        "Full guide: skill://hotline/hotline/SKILL.md"
    )


def _agents(
    caller: Caller, named: bool = True, member: bool = False, tasks: bool = False
) -> str:
    return (
        f"Hotline lets you message other agents.{_who(caller, named)}\n"
        "Each tool sends to one agent.\n"
        f"{CONTEXT}"
        f"{INPUT.format(call='the same tool, task_id, inputs={id: value}')}"
        # send_message is callable by name in this mode, so a member is told of it.
        f"{_mail(True) if member else ''}"
        f"{_working(tasks)}"
        "Full guide: skill://hotline/hotline/SKILL.md"
    )


def _off(
    caller: Caller, named: bool = True, member: bool = False, tasks: bool = False
) -> str:
    return OFF


# The instructions for each ``Hotline-Tools`` mode, each under 800 characters as a
# client receives them, behind a prefix of up to 16 characters (MCP-20): kubed-mcp
# writes the prefix into each address, so each address costs that much again.
INSTRUCTIONS: dict[str, Callable[..., str]] = {
    "directory": _directory,
    "agents": _agents,
    "off": _off,
}


def instructions(delivery: Any) -> str | None:
    """The instructions for the caller of this handshake. A bad ``Hotline-*`` header
    gives None, the server's built instructions: the caller's first listing or call
    is refused with the header named.

    ``delivery`` is kubed-mcp's ``Resolved`` for the handshake: a client whose
    ``extensions`` hold the tasks extension, with ``Hotline-Tasks: auto``, is a tasks
    client, and cancels with its own task cancel (MCP-20)."""
    try:
        caller = caller_of()
    except InvalidRequest:
        return None
    # No middleware hook has run in a handshake, so a member's address isn't known
    # here: a connection with a key or a token is not named, whoever it claims to be.
    # One with the key header is told of its inbox.
    key, token = member_of()
    named = (key, token) == (None, None)
    extensions = getattr(delivery, "extensions", None) or frozenset()
    tasks = caller.tasks == "auto" and TasksExtension.identifier in extensions
    return INSTRUCTIONS[caller.tools](
        caller, named, member=key is not None, tasks=tasks
    )
