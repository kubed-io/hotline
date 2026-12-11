"""Claude Code's hook input and output (MBR-6, MBR-8)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, field_validator

from .state import SESSION_ID

if TYPE_CHECKING:
    from .session import MemberSession, Outcome

EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolBatch", "Stop", "SessionEnd")

YOU_ARE = (
    "You are {address} on Hotline. Mail to you appears in this context: answer a "
    "message with send_message(to=<its from>, message=...), never in chat."
)
MAIL_HEAD = (
    "Hotline mail for {address}; answer with send_message(to=<from>), no task_id."
)
MAIL_ITEM = "\n\nfrom {sender} (task {task_id}):\n{text}"
# A notice of the session's own task (MAIL-22): the state it reached.
NOTICE_ITEM = "\n\nfrom {sender} (your task {task_id}, {state}):\n{text}"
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
        (NOTICE_ITEM if m.get("state") else MAIL_ITEM).format(
            sender=m["from"], task_id=m["task_id"], state=m.get("state"), text=m["text"]
        )
        for m in messages
    )


async def handle(event: str, hook: ClaudeInput, session: MemberSession) -> Outcome:
    """What one event does and prints. ``SessionEnd`` leaves a self-registered
    member and prints nothing. ``Stop`` only takes mail, and only for a session that
    already holds a member: it never attaches or heartbeats, so it blocks the turn for
    mail alone. Under ``stop_hook_active`` it does nothing at all: a second block
    would loop the turn."""
    from .session import Outcome

    if event == "SessionEnd":
        await session.leave()
        return Outcome(None)
    if event == "Stop" and hook.stop_hook_active:
        return Outcome(None)
    cwd = Path(hook.cwd) if hook.cwd else Path.cwd()
    title = hook.session_title or None
    state = session.state
    if event == "Stop":
        notices = []
    elif event == "SessionStart" or not state.member_key:
        notices = await session.attach(cwd, title)
    else:
        notices = await session.beat(title, cwd)
    if event == "SessionStart" and not notices and state.address and not state.lost:
        notices = [YOU_ARE.format(address=state.address)]
    messages = await session.take()
    shown = [m["id"] for m in messages]
    if messages:
        notices.append(mail_text(state.address or "", messages))
    # A joined member's job named it: a session with no title of its own takes it.
    named = (
        session.name
        if event == "SessionStart"
        and session.joined
        and not title
        and state.address
        and not state.lost
        else None
    )
    text = render(event, "\n\n".join(notices) or None, named)
    if not session.taken:
        return Outcome(text)

    async def settle() -> None:
        await session.settle(shown, session.taken)

    return Outcome(text, settle)
