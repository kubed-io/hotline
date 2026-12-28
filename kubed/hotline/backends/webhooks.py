"""The Standard Webhooks signature of a backend's event (BCK-35), as OpenAI signs one.

Pure: no I/O. ``webhook-signature`` lists ``v1,<base64>`` entries, space-separated,
and one must be the HMAC-SHA256 of ``<webhook-id>.<webhook-timestamp>.<body>`` under
the key, compared in constant time. ``webhook-timestamp`` is whole seconds, within
``TOLERANCE`` of now. No refusal says which check failed, nor quotes what was sent.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re

from pydantic import SecretStr

from ..domain import BadSignature, Delivery

# Seconds a delivery's timestamp may be from now, either way.
TOLERANCE = 300

# The one refusal: missing, wrong and stale read the same.
UNSIGNED = "the event's signature is missing, wrong or stale"

_SECONDS = re.compile(r"[0-9]{1,12}")


def key_of(secret: SecretStr) -> bytes:
    """The HMAC key of an ``events_secret``: the secret after an optional ``whsec_``,
    base64-decoded, as OpenAI gives it. A reference is read here, so this is where one
    that finds nothing fails (CFG-23).

    Raises:
        ValueError: the secret is not base64 after its prefix, empty, or its reference
            finds nothing (``kubed.mcp.ConfigError``).
    """
    text = secret.get_secret_value().removeprefix("whsec_")
    try:
        key = base64.b64decode(text, validate=True)
    except binascii.Error:
        raise ValueError("events_secret is not base64") from None
    if not key:
        # An empty key signs for anyone: refuse it as the load refuses a literal.
        raise ValueError("events_secret is not base64")
    return key


def verify(key: bytes, delivery: Delivery, now: float) -> None:
    """Accepts ``delivery`` when one ``v1`` signature is its HMAC under ``key`` and
    its timestamp is within ``TOLERANCE`` of ``now``.

    Raises:
        BadSignature: a header is missing, the timestamp is not whole seconds or is
            stale, or no signature matches.
    """
    if not (delivery.webhook_id and delivery.timestamp and delivery.signature):
        raise BadSignature(UNSIGNED)
    if not _SECONDS.fullmatch(delivery.timestamp):
        raise BadSignature(UNSIGNED)
    if abs(now - int(delivery.timestamp)) > TOLERANCE:
        raise BadSignature(UNSIGNED)
    signed = f"{delivery.webhook_id}.{delivery.timestamp}.".encode() + delivery.body
    digest = hmac.new(key, signed, hashlib.sha256).digest()
    expected = base64.b64encode(digest)
    matched = False
    for entry in delivery.signature.split(" "):
        version, _, given = entry.partition(",")
        # Every entry is compared, so the time taken says nothing of which matched.
        if version == "v1" and hmac.compare_digest(given.encode(), expected):
            matched = True
    if not matched:
        raise BadSignature(UNSIGNED)
