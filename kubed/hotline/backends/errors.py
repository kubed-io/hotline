"""BCK-14's texts, and BCK-33's ``Retry-After``: what every HTTP backend says of a
request that failed, in one place."""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx2

# The transport errors raised before the request reached the agent (BCK-14).
UNREACHED = (
    httpx2.ConnectError,
    httpx2.ConnectTimeout,
    httpx2.PoolTimeout,
    httpx2.ProxyError,
    httpx2.UnsupportedProtocol,
)


def transport_failure(exc: httpx2.TransportError, *, quoted: bool = True) -> str:
    """BCK-14: a connect that failed, a slow agent, or a connection lost after the
    request. A request the client itself refused (``LocalProtocolError``) is named
    only by its type: its text can only quote what was sent, a header's value, the
    token's included, escaped past any redaction. With ``quoted`` False, as for an
    address Hotline didn't take from its config, every failure is named by its type:
    a TLS error's text names the peer, and only the guard's WARNING may (BCK-37)."""
    kind = type(exc).__name__
    if isinstance(exc, httpx2.LocalProtocolError):
        return f"the request could not be sent ({kind})"
    if isinstance(exc, (httpx2.ReadTimeout, httpx2.WriteTimeout)):
        return f"the agent took too long to answer ({kind})"
    said = f": {exc}" if quoted else f" ({kind})"
    if isinstance(exc, UNREACHED):
        return f"could not reach the agent{said}"
    return f"lost the connection to the agent{said}"


def timed_out(seconds: float) -> str:
    """BCK-14: a request that outlived the agent's ``timeout``."""
    return f"the agent did not answer within {seconds:g} s"


def retry_after(value: str | None) -> float | None:
    """BCK-33: the seconds a 429's ``Retry-After`` asks for: whole seconds, or an
    HTTP date from now (a past one waits nothing). Else None: the hub's own pause.
    Too many digits is inf, which the hub clamps."""
    value = (value or "").strip()
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None  # 3.11 raises OverflowError for a huge year
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)  # "-0000": a date in UTC
    return max(0.0, (when - datetime.now(UTC)).total_seconds())
