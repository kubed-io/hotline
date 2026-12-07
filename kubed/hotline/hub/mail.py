"""Mail: a message to a member, waiting in its box (MAIL-3 to MAIL-5).

``Mail`` owns kubed-mcp's ``Inbox`` and the ``expire:`` timer. A box is named by the
member's ``member_key`` (MAIL-6), which ``Members.box_for`` hands out. A mail task
runs no turn: it is ``submitted`` while its message waits, and a failed or an
undelivered post ends it here.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from kubed.mcp.queue import Inbox
from kubed.mcp.tasks import Docket

from ..backends.base import TurnResult
from ..config import HubSettings, MembersSettings, address, display
from ..domain import (
    TERMINAL_STATES,
    InvalidRequest,
    TaskNotFound,
    TaskRecord,
    TaskState,
    TaskTerminal,
    TextPart,
    agent_message,
)
from .members import Members
from .records import TaskRecords, finished, is_key_safe

log = logging.getLogger(__name__)

# Seconds a taken message waits for its ack before a later take hands it over again
# (MBR-4): a hook that died before acking gets its mail back.
RETAKE_IDLE = 30

BAD_COUNT = "count must be a whole number, at least 1"
BAD_WAIT = "wait must be a number of seconds, 0 or more"
BAD_IDS = "ids must be message ids a take returned"
BLANK_REPLY = "a reply needs text"
NO_SUCH_TASK = "no such task"
ENDED = "the task has ended"


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_wait(value: Any) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def expire_key(task_id: str) -> str:
    """The Docket key of a task's ``expire:`` timer (MAIL-16)."""
    return f"expire:{task_id}"


def never_picked_up(agent: str) -> str:
    """The reason of a mail task nobody took (MAIL-5): ``agent`` is the record's."""
    return f"never picked up: {display(*address(agent))}"


class MailTimers:
    """The mail's Docket timers. ``docket`` is lazy: Docket resolves only while the
    server serves (as ``Turns``'s does)."""

    def __init__(self, docket: Callable[[], Awaitable[Docket]]) -> None:
        self._docket = docket

    async def schedule(
        self, task_id: str, box: str, message_id: str | None, when: datetime
    ) -> None:
        """Queues ``work.expire_mail`` for ``when`` under ``expire:<task_id>``. A
        timer under the key already is kept."""
        from . import work

        await (await self._docket()).add(
            work.expire_mail, when=when, key=expire_key(task_id)
        )(task_id, box, message_id)

    async def replace(
        self, task_id: str, box: str, message_id: str | None, when: datetime
    ) -> None:
        """Puts the timer under ``expire:<task_id>`` in place of the one there."""
        from . import work

        await (await self._docket()).replace(
            work.expire_mail, when, expire_key(task_id)
        )(task_id, box, message_id)

    async def cancel(self, task_id: str) -> None:
        """Cancels the timer, best effort: one already fired finds nothing to do."""
        await (await self._docket()).cancel(expire_key(task_id))


class Mail:
    def __init__(
        self,
        inbox: Inbox,
        records: TaskRecords,
        members: Members,
        settings: MembersSettings,
        hub: HubSettings,
        timers: MailTimers,
    ) -> None:
        self._inbox = inbox
        self._records = records
        self._members = members
        self._settings = settings
        self._hub = hub
        self._timers = timers

    async def box_for(self, namespace: str, name: str) -> str | None:
        """The box that takes mail for the address, or None (MAIL-4)."""
        return await self._members.box_for(namespace, name)

    def _due(self) -> datetime:
        return datetime.now(UTC) + timedelta(seconds=self._settings.undelivered_ttl)

    async def arm(self, task_id: str, box: str) -> None:
        """Schedules ``expire:<task_id>`` before the task exists, with no message id
        yet, so a crash at any later point is ended by it (MAIL-5): it fails a task
        still ``submitted`` and acks nothing."""
        await self._timers.schedule(task_id, box, None, self._due())

    async def disarm(self, task_id: str) -> None:
        """Cancels ``arm``'s timer when no task was made, best effort."""
        try:
            await self._timers.cancel(task_id)
        except Exception as exc:  # noqa: BLE001 - the caller's error is raised
            log.warning(
                "task %s: an unused expiry wasn't cancelled (%s)",
                task_id,
                type(exc).__name__,
            )

    async def post(self, record: TaskRecord) -> None:
        """Puts the mail task ``record`` in its box (``arm`` came first) and
        replaces its timer with one that carries the message's id (MAIL-3, MAIL-5).
        The message is ``{task_id, context_id, from, text}``.

        Raises whatever the box or the queue raised. A send that fails leaves no
        message, and its timer is cancelled. A replace that fails leaves the message
        and the id-less timer: that timer fails the task, and a take skips the
        message once the task is terminal.
        """
        assert record.box is not None  # a caller posts mail tasks only
        text = "\n".join(
            part.text
            for message in record.messages
            if message.role == "user"
            for part in message.parts
            if isinstance(part, TextPart)
        )
        try:
            message_id = await self._inbox.send(
                record.box,
                {
                    "task_id": record.task_id,
                    "context_id": record.context_id,
                    "from": record.caller,
                    "text": text,
                },
            )
        except Exception:
            await self.disarm(record.task_id)
            raise
        await self._timers.replace(record.task_id, record.box, message_id, self._due())

    async def expire(self, task_id: str, box: str, message_id: str | None) -> None:
        """The ``expire:`` timer fired (MAIL-5). The message, when the timer knows
        it, leaves the box. A task still ``submitted`` fails with ``never picked
        up``; a taken, a finished or a missing one is left as it is."""
        if message_id is not None:
            await self._inbox.ack(box, [message_id])

        def fail(old: TaskRecord) -> TaskRecord | None:
            if old.state != TaskState.SUBMITTED or old.box != box:
                return None
            return old.model_copy(
                update={
                    "state": TaskState.FAILED,
                    "status_message": never_picked_up(old.agent),
                    "pending_inputs": [],
                }
            )

        await self._records.update(task_id, fail)

    # -- the member's side (MAIL-3, MBR-4, MBR-5) ----------------------------

    async def take(
        self, key: str, token: str | None, *, count: int = 10, wait: float = 0
    ) -> list[dict[str, Any]]:
        """Up to ``count`` messages for the member, each ``{id, from, task_id,
        context_id, text}``, waiting up to ``wait`` seconds (capped at
        ``hub.max_wait``) when there is none.

        Mail a taker held for ``RETAKE_IDLE`` seconds without acknowledging comes
        first (MBR-4). Each message starts its task (``submitted`` to ``working``,
        its ``expire:`` timer cancelled); a message whose task is gone or ended is
        acknowledged and skipped. The member's record is read first, so a key whose
        record is gone takes nothing and recreates no box.

        Raises:
            MemberNotFound, MemberForbidden: the key or the token.
            InvalidRequest: ``count`` is below 1.
        """
        if not _is_count(count):
            raise InvalidRequest(BAD_COUNT)
        if not _is_wait(wait):
            raise InvalidRequest(BAD_WAIT)
        await self._members.authorise(key, token)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(wait, self._hub.max_wait)
        while True:
            # Retake before take, so a dead hook's mail isn't left behind a queue.
            given = await self._inbox.retake(
                key, reader=key, idle=RETAKE_IDLE, count=count
            )
            if len(given) < count:
                owed = 0 if given else max(deadline - loop.time(), 0)
                given += await self._inbox.take(
                    key, reader=key, count=count - len(given), wait=owed
                )
            taken = [one for one in [await self._start(key, *m) for m in given] if one]
            if taken or not given:
                return taken
            # Every message was skipped: look again, within the one deadline.

    async def _start(
        self, key: str, message_id: str, body: Any
    ) -> dict[str, Any] | None:
        """The wire message for ``body`` once its task is working, or None after
        acknowledging a message that has none to start."""
        task_id = body.get("task_id") if isinstance(body, dict) else None
        record = None

        def start(old: TaskRecord) -> TaskRecord | None:
            if old.box != key or old.state != TaskState.SUBMITTED:
                return None
            return old.model_copy(update={"state": TaskState.WORKING})

        if isinstance(task_id, str) and is_key_safe(task_id):
            record = await self._records.update(task_id, start)
        if record is None or record.box != key or record.state in TERMINAL_STATES:
            await self._inbox.ack(key, [message_id])
            return None
        # Every message, not only a start: the cancel is idempotent, and a retake
        # retries one that failed, so the expiry never acks a taken message.
        await self._cancel_expiry(task_id)
        return {
            "id": message_id,
            "from": body.get("from"),
            "task_id": task_id,
            "context_id": body.get("context_id"),
            "text": body.get("text", ""),
        }

    async def _cancel_expiry(self, task_id: str) -> None:
        try:
            await self._timers.cancel(task_id)
        except Exception as exc:  # noqa: BLE001 - a timer left finds the task working
            log.warning(
                "task %s: its expiry wasn't cancelled (%s)", task_id, type(exc).__name__
            )

    async def ack(self, key: str, token: str | None, ids: list[str]) -> int:
        """Removes the messages ``ids`` from the member's own box; how many went.

        Raises:
            MemberNotFound, MemberForbidden: the key or the token.
            InvalidRequest: an id isn't one a take returns.
        """
        await self._members.authorise(key, token)
        try:
            return await self._inbox.ack(key, ids)
        except (ValueError, TypeError):
            raise InvalidRequest(BAD_IDS) from None

    async def reply(self, key: str, token: str | None, task_id: str, text: str) -> None:
        """Completes the member's task ``task_id`` with ``text`` (MBR-5), taken or
        not, and cancels its ``expire:`` timer. The write is a compare-and-set, so a
        racing expiry or reply loses cleanly.

        Raises:
            MemberNotFound, MemberForbidden: the key or the token.
            TaskNotFound: no such task, or another box's.
            TaskTerminal: the task has ended.
            InvalidRequest: ``text`` is blank.
        """
        await self._members.authorise(key, token)
        if not text.strip():
            raise InvalidRequest(BLANK_REPLY)
        if not is_key_safe(task_id):
            raise TaskNotFound(NO_SUCH_TASK)
        outcome = "gone"
        result = TurnResult(state=TaskState.COMPLETED, message=agent_message(text))

        def complete(old: TaskRecord) -> TaskRecord | None:
            nonlocal outcome
            if old.box != key:
                outcome = "gone"
                return None
            if old.state in TERMINAL_STATES:
                outcome = "ended"
                return None
            outcome = "done"
            return finished(old, result, None)

        await self._records.update(task_id, complete)
        if outcome == "gone":
            raise TaskNotFound(NO_SUCH_TASK)
        if outcome == "ended":
            raise TaskTerminal(ENDED)
        await self._cancel_expiry(task_id)
