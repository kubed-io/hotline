"""Ids and timestamps, as every record and message writes them."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4


def utc_now() -> str:
    """Now, as ISO-8601 UTC ending in ``Z``."""
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    """A fresh id: ``<prefix>_<32 hex digits>``."""
    return f"{prefix}_{uuid4().hex}"
