"""OpenAPI parameters shared by the routes: the tenant a request is in (TNT-2), and
the caller's name a card fetch reads."""

from __future__ import annotations

from kubed.mcp.openapi import Param

TENANT = Param(
    "Hotline-Tenant",
    in_="header",
    description=(
        "The tenant the call is in: a slug. Defaults to default. Inboxes, mail and "
        "the directory are each tenant's own."
    ),
)
TENANT_QUERY = Param(
    "tenant",
    in_="query",
    description="The tenant, where a header can't be sent. Defaults to default.",
)

# The A2A RPC routes also take the tenant in the JSON-RPC ``params``.
A2A_TENANT = Param(
    "Hotline-Tenant",
    in_="header",
    description=(
        "The tenant the call is in: a slug. The request's params.tenant is the "
        "request's tenant and is used when no header is given; one that names another "
        "tenant than the header or the query is invalid params. Defaults to default."
    ),
)
A2A_TENANT_QUERY = Param(
    "tenant",
    in_="query",
    description=(
        "The tenant, where a header can't be sent; params.tenant is used when it is "
        "absent. Defaults to default."
    ),
)

# The caller's name on an A2A card route, which reads it only to make its inbox
# (MAIL-23).
NAME = Param(
    "Hotline-Agent",
    in_="header",
    description=(
        "The caller's name: a name, or namespace/name; a bare name is in default. "
        "A name makes its inbox."
    ),
)
NAME_QUERY = Param(
    "agent",
    in_="query",
    description="The caller's name, where a header can't be sent.",
)
