"""Tasks, contexts and inboxes in kubed-mcp's ``Store``, and waiting on its ``Bus``
(STA-1 to STA-5). The only module that knows a key or a TTL.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import re
import unicodedata
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from time import monotonic
from typing import Any, NamedTuple

from kubed.mcp.bus import Bus
from kubed.mcp.store import Store
from pydantic import BaseModel

from ..backends.base import SLUG, TurnResult
from ..backends.live import LiveAgent
from ..backends.registry import BackendRegistry
from ..config import PARK_MARGIN, RESULT_KEPT, HubSettings, MailSettings, canonical
from ..domain import (
    INTERRUPTED_STATES,
    NO_NAMES,
    TERMINAL_STATES,
    ContextRecord,
    InboxRecord,
    InvalidRequest,
    ListenGrant,
    NotificationSeries,
    TaskPage,
    TaskQuery,
    TaskRecord,
    TaskState,
    WatchStopped,
    new_id,
    tenant_key,
    topic,
    utc_now,
)
from ..domain.identity import plain
from . import cleanup
from .jobs import Jobs
from .turns import Turns

log = logging.getLogger(__name__)

# The refusal of a page token, in Words' placeholders.
NOT_OUR_TOKEN = "{page_token} is not one this server issued"

# How many entries an index keeps (STA-1).
CALLER_INDEX_MAX = 500
CONTEXT_INDEX_MAX = 100

# Seconds the open lists and a notification series outlive the wait of the mail they
# list, so a crash can't leave them for good while the timer, which ends the task and
# drops it, has room to fire.
OPEN_MARGIN = 60
OPEN_MAX = 100  # most ids on an open list or a series; the oldest are dropped (STA-1)
INBOX_INDEX_MAX = 1000  # most addresses a tenant's inbox index keeps, newest first
INBOX_MAIL_MAX = 1000  # most ids an inbox's open mail list keeps, the oldest dropped
# Seconds a delivered event's note lives, so its repeat is ignored (BCK-35, STA-1).
DELIVERY_TTL = 24 * 60 * 60
# Seconds a listen grant lives untaken (MCP-43, STA-1).
GRANT_FOR = 60


# A waiter returns on these whatever the version: the task needs nothing more from
# the backend until the caller acts.
SETTLED = TERMINAL_STATES | INTERRUPTED_STATES


def finished(old: TaskRecord, result: TurnResult, status: str | None) -> TaskRecord:
    """``old`` with ``result`` applied, as a backend's completion writes it: the state,
    its artifacts and message, the inputs it waits on, ``status`` (the result's own
    text, redacted by the caller), and the backend's state less the hub's ``sent_turn``
    mark. The runner's claim is cleared."""
    update: dict[str, Any] = {
        "state": result.state,
        "artifacts": [*old.artifacts, *result.artifacts],
        "pending_inputs": list(result.pending_inputs),
        "status_message": status,
        "backend_state": {
            k: v for k, v in result.backend_state.items() if k != "sent_turn"
        },
        "runner_key": None,
        "job": None,
    }
    if result.message is not None:
        update["messages"] = [*old.messages, result.message]
    return old.model_copy(update=update)


def pending_at(old: TaskRecord, result: TurnResult, status: str) -> TaskRecord:
    """``old`` with the pending ``result`` applied (BCK-32): still ``working`` at its
    turn, waiting on ``result.job`` with no runner, ``status`` its status, and the
    backend's state less the hub's ``sent_turn`` mark. Its messages, artifacts and
    pending inputs stay as they are until the job's result."""
    return old.model_copy(
        update={
            "state": TaskState.WORKING,
            "job": result.job,
            "runner_key": None,
            "status_message": status,
            "backend_state": {
                k: v for k, v in result.backend_state.items() if k != "sent_turn"
            },
        }
    )


def told_of(state: TaskState, turn: int) -> str:
    """A task's ``told`` (DOM-8): ``<state>:<turn>``, such as ``completed:2``."""
    return f"{state}:{turn}"


def told_turn(told: str) -> int:
    """The turn ``told`` names (DOM-8): ``2`` for ``completed:2``."""
    return int(told.rpartition(":")[2])


def covers(told: str, turn: int) -> bool:
    """Whether ``told`` names ``turn`` (DOM-8): its own turn, and a ``submitted``
    one's the turn after, which it waits to run (a configured agent's task is made
    at turn 0, and its claim moves it to turn 1)."""
    at = told_turn(told)
    return turn == at or (told.startswith(f"{TaskState.SUBMITTED}:") and turn == at + 1)


def own_end(record: TaskRecord) -> TaskRecord:
    """``record``, an end its sender made, told as itself, so it is never mailed
    (MAIL-34): a cancel, or a call cut before its turn ran. The hub's ends of its
    sender's own hand it their record, in the write that makes it."""
    return record.model_copy(update={"told": told_of(record.state, record.turn)})


def is_key_safe(part: str) -> bool:
    """Whether a client's task or context id can be part of a key: not empty, and
    with no whitespace or control character, which kubed-mcp's store refuses in a
    key. An id that isn't names nothing stored: the hub answers it as missing
    before the store is asked."""
    return bool(part) and not any(
        c.isspace() or unicodedata.category(c) == "Cc" for c in part
    )


def task_key(tenant: str, task_id: str) -> str:
    return tenant_key(tenant, f"task:{task_id}")


def context_key(tenant: str, caller: str, agent: str, context_id: str) -> str:
    return tenant_key(tenant, f"ctx:{caller}:{agent}:{context_id}")


def open_key(tenant: str, caller: str, agent: str) -> str:
    """The key of the list of open mail tasks ``caller`` sent ``agent``, both
    addresses (STA-1)."""
    return tenant_key(tenant, f"open:{canonical(caller)}:{canonical(agent)}")


def series_key(tenant: str, inbox: str) -> str:
    """The key of the notification series of ``inbox``, an address (STA-1)."""
    return tenant_key(tenant, f"notify:{canonical(inbox)}")


def repeat_key(tenant: str, inbox: str, notification_id: str, n: int) -> str:
    """The Docket key of the series ``notification_id``'s repeat ``n`` (STA-1)."""
    return tenant_key(tenant, f"notify:{canonical(inbox)}:{notification_id}:{n}")


def queue_key(tenant: str, caller: str, agent: str, context_id: str) -> str:
    """The key of a conversation's queue, ``[[task_id, turn], …]`` oldest first
    (STA-1, STA-17)."""
    return tenant_key(
        tenant, f"queue:{canonical(caller)}:{canonical(agent)}:{context_id}"
    )


def inbox_record_key(tenant: str, inbox: str) -> str:
    """The key of the inbox record of ``inbox``, an address (STA-1)."""
    return tenant_key(tenant, f"inbox:{inbox}")


def inbox_index_key(tenant: str) -> str:
    """The key of the tenant's inbox index, its addresses newest first (STA-1)."""
    return tenant_key(tenant, "idx:inboxes")


def names_key(tenant: str, name: str) -> str:
    """The key of the identities of ``name``'s inboxes, newest first (STA-1)."""
    return tenant_key(tenant, f"names:{canonical(name)}")


def inbox_mail_key(tenant: str, inbox: str) -> str:
    """The key of the ids of ``inbox``'s open mail tasks, oldest first (STA-1)."""
    return tenant_key(tenant, f"mail:{inbox}")


def outcomes_key(tenant: str, inbox: str) -> str:
    """The key of the ids of the tasks whose outcome waits in ``inbox``, an address,
    oldest first (STA-1, MAIL-34)."""
    return tenant_key(tenant, f"outcomes:{canonical(inbox)}")


def live_key(tenant: str, inbox: str) -> str:
    """The key that is present while ``inbox`` is live; its value is its expiry
    (STA-1, MAIL-30)."""
    return tenant_key(tenant, f"live:{inbox}")


def listen_key(tenant: str, digest: str) -> str:
    """The key of a listen grant, by its SHA-256 ``digest`` (STA-1, MCP-43): never
    the grant itself."""
    return tenant_key(tenant, f"listen:{digest}")


def box_name(tenant: str, inbox: str) -> str:
    """The Inbox box of ``inbox``: the store adds its own ``inbox:`` prefix."""
    return tenant_key(tenant, inbox)


def landed_topic(tenant: str, inbox: str) -> str:
    """The bus topic a message that lands in ``inbox`` is published on."""
    return topic(tenant, f"landed:{inbox}")


def answer_key(tenant: str, message_id: str) -> str:
    """The key remembering which task an answering message completed."""
    return tenant_key(tenant, f"ans:{message_id}")


def mcp_task_key(tenant: str, mcp_task_id: str) -> str:
    """The park index of an MCP task parked at an input (MCP-15, STA-13): the
    Hotline task it waits on, and whose."""
    return tenant_key(tenant, f"mcp:{mcp_task_id}")


def mail_wait_key(tenant: str, mcp_task_id: str) -> str:
    """The key noting that an MCP task waits for mail (MCP-44)."""
    return tenant_key(tenant, f"mcp-mail:{mcp_task_id}")


def backend_key(backend: str, rest: str) -> str:
    """``b:<backend>:<rest>``: a key of a backend's events, the one kind with no
    tenant segment (STA-1, TNT-4). An event names a backend and its job, never a
    tenant, so the value names the tenant instead. ``rest`` holds a backend's id, so
    one no key can hold is refused here.

    Raises:
        ValueError: ``backend`` is no slug, or ``rest`` no key can hold.
    """
    if not re.fullmatch(SLUG, backend):
        raise ValueError("a backend's name is a slug")
    if not is_key_safe(rest):
        raise ValueError("no key can hold that id")
    return ":".join(("b", backend, rest))


LIVE_MAX = 500
"""The most agents one source's set holds (BCK-39)."""


def live_agents_key(source: str) -> str:
    """``l:<source>:agents``: the set of a live source's agents (STA-20). A source
    belongs to the config, not to a tenant, so the key has no tenant segment (STA-1).

    Raises:
        ValueError: ``source`` is no slug.
    """
    if not re.fullmatch(SLUG, source):
        raise ValueError("a source's name is a slug")
    return f"l:{source}:agents"


def live_read_key(source: str) -> str:
    """The Docket key ``l:<source>:read``: a catalog's next read (BCK-40). A catalog
    belongs to the config, as its set does, so the key has no tenant segment (STA-1).

    Raises:
        ValueError: ``source`` is no slug.
    """
    if not re.fullmatch(SLUG, source):
        raise ValueError("a source's name is a slug")
    return f"l:{source}:read"


def live_agents_topic(source: str) -> str:
    """The bus topic a write of a source's set notifies, kubed-mcp's own ``changed:``
    topic of its key (STA-20). Hotline publishes nothing on it."""
    return f"changed:{live_agents_key(source)}"


def response_key(backend: str, job: str) -> str:
    """The response index of ``backend``'s job ``job`` (STA-1)."""
    return backend_key(backend, f"resp:{job}")


def delivery_key(backend: str, webhook_id: str) -> str:
    """The note of ``backend``'s delivery ``webhook_id`` (STA-1): its SHA-256, so any
    id fits a key."""
    digest = hashlib.sha256(webhook_id.encode()).hexdigest()
    return backend_key(backend, "evt:" + digest)


def caller_index_key(tenant: str, caller: str) -> str:
    return tenant_key(tenant, f"idx:caller:{caller}")


def context_index_key(tenant: str, caller: str, agent: str, context_id: str) -> str:
    return tenant_key(tenant, f"idx:ctx:{caller}:{agent}:{context_id}")


def _token(record: TaskRecord) -> str:
    """The opaque page token that names ``record``'s place in the sort order."""
    raw = json.dumps([record.created_at, record.task_id])
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _after(token: str) -> tuple[str, str]:
    """The ``(created_at, task_id)`` a page token names."""
    try:
        key = json.loads(base64.b64decode(token, altchars=b"-_", validate=True))
    except (binascii.Error, ValueError, TypeError, RecursionError):
        key = None
    if (
        not isinstance(key, list)
        or len(key) != 2
        or not all(isinstance(part, str) for part in key)
    ):
        raise InvalidRequest.worded(NOT_OUR_TOKEN)
    return key[0], key[1]


def changed_topic(tenant: str, task_id: str) -> str:
    """The bus topic a task write notifies (BUS-5)."""
    return f"changed:{task_key(tenant, task_id)}"


def cancel_topic(tenant: str, task_id: str) -> str:
    """The bus topic that asks the replica running a task's turn to stop (STA-13)."""
    return topic(tenant, f"cancel:task:{task_id}")


def _woken(record: TaskRecord, after: int) -> bool:
    """A wait past ``after`` ends on ``record``: it changed since, or it settled."""
    return record.version > after or record.state in SETTLED


def _behind(entries: list[list[Any]], dead: set[str], task_id: str) -> bool:
    """Whether a live entry stands before ``task_id``'s in a queue; False when it
    has no entry, which makes it its head (STA-17)."""
    ids = [e[0] for e in entries]
    if task_id not in ids:
        return False
    return any(i not in dead for i in ids[: ids.index(task_id)])


def _ours(tenant: str, value: Any) -> TaskRecord | None:
    """The record ``value`` holds when it is ``tenant``'s, else None: a key built
    for one tenant never holds another's, so a mismatch is a key bug, and reads as
    missing. The warning names no value."""
    record = TaskRecord.model_validate(value)
    if record.tenant != tenant:
        log.warning("a task record's tenant differs from its key's; read as missing")
        return None
    return record


def _series_of(tenant: str, value: Any) -> NotificationSeries | None:
    """The series ``value`` holds when it is ``tenant``'s, else None, as ``_ours``."""
    if value is None:
        return None
    series = NotificationSeries.model_validate(value)
    if series.tenant != tenant:
        log.warning("a series' tenant differs from its key's; read as missing")
        return None
    return series


class TaskRecords:
    """Every write is a ``Store.update``, except that a forgotten context is deleted.
    Task writes notify, and only ``update`` raises ``version``: ``create`` keeps the
    version it is given (STA-2, STA-5). No method lists keys (STA-4)."""

    def __init__(
        self,
        store: Store,
        bus: Bus,
        settings: HubSettings,
        mail: MailSettings,
        turns: Turns,
        jobs: Jobs,
        backends: BackendRegistry,
    ) -> None:
        self._store = store
        self._bus = bus
        self._settings = settings
        self._mail = mail
        self._turns = turns
        self._jobs = jobs
        self._backends = backends
        # The open lists outlast both of a mail task's waits: no write marks its take.
        self._list_ttl = mail.open_for + OPEN_MARGIN
        # What a task is kept while its mail waits (MAIL-27), and any after its end.
        self._open_ttl = max(settings.task_ttl, mail.record_ttl)

    def _ttl(self, record: TaskRecord) -> int:
        """Seconds ``record`` is kept after a write: ``hub.task_ttl``, or as long as
        its mail waits while it is open, when that is longer."""
        if record.box is not None and record.state not in TERMINAL_STATES:
            return self._open_ttl
        return self._settings.task_ttl

    async def create(self, record: TaskRecord) -> TaskRecord:
        """Writes a new task, then prepends it to both indexes (STA-3). An id that
        exists is kept as it is, and its record is the one returned."""
        record = record.model_copy(update={"agent": canonical(record.agent)})
        seen: list[TaskRecord] = []

        tenant = record.tenant

        def write(existing: Any) -> Any:
            seen.clear()
            if existing is None:
                seen.append(record)
                return record.model_dump(mode="json")
            seen.append(TaskRecord.model_validate(existing))
            return Store.KEEP

        await self._store.update(
            task_key(tenant, record.task_id),
            write,
            create=True,
            ttl=self._ttl(record),
            notify=True,
        )
        # The record that is there, never the argument, names the indexes.
        stored = seen[0]
        await self._prepend(
            tenant,
            caller_index_key(tenant, stored.caller),
            [stored.task_id, stored.created_at],
            task_id=stored.task_id,
            cap=CALLER_INDEX_MAX,
            # Every write of the index, a turn's too, keeps the open mail listed.
            ttl=self._open_ttl,
        )
        await self._prepend(
            tenant,
            context_index_key(tenant, stored.caller, stored.agent, stored.context_id),
            stored.task_id,
            task_id=stored.task_id,
            cap=CONTEXT_INDEX_MAX,
            ttl=self._context_ttl(mail=stored.box is not None),
        )
        if stored.box is not None and stored.state not in TERMINAL_STATES:
            try:
                await self._add_open(stored)
            except Exception as exc:  # noqa: BLE001 - the task is stored; its list is a hint
                log.warning(
                    "task %s: it wasn't put on its open list (%s)",
                    stored.task_id,
                    type(exc).__name__,
                )
            try:
                await self._join_inbox(stored)
            except Exception as exc:  # noqa: BLE001 - the task is stored; its list is a hint
                log.warning(
                    "task %s: it wasn't put on its inbox's list (%s)",
                    stored.task_id,
                    type(exc).__name__,
                )
        # A redelivered create joins only when its first join failed (STA-17).
        if stored.queue and stored.state == TaskState.SUBMITTED and stored.turn == 0:
            try:
                await self._join_queue(stored)
            except Exception as exc:  # noqa: BLE001 - with no entry the task is its head
                log.warning(
                    "task %s: it wasn't put in its conversation's queue (%s)",
                    stored.task_id,
                    type(exc).__name__,
                )
        return stored

    async def _add_open(self, record: TaskRecord) -> None:
        """Appends ``record`` to its open list, once, without the ids whose task has
        ended or gone."""
        tenant = record.tenant
        key = open_key(tenant, record.caller, record.agent)
        current = await self._store.get(key) or []
        found = await self._store.get_many(task_key(tenant, i) for i in current)
        drop: set[str] = set()
        for i, value in zip(current, found, strict=True):
            old = None if value is None else _ours(tenant, value)
            if old is None or old.state in TERMINAL_STATES:
                drop.add(i)

        def write(ids: Any) -> list[str]:
            kept = [i for i in ids or [] if i not in drop and i != record.task_id]
            return [*kept, record.task_id][-OPEN_MAX:]

        await self._store.update(key, write, create=True, ttl=self._list_ttl)

    async def _drop_open(self, record: TaskRecord) -> None:
        """Takes ``record`` off its open list; an emptied list is deleted."""

        def write(ids: Any) -> Any:
            kept = [i for i in ids or [] if i != record.task_id]
            if len(kept) == len(ids or []):
                return Store.KEEP
            return kept or Store.DELETE

        await self._store.update(
            open_key(record.tenant, record.caller, record.agent),
            write,
            ttl=self._list_ttl,
        )

    async def _join_inbox(self, record: TaskRecord) -> None:
        """Appends ``record`` to its inbox's open mail list, once (STA-1); the oldest
        ids are dropped past ``INBOX_MAIL_MAX``."""

        def write(ids: Any) -> list[str]:
            kept = [i for i in ids or [] if i != record.task_id]
            return [*kept, record.task_id][-INBOX_MAIL_MAX:]

        assert record.box is not None  # only mail joins
        await self._store.update(
            inbox_mail_key(record.tenant, record.box),
            write,
            create=True,
            ttl=self._list_ttl,
        )

    async def _leave_inbox(self, record: TaskRecord) -> None:
        """Takes ``record`` off its inbox's open mail list; an emptied list is
        deleted."""

        def write(ids: Any) -> Any:
            kept = [i for i in ids or [] if i != record.task_id]
            if len(kept) == len(ids or []):
                return Store.KEEP
            return kept or Store.DELETE

        assert record.box is not None  # only mail leaves
        await self._store.update(
            inbox_mail_key(record.tenant, record.box),
            write,
            ttl=self._list_ttl,
        )

    async def inbox_mail(self, tenant: str, inbox: str) -> list[TaskRecord]:
        """The mail tasks of ``inbox``, an address, that are still submitted or
        working, oldest first."""
        inbox = canonical(inbox)
        ids = await self._store.get(inbox_mail_key(tenant, inbox)) or []
        found = await self._store.get_many(task_key(tenant, i) for i in ids)
        records = (None if value is None else _ours(tenant, value) for value in found)
        return [
            r
            for r in records
            if r is not None
            and r.box == inbox
            and r.state in (TaskState.SUBMITTED, TaskState.WORKING)
        ]

    async def _post_outcome(self, record: TaskRecord) -> None:
        """Lists the ended ``record`` in its sender's outcome list, once, without the
        ids whose task is gone, the oldest dropped past ``OPEN_MAX``, then publishes
        its landing, so a waiting ``next`` wakes (MAIL-34). Nothing for a caller with
        no inbox: a no name, a configured agent's or a claimed namespace's (MAIL-42). A
        failure is one warning by type, never raised: the end stands."""
        tenant, caller = record.tenant, canonical(record.caller)
        if plain(caller) in NO_NAMES or self._backends.has_no_inbox(plain(caller)):
            return
        try:
            key = outcomes_key(tenant, caller)
            current = await self._store.get(key) or []
            found = await self._store.get_many(task_key(tenant, i) for i in current)
            gone = {
                i
                for i, value in zip(current, found, strict=True)
                if value is None or _ours(tenant, value) is None
            }

            def write(ids: Any) -> list[str]:
                kept = [i for i in ids or [] if i not in gone and i != record.task_id]
                return [*kept, record.task_id][-OPEN_MAX:]

            await self._store.update(key, write, create=True, ttl=self._mail.inbox_kept)
            await self._bus.publish(landed_topic(tenant, caller), record.task_id)
        except Exception as exc:  # noqa: BLE001 - the end stands
            log.warning(
                "task %s: its outcome wasn't posted (%s)",
                record.task_id,
                type(exc).__name__,
            )

    async def outcomes(self, tenant: str, inbox: str) -> list[TaskRecord]:
        """The tasks whose outcome waits in ``inbox``, an address, that still exist,
        oldest first (MAIL-34)."""
        inbox = canonical(inbox)
        ids = await self._store.get(outcomes_key(tenant, inbox)) or []
        found = await self._store.get_many(task_key(tenant, i) for i in ids)
        records = (None if value is None else _ours(tenant, value) for value in found)
        return [r for r in records if r is not None and canonical(r.caller) == inbox]

    async def outcome_ids(self, tenant: str, inbox: str) -> list[str]:
        """The ids on ``inbox``'s outcome list, an address, oldest first, as stored:
        an id whose task is gone is still there until a write drops it (MAIL-34)."""
        ids = await self._store.get(outcomes_key(tenant, canonical(inbox))) or []
        return [i for i in ids if isinstance(i, str)]

    async def take_outcome(self, tenant: str, inbox: str) -> TaskRecord | None:
        """Takes the oldest outcome of ``inbox``, an address, whose task still exists
        off its list by compare-and-set, dropping the gone ids before it, and returns
        that task; None when none is left (MAIL-34). An emptied list is deleted. Of
        two takes at once, one gets the task and the other takes the next."""
        inbox = canonical(inbox)
        # A take that loses had its id taken by another, so a list of at most
        # ``OPEN_MAX`` ids is through in that many rounds.
        for _ in range(OPEN_MAX + 1):
            first, won = await self._take_oldest(tenant, inbox)
            if first is None or won:
                return first
        return None

    async def _take_oldest(
        self, tenant: str, inbox: str
    ) -> tuple[TaskRecord | None, bool]:
        """One round of ``take_outcome``: the oldest listed task that still exists,
        and whether this round took its id off the list. The gone ids before it are
        dropped in the same write."""
        key = outcomes_key(tenant, inbox)
        ids = await self._store.get(key) or []
        found = await self._store.get_many(task_key(tenant, i) for i in ids)
        gone: set[str] = set()
        first: TaskRecord | None = None
        for i, value in zip(ids, found, strict=True):
            record = None if value is None else _ours(tenant, value)
            if record is not None and canonical(record.caller) == inbox:
                first = record
                break
            gone.add(i)
        taken = None if first is None else first.task_id
        won: list[bool] = []

        def write(stored: Any) -> Any:
            won.clear()
            stored = stored or []
            if taken is not None and taken not in stored:
                return Store.KEEP  # another take had it: this round lost
            won.append(True)
            kept = [i for i in stored if i not in gone and i != taken]
            if len(kept) == len(stored):
                return Store.KEEP
            return kept or Store.DELETE

        # ``create``, so ``write`` runs on every attempt, a key gone since the read
        # included, and ``won`` is the last attempt's.
        await self._store.update(key, write, create=True, ttl=self._mail.inbox_kept)
        return first, bool(won)

    async def _entries(self, tenant: str, key: str) -> tuple[list[list[Any]], set[str]]:
        """The queue at ``key`` as stored, and the ids in it whose task has ended or
        gone, which a reader skips and a write drops (STA-17)."""
        entries = [
            e
            for e in await self._store.get(key) or []
            if isinstance(e, list) and len(e) == 2
        ]
        found = await self._store.get_many(task_key(tenant, e[0]) for e in entries)
        dead: set[str] = set()
        for entry, value in zip(entries, found, strict=True):
            record = None if value is None else _ours(tenant, value)
            if record is None or record.state in TERMINAL_STATES:
                dead.add(entry[0])
        return entries, dead

    async def _join_queue(self, record: TaskRecord) -> None:
        """Appends ``[task_id, 1]`` to the task's conversation queue, once, without
        the entries whose task has ended or gone (STA-17)."""
        tenant = record.tenant
        key = queue_key(tenant, record.caller, record.agent, record.context_id)
        _, dead = await self._entries(tenant, key)

        def write(entries: Any) -> Any:
            entries = entries or []
            if any(e[0] == record.task_id for e in entries):
                return Store.KEEP
            return [*(e for e in entries if e[0] not in dead), [record.task_id, 1]]

        await self._store.update(
            key, write, create=True, ttl=self._settings.context_ttl
        )

    async def _leave_queue(self, record: TaskRecord) -> tuple[str, int] | None:
        """Takes the just-ended ``record`` out of its conversation's queue, with the
        entries whose task has ended or gone; an emptied queue is deleted. Returns the
        head now when ``record`` was not behind a live task and the head's turn has
        not run yet: the turn this ending must start (STA-18). An entry a join already
        pruned can't say where it stood, so it starts the head too: a second ``add``
        of a turn is idempotent. Read after the ending write, so of tasks that end
        together the last to read sees them all ended."""
        tenant = record.tenant
        key = queue_key(tenant, record.caller, record.agent, record.context_id)
        entries, dead = await self._entries(tenant, key)
        drop = dead | {record.task_id}

        def write(stored: Any) -> Any:
            stored = stored or []
            kept = [e for e in stored if e[0] not in drop]
            if len(kept) == len(stored):
                return Store.KEEP
            return kept or Store.DELETE

        await self._store.update(key, write, ttl=self._settings.context_ttl)
        if _behind(entries, dead, record.task_id):
            return None
        live = [e for e in entries if e[0] not in drop]
        if not live:
            return None
        task_id, turn = live[0]
        head = await self.get(tenant, task_id)
        if head is None or head.state != TaskState.SUBMITTED or head.turn >= turn:
            return None  # it has run that turn, or is running it
        return task_id, turn

    async def head(
        self, tenant: str, caller: str, agent: str, context_id: str
    ) -> tuple[str, int] | None:
        """The ``(task_id, turn)`` of the conversation queue's first entry whose task
        is neither ended nor gone (STA-17); None for an empty queue."""
        entries, dead = await self._entries(
            tenant, queue_key(tenant, caller, agent, context_id)
        )
        live = [e for e in entries if e[0] not in dead]
        return (live[0][0], live[0][1]) if live else None

    async def is_head(self, record: TaskRecord) -> bool:
        """Whether ``record`` is its queue's head: every entry before its own has
        ended or gone. A task with no entry is its head (STA-17)."""
        tenant = record.tenant
        entries, dead = await self._entries(
            tenant, queue_key(tenant, record.caller, record.agent, record.context_id)
        )
        return not _behind(entries, dead, record.task_id)

    async def open_tasks(
        self, tenant: str, caller: str, agent: str
    ) -> list[TaskRecord]:
        """The mail tasks ``caller`` sent ``agent`` that are still submitted or
        working, oldest first."""
        ids = await self._store.get(open_key(tenant, caller, agent)) or []
        found = await self._store.get_many(task_key(tenant, i) for i in ids)
        records = (None if value is None else _ours(tenant, value) for value in found)
        return [
            r
            for r in records
            if r is not None
            and r.box is not None
            and r.state in (TaskState.SUBMITTED, TaskState.WORKING)
        ]

    def _series_ttl(self) -> int:
        return self._mail.answer_timeout + OPEN_MARGIN

    async def join_series(
        self, record: TaskRecord
    ) -> tuple[NotificationSeries | None, bool]:
        """Lists the mail task ``record``, whose message just landed, on its box's
        notification series, once, without the ids whose task is no longer
        ``submitted`` or gone (MAIL-36). With none of those left it starts a new
        series: a fresh ``notification_id`` at repeat 0. The bool says whether this
        join started it; of joins that race, the compare-and-set lets one.

        A take can land between the post and the join: the task is read again with
        the listed ones, and one no longer ``submitted`` writes nothing and gives
        ``(None, False)``."""
        tenant, key = record.tenant, record.box
        if key is None:
            raise ValueError("only a mail task joins a notification series")
        stored = _series_of(tenant, await self._store.get(series_key(tenant, key)))
        listed = [] if stored is None else stored.waiting
        own, *found = await self._store.get_many(
            task_key(tenant, i) for i in [record.task_id, *listed]
        )
        mine = None if own is None else _ours(tenant, own)
        if mine is None or mine.state != TaskState.SUBMITTED:
            return None, False
        drop: set[str] = set()
        for i, value in zip(listed, found, strict=True):
            old = None if value is None else _ours(tenant, value)
            if old is None or old.state != TaskState.SUBMITTED:
                drop.add(i)
        drop.discard(record.task_id)
        out: list[tuple[NotificationSeries, bool]] = []

        def write(value: Any) -> Any:
            out.clear()
            old = _series_of(tenant, value)
            kept = [] if old is None else [i for i in old.waiting if i not in drop]
            if old is not None and record.task_id in kept:
                out.append((old, False))
                return Store.KEEP
            if old is None or not kept:
                series = NotificationSeries(
                    tenant=tenant,
                    address=key,
                    notification_id=new_id("ntf"),
                    repeat=0,
                    waiting=[record.task_id],
                )
                out.append((series, True))
            else:
                # Capped after the join is decided, so a drop never starts a series.
                waiting = [*kept, record.task_id][-OPEN_MAX:]
                series = old.model_copy(update={"waiting": waiting})
                out.append((series, False))
            return series.model_dump(mode="json")

        await self._store.update(
            series_key(tenant, key), write, create=True, ttl=self._series_ttl()
        )
        return out[0]

    async def _leave_series(self, record: TaskRecord) -> None:
        """Takes ``record`` off its box's series; an emptied series is deleted."""
        if record.box is None:
            return

        def write(value: Any) -> Any:
            old = _series_of(record.tenant, value)
            if old is None or record.task_id not in old.waiting:
                return Store.KEEP
            kept = [i for i in old.waiting if i != record.task_id]
            if not kept:
                return Store.DELETE
            return old.model_copy(update={"waiting": kept}).model_dump(mode="json")

        await self._store.update(
            series_key(record.tenant, record.box), write, ttl=self._series_ttl()
        )

    async def series(self, tenant: str, key: str) -> NotificationSeries | None:
        """The notification series of the inbox ``key``, if any."""
        return _series_of(tenant, await self._store.get(series_key(tenant, key)))

    async def waiting(self, series: NotificationSeries) -> list[TaskRecord]:
        """The tasks ``series`` lists that are still ``submitted``, oldest first."""
        tenant = series.tenant
        found = await self._store.get_many(task_key(tenant, i) for i in series.waiting)
        records = (None if value is None else _ours(tenant, value) for value in found)
        return [
            r
            for r in records
            if r is not None
            and r.box == series.address
            and r.state == TaskState.SUBMITTED
        ]

    async def advance(
        self, tenant: str, key: str, notification_id: str, n: int
    ) -> NotificationSeries | None:
        """Moves the series ``notification_id`` of the inbox ``key`` to repeat
        ``n + 1``, by compare-and-set, while its ``repeat`` is at most ``n``. The
        series written, else None: there is none, it is another series, or repeat
        ``n`` went out already."""
        out: list[NotificationSeries] = []

        def write(value: Any) -> Any:
            out.clear()
            old = _series_of(tenant, value)
            if old is None or old.notification_id != notification_id or old.repeat > n:
                return Store.KEEP
            series = old.model_copy(update={"repeat": n + 1})
            out.append(series)
            return series.model_dump(mode="json")

        await self._store.update(series_key(tenant, key), write, ttl=self._series_ttl())
        return out[0] if out else None

    async def _prepend(
        self, tenant: str, key: str, entry: Any, *, task_id: str, cap: int, ttl: int
    ) -> None:
        """Puts ``entry`` first in the index at ``key``, without ``task_id``'s older
        entry and without the tasks that have expired. Cut to ``cap``."""

        def id_of(item: Any) -> str:
            return item[0] if isinstance(item, list) else item

        current = await self._store.get(key) or []
        ids = [id_of(item) for item in current]
        found = await self._store.get_many(task_key(tenant, i) for i in ids)
        dead = {i for i, value in zip(ids, found, strict=True) if value is None}
        drop = dead | {task_id}

        def write(index: Any) -> list[Any]:
            kept = [item for item in index or [] if id_of(item) not in drop]
            return [entry, *kept][:cap]

        await self._store.update(key, write, create=True, ttl=ttl)

    async def get(self, tenant: str, task_id: str) -> TaskRecord | None:
        value = await self._store.get(task_key(tenant, task_id))
        return None if value is None else _ours(tenant, value)

    async def update(
        self,
        tenant: str,
        task_id: str,
        change: Callable[[TaskRecord], TaskRecord | None],
    ) -> TaskRecord | None:
        """A compare-and-set on one task. ``change`` returns the new record, or None
        to leave it as it is. It may run more than once. None when there is no task.

        A write that moves a mail task out of ``submitted`` takes it off its box's
        notification series. A write that ends a task still waiting on a job queues
        the job's one cancel (``_end_job``, BCK-16).

        A write that ends a task at a turn its ``told`` names (``covers``), leaving
        ``told`` as it was, in a state not told, sets ``told`` to that end and mails
        it (``_post_outcome``, MAIL-34): no call is waiting to return it. With
        ``told`` empty or naming only earlier turns, a call waits, and nothing is
        mailed."""
        return await self._update(tenant, task_id, change)

    async def _update(
        self,
        tenant: str,
        task_id: str,
        change: Callable[[TaskRecord], TaskRecord | None],
        mails: list[bool] | None = None,
        *,
        stamp: bool = True,
    ) -> TaskRecord | None:
        """``update``, where ``change`` may also mail the task it writes: it appends
        to ``mails``, which it clears on each run (``returned``). Without ``stamp``
        the write keeps ``updated_at``: it changes nothing a caller is shown, and a
        taken mail task's clock runs from it (``mail.read_until``).

        The store takes the TTL before it reads the task, so the write asks for the
        longest one, and a task that needs less is cut to its own after (``_cut``)."""
        seen: list[TaskRecord] = []
        before: list[TaskRecord] = []
        left: list[bool] = []
        ended: list[bool] = []
        posted: list[bool] = []

        def write(stored: Any) -> Any:
            seen.clear()
            before.clear()
            left.clear()
            ended.clear()
            posted.clear()
            old = _ours(tenant, stored)
            if old is None:
                return Store.KEEP
            before.append(old)
            new = change(old)
            if new is None:
                seen.append(old)
                return Store.KEEP
            if mails:
                posted.append(True)
            if (
                new.box is not None
                and old.state == TaskState.SUBMITTED
                and new.state != TaskState.SUBMITTED
            ):
                left.append(True)
            if old.state not in TERMINAL_STATES and new.state in TERMINAL_STATES:
                ended.append(True)
                end = told_of(new.state, new.turn)
                if (
                    old.told is not None
                    and new.told == old.told
                    and covers(old.told, new.turn)
                    and old.told != end
                ):
                    new = new.model_copy(update={"told": end})
                    posted.append(True)
            stamped = utc_now() if stamp else old.updated_at
            new = new.model_copy(
                update={"version": old.version + 1, "updated_at": stamped}
            )
            seen.append(new)
            return new.model_dump(mode="json")

        result = await self._store.update(
            task_key(tenant, task_id),
            write,
            ttl=self._open_ttl,
            notify=True,
        )
        if result is None or not seen:
            return None
        new = seen[0]
        if posted:
            # First, and shielded: ``told`` says mailed already, and nothing posts
            # it again. ``_post_outcome`` never raises.
            with cleanup.shielded("its outcome wasn't posted", new.task_id):
                await self._post_outcome(new)
        # A mail task that ends leaves its open list, whoever ended it: an answer,
        # the timer, a cancel. Idempotent.
        if new.box is not None and new.state in TERMINAL_STATES:
            try:
                await self._drop_open(new)
            except Exception as exc:  # noqa: BLE001 - readers skip an ended id
                log.warning(
                    "task %s: it wasn't taken off its open list (%s)",
                    new.task_id,
                    type(exc).__name__,
                )
            try:
                await self._leave_inbox(new)
            except Exception as exc:  # noqa: BLE001 - readers skip an ended id
                log.warning(
                    "task %s: it wasn't taken off its inbox's list (%s)",
                    new.task_id,
                    type(exc).__name__,
                )
        # It stopped waiting: taken, answered, refused, cancelled or expired.
        if left:
            try:
                await self._leave_series(new)
            except Exception as exc:  # noqa: BLE001 - readers skip an id not submitted
                log.warning(
                    "task %s: it wasn't taken off its notification series (%s)",
                    new.task_id,
                    type(exc).__name__,
                )
        if new.queue and ended:
            await self._next_in_queue(new)
        if ended:
            await self._end_job(before[0], new)
        if new is not before[0]:
            await self._cut(new)  # last: a cut-off call leaves only a longer life
        return new

    async def _cut(self, record: TaskRecord) -> None:
        """Cuts the just-written ``record``'s TTL to its own (``_ttl``), when the
        write asked for more. Best effort: a failure leaves it kept longer."""
        ttl = self._ttl(record)
        if ttl == self._open_ttl:
            return
        try:
            await self._store.touch(task_key(record.tenant, record.task_id), ttl)
        except Exception as exc:  # noqa: BLE001 - the write stands
            log.warning(
                "task %s: it is kept longer than it needs (%s)",
                record.task_id,
                type(exc).__name__,
            )

    async def returned(
        self, tenant: str, caller: str, task_id: str, state: TaskState, turn: int
    ) -> None:
        """Records that a door returned the task ``task_id`` to its sender ``caller``
        in ``state`` at ``turn`` (MAIL-34), by compare-and-set.

        Another caller's return writes nothing, as does one that names no turn at or
        after the task's (``covers``: a later call waits) or an earlier turn than
        ``told`` does (a later call was given more), one for a task whose end
        was already told or mailed, and one that ``told`` already names. A return
        that names the turn the task ended at, in a state other than its end, mails
        that end. Any other return sets ``told`` to what was returned."""
        caller = canonical(caller)
        given = told_of(state, turn)
        mailed: list[bool] = []

        def change(old: TaskRecord) -> TaskRecord | None:
            mailed.clear()
            ended = old.state in TERMINAL_STATES
            if canonical(old.caller) != caller:
                return None
            if turn < old.turn and not covers(given, old.turn):
                return None
            if old.told is not None and turn < told_turn(old.told):
                return None  # a later call was given a later turn
            if ended and old.told == told_of(old.state, old.turn):
                return None
            if ended and covers(given, old.turn) and old.state != state:
                mailed.append(True)
                return old.model_copy(update={"told": told_of(old.state, old.turn)})
            if old.told == given:
                return None  # told already: no write, no waiter woken
            return old.model_copy(update={"told": given})

        # ``told`` is never shown (DOM-8): the task's ``updated_at``, A2A's status
        # timestamp, stays the one the door returned.
        await self._update(tenant, task_id, change, mailed, stamp=False)

    async def _end_job(self, old: TaskRecord, new: TaskRecord) -> None:
        """The write that ended ``old`` as ``new`` while it waited on a job (BCK-32),
        other than with its result (which clears ``job``), queues that job's one
        cancel (``unjob:``, BCK-16). Best effort: ``Jobs.unjob`` logs a failure by
        type, and the ending write stands."""
        if old.job is None or new.job is None:
            return
        await self._jobs.unjob(new.tenant, new.task_id, new.turn)

    async def _next_in_queue(self, record: TaskRecord) -> None:
        """The write that ended ``record`` takes it out of its queue and starts the
        new head's turn (STA-18). Best effort: a failure is logged by type, and the
        head's ``queued:`` fallback runs it."""
        try:
            head = await self._leave_queue(record)
            if head is not None:
                await self._turns.enqueue(record.tenant, *head)
        except Exception as exc:  # noqa: BLE001 - the ending write stands
            log.warning(
                "task %s: its conversation's next task wasn't started (%s)",
                record.task_id,
                type(exc).__name__,
            )

    async def remember_answer(self, tenant: str, message_id: str, task_id: str) -> None:
        """Notes that the answering message ``message_id`` completed ``task_id``, for
        as long as the answered record lives (``hub.task_ttl``), so its redelivery
        finds the same task however late Docket makes it."""
        await self._store.update(
            answer_key(tenant, message_id),
            lambda _old: task_id,
            create=True,
            ttl=self._settings.task_ttl,
        )

    async def answered(self, tenant: str, message_id: str) -> str | None:
        """The task the answering message ``message_id`` completed, if remembered."""
        value = await self._store.get(answer_key(tenant, message_id))
        return value if isinstance(value, str) else None

    async def park(
        self, tenant: str, mcp_task_id: str, task_id: str, caller: str
    ) -> None:
        """Notes that the MCP task ``mcp_task_id`` is parked on ``caller``'s task
        ``task_id``, for ``hub.input_timeout`` + ``PARK_MARGIN``. Never cleared: a
        later ``tasks/cancel`` of the same MCP task still finds it (STA-13). An id no
        key can hold is not noted."""
        if not is_key_safe(mcp_task_id):
            return
        parked = {"task_id": task_id, "caller": caller}
        await self._store.update(
            mcp_task_key(tenant, mcp_task_id),
            lambda _old: parked,
            create=True,
            ttl=self._settings.input_timeout + PARK_MARGIN,
        )

    async def parked(self, tenant: str, mcp_task_id: str) -> tuple[str, str] | None:
        """The ``(task_id, caller)`` the MCP task ``mcp_task_id`` parked on in
        ``tenant``, if noted; None for an id no key can hold."""
        if not is_key_safe(mcp_task_id):
            return None
        value = await self._store.get(mcp_task_key(tenant, mcp_task_id))
        if not isinstance(value, dict):
            return None
        task_id, caller = value.get("task_id"), value.get("caller")
        if isinstance(task_id, str) and isinstance(caller, str):
            return task_id, caller
        return None

    async def mail_wait(self, tenant: str, mcp_task_id: str) -> None:
        """Notes that the MCP task ``mcp_task_id`` waits for mail, for
        ``hub.task_ttl``, which outlasts any such wait (CFG-5). Never cleared: only a
        poll of a task still working asks. An id no key can hold is not noted."""
        if not is_key_safe(mcp_task_id):
            return
        await self._store.update(
            mail_wait_key(tenant, mcp_task_id),
            lambda _old: True,
            create=True,
            ttl=self._settings.task_ttl,
        )

    async def waits_for_mail(self, tenant: str, mcp_task_id: str) -> bool:
        """Whether ``mail_wait`` noted the MCP task ``mcp_task_id`` in ``tenant``."""
        if not is_key_safe(mcp_task_id):
            return False
        return await self._store.get(mail_wait_key(tenant, mcp_task_id)) is True

    async def index_job(
        self, backend: str, job: str, tenant: str, task_id: str
    ) -> None:
        """Notes that ``tenant``'s task ``task_id`` waits on ``backend``'s job
        ``job``, for ``hub.task_ttl``: the response index an event finds its task by
        (STA-1, BCK-32).

        Raises:
            ValueError: no key can hold ``job``.
        """
        indexed = {"tenant": tenant, "task_id": task_id}
        await self._store.update(
            response_key(backend, job),
            lambda _old: indexed,
            create=True,
            ttl=self._settings.task_ttl,
        )

    async def job_task(self, backend: str, job: str) -> tuple[str, str] | None:
        """The ``(tenant, task_id)`` waiting on ``backend``'s job ``job``, if noted;
        None for a job or a backend no key can hold, which names nothing stored. The
        one lookup that starts outside a tenant (TNT-4): its caller acts only in the
        tenant it names."""
        if not (is_key_safe(job) and re.fullmatch(SLUG, backend)):
            return None
        value = await self._store.get(response_key(backend, job))
        if not isinstance(value, dict):
            return None
        tenant, task_id = value.get("tenant"), value.get("task_id")
        if isinstance(tenant, str) and isinstance(task_id, str):
            return tenant, task_id
        return None

    async def first_delivery(self, backend: str, webhook_id: str) -> bool:
        """Notes ``backend``'s delivery ``webhook_id`` for ``DELIVERY_TTL``, if it is
        not noted yet: True for its first delivery, False for a repeat (BCK-35)."""
        first = False

        def note(old: Any) -> Any:
            nonlocal first
            first = old is None
            return True if first else Store.KEEP

        await self._store.update(
            delivery_key(backend, webhook_id), note, create=True, ttl=DELIVERY_TTL
        )
        return first

    async def forget_delivery(self, backend: str, webhook_id: str) -> None:
        """Drops the note of ``backend``'s delivery ``webhook_id``, so its retry is
        read (BCK-35)."""
        await self._store.delete(delivery_key(backend, webhook_id))

    async def wait(
        self, tenant: str, task_id: str, *, after: int, timeout: float
    ) -> TaskRecord | None:
        """The record once its ``version`` is past ``after`` or it is terminal or
        ``input_required``; the record as it is after ``timeout`` seconds (STA-5).

        Raises:
            WatchStopped: the bus closed under the wait (the server stopping): it
                answered in under half of ``timeout`` with the record unchanged, which
                a live bus never does. A ``timeout`` of 0 never raises.
        """
        record = await self.get(tenant, task_id)
        if record is None or _woken(record, after):
            return record

        async def check() -> TaskRecord | None:
            record = await self.get(tenant, task_id)
            return record if record is not None and _woken(record, after) else None

        started = monotonic()
        woken = await self._bus.wait_for(
            changed_topic(tenant, task_id), check, timeout=timeout
        )
        if woken is not None:
            return woken
        record = await self.get(tenant, task_id)
        if (
            record is not None
            and not _woken(record, after)
            and monotonic() - started < timeout / 2
        ):
            raise WatchStopped(task_id)
        return record

    async def progress(self, tenant: str, task_id: str, text: str) -> None:
        """Sets a working task's ``status_message`` from a backend that streams."""

        def set_message(old: TaskRecord) -> TaskRecord | None:
            if old.state != TaskState.WORKING:
                return None
            return old.model_copy(update={"status_message": text})

        await self.update(tenant, task_id, set_message)

    async def list(self, tenant: str, caller: str, query: TaskQuery) -> TaskPage:
        """A caller's tasks from its index, newest first (STA-1, STA-3)."""
        agent = canonical(query.agent)
        after = _after(query.page_token) if query.page_token else None
        if query.context_id is None:
            entries = await self._store.get(caller_index_key(tenant, caller)) or []
            ids = [entry[0] for entry in entries]
        elif is_key_safe(query.context_id):
            key = context_index_key(tenant, caller, agent, query.context_id)
            ids = await self._store.get(key) or []
        else:
            ids = []  # no conversation is under it
        found = await self._store.get_many(task_key(tenant, i) for i in ids)
        matches = [
            record
            for record in (_ours(tenant, v) for v in found if v is not None)
            if record is not None
            and record.caller == caller
            and record.agent == agent
            and (query.context_id is None or record.context_id == query.context_id)
            and (query.state is None or record.state == query.state)
            and (
                query.updated_after is None
                or datetime.fromisoformat(record.updated_at) >= query.updated_after
            )
        ]
        matches.sort(key=lambda r: (r.created_at, r.task_id), reverse=True)
        size = max(1, min(query.page_size, CALLER_INDEX_MAX))
        rest = [
            r for r in matches if after is None or (r.created_at, r.task_id) < after
        ]
        served = rest[:size]
        more = len(rest) > size
        return TaskPage(
            tasks=served,
            next_page_token=_token(served[-1]) if more else "",
            total=len(matches),
        )

    async def context(
        self, tenant: str, caller: str, agent: str, context_id: str
    ) -> ContextRecord | None:
        value = await self._store.get(
            context_key(tenant, caller, canonical(agent), context_id)
        )
        return None if value is None else ContextRecord.model_validate(value)

    async def put_context(
        self,
        tenant: str,
        caller: str,
        agent: str,
        context_id: str,
        record: ContextRecord,
    ) -> None:
        """A blind write, for setup. The hub writes a context only through
        ``claim_context`` and ``set_cursor``."""
        await self._store.update(
            context_key(tenant, caller, canonical(agent), context_id),
            lambda _old: record.model_dump(mode="json"),
            create=True,
            ttl=self._settings.context_ttl,
        )

    def _context_ttl(self, *, mail: bool) -> int:
        """Seconds a conversation is kept: ``hub.context_ttl``, or as long as its mail
        may be open when that is longer, so its answer finds it there."""
        kept = self._settings.context_ttl
        return max(kept, self._mail.open_for + RESULT_KEPT) if mail else kept

    async def claim_context(
        self,
        tenant: str,
        caller: str,
        agent: str,
        context_id: str,
        *,
        task_id: str,
        expected: str | None,
        mail: bool = False,
    ) -> bool:
        """Makes ``task_id`` the conversation's latest task, keeping its cursor, only
        while its latest is ``expected``; ``expected=None`` claims a new conversation.

        A compare-and-set, so of two senders that read the same latest task one wins.
        True when it wrote, or when ``task_id`` is the latest already (a redelivery).
        """
        claimed: list[bool] = []

        def claim(stored: Any) -> Any:
            claimed.clear()
            old = None if stored is None else ContextRecord.model_validate(stored)
            if old is not None and old.latest_task_id == task_id:
                claimed.append(True)
                return Store.KEEP
            if (None if old is None else old.latest_task_id) != expected:
                claimed.append(False)
                return Store.KEEP
            claimed.append(True)
            return ContextRecord(
                latest_task_id=task_id,
                backend_cursor=None if old is None else old.backend_cursor,
                updated_at=utc_now(),
            ).model_dump(mode="json")

        await self._store.update(
            context_key(tenant, caller, canonical(agent), context_id),
            claim,
            create=True,
            ttl=self._context_ttl(mail=mail),
        )
        return claimed[0]

    async def set_cursor(
        self,
        tenant: str,
        caller: str,
        agent: str,
        context_id: str,
        cursor: str,
        *,
        task_id: str,
    ) -> None:
        """Stores the backend's cursor on the conversation (BCK-19), and changes
        nothing else, so it never undoes a newer task's claim. A conversation that
        is gone is made again with ``task_id`` as its latest."""

        def write(stored: Any) -> Any:
            if stored is None:
                record = ContextRecord(
                    latest_task_id=task_id, backend_cursor=cursor, updated_at=utc_now()
                )
            else:
                record = ContextRecord.model_validate(stored).model_copy(
                    update={"backend_cursor": cursor, "updated_at": utc_now()}
                )
            return record.model_dump(mode="json")

        await self._store.update(
            context_key(tenant, caller, canonical(agent), context_id),
            write,
            create=True,
            ttl=self._settings.context_ttl,
        )

    async def forget_context(
        self, tenant: str, caller: str, agent: str, context_id: str
    ) -> None:
        """Drops a conversation the backend no longer has (BCK-19)."""
        agent = canonical(agent)
        await self._store.delete(context_key(tenant, caller, agent, context_id))
        await self._store.delete(context_index_key(tenant, caller, agent, context_id))


def clock() -> datetime:
    """Now, as an aware UTC datetime: the one clock liveness is read and written by."""
    return datetime.now(UTC)


def _expiry(value: Any) -> datetime | None:
    """The expiry a ``live:`` key holds; None for one that doesn't parse."""
    try:
        when = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else None


class InboxOwner(NamedTuple):
    """Who an inbox is (MAIL-24): its record's user part, ``sub`` slug and client.
    A write given none doesn't know them, and keeps the stored ones."""

    user: str | None = None
    sub: str | None = None
    client: str | None = None


def _owned(stored: dict[str, Any], owner: InboxOwner | None) -> Any:
    """``stored`` with ``owner``'s fields, or ``Store.KEEP`` when there is no owner or
    they are its own already."""
    if owner is None:
        return Store.KEEP
    fields = owner._asdict()
    if all(stored.get(k) == v for k, v in fields.items()):
        return Store.KEEP
    return {**stored, **fields}


class InboxRecords:
    """Inbox records, the tenant's inbox index, liveness and listen grants (STA-1,
    MAIL-23, MAIL-30, MCP-43). Every write is a ``Store.update``. No method lists
    keys."""

    def __init__(self, store: Store, settings: MailSettings) -> None:
        self._store = store
        self._settings = settings

    def _record(
        self, tenant: str, address: str, owner: InboxOwner | None
    ) -> dict[str, Any]:
        return InboxRecord(
            tenant=tenant,
            address=address,
            created_at=utc_now(),
            **(owner or InboxOwner())._asdict(),
        ).model_dump(mode="json")

    async def touch(
        self, tenant: str, address: str, *, owner: InboxOwner | None = None
    ) -> bool:
        """Makes ``address``'s inbox record when it is absent, with ``mail.inbox_ttl``,
        and leaves one that is there as it is but for an ``owner`` that differs, which
        it writes in. True when it made it. Whenever it wrote, the address joins the
        index and its name's ``names:`` again, so a join that failed is made again."""
        made: list[bool] = []
        wrote: list[bool] = []

        def write(stored: Any) -> Any:
            made.clear()
            wrote.clear()
            if stored is not None:
                owned = _owned(stored, owner)
                if owned is not Store.KEEP:
                    wrote.append(True)
                return owned
            made.append(True)
            wrote.append(True)
            return self._record(tenant, address, owner)

        await self._store.update(
            inbox_record_key(tenant, address),
            write,
            create=True,
            ttl=self._settings.inbox_kept,
        )
        if wrote:
            await self._join(tenant, address)
        return bool(made)

    async def refresh(
        self, tenant: str, address: str, *, owner: InboxOwner | None = None
    ) -> None:
        """Writes ``address``'s inbox record again, or makes it, which resets its
        ``mail.inbox_ttl``, with ``owner`` written in when given, then puts the address
        first in the index and its name's ``names:``: an index lives as long as its
        inboxes are kept, and a join that failed is made again."""

        def write(stored: Any) -> Any:
            if stored is None:
                return self._record(tenant, address, owner)
            owned = _owned(stored, owner)
            return stored if owned is Store.KEEP else owned

        await self._store.update(
            inbox_record_key(tenant, address),
            write,
            create=True,
            ttl=self._settings.inbox_kept,
        )
        await self._join(tenant, address)

    async def _join(self, tenant: str, address: str) -> None:
        """Puts ``address`` first in the tenant's index and in its name's ``names:``,
        once, each cut to ``INBOX_INDEX_MAX``."""

        def write(index: Any) -> Any:
            kept = [a for a in index or [] if a != address]
            return [address, *kept][:INBOX_INDEX_MAX]

        for key in (inbox_index_key(tenant), names_key(tenant, plain(address))):
            await self._store.update(
                key, write, create=True, ttl=self._settings.inbox_kept
            )

    async def exists(self, tenant: str, addresses: list[str]) -> list[bool]:
        """Whether each of ``addresses`` has an inbox record."""
        return [r is not None for r in await self._records(tenant, addresses)]

    async def _records(self, tenant: str, addresses: list[str]) -> list[Any]:
        """The stored inbox record of each of ``addresses``; None where it is gone."""
        keyed = [a for a in addresses if is_key_safe(a)]
        found = await self._store.get_many(inbox_record_key(tenant, a) for a in keyed)
        stored = dict(zip(keyed, found, strict=True))
        return [stored.get(a) for a in addresses]

    async def listing(self, tenant: str) -> list[str]:
        """The tenant's inboxes, most recently made or kept first."""
        return [a for a, _ in await self._present(tenant, inbox_index_key(tenant))]

    async def named(self, tenant: str, name: str) -> list[InboxRecord]:
        """The records of ``name``'s inboxes, most recently made or kept first."""
        return [
            InboxRecord.model_validate(stored)
            for _, stored in await self._present(tenant, names_key(tenant, name))
        ]

    async def _present(self, tenant: str, key: str) -> list[tuple[str, Any]]:
        """The addresses the index at ``key`` lists whose record is there, each with
        its record. The addresses whose record is gone are left out and dropped from
        the stored index, by compare-and-set, each checked again inside it: a join
        that races the drop makes it read again, so an inbox made again meanwhile
        stays. A failed drop is logged by type, and the next read drops them."""
        index = await self._store.get(key)
        addresses = [a for a in index or [] if isinstance(a, str)]
        found = await self._records(tenant, addresses)
        gone = {a for a, stored in zip(addresses, found, strict=True) if stored is None}
        if gone:

            async def write(stored: Any) -> Any:
                stored = stored or []
                listed = [a for a in stored if a in gone]
                there = await self.exists(tenant, listed)
                dead = {a for a, ok in zip(listed, there, strict=True) if not ok}
                kept = [a for a in stored if a not in dead]
                if len(kept) == len(stored):
                    return Store.KEEP
                return kept or Store.DELETE

            try:
                await self._store.update(key, write, ttl=self._settings.inbox_kept)
            except Exception as exc:  # noqa: BLE001 - the listing is right without it
                log.warning("an inbox index wasn't pruned (%s)", type(exc).__name__)
        return [
            (a, stored)
            for a, stored in zip(addresses, found, strict=True)
            if stored is not None
        ]

    async def grant_listen(self, digest: str, grant: ListenGrant) -> None:
        """Keeps ``grant`` by its ``digest`` for ``GRANT_FOR`` seconds (MCP-43). A key
        that is there already is left as it is."""
        await self._store.update(
            listen_key(grant.tenant, digest),
            lambda stored: (
                grant.model_dump(mode="json") if stored is None else Store.KEEP
            ),
            create=True,
            ttl=GRANT_FOR,
        )

    async def take_listen(self, tenant: str, digest: str) -> ListenGrant | None:
        """The grant kept by ``digest``, deleted as it is read, so only one take gets
        it (MCP-43); None when there is none, a racing take's included."""
        taken: list[Any] = []

        def write(stored: Any) -> Any:
            # Called on every try, ``create`` making it so for a key a racing take
            # deleted: only the read whose delete wins counts.
            taken.clear()
            if stored is None:
                return Store.KEEP
            taken.append(stored)
            return Store.DELETE

        await self._store.update(listen_key(tenant, digest), write, create=True)
        return ListenGrant.model_validate(taken[0]) if taken else None

    async def set_live(self, tenant: str, address: str, until: datetime) -> datetime:
        """Keeps ``address`` live until the later of its stored expiry and ``until``,
        by compare-and-set, so liveness only ever extends (MAIL-30). The key's TTL
        runs to the expiry it keeps, which it returns."""
        kept: list[datetime] = []

        def write(stored: Any) -> Any:
            kept.clear()
            old = None if stored is None else _expiry(stored)
            if old is not None and old >= until:
                kept.append(old)
                return Store.KEEP
            kept.append(until)
            return until.isoformat()

        ttl = max(1.0, (until - clock()).total_seconds())
        await self._store.update(live_key(tenant, address), write, create=True, ttl=ttl)
        return kept[0]

    async def live_until(self, tenant: str, address: str) -> datetime | None:
        """The expiry ``address``'s ``live:`` key holds while it is still to come;
        None when the inbox is not live."""
        if not is_key_safe(address):
            return None
        when = _expiry(await self._store.get(live_key(tenant, address)))
        return when if when is not None and when > clock() else None

    async def live(self, tenant: str, addresses: list[str]) -> list[bool]:
        """Whether each of ``addresses`` is live: its ``live:`` key is there and its
        expiry is still to come."""
        keyed = [a for a in addresses if is_key_safe(a)]
        found = await self._store.get_many(live_key(tenant, a) for a in keyed)
        now = clock()
        live = {
            a
            for a, value in zip(keyed, found, strict=True)
            if (when := _expiry(value)) is not None and when > now
        }
        return [a in live for a in addresses]


class _LiveSet(BaseModel):
    """A source's stored set, validated whole."""

    entries: tuple[LiveAgent, ...]


class LiveRecords:
    """The set of each live source's agents (STA-20, BCK-39). One record per source,
    written whole by ``Store.update``, with no expiry: its source's next read replaces
    it."""

    def __init__(self, store: Store) -> None:
        self._store = store

    async def replace(self, source: str, agents: Sequence[LiveAgent]) -> bool:
        """Writes ``agents`` as the source's whole set and notifies its topic. False
        when the stored set is the same, which writes and notifies nothing.

        Raises:
            ValueError: more than ``LIVE_MAX`` agents, or a name twice.
        """
        if len(agents) > LIVE_MAX:
            raise ValueError("a source's set is over its limit")
        if len({agent.name for agent in agents}) != len(agents):
            raise ValueError("a source's set names an agent twice")
        entries = [agent.model_dump(mode="json") for agent in agents]
        wrote: list[bool] = []

        def write(stored: Any) -> Any:
            wrote.clear()
            if isinstance(stored, dict) and stored.get("entries") == entries:
                return Store.KEEP
            wrote.append(True)
            return {"entries": entries}

        await self._store.update(
            live_agents_key(source), write, create=True, notify=True
        )
        return bool(wrote)

    async def read(self, source: str) -> tuple[LiveAgent, ...]:
        """The source's set, empty when none is stored.

        Raises:
            pydantic.ValidationError: the stored value is not a set of live agents.
        """
        stored = await self._store.get(live_agents_key(source))
        if stored is None:
            return ()
        return _LiveSet.model_validate(stored).entries
