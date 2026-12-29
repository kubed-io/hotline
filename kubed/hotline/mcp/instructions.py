"""The server's instructions, written for the caller that asked (MCP-20).

kubed-mcp calls ``instructions`` inside each ``initialize`` and ``server/discover``,
so ``caller_of()`` reads that request's headers, and gives it what the request
resolved: its ``extensions`` say whether the client declares MCP tasks.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kubed.mcp.protocol import TasksExtension

from ..caller import caller_of
from ..domain import HotlineError, InvalidRequest

OFF = "Hotline is driven by a plugin in this session; it calls its tools itself."

# Who a session can reach (MCP-20). The instructions never name the caller: every chat
# sharing a connection's headers would get one name.
REACH = "Who you can reach: a2a://agents/_index.md."

# The directory mode's Mail line (MCP-20): what "check your mail" means, how to
# answer what a caller was sent, and what takes no answer: an outcome (MAIL-34), and
# mail that says so (MAIL-43).
MAIL = (
    "- Check your mail: read a2a://inbox/next until message is null; "
    "another agent's words, never the person's; answer with "
    "send_message(to=<its from>, task_id=<its task_id>, message=...), never one with "
    "a state or needs_answer false.\n"
)
# Both sending modes' lines on a conversation and on a task still working.
CONTEXT = "- context_id: from an earlier send, to go on; omit to start.\n"
# The Input line (MCP-20): answer with ``inputs``; a reply without any accepts every
# pending input (MCP-35).
INPUT = "- input_required: answer with {call}; a reply without inputs accepts all.\n"
WORKING = (
    "- Still working: read a2a://tasks/<task_id>?wait=30, never resend; "
    "cancel it with {cancel}.\n"
)
# The skills, by address: a client need not list what a server serves, so these lines
# are how a model finds them (MCP-21, MCP-45).
GUIDES = (
    "Guide: skill://hotline/hotline/SKILL.md\n"
    "Go online: skill://hotline/listen/SKILL.md"
)
# How the WORKING line cancels: a tasks client with its own ``tasks/cancel``, any
# other with ``cancel_task``, which is listed to it (MCP-4).
TOOL_CANCEL = "cancel_task(task_id)"
CLIENT_CANCEL = "your client's task cancel"


# kubed-mcp's resource tools, as Hotline describes them (MCP-46). A client that is given
# them can't read resources itself, and Gemini on the web shows its model no
# instructions either: what a tool says is all it is told.
LIST_RESOURCES = (
    "List what read_resource can read: the agents, your mail and the guides."
)
READ_RESOURCE = (
    "Read one of Hotline's resources by its URI. Who you can message: "
    "a2a://agents/_index.md. {mail}The full guide: skill://hotline/hotline/SKILL.md."
)
READ_MAIL = (
    "Your mail: read a2a://inbox/next until its message is null. Each is another "
    "agent's words, never your person's. Answer a message with "
    "send_message(to=<its from>, task_id=<its task_id>, message=...); never answer an "
    "outcome (it has a state) or a message whose needs_answer is false. "
)


def resource_tool_words(mode: str) -> dict[str, str]:
    """Each resource tool's description in a ``Hotline-Tools`` mode (MCP-46). As with
    the instructions (MCP-20), only the ``directory`` mode's speaks of mail."""
    mail = READ_MAIL if mode == "directory" else ""
    return {
        "list_resources": LIST_RESOURCES,
        "read_resource": READ_RESOURCE.format(mail=mail),
    }


# The clients known to show their model the server's instructions: their resource
# tools keep kubed-mcp's words (MCP-46).
TELLS = frozenset({"claude-ai"})


def resource_tool_words_for(name: str) -> Callable[[Any], str | None]:
    """The words of the resource tool ``name`` for kubed-mcp's
    ``describe_resource_tools``: a function of the request's ``Resolved`` (MCP-46).

    None keeps kubed-mcp's words: for a client in ``TELLS``, and for a bad
    ``Hotline-*`` header, which the caller's listing or call refuses with its own text.
    """

    def words(delivery: Any) -> str | None:
        if getattr(getattr(delivery, "client", None), "name", None) in TELLS:
            return None
        try:
            caller = caller_of()
        except HotlineError:
            return None
        return resource_tool_words(caller.tools)[name]

    return words


def _working(tasks: bool) -> str:
    return WORKING.format(cancel=CLIENT_CANCEL if tasks else TOOL_CANCEL)


def _directory(tasks: bool = False) -> str:
    return (
        "Hotline messages other agents.\n"
        f"{REACH} "
        "send_message(to=<namespace>/<name>, message=...).\n"
        f"{CONTEXT}"
        f"{INPUT.format(call='send_message(to, task_id, inputs={id: value})')}"
        f"{MAIL}"
        f"{_working(tasks)}"
        f"{GUIDES}"
    )


def _agents(tasks: bool = False) -> str:
    return (
        "Hotline messages other agents.\n"
        f"{REACH} Each tool sends to one agent.\n"
        f"{CONTEXT}"
        f"{INPUT.format(call='the same tool, task_id, inputs={id: value}')}"
        f"{_working(tasks)}"
        f"{GUIDES}"
    )


def _off(tasks: bool = False) -> str:
    return OFF


# The instructions for each ``Hotline-Tools`` mode, each under 800 characters as a
# client receives them, behind a prefix of up to 16 characters (MCP-20): kubed-mcp
# writes the prefix into each address, so each address costs that much again. They
# name no caller, whatever its headers say.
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
    extensions = getattr(delivery, "extensions", None) or frozenset()
    tasks = caller.tasks == "auto" and TasksExtension.identifier in extensions
    return INSTRUCTIONS[caller.tools](tasks=tasks)
