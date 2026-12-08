"""The shared test Redis is persistent and boxes never expire: a test unlinks its own
prefix, and only that."""

from __future__ import annotations

from uuid import uuid4

import pytest

from tests.conftest import REDIS_HOST, sweep

pytestmark = pytest.mark.skipif(
    not REDIS_HOST, reason="HOTLINE_TEST_REDIS_HOST is not set"
)


def test_sweep_unlinks_its_own_prefix_and_no_other() -> None:
    import redis

    mine = f"hotline-test-{uuid4().hex}"
    near = f"{mine}x"  # a prefix that merely starts the same way
    client = redis.Redis(host=REDIS_HOST, port=6379)
    try:
        client.set(f"{mine}:a", 1)
        client.xadd(f"{mine}:inbox:b", {"k": "v"})
        client.xadd(f"{mine}-tasks:stream", {"k": "v"})  # Docket's own prefix
        client.set(f"{near}:c", 1)
        assert sweep(mine) == 3
        assert client.exists(f"{mine}:a", f"{mine}:inbox:b") == 0
        assert client.exists(f"{mine}-tasks:stream") == 0
        assert client.exists(f"{near}:c") == 1
    finally:
        client.delete(f"{near}:c")  # a key this test made
        client.close()
