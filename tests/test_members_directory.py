"""Members in the directory, ``list_agents`` and ``GET /agents`` (MBR-1, MBR-18,
HTTP-2)."""

from __future__ import annotations

import httpx2
import pytest

from kubed.hotline.a2a.service import A2A
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    AgentOffline,
    Heartbeat,
    Joined,
    MemberRecord,
    Registration,
    Selection,
    SendRequest,
    TaskQuery,
    UnknownAgent,
    hash_token,
    new_id,
    utc_now,
)
from kubed.hotline.hub import Directory, Hub, MemberRecords, Members, TaskRecords
from kubed.hotline.main import create_app
from tests.conftest import AGENTS, BACKENDS

pytestmark = pytest.mark.unit

LABELS = {"role": "code", "a": "b=c"}


@pytest.fixture
async def directory(app) -> Directory:
    return await app.resolve(Directory)


@pytest.fixture
async def service(app) -> Members:
    return await app.resolve(Members)


async def join(
    service: Members, name: str = "x", namespace: str = "ops", **kw
) -> Joined:
    return await service.register(
        DEFAULT_TENANT,
        Registration(namespace=namespace, name=name, labels=LABELS, **kw),
    )


def names(cards) -> list[str]:
    return [f"{c.namespace}/{c.name}" for c in cards]


async def test_a_member_is_listed_with_its_labels_and_status(
    directory, service
) -> None:
    joined = await join(service)
    cards = await directory.cards(DEFAULT_TENANT, status="all")
    assert names(cards) == ["default/assistant", "default/reviewer", "ops/x"]
    member = cards[-1]
    assert member.kind == "member"
    assert member.status == "online"
    assert member.labels == LABELS
    assert member.title == "x"
    assert [s.id for s in member.skills] == ["mail"]
    assert member.capabilities.streaming is False
    assert cards[0].labels == {}
    await service.leave(DEFAULT_TENANT, joined.member_key, joined.member_token)
    assert (await directory.cards(DEFAULT_TENANT, status="all"))[-1].status == "offline"
    assert names(await directory.cards(DEFAULT_TENANT)) == ["default/assistant"]


async def stray(app, name: str = "assistant") -> str:
    """A member record under a configured agent's address, as a direct-mode join that
    did not load the server's config writes it."""
    records = await app.resolve(MemberRecords)
    key = new_id("mbr")
    now = utc_now()
    record = MemberRecord(
        tenant=DEFAULT_TENANT,
        member_key=key,
        namespace="default",
        name=name,
        token_hash=hash_token("mtk_x"),
        joined=True,
        created_at=now,
        updated_at=now,
    )
    await records.write(record)
    await records.claim_name(DEFAULT_TENANT, "default", name, key)
    await records.set_presence(
        DEFAULT_TENANT, key, record.token_hash, 60, takeover=True
    )
    await records.index(DEFAULT_TENANT, key)
    return key


async def test_a_configured_agent_wins_over_a_member_record_at_its_address(
    app, directory, client
) -> None:
    await stray(app)
    cards = await directory.cards(DEFAULT_TENANT, status="all")
    assert names(cards) == ["default/assistant", "default/reviewer"]
    assert {c.kind for c in cards} != {"member"}
    assert (await directory.card(DEFAULT_TENANT, "assistant")).kind != "member"
    assert (await directory.require(DEFAULT_TENANT, "assistant")).kind != "member"
    listed = (await client.get("/agents")).json()["agents"]
    assert [a["name"] for a in listed].count("assistant") == 1
    assert next(a for a in listed if a["name"] == "assistant")["kind"] != "member"


async def test_a_busy_member_is_busy(directory, service) -> None:
    joined = await join(service)
    await service.heartbeat(
        DEFAULT_TENANT, joined.member_key, joined.member_token, Heartbeat(status="busy")
    )
    assert names(await directory.cards(DEFAULT_TENANT, status="busy")) == ["ops/x"]


async def test_members_follow_the_configured_agents_newest_first(
    directory, service
) -> None:
    await join(service, "one")
    await join(service, "two", "dev")
    assert names(await directory.cards(DEFAULT_TENANT, status="all"))[2:] == [
        "dev/two",
        "ops/one",
    ]


async def test_namespace_and_kind_filters(directory, service) -> None:
    await join(service, "one")
    await join(service, "two", "dev")
    assert names(await directory.cards(DEFAULT_TENANT, namespace="ops")) == ["ops/one"]
    assert names(await directory.cards(DEFAULT_TENANT, kind="member")) == [
        "dev/two",
        "ops/one",
    ]
    assert names(await directory.cards(DEFAULT_TENANT, kind="openai_responses")) == [
        "default/assistant"
    ]
    assert (
        names(
            await directory.cards(
                DEFAULT_TENANT, members=False, status="all", kind="member"
            )
        )
        == []
    )


async def test_labels_in_the_directory_match_every_pair(directory, service) -> None:
    await join(service)
    assert names(await directory.cards(DEFAULT_TENANT, labels={"role": "code"})) == [
        "ops/x"
    ]
    assert names(
        await directory.cards(DEFAULT_TENANT, labels={"role": "code", "a": "b=c"})
    ) == ["ops/x"]
    assert (
        await directory.cards(DEFAULT_TENANT, labels={"role": "code", "a": "z"}) == []
    )


@pytest.fixture
async def client(app) -> httpx2.AsyncClient:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("label=role=code", True),
        ("label=role=code&label=a=b=c", True),
        ("label=role=review", False),
    ],
)
async def test_label_filter_pairs(client, service, query, found) -> None:
    await join(service)
    body = (await client.get(f"/agents?{query}")).json()
    assert [a["name"] for a in body["agents"]] == (["x"] if found else [])


@pytest.mark.parametrize(
    "query", ["label=x", "label==v", "label=", "label=a=1&label=a=2"]
)
async def test_a_malformed_label_filter_is_a_400_quoting_nothing(
    client, service, query
) -> None:
    await join(service)
    response = await client.get(f"/agents?{query}")
    assert response.status_code == 400
    body = response.json()
    assert body == {"error": "invalid_request", "detail": "label must be KEY=VALUE."}


async def test_a_label_filter_never_quotes_what_was_sent(client) -> None:
    response = await client.get("/agents?label=sekret-key")
    assert "sekret" not in response.text


async def test_get_agents_shows_labels_and_kind(client, service) -> None:
    await join(service)
    agents = (await client.get("/agents")).json()["agents"]
    by_name = {a["name"]: a for a in agents}
    assert by_name["x"]["kind"] == "member"
    assert by_name["x"]["labels"] == LABELS
    assert by_name["assistant"]["labels"] == {}
    assert "metadata" not in by_name["x"]


async def test_card_and_require_find_a_member_without_listing(
    directory, service, asked
) -> None:
    await join(service)
    asked.clear()
    assert (await directory.require(DEFAULT_TENANT, "assistant")).name == "assistant"
    assert asked == []
    card = await directory.require(DEFAULT_TENANT, "ops/x")
    assert card.kind == "member"
    prefixes = [
        (call, (key[0] if isinstance(key, list) else key).split(":")[2])
        for call, key in asked
    ]
    assert prefixes == [("get", "name"), ("get", "member"), ("get_many", "presence")]


async def test_require_an_offline_member_takes_mail_and_an_unknown_one_is_unknown(
    directory, service
) -> None:
    joined = await join(service)
    await service.leave(DEFAULT_TENANT, joined.member_key, joined.member_token)
    card = await directory.require(DEFAULT_TENANT, "ops/x")
    assert (card.kind, card.status) == ("member", "offline")
    with pytest.raises(UnknownAgent):
        await directory.require(DEFAULT_TENANT, "ops/nobody")


async def test_require_a_disabled_configured_agent_is_still_offline(
    directory,
) -> None:
    with pytest.raises(AgentOffline):
        await directory.require(DEFAULT_TENANT, "reviewer")


async def test_an_open_name_nobody_holds_has_a_synthesized_card(state) -> None:
    app = state(members={"namespaces": [{"name": "open", "mailbox": "open"}]})
    directory = await app.resolve(Directory)
    card = await directory.require(DEFAULT_TENANT, "open/ghost")
    assert (card.kind, card.status, card.labels) == ("member", "offline", {})
    assert (card.namespace, card.name) == ("open", "ghost")
    assert [s.id for s in card.skills] == ["mail"]
    # Nothing lists it: it is not a member.
    assert "open/ghost" not in names(
        await directory.cards(DEFAULT_TENANT, status="all")
    )
    with pytest.raises(UnknownAgent):
        await directory.require(DEFAULT_TENANT, "ops/ghost")


async def test_a_scope_with_items_reaches_configured_agents_only(
    directory, service
) -> None:
    await join(service)
    scope = Selection.parse("ops/*")
    assert await directory.cards(DEFAULT_TENANT, status="all", scope=scope) == []
    assert await directory.select(DEFAULT_TENANT, scope) == []
    with pytest.raises(UnknownAgent):
        await directory.card(DEFAULT_TENANT, "ops/x", scope=scope)
    assert (await directory.card(DEFAULT_TENANT, "ops/x")).kind == "member"


async def test_the_default_agent_still_counts_configured_agents_only(
    service,
) -> None:
    app = create_app({"backends": BACKENDS, "agents": AGENTS[:1]})
    service = await app.resolve(Members)
    await join(service, "one")
    await join(service, "two")
    assert (
        await (await app.resolve(A2A)).default_agent(DEFAULT_TENANT)
        == "default/assistant"
    )


async def test_a_send_to_a_member_is_mail_not_a_refusal(app, hub: Hub, service) -> None:
    joined = await join(service)
    accepted = await hub.accept(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="hi")
    )
    assert accepted.mail
    assert accepted.record.box == joined.member_key
    records = await app.resolve(TaskRecords)
    tasks = (
        await records.list(DEFAULT_TENANT, "alice", TaskQuery(agent="ops/x"))
    ).tasks
    assert [t.task_id for t in tasks] == [accepted.record.task_id]
    assert (
        await records.list(DEFAULT_TENANT, "alice", TaskQuery(agent="assistant"))
    ).tasks == []


async def test_list_agents_over_mcp_shows_a_member(app, service) -> None:
    await join(service)
    result = await app.server.call_tool("list_agents", {})
    member = next(a for a in result.structured_content["agents"] if a["name"] == "x")
    assert member["kind"] == "member"
    assert member["labels"] == LABELS


# --- Tenants (TNT-4) ---


async def test_a_tenants_directory_lists_its_own_members_and_the_configured_agents(
    directory, service
) -> None:
    await service.register("work", Registration(namespace="ops", name="w"))
    await service.register("personal", Registration(namespace="ops", name="p"))
    assert names(await directory.cards("work", status="all")) == [
        "default/assistant",
        "default/reviewer",
        "ops/w",
    ]
    assert names(await directory.cards("personal", status="all")) == [
        "default/assistant",
        "default/reviewer",
        "ops/p",
    ]
    assert names(await directory.cards("acme", status="all")) == [
        "default/assistant",
        "default/reviewer",
    ]


async def test_unknown_names_only_its_own_tenants_agents(directory, service) -> None:
    await service.register("personal", Registration(namespace="ops", name="p"))
    await service.register("work", Registration(namespace="ops", name="w"))
    refused = await directory.unknown("work", "ghost", Selection.parse(None))
    assert "ops/p" not in str(refused)
    assert "assistant" in str(refused)


async def test_card_require_and_select_are_per_tenant(directory, service) -> None:
    await service.register("work", Registration(namespace="ops", name="w"))
    assert (await directory.require("work", "ops/w")).kind == "member"
    with pytest.raises(UnknownAgent):
        await directory.require("personal", "ops/w")
    with pytest.raises(UnknownAgent):
        await directory.card("personal", "ops/w")
    tools = await directory.select("personal", Selection.parse(None))
    assert [t.tool for t in tools] == ["assistant", "reviewer"]
