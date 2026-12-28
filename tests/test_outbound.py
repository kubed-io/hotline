"""The outbound guard (BCK-36, BCK-37): when a credential may go, and which address may be
reached."""

from __future__ import annotations

import inspect
import logging
import socket
import ssl
import time
from collections.abc import Sequence
from ipaddress import ip_address, ip_network
from typing import Any

import anyio
import httpcore2
import httpx2
import pytest

from kubed.hotline.backends.outbound import (
    NO_ADDRESS,
    NOT_HTTPS,
    NOT_PUBLIC,
    REDIRECT,
    USERINFO,
    StrangerClient,
    StrangerRefused,
    carries_credentials,
    origin_of,
    refusal_of,
)
from kubed.hotline.main import create_app
from tests.stranger import FakeNetwork, FakeResolver, guard

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("url", ["HTTPS://Example.com:443/x", "HTTPS://EXAMPLE.COM/"])
def test_the_same_origin_carries_credentials(url: str) -> None:
    assert carries_credentials(url, [origin_of("https://example.com/")])


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/",
        "https://example.com:8443/",
        "https://example.com:0/",
        "https://example.com.example.net/",
        "https://example.com@evil.example/",
        "https://Example.com./",
    ],
)
def test_another_origin_carries_none(url: str) -> None:
    assert not carries_credentials(url, [origin_of("https://example.com/")])


def test_an_origin_is_where_the_request_goes() -> None:
    assert origin_of("https://example.com@evil.example/").host == "evil.example"
    assert origin_of("ftp://example.com/").port is None


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "100.64.0.1",
        "224.0.0.1",
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fe80::1%eth0",
        "fc00::1",
        "fec0::1",
        "::ffff:10.0.0.1",
        "::10.0.0.1",
        "64:ff9b::a9fe:a9fe",
        "64:ff9b:1::a00:1",
        "2002:a00:1::1",
        "2001::1",
    ],
)
def test_refusal_of_refuses_what_is_not_public(address: str) -> None:
    reason = refusal_of(ip_address(address))
    assert reason == NOT_PUBLIC
    assert address not in reason


# The last two are `is_reserved` in `ipaddress` (it reserves `::/8`), so they pass only
# because their IPv4 address is judged first.
@pytest.mark.parametrize(
    "address", ["8.8.8.8", "2606:4700::1111", "64:ff9b::808:808", "::8.8.8.8"]
)
def test_refusal_of_passes_a_public_address(address: str) -> None:
    assert refusal_of(ip_address(address)) is None


def test_an_allowed_network_passes_only_itself() -> None:
    tens = [ip_network("10.0.0.0/8")]
    assert refusal_of(ip_address("10.0.0.1"), tens) is None
    assert refusal_of(ip_address("::ffff:10.0.0.1"), tens) == NOT_PUBLIC
    assert refusal_of(ip_address("64:ff9b::a00:1"), tens) == NOT_PUBLIC
    assert refusal_of(ip_address("10.0.0.1"), [ip_network("fd00::/8")]) == NOT_PUBLIC


# The fakes: the network and the resolver, the two edges the guard reaches. No test
# resolves a real name or opens a socket.

URL = "https://agents.example.com/x"
HOST = "agents.example.com"


async def test_a_mixed_answer_is_refused_and_nothing_connects() -> None:
    stranger, _, network = guard({HOST: [["8.8.8.8", "10.0.0.1"]]})
    with pytest.raises(StrangerRefused) as refused:
        await stranger.client().get(URL)
    assert refused.value.reason == NOT_PUBLIC
    assert network.dialled == []
    assert "10.0.0.1" not in str(refused.value)
    assert HOST not in str(refused.value)


async def test_the_dialled_address_is_the_checked_one() -> None:
    stranger, resolver, network = guard({HOST: [["8.8.8.8"], ["10.0.0.1"]]})
    response = await stranger.client().get(URL)
    assert response.status_code == 200
    assert network.dialled == [("8.8.8.8", 443)]
    assert resolver.calls[HOST] == 1

    stranger, resolver, network = guard({HOST: [["10.0.0.1"], ["8.8.8.8"]]})
    with pytest.raises(StrangerRefused, match=NOT_PUBLIC):
        await stranger.client().get(URL)
    assert network.dialled == []
    assert resolver.calls[HOST] == 1


async def test_tls_is_checked_against_the_name() -> None:
    stranger, _, network = guard({HOST: [["8.8.8.8"]]})
    await stranger.client().get(URL)
    (stream,) = network.streams
    assert stream.server_names == [HOST]
    assert stream.ssl_contexts[0].check_hostname
    assert stream.ssl_contexts[0].verify_mode == ssl.CERT_REQUIRED
    assert b"Host: agents.example.com" in stream.written
    assert network.dialled == [("8.8.8.8", 443)]


async def test_an_ip_in_the_url_is_judged_as_a_resolved_one() -> None:
    stranger, resolver, network = guard({})
    for url in ["https://10.0.0.1/", "https://[::1]/"]:
        with pytest.raises(StrangerRefused, match=NOT_PUBLIC):
            await stranger.client().get(url)
    assert network.dialled == []

    response = await stranger.client().get("https://8.8.8.8/")
    assert response.status_code == 200
    assert network.dialled == [("8.8.8.8", 443)]
    assert not resolver.calls


async def test_a_resolved_zone_index_is_refused() -> None:
    stranger, _, network = guard({HOST: [["fe80::1%eth0"]]})
    with pytest.raises(StrangerRefused, match=NOT_PUBLIC):
        await stranger.client().get(URL)
    assert network.dialled == []


async def test_an_empty_answer_is_refused() -> None:
    stranger, _, network = guard({HOST: [[]]})
    with pytest.raises(StrangerRefused, match=NO_ADDRESS):
        await stranger.client().get(URL)
    assert network.dialled == []


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://agents.example.com/", NOT_HTTPS),
        ("https://user:pw@agents.example.com/", USERINFO),
    ],
)
async def test_http_and_userinfo_are_refused_before_any_lookup(
    url: str, reason: str
) -> None:
    stranger, resolver, _ = guard({HOST: [["8.8.8.8"]]})
    with pytest.raises(StrangerRefused) as refused:
        await stranger.client().get(url)
    assert refused.value.reason == reason
    assert not resolver.calls


async def test_a_hanging_lookup_is_cut_at_the_connect_timeout() -> None:
    async def hang(host: str, port: int) -> Sequence[str]:
        await anyio.sleep_forever()
        raise AssertionError("unreachable")

    stranger = StrangerClient(resolve=hang, network=FakeNetwork())
    started = time.monotonic()
    with pytest.raises(httpx2.ConnectTimeout) as timed_out:
        await stranger.client().get(URL, timeout=httpx2.Timeout(5, connect=0.05))
    assert time.monotonic() - started < 1
    assert HOST not in str(timed_out.value)


async def test_a_failed_lookup_is_a_connect_error() -> None:
    async def fail(host: str, port: int) -> Sequence[str]:
        raise socket.gaierror(socket.EAI_NONAME, f"no such name: {host}")

    stranger = StrangerClient(resolve=fail, network=FakeNetwork())
    with pytest.raises(httpx2.ConnectError) as failed:
        await stranger.client().get(URL)
    assert HOST not in str(failed.value)


async def test_a_failed_dial_moves_to_the_next_checked_address() -> None:
    stranger, resolver, network = guard(
        {HOST: [["8.8.8.8", "1.1.1.1"]]}, refuse={"8.8.8.8"}
    )
    response = await stranger.client().get(URL)
    assert response.status_code == 200
    assert network.dialled == [("8.8.8.8", 443), ("1.1.1.1", 443)]
    assert resolver.calls[HOST] == 1


async def test_a_failed_dial_names_no_address() -> None:
    stranger, _, _ = guard({HOST: [["8.8.8.8"]]}, refuse={"8.8.8.8"})
    with pytest.raises(httpx2.ConnectError) as failed:
        await stranger.client().get(URL)
    assert "8.8.8.8" not in str(failed.value)
    assert HOST not in str(failed.value)


async def test_the_warning_names_the_host_and_the_address(caplog) -> None:
    caplog.set_level(logging.WARNING, logger="kubed.hotline.backends.outbound")
    stranger, _, _ = guard({HOST: [["8.8.8.8", "10.0.0.1"]]})
    with pytest.raises(StrangerRefused):
        await stranger.client().get(URL)
    (record,) = [
        r for r in caplog.records if r.name == "kubed.hotline.backends.outbound"
    ]
    assert record.levelno == logging.WARNING
    assert HOST in record.getMessage()
    assert "10.0.0.1" in record.getMessage()


async def test_an_allowed_network_is_reached() -> None:
    stranger, _, network = guard({HOST: [["10.0.0.1"], ["10.0.0.1"]]})
    response = await stranger.client(["10.0.0.0/8"]).get(URL)
    assert response.status_code == 200
    assert network.dialled == [("10.0.0.1", 443)]
    with pytest.raises(StrangerRefused, match=NOT_PUBLIC):
        await stranger.client().get(URL)


def test_equal_network_lists_share_a_client() -> None:
    stranger, _, _ = guard({})
    mixed = stranger.client(["10.0.0.1/8", "fd00::/8"])
    assert mixed is stranger.client(["fd00::/8", "10.0.0.0/8", "10.0.0.0/8"])
    assert stranger.client() is stranger.client([])
    tens = stranger.client(["10.0.0.0/8"])
    assert tens is not mixed
    assert tens is not stranger.client()


async def test_aclose_closes_every_client() -> None:
    async with StrangerClient(resolve=FakeResolver({}), network=FakeNetwork()) as s:
        clients = [s.client(), s.client(["10.0.0.0/8"])]
    assert all(client.is_closed for client in clients)


def test_httpx2_still_sends_through_the_transports_pool(monkeypatch) -> None:
    assert isinstance(httpx2.AsyncHTTPTransport()._pool, httpcore2.AsyncConnectionPool)
    assert "self._pool" in inspect.getsource(
        httpx2.AsyncHTTPTransport.handle_async_request
    )

    def no_pool(self: httpx2.AsyncHTTPTransport, **kwargs: Any) -> None:
        pass

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "__init__", no_pool)
    with pytest.raises(RuntimeError):
        StrangerClient(resolve=FakeResolver({}), network=FakeNetwork()).client()


REDIRECT_RESPONSE = b"HTTP/1.1 302 Found\r\nLocation: https://other.example/\r\nContent-Length: 5\r\n\r\n"


async def test_a_redirect_fails_and_is_closed() -> None:
    stranger, resolver, network = guard({HOST: [["8.8.8.8"]]}, REDIRECT_RESPONSE)
    with pytest.raises(StrangerRefused, match=REDIRECT):
        await stranger.client().get(URL)
    assert "other.example" not in resolver.calls
    (stream,) = network.streams
    assert stream.closed


async def test_a_redirect_through_stream_fails_too() -> None:
    stranger, _, _ = guard({HOST: [["8.8.8.8"]]}, REDIRECT_RESPONSE)
    with pytest.raises(StrangerRefused, match=REDIRECT):
        async with stranger.client().stream("GET", URL):
            pass


async def test_an_env_proxy_is_ignored(monkeypatch) -> None:
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://proxy.example:3128")
    stranger, resolver, network = guard({HOST: [["8.8.8.8"]]})
    response = await stranger.client().get(URL)
    assert response.status_code == 200
    assert network.dialled == [("8.8.8.8", 443)]
    assert "proxy.example" not in resolver.calls


async def test_the_server_owns_one_stranger_client() -> None:
    app = create_app()
    asgi = app.server.http_app()
    async with asgi.router.lifespan_context(asgi):
        stranger = await app.resolve(StrangerClient)
        assert stranger is await app.resolve(StrangerClient)
        held = stranger.client()
    assert held.is_closed


@pytest.mark.parametrize("which", ["shared", "stranger"])
async def test_no_cookie_a_server_set_is_sent_again(which, monkeypatch) -> None:
    sent: list[str | None] = []

    async def answer(self, request: httpx2.Request) -> httpx2.Response:
        sent.append(request.headers.get("cookie"))
        cookies = ["host=1; Path=/", "wide=2; Domain=example.com; Path=/"]
        return httpx2.Response(200, headers=[("set-cookie", c) for c in cookies])

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", answer)
    app = create_app()
    asgi = app.server.http_app()
    async with asgi.router.lifespan_context(asgi):
        if which == "shared":
            client = await app.resolve(httpx2.AsyncClient)
        else:
            client = (await app.resolve(StrangerClient)).client()
        for url in [
            "https://agents.example.com/one",
            "https://agents.example.com/two",
            "https://agents.example.com:8443/",
            "https://other.example.com/",
        ]:
            await client.get(url)
        await client.get(URL, headers={"Cookie": "mine=3"})
    assert sent == [None, None, None, None, "mine=3"]
