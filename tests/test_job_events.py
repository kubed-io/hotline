"""A backend's signed events, ``POST /backends/{name}/events`` (BCK-35, HTTP-7), through
the served app's HTTP client: the route, the signature and the delivery note. What an
event does to its task is the hub's, once it finds one."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

import pytest
from kubed.mcp.store import Store, StoreUnavailable

from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import BACKENDS, config, serving

pytestmark = pytest.mark.unit

SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
KEY = base64.b64decode(SECRET.removeprefix("whsec_"))
SECRET_URL = "redis://user:pw@host.example.com"
OK = {"ok": True}


def signed_config(store: dict[str, Any]) -> dict[str, Any]:
    """``config``, with ``openai`` taking events; ``openai-stream`` takes none."""
    backends = [
        {**b, "events_secret": SECRET} if b["name"] == "openai" else b for b in BACKENDS
    ]
    return {**config(store), "backends": backends}


def event(kind: str = "response.completed", job: str = "resp_1") -> bytes:
    body = {
        "id": "evt_1",
        "object": "event",
        "created_at": 1,
        "type": kind,
        "data": {"id": job},
    }
    return json.dumps(body).encode()


def signed(
    body: bytes, webhook_id: str = "msg_1", at: float | None = None
) -> dict[str, str]:
    """The three Standard Webhooks headers of ``body``, signed at ``at`` (now)."""
    stamp = str(int(time.time() if at is None else at))
    digest = hmac.new(KEY, f"{webhook_id}.{stamp}.".encode() + body, "sha256")
    return {
        "webhook-id": webhook_id,
        "webhook-timestamp": stamp,
        "webhook-signature": "v1," + base64.b64encode(digest.digest()).decode(),
        "content-type": "application/json",
    }


async def test_a_backend_without_a_secret_has_no_event_route(engine) -> None:
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    body = event()
    async with serving(app, mock) as served:
        for name in ("openai-stream", "nobody"):
            reply = await served.http.post(
                f"/backends/{name}/events", content=body, headers=signed(body)
            )
            assert reply.status_code == 404, name
            assert reply.json()["error"] == "not_found"
            assert name not in reply.text


async def test_an_unsigned_event_is_401_and_quotes_nothing(engine) -> None:
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    body = event(job="resp_quoted")
    stale = signed(body, webhook_id="msg_quoted", at=time.time() - 301)
    async with serving(app, mock) as served:
        for headers in ({"content-type": "application/json"}, stale):
            reply = await served.http.post(
                "/backends/openai/events", content=body, headers=headers
            )
            assert reply.status_code == 401
            assert reply.json()["error"] == "unauthorized"
            for sent in (
                "resp_quoted",
                "msg_quoted",
                "openai",
                stale["webhook-timestamp"],
            ):
                assert sent not in reply.text


async def test_a_repeat_is_200_and_ignored(engine) -> None:
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    body = event()
    async with serving(app, mock) as served:
        for _ in range(2):
            reply = await served.http.post(
                "/backends/openai/events", content=body, headers=signed(body)
            )
            assert (reply.status_code, reply.json()) == (200, OK)
        assert mock.requests == []


async def test_an_unknown_type_is_200_and_ignored(engine) -> None:
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    bodies = [event("response.created"), b"[1, 2]", b"not json"]
    async with serving(app, mock) as served:
        for n, body in enumerate(bodies):
            reply = await served.http.post(
                "/backends/openai/events",
                content=body,
                headers=signed(body, webhook_id=f"msg_{n}"),
            )
            assert (reply.status_code, reply.json()) == (200, OK), body
        assert mock.requests == []


async def test_a_store_failure_is_503_and_the_event_can_come_again(
    engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note is written, then the store fails: the answer is 503, and the note is
    forgotten, so the sender's retry is read (BCK-35)."""
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    body = event()
    note = "b:openai:evt:" + hashlib.sha256(b"msg_1").hexdigest()
    written = Store.update

    async def lost(self: Store, *args: Any, **kwargs: Any) -> Any:
        await written(self, *args, **kwargs)
        raise StoreUnavailable(SECRET_URL)

    async with serving(app, mock) as served:
        store = await app.resolve(Store)
        with monkeypatch.context() as patched:
            patched.setattr(Store, "update", lost)
            reply = await served.http.post(
                "/backends/openai/events", content=body, headers=signed(body)
            )
        assert reply.status_code == 503
        assert reply.json()["error"] == "unavailable"
        assert "host.example.com" not in reply.text
        assert await store.get(note) is None
        again = await served.http.post(
            "/backends/openai/events", content=body, headers=signed(body)
        )
        assert (again.status_code, again.json()) == (200, OK)
        assert await store.get(note) is not None
