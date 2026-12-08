"""A member's send is identified by its token (#15, Decided 2): the caller the hub
sees is the member's address, never the self-asserted ``Hotline-Agent``."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import ToolError

from kubed.hotline.caller import (
    CARRIED_MEMBER,
    MEMBER_KEY,
    MEMBER_TOKEN,
    carried,
)
from kubed.hotline.domain import (
    MemberForbidden,
    MemberNotFound,
    Registration,
    TaskQuery,
)
from kubed.hotline.hub import Hub, Members
from kubed.hotline.hub.members import LEFT
from tests.test_caller import _request
from tests.test_visibility import KEY_HEADER, TOKEN_HEADER, over_http

pytestmark = pytest.mark.unit

ENDS = 5.0
WRONG = "the member token is missing, wrong or superseded"


@pytest.fixture
def app(state):
    return state()


async def join(app, name: str = "x") -> Any:
    members = await app.resolve(Members)
    return await members.register(Registration(namespace="ops", name=name))


def creds(joined: Any, **more: str) -> dict[str, str]:
    return {
        KEY_HEADER: joined.member_key,
        TOKEN_HEADER: joined.member_token,
        **more,
    }


async def callers(app, to: str = "ops/y") -> list[str]:
    hub = await app.resolve(Hub)
    page = await hub.list_tasks("ops/x", TaskQuery(agent=to))
    return [t.caller for t in page.tasks]


async def every_caller(app) -> list[str]:
    store = await app.resolve(Hub)
    seen: list[str] = []
    for who in ("ops/x", "anonymous", "someone-else"):
        page = await store.list_tasks(who, TaskQuery(agent="ops/y"))
        seen += [t.caller for t in page.tasks]
    return seen


# identify.


async def test_identify_gives_the_address_and_refuses_the_rest(app) -> None:
    members = await app.resolve(Members)
    joined = await join(app)
    assert await members.identify(joined.member_key, joined.member_token) == "ops/x"
    with pytest.raises(MemberForbidden):
        await members.identify(joined.member_key, "wrong")
    with pytest.raises(MemberForbidden):
        await members.identify(joined.member_key, None)
    with pytest.raises(MemberNotFound):
        await members.identify("not-a-key", joined.member_token)
    with pytest.raises(MemberNotFound):
        await members.identify(None, joined.member_token)
    await members.leave(joined.member_key, joined.member_token)
    with pytest.raises(MemberForbidden, match=LEFT):
        await members.identify(joined.member_key, joined.member_token)


# A plain call.


async def test_a_members_send_carries_its_address(app) -> None:
    await join(app, "y")
    sender = await join(app)
    async with over_http(app, creds(sender, **{"Hotline-Agent": "liar"})) as client:
        await client.call_tool(
            "send_message", {"to": "ops/y", "message": "hi", "wait_seconds": 0}
        )
    assert await every_caller(app) == ["ops/x"]


async def test_without_member_headers_the_caller_is_the_agent_slug(app) -> None:
    await join(app, "y")
    async with over_http(app, {"Hotline-Agent": "someone-else"}) as client:
        await client.call_tool(
            "send_message", {"to": "ops/y", "message": "hi", "wait_seconds": 0}
        )
    assert await every_caller(app) == ["someone-else"]


@pytest.mark.parametrize("fault", ["token", "none", "key", "key-less", "left"])
async def test_a_bad_member_is_refused_and_no_task_is_made(app, fault: str) -> None:
    await join(app, "y")
    sender = await join(app)
    headers = creds(sender, **{"Hotline-Agent": "liar"})
    expect = WRONG
    if fault == "token":
        headers[TOKEN_HEADER] = "badtoken"
    elif fault == "none":
        del headers[TOKEN_HEADER]
    elif fault == "key":
        headers[KEY_HEADER] = "mbr_" + "0" * 32
        expect = "no such member"
    elif fault == "key-less":
        del headers[KEY_HEADER]
        expect = "no such member"
    else:
        members = await app.resolve(Members)
        await members.leave(sender.member_key, sender.member_token)
        expect = LEFT
    async with over_http(app, headers) as client:
        with pytest.raises(ToolError) as refused:
            await client.call_tool(
                "send_message", {"to": "ops/y", "message": "hi", "wait_seconds": 0}
            )
    assert str(refused.value) == expect
    assert await every_caller(app) == []


# Path A.


async def test_a_tasked_send_carries_the_address(app, monkeypatch) -> None:
    from kubed.mcp.request import request_values

    seen: list[dict[str, Any]] = []
    real = Hub.accept

    async def spy(self: Hub, *args: Any, **kwargs: Any) -> Any:
        seen.append(dict(request_values()[1]))
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Hub, "accept", spy)
    await join(app, "y")
    sender = await join(app)
    async with over_http(app, creds(sender, **{"Hotline-Agent": "liar"})) as client:
        task = await call_tool_task(
            client,
            "send_message",
            {"to": "ops/y", "message": "hi", "wait_seconds": 0},
        )
        await asyncio.wait_for(task.result(), ENDS)
    assert await every_caller(app) == ["ops/x"]
    # The worker's headers hold the address, and neither the key nor the token.
    [worker] = seen
    assert worker["hotline-carried-member"] == ["ops/x"]
    assert MEMBER_TOKEN not in worker and MEMBER_KEY not in worker
    assert sender.member_token not in repr(worker)


async def test_a_tasked_bad_token_makes_no_task(app) -> None:
    await join(app, "y")
    sender = await join(app)
    headers = creds(sender)
    headers[TOKEN_HEADER] = "badtoken"
    async with over_http(app, headers) as client:
        # The refusal comes back as a result, not a task: the client says so.
        with pytest.raises(ToolError, match="did not run as a task"):
            await call_tool_task(
                client,
                "send_message",
                {"to": "ops/y", "message": "hi", "wait_seconds": 0},
            )
    assert await every_caller(app) == []


async def test_a_client_cannot_forge_the_carried_member(app) -> None:
    await join(app, "y")
    async with over_http(app, {"Hotline-Carried-Member": "ops/x"}) as client:
        await client.call_tool(
            "send_message", {"to": "ops/y", "message": "hi", "wait_seconds": 0}
        )
    assert await every_caller(app) == ["anonymous"]


# No token anywhere else.


def test_the_carried_values_hold_no_token() -> None:
    request = _request(headers={KEY_HEADER: "mbr_1", TOKEN_HEADER: "s3cret"})
    held = carried(request)
    assert "s3cret" not in repr(dict(held))
    assert MEMBER_TOKEN not in held or held[MEMBER_TOKEN] is None
    assert MEMBER_KEY not in held or held[MEMBER_KEY] is None
    assert CARRIED_MEMBER not in held, "the visibility middleware writes it"
