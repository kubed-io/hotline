"""A tenant: the slug a request names, and the one formatter of its keys (TNT-1)."""

from __future__ import annotations

import re

from .errors import InvalidRequest

# Every name's pattern: a tenant, a namespace, an agent's name (CFG-8). The one
# definition; ``backends.base`` imports it, as this package imports no backend.
SLUG = r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$"

DEFAULT_TENANT = "default"


def slug_refusal(name: str) -> str:
    """The one refusal text for a value that is no slug. It names ``name`` and has no
    place a value could have gone."""
    return (
        f"{name} must be a slug: lowercase letters, digits and hyphens, "
        "at most 64 characters."
    )


# One text for every door that reads the header or query.
BAD_TENANT = slug_refusal("Hotline-Tenant")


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


def topic(tenant: str, name: str) -> str:
    """The one builder of a bus topic: ``t:<tenant>:<name>``."""
    return tenant_key(tenant, name)
