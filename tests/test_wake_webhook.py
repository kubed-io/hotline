"""The wake webhook (MAIL-10): a namespace with one has each wake POSTed to it from a
``hook:<key>:<attempt>`` Docket timer, so a slow webhook never holds a request. A ``2xx``
with ``{by}`` is a claim; any other answer is logged by type and the box stays
``pending``. The client is an ``httpx2.MockTransport``; ``FakeDocket`` fires the timer.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from kubed.hotline.domain import DEFAULT_TENANT, Registration, SendRequest
from kubed.hotline.hub import Hub, MemberRecords, Members, Wakes
from kubed.hotline.hub.wakes import hook_key
from tests.fakes import FakeDocket

pytestmark = pytest.mark.unit

URL = "https://hooks.example.test/wake"
TOKEN = "s3cret-wake-token"


class Hook:
    """The webhook's far end: what it was sent, and what it answers."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.answer: Callable[[httpx2.Request], httpx2.Response] = lambda _: (
            httpx2.Response(204)
        )

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.answer(request)


@pytest.fixture
def hook() -> Hook:
    return Hook()


@pytest.fixture
def app(state, hook: Hook, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("WAKE_HOOK_TOKEN", TOKEN)
    app = state(
        members={
            "namespaces": [
                {
                    "name": "ops",
                    "wake": {
                        "webhook": {
                            "url": URL,
                            "auth": {
                                "type": "bearer",
                                "token": {"env": "WAKE_HOOK_TOKEN"},
                            },
                            "timeout": 7,
                        }
                    },
                },
                {"name": "plain"},
            ]
        }
    )
    app.override(
        httpx2.AsyncClient, httpx2.AsyncClient(transport=httpx2.MockTransport(hook))
    )
    return app


@pytest.fixture
async def wakes(app, docket: FakeDocket) -> Wakes:
    service = await app.resolve(Wakes)
    docket.provided["wakes"] = service
    return service


@pytest.fixture
async def service(app) -> Members:
    return await app.resolve(Members)


@pytest.fixture
async def records(app) -> MemberRecords:
    return await app.resolve(MemberRecords)


@pytest.fixture
async def heard(app, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    from kubed.mcp.bus import Bus

    calls: list[Any] = []
    real = Bus.publish

    async def spy(self: Bus, name: str, message: Any) -> int:
        calls.append((name, message))
        return await real(self, name, message)

    monkeypatch.setattr(Bus, "publish", spy)
    return calls


async def wake_for(
    hub: Hub, service: Members, namespace: str = "ops"
) -> tuple[str, str]:
    """An absent member of ``namespace`` with one mail waiting: its box key."""
    joined = await service.register(
        DEFAULT_TENANT, Registration(namespace=namespace, name="x")
    )
    await service.leave(DEFAULT_TENANT, joined.member_key, joined.member_token)
    await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to=f"{namespace}/x", message="hi"), wait=0
    )
    return joined.member_key, f"{namespace}/x"


async def test_a_namespace_with_a_webhook_queues_one_call_per_wake(
    hub, docket, wakes, service, hook
) -> None:
    key, _ = await wake_for(hub, service)
    await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="more"), wait=0
    )
    assert [k for k, _ in docket.added if ":hook:" in k] == [
        hook_key(DEFAULT_TENANT, key, 1)
    ]
    assert hook_key(DEFAULT_TENANT, key, 1) == f"t:default:hook:{key}:1"
    assert hook.requests == []  # a worker calls it, not the send

    plain, _ = await wake_for(hub, service, "plain")
    assert plain != key
    assert not any(k.endswith(f"hook:{plain}:1") for k, _ in docket.added)


async def test_the_webhook_gets_the_event_with_its_auth_and_timeout(
    hub, docket, wakes, service, hook, heard
) -> None:
    key, _ = await wake_for(hub, service)
    await docket.fire(hook_key(DEFAULT_TENANT, key, 1))
    [request] = hook.requests
    assert request.method == "POST"
    assert str(request.url) == URL
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert request.extensions["timeout"]["read"] == 7
    [event] = [m for t, m in heard if t.endswith(":wake")]
    assert json.loads(request.content) == event


async def test_a_2xx_with_by_is_a_claim(
    hub, docket, wakes, service, hook, records: MemberRecords
) -> None:
    hook.answer = lambda _: httpx2.Response(200, json={"by": "n8n", "ref": "run-1"})
    key, _ = await wake_for(hub, service)
    await docket.fire(hook_key(DEFAULT_TENANT, key, 1))
    record = await records.wake(DEFAULT_TENANT, key)
    assert record is not None
    assert (record.state, record.by, record.ref) == ("claimed", "n8n", "run-1")


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(204),
        httpx2.Response(200, content=b"ok, thanks"),
        httpx2.Response(200, json={}),
        httpx2.Response(200, json={"by": 7}),
        httpx2.Response(200, json=["n8n"]),
    ],
    ids=["204", "not-json", "empty-object", "by-not-text", "not-an-object"],
)
async def test_a_2xx_without_a_claim_leaves_it_pending(
    hub, docket, wakes, service, hook, records: MemberRecords, response
) -> None:
    hook.answer = lambda _: response
    key, _ = await wake_for(hub, service)
    await docket.fire(hook_key(DEFAULT_TENANT, key, 1))
    record = await records.wake(DEFAULT_TENANT, key)
    assert record is not None and record.state == "pending"


def _raise(exc: Exception) -> Callable[[httpx2.Request], httpx2.Response]:
    def answer(_: httpx2.Request) -> httpx2.Response:
        raise exc

    return answer


@pytest.mark.parametrize(
    ("answer", "named"),
    [
        (lambda _: httpx2.Response(500, text=f"boom {TOKEN}"), "500"),
        (lambda _: httpx2.Response(302, headers={"location": URL + "2"}), "302"),
        (_raise(httpx2.ReadTimeout(f"slow {URL} {TOKEN}")), "ReadTimeout"),
        (_raise(httpx2.ConnectError(f"no route to {URL} {TOKEN}")), "ConnectError"),
    ],
    ids=["500", "302", "timeout", "connect"],
)
async def test_a_failure_is_logged_and_the_box_stays_pending(
    hub, docket, wakes, service, hook, records: MemberRecords, caplog, answer, named
) -> None:
    hook.answer = answer
    key, _ = await wake_for(hub, service)
    with caplog.at_level(logging.DEBUG):
        await docket.fire(hook_key(DEFAULT_TENANT, key, 1))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert named in text and "ops" in text
    # httpx2's own request line is held at WARNING by the app (see components.py).
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name != "httpx2")
    assert TOKEN not in caplog.text
    assert "hooks.example.test" not in ours
    record = await records.wake(DEFAULT_TENANT, key)
    assert record is not None and record.state == "pending"
    assert len(hook.requests) == 1  # no retry, and no redirect followed


async def test_a_webhook_call_for_another_attempt_or_state_does_nothing(
    hub, docket, wakes, service, hook, records: MemberRecords
) -> None:
    key, _ = await wake_for(hub, service)
    await wakes.call_webhook(DEFAULT_TENANT, key, 2)  # not this attempt
    await records.update_wake(
        DEFAULT_TENANT, key, lambda old: old.model_copy(update={"state": "claimed"})
    )
    await wakes.call_webhook(DEFAULT_TENANT, key, 1)  # no longer pending
    await records.update_wake(
        DEFAULT_TENANT, key, lambda old: old.model_copy(update={"state": "stuck"})
    )
    await wakes.call_webhook(DEFAULT_TENANT, key, 1)
    await wakes.call_webhook(DEFAULT_TENANT, "k_none", 1)  # no wake at all
    assert hook.requests == []
