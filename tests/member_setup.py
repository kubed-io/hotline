"""How an end-to-end test gets a member and its mail, through the app's services
(``Members``, ``Mail``) and MCP: no ``/members`` route. Test support, not a test module."""

from __future__ import annotations

import asyncio
from typing import Any

from kubed.hotline.domain import DEFAULT_TENANT, Heartbeat, Registration
from kubed.hotline.hub import Mail, Members
from tests.served import ENDS, Served

KEY = "Hotline-Member-Key"
TOKEN = "Hotline-Member-Token"
TENANT = "Hotline-Tenant"


async def join(
    app: Any,
    namespace: str,
    name: str,
    *,
    tenant: str = DEFAULT_TENANT,
    accepts: str | None = None,
    labels: dict[str, str] | None = None,
) -> dict[str, str]:
    """A join by name (MBR-3): ``member_key``, ``member_token`` and ``address``."""
    registration = Registration(
        namespace=namespace, name=name, accepts=accepts, labels=labels or {}
    )
    joined = await (await app.resolve(Members)).register(tenant, registration)
    return joined.model_dump()


async def take(
    app: Any, joined: dict[str, str], *, tenant: str = DEFAULT_TENANT
) -> list[dict[str, Any]]:
    """The member's mail: a take that waits a second, repeated until it gives some."""
    mail = await app.resolve(Mail)
    async with asyncio.timeout(ENDS):
        while True:
            messages = await mail.take(
                tenant, joined["member_key"], joined["member_token"], wait=1
            )
            if messages:
                return messages


async def ack(
    app: Any, joined: dict[str, str], ids: list[str], *, tenant: str = DEFAULT_TENANT
) -> int:
    """Acknowledges mail the member took; how many went."""
    mail = await app.resolve(Mail)
    return await mail.ack(tenant, joined["member_key"], joined["member_token"], ids)


async def leave(
    app: Any, joined: dict[str, str], *, tenant: str = DEFAULT_TENANT
) -> None:
    """The member leaves (MBR-5)."""
    members = await app.resolve(Members)
    await members.leave(tenant, joined["member_key"], joined["member_token"])


def member_headers(joined: dict[str, str]) -> dict[str, str]:
    """The headers that prove the member to MCP (MCP-34)."""
    return {KEY: joined["member_key"], TOKEN: joined["member_token"]}


async def answer(
    served: Served,
    joined: dict[str, str],
    to: str,
    text: str,
    *,
    task_id: str | None = None,
    tenant: str = DEFAULT_TENANT,
) -> dict[str, Any]:
    """The member's ``send_message`` over MCP, without waiting for a reply; it
    answers mail when ``to`` has asked (MAIL-5). Its structured content."""
    arguments: dict[str, Any] = {"to": to, "message": text, "wait_seconds": 0}
    if task_id is not None:
        arguments["task_id"] = task_id
    headers = member_headers(joined)
    if tenant != DEFAULT_TENANT:
        headers[TENANT] = tenant
    async with served.mcp(headers, mode="legacy") as client:
        result = await client.call_tool("send_message", arguments)
    return result.structured_content


async def runner_joined(
    app: Any,
    namespace: str,
    name: str,
    member_id: str,
    *,
    tenant: str = DEFAULT_TENANT,
) -> dict[str, str]:
    """A member a runner joined: a join, then a heartbeat that binds ``member_id``."""
    joined = await join(app, namespace, name, tenant=tenant)
    members = await app.resolve(Members)
    await members.heartbeat(
        tenant,
        joined["member_key"],
        joined["member_token"],
        Heartbeat(member_id=member_id),
    )
    return joined
