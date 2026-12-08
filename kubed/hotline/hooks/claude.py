"""Claude Code's hook input and output (MBR-6, MBR-8)."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from .state import SESSION_ID

EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolBatch", "Stop", "SessionEnd")

YOU_ARE = (
    "You are {address} on Hotline. Mail to you appears in this context: answer a "
    "message with send_message(to=<its from>, message=...), never in chat."
)
MAIL_HEAD = (
    "Hotline mail for {address}; answer with send_message(to=<from>), no task_id."
)
MAIL_ITEM = "\n\nfrom {sender} (task {task_id}):\n{text}"
LOST = (
    "Hotline: this session no longer holds {address}: another session took the name, "
    "or the member left. Its mail no longer reaches you."
)
MOVED = "Hotline: this session is now {address}."


class ClaudeInput(BaseModel):
    """The fields of an event's JSON that hotline reads; the rest is ignored."""

    model_config = ConfigDict(extra="ignore")

    session_id: str
    cwd: str = ""
    session_title: str | None = None
    source: str | None = None
    stop_hook_active: bool = False
    agent_id: str | None = None
    reason: str | None = None

    @field_validator("session_id")
    @classmethod
    def _session_id(cls, value: str) -> str:
        if not SESSION_ID.fullmatch(value):
            raise ValueError("session_id")
        return value


def render(event: str, context: str | None, title: str | None = None) -> str | None:
    """The JSON a hook prints for ``event``, or None when there is nothing to say."""
    if event == "SessionEnd":
        return None
    if event == "Stop":
        if not context:
            return None
        return json.dumps({"decision": "block", "reason": context})
    if not context and not (event == "SessionStart" and title):
        return None
    specific: dict[str, Any] = {"hookEventName": event}
    if context:
        specific["additionalContext"] = context
    if event == "SessionStart" and title:
        specific["sessionTitle"] = title
    return json.dumps({"hookSpecificOutput": specific})


def mail_text(address: str, messages: list[dict[str, Any]]) -> str:
    """The mail as the context a session reads."""
    return MAIL_HEAD.format(address=address) + "".join(
        MAIL_ITEM.format(sender=m["from"], task_id=m["task_id"], text=m["text"])
        for m in messages
    )
