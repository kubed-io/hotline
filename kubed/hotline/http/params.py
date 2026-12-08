"""OpenAPI parameters shared by the plain routes: the tenant a request is in (TNT-2)."""

from __future__ import annotations

from kubed.mcp.openapi import Param

TENANT = Param(
    "Hotline-Tenant",
    in_="header",
    description=(
        "The tenant the call is in: a slug. Defaults to default. Members, mail and "
        "the directory are each tenant's own."
    ),
)
TENANT_QUERY = Param(
    "tenant",
    in_="query",
    description="The tenant, where a header can't be sent. Defaults to default.",
)
