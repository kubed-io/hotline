"""The Standard Webhooks signature of a backend's event (BCK-35), with the Standard
Webhooks libraries' own test vector."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from kubed.hotline.backends.webhooks import key_of, verify
from kubed.hotline.domain import BadSignature, Delivery

pytestmark = pytest.mark.unit

# The Standard Webhooks libraries' test vector.
SECRET = SecretStr("whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw")
KEY = key_of(SECRET)
WEBHOOK_ID = "msg_p5jXN8AQM9LWM0D4loKWxJek"
TIMESTAMP = 1614265330
BODY = b'{"test": 2432232314}'
SIGNATURE = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


def delivery(
    *,
    webhook_id: str = WEBHOOK_ID,
    timestamp: str = str(TIMESTAMP),
    signature: str = SIGNATURE,
    body: bytes = BODY,
) -> Delivery:
    return Delivery(
        webhook_id=webhook_id, timestamp=timestamp, signature=signature, body=body
    )


def test_the_standard_vector_verifies() -> None:
    verify(KEY, delivery(), TIMESTAMP)


def test_one_of_several_signatures_is_enough() -> None:
    several = f"v1,Zm9vYmFy v2,{SIGNATURE[3:]} {SIGNATURE} v1,YmF6"
    verify(KEY, delivery(signature=several), TIMESTAMP)


def test_a_changed_body_is_refused() -> None:
    flipped = bytes([BODY[0] ^ 1]) + BODY[1:]
    with pytest.raises(BadSignature):
        verify(KEY, delivery(body=flipped), TIMESTAMP)


def test_a_stale_or_future_timestamp_is_refused() -> None:
    """Within 300 s either way is accepted; 301 s off is not."""
    verify(KEY, delivery(), TIMESTAMP + 300)
    verify(KEY, delivery(), TIMESTAMP - 300)
    for now in (TIMESTAMP + 301, TIMESTAMP - 301):
        with pytest.raises(BadSignature):
            verify(KEY, delivery(), now)


def test_a_missing_header_is_refused() -> None:
    for missing in (
        delivery(webhook_id=""),
        delivery(timestamp=""),
        delivery(signature=""),
    ):
        with pytest.raises(BadSignature):
            verify(KEY, missing, TIMESTAMP)
