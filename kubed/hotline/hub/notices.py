"""A member's own task, mailed to it once it settles (MAIL-22).

A task whose sender was a proven member (MBR-26) carries ``notice``. Each state its
sender must see (a settled one: terminal or ``input_required``) is given to it once,
inline or by mail, and ``told`` keeps which (``mark``). While the sender's call waits
on the task ``told`` is None, and nothing is mailed: the call returns the state, and
``TaskRecords.returned`` mails only one that came after what it returned. Once the call
has returned, a write that settles the task in a state not yet told mails it
(``due``). The mail is ``{task_id, context_id, from, state, text}`` and, for an input,
``pending_inputs``, built from the stored record, which is redacted already (BCK-15).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kubed.mcp.queue import Inbox

from ..config import MembersSettings, address, display
from ..domain import (
    INTERRUPTED_STATES,
    TERMINAL_STATES,
    TaskRecord,
    TaskState,
)
from .member_records import BOX_MAX, MemberRecords, box_name
from .wakes import Wakes

log = logging.getLogger(__name__)

# The reasons of a cancel the sender made itself: its cancel, its hang-up, its newer
# message. It knows: no mail.
CANCELLED_BY_CALLER = "cancelled by the caller"
SUPERSEDED = "superseded by a newer message"
_OWN = frozenset({CANCELLED_BY_CALLER, SUPERSEDED})

# The states a sender must see.
NOTICE_STATES = TERMINAL_STATES | INTERRUPTED_STATES


def mark(record: TaskRecord) -> str:
    """What the sender was told of ``record``: its state at its turn, so each input
    a task waits on is a notice of its own."""
    return f"{record.state.value}:{record.turn}"


def owed(record: TaskRecord) -> bool:
    """``record`` is a state its sender must see: settled, and not a cancel it made."""
    if record.state not in NOTICE_STATES:
        return False
    return not (record.state == TaskState.CANCELLED and record.status_message in _OWN)


def due(record: TaskRecord) -> bool:
    """A write of ``record`` mails it: a member's task, whose call has returned, in a
    state it must see and has not been told."""
    return (
        record.notice is not None
        and record.told is not None
        and owed(record)
        and mark(record) != record.told
    )


def body(record: TaskRecord) -> dict[str, Any]:
    """The mail of ``record``: what its sender reads of it, as a send returns it."""
    from ..views import TaskView

    view = TaskView.of(record)
    if record.state == TaskState.COMPLETED:
        text = view.message or ""
    elif record.state == TaskState.INPUT_REQUIRED:
        text = "\n\n".join(t for t in (view.message, view.status_message) if t)
    else:
        text = view.status_message or view.message or record.state.value
    mail: dict[str, Any] = {
        "task_id": record.task_id,
        "context_id": record.context_id,
        "from": display(*address(record.agent)),
        "state": record.state.value,
        "text": text,
    }
    if record.state == TaskState.INPUT_REQUIRED:
        mail["pending_inputs"] = [
            p.model_dump(mode="json") for p in view.pending_inputs
        ]
    return mail


class Notices:
    """Posts a member's task to its inbox (MAIL-22): mail as any other (MAIL-5),
    living ``members.mail_ttl`` in the box, and waking the box as mail does (MAIL-7)."""

    def __init__(
        self,
        inbox: Inbox,
        members: MemberRecords,
        settings: MembersSettings,
        wakes: Wakes,
    ) -> None:
        self._inbox = inbox
        self._members = members
        self._settings = settings
        self._wakes = wakes

    async def post(self, record: TaskRecord) -> None:
        """Puts ``record``'s notice in its sender's box, the member key proven on
        the send, and wakes it under the member's address now: a rename moves the
        wake with the member, never to whoever took the old name. A sender with no
        record any more (it expired) gets nothing. Never raises, cancellation aside:
        the task is written already, and a failure is one warning naming its type."""
        key = record.notice
        if key is None:
            return
        try:
            member = await self._members.get(record.tenant, key)
            if member is None:
                log.info("task %s: its sender is gone; no notice", record.task_id)
                return
            await self._inbox.send(
                box_name(record.tenant, key),
                body(record),
                max_len=BOX_MAX,
                ttl=self._settings.mail_ttl,
                max_age=self._settings.mail_ttl,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the task stands
            log.warning(
                "task %s: its notice wasn't mailed (%s)",
                record.task_id,
                type(exc).__name__,
            )
            return
        # The wake names the task; the message is no task's own message.
        await self._wakes.arrived(
            record.tenant,
            key,
            f"{member.namespace}/{member.name}",
            record.task_id,
            None,
        )
