"""The hub's Docket work: what a worker on any replica runs.

Each function here is registered with kubed-mcp's ``TasksComponent(work=WORK)``
(TSK-9), so every replica's worker knows it.
"""

from __future__ import annotations

from kubed.mcp import Inject

from .hub import Hub
from .mail import Mail
from .turns import turn_key


async def turn(task_id: str, number: int, hub: Inject[Hub]) -> None:
    """One backend exchange for one task.

    ``Inject`` resolves here once the tasks component binds its container for the
    worker (kubed-mcp TSK-9, kubed-io/quick-mcp#111).
    """
    await hub.run_turn(task_id, number, runner=turn_key(task_id, number))


async def expire_mail(
    task_id: str, box: str, message_id: str | None, mail: Inject[Mail]
) -> None:
    """A mail's ``expire:`` timer (MAIL-5, MAIL-16): ``Mail.expire``."""
    await mail.expire(task_id, box, message_id)


async def stop_hub(hub: Inject[Hub]) -> None:
    """Before kubed-mcp drains the worker: the hub's last word (STA-14)."""
    await hub.stop()


WORK = (turn, expire_mail)
