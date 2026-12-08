"""The caller and the carried headers (MCP-1, MCP-2, MCP-16)."""

from __future__ import annotations

import pytest
from starlette.requests import Request

from kubed.hotline.caller import (
    CARRIED_AGENT,
    CARRIED_AGENTS,
    CARRIED_TASK,
    CARRIED_TENANT,
    CARRIED_TOOLS,
    Caller,
    agent_of,
    caller_of,
    carried,
    carried_task,
    tenant_of,
)
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    EVERY,
    InvalidRequest,
    InvalidSelection,
    Selection,
)

pytestmark = pytest.mark.unit


def _request(headers: dict[str, str] | None = None, query: str = "") -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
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
    assert caller_of(request).agent == "alice"
    assert caller_of(_request(query="agent=bob")).agent == "bob"


@pytest.mark.parametrize("value", ["a:b", "a b", "a\x07", "A", "a" * 65])
def test_a_bad_agent_is_refused_naming_the_header(value: str) -> None:
    with pytest.raises(InvalidRequest) as refused:
        caller_of(_request({"Hotline-Agent": value}))
    text = str(refused.value)
    # The fixed text names the header and has no place a value could have gone.
    assert text == (
        "Hotline-Agent must be a slug: lowercase letters, digits and hyphens, "
        "at most 64 characters."
    )


def test_agent_of_reads_the_header_then_the_query_then_the_default() -> None:
    assert agent_of(_request({"Hotline-Agent": " alice "}, "agent=bob")) == "alice"
    assert agent_of(_request(query="agent=bob")) == "bob"
    assert agent_of(_request(), default="a2a") == "a2a"
    assert agent_of(_request()) == "anonymous"


@pytest.mark.parametrize("value", ["A", "a b", "a" * 65])
def test_agent_of_refuses_a_bad_agent_with_mcp_1s_text(value: str) -> None:
    with pytest.raises(InvalidRequest) as refused:
        agent_of(_request(query=f"agent={value.replace(' ', '+')}"), default="a2a")
    assert str(refused.value) == (
        "Hotline-Agent must be a slug: lowercase letters, digits and hyphens, "
        "at most 64 characters."
    )


def test_agent_of_reads_no_other_header() -> None:
    """A2A routes by its URL: the mode, the tasks flag and the selection are MCP's."""
    request = _request(
        {"Hotline-Agents": "UPPER", "Hotline-Tools": "bogus", "Hotline-Tasks": "x"},
        "agents=SECRETVAL&tools=x&tasks=y",
    )
    assert agent_of(request, default="a2a") == "a2a"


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
    assert caller_of(request).agent == "anonymous"


def test_carried_overwrites_and_mints() -> None:
    request = _request({"Hotline-Agent": "alice", CARRIED_AGENT: "mallory"})
    first, second = carried(request), carried(request)
    assert first[CARRIED_AGENT] == "alice"
    assert first[CARRIED_TASK].startswith("tsk_")
    assert first[CARRIED_TASK] != second[CARRIED_TASK]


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
    assert caller_of().agent == "mallory"
    assert carried_task() is None
    token = WORKER.set(object())  # type: ignore[arg-type]
    try:
        assert caller_of().agent == "alice"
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
        agent="foo",
        tools="agents",
        agents=Selection.parse("x"),
        tenant=DEFAULT_TENANT,
    )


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
    token = WORKER.set(object())  # type: ignore[arg-type]
    try:
        caller = caller_of()
        assert caller.tools == "agents"
        assert caller.agents == Selection.parse("x")
    finally:
        WORKER.reset(token)
    # An absent carried value is the default.
    monkeypatch.setattr(request_module, "get_http_headers", lambda **_: {})
    token = WORKER.set(object())  # type: ignore[arg-type]
    try:
        caller = caller_of()
        assert (caller.tools, caller.agents) == ("directory", EVERY)
    finally:
        WORKER.reset(token)
    # The plain headers are the request's, not the worker's: ignored there.
    plain = {"hotline-tools": "off", "hotline-agents": "x"}
    monkeypatch.setattr(request_module, "get_http_headers", lambda **_: plain)
    token = WORKER.set(object())  # type: ignore[arg-type]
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
    token = WORKER.set(object())  # type: ignore[arg-type]
    try:
        assert caller_of().tenant == "work"
        assert tenant_of() == "work"
    finally:
        WORKER.reset(token)
    # A worker with none is default; the plain header is the request's, ignored.
    plain = {"hotline-tenant": "mallory"}
    monkeypatch.setattr(request_module, "get_http_headers", lambda **_: plain)
    token = WORKER.set(object())  # type: ignore[arg-type]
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
    assert (caller.agent, caller.tasks, caller.tools) == ("alice", "off", "agents")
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
