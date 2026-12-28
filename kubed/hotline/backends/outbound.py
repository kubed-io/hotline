"""The outbound guard: the one way to an address Hotline didn't take from its config.

A credential goes only to an origin its entry names (BCK-36): ``carries_credentials``
says when. An address on any other origin is reached only when every IP it resolves to
is a public one, judged on the address the connection is opened to (BCK-37):
``refusal_of`` is that verdict. A refusal is ``StrangerRefused``, whose text is one
fixed reason, never the host or the address.

``StrangerClient`` is how a stranger's address is reached: its clients resolve a name
once, judge every address it gave, and dial a checked one, while TLS still checks the
certificate against the name.
"""

from __future__ import annotations

import logging
import socket
from collections.abc import Awaitable, Callable, Iterable, Sequence
from http.cookiejar import CookieJar, DefaultCookiePolicy
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Address,
    IPv6Network,
    ip_address,
    ip_network,
)
from typing import Any, NamedTuple, NoReturn
from urllib.parse import urlsplit

import anyio
import httpcore2
import httpx2

log = logging.getLogger(__name__)

# A name's addresses, as text, for a port: the resolver `StrangerClient` takes.
Resolve = Callable[[str, int], Awaitable[Sequence[str]]]

Address = IPv4Address | IPv6Address
Network = IPv4Network | IPv6Network

# The reasons of a refusal. No other text is raised as one.
NOT_HTTPS = "not https"
USERINFO = "the address carries userinfo"
NO_ADDRESS = "the name resolved to no address"
NOT_PUBLIC = "not a public address"
REDIRECT = "redirects are not followed"

# A jar that stores nothing, for every client agents share: a server's cookie must not
# ride on another entry's or caller's request (BCK-36).
NO_COOKIES = CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))

_DEFAULT_PORTS = {"https": 443, "http": 80}

# The IPv6 forms judged by the IPv4 address in their last 32 bits alone: IPv4-compatible
# and NAT64. `ipaddress` reserves `::/8`, so its reserved test would refuse them all
# before their IPv4 address is read.
_CARRIERS_JUDGED = (ip_network("::/96"), ip_network("64:ff9b::/96"))

# The IPv6 forms refused outright, whatever this Python's `is_global` says of them: an
# older 3.11 patch release may call one global. IPv4-mapped, 6to4, Teredo, local NAT64.
_CARRIERS_REFUSED = (
    ip_network("::ffff:0:0/96"),
    ip_network("2002::/16"),
    ip_network("2001::/32"),
    ip_network("64:ff9b:1::/48"),
)


class Origin(NamedTuple):
    """A scheme, a host and a port: where a request goes (BCK-36)."""

    scheme: str
    host: str
    port: int | None


class StrangerRefused(Exception):
    """An address the guard won't reach. Its text is the fixed reason alone."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def origin_of(url: str) -> Origin:
    """The origin a request to ``url`` goes to, its scheme and host lowercased and a
    default port made explicit. A trailing dot is kept: ``example.com.`` is another
    origin, so no credential goes to it."""
    parsed = httpx2.URL(url)
    scheme = parsed.scheme.lower()
    port = _DEFAULT_PORTS.get(scheme) if parsed.port is None else parsed.port
    return Origin(scheme, parsed.host.lower(), port)


def origin_if_valid(url: str) -> Origin | None:
    """``url``'s origin, or None when the HTTP client can't take ``url``. For a URL not
    judged yet: the client's own errors quote it, so none goes on."""
    try:
        _ = urlsplit(url).port  # raises past 65535, which httpx2 lets by
        return origin_of(url)
    except (ValueError, httpx2.InvalidURL):
        # An IDN label that doesn't decode is an IDNAError: a ValueError.
        return None


def carries_credentials(url: str, origins: Iterable[Origin]) -> bool:
    """Whether a request to ``url`` may carry an entry's credentials: its origin is one
    of the entry's ``origins`` (BCK-36)."""
    return origin_of(url) in set(origins)


def refusal_of(
    ip: IPv4Address | IPv6Address,
    allowed: Sequence[IPv4Network | IPv6Network] = (),
) -> str | None:
    """Why ``ip`` may not be reached (BCK-37), or None when it may.

    Only the address as dialled is matched against ``allowed``, never the IPv4 address
    an IPv6 one carries.
    """
    if any(ip in network for network in allowed):
        return None
    if isinstance(ip, IPv6Address) and any(
        ip in carrier for carrier in _CARRIERS_JUDGED
    ):
        return refusal_of(IPv4Address(int(ip) & 0xFFFFFFFF))
    if any(ip in carrier for carrier in _CARRIERS_REFUSED):
        return NOT_PUBLIC
    if not ip.is_global or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return NOT_PUBLIC
    if isinstance(ip, IPv6Address) and ip.is_site_local:
        return NOT_PUBLIC
    return None


async def _lookup(host: str, port: int) -> Sequence[str]:
    """The system's addresses for ``host``."""
    answers = await anyio.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(sockaddr[0]) for *_, sockaddr in answers]


class _GuardBackend(httpcore2.AsyncNetworkBackend):
    """httpcore2's network, guarded: one lookup, every address judged, a checked one
    dialled (BCK-37). Every text it raises is fixed: a dial's or a lookup's own text
    names the address or the host, and only the WARNING may."""

    def __init__(
        self,
        allowed: Sequence[Network],
        resolve: Resolve,
        network: httpcore2.AsyncNetworkBackend,
    ) -> None:
        self._allowed = allowed
        self._resolve = resolve
        self._network = network

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        addresses = await self._addresses(host, port, timeout)
        for ip in addresses:
            reason = refusal_of(ip, self._allowed)
            if reason is not None:
                self._refuse(host, str(ip), reason)
        last: Exception | None = None
        for ip in addresses:
            try:
                return await self._network.connect_tcp(
                    str(ip),
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore2.ConnectError, httpcore2.ConnectTimeout, OSError) as error:
                last = error
        if isinstance(last, httpcore2.ConnectTimeout | TimeoutError):
            raise httpcore2.ConnectTimeout("the connect timed out") from last
        raise httpcore2.ConnectError("the connect failed") from last

    async def _addresses(
        self, host: str, port: int, timeout: float | None
    ) -> list[Address]:
        """The addresses to judge: an IP written in the URL alone, else one lookup's
        answer, parsed and deduplicated in order."""
        try:
            return [ip_address(host)]
        except ValueError:
            pass
        try:
            with anyio.fail_after(timeout):
                answers = await self._resolve(host, port)
        except TimeoutError as error:
            raise httpcore2.ConnectTimeout("the lookup timed out") from error
        except OSError as error:
            raise httpcore2.ConnectError("the lookup failed") from error
        if not answers:
            self._refuse(host, "none", NO_ADDRESS)
        addresses: list[Address] = []
        for answer in answers:
            try:
                ip = ip_address(answer)
            except ValueError:
                self._refuse(host, answer, NOT_PUBLIC)
            if ip not in addresses:
                addresses.append(ip)
        return addresses

    def _refuse(self, host: str, address: str, reason: str) -> NoReturn:
        log.warning("refused %s at %s: %s", host, address, reason)
        raise StrangerRefused(reason)

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        raise StrangerRefused(NOT_PUBLIC)

    async def sleep(self, seconds: float) -> None:
        await self._network.sleep(seconds)


class _GuardTransport(httpx2.AsyncHTTPTransport):
    """httpx2's transport over the guarded network: https only, no userinfo."""

    def __init__(self, network: _GuardBackend) -> None:
        super().__init__(trust_env=False)
        # httpx2 keeps its pool in the private `_pool`, and sends through it:
        # test_httpx2_still_sends_through_the_transports_pool fails if that moves. Fail
        # closed, so no request ever goes through an unguarded pool.
        if not isinstance(getattr(self, "_pool", None), httpcore2.AsyncConnectionPool):
            raise RuntimeError("httpx2's transport keeps no _pool to guard")
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=httpx2.create_ssl_context(trust_env=False),
            network_backend=network,
            max_connections=100,
            max_keepalive_connections=20,
            keepalive_expiry=5.0,
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.scheme != "https":
            raise StrangerRefused(NOT_HTTPS)
        if request.url.userinfo:
            raise StrangerRefused(USERINFO)
        return await super().handle_async_request(request)


async def _no_redirect(response: httpx2.Response) -> None:
    """Fail any 3xx (BCK-36), its response closed first so no stream stays open."""
    if 300 <= response.status_code <= 399:
        await response.aclose()
        raise StrangerRefused(REDIRECT)


def _networks(allowed: Iterable[str | Network]) -> tuple[Network, ...]:
    """``allowed`` normalised: equal lists, however written, are one key."""
    networks = {ip_network(each, strict=False) for each in allowed}
    return tuple(
        sorted(networks, key=lambda n: (n.version, n.network_address, n.prefixlen))
    )


class StrangerClient:
    """The clients that reach a stranger's address (BCK-37): one per set of allowed
    networks, so a pooled connection never carries one caller's allowance to another.

    ``resolve`` and ``network`` are for tests: the system's lookup and httpcore2's own
    network otherwise.
    """

    def __init__(
        self,
        *,
        resolve: Resolve | None = None,
        network: httpcore2.AsyncNetworkBackend | None = None,
    ) -> None:
        self._resolve = resolve or _lookup
        self._network = network or httpcore2.AutoBackend()
        self._clients: dict[tuple[Network, ...], httpx2.AsyncClient] = {}

    def client(self, allowed: Iterable[str | Network] = ()) -> httpx2.AsyncClient:
        """The client whose guard also lets ``allowed`` through. Synchronous, so two
        callers never race to build one."""
        key = _networks(allowed)
        client = self._clients.get(key)
        if client is None:
            backend = _GuardBackend(key, self._resolve, self._network)
            client = httpx2.AsyncClient(
                transport=_GuardTransport(backend),
                trust_env=False,
                follow_redirects=False,
                cookies=NO_COOKIES,
                event_hooks={"response": [_no_redirect]},
            )
            self._clients[key] = client
        return client

    async def aclose(self) -> None:
        """Close every client made."""
        for client in self._clients.values():
            await client.aclose()

    async def __aenter__(self) -> StrangerClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()
