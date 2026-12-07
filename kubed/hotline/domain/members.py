"""A member of the directory: a session or a job that others can mail (MBR-1, MBR-2).

Pure pydantic and token helpers: no I/O. A member's token is shown once; only its
SHA-256 is kept.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MemberStatus = Literal["online", "busy"]


class MemberRecord(BaseModel):
    """One member, as stored. ``token_hash`` never leaves the hub."""

    model_config = ConfigDict(extra="forbid")

    member_key: str
    namespace: str
    name: str
    member_id: str | None = None
    harness: str | None = None
    joined: bool = Field(False, description="Made by a join, not a self-registration.")
    left: bool = False
    title: str = ""
    status: MemberStatus = "online"
    labels: dict[str, str] = Field(default_factory=dict)
    token_hash: str
    created_at: str
    updated_at: str


class Joined(BaseModel):
    """What a register or join answers: the key, the token (once) and the address."""

    member_key: str
    member_token: str = Field(repr=False)
    address: str


def new_token() -> str:
    return f"mtk_{secrets.token_urlsafe(32)}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def token_matches(record: MemberRecord, token: str | None) -> bool:
    """Whether ``token`` is the record's, in constant time. False for none."""
    if not token:
        return False
    return hmac.compare_digest(hash_token(token), record.token_hash)
