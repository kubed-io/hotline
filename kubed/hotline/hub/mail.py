"""Mail: a message to a member, waiting in its box (MAIL-3 to MAIL-5).

``Mail`` owns kubed-mcp's ``Inbox`` and the ``expire:`` timer. A box is named by the
member's ``member_key`` (MAIL-6), which ``Members.box_for`` hands out. A mail task
runs no turn: it waits ``members.answer_timeout`` for an answer and fails when none
comes. Its message lives apart, ``members.message_ttl`` (else ``record_ttl``) in the
box, and the task's end never removes it.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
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
from .member_records import BOX_MAX, box_name, next_reader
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

# The most rows the inbox folder lists (MCP-19), oldest first.
INBOX_ROWS = 100

# A message id as ``Inbox.send`` makes it, ASCII digits only; anything else names no
# message.
MESSAGE_ID = re.compile(r"\d{1,20}-\d{1,20}", re.ASCII)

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


def _wire(message_id: str, body: Any) -> dict[str, Any]:
    """The wire message for a box entry: ``{id, from, task_id, context_id, text}``,
    and a notice's ``state`` and ``pending_inputs`` (MAIL-22) when it has them."""
    body = body if isinstance(body, dict) else {}
    wire = {
        "id": message_id,
        "from": body.get("from"),
        "task_id": body.get("task_id"),
        "context_id": body.get("context_id"),
        "text": body.get("text", ""),
    }
    for key in ("state", "pending_inputs"):
        if key in body:
            wire[key] = body[key]
    return wire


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

    async def key_of(self, tenant: str, address_: str) -> str | None:
        """The key of the box ``address_`` names now, or None: reads only, it mints
        none."""
        return await self._members.key_of(tenant, *address(address_))

    async def waiting(self, tenant: str, namespace: str, name: str) -> int:
        """The mail in the box at the address now: ``Inbox.size``, taken or not and
        not yet acknowledged (A2A-19). Reads only: an open name nobody holds gets no
        key here, and counts 0."""
        key = await self._members.key_of(tenant, namespace, name)
        return 0 if key is None else await self._inbox.size(box_name(tenant, key))

    async def unread(self, tenant: str, namespace: str, name: str) -> int:
        """The mail at the address that ``_next`` has not given yet (MCP-33): the
        box's size less what ``next_reader`` holds, so a hook's take still counts,
        as ``next``'s ``remaining`` counts it. A ``_next`` read now gives at most
        this many. Reads only: an address with no key counts 0."""
        key = await self._members.key_of(tenant, namespace, name)
        if key is None:
            return 0
        box = box_name(tenant, key)
        size = await self._inbox.size(box)
        held = await self._inbox.pending(box, next_reader(key))
        return max(size - len(held), 0)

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
        """Puts the mail task ``record`` in its box, living ``mail_ttl`` there
        (``arm`` came first, then the record) (MAIL-3, MAIL-5): the box expires
        ``mail_ttl`` after its latest message, and the message is never taken once
        it is that old, however busy the box. The message is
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
            max_len=BOX_MAX,
            ttl=self._settings.mail_ttl,
            max_age=self._settings.mail_ttl,
        )

    async def expire(self, tenant: str, task_id: str, box: str) -> None:
        """The ``expire:`` timer fired (MAIL-5): the task waited ``answer_timeout``
        for an answer. A task still ``submitted`` or ``working`` fails with ``no
        answer from <agent>``, by compare-and-set; a finished or a missing one is left
        as it is.

        The message is not this timer's: it lives ``mail_ttl`` in the box, taken
        or not, and nothing here acks or removes it.
        """

        def fail(old: TaskRecord) -> TaskRecord | None:
            if old.box != box or old.state not in (
                TaskState.SUBMITTED,
                TaskState.WORKING,
            ):
                return None
            # ``TaskRecords.update`` takes it off its open list once this write wins.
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
        return _wire(message_id, body)

    async def ack(
        self, tenant: str, key: str, token: str | None, ids: list[str]
    ) -> int:
        """Removes the messages ``ids`` from the member's own box; how many went.

        Raises:
            MemberNotFound, MemberForbidden: the key or the token.
            InvalidRequest: an id isn't one a take returns.
        """
        await self._active(tenant, key, token)
        return await self._ack(tenant, key, ids)

    async def withdraw(self, record: TaskRecord) -> int:
        """Removes the mail task ``record``'s message from its box, taken or not
        (MAIL-35); how many went. Nothing else in the box is touched."""
        assert record.box is not None  # a caller withdraws mail tasks only
        found = await self._inbox.peek(box_name(record.tenant, record.box), BOX_MAX)
        ids = [
            message_id
            for message_id, body in found
            if isinstance(body, dict) and body.get("task_id") == record.task_id
        ]
        if not ids:
            return 0
        return await self._ack(record.tenant, record.box, ids)

    async def _ack(self, tenant: str, key: str, ids: list[str]) -> int:
        """``ack`` for a key already proved: removes ``ids`` and clears an emptied
        box's wake."""
        try:
            removed = await self._inbox.ack(box_name(tenant, key), ids)
        except (ValueError, TypeError):
            raise InvalidRequest(BAD_IDS) from None
        await self._wakes.emptied(tenant, key)
        return removed

    # -- the inbox as resources (MCP-19, MCP-32, MCP-34) ------------------------
    #
    # The key of ``peek``, ``message`` and ``next`` is one the caller proved
    # (``prove``, or a key ``HotlineVisibility`` bound): they check no token.

    async def prove(self, tenant: str, key: str, token: str) -> None:
        """Proves the member ``key`` and ``token`` name, as a take does: a member that
        has left is refused.

        Raises:
            MemberNotFound, MemberForbidden: the key or the token, or the member has
                left.
        """
        await self._active(tenant, key, token)

    async def redeem(self, tenant: str, grant: str) -> tuple[str, str]:
        """Spends the read address's ``grant`` (MCP-36) and mints the next one: the
        member's key, whose box the read is, and the next grant, before ``next``
        takes anything. A failure after the take spends the grant all the same.

        Raises:
            MemberNotFound: ``Members.redeem``'s plain miss.
        """
        record = await self._members.redeem(tenant, grant)
        following = await self._members.grant(
            tenant, record.member_key, record.token_hash
        )
        return record.member_key, following

    async def peek(
        self, tenant: str, key: str, *, count: int = INBOX_ROWS
    ) -> list[dict[str, Any]]:
        """Up to ``count`` messages of the member's box, oldest first, each ``{id,
        from, task_id, context_id, text}``, taken or not. Nothing is taken, acked or
        started, and a box nobody sent to is not made."""
        given = await self._inbox.peek(box_name(tenant, key), count)
        return [_wire(*m) for m in given]

    async def message(
        self, tenant: str, key: str, message_id: str
    ) -> dict[str, Any] | None:
        """The message ``message_id`` of the member's own box, or None. An id that
        isn't a message id is None before the store is asked. Nothing is taken."""
        if not MESSAGE_ID.fullmatch(message_id):
            return None
        for found in await self._inbox.peek(box_name(tenant, key), BOX_MAX):
            if found[0] == message_id:
                return _wire(*found)
        return None

    async def next(self, tenant: str, key: str) -> tuple[dict[str, Any] | None, int]:
        """The ``a2a://inbox/_next`` cursor (MCP-32): acks what the last ``_next``
        gave (its own reader, ``next_reader``, never a hook's take), then gives the
        next message, an idle one first, and starts its task as a take does. Returns
        the message, or None, and how many the box holds besides it.

        Nothing after the take fails the read: a read that failed would leave the
        message under ``next_reader`` for the retry to acknowledge, unseen. So the
        size is read before the take, and a task that doesn't start is logged by
        type and the message delivered all the same, as a take delivers it."""
        box = box_name(tenant, key)
        reader = next_reader(key)
        held = await self._inbox.pending(box, reader)
        if held:
            await self._ack(tenant, key, held)
        size = await self._inbox.size(box)
        given = await self._inbox.retake(box, reader=reader, idle=RETAKE_IDLE, count=1)
        if not given:
            given = await self._inbox.take(box, reader=reader, count=1, wait=0)
        if not given:
            return None, size
        try:
            message = await self._start(tenant, key, *given[0])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the message is delivered anyway
            log.warning(
                "an a2a://inbox/_next read didn't start its task (%s)",
                type(exc).__name__,
            )
            message = _wire(*given[0])
        return message, max(size - 1, 0)
