"""A tenant: the slug a request names, and the one formatter of its keys (TNT-1)."""

from __future__ import annotations

import re

from .errors import InvalidRequest
from .members import SLUG

DEFAULT_TENANT = "default"

# One text for every door that reads the header or query: it names the header and has
# no place a value could have gone.
BAD_TENANT = (
    "Hotline-Tenant must be a slug: lowercase letters, digits and hyphens, "
    "at most 64 characters."
)


def tenant_slug(value: str) -> str:
    """``value`` when it is a slug, else ``InvalidRequest`` naming the header."""
    if not re.fullmatch(SLUG, value):
        raise InvalidRequest(BAD_TENANT)
    return value


def tenant_key(tenant: str, key: str) -> str:
    """``t:<tenant>:<key>``: the only place a tenant segment is formatted. A tenant that
    is not a slug is a programming error here (a request's was checked at the door)."""
    if not re.fullmatch(SLUG, tenant):
        raise ValueError("a tenant is a slug")
    return f"t:{tenant}:{key}"
