"""The bound on every shielded wait: nothing can cancel a shielded await, and
kubed-mcp's Redis has no socket timeout, so one with no bound of its own holds a
stopping server up until the orchestrator kills it."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import anyio

log = logging.getLogger(__name__)

# Seconds for each cleanup. One on top of ``server.graceful_timeout``'s default 15
# still fits Kubernetes' default grace period of 30; a cancelled call can run three in
# a row.
CLEANUP_TIMEOUT = 10.0


@contextmanager
def shielded(what: str, task_id: str | None) -> Iterator[None]:
    """Shields a best-effort cleanup from cancellation for at most
    ``CLEANUP_TIMEOUT``, then abandons it and goes on after the block.

    Running out of time raises nothing, and the block's own ``except Exception``
    never sees it, so it is logged here: ``what`` is what was left undone, of the
    task ``task_id`` when there is one. A ``return`` inside the block is skipped
    too: return a value after it."""
    with anyio.move_on_after(CLEANUP_TIMEOUT, shield=True) as scope:
        yield
    if not scope.cancelled_caught:
        return
    if task_id is None:
        log.warning("%s (timed out)", what)
    else:
        log.warning("task %s: %s (timed out)", task_id, what)
