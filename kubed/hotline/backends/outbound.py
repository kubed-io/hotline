"""The outbound guard: the one way to an address Hotline didn't take from its config.

A credential goes only to an origin its entry names (BCK-36): ``carries_credentials``
says when. An address on any other origin is reached only when every IP it resolves to
is a public one, judged on the address the connection is opened to (BCK-37):
``refusal_of`` is that verdict. A refusal is ``StrangerRefused``, whose text is one
fixed reason, never the host or the address.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_network
from typing import NamedTuple

import httpx2

# The reasons of a refusal. No other text is raised as one.
NOT_HTTPS = "not https"
USERINFO = "the address carries userinfo"
NO_ADDRESS = "the name resolved to no address"
NOT_PUBLIC = "not a public address"
REDIRECT = "redirects are not followed"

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
    return Origin(
        scheme, parsed.host.lower(), parsed.port or _DEFAULT_PORTS.get(scheme)
    )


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
