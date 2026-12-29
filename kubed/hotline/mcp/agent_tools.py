"""Agent tools: a selected agent as a tool of its own, in the ``agents`` mode
(MCP-25, MCP-26).

An agent tool is ``send_message`` with ``to`` bound: listed as a copy of its
registered ``Tool``, and called as ``send_message`` itself (``HotlineVisibility``
rewrites the call). So it keeps ``send_message``'s annotations, output schema and
task setting, and runs its body. The ``Tool`` comes from the listing's ``call_next``:
no FastMCP name is imported here.
"""

from __future__ import annotations

import copy
from typing import Any

from ..config import display
from ..domain import AgentCard, AgentTool

# The longest description a tool is given.
MAX_DESCRIPTION = 1024
# What only mail takes (MAIL-43, MAIL-44): a configured agent's tool leaves them out.
MAIL_ONLY = ("needs_answer", "also_answers")
CUT = "…"


def describe(card: AgentCard) -> str:
    """The agent tool's description: the card's, its configured skills, and what the
    tool does. Over ``MAX_DESCRIPTION``, the card's description is cut first, so the
    last lines survive; when they alone are too long, the whole text is cut."""
    # An inbox's ``mail`` skill, like ``default``, says nothing the tool does not.
    plain = ("default", "mail") if card.kind == "inbox" else ("default",)
    skills = [skill.name for skill in card.skills if skill.id not in plain]
    tail = [f"Skills: {', '.join(skills)}."] if skills else []
    tail.append(
        f"Sends a message to {display(card.namespace, card.name)} through Hotline; "
        "pass context_id to continue a conversation."
    )
    rest = "\n".join(tail)
    text = f"{card.description}\n{rest}"
    if len(text) <= MAX_DESCRIPTION:
        return text
    # Room for the cut description, its newline taken.
    room = MAX_DESCRIPTION - len(rest) - 1
    if room >= len(CUT):
        return card.description[: room - len(CUT)] + CUT + "\n" + rest
    return text[: MAX_DESCRIPTION - len(CUT)] + CUT


def agent_tool(send: Any, selected: AgentTool) -> Any:
    """``send``, ``send_message``'s registered ``Tool``, as ``selected``'s own: its
    name, the card's title and ``describe(card)``, and the parameters without ``to``,
    or ``MAIL_ONLY`` when the agent is no inbox.
    The parameters are deep-copied: a ``model_copy`` is shallow, so the registered
    tool would lose ``to`` too."""
    card = selected.card
    parameters = copy.deepcopy(send.parameters)
    for name in ("to",) if card.kind == "inbox" else ("to", *MAIL_ONLY):
        parameters.get("properties", {}).pop(name, None)
    required = [p for p in parameters.pop("required", []) if p != "to"]
    if required:
        parameters["required"] = required
    return send.model_copy(
        update={
            "name": selected.tool,
            "title": card.title,
            "description": describe(card),
            "parameters": parameters,
        }
    )
