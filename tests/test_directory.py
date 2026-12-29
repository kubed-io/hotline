"""The directory: each configured agent's card, and MCP-9's agent checks."""

from __future__ import annotations

import json
import logging
from typing import Any, ClassVar, Literal

import httpx2
import pytest
from kubed.mcp.auth import OidcSettings

from kubed.hotline.backends import (
    BACKENDS,
    Backend,
    BackendRegistry,
    HttpBackendConfig,
    TurnResult,
    discover,
)
from kubed.hotline.config import AgentEntry, MailSettings
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    AgentCapabilities,
    AgentCard,
    AgentOffline,
    AgentSkill,
    InvalidSelection,
    NotListener,
    Person,
    Selection,
    TaskState,
    UnknownAgent,
)
from kubed.hotline.hub import Directory, Inboxes
from kubed.hotline.main import create_app
from kubed.hotline.notifiers import NotifierRegistry
from tests.conftest import covering

pytestmark = pytest.mark.unit

BACKEND: dict[str, Any] = {
    "name": "main",
    "kind": "openai_responses",
    "url": "http://agents.example.com/{namespace}/{name}/responses",
}


def agent(name: str, namespace: str = "default", **more: Any) -> dict[str, Any]:
    return {
        "name": name,
        "namespace": namespace,
        "description": f"{name} in {namespace}.",
        "backend": "main",
        **more,
    }


ROSTER = [
    agent("assistant"),
    agent("reviewer", enabled=False),
    agent("assistant", "ops"),
]


async def directory(agents: list[dict[str, Any]], backend=BACKEND) -> Directory:
    return await create_app({"backends": [backend], "agents": agents}).resolve(
        Directory
    )


def addresses(cards) -> list[str]:
    return [f"{card.namespace}/{card.name}" for card in cards]


class PlainConfig(HttpBackendConfig):
    kind: Literal["plain"]


class PlainBackend(Backend[PlainConfig]):
    kind: ClassVar[str] = "plain"
    config = PlainConfig
    capabilities = AgentCapabilities(streaming=False, approvals=False)

    async def send(self, agent, task, text, *, progress=None) -> TurnResult:
        return TurnResult(state=TaskState.COMPLETED, status_message=text)


async def never(kind):
    pytest.fail("the directory must not build a backend")


async def test_cards_are_in_config_order_and_filtered() -> None:
    d = await directory(ROSTER)
    assert addresses(await d.cards(DEFAULT_TENANT)) == [
        "default/assistant",
        "ops/assistant",
    ]
    assert addresses(await d.cards(DEFAULT_TENANT, status="all")) == [
        "default/assistant",
        "default/reviewer",
        "ops/assistant",
    ]
    assert addresses(await d.cards(DEFAULT_TENANT, status="offline")) == [
        "default/reviewer"
    ]
    assert await d.cards(DEFAULT_TENANT, status="busy") == []
    assert addresses(await d.cards(DEFAULT_TENANT, kind="openai_responses")) == [
        "default/assistant",
        "ops/assistant",
    ]
    assert await d.cards(DEFAULT_TENANT, kind="nope") == []


async def test_a_card_is_dom_1s() -> None:
    d = await directory([agent("assistant")], {**BACKEND, "stream": True})
    card = await d.card(DEFAULT_TENANT, "assistant")
    assert card.title == "assistant"
    assert card.namespace == "default"
    assert card.kind == "openai_responses"
    assert card.status == "online"
    assert card.skills == [
        AgentSkill(id="default", name="assistant", description="assistant in default.")
    ]
    assert card.capabilities == AgentCapabilities(
        streaming=True, multi_turn=True, approvals=True, push_notifications=False
    )
    assert card.metadata == {"backend_streaming": True}


async def test_configured_skills_replace_the_default() -> None:
    skill = {"id": "review", "name": "Review", "description": "Reviews."}
    d = await directory([agent("assistant", title="Helper", skills=[skill])])
    card = await d.card(DEFAULT_TENANT, "assistant")
    assert card.title == "Helper"
    assert card.skills == [AgentSkill(**skill)]


async def test_streaming_is_offered_whatever_the_kind_does() -> None:
    with BACKENDS.add("plain", PlainBackend):
        app = create_app({})
        inboxes, notifiers, oidc, mail = (
            await app.resolve(Inboxes),
            await app.resolve(NotifierRegistry),
            await app.resolve(OidcSettings),
            await app.resolve(MailSettings),
        )
        registry = BackendRegistry(
            [PlainConfig(name="p", kind="plain", url="http://x.example.com")],
            [AgentEntry(name="a", description="A.", backend="p")],
            discover(),
            build=never,
        )
        card = await Directory(registry, inboxes, notifiers, oidc, mail).card(
            DEFAULT_TENANT, "a"
        )
    assert card.capabilities.streaming is True
    assert card.capabilities.approvals is False
    assert card.metadata == {}
    assert PlainBackend.capabilities.streaming is False


@pytest.mark.parametrize("backend_streams", [False, None])
async def test_a_backend_that_does_not_stream_still_offers_streaming(
    backend_streams: bool | None,
) -> None:
    """DOM-3: the card offers streaming whatever the backend does; whether it does
    is ``metadata.backend_streaming``."""
    backend = BACKEND if backend_streams is None else {**BACKEND, "stream": False}
    card = await (await directory([agent("assistant")], backend)).card(
        DEFAULT_TENANT, "assistant"
    )
    assert card.capabilities.streaming is True
    assert card.metadata == {"backend_streaming": False}


@pytest.mark.parametrize(
    ("asked", "namespace"),
    [
        ("assistant", "default"),
        ("default/assistant", "default"),
        ("ops/assistant", "ops"),
    ],
)
async def test_card_takes_an_address(asked: str, namespace: str) -> None:
    card = await (await directory(ROSTER)).card(DEFAULT_TENANT, asked)
    assert (card.namespace, card.name) == (namespace, "assistant")


@pytest.mark.parametrize("asked", ["nope", "ops/nope", "a/b/assistant", ""])
async def test_an_unknown_agent_names_the_available_ones(asked: str) -> None:
    d = await directory(ROSTER)
    with pytest.raises(UnknownAgent) as caught:
        await d.card(DEFAULT_TENANT, asked)
    assert str(caught.value) == (
        f"Unknown agent '{asked}'. Available agents: assistant, ops/assistant. "
        "Chats' inboxes take mail too. Read a2a://agents/_index.md to see them all."
    )


async def test_with_no_agent_online_none_is_available() -> None:
    d = await directory([agent("x", enabled=False)])
    with pytest.raises(UnknownAgent) as caught:
        await d.card(DEFAULT_TENANT, "y")
    assert str(caught.value).endswith(
        "Available agents: none. Chats' inboxes take mail too. "
        "Read a2a://agents/_index.md to see them all."
    )


async def test_require_refuses_an_offline_agent() -> None:
    d = await directory(ROSTER)
    with pytest.raises(AgentOffline) as caught:
        await d.require(DEFAULT_TENANT, "reviewer")
    assert str(caught.value) == "Agent 'reviewer' is currently offline."
    assert (await d.card(DEFAULT_TENANT, "reviewer")).status == "offline"
    assert (await d.require(DEFAULT_TENANT, "ops/assistant")).namespace == "ops"


async def test_a2a_agents_and_the_roster_serve_the_cards(mcp, http) -> None:
    from fastmcp import Client

    async with Client(mcp.server) as client:
        listed = json.loads(
            (await client.read_resource("a2a://agents/_index.json"))[0].text
        )
    assert [row["uri"] for row in listed] == [
        "a2a://agents/default/assistant",
        "a2a://agents/default/reviewer",
    ]
    body = (await http.get("/agents")).json()
    assert [a["name"] for a in body["agents"]] == ["assistant", "reviewer"]


async def test_a_configured_cards_accepts_are_hidden() -> None:
    from kubed.hotline.views import AgentView

    app = create_app(
        {
            "backends": [BACKEND],
            "agents": [agent("assistant", accepts="*/cluster-*")],
        }
    )
    d = await app.resolve(Directory)
    card = await d.card(DEFAULT_TENANT, "assistant")
    assert card.accepts == "*/cluster-*"
    assert "accepts" not in card.model_dump()
    assert "accepts" not in AgentView.of(card).model_dump()
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as http:
        body = (await http.get("/agents?status=all")).json()
    assert body["agents"] and "accepts" not in json.dumps(body)


# The Hotline-Agents selection (MCP-23 to MCP-25).


async def tools(d: Directory, header: str | None = None) -> list[tuple[str, str]]:
    chosen = await d.select(DEFAULT_TENANT, Selection.parse(header))
    return [(t.tool, f"{t.card.namespace}/{t.card.name}") for t in chosen]


async def test_select_every_agent_by_name() -> None:
    d = await directory([*ROSTER[:2], agent("other", "ops")])
    assert await tools(d) == [
        ("assistant", "default/assistant"),
        ("reviewer", "default/reviewer"),
        ("other", "ops/other"),
    ]


async def test_select_by_address_name_and_namespace() -> None:
    d = await directory(
        [agent("a", "x"), agent("b"), agent("c", "y"), agent("d", "y"), agent("e", "z")]
    )
    assert await tools(d, "x/a, b, y/*") == [
        ("a", "x/a"),
        ("b", "default/b"),
        ("c", "y/c"),
        ("d", "y/d"),
    ]


async def test_globs_select_configured_agents() -> None:
    d = await directory([agent("a", "x"), agent("ab", "x"), agent("a", "y")])
    assert await tools(d, "*/a") == [("x__a", "x/a"), ("y__a", "y/a")]
    assert await tools(d, "x/a*") == [("a", "x/a"), ("ab", "x/ab")]


async def test_an_item_matching_nothing_adds_nothing() -> None:
    d = await directory([agent("a"), agent("b")])
    assert await tools(d, "a, nobody, nowhere/*") == [("a", "default/a")]


async def test_an_alias_names_the_tool() -> None:
    d = await directory([agent("a", "x"), agent("b", "x")])
    assert await tools(d, "reviewer=x/a") == [("reviewer", "x/a")]


async def test_an_alias_beats_a_wildcard() -> None:
    d = await directory([agent("a", "ns"), agent("b", "ns")])
    assert await tools(d, "r=ns/a, ns/*") == [("r", "ns/a"), ("b", "ns/b")]
    assert await tools(d, "ns/*, r=ns/a") == [("r", "ns/a"), ("b", "ns/b")]


async def test_two_aliases_for_one_agent_are_refused() -> None:
    d = await directory([agent("a")])
    with pytest.raises(InvalidSelection) as caught:
        await d.select(DEFAULT_TENANT, Selection.parse("r=a, s=a"))
    assert str(caught.value) == (
        "Hotline-Agents item 2 's=a' names 'a' again as 's'; it is 'r' already."
    )


async def test_shared_names_become_namespace_name() -> None:
    d = await directory([agent("a", "x"), agent("a", "y")])
    assert await tools(d) == [("x__a", "x/a"), ("y__a", "y/a")]
    assert await tools(d, "r=x/a, y/a") == [("r", "x/a"), ("a", "y/a")]


async def test_a_shared_name_renames_only_the_agents_a_glob_gives() -> None:
    d = await directory([agent("reviewer"), agent("reviewer", "ops")])
    assert await tools(d, "reviewer, ops/*") == [
        ("reviewer", "default/reviewer"),
        ("ops__reviewer", "ops/reviewer"),
    ]
    assert await tools(d, "ops/*, reviewer") == [
        ("reviewer", "default/reviewer"),
        ("ops__reviewer", "ops/reviewer"),
    ]
    # Two exact items sharing a name are MCP-25's: refused.
    with pytest.raises(InvalidSelection):
        await d.select(DEFAULT_TENANT, Selection.parse("reviewer, ops/reviewer"))


async def test_an_inbox_appearing_leaves_an_exact_item_as_it_is() -> None:
    app = create_app({"backends": [BACKEND], "agents": [agent("reviewer")]})
    d = await app.resolve(Directory)
    scope = Selection.parse("reviewer, ops/*")
    before = [t.tool for t in await d.select(DEFAULT_TENANT, scope)]
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/reviewer")
    after = [(t.tool, t.card.kind) for t in await d.select(DEFAULT_TENANT, scope)]
    assert before == ["reviewer"]
    assert [t for t, _ in after] == ["reviewer", "ops__reviewer"]
    assert (await d.require(DEFAULT_TENANT, "reviewer", scope=scope)).kind != "inbox"


async def test_an_exact_item_decides_whatever_the_item_order() -> None:
    d = await directory([agent("assistant"), agent("x", "ops")])
    # ``ops/x`` is given by a glob and an exact item; the exact one gives its name,
    # which the alias ``x`` already takes, in either order.
    for header in ("x=assistant, ops/*, ops/x", "x=assistant, ops/x, ops/*"):
        with pytest.raises(InvalidSelection) as caught:
            await d.select(DEFAULT_TENANT, Selection.parse(header))
        assert "gives the tool name 'x'" in str(caught.value)


async def test_a_clash_with_an_alias_is_refused() -> None:
    d = await directory([agent("a", "x"), agent("b")])
    with pytest.raises(InvalidSelection) as caught:
        await d.select(DEFAULT_TENANT, Selection.parse("b=x/a, b"))
    assert str(caught.value) == (
        "Hotline-Agents item 2 'b' gives the tool name 'b', "
        "which item 1 'b=x/a' gives too."
    )


async def test_a_long_namespace_name_is_left_out_and_logged(caplog) -> None:
    x, y = "x" * 62, "y" * 62
    d = await directory([agent("a", x), agent("a", y), agent("b")])
    with caplog.at_level(logging.WARNING):
        assert await tools(d) == [("b", "default/b")]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2
    for record, ns in zip(warnings, (x, y), strict=True):
        assert record.getMessage() == (
            f"agent {ns}/a shares its name with another selected agent, "
            f"and {ns}__a is over 64 characters: give it an alias in Hotline-Agents"
        )


async def test_card_and_require_leave_out_an_agent_the_listing_does(caplog) -> None:
    x, y = "x" * 62, "y" * 62
    d = await directory([agent("a", x), agent("a", y), agent("b")])
    scope = Selection.parse("*/*")
    assert [t.tool for t in await d.select(DEFAULT_TENANT, scope)] == ["b"]
    assert addresses(await d.cards(DEFAULT_TENANT, scope=scope)) == ["default/b"]
    for door in (d.card, d.require):
        with pytest.raises(UnknownAgent):
            await door(DEFAULT_TENANT, f"{x}/a", scope=scope)
        assert (await door(DEFAULT_TENANT, "b", scope=scope)).name == "b"


async def test_cards_filters_by_namespace() -> None:
    cards = await (await directory(ROSTER)).cards(
        DEFAULT_TENANT, status="all", namespace="ops"
    )
    assert [(c.namespace, c.name) for c in cards] == [("ops", "assistant")]
    none = await (await directory(ROSTER)).cards(
        DEFAULT_TENANT, status="all", namespace="nobody"
    )
    assert none == []


async def test_cards_and_require_are_scoped() -> None:
    d = await directory([agent("a"), agent("b")])
    scope = Selection.parse("a")
    assert addresses(await d.cards(DEFAULT_TENANT, scope=scope)) == ["default/a"]
    assert (await d.require(DEFAULT_TENANT, "a", scope=scope)).name == "a"
    with pytest.raises(UnknownAgent) as caught:
        await d.require(DEFAULT_TENANT, "b", scope=scope)
    assert str(caught.value) == (
        "Unknown agent 'b'. Available agents in this session's Hotline-Agents "
        "selection: a. Read a2a://agents/_index.md to inspect."
    )
    with pytest.raises(UnknownAgent):
        await d.card(DEFAULT_TENANT, "b", scope=scope)


async def test_an_empty_match_selects_nothing() -> None:
    d = await directory([agent("a")])
    scope = Selection.parse("nobody")
    assert await d.select(DEFAULT_TENANT, scope) == []
    with pytest.raises(UnknownAgent) as caught:
        await d.require(DEFAULT_TENANT, "a", scope=scope)
    assert str(caught.value).endswith(
        "selection: none. Read a2a://agents/_index.md to inspect."
    )


async def test_inboxes_false_keeps_configured_agents_under_a_selection() -> None:
    app = create_app({"backends": [BACKEND], "agents": ROSTER})
    d = await app.resolve(Directory)
    await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/x")
    scope = Selection.parse("*/*")
    wide = await d.cards(DEFAULT_TENANT, status="all", scope=scope)
    assert "inbox" in {c.kind for c in wide}
    narrow = await d.cards(DEFAULT_TENANT, status="all", scope=scope, inboxes=False)
    assert narrow and "inbox" not in {c.kind for c in narrow}


# Inboxes (MAIL-23, DOM-1, MCP-23).


async def test_a_glob_selects_the_tenants_inboxes() -> None:
    app = create_app({"backends": [BACKEND], "agents": ROSTER})
    d, inboxes = await app.resolve(Directory), await app.resolve(Inboxes)
    for name in ("web/a", "web/b"):
        await inboxes.touch(DEFAULT_TENANT, name)

    async def chosen() -> dict[str, tuple[str, str]]:
        tools = await d.select(DEFAULT_TENANT, Selection.parse("web/*"))
        return {t.tool: (t.card.kind, t.card.status) for t in tools}

    assert await chosen() == {"a": ("inbox", "offline"), "b": ("inbox", "offline")}
    await inboxes.read(DEFAULT_TENANT, "web/a")
    assert await chosen() == {"a": ("inbox", "online"), "b": ("inbox", "offline")}


async def test_an_exact_item_reaches_a_covered_name() -> None:
    app = create_app(
        {"backends": [BACKEND], "agents": ROSTER, "notifiers": covering("jobs")}
    )
    d = await app.resolve(Directory)
    description = "An inbox; mail waits 12 hours to be read."
    assert await d.card(DEFAULT_TENANT, "jobs/x") == AgentCard(
        namespace="jobs",
        name="x",
        title="x",
        description=description,
        kind="inbox",
        status="offline",
        skills=[AgentSkill(id="mail", name="x", description=description)],
        capabilities=AgentCapabilities(
            streaming=True, multi_turn=True, approvals=False
        ),
        inbox="jobs/x",
    )
    assert [
        t.tool for t in await d.select(DEFAULT_TENANT, Selection.parse("jobs/x"))
    ] == ["x"]
    assert await d.select(DEFAULT_TENANT, Selection.parse("jobs/*")) == []


async def test_an_inbox_named_join_or_leave_is_listed_as_any_other() -> None:
    """No Hotline tool is named ``join`` or ``leave``: an inbox of either name is in
    a glob and the listing as any other."""
    app = create_app({"backends": [BACKEND], "agents": ROSTER})
    d, inboxes = await app.resolve(Directory), await app.resolve(Inboxes)
    for name in ("join", "ops/leave", "ops/x"):
        await inboxes.touch(DEFAULT_TENANT, name)
    chosen = await d.select(DEFAULT_TENANT, Selection.parse("*, ops/*"))
    assert [t.tool for t in chosen] == [
        "default__assistant",
        "reviewer",
        "ops__assistant",
        "x",
        "leave",
        "join",
    ]
    listed = addresses(await d.cards(DEFAULT_TENANT, status="all"))
    assert listed[-3:] == ["ops/x", "ops/leave", "default/join"]


async def test_inbox_cards_filter_by_namespace_and_kind() -> None:
    app = create_app({"backends": [BACKEND], "agents": ROSTER})
    d, inboxes = await app.resolve(Directory), await app.resolve(Inboxes)
    await inboxes.touch(DEFAULT_TENANT, "ops/one")
    await inboxes.read(DEFAULT_TENANT, "dev/two")
    assert addresses(await d.cards(DEFAULT_TENANT, kind="inbox", status="all")) == [
        "dev/two",
        "ops/one",
    ]
    assert addresses(await d.cards(DEFAULT_TENANT, kind="inbox")) == ["dev/two"]
    ops = await d.cards(DEFAULT_TENANT, namespace="ops", status="all")
    assert addresses(ops) == ["ops/assistant", "ops/one"]
    none = await d.cards(DEFAULT_TENANT, inboxes=False, status="all", kind="inbox")
    assert none == []


async def test_the_default_agent_counts_configured_agents_only() -> None:
    from kubed.hotline.a2a.service import A2A

    app = create_app({"backends": [BACKEND], "agents": ROSTER[:1]})
    for name in ("ops/one", "ops/two"):
        await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, name)
    a2a = await app.resolve(A2A)
    assert await a2a.default_agent(DEFAULT_TENANT) == "default/assistant"


async def test_card_require_and_select_of_an_inbox_are_per_tenant() -> None:
    app = create_app({"backends": [BACKEND], "agents": ROSTER})
    d = await app.resolve(Directory)
    await (await app.resolve(Inboxes)).touch("work", "ops/w")
    assert (await d.require("work", "ops/w")).kind == "inbox"
    for door in (d.require, d.card):
        with pytest.raises(UnknownAgent):
            await door("personal", "ops/w")
    scope = Selection.parse("*/w")
    assert [t.tool for t in await d.select("work", scope)] == ["w"]
    assert await d.select("personal", scope) == []


async def test_a_caller_with_no_sign_in_is_the_listener_beside_oidc() -> None:
    """MAIL-26, AUTH-1: stdio has no sign-in whatever the config says, so its caller
    under a covered name is the listener, as without OIDC; one signed in as someone
    else is refused."""
    from kubed.hotline.caller import Caller

    oidc = {
        "issuer": "https://id.example.com",
        "audience": "hotline",
        "jwks_uri": "https://id.example.com/jwks",
    }
    notifiers = [{**covering("jobs")[0], "listener": "6b0f"}]
    app = create_app({"oidc": oidc, "notifiers": notifiers})
    d = await app.resolve(Directory)
    stdio = Caller(agent="jobs/x@.other", tenant=DEFAULT_TENANT)
    # erin's subject part: sha256("oidc:7c1e")[:16] (STA-1).
    erin = Caller(
        agent="jobs/x@57f63da8450456fd.other",
        tenant=DEFAULT_TENANT,
        sender=Person(subject="7c1e", username="erin"),
    )
    assert (await d.own(stdio)).agent == "jobs/x"
    with pytest.raises(NotListener):
        await d.own(erin)
