"""A caller's identity (AUTH-3, STA-1): ``<namespace>/<name>@<subject>.<client>``,
and the slugs of its full address (MAIL-24).

Pure. ``domain`` doesn't re-export it: ``config`` imports ``backends``, which imports
``domain``. An address is split only by ``config.address``.
"""

from __future__ import annotations

import hashlib
import re
from typing import NamedTuple

from ..config import address, canonical, display
from .selection import SLUG_PART

OTHER = "other"  # the client of a name kubed-mcp doesn't know (AUTH-4)
A2A_CLIENT = "a2a"  # every A2A caller's client (AUTH-4)

# The two ways a subject signs in that have a subject part (AUTH-3).
_SIGNED_IN = ("token", "oidc")
_USER_MAX = 63

_IDENTITY = re.compile(
    rf"(?P<namespace>{SLUG_PART})/(?P<name>{SLUG_PART})"
    rf"@(?P<subject>(?:[0-9a-f]{{16}})?)\.(?P<client>{SLUG_PART})"
)


class Parts(NamedTuple):
    """An identity's parts; a plain address has no subject and no client."""

    name: str
    subject: str | None
    client: str | None


def subject_part(kind: str | None, subject: str | None) -> str:
    """The first 16 hex digits of SHA-256 of ``<kind>:<subject>`` for the token's
    admin (``token``) or a JWT (``oidc``); empty with no auth (STA-1)."""
    if kind not in _SIGNED_IN or subject is None:
        return ""
    return hashlib.sha256(f"{kind}:{subject}".encode()).hexdigest()[:16]


ADMIN_SUBJECT = subject_part("token", "admin")  # the token's admin's (AUTH-6)


def listener_part(listener: str) -> str:
    """The subject part a notifier's ``listener`` names (CFG-19, MAIL-26): ``admin``
    the token's admin's, anything else a JWT's ``sub``. A user name never matches."""
    return ADMIN_SUBJECT if listener == "admin" else subject_part("oidc", listener)


def client_slug(name: str | None) -> str:
    """A client's name as a slug (AUTH-4): ``OTHER`` when there is none."""
    slug = (name or "").lower().replace(".", "-").replace("_", "-").strip("-")
    return slug or OTHER


def user_slug(text: str) -> str | None:
    """A user part (MAIL-24): lowercase, each run of anything but letters and digits
    one hyphen, at most 63 characters; None when nothing is left."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:_USER_MAX].strip("-") or None


def identity_of(name: str, subject: str, client: str) -> str:
    """The identity of ``name`` signed in as ``subject`` (a subject part) from
    ``client``."""
    return f"{canonical(name)}@{subject}.{client}"


def parts(identity: str) -> Parts:
    """An identity's parts, its name canonical; a plain address's are
    ``(<namespace>/<name>, None, None)``."""
    name, at, rest = identity.partition("@")
    if not at:
        return Parts(canonical(identity), None, None)
    subject, _, client = rest.partition(".")
    return Parts(canonical(name), subject, client)


def plain(identity: str) -> str:
    """An identity's plain ``<namespace>/<name>``."""
    return parts(identity).name


def is_identity(value: str) -> bool:
    """Whether ``value`` is a whole identity,
    ``<namespace>/<name>@<subject>.<client>``."""
    return _IDENTITY.fullmatch(value) is not None


def full_address(shown_name: str, user: str | None, client: str) -> str:
    """A full address (MAIL-24): ``<shown name>@<user>.<client>``, or
    ``<shown name>@<client>`` with no user part."""
    return f"{shown_name}@{user}.{client}" if user else f"{shown_name}@{client}"


def shown_name(identity: str) -> str:
    """An identity's name as the directory shows it (MAIL-2)."""
    return display(*address(plain(identity)))
