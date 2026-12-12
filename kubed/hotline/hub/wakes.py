"""A box's wake (MAIL-7 to MAIL-9, MAIL-18, MAIL-20, MAIL-21): one event when mail
lands in a box nobody is present for, and the ``stuck:`` timer that says nobody took it.

``Wakes`` owns a box's wake. The record is changed only by compare-and-set, and the
write that moves a box into ``pending`` is the one that publishes, so two racing sends
publish one wake. A wake never fails what caused it: its own errors are logged by type.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import anyio
import httpx2
from kubed.mcp.bus import Bus
from kubed.mcp.queue import Inbox
from kubed.mcp.tasks import Docket

from ..backends.base import auth_headers
from ..config import MembersSettings, address
from ..domain import (
    NoScheduler,
    NoWake,
    TaskRecord,
    WakeClaim,
    WakeConflict,
    WakeEvent,
    WakeRecord,
    WakeView,
    tenant_key,
    topic,
    utc_now,
)
from .member_records import MemberRecords, box_name, next_reader
from .turns import resolved

log = logging.getLogger(__name__)

WAKE = "wake"
WAKE_STUCK = "wake.stuck"

# Passes ``landed`` makes when the record changes under it between its read and its
# write; each pass reads what the last one lost to.
ATTEMPTS = 5


def stuck_key(tenant: str, member_key: str, attempt: int) -> str:
    """The Docket key of a wake attempt's ``stuck:`` timer, under its tenant
    (MAIL-16)."""
    return tenant_key(tenant, f"stuck:{member_key}:{attempt}")


def hook_key(tenant: str, member_key: str, attempt: int) -> str:
    """The Docket key of a wake attempt's ``hook:`` timer, under its tenant
    (MAIL-16)."""
    return tenant_key(tenant, f"hook:{member_key}:{attempt}")


def lapse_key(tenant: str, member_key: str) -> str:
    """The Docket key of a member's ``lapse:`` timer, under its tenant (MAIL-16)."""
    return tenant_key(tenant, f"lapse:{member_key}")


# Seconds after the presence expires that its ``lapse:`` timer fires, so the store has
# dropped the presence by then.
LAPSE_MARGIN = 1


def _claim(response: httpx2.Response) -> dict[str, str] | None:
    """The ``{by, ref?, note?}`` a ``2xx`` answer holds, else None: no body, a body
    that isn't a JSON object, or one with no text ``by`` is no claim."""
    try:
        body = json.loads(response.content)
    except ValueError:
        return None
    if not isinstance(body, dict) or not isinstance(body.get("by"), str):
        return None
    return {k: body[k] for k in ("by", "ref", "note") if k in body}


class WakeTimers:
    """The wake's Docket timers. ``docket`` is lazy: Docket resolves only while the
    server serves (as ``MailTimers``'s does)."""

    def __init__(self, docket: Callable[[], Awaitable[Docket]]) -> None:
        self._docket = docket

    async def ready(self) -> None:
        """Raises ``NoScheduler`` where Docket can't be had."""
        await resolved(self._docket)

    async def arm_stuck(
        self, tenant: str, key: str, attempt: int, when: datetime
    ) -> None:
        """Queues ``work.wake_stuck`` for ``when`` under ``stuck:<key>:<attempt>``, in
        place of the timer under the key: attempts restart at 1 after a presence, and
        an earlier absence's timer must not end this one.

        Raises:
            NoScheduler: where Docket does not resolve.
        """
        from . import work

        await (await resolved(self._docket)).replace(
            work.wake_stuck, when=when, key=stuck_key(tenant, key, attempt)
        )(tenant, key, attempt)

    async def queue_hook(self, tenant: str, key: str, attempt: int) -> None:
        """Queues ``work.wake_webhook`` to run now under ``hook:<key>:<attempt>``, on a
        worker. A timer under the key already is kept.

        Raises:
            NoScheduler: where Docket does not resolve.
        """
        from . import work

        await (await resolved(self._docket)).add(
            work.wake_webhook,
            when=datetime.now(UTC),
            key=hook_key(tenant, key, attempt),
        )(tenant, key, attempt)

    async def replace_lapse(self, tenant: str, key: str, when: datetime) -> None:
        """Queues ``work.lapse`` for ``when`` under ``lapse:<key>``, in place of the
        timer under the key.

        Raises:
            NoScheduler: where Docket does not resolve.
        """
        from . import work

        await (await resolved(self._docket)).replace(
            work.lapse, when=when, key=lapse_key(tenant, key)
        )(tenant, key)

    async def cancel_lapse(self, tenant: str, key: str) -> None:
        """Cancels the ``lapse:`` timer, best effort: where there is no Docket there
        is no timer.

        Raises:
            NoScheduler: never.
        """
        try:
            docket = await resolved(self._docket)
        except NoScheduler:
            return
        await docket.cancel(lapse_key(tenant, key))


class Wakes:
    def __init__(
        self,
        records: MemberRecords,
        inbox: Inbox,
        bus: Bus,
        settings: MembersSettings,
        timers: WakeTimers,
        client: httpx2.AsyncClient,
    ) -> None:
        self._records = records
        self._inbox = inbox
        self._bus = bus
        self._settings = settings
        self._timers = timers
        self._client = client

    async def landed(self, record: TaskRecord) -> None:
        """Mail ``record`` has landed in its box (MAIL-7, MAIL-18): ``arrived`` for
        the box, the task and its message."""
        if record.box is None:
            return
        message_id = next(
            (m.message_id for m in record.messages if m.role == "user"), None
        )
        await self.arrived(
            record.tenant, record.box, record.agent, record.task_id, message_id
        )

    async def arrived(
        self,
        tenant: str,
        key: str,
        agent: str,
        task_id: str,
        message_id: str | None,
    ) -> None:
        """Mail about ``task_id`` has landed in the box ``key`` of ``agent`` (MAIL-7,
        MAIL-18, MAIL-22). A present member or a box of a configured agent (MAIL-20)
        is left alone; no wake record sends attempt 1; ``pending`` or ``claimed``
        counts the mail in ``waiting``; ``stuck`` below ``max_attempts`` is sent again
        as attempt ``n + 1``, and at the cap counts the mail. Never raises,
        cancellation aside."""
        try:
            await self._wake(tenant, key, agent, task_id, message_id)
        except asyncio.CancelledError:
            raise
        except NoScheduler:
            log.debug("task %s: no Docket here, so no wake", task_id)
        except Exception as exc:  # noqa: BLE001 - the send that caused it went well
            log.warning(
                "task %s: its wake wasn't sent (%s)", task_id, type(exc).__name__
            )

    async def _wake(
        self,
        tenant: str,
        key: str,
        agent: str,
        task_id: str | None,
        message_id: str | None,
        *,
        fresh: bool = False,
    ) -> None:
        """The wake for a box nobody is present for. ``fresh`` sends only where the
        box has no wake record (a presence that ended: mail that landed since has its
        own), and counts nothing."""
        if await self._present(tenant, key):
            return
        namespace, name = address(agent)
        settings = self._settings.wake_for(namespace)
        for _ in range(ATTEMPTS):
            old = await self._records.wake(tenant, key)
            if fresh and old is not None:
                return
            attempt = 0
            if old is None:
                attempt = 1
            elif old.state == "stuck" and old.attempt < settings.max_attempts:
                attempt = old.attempt + 1
            since = utc_now()
            if attempt:
                # The timer first, so a crash after the write is ended by it.
                when = datetime.now(UTC) + timedelta(seconds=settings.stuck_after)
                await self._timers.arm_stuck(tenant, key, attempt, when)
            outcome: list[str] = []
            size = await self._inbox.size(box_name(tenant, key))
            if attempt and await self._present(tenant, key):
                return

            def change(
                stored: WakeRecord | None,
                attempt: int = attempt,
                since: str = since,
                outcome: list[str] = outcome,
                size: int = size,
            ) -> WakeRecord | None:
                outcome.clear()
                if fresh and stored is not None:
                    # A wake went out since the read, and it has its own ids.
                    outcome.append("kept")
                    return None
                latest = {"task_id": task_id, "message_id": message_id}
                if stored is None or (
                    stored.state == "stuck" and stored.attempt < settings.max_attempts
                ):
                    expected = 1 if stored is None else stored.attempt + 1
                    if attempt != expected:
                        outcome.append("again")
                        return None
                    outcome.append("sent")
                    return WakeRecord(
                        tenant=tenant,
                        member_key=key,
                        agent=agent,
                        state="pending",
                        since=since,
                        attempt=attempt,
                        waiting=max(size, 1),
                        **latest,
                    )
                outcome.append("counted")
                # The box's size is the truth: a message that landed with the one
                # that wrote this record is already in it, and must not count twice.
                return stored.model_copy(
                    update={"waiting": max(stored.waiting, size), **latest}
                )

            written = await self._records.update_wake(tenant, key, change)
            if outcome == ["again"]:
                continue
            if outcome == ["sent"] and written is not None:
                if await self._present(tenant, key):
                    # A presence began since the check, and its clear may have come
                    # before this write: the wake must not outlive it.
                    await self._records.clear_wake(tenant, key)
                    return
                await self._publish(tenant, key, written, namespace, name)
            return
        log.warning(
            "member %s: its wake record kept changing; %d passes lost", key, ATTEMPTS
        )

    async def _present(self, tenant: str, key: str) -> bool:
        (present,) = await self._records.present(tenant, [key])
        return present

    async def _labels(self, tenant: str, key: str) -> dict[str, str]:
        member = await self._records.get(tenant, key)
        return {} if member is None else dict(member.labels)

    async def _event(
        self, tenant: str, key: str, wake: WakeRecord, namespace: str, name: str
    ) -> WakeEvent:
        return WakeEvent(
            tenant=tenant,
            member_key=key,
            agent=wake.agent,
            namespace=namespace,
            name=name,
            labels=await self._labels(tenant, key),
            task_id=wake.task_id,
            message_id=wake.message_id,
            waiting=wake.waiting,
            attempt=wake.attempt,
        )

    async def _publish(
        self,
        tenant: str,
        key: str,
        wake: WakeRecord,
        namespace: str,
        name: str,
    ) -> None:
        event = await self._event(tenant, key, wake, namespace, name)
        await self._bus.publish(topic(tenant, WAKE), event.model_dump(mode="json"))
        if self._settings.wake_for(namespace).webhook is not None:
            await self._timers.queue_hook(tenant, key, wake.attempt)

    async def call_webhook(self, tenant: str, key: str, attempt: int) -> None:
        """The ``hook:<key>:<attempt>`` timer fired (MAIL-10): a wake still ``pending``
        on that attempt is POSTed to its namespace's webhook, once, and a ``2xx`` JSON
        object with a text ``by`` is its claim. Any other answer is logged by type
        (the status, or the exception's) and the wake stays ``pending``. Nothing here
        is logged that could hold the URL or a token. Never raises, cancellation
        aside."""
        wake = await self._records.wake(tenant, key)
        if wake is None or wake.state != "pending" or wake.attempt != attempt:
            return
        namespace, name = address(wake.agent)
        webhook = self._settings.wake_for(namespace).webhook
        if webhook is None:
            return
        try:
            event = await self._event(tenant, key, wake, namespace, name)
            with anyio.fail_after(webhook.timeout):
                response = await self._client.post(
                    webhook.url,
                    json=event.model_dump(mode="json"),
                    headers=auth_headers(webhook.auth),
                    timeout=webhook.timeout,
                    follow_redirects=False,
                )
            if not response.is_success:
                log.warning(
                    "wake %s/%s: the %s webhook answered %s; the box stays pending",
                    key,
                    attempt,
                    namespace,
                    response.status_code,
                )
                return
            answered = _claim(response)
            if answered is not None:
                await self.claim(
                    tenant,
                    key,
                    WakeClaim(**answered, attempt=attempt),
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a wake's webhook never fails a worker
            log.warning(
                "wake %s/%s: the %s webhook wasn't followed (%s); the box stays "
                "pending",
                key,
                attempt,
                namespace,
                type(exc).__name__,
            )

    # -- a presence that starts or ends (MAIL-7, MAIL-8, MAIL-21) -----------

    async def present(self, tenant: str, key: str, ttl: int) -> None:
        """A presence began or was refreshed for ``ttl`` seconds: the box's wake is
        cleared (the member is there to take the mail) and the ``lapse:`` timer is
        replaced to fire ``LAPSE_MARGIN`` after the presence expires. Never raises,
        cancellation aside."""
        try:
            await self._records.clear_wake(tenant, key)
            when = datetime.now(UTC) + timedelta(seconds=ttl + LAPSE_MARGIN)
            await self._timers.replace_lapse(tenant, key, when)
        except asyncio.CancelledError:
            raise
        except NoScheduler:
            log.debug("member %s: no Docket here, so no lapse timer", key)
        except Exception as exc:  # noqa: BLE001 - the join or heartbeat went well
            log.warning(
                "member %s: its presence wasn't noted (%s)", key, type(exc).__name__
            )

    async def absent(self, tenant: str, key: str) -> None:
        """The member left: its ``lapse:`` timer is cancelled, what ``_next`` gave is
        acknowledged, and mail still in its box sends a wake. Never raises,
        cancellation aside."""
        try:
            await self._timers.cancel_lapse(tenant, key)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the leave went well
            log.warning(
                "member %s: its lapse wasn't cancelled (%s)", key, type(exc).__name__
            )
        await self._ended(tenant, key)

    async def lapsed(self, tenant: str, key: str) -> None:
        """The ``lapse:`` timer fired: for a member still not present, what ``_next``
        gave is acknowledged, and mail still in its box sends a wake; one that is
        present again, or has no mail, sends none."""
        await self._ended(tenant, key)

    async def _ended(self, tenant: str, key: str) -> None:
        try:
            member = await self._records.get(tenant, key)
            if member is None or await self._present(tenant, key):
                return
            await self._release_next(tenant, key)
            if await self._inbox.size(box_name(tenant, key)) == 0:
                return
            agent = f"{member.namespace}/{member.name}"
            await self._wake(tenant, key, agent, None, None, fresh=True)
        except asyncio.CancelledError:
            raise
        except NoScheduler:
            log.debug("member %s: no Docket here, so no wake", key)
        except Exception as exc:  # noqa: BLE001 - what ended the presence went well
            log.warning("member %s: its wake wasn't sent (%s)", key, type(exc).__name__)

    async def _release_next(self, tenant: str, key: str) -> None:
        """A presence ended (MCP-32): what ``a2a://inbox/_next`` gave and the member
        never read past is acknowledged, so its box can empty and its wake clear.
        Only ``next_reader``'s holdings go, never a hook's take. A store failure is
        one WARNING by type, and the end goes on; cancellation aside, never raises."""
        box = box_name(tenant, key)
        try:
            held = await self._inbox.pending(box, next_reader(key))
            if held:
                await self._inbox.ack(box, held)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - what ended the presence went well
            log.warning(
                "a presence that ended didn't acknowledge what a2a://inbox/_next "
                "gave (%s)",
                type(exc).__name__,
            )
            return
        if held:
            await self.emptied(tenant, key)

    async def emptied(self, tenant: str, key: str) -> None:
        """An ack ran: a box with nothing left in it has no wake. Never raises,
        cancellation aside."""
        try:
            if await self._inbox.size(box_name(tenant, key)) == 0:
                await self._records.clear_wake(tenant, key)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the ack went well
            log.warning(
                "member %s: its wake wasn't cleared (%s)", key, type(exc).__name__
            )

    async def stuck(self, tenant: str, key: str, attempt: int) -> None:
        """The ``stuck:<key>:<attempt>`` timer fired (MAIL-9): a wake still ``pending``
        or ``claimed`` on that attempt becomes ``stuck`` and ``wake.stuck`` is
        published, once; any other wake, or none, is left as it is. A wake that isn't
        yet ``stuck_after`` old (the timer was an earlier absence's) is armed again
        for when it is."""
        moved: list[bool] = []
        early: list[datetime] = []

        def mark(old: WakeRecord | None) -> WakeRecord | None:
            moved.clear()
            early.clear()
            if old is None or old.state not in ("pending", "claimed"):
                return None
            if old.attempt != attempt:
                return None
            namespace, _ = address(old.agent)
            due = datetime.fromisoformat(old.since) + timedelta(
                seconds=self._settings.wake_for(namespace).stuck_after
            )
            if due > datetime.now(UTC):
                early.append(due)
                return None
            moved.append(True)
            return old.model_copy(update={"state": "stuck"})

        written = await self._records.update_wake(tenant, key, mark)
        if moved and written is not None:
            await self.publish_stuck(tenant, written)
        elif early:
            await self._timers.arm_stuck(tenant, key, attempt, early[0])

    # -- a waker answers (MAIL-17, MAIL-18) ---------------------------------

    async def claim(self, tenant: str, key: str, claim: WakeClaim) -> WakeView:
        """A waker's answer. ``pending`` or ``claimed`` becomes ``claimed`` with its
        ``by``, ``ref`` and ``note`` (a second claim replaces the first's), ``since``
        kept; ``failed`` makes it ``stuck`` and publishes ``wake.stuck``.

        Raises:
            NoWake: the key is no member key, or the box has no wake.
            WakeConflict: the wake is ``stuck``, or has moved on from ``attempt``.
        """
        self._known(key)
        refused: list[str] = []
        moved: list[bool] = []

        def change(old: WakeRecord | None) -> WakeRecord | None:
            refused.clear()
            moved.clear()
            if old is None:
                refused.append("none")
                return None
            if old.state == "stuck":
                refused.append("stuck")
                return None
            if claim.attempt is not None and claim.attempt != old.attempt:
                refused.append("moved")
                return None
            moved.append(claim.failed)
            return old.model_copy(
                update={
                    "state": "stuck" if claim.failed else "claimed",
                    "by": claim.by,
                    "ref": claim.ref,
                    "note": claim.note,
                }
            )

        written = await self._records.update_wake(tenant, key, change)
        if refused == ["none"] or written is None:
            raise NoWake("this box has no wake.")
        if refused == ["stuck"]:
            raise WakeConflict("the wake is stuck; redrive it.")
        if refused == ["moved"]:
            raise WakeConflict("the wake has moved on.")
        if moved == [True]:
            await self.publish_stuck(tenant, written)
        return WakeView.of(written)

    async def redrive(self, tenant: str, key: str) -> WakeView:
        """Sends the box's wake again as attempt ``n + 1`` (1 with no record), past
        ``max_attempts``, from any state.

        Raises:
            NoWake: the key is no member key, or neither a wake nor a member is known.
            WakeConflict: the agent is present, the box is empty, or the wake kept
                changing under the redrive.
        """
        self._known(key)
        for _ in range(ATTEMPTS):
            old = await self._records.wake(tenant, key)
            agent = await self._address(tenant, key, old)
            if await self._present(tenant, key):
                raise WakeConflict("the agent is present; nothing to wake.")
            size = await self._inbox.size(box_name(tenant, key))
            if size == 0:
                raise WakeConflict("the box is empty; nothing to wake.")
            namespace, name = address(agent)
            settings = self._settings.wake_for(namespace)
            attempt = 1 if old is None else old.attempt + 1
            since = utc_now()
            # The timer first, so a crash after the write is ended by it.
            when = datetime.now(UTC) + timedelta(seconds=settings.stuck_after)
            await self._timers.arm_stuck(tenant, key, attempt, when)
            lost: list[bool] = []

            def change(
                stored: WakeRecord | None,
                old: WakeRecord | None = old,
                agent: str = agent,
                attempt: int = attempt,
                since: str = since,
                size: int = size,
                lost: list[bool] = lost,
            ) -> WakeRecord | None:
                lost.clear()
                if (stored is None) != (old is None) or (
                    stored is not None
                    and old is not None
                    and stored.attempt != old.attempt
                ):
                    lost.append(True)
                    return None
                return WakeRecord(
                    tenant=tenant,
                    member_key=key,
                    agent=agent,
                    state="pending",
                    since=since,
                    attempt=attempt,
                    waiting=size,
                    task_id=None if old is None else old.task_id,
                    message_id=None if old is None else old.message_id,
                )

            written = await self._records.update_wake(tenant, key, change)
            if lost or written is None:
                continue
            if await self._present(tenant, key):
                # As in ``_wake``: the wake must not outlive a presence.
                await self._records.clear_wake(tenant, key)
                raise WakeConflict("the agent is present; nothing to wake.")
            await self._publish(tenant, key, written, namespace, name)
            return WakeView.of(written)
        raise WakeConflict("the wake has moved on.")

    @staticmethod
    def _known(key: str) -> None:
        """A key that isn't a member key is no box, and the store isn't asked."""
        from .members import MEMBER_KEY

        if not MEMBER_KEY.fullmatch(key):
            raise NoWake("this box has no wake.")

    async def _address(self, tenant: str, key: str, old: WakeRecord | None) -> str:
        """The box's address: its wake's, else its member's."""
        if old is not None:
            return old.agent
        member = await self._records.get(tenant, key)
        if member is None:
            raise NoWake("this box has no wake.")
        return f"{member.namespace}/{member.name}"

    async def publish_stuck(self, tenant: str, wake: WakeRecord) -> None:
        """``wake.stuck`` for a wake that has just moved into ``stuck``."""
        namespace, name = address(wake.agent)
        await self._bus.publish(
            topic(tenant, WAKE_STUCK),
            {
                "tenant": tenant,
                "member_key": wake.member_key,
                "agent": wake.agent,
                "namespace": namespace,
                "name": name,
                "labels": await self._labels(tenant, wake.member_key),
                "wake": WakeView.of(wake).model_dump(mode="json"),
            },
        )
