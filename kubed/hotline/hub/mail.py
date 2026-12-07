"""Mail: a message to a member, waiting in its box (MAIL-3 to MAIL-5).

``Mail`` owns kubed-mcp's ``Inbox`` and the ``expire:`` timer. A box is named by the
member's ``member_key`` (MAIL-6), which ``Members.box_for`` hands out. A mail task
runs no turn: it is ``submitted`` while its message waits, and a failed or an
undelivered post ends it here.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from kubed.mcp.queue import Inbox
from kubed.mcp.tasks import Docket

from ..config import MembersSettings, address, display
from ..domain import TaskRecord, TaskState, TextPart
from .members import Members
from .records import TaskRecords

log = logging.getLogger(__name__)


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
        timers: MailTimers,
    ) -> None:
        self._inbox = inbox
        self._records = records
        self._members = members
        self._settings = settings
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
