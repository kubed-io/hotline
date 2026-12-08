"""Mail: a message to a member, waiting in its box (MAIL-3 to MAIL-5).

``Mail`` owns kubed-mcp's ``Inbox`` and the ``expire:`` timer. A box is named by the
member's ``member_key`` (MAIL-6), which ``Members.box_for`` hands out. A mail task
runs no turn: it waits ``members.answer_timeout`` for an answer and fails when none
comes. Its message lives apart, ``members.message_ttl`` in the box, and the task's
end never removes it.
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

from ..config import HubSettings, MembersSettings, address, display
from ..domain import (
    InvalidRequest,
    NoScheduler,
    TaskRecord,
    TaskState,
    TextPart,
    tenant_key,
)
from .member_records import box_name
from .members import Members
from .records import TaskRecords, is_key_safe
from .turns import resolved
from .wakes import Wakes

log = logging.getLogger(__name__)

# Seconds a taken message waits for its ack before a later take hands it over again
# (MBR-4): a hook that died before acking gets its mail back.
RETAKE_IDLE = 30

# The most one take or one ack carries.
MAX_COUNT = 1000

BAD_COUNT = f"count must be a whole number, from 1 to {MAX_COUNT}"
BAD_WAIT = "wait must be a number of seconds, 0 or more"
BAD_IDS = "ids must be message ids a take returned"


def _is_count(value: Any) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 1 <= value <= MAX_COUNT
    )


def _is_wait(value: Any) -> bool:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:  # an int too big for a float
        return False


def expire_key(tenant: str, task_id: str) -> str:
    """The Docket key of a task's ``expire:`` timer, under its tenant (MAIL-16)."""
    return tenant_key(tenant, f"expire:{task_id}")


def no_answer(agent: str) -> str:
    """The reason of a mail task nobody answered (MAIL-5): ``agent`` is the record's."""
    return f"no answer from {display(*address(agent))}"


class MailTimers:
    """The mail's Docket timers. ``docket`` is lazy: Docket resolves only while the
    server serves (as ``Turns``'s does)."""

    def __init__(self, docket: Callable[[], Awaitable[Docket]]) -> None:
        self._docket = docket

    async def schedule(
        self, tenant: str, task_id: str, box: str, when: datetime
    ) -> None:
        """Queues ``work.expire_mail`` for ``when`` under the tenant's
        ``expire:<task_id>``. A timer under the key already is kept."""
        from . import work

        await (await resolved(self._docket)).add(
            work.expire_mail, when=when, key=expire_key(tenant, task_id)
        )(tenant, task_id, box)

    async def cancel(self, tenant: str, task_id: str) -> None:
        """Cancels the timer, best effort: one already fired finds nothing to do.
        Outside a serving app (``hotline member`` on the store) there is no Docket
        and so no timer: nothing is cancelled, and nothing is said."""
        try:
            docket = await resolved(self._docket)
        except NoScheduler:
            log.debug("task %s: no Docket here, so no expiry to cancel", task_id)
            return
        await docket.cancel(expire_key(tenant, task_id))


class Mail:
    def __init__(
        self,
        inbox: Inbox,
        records: TaskRecords,
        members: Members,
        settings: MembersSettings,
        hub: HubSettings,
        timers: MailTimers,
        wakes: Wakes,
    ) -> None:
        self._inbox = inbox
        self._records = records
        self._members = members
        self._settings = settings
        self._hub = hub
        self._timers = timers
        self._wakes = wakes

    async def box_for(self, tenant: str, namespace: str, name: str) -> str | None:
        """The box that takes mail for the address in ``tenant``, or None (MAIL-4)."""
        return await self._members.box_for(tenant, namespace, name)

    async def waiting(self, tenant: str, namespace: str, name: str) -> int:
        """The mail in the box at the address now: ``Inbox.size``, taken or not and
        not yet acknowledged (A2A-19). Reads only: an open name nobody holds gets no
        key here, and counts 0."""
        key = await self._members.key_of(tenant, namespace, name)
        return 0 if key is None else await self._inbox.size(box_name(tenant, key))

    def _due(self) -> datetime:
        return datetime.now(UTC) + timedelta(seconds=self._settings.answer_timeout)

    async def arm(self, tenant: str, task_id: str, box: str) -> None:
        """Schedules ``expire:<task_id>`` at ``answer_timeout``, before the task
        exists, so a crash at any later point is ended by it (MAIL-5): it fails a task
        still unanswered and touches no message."""
        await self._timers.schedule(tenant, task_id, box, self._due())

    async def disarm(self, tenant: str, task_id: str) -> None:
        """Cancels ``arm``'s timer when no task was made, best effort."""
        try:
            await self._timers.cancel(tenant, task_id)
        except Exception as exc:  # noqa: BLE001 - the caller's error is raised
            log.warning(
                "task %s: an unused expiry wasn't cancelled (%s)",
                task_id,
                type(exc).__name__,
            )

    async def post(self, record: TaskRecord) -> None:
        """Puts the mail task ``record`` in its box, living ``message_ttl`` there
        (``arm`` came first, then the record) (MAIL-3). The message is
        ``{task_id, context_id, from, text}``.

        Raises whatever the box or the queue raised. A send that fails leaves no
        message, and its timer is left armed: the caller fails the task at once
        (``NOT_POSTED``), and the timer finds it ended.
        """
        assert record.box is not None  # a caller posts mail tasks only
        text = "\n".join(
            part.text
            for message in record.messages
            if message.role == "user"
            for part in message.parts
            if isinstance(part, TextPart)
        )
        await self._inbox.send(
            box_name(record.tenant, record.box),
            {
                "task_id": record.task_id,
                "context_id": record.context_id,
                "from": display(*address(record.caller)),
                "text": text,
            },
            ttl=self._settings.message_ttl,
        )

    async def expire(self, tenant: str, task_id: str, box: str) -> None:
        """The ``expire:`` timer fired (MAIL-5): the task waited ``answer_timeout``
        for an answer. A task still ``submitted`` or ``working`` fails with ``no
        answer from <agent>``, by compare-and-set; a finished or a missing one is left
        as it is.

        The message is not this timer's: it lives ``message_ttl`` in the box, taken
        or not, and nothing here acks or removes it.
        """

        def fail(old: TaskRecord) -> TaskRecord | None:
            if old.box != box or old.state not in (
                TaskState.SUBMITTED,
                TaskState.WORKING,
            ):
                return None
            # ``TaskRecords.update`` clears the pair key once this write wins.
            return old.model_copy(
                update={
                    "state": TaskState.FAILED,
                    "status_message": no_answer(old.agent),
                    "pending_inputs": [],
                }
            )

        await self._records.update(tenant, task_id, fail)

    # -- the member's side (MAIL-3, MBR-4, MBR-5) ----------------------------

    async def take(
        self,
        tenant: str,
        key: str,
        token: str | None,
        *,
        count: int = 10,
        wait: float = 0,
    ) -> list[dict[str, Any]]:
        """Up to ``count`` messages for the member, each ``{id, from, task_id,
        context_id, text}``, waiting up to ``wait`` seconds (capped at
        ``hub.max_wait``) when there is none.

        Mail a taker held for ``RETAKE_IDLE`` seconds without acknowledging comes
        first (MBR-4). Every message is delivered, whatever became of its task; one
        whose task is ``submitted`` starts it (``working``). Taking isn't answering,
        so the ``expire:`` timer runs on. The member's record is read first, so a key
        whose record is gone takes nothing and recreates no box.

        Raises:
            MemberNotFound, MemberForbidden: the key or the token, or the member
                has left.
            InvalidRequest: ``count`` isn't from 1 to ``MAX_COUNT``, or ``wait``
                isn't a number of seconds.
        """
        if not _is_count(count):
            raise InvalidRequest(BAD_COUNT)
        if not _is_wait(wait):
            raise InvalidRequest(BAD_WAIT)
        await self._active(tenant, key, token)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(wait, self._hub.max_wait)
        # Retake before take, so a dead hook's mail isn't left behind a queue.
        box = box_name(tenant, key)
        given = await self._inbox.retake(box, reader=key, idle=RETAKE_IDLE, count=count)
        if len(given) < count:
            owed = 0 if given else max(deadline - loop.time(), 0)
            given += await self._inbox.take(
                box, reader=key, count=count - len(given), wait=owed
            )
        return [await self._start(tenant, key, *m) for m in given]

    async def _active(self, tenant: str, key: str, token: str | None) -> None:
        """``Members.authorise``, and a member that has left is refused as
        ``heartbeat`` refuses it: the mail waits for a later join."""
        await self._members.identify(tenant, key, token)

    async def _start(
        self, tenant: str, key: str, message_id: str, body: Any
    ) -> dict[str, Any]:
        """The wire message for ``body``. Its task moves from ``submitted`` to
        ``working``; one in any other state, or gone, is left as it is, and the
        message is delivered all the same."""
        task_id = body.get("task_id") if isinstance(body, dict) else None

        def start(old: TaskRecord) -> TaskRecord | None:
            if old.box != key or old.state != TaskState.SUBMITTED:
                return None
            return old.model_copy(update={"state": TaskState.WORKING})

        if isinstance(task_id, str) and is_key_safe(task_id):
            await self._records.update(tenant, task_id, start)
        body = body if isinstance(body, dict) else {}
        return {
            "id": message_id,
            "from": body.get("from"),
            "task_id": task_id,
            "context_id": body.get("context_id"),
            "text": body.get("text", ""),
        }

    async def ack(
        self, tenant: str, key: str, token: str | None, ids: list[str]
    ) -> int:
        """Removes the messages ``ids`` from the member's own box; how many went.

        Raises:
            MemberNotFound, MemberForbidden: the key or the token.
            InvalidRequest: an id isn't one a take returns.
        """
        await self._active(tenant, key, token)
        try:
            removed = await self._inbox.ack(box_name(tenant, key), ids)
        except (ValueError, TypeError):
            raise InvalidRequest(BAD_IDS) from None
        await self._wakes.emptied(tenant, key)
        return removed
