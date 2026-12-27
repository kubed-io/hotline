"""End to end, a caller is its identity (AUTH-3 to AUTH-5, MAIL-24, MAIL-25): two
callers of one name, by client or by person, share no inbox, task, conversation or
outcome, and a ``to`` reaches the inbox it names. The real composition, its lifespan
and Docket worker, the real ``openai_responses`` backend speaking to ``OpenAIMock``,
and a real OIDC issuer; nothing inside Hotline is faked."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp.server.auth.providers import jwt as fastmcp_jwt
from fastmcp_tasks.client import call_tool_task
from fastmcp_tasks.client_models import UpdateTaskRequest, UpdateTaskRequestParams
from kubed.mcp import ToolError
from kubed.mcp.protocol import types

from kubed.hotline.domain import DEFAULT_TENANT, TaskQuery, TaskState
from kubed.hotline.hub import Hub
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, Served, config, serving, stored
from tests.signin import TOKEN, Issuer, bearer, issuer_fixture  # noqa: F401
from tests.test_library import miss
from tests.test_mcp_tasks_e2e import until_asked

pytestmark = pytest.mark.unit

# The first 16 hex digits of SHA-256 of ``oidc:<sub>`` and of ``token:admin`` (STA-1).
DANA, ERIN, ADMIN = "4ada5ef49103e1ba", "57f63da8450456fd", "6a36bdbf412c0c4c"
INBOX = "a2a://inbox/_index.json"


def docs(client: str, **headers: str) -> dict[str, str]:
    return {"Hotline-Agent": "docs", "Hotline-Client": client, **headers}


def jwt(issuer: Issuer, who: str, **minted: Any) -> dict[str, str]:
    """A bearer of ``dana`` (sub ``6b0f``) or ``erin`` (sub ``7c1e``)."""
    sub = {"dana": "6b0f", "erin": "7c1e"}[who]
    return bearer(
        issuer.mint(subject=sub, claims={"preferred_username": who}, **minted)
    )


async def mail(client: Any, to: str, text: str) -> str:
    """A send that returns at once: its task id."""
    sent = {"to": to, "message": text, "wait_seconds": 0}
    return (await client.call_tool("send_message", sent)).structured_content["task_id"]


async def inbox(client: Any) -> list[str]:
    """The ids of the client's inbox rows, ``next`` aside."""
    rows = json.loads((await client.read_resource(INBOX))[0].text)
    return [r["uri"].rsplit("/", 1)[1] for r in rows if r["uri"] != "a2a://inbox/next"]


async def share_nothing(
    served: Served,
    mock: OpenAIMock,
    first: dict[str, str],
    second: dict[str, str],
    addresses: tuple[str, str],
    sender: dict[str, str],
) -> None:
    """``first`` and ``second`` call under one name: mail to each full address lands
    only there, a task or conversation of one is not found to the other (MCP-18), and
    an outcome reaches its own sender (MAIL-34)."""
    async with (
        served.mcp(first, mode="legacy") as one,
        served.mcp(second, mode="legacy") as two,
        served.mcp(sender, mode="legacy") as asker,
    ):
        to_one = await mail(asker, addresses[0], "for one")
        to_two = await mail(asker, addresses[1], "for two")
        assert (await inbox(one), await inbox(two)) == ([to_one], [to_two])

        # Held by the mock until its gate opens, so no call returns its end.
        sent = {"to": "assistant", "message": "gated", "wait_seconds": 0}
        own = (await one.call_tool("send_message", sent)).structured_content
        task = f"a2a://tasks/{own['task_id']}"
        assert (await miss(two, task)).message == f"Resource not found: '{task}'"
        with pytest.raises(ToolError) as refused:
            await two.call_tool(
                "send_message", {**sent, "context_id": own["context_id"]}
            )
        assert str(refused.value) == (
            f"Context '{own['context_id']}' not found for agent 'assistant'; "
            "omit context_id to start a new conversation."
        )
        mock.gate.set()

        async def outcome() -> bool:
            return own["task_id"] in await inbox(one)

        await until(outcome, timeout=ENDS)
        assert await inbox(two) == [to_two]


async def test_two_clients_of_one_name_share_nothing(engine) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with serving(app, mock) as served, asyncio.timeout(ENDS):
        await share_nothing(
            served,
            mock,
            docs("claude"),
            docs("antigravity"),
            ("docs@claude", "docs@antigravity"),
            {"Hotline-Agent": "alice"},
        )


async def test_two_people_of_one_name_share_nothing(engine, issuer: Issuer) -> None:
    app, mock = create_app({**config(engine), "oidc": issuer.oidc()}), OpenAIMock()
    async with serving(app, mock) as served, asyncio.timeout(ENDS):
        await share_nothing(
            served,
            mock,
            docs("claude", **jwt(issuer, "dana")),
            docs("claude", **jwt(issuer, "erin")),
            ("docs@dana.claude", "docs@erin.claude"),
            {"Hotline-Agent": "alice", **jwt(issuer, "dana")},
        )


async def test_a_plain_name_reaches_the_senders_own(engine, issuer: Issuer) -> None:
    """MAIL-25: of two people's ``docs``, the sender's own subject's."""
    app = create_app({**config(engine), "oidc": issuer.oidc()})
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(docs("claude", **jwt(issuer, "dana")), mode="legacy") as dana,
        served.mcp(docs("claude", **jwt(issuer, "erin")), mode="legacy") as erin,
        served.mcp({"Hotline-Agent": "ci", **jwt(issuer, "erin")}, mode="legacy") as ci,
    ):
        sent = await mail(ci, "docs", "for erin")
        assert (await inbox(dana), await inbox(erin)) == ([], [sent])


async def test_a_full_address_reaches_the_only_inbox(engine) -> None:
    """MAIL-24: a full address names its inbox while it is its name's only one."""
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(docs("claude"), mode="legacy") as claude,
        served.mcp({"Hotline-Agent": "alice"}, mode="legacy") as alice,
    ):
        sent = await mail(alice, "docs@claude", "hi")
        assert await inbox(claude) == [sent]


async def test_a_shared_plain_name_is_refused_with_the_full_addresses(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(docs("antigravity"), mode="legacy"),
        served.mcp(docs("claude"), mode="legacy"),
        served.mcp({"Hotline-Agent": "alice"}, mode="legacy") as alice,
    ):
        with pytest.raises(ToolError) as refused:
            await mail(alice, "docs", "hi")
    assert str(refused.value) == (
        "'docs' names several inboxes. Send to one of: docs@claude, docs@antigravity."
    )


async def test_an_answer_by_task_id_survives_a_second_inbox(engine) -> None:
    """Review Focus 4: the asker's name became shared after it asked; an answer by
    ``task_id`` to its plain name, or to its full address, still completes its task
    (MAIL-24, MAIL-33)."""
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp({"Hotline-Agent": "helper"}, mode="legacy") as helper,
        served.mcp(docs("claude"), mode="legacy") as asker,
    ):
        asked = [await mail(asker, "helper", text) for text in ("one", "two")]
        async with served.mcp(docs("antigravity"), mode="legacy"):
            for task_id, to in zip(asked, ("docs", "docs@claude"), strict=True):
                await helper.call_tool(
                    "send_message", {"to": to, "task_id": task_id, "message": "ok"}
                )
        states = [(await stored(app, t, "default/docs@.claude")).state for t in asked]
    assert states == [TaskState.COMPLETED, TaskState.COMPLETED]


async def test_the_admin_keeps_its_inboxes_when_oidc_is_added(
    engine, issuer: Issuer
) -> None:
    """AUTH-3: the admin is one subject with OIDC beside the token or not."""
    named = {"Hotline-Agent": "docs", **bearer(TOKEN)}
    token = create_app({**config(engine), "auth": {"token": TOKEN}})
    both = create_app(
        {**config(engine), "auth": {"token": TOKEN}, "oidc": issuer.oidc()}
    )
    async with (
        serving(token, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(named, mode="legacy") as admin,
    ):
        sent = await admin.call_tool(
            "send_message", {"to": "assistant", "message": "hi"}
        )
    task_id = sent.structured_content["task_id"]
    async with serving(both, OpenAIMock()) as served, asyncio.timeout(ENDS):
        async with served.mcp(named, mode="legacy") as admin:
            read = json.loads(
                (await admin.read_resource(f"a2a://tasks/{task_id}"))[0].text
            )
        record = await stored(both, task_id, f"default/docs@{ADMIN}.other")
    assert (read["task_id"], read["state"]) == (task_id, "completed")
    assert record.caller == f"default/docs@{ADMIN}.other"


async def test_an_expired_bearer_keeps_the_workers_identity(
    engine, issuer: Issuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The carry holds the identity (AUTH-3): a parked MCP task's resumed leg runs
    after its JWT expired, and still answers the sender's own task."""
    app = create_app({**config(engine), "oidc": issuer.oidc()})
    later = SimpleNamespace(time=lambda: time.time() + 3600, monotonic=time.monotonic)
    expiring = jwt(issuer, "dana")
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(docs("claude", **expiring)) as first,
        served.mcp(
            docs("claude", **jwt(issuer, "dana", expires_in_seconds=7200))
        ) as fresh,
    ):
        task = await call_tool_task(
            first, "send_message", {"to": "deployer", "message": "deploy"}
        )
        [(key, ask)] = (await until_asked(task)).input_requests.items()
        inputs = dict.fromkeys(ask["params"]["requestedSchema"]["properties"], True)
        # FastMCP's JWT clock only: the first bearer is past its exp from here.
        monkeypatch.setattr(fastmcp_jwt, "time", later)
        bearer_of = expiring["Authorization"].removeprefix("Bearer ")
        assert await app.server.auth.verify_token(bearer_of) is None
        answer = {"action": "accept", "content": inputs}
        request = UpdateTaskRequest(
            params=UpdateTaskRequestParams(
                task_id=task.task_id, input_responses={key: answer}
            )
        )
        await fresh.session.send_request(request, types.Result)
        hub = await app.resolve(Hub)

        async def answered() -> bool:
            page = await hub.list_tasks(
                DEFAULT_TENANT,
                f"default/docs@{DANA}.claude",
                TaskQuery(agent="deployer", state=TaskState.COMPLETED),
            )
            return bool(page.tasks)

        await until(answered, timeout=ENDS)
        monkeypatch.setattr(fastmcp_jwt, "time", time)  # the client polls again
        out = (await task.result()).structured_content
        record = await stored(app, out["task_id"], f"default/docs@{DANA}.claude")
    assert (out["state"], record.state) == ("completed", TaskState.COMPLETED)
    assert record.sender is not None and record.sender.username == "dana"


async def test_a_full_item_names_its_tool_by_what_is_shown(
    engine, issuer: Issuer
) -> None:
    """MCP-25, MAIL-25: an exact full item selects the only inbox of ``docs`` under
    the plain tool ``docs``, whose call reaches it; once a second person shares the
    name, each inbox's tool is named by its full address."""
    app = create_app({**config(engine), "oidc": issuer.oidc()})

    def selecting(agents: str) -> dict[str, str]:
        return {
            "Hotline-Agent": "alice",
            "Hotline-Tools": "agents",
            "Hotline-Agents": agents,
            **jwt(issuer, "erin"),
        }

    async def tools(served: Served, agents: str) -> list[str]:
        async with served.mcp(selecting(agents), mode="legacy") as client:
            return [tool.name for tool in await client.list_tools()]

    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(docs("claude", **jwt(issuer, "dana")), mode="legacy") as dana,
    ):
        alone = await tools(served, "docs@dana.claude")
        async with served.mcp(selecting("docs@dana.claude"), mode="legacy") as alice:
            sent = await alice.call_tool("docs", {"message": "hi", "wait_seconds": 0})
        assert await inbox(dana) == [sent.structured_content["task_id"]]
        async with served.mcp(docs("claude", **jwt(issuer, "erin")), mode="legacy"):
            shared = {a: await tools(served, a) for a in ("docs", "docs@dana.claude")}
    assert alone == ["docs", "cancel_task"]
    assert shared == {
        "docs": ["docs_erin_claude", "docs_dana_claude", "cancel_task"],
        "docs@dana.claude": ["docs_dana_claude", "cancel_task"],
    }
