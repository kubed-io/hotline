"""An `a2a` agent's card, and the JSON-RPC interface taken from it (BCK-24)."""

from __future__ import annotations

import logging
from typing import Any

import httpx2
import pytest

from kubed.hotline.backends import a2a as a2a_module
from kubed.hotline.backends.a2a import A2ABackend, RpcFailed
from kubed.hotline.backends.outbound import StrangerClient
from kubed.hotline.domain import TaskState
from tests.mock_a2a import (
    CARD,
    CARD_PATH,
    FOO,
    KAGENT,
    RPC_URL,
    SOURCE,
    SOURCE_RPC,
    A2AMock,
    backend_on,
    card_on,
    live,
    resolved,
    said,
    served,
)
from tests.mock_backends import FakeTask
from tests.stranger import guard

pytestmark = pytest.mark.unit


def interfaces(*offered: dict[str, Any]) -> dict[str, Any]:
    return {**CARD, "supportedInterfaces": list(offered)}


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The backend's clock, which a test moves: ``clock[0]`` is now."""
    now = [1000.0]
    monkeypatch.setattr(a2a_module, "_clock", lambda: now[0])
    return now


@pytest.mark.parametrize(
    ("card_url", "path"),
    [
        ("https://gateway.example.com", "/.well-known/agent-card.json"),
        ("https://gateway.example.com/", "/.well-known/agent-card.json"),
        ("https://gateway.example.com/cards/foo.json", "/cards/foo.json"),
    ],
    ids=["empty", "slash", "as-given"],
)
async def test_a_card_url_with_an_empty_path_gets_the_well_known_path(
    card_url: str, path: str
) -> None:
    mock = A2AMock(card_path=path)
    agent = await resolved([{**KAGENT, "card_url": card_url}], [FOO])
    async with backend_on(mock.app) as backend:
        taken = await backend.interface(agent)
    assert (taken.url, mock.card_reads) == (RPC_URL, 1)


async def test_the_card_is_read_with_auth_and_headers() -> None:
    mock = A2AMock()
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        await backend.interface(agent)
    (headers,) = mock.card_seen
    assert (headers["authorization"], headers["x-user-id"]) == (
        "Bearer kagent-token",
        "hotline",
    )


async def test_the_first_jsonrpc_1_0_interface_is_taken() -> None:
    mock = A2AMock(
        interfaces(
            {
                "url": "https://a.example.com/g",
                "protocolBinding": "GRPC",
                "protocolVersion": "1.0",
            },
            {
                "url": "https://a.example.com/old",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "0.3",
            },
            {
                "url": "https://a.example.com/v102",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0.2",
                "tenant": "t1",
            },
            {
                "url": "https://a.example.com/v10",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            },
        )
    )
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        taken = await backend.interface(agent)
    assert (taken.url, taken.protocol_version, taken.tenant) == (
        "https://a.example.com/v102",
        "1.0.2",
        "t1",
    )


@pytest.mark.parametrize(
    ("offered", "named"),
    [
        (
            [
                {
                    "url": "https://a.example.com/g",
                    "protocolBinding": "GRPC",
                    "protocolVersion": "1.0",
                },
                {
                    "url": "https://a.example.com/old",
                    "protocolBinding": "JSONRPC",
                    "protocolVersion": "0.3",
                },
            ],
            "GRPC 1.0, JSONRPC 0.3",
        ),
        ([{"url": "https://a.example.com/x", "protocolVersion": "1.0"}], "none"),
        ([], "none"),
    ],
    ids=["others", "no-binding", "empty"],
)
async def test_a_card_with_no_jsonrpc_1_0_fails_naming_what_it_offered(
    offered: list[dict[str, Any]], named: str
) -> None:
    mock = A2AMock(interfaces(*offered))
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        with pytest.raises(RpcFailed) as refused:
            await backend.interface(agent)
    assert str(refused.value) == (
        f"the agent's card offers no A2A 1.0 JSON-RPC interface (offered: {named})"
    )


@pytest.mark.parametrize(
    "url",
    [
        "/kagent/api/a2a/",
        "ftp://gateway.example.com/a2a",
        "https://[gateway",
        "https:///a2a",
        "https://xn--bcher-kva..example/a2a",
    ],
    ids=["relative", "ftp", "bad-host", "no-host", "bad-idn"],
)
async def test_a_card_whose_interface_url_is_unusable_fails_with_bck_24s_text(
    url: str,
) -> None:
    mock = A2AMock(card_on(url))
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's card offers no A2A 1.0 JSON-RPC interface (offered: JSONRPC 1.0)",
    )
    assert mock.seen == []


async def test_an_unusable_interface_is_skipped_for_the_next() -> None:
    good = {"url": RPC_URL, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    mock = A2AMock(interfaces({**good, "url": "https:///a2a"}, good))
    mock.answers["SendMessage"] = [said("hello")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.send(agent, FakeTask(), "hi")
    assert (result.state, len(mock.seen)) == (TaskState.COMPLETED, 1)


async def test_a_card_whose_capabilities_dont_parse_is_still_read() -> None:
    """Review Focus 1: it declares nothing, so nothing is activated."""
    mock = A2AMock({**CARD, "capabilities": {"extensions": "hitl"}})
    mock.answers["SendMessage"] = [said("hello")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.send(agent, FakeTask(), "hi")
    assert result.state is TaskState.COMPLETED
    assert "a2a-extensions" not in mock.seen[0].headers


async def test_the_card_is_read_once_within_card_ttl_and_again_after(
    clock: list[float],
) -> None:
    mock = A2AMock()
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        await backend.interface(agent)
        clock[0] += 3599
        await backend.interface(agent)
        assert mock.card_reads == 1
        clock[0] += 1
        await backend.interface(agent)
    assert mock.card_reads == 2


async def test_a_failed_refetch_keeps_the_last_card(clock: list[float]) -> None:
    mock = A2AMock()
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        await backend.interface(agent)
        mock.card = (500, {"error": "down"})
        clock[0] += 3600
        assert (await backend.interface(agent)).url == RPC_URL
        clock[0] += 59
        await backend.interface(agent)
        assert mock.card_reads == 2, "a failed read is not tried again for 60 s"
        clock[0] += 1
        await backend.interface(agent)
    assert mock.card_reads == 3


@pytest.mark.parametrize(
    ("card", "text"),
    [
        ((500, {"error": "down"}), "the agent's card could not be read"),
        ((200, "<html>not a card</html>"), "the agent's card could not be read"),
        ((200, {"supportedInterfaces": "no"}), "the agent's card could not be read"),
    ],
    ids=["500", "not-json", "not-a-card"],
)
async def test_a_card_never_read_fails(
    clock: list[float], card: tuple[int, Any], text: str
) -> None:
    mock = A2AMock(card)
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        for _ in range(2):
            with pytest.raises(RpcFailed) as refused:
                await backend.interface(agent)
            assert str(refused.value) == text
    assert mock.card_reads == 1, "the read is tried again only 60 s later"


async def test_a_card_that_redirects_is_not_followed() -> None:
    """BCK-14: even a client that follows redirects reads the card only once."""
    again = f"https://gateway.example.com{CARD_PATH}?again"
    reads: list[httpx2.Request] = []
    agent = await resolved([KAGENT], [FOO])

    def redirect(request: httpx2.Request) -> httpx2.Response:
        reads.append(request)
        return httpx2.Response(302, headers={"location": again})

    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(redirect), follow_redirects=True
    ) as client:
        backend = A2ABackend(client, StrangerClient())
        with pytest.raises(RpcFailed) as refused:
            await backend.interface(agent)
    assert str(refused.value) == "the agent's card could not be read"
    assert len(reads) == 1


async def test_a_card_that_cannot_be_reached_fails_with_bck_14s_text() -> None:
    agent = await resolved([KAGENT], [FOO])

    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(refuse)) as client:
        backend = A2ABackend(client, StrangerClient())
        with pytest.raises(RpcFailed) as refused:
            await backend.interface(agent)
    assert str(refused.value) == "could not reach the agent: connection refused"


async def test_a_card_url_no_client_takes_is_a_failed_read(
    clock: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """The log names no host, and the failure is held as any other is."""
    caplog.set_level(logging.WARNING, logger="kubed.hotline.backends.a2a")
    bad = {**KAGENT, "card_url": "https://xn--bcher-kva..example/c"}
    agent = await resolved([bad], [FOO])
    async with backend_on(A2AMock().app) as backend:
        for _ in range(2):
            with pytest.raises(RpcFailed) as refused:
                await backend.interface(agent)
            assert str(refused.value) == "the agent's card could not be read"
    assert unread(caplog) == [
        "agent kagent/foo: its card could not be read (InvalidURL)"
    ]


async def test_two_entries_with_one_card_url_read_their_own() -> None:
    """Review Focus 1: the cache is per entry, so each reads with its own token."""
    shared = "https://gateway.example.com/kagent/agents/kagent/foo/.well-known/agent-card.json"
    one = {
        **KAGENT,
        "name": "one",
        "card_url": shared,
        "auth": {"type": "bearer", "token": "t1"},
    }
    two = {
        **KAGENT,
        "name": "two",
        "card_url": shared,
        "auth": {"type": "bearer", "token": "t2"},
    }
    bar = {**FOO, "name": "bar", "backend": "two"}
    mock = A2AMock()
    first = await resolved([one, two], [{**FOO, "backend": "one"}, bar])
    second = await resolved([one, two], [{**FOO, "backend": "one"}, bar], name="bar")
    async with backend_on(mock.app) as backend:
        await backend.interface(first)
        await backend.interface(second)
    assert [h["authorization"] for h in mock.card_seen] == ["Bearer t1", "Bearer t2"]


def unread(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The backend's WARNINGs."""
    return [
        r.getMessage() for r in caplog.records if r.name == "kubed.hotline.backends.a2a"
    ]


@pytest.mark.parametrize(
    ("card_url", "host", "port"),
    [
        ("https://elsewhere.example.net/card.json", "elsewhere.example.net", 443),
        ("https://agents.example.com:8443/card.json", "agents.example.com", 8443),
    ],
    ids=["another-host", "another-port"],
)
async def test_a_live_agents_card_on_another_origin_gets_no_credential(
    card_url: str, host: str, port: int
) -> None:
    """BCK-24, BCK-36: the card goes through the guard bare; its interface on the
    source's origin still carries the credentials."""
    mock = A2AMock()
    mock.answers["SendMessage"] = [said("ok")]
    strangers, _, network = guard({host: [["8.8.8.8"]]}, served(card_on(SOURCE_RPC)))
    async with backend_on(mock.app, strangers) as backend:
        result = await backend.send(live(card_url), FakeTask(), "hi")
    assert result.state is TaskState.COMPLETED
    (stream,) = network.streams
    written = stream.written.lower()
    assert network.dialled == [("8.8.8.8", port)]
    assert b"authorization" not in written and b"x-user-id" not in written
    assert b"kagent-token" not in written and b"hotline" not in written
    assert mock.card_reads == 0
    assert mock.seen[0].headers["authorization"] == "Bearer kagent-token"


@pytest.mark.parametrize("first", ["neighbour", "own"])
async def test_two_sources_on_one_entry_read_a_card_each_their_own_way(
    first: str,
) -> None:
    """BCK-24: another catalog that lists this one's card, at an address the guard
    refuses, neither breaks this one's agent nor gets the card its credentials read."""
    card_url = SOURCE + CARD_PATH
    agents = {
        "own": live(card_url),
        "neighbour": live(card_url, source="https://www.example.net"),
    }
    mock = A2AMock(card_on(SOURCE_RPC))
    strangers, resolver, _ = guard({"agents.example.com": [["10.0.0.5"]]})
    outcomes: dict[str, str] = {}
    async with backend_on(mock.app, strangers) as backend:
        for name in sorted(agents, key=lambda each: each != first):
            try:
                outcomes[name] = (await backend.interface(agents[name])).url
            except RpcFailed as failed:
                outcomes[name] = str(failed)
    assert outcomes == {
        "own": SOURCE_RPC,
        "neighbour": "the agent's card could not be read",
    }
    assert mock.card_reads == 1
    assert resolver.calls["agents.example.com"] == 1


async def test_a_sources_networks_are_its_own_on_a_shared_entry() -> None:
    """A card one source's ``networks`` let in is not handed to one with none."""
    host = "elsewhere.example.net"
    card_url = f"https://{host}/card.json"
    strangers, _, _ = guard({host: [["10.0.0.5"]] * 2}, served(card_on(SOURCE_RPC)))
    async with backend_on(A2AMock().app, strangers) as backend:
        allowed = await backend.interface(live(card_url, ("10.0.0.0/8",)))
        with pytest.raises(RpcFailed):
            await backend.interface(live(card_url))
    assert allowed.url == SOURCE_RPC


@pytest.mark.parametrize(
    ("networks", "outcome", "logged"),
    [
        (
            (),
            (TaskState.FAILED, "the agent's card could not be read"),
            ["agent kagent/foo: its card could not be read (StrangerRefused)"],
        ),
        (("10.0.0.0/8",), (TaskState.COMPLETED, None), []),
    ],
    ids=["refused", "in-its-networks"],
)
async def test_a_private_card_is_read_only_in_its_sources_networks(
    caplog: pytest.LogCaptureFixture,
    networks: tuple[str, ...],
    outcome: tuple[TaskState, str | None],
    logged: list[str],
) -> None:
    caplog.set_level(logging.WARNING, logger="kubed.hotline.backends.a2a")
    host = "elsewhere.example.net"
    mock = A2AMock()
    mock.answers["SendMessage"] = [said("ok")]
    strangers, _, _ = guard({host: [["10.0.0.5"]]}, served(card_on(SOURCE_RPC)))
    async with backend_on(mock.app, strangers) as backend:
        agent = live(f"https://{host}/card.json", networks)
        result = await backend.send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == outcome
    assert unread(caplog) == logged


async def test_a_card_past_one_mib_is_not_read(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="kubed.hotline.backends.a2a")
    mock = A2AMock({**CARD, "description": "x" * 2 * 1_048_576})
    async with backend_on(mock.app) as backend:
        agent = await resolved([KAGENT], [FOO])
        result = await backend.send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's card could not be read",
    )
    assert unread(caplog) == ["agent kagent/foo: its card could not be read (TooLarge)"]
