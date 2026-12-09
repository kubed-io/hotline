"""Members in the directory, ``a2a://agents`` and ``GET /agents`` (MBR-1, MBR-18,
HTTP-2)."""

from __future__ import annotations

import httpx2
import pytest

from kubed.hotline.a2a.service import A2A
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    EVERY,
    AgentOffline,
    Heartbeat,
    InvalidSelection,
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
from kubed.hotline.domain.selection import SHAPE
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
    # The wake is read with the presence, in one call each, so the card shows it.
    assert prefixes == [
        ("get", "name"),
        ("get", "member"),
        ("get_many", "presence"),
        ("get_many", "wake"),
    ]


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


async def test_a_scope_with_items_reaches_members(directory, service) -> None:
    await join(service)
    scope = Selection.parse("ops/*")
    assert names(await directory.cards(DEFAULT_TENANT, status="all", scope=scope)) == [
        "ops/x"
    ]
    assert [t.tool for t in await directory.select(DEFAULT_TENANT, scope)] == ["x"]
    assert (await directory.card(DEFAULT_TENANT, "ops/x", scope=scope)).kind == "member"


def tool_pairs(chosen) -> list[tuple[str, str]]:
    return [(t.tool, f"{t.card.namespace}/{t.card.name}") for t in chosen]


async def test_a_glob_selects_members_after_the_configured_agents(
    directory, service
) -> None:
    await join(service, "cluster-15", "cluster")
    await join(service, "cluster-16", "cluster")
    await join(service, "x", "ops")
    chosen = await directory.select(DEFAULT_TENANT, Selection.parse("*/cluster-*"))
    assert [t.tool for t in chosen] == ["cluster-16", "cluster-15"]
    mixed = await directory.select(
        DEFAULT_TENANT, Selection.parse("assistant, */cluster-*")
    )
    assert [t.tool for t in mixed] == ["assistant", "cluster-16", "cluster-15"]


async def test_a_label_item_selects_members(directory, service) -> None:
    for name, namespace, team in (
        ("cluster-15", "cluster", "party"),
        ("x", "ops", "party"),
        ("y", "ops", "ops"),
    ):
        await service.register(
            DEFAULT_TENANT,
            Registration(namespace=namespace, name=name, labels={"team": team}),
        )

    async def picked(text: str) -> list[str]:
        scope = Selection.parse(text)
        return sorted(t.tool for t in await directory.select(DEFAULT_TENANT, scope))

    assert await picked("label:team=party") == ["cluster-15", "x"]
    assert await picked("label:team") == ["cluster-15", "x", "y"]
    assert await picked("*/cluster-*;label:team=party") == ["cluster-15"]
    # A configured agent has no labels.
    assert "assistant" not in await picked("label:team")


async def test_a_member_is_selected_whatever_its_presence(directory, service) -> None:
    joined = await join(service)
    await service.leave(DEFAULT_TENANT, joined.member_key, joined.member_token)
    scope = Selection.parse("ops/x")
    (chosen,) = await directory.select(DEFAULT_TENANT, scope)
    assert (chosen.tool, chosen.card.status) == ("x", "offline")
    assert await directory.cards(DEFAULT_TENANT, scope=scope) == []
    assert names(await directory.cards(DEFAULT_TENANT, status="all", scope=scope)) == [
        "ops/x"
    ]
    assert (await directory.require(DEFAULT_TENANT, "ops/x", scope=scope)).kind == (
        "member"
    )


async def test_an_exact_item_selects_an_open_name(state) -> None:
    app = state(members={"namespaces": [{"name": "open", "mailbox": "open"}]})
    directory = await app.resolve(Directory)
    scope = Selection.parse("open/future")
    (chosen,) = await directory.select(DEFAULT_TENANT, scope)
    assert (chosen.tool, chosen.card.kind, chosen.card.status) == (
        "future",
        "member",
        "offline",
    )
    for text in ("open/*", "label:team", "*/*"):
        wide = Selection.parse(text)
        assert "open/future" not in names(
            await directory.cards(DEFAULT_TENANT, status="all", scope=wide)
        )
    assert (
        await directory.require(DEFAULT_TENANT, "open/future", scope=scope)
    ).name == "future"


async def test_with_no_selection_no_member_is_a_tool(directory, service) -> None:
    await join(service)
    assert [t.tool for t in await directory.select(DEFAULT_TENANT, EVERY)] == [
        "assistant",
        "reviewer",
    ]
    # *every* agent, written out, does reach the members.
    chosen = await directory.select(DEFAULT_TENANT, Selection.parse("*/*"))
    assert [t.tool for t in chosen] == ["assistant", "reviewer", "x"]


async def test_a_glob_clash_renames_the_member_not_refuses(directory, service) -> None:
    await join(service)
    for text in ("x=assistant, ops/*", "x=assistant, label:role=code"):
        chosen = await directory.select(DEFAULT_TENANT, Selection.parse(text))
        assert tool_pairs(chosen) == [
            ("x", "default/assistant"),
            ("ops__x", "ops/x"),
        ]


async def test_two_exact_items_that_clash_are_still_refused(directory, service) -> None:
    await join(service)
    with pytest.raises(InvalidSelection) as refused:
        await directory.select(DEFAULT_TENANT, Selection.parse("x=assistant, ops/x"))
    assert str(refused.value) == (
        "Hotline-Agents item 2 'ops/x' gives the tool name 'x', which item 1 "
        "'x=assistant' gives too."
    )


async def test_an_agent_outside_the_selection_reads_as_a_ghost(
    directory, service
) -> None:
    await join(service)
    await join(service, "cluster-15", "cluster")
    scope = Selection.parse("*/cluster-*")
    texts = []
    for asked in ("ops/x", "ops/ghost"):
        with pytest.raises(UnknownAgent) as refused:
            await directory.require(DEFAULT_TENANT, asked, scope=scope)
        texts.append(str(refused.value).replace(asked, "<to>"))
    assert texts[0] == texts[1]
    assert texts[0].endswith(
        "selection: cluster/cluster-15. Read a2a://agents/_index.md to inspect."
    )


async def test_a_selection_is_per_tenant_for_members(directory, service) -> None:
    await service.register("work", Registration(namespace="ops", name="w"))
    scope = Selection.parse("*/*")
    assert [t.tool for t in await directory.select("work", scope)][-1] == "w"
    assert "w" not in [t.tool for t in await directory.select(DEFAULT_TENANT, scope)]
    with pytest.raises(UnknownAgent):
        await directory.card(DEFAULT_TENANT, "ops/w", scope=scope)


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


async def test_a2a_agents_shows_a_member(app, service) -> None:
    import json

    from fastmcp import Client

    await join(service)
    async with Client(app.server) as client:
        rows = json.loads(
            (await client.read_resource("a2a://agents/_index.json"))[0].text
        )
    member = next(r for r in rows if r["uri"].endswith("/x"))
    assert member["_meta"]["io.kubed.hotline/kind"] == "member"
    assert member["_meta"]["io.kubed.hotline/labels"] == LABELS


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


# --- GET /agents takes the selection (HTTP-2, MCP-23) ---


async def listed(client, query: str = "", **kw) -> list[str]:
    response = await client.get(f"/agents?{query}", **kw)
    assert response.status_code == 200, response.text
    return [f"{a['namespace']}/{a['name']}" for a in response.json()["agents"]]


async def test_get_agents_takes_a_selection(client, service) -> None:
    await join(service, "cluster-a", "ops")
    await join(service, "cluster-b", "dev")
    await join(service, "other", "ops")
    await service.register(
        DEFAULT_TENANT,
        Registration(namespace="ops", name="party", labels={"team": "party"}),
    )
    assert sorted(await listed(client, "agents=*/cluster-*")) == [
        "dev/cluster-b",
        "ops/cluster-a",
    ]
    assert await listed(client, "agents=label:team=party") == ["ops/party"]


async def test_get_agents_repeats_are_or(client, service) -> None:
    await join(service)
    assert sorted(await listed(client, "agents=assistant&agents=ops/x")) == [
        "default/assistant",
        "ops/x",
    ]


async def test_get_agents_reads_the_header_first(client, service) -> None:
    await join(service)
    found = await listed(
        client, "agents=assistant", headers={"Hotline-Agents": "ops/x"}
    )
    assert found == ["ops/x"]


async def test_get_agents_ands_label_with_the_selection(client, service) -> None:
    await join(service, "a", "ops")
    await service.register(
        DEFAULT_TENANT,
        Registration(namespace="ops", name="b", labels={"team": "party"}),
    )
    await service.register(
        DEFAULT_TENANT,
        Registration(namespace="dev", name="c", labels={"team": "party"}),
    )
    assert sorted(await listed(client, "agents=*/*&label=team=party")) == [
        "dev/c",
        "ops/b",
    ]
    assert await listed(client, "agents=*/*&label=team=party&namespace=dev") == [
        "dev/c"
    ]
    assert await listed(client, "agents=*/*&label=team=party&status=offline") == []


async def test_get_agents_decodes_a_label_value(client, service) -> None:
    await service.register(
        DEFAULT_TENANT,
        Registration(namespace="ops", name="t", labels={"topic": "a,b"}),
    )
    assert await listed(client, "agents=label:topic=a%252Cb") == ["ops/t"]
    found = await listed(client, headers={"Hotline-Agents": "label:topic=a%2Cb"})
    assert found == ["ops/t"]


@pytest.mark.parametrize(
    ("query", "detail"),
    [
        ("agents=Bad", "Hotline-Agents item 1 'Bad' " + SHAPE),
        ("agents=x=assistant,ops/x", None),
        ("agents=label:k=%25zz", None),
    ],
)
async def test_a_bad_selection_is_a_400_with_mcp_23s_text(
    client, service, query, detail
) -> None:
    await join(service)
    response = await client.get(f"/agents?{query}")
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "invalid_request"
    if detail:
        assert body["detail"] == detail
    else:
        assert body["detail"].startswith("Hotline-Agents")


async def test_get_agents_selection_is_the_tenants(client, service) -> None:
    await service.register("work", Registration(namespace="ops", name="w"))
    await service.register("personal", Registration(namespace="ops", name="p"))
    assert sorted(await listed(client, "agents=*/*&tenant=work")) == [
        "default/assistant",
        "default/reviewer",
        "ops/w",
    ]
