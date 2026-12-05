"""The caller and the carried headers (MCP-1, MCP-2, MCP-16)."""

from __future__ import annotations

import pytest
from starlette.requests import Request

from kubed.hotline.caller import (
    CARRIED_AGENT,
    CARRIED_TASK,
    Caller,
    caller_of,
    carried,
    carried_task,
)
from kubed.hotline.domain import InvalidRequest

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
    assert Caller() == Caller(agent="anonymous", tasks="auto", tools="directory")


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
