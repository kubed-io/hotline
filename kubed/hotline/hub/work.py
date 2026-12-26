"""The hub's Docket work: what a worker on any replica runs.

Each function here is registered with kubed-mcp's ``TasksComponent(work=WORK)``
(TSK-9), so every replica's worker knows it.
"""

from __future__ import annotations

from kubed.mcp import Inject

from .hub import Hub
from .mail import Mail
from .notifications import Notifications
from .turns import turn_key


async def turn(tenant: str, task_id: str, number: int, hub: Inject[Hub]) -> None:
    """One backend exchange for one task, in its tenant: the worker reads the task
    under the tenant it was queued with, never from anywhere else (TNT-15).

    ``Inject`` resolves here once the tasks component binds its container for the
    worker (kubed-mcp TSK-9, kubed-io/quick-mcp#111).
    """
    await hub.run_turn(
        tenant, task_id, number, runner=turn_key(tenant, task_id, number)
    )


async def queued(tenant: str, task_id: str, number: int, hub: Inject[Hub]) -> None:
    """A waiting task's ``queued:`` fallback check (STA-18): ``Hub.requeue``."""
    await hub.requeue(tenant, task_id, number)


async def expire_mail(tenant: str, task_id: str, box: str, mail: Inject[Mail]) -> None:
    """A mail's ``expire:`` timer (MAIL-5, MAIL-16): ``Mail.expire``, in its tenant."""
    await mail.expire(tenant, task_id, box)


async def lapse(
    tenant: str, member_key: str, notifications: Inject[Notifications]
) -> None:
    """A member's ``lapse:`` timer (MAIL-21, MAIL-16): ``Notifications.lapsed``."""
    await notifications.lapsed(tenant, member_key)


async def notify(
    tenant: str,
    member_key: str,
    notification_id: str,
    n: int,
    notifications: Inject[Notifications],
) -> None:
    """Repeat ``n`` of a box's notification series (MAIL-36, MAIL-38):
    ``Notifications.repeat``, in its tenant."""
    await notifications.repeat(tenant, member_key, notification_id, n)


async def input_lapse(tenant: str, task_id: str, turn: int, hub: Inject[Hub]) -> None:
    """A task's ``input:`` timer (STA-16): ``Hub.input_lapsed``, in its tenant."""
    await hub.input_lapsed(tenant, task_id, turn)


async def check_job(
    tenant: str, task_id: str, turn: int, attempt: int, hub: Inject[Hub]
) -> None:
    """A pending task's ``check:`` timer (BCK-33): ``Hub.check_job``, in its tenant."""
    await hub.check_job(tenant, task_id, turn, attempt)


async def job_lapse(tenant: str, task_id: str, turn: int, hub: Inject[Hub]) -> None:
    """A pending task's ``job:`` timer (BCK-34): ``Hub.job_lapsed``, in its tenant."""
    await hub.job_lapsed(tenant, task_id, turn)


async def unjob(tenant: str, task_id: str, turn: int, hub: Inject[Hub]) -> None:
    """A job's one cancel (BCK-16): ``Hub.unjob``, in its tenant."""
    await hub.unjob(tenant, task_id, turn)


async def stop_hub(hub: Inject[Hub]) -> None:
    """Before kubed-mcp drains the worker: the hub's last word (STA-14)."""
    await hub.stop()


WORK = (
    turn,
    queued,
    expire_mail,
    lapse,
    notify,
    input_lapse,
    check_job,
    job_lapse,
    unjob,
)
