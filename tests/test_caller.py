"""The caller and the carried headers (MCP-1, MCP-37, MCP-16)."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import quote

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from kubed.hotline.caller import (
    A2A_ANONYMOUS,
    BAD_AGENT,
    CARRIED_AGENT,
    CARRIED_AGENTS,
    CARRIED_TASK,
    CARRIED_TENANT,
    CARRIED_TOOLS,
    Caller,
    _ascii,
    a2a_caller,
    agent_of,
    caller_of,
    carried,
    carried_task,
    selection_of,
    tenant_of,
)
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    EVERY,
    InvalidRequest,
    InvalidSelection,
    Selection,
)
from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving, stored

pytestmark = pytest.mark.unit


class _Worker:
    """What ``WORKER`` holds on a worker, for ``on_worker()``: kubed-mcp's sign-in
    looks it up in a weak map, so it must take a weak reference."""


def _request(
    headers: dict[str, str] | list[tuple[str, str]] | None = None, query: str = ""
) -> Request:
    """``headers`` is a dict, or a list of pairs where a test repeats one name."""
    pairs = headers.items() if isinstance(headers, dict) else (headers or [])
    raw = [(k.lower().encode(), v.encode()) for k, v in pairs]
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/mcp",
            "headers": raw,
            "query_string": query.encode(),
        }
    )


def test_defaults() -> None:
    assert Caller(tenant=DEFAULT_TENANT) == Caller(
        agent="anonymous", tasks="auto", tools="directory", tenant=DEFAULT_TENANT
    )


def test_a_header_beats_the_query() -> None:
    request = _request({"Hotline-Agent": " alice "}, "agent=bob")
    assert caller_of(request).name == "default/alice"
    assert caller_of(_request(query="agent=bob")).name == "default/bob"


@pytest.mark.parametrize("value", ["a:b", "a b", "a\x07", "A", "a" * 65])
def test_a_bad_agent_is_refused_naming_the_header(value: str) -> None:
    with pytest.raises(InvalidRequest) as refused:
        caller_of(_request({"Hotline-Agent": value}))
    text = str(refused.value)
    # The fixed text names the header and has no place a value could have gone.
    assert text == BAD_AGENT


def test_agent_of_reads_the_header_then_the_query_then_the_default() -> None:
    request = _request({"Hotline-Agent": " alice "}, "agent=bob")
    assert agent_of(request) == "default/alice"
    assert agent_of(_request(query="agent=bob")) == "default/bob"
    assert agent_of(_request(), default="a2a") == "default/a2a"
    assert agent_of(_request()) == "default/anonymous"


def test_agent_of_with_no_request_is_the_canonical_default() -> None:
    # Off HTTP there are no request values: the default is still an address.
    assert agent_of(None) == "default/anonymous"
    assert agent_of(None, default="a2a") == "default/a2a"


@pytest.mark.parametrize("value", ["A", "a b", "a" * 65])
def test_agent_of_refuses_a_bad_agent_with_mcp_1s_text(value: str) -> None:
    with pytest.raises(InvalidRequest) as refused:
        agent_of(_request(query=f"agent={value.replace(' ', '+')}"), default="a2a")
    assert str(refused.value) == BAD_AGENT


def test_agent_of_reads_no_other_header() -> None:
    """A2A routes by its URL: the mode, the tasks flag and the selection are MCP's."""
    request = _request(
        {"Hotline-Agents": "UPPER", "Hotline-Tools": "bogus", "Hotline-Tasks": "x"},
        "agents=SECRETVAL&tools=x&tasks=y",
    )
    assert agent_of(request, default="a2a") == "default/a2a"


def test_tasks_and_tools_values() -> None:
    with pytest.raises(InvalidRequest, match=r"Hotline-Tasks must be auto or off\."):
        caller_of(_request(query="tasks=maybe"))
    with pytest.raises(
        InvalidRequest, match=r"Hotline-Tools must be directory, agents or off\."
    ):
        caller_of(_request(query="tools=on"))
    assert caller_of(_request(query="tools=agents")).tools == "agents"
    assert caller_of(_request({"Hotline-Tasks": "off"})).tasks == "off"


def test_a_live_request_ignores_carried_headers() -> None:
    request = _request({CARRIED_AGENT: "mallory"})
    assert caller_of(request).agent == "default/anonymous"


def test_carried_overwrites_and_mints() -> None:
    request = _request({"Hotline-Agent": "alice", CARRIED_AGENT: "mallory"})
    first, second = carried(request), carried(request)
    assert first[CARRIED_AGENT] == "default/alice@.other"
    assert first[CARRIED_TASK].startswith("tsk_")
    assert first[CARRIED_TASK] != second[CARRIED_TASK]


def test_the_carried_selection_is_ascii() -> None:
    # A valid selection is ASCII, so the carry is seen keeping a raw text latin-1.
    assert _ascii("ops/\u20ac,x") == "ops/%E2%82%AC,x"
    assert _ascii(None) is None


def test_a_worker_reads_the_carried_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker is simulated by setting ``WORKER`` and the snapshot kubed-mcp's
    ``request_values()`` reads, so the real ``caller_of`` path runs."""
    from kubed.mcp import request as request_module
    from kubed.mcp.container import WORKER

    headers = {
        CARRIED_AGENT: "alice",
        CARRIED_TASK: "tsk_carried",
        "hotline-agent": "mallory",
    }
    monkeypatch.setattr(request_module, "get_http_headers", lambda **_: headers)
    # Not on a worker: the carried agent is ignored, the client's header is read.
    assert caller_of().name == "default/mallory"
    assert carried_task() is None
    token = WORKER.set(_Worker())  # type: ignore[arg-type]
    try:
        assert caller_of().agent == "default/alice"
        assert carried_task() == "tsk_carried"
    finally:
        WORKER.reset(token)


def test_the_selection_header_beats_the_query() -> None:
    request = _request({"Hotline-Agents": "a"}, "agents=b")
    assert caller_of(request).agents == Selection.parse("a")
    assert caller_of(_request(query="agents=b")).agents == Selection.parse("b")
    assert caller_of(_request()).agents == EVERY


def test_the_query_form() -> None:
    request = _request(query="tools=agents&agents=x&agent=foo")
    assert caller_of(request) == Caller(
        agent="default/foo@.other",
        tools="agents",
        agents=Selection.parse("x"),
        tenant=DEFAULT_TENANT,
    )


def _items(selection: Selection) -> list[tuple[int, str]]:
    assert selection.items is not None
    return [(item.position, item.text) for item in selection.items]


TWO = [("Hotline-Agents", "ops/a"), ("Hotline-Agents", "ops/b")]
A_AND_B = [(1, "ops/a"), (2, "ops/b")]


def test_repeated_selection_headers_are_or() -> None:
    request = _request(TWO)
    assert _items(caller_of(request).agents) == A_AND_B
    assert _items(selection_of(request)) == A_AND_B


def test_repeated_selection_params_are_or() -> None:
    request = _request(query="agents=ops/a&agents=ops/b,ops/c")
    expected = [(1, "ops/a"), (2, "ops/b"), (3, "ops/c")]
    assert _items(caller_of(request).agents) == expected
    assert _items(selection_of(request)) == expected


def test_a_merged_header_is_the_same_selection() -> None:
    merged = _request({"Hotline-Agents": "ops/a, ops/b"})
    assert selection_of(merged) == selection_of(_request(TWO))
    assert caller_of(merged).agents == caller_of(_request(TWO)).agents


def test_the_header_still_beats_the_query() -> None:
    request = _request({"Hotline-Agents": "ops/a"}, "agents=ops/b")
    assert _items(selection_of(request)) == [(1, "ops/a")]
    assert _items(caller_of(request).agents) == [(1, "ops/a")]


def test_a_query_comma_may_be_encoded() -> None:
    both = selection_of(_request(query="agents=ops/a%2Cops/b"))
    assert _items(both) == A_AND_B


def test_blank_repeats_are_no_selection() -> None:
    blank = _request([("Hotline-Agents", ""), ("Hotline-Agents", "  ")])
    assert selection_of(blank) == EVERY
    assert caller_of(blank).agents == EVERY
    assert selection_of(_request(query="agents=&agents=")) == EVERY


def test_the_carry_keeps_every_repeat(monkeypatch: pytest.MonkeyPatch) -> None:
    from kubed.mcp import request as request_module
    from kubed.mcp.container import WORKER

    held = carried(_request(TWO))
    assert held[CARRIED_AGENTS] == "ops/a,ops/b"
    assert carried(_request(query="agents=ops/a&agents=ops/b"))[CARRIED_AGENTS] == (
        "ops/a,ops/b"
    )
    headers = {CARRIED_AGENTS: held[CARRIED_AGENTS]}
    monkeypatch.setattr(request_module, "get_http_headers", lambda **_: headers)
    token = WORKER.set(_Worker())  # type: ignore[arg-type]
    try:
        assert _items(selection_of()) == A_AND_B
        assert _items(caller_of().agents) == A_AND_B
    finally:
        WORKER.reset(token)


def test_selection_of_off_http_is_every() -> None:
    assert selection_of() == EVERY


def test_selection_of_reads_nothing_else() -> None:
    request = _request(
        [
            ("Hotline-Agents", "ops/a"),
            ("Hotline-Tools", "bad"),
            ("Hotline-Agent", "a/b/c"),
        ]
    )
    assert _items(selection_of(request)) == [(1, "ops/a")]
    with pytest.raises(InvalidRequest):
        caller_of(request)


def test_a_bad_selection_is_refused() -> None:
    with pytest.raises(InvalidSelection):
        caller_of(_request({"Hotline-Agents": "a:b"}))


def test_carried_keeps_the_mode_and_selection() -> None:
    held = carried(_request(query="tools=agents&agents=x"))
    assert held[CARRIED_TOOLS] == "agents"
    assert held[CARRIED_AGENTS] == "x"
    bare = carried(_request())
    assert bare[CARRIED_TOOLS] is None
    assert bare[CARRIED_AGENTS] is None


def test_a_worker_reads_the_carried_mode_and_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kubed.mcp import request as request_module
    from kubed.mcp.container import WORKER

    headers = {CARRIED_TOOLS: "agents", CARRIED_AGENTS: "x"}
    monkeypatch.setattr(request_module, "get_http_headers", lambda **_: headers)
    token = WORKER.set(_Worker())  # type: ignore[arg-type]
    try:
        caller = caller_of()
        assert caller.tools == "agents"
        assert caller.agents == Selection.parse("x")
    finally:
        WORKER.reset(token)
    # An absent carried value is the default.
    monkeypatch.setattr(request_module, "get_http_headers", lambda **_: {})
    token = WORKER.set(_Worker())  # type: ignore[arg-type]
    try:
        caller = caller_of()
        assert (caller.tools, caller.agents) == ("directory", EVERY)
    finally:
        WORKER.reset(token)
    # The plain headers are the request's, not the worker's: ignored there.
    plain = {"hotline-tools": "off", "hotline-agents": "x"}
    monkeypatch.setattr(request_module, "get_http_headers", lambda **_: plain)
    token = WORKER.set(_Worker())  # type: ignore[arg-type]
    try:
        caller = caller_of()
        assert (caller.tools, caller.agents) == ("directory", EVERY)
    finally:
        WORKER.reset(token)


def test_a_live_request_ignores_carried_mode_and_selection() -> None:
    request = _request({CARRIED_TOOLS: "agents", CARRIED_AGENTS: "x"})
    caller = caller_of(request)
    assert (caller.tools, caller.agents) == ("directory", EVERY)


def test_a_request_without_a_tenant_is_default() -> None:
    assert caller_of(_request()).tenant == "default"
    assert tenant_of(_request()) == "default"


def test_hotline_tenant_header_names_it() -> None:
    assert caller_of(_request({"Hotline-Tenant": " work "})).tenant == "work"


def test_the_query_names_it_when_there_is_no_header() -> None:
    assert caller_of(_request(query="tenant=acme")).tenant == "acme"


def test_the_tenant_header_beats_the_query() -> None:
    request = _request({"Hotline-Tenant": "work"}, "tenant=acme")
    assert caller_of(request).tenant == "work"


def test_default_named_is_default() -> None:
    assert caller_of(_request({"Hotline-Tenant": "default"})).tenant == "default"


@pytest.mark.parametrize("value", ["a:b", "a b", "A", "-a", "a" * 65])
def test_a_bad_tenant_is_refused_naming_the_header(value: str) -> None:
    text = (
        "Hotline-Tenant must be a slug: lowercase letters, digits and hyphens, "
        "at most 64 characters."
    )
    with pytest.raises(InvalidRequest) as refused:
        caller_of(_request({"Hotline-Tenant": value}))
    assert str(refused.value) == text
    with pytest.raises(InvalidRequest) as refused:
        caller_of(_request(query=f"tenant={value.replace(' ', '%20')}"))
    assert str(refused.value) == text


def test_off_http_the_tenant_is_default() -> None:
    assert caller_of().tenant == "default"
    assert tenant_of() == "default"


def test_the_carry_writes_the_validated_tenant() -> None:
    request = _request({"Hotline-Tenant": "work", CARRIED_TENANT: "mallory"})
    assert carried(request)[CARRIED_TENANT] == "work"
    assert carried(_request(query="tenant=acme"))[CARRIED_TENANT] == "acme"
    assert carried(_request())[CARRIED_TENANT] == "default"
    with pytest.raises(InvalidRequest):
        carried(_request({"Hotline-Tenant": "a:b"}))


def test_a_worker_reads_the_carried_tenant_and_a_live_request_ignores_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kubed.mcp import request as request_module
    from kubed.mcp.container import WORKER

    headers = {CARRIED_TENANT: "work", "hotline-tenant": "mallory"}
    monkeypatch.setattr(request_module, "get_http_headers", lambda **_: headers)
    # Not on a worker: the carry is the client's own, ignored.
    assert caller_of().tenant == "mallory"
    assert caller_of(_request({CARRIED_TENANT: "work"})).tenant == "default"
    token = WORKER.set(_Worker())  # type: ignore[arg-type]
    try:
        assert caller_of().tenant == "work"
        assert tenant_of() == "work"
    finally:
        WORKER.reset(token)
    # A worker with none is default; the plain header is the request's, ignored.
    plain = {"hotline-tenant": "mallory"}
    monkeypatch.setattr(request_module, "get_http_headers", lambda **_: plain)
    token = WORKER.set(_Worker())  # type: ignore[arg-type]
    try:
        assert caller_of().tenant == "default"
    finally:
        WORKER.reset(token)


def test_the_tenant_does_not_change_the_agent() -> None:
    request = _request(
        {
            "Hotline-Tenant": "work",
            "Hotline-Agent": "alice",
            "Hotline-Tasks": "off",
            "Hotline-Tools": "agents",
            "Hotline-Agents": "x",
        }
    )
    caller = caller_of(request)
    assert (caller.agent, caller.tasks, caller.tools) == (
        "default/alice@.other",
        "off",
        "agents",
    )
    assert caller.agents == Selection.parse("x")
    assert caller.tenant == "work"


def test_params_tenant_is_the_a2a_requests_own() -> None:
    assert tenant_of(_request(), params={"tenant": "work"}) == "work"
    # Blank is unset.
    assert tenant_of(_request({"Hotline-Tenant": "acme"}), params={"tenant": " "}) == (
        "acme"
    )
    assert tenant_of(_request(), params={}) == "default"
    # Agreeing with the header, or the query, is fine.
    request = _request({"Hotline-Tenant": "work"})
    assert tenant_of(request, params={"tenant": "work"}) == "work"
    assert tenant_of(_request(query="tenant=work"), params={"tenant": "work"}) == "work"


def test_params_tenant_refusals() -> None:
    with pytest.raises(InvalidRequest, match=r"tenant must be a string\."):
        tenant_of(_request(), params={"tenant": 3})
    with pytest.raises(InvalidRequest) as refused:
        tenant_of(_request(), params={"tenant": "a:b"})
    assert "a:b" not in str(refused.value)
    with pytest.raises(InvalidRequest) as refused:
        tenant_of(_request({"Hotline-Tenant": "acme"}), params={"tenant": "work"})
    assert str(refused.value) == (
        "params.tenant and Hotline-Tenant name different tenants."
    )
    with pytest.raises(InvalidRequest):
        tenant_of(_request(query="tenant=acme"), params={"tenant": "work"})


def test_a_bare_name_is_in_default() -> None:
    header = _request({"Hotline-Agent": "alice"})
    query = _request(query="agent=alice")
    for request in (header, query):
        assert caller_of(request).name == "default/alice"
        assert agent_of(request) == "default/alice"


@pytest.mark.parametrize("value", ["cluster/cluster-15", "default/alice"])
def test_a_namespaced_name_is_kept(value: str) -> None:
    header = _request({"Hotline-Agent": value})
    query = _request(query=f"agent={quote(value, safe='')}")
    for request in (header, query):
        assert caller_of(request).name == value
        assert agent_of(request) == value


def test_a_slash_in_the_query_may_be_percent_encoded() -> None:
    request = _request(query="agent=cluster%2Fcluster-15")
    assert caller_of(request).name == "cluster/cluster-15"
    assert agent_of(request) == "cluster/cluster-15"


_BAD_ADDRESSES = [
    "a/b/c",
    "/x",
    "x/",
    "x//y",
    "X/y",
    "x/Y",
    "x /y",
    "*/x",
    "x/*",
    "label:x",
    "claude:abc",
    "a:b",
    f"{'a' * 65}/x",
    f"x/{'a' * 65}",
]


@pytest.mark.parametrize("value", _BAD_ADDRESSES)
def test_a_bad_address_is_refused_naming_the_header(value: str) -> None:
    requests = [
        _request({"Hotline-Agent": value}),
        _request(query=f"agent={quote(value, safe='')}"),
    ]
    for request in requests:
        for read in (caller_of, agent_of):
            with pytest.raises(InvalidRequest) as refused:
                read(request)
            assert str(refused.value) == BAD_AGENT


def test_an_encoded_slash_in_a_header_is_refused() -> None:
    # A header is not percent-decoded: only the query may carry %2F.
    request = _request({"Hotline-Agent": "cluster%2Fx"})
    for read in (caller_of, agent_of):
        with pytest.raises(InvalidRequest) as refused:
            read(request)
        assert str(refused.value) == BAD_AGENT


def test_the_refusal_names_the_header_and_quotes_nothing() -> None:
    assert BAD_AGENT.startswith("Hotline-Agent must be a name or namespace/name")


def test_the_defaults_are_addresses() -> None:
    assert Caller(tenant=DEFAULT_TENANT).agent == "default/anonymous"
    assert agent_of(_request(), default=A2A_ANONYMOUS) == "default/a2a"
    assert agent_of(_request({"Hotline-Agent": " "}), default="a2a") == "default/a2a"
    assert caller_of().agent == "default/anonymous"
    assert caller_of(_request({"Hotline-Agent": " "})).agent == "default/anonymous"


def test_a_caller_built_by_hand_is_canonical() -> None:
    assert Caller(agent="alice", tenant=DEFAULT_TENANT).agent == "default/alice"
    assert Caller(agent="ops/x", tenant=DEFAULT_TENANT).agent == "ops/x"
    with pytest.raises(ValidationError):
        Caller(agent="a/b/c", tenant=DEFAULT_TENANT)


def test_the_carry_keeps_the_full_address() -> None:
    held = carried(_request({"Hotline-Agent": "cluster/cluster-15"}))
    assert held[CARRIED_AGENT] == "cluster/cluster-15@.other"
    assert carried(_request({"Hotline-Agent": "alice"}))[CARRIED_AGENT] == (
        "default/alice@.other"
    )


def test_a_worker_reads_a_namespaced_carried_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kubed.mcp import request as request_module
    from kubed.mcp.container import WORKER

    for carried_value, expected in (
        ("cluster/cluster-15", "cluster/cluster-15"),
        ("alice", "default/alice"),
    ):
        headers = {CARRIED_AGENT: carried_value, "hotline-agent": "mallory"}
        monkeypatch.setattr(
            request_module, "get_http_headers", lambda _h=headers, **_: _h
        )
        token = WORKER.set(_Worker())  # type: ignore[arg-type]
        try:
            assert caller_of().agent == expected
        finally:
            WORKER.reset(token)


# The caller is its identity (AUTH-3, AUTH-4, STA-1).

# SHA-256 of ``token:admin``, its first 16 hex digits (STA-1).
ADMIN_SUBJECT = "6a36bdbf412c0c4c"


@pytest.mark.parametrize(
    "value", ["docs@claude", "docs@dana.claude", "default/docs@.claude"]
)
def test_a_full_address_in_hotline_agent_is_a_bad_header(value: str) -> None:
    """MAIL-25: a caller gives its own name plain."""
    for request in (
        _request({"Hotline-Agent": value}),
        _request(query=f"agent={quote(value, safe='')}"),
    ):
        with pytest.raises(InvalidRequest) as refused:
            caller_of(request)
        assert str(refused.value) == BAD_AGENT


async def test_a_client_header_with_dots_is_a_slug(engine) -> None:
    """Review Focus 3: ``Hotline-Client: my.app_x`` is the client ``my-app-x``, and
    one kubed-mcp refuses is ``other``; neither refuses the request (AUTH-4)."""
    app = create_app(config(engine))
    callers = []
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        for client, identity in (
            ("my.app_x", "default/tester@.my-app-x"),
            ("My App!", "default/tester@.other"),
        ):
            async with served.mcp({"Hotline-Client": client}, mode="legacy") as c:
                sent = await c.call_tool(
                    "send_message", {"to": "assistant", "message": "hi"}
                )
            out = sent.structured_content
            callers.append(
                ((await stored(app, out["task_id"], identity)).caller, out["state"])
            )
    assert callers == [
        ("default/tester@.my-app-x", "completed"),
        ("default/tester@.other", "completed"),
    ]


def test_a_no_name_is_plain(monkeypatch: pytest.MonkeyPatch) -> None:
    """A no name is one caller whatever its subject and client (AUTH-3); a name
    signed in as the token's admin is its identity."""
    from kubed.mcp import auth
    from kubed.mcp.auth import Principal

    monkeypatch.setattr(auth, "principal", lambda: Principal("token", "admin"))
    anonymous, a2a, docs = (
        caller_of(_request()),
        a2a_caller(_request()),
        caller_of(_request({"Hotline-Agent": "docs"})),
    )
    assert (anonymous.agent, anonymous.named) == ("default/anonymous", False)
    assert (a2a.agent, a2a.client, a2a.named) == ("default/a2a", "a2a", False)
    assert (docs.agent, docs.name, docs.subject) == (
        f"default/docs@{ADMIN_SUBJECT}.other",
        "default/docs",
        ADMIN_SUBJECT,
    )
    assert a2a_caller(_request({"Hotline-Agent": "docs"})).agent == (
        f"default/docs@{ADMIN_SUBJECT}.a2a"
    )


def test_a_worker_reads_the_carried_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker reads the identity the carry holds; a carried value that is neither
    an identity nor an address is refused."""
    from kubed.mcp import request as request_module
    from kubed.mcp.container import WORKER

    for value, expected in (
        (f"default/alice@{ADMIN_SUBJECT}.claude", None),
        ("docs@claude", BAD_AGENT),
    ):
        headers = {CARRIED_AGENT: value}
        monkeypatch.setattr(
            request_module, "get_http_headers", lambda _h=headers, **_: _h
        )
        token = WORKER.set(_Worker())  # type: ignore[arg-type]
        try:
            if expected is None:
                caller = caller_of()
                assert (caller.agent, caller.client, caller.subject) == (
                    value,
                    "claude",
                    ADMIN_SUBJECT,
                )
            else:
                with pytest.raises(InvalidRequest, match=re.escape(expected)):
                    caller_of()
        finally:
            WORKER.reset(token)
