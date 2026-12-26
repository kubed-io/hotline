"""The hub's Docket work: what a worker on any replica runs.

Each function here is registered with kubed-mcp's ``TasksComponent(work=WORK)``
(TSK-9), so every replica's worker knows it.
"""

from __future__ import annotations

from kubed.mcp import Inject

from .hub import Hub
from .mail import Mail
from .turns import turn_key
from .wakes import Wakes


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


async def wake_stuck(
    tenant: str, member_key: str, attempt: int, wakes: Inject[Wakes]
) -> None:
    """A wake's ``stuck:`` timer (MAIL-9, MAIL-16): ``Wakes.stuck``, in its tenant."""
    await wakes.stuck(tenant, member_key, attempt)


async def wake_webhook(
    tenant: str, member_key: str, attempt: int, wakes: Inject[Wakes]
) -> None:
    """A wake's ``hook:`` timer (MAIL-10, MAIL-16): ``Wakes.call_webhook``, on a worker
    so a slow webhook never holds a request."""
    await wakes.call_webhook(tenant, member_key, attempt)


async def lapse(tenant: str, member_key: str, wakes: Inject[Wakes]) -> None:
    """A member's ``lapse:`` timer (MAIL-8, MAIL-16): ``Wakes.lapsed``."""
    await wakes.lapsed(tenant, member_key)


async def input_lapse(tenant: str, task_id: str, turn: int, hub: Inject[Hub]) -> None:
    """A task's ``input:`` timer (STA-16): ``Hub.input_lapsed``, in its tenant."""
    await hub.input_lapsed(tenant, task_id, turn)


async def stop_hub(hub: Inject[Hub]) -> None:
    """Before kubed-mcp drains the worker: the hub's last word (STA-14)."""
    await hub.stop()


WORK = (turn, queued, expire_mail, wake_stuck, wake_webhook, lapse, input_lapse)
