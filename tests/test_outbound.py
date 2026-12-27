"""The outbound guard (BCK-36, BCK-37): when a credential may go, and which address may be
reached."""

from __future__ import annotations

from ipaddress import ip_address, ip_network

import pytest

from kubed.hotline.backends.outbound import (
    NO_ADDRESS,
    NOT_HTTPS,
    NOT_PUBLIC,
    REDIRECT,
    USERINFO,
    StrangerRefused,
    carries_credentials,
    origin_of,
    refusal_of,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("url", ["HTTPS://Example.com:443/x", "HTTPS://EXAMPLE.COM/"])
def test_the_same_origin_carries_credentials(url: str) -> None:
    assert carries_credentials(url, [origin_of("https://example.com/")])


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/",
        "https://example.com:8443/",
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


@pytest.mark.parametrize(
    ("reason", "text"),
    [
        (NOT_HTTPS, "not https"),
        (USERINFO, "the address carries userinfo"),
        (NO_ADDRESS, "the name resolved to no address"),
        (NOT_PUBLIC, "not a public address"),
        (REDIRECT, "redirects are not followed"),
    ],
)
def test_a_refusal_is_its_reason(reason: str, text: str) -> None:
    assert reason == text
    refused = StrangerRefused(reason)
    assert str(refused) == text
    assert refused.reason == text
