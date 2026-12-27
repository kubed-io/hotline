"""A backend's signed events, ``POST /backends/{name}/events`` (BCK-35, HTTP-7): the
route, the signature and the delivery note through the served app's HTTP client, and
what an event does to its task through ``Hub.job_event`` with the ``scripted``
backend."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from kubed.mcp.store import Store, StoreUnavailable

from kubed.hotline.backends import JobEvent, TurnResult
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Delivery,
    TaskRecord,
    TaskState,
    TextPart,
)
from kubed.hotline.hub import Hub, turn_key
from kubed.hotline.hub.hub import EVENTS_OFF
from kubed.hotline.main import build, create_app
from tests import conftest
from tests.fakes import FakeDocket, Scripted, completed, load_file, new_task, until
from tests.mock_backends import OpenAIMock
from tests.served import BACKENDS, config, serving, stored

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


def event(
    kind: str = "response.completed",
    job: str = "resp_1",
    data: dict[str, Any] | None = None,
) -> bytes:
    """An OpenAI event naming the response ``job``; ``data`` replaces ``{"id": job}``."""
    body = {
        "id": "evt_1",
        "object": "event",
        "created_at": 1,
        "type": kind,
        "data": {"id": job} if data is None else data,
    }
    return json.dumps(body).encode()


def whole(
    job: str, text: str, metadata: dict[str, str] | None = None
) -> dict[str, Any]:
    """A whole completed response ``job`` whose answer is ``text``: an event's
    ``data`` that is applied with no request (BCK-35)."""
    return {
        "id": job,
        "object": "response",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text}],
            }
        ],
        "metadata": metadata or {},
    }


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


def referenced_app(
    tmp_path: Path, engine: dict[str, Any], reference: str, **environ: str
) -> Any:
    """``signed_config``'s app, loaded from a file whose ``openai`` backend takes
    events under the ``events_secret`` reference ``reference`` (CFG-21)."""
    text = json.dumps(signed_config(engine)).replace(
        f'"{SECRET}"', json.dumps(reference)
    )
    return build(load_file(tmp_path, text, **environ))


async def test_events_follow_a_referenced_secret(engine, tmp_path) -> None:
    (tmp_path / "events").write_text(SECRET + "\n")
    app = referenced_app(tmp_path, engine, f"file://{tmp_path}/events")
    body = event("response.created")
    async with serving(app, OpenAIMock()) as served:
        reply = await served.http.post(
            "/backends/openai/events", content=body, headers=signed(body)
        )
        assert (reply.status_code, reply.json()) == (200, OK)


@pytest.mark.parametrize(
    ("reference", "environ", "text", "error"),
    [
        ("file://{dir}/missing", {}, None, "ConfigError"),
        ("file://{dir}/bad", {}, "not*base64-s3cr3t!", "ValueError"),
        ("env://EVENTS", {"EVENTS": "whsec_"}, None, "ValueError"),
    ],
    ids=["missing-file", "not-base64", "empty-key"],
)
async def test_an_unread_events_secret_refuses_as_none(
    engine, tmp_path, caplog, reference, environ, text, error
) -> None:
    """CFG-23: the load succeeds, and a delivery, signed or not, is the 404 of a
    backend that takes no events, with one WARNING naming the setting and the type."""
    if text is not None:
        (tmp_path / "bad").write_text(text)
    app = referenced_app(tmp_path, engine, reference.format(dir=tmp_path), **environ)
    body = event()
    expected = f"backend openai: its events_secret can't be read ({error})"
    async with serving(app, OpenAIMock()) as served:
        for headers in (signed(body), {"content-type": "application/json"}):
            caplog.clear()
            reply = await served.http.post(
                "/backends/openai/events", content=body, headers=headers
            )
            assert reply.status_code == 404
            assert reply.json()["detail"] == EVENTS_OFF
            warned = [
                r.getMessage() for r in caplog.records if r.levelname == "WARNING"
            ]
            assert warned == [expected]
            assert "s3cr3t" not in caplog.text and str(tmp_path) not in caplog.text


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


async def background_task(client: Client, app: Any) -> str:
    """A task of ``worker`` sent on path B, once it waits on ``resp_1``."""
    arguments = {"to": "worker", "message": "work", "wait_seconds": 0}
    sent = (await client.call_tool("send_message", arguments)).structured_content
    task_id = sent["task_id"]

    async def pending() -> bool:
        return (await stored(app, task_id)).job == "resp_1"

    await until(pending)
    return task_id


async def test_a_repeat_is_200_and_ignored(engine, slow_checks) -> None:
    """A second delivery of ``msg_1`` does nothing, though its body would complete the
    task: a repeat is known by its ``webhook-id`` (BCK-35)."""
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    first, again = event(job="resp_other"), event(data=whole("resp_1", "too late"))
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        task_id = await background_task(client, app)
        for body in (first, again):
            reply = await served.http.post(
                "/backends/openai/events", content=body, headers=signed(body)
            )
            assert (reply.status_code, reply.json()) == (200, OK)
        task = await stored(app, task_id)
        assert (task.state, task.job) == (TaskState.WORKING, "resp_1")
        assert [r.method for r in mock.requests] == ["POST"]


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
    """The note is written, then the store fails on the task's lookup: the answer is
    503, and the note is forgotten, so the sender's retry is read (BCK-35)."""
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    body = event()
    note = "b:openai:evt:" + hashlib.sha256(b"msg_1").hexdigest()

    async def down(self: Store, *args: Any, **kwargs: Any) -> Any:
        raise StoreUnavailable(SECRET_URL)

    async with serving(app, mock) as served:
        store = await app.resolve(Store)
        with monkeypatch.context() as patched:
            patched.setattr(Store, "get", down)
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


async def test_a_failed_note_keeps_an_earlier_delivery_s_note(
    engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delivery whose note write fails never wrote it, so it forgets nothing: the
    first delivery's note stays, and a later repeat is still known (BCK-35)."""
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    body = event()
    note = "b:openai:evt:" + hashlib.sha256(b"msg_1").hexdigest()

    async def down(self: Store, *args: Any, **kwargs: Any) -> Any:
        raise StoreUnavailable(SECRET_URL)

    async with serving(app, mock) as served:
        store = await app.resolve(Store)
        first = await served.http.post(
            "/backends/openai/events", content=body, headers=signed(body)
        )
        assert (first.status_code, first.json()) == (200, OK)
        with monkeypatch.context() as patched:
            patched.setattr(Store, "update", down)
            reply = await served.http.post(
                "/backends/openai/events", content=body, headers=signed(body)
            )
        assert reply.status_code == 503
        assert await store.get(note) is not None


# --- BCK-35: the task an event names, end to end ---


async def test_a_whole_response_event_completes_the_task_without_a_request(
    engine, slow_checks
) -> None:
    """``data`` is a whole response: it is the result, mapped by the real backend with
    no ``GET`` (BCK-35)."""
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    body = event(data=whole("resp_1", "done by event"))
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        task_id = await background_task(client, app)
        reply = await served.http.post(
            "/backends/openai/events", content=body, headers=signed(body)
        )
        assert (reply.status_code, reply.json()) == (200, OK)
        done = await stored(app, task_id)
        assert (done.state, done.job) == (TaskState.COMPLETED, None)
        assert done.messages[-1].parts == [TextPart(text="done by event")]
        assert [(r.method, r.path) for r in mock.requests] == [
            ("POST", "/v1/responses")
        ]


async def test_metadata_finds_a_task_the_index_missed(engine, slow_checks) -> None:
    """The response index is gone (its write failed): a whole response's
    ``hotline_tenant`` and ``hotline_task_id`` name the task (BCK-3, BCK-35)."""
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        task_id = await background_task(client, app)
        store = await app.resolve(Store)
        await store.delete("b:openai:resp:resp_1")
        named = {"hotline_tenant": "default", "hotline_task_id": task_id}
        body = event(data=whole("resp_1", "found by metadata", named))
        reply = await served.http.post(
            "/backends/openai/events", content=body, headers=signed(body)
        )
        assert (reply.status_code, reply.json()) == (200, OK)
        done = await stored(app, task_id)
        assert done.state == TaskState.COMPLETED
        assert done.messages[-1].parts == [TextPart(text="found by metadata")]
        assert [r.method for r in mock.requests] == ["POST"]


# --- BCK-35: what an event does to its task, at the hub ---


@pytest.fixture
def app(state):
    """The hub tests' app: ``main``, which ``assistant`` is on, and ``other``, with no
    agent, both taking events."""
    main = {**conftest.BACKENDS[0], "events_secret": SECRET}
    return state(backends=[main, {**main, "name": "other"}])


def delivered(webhook_id: str = "msg_1") -> Delivery:
    """A signed delivery, for ``scripted``, which reads ``events`` and not the body."""
    body = b"{}"
    headers = signed(body, webhook_id)
    return Delivery(
        webhook_id=headers["webhook-id"],
        timestamp=headers["webhook-timestamp"],
        signature=headers["webhook-signature"],
        body=body,
    )


async def deliver(hub: Hub, backend: str = "main", webhook_id: str = "msg_1") -> None:
    await hub.job_event(backend, delivered(webhook_id), now=time.time())


async def pending_task(hub: Hub, scripted: Scripted, job: str = "resp_1") -> TaskRecord:
    """A task of ``assistant`` (on ``main``) whose turn came back pending on ``job``,
    its first check armed 2 s out."""
    scripted.results = [
        TurnResult(state=TaskState.WORKING, job=job, backend_state={"response_id": job})
    ]
    record = await new_task(hub)
    return await hub.run_turn(
        DEFAULT_TENANT,
        record.task_id,
        1,
        runner=turn_key(DEFAULT_TENANT, record.task_id, 1),
    )


def check_key(task_id: str) -> str:
    return f"t:default:check:{task_id}:1"


def limit_key(task_id: str) -> str:
    return f"t:default:job:{task_id}:1"


def whole_event(job: str = "resp_1", **named: str) -> JobEvent:
    return JobEvent(job=job, payload={"id": job, "status": "completed"}, **named)


async def test_an_id_only_event_checks_at_once(
    hub, records, scripted, docket: FakeDocket
) -> None:
    """``data`` holds only the id: the check is armed now, in place of the one 2 s out,
    and brings the result (BCK-33). A whole response still unfinished is the same."""
    record = await pending_task(hub, scripted)
    tid = record.task_id
    scripted.events = [JobEvent(job="resp_1"), whole_event()]
    scripted.checks = [
        TurnResult(state=TaskState.WORKING, job="resp_1", backend_state={})
    ]
    for webhook_id in ("msg_1", "msg_2"):
        before = datetime.now(UTC)
        await deliver(hub, webhook_id=webhook_id)
        after = datetime.now(UTC)
        assert before <= docket.whens[check_key(tid)] <= after
    checks = [args for key, args in docket.replaced if key == check_key(tid)]
    assert checks == [(DEFAULT_TENANT, tid, 1, 1)] * 3
    assert scripted.payloads == [{"id": "resp_1", "status": "completed"}]
    assert await records.get(DEFAULT_TENANT, tid) == record


async def test_a_check_that_cant_be_armed_is_503_and_forgets_the_note(
    hub, store, scripted, docket: FakeDocket, monkeypatch
) -> None:
    """Docket fails as the check is armed: the event is a 503, and its note is
    forgotten, so the sender's retry is read (BCK-35)."""
    await pending_task(hub, scripted)
    scripted.events = [JobEvent(job="resp_1")]

    def down(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("docket is down at secret-host")

    monkeypatch.setattr(docket, "replace", down)
    with pytest.raises(StoreUnavailable):
        await deliver(hub)
    assert await store.get("b:main:evt:" + hashlib.sha256(b"msg_1").hexdigest()) is None


async def test_an_event_for_another_backend_changes_nothing(
    hub, records, scripted, docket: FakeDocket
) -> None:
    """``other`` holds the secret too, but ``assistant`` is on ``main``: an event to
    ``other`` whose metadata names the task changes nothing."""
    record = await pending_task(hub, scripted)
    tid = record.task_id
    replaced = list(docket.replaced)
    named = {"tenant": DEFAULT_TENANT, "task_id": tid}
    scripted.events = [JobEvent(job="resp_1", **named), whole_event(**named)]
    for webhook_id in ("msg_1", "msg_2"):
        await deliver(hub, "other", webhook_id)
    assert (docket.replaced, docket.cancelled, scripted.payloads) == (replaced, [], [])
    assert await records.get(DEFAULT_TENANT, tid) == record


async def test_an_event_for_an_ended_task_changes_nothing(
    hub, records, scripted, docket: FakeDocket
) -> None:
    """A cancel ended the task first: neither kind of event acts on it."""
    record = await pending_task(hub, scripted)
    tid = record.task_id
    await hub.cancel(DEFAULT_TENANT, "alice", tid)
    ended = await records.get(DEFAULT_TENANT, tid)
    assert ended is not None and ended.state == TaskState.CANCELLED
    replaced, cancelled = list(docket.replaced), list(docket.cancelled)
    scripted.events = [JobEvent(job="resp_1"), whole_event()]
    for webhook_id in ("msg_1", "msg_2"):
        await deliver(hub, webhook_id=webhook_id)
    assert (docket.replaced, docket.cancelled) == (replaced, cancelled)
    assert scripted.payloads == []
    assert await records.get(DEFAULT_TENANT, tid) == ended


async def test_an_event_for_another_response_changes_nothing(
    hub, records, scripted, docket: FakeDocket
) -> None:
    """Review Focus 3: the task has moved on to ``resp_2``. A whole ``resp_1`` the
    index still names, a whole ``resp_0`` whose metadata names the task, and a response
    nobody waits on change nothing."""
    record = await pending_task(hub, scripted)
    tid = record.task_id
    moved = await records.update(
        DEFAULT_TENANT, tid, lambda old: old.model_copy(update={"job": "resp_2"})
    )
    replaced = list(docket.replaced)
    named = {"tenant": DEFAULT_TENANT, "task_id": tid}
    scripted.events = [
        whole_event("resp_1"),
        whole_event("resp_0", **named),
        JobEvent(job="resp_9"),
    ]
    for webhook_id in ("msg_1", "msg_2", "msg_3"):
        await deliver(hub, webhook_id=webhook_id)
    assert (docket.replaced, docket.cancelled, scripted.payloads) == (replaced, [], [])
    assert await records.get(DEFAULT_TENANT, tid) == moved


async def test_a_check_and_an_event_together_apply_once(
    hub, records, scripted, docket: FakeDocket, racy
) -> None:
    """Review Focus 2: a check and a whole-response event bring the same result at
    once, each let start first once. One write applies: the agent's message is
    stored once, and the ``job:`` timer is cancelled once (BCK-35)."""
    for job, event_first in (("resp_1", False), ("resp_2", True)):
        scripted.gate = None
        record = await pending_task(hub, scripted, job)
        tid = record.task_id
        scripted.gate = asyncio.Event()
        scripted.checks = [completed("done"), completed("done")]
        scripted.events = [whole_event(job)]
        scripted.payloads.clear()
        racers = [
            lambda job=job: deliver(hub, webhook_id=job),
            lambda tid=tid: hub.check_job(DEFAULT_TENANT, tid, 1, 1),
        ]
        if not event_first:
            racers.reverse()
        running = []
        try:
            for n, racer in enumerate(racers, 1):
                running.append(asyncio.ensure_future(racer()))
                await until(lambda n=n: len(scripted.payloads) == n)
        finally:
            scripted.gate.set()
            await asyncio.gather(*running)
        done = await records.get(DEFAULT_TENANT, tid)
        assert done is not None
        assert (done.state, done.job) == (TaskState.COMPLETED, None)
        assert [m.role for m in done.messages] == ["user", "agent"]
        assert done.messages[-1].parts == [TextPart(text="done")]
        assert docket.cancelled.count(limit_key(tid)) == 1
        assert sorted(scripted.payloads, key=str) == [
            None,
            {"id": job, "status": "completed"},
        ]


async def test_a_body_over_a_mebibyte_is_413_and_nothing_is_noted(engine) -> None:
    """HTTP-7: a body over 1 MiB, told by a true ``Content-Length``, is refused before
    its signature is checked and before its delivery is noted."""
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    body = b"x" * (1024 * 1024 + 1)
    async with serving(app, mock) as served:
        reply = await served.http.post(
            "/backends/openai/events",
            content=body,
            headers=signed(body, webhook_id="msg_big"),
        )
        store = await app.resolve(Store)
        noted = await store.get(
            "b:openai:evt:" + hashlib.sha256(b"msg_big").hexdigest()
        )
    assert reply.status_code == 413
    assert reply.json()["error"] == "too_large"
    assert "msg_big" not in reply.text
    assert noted is None


async def test_a_chunked_body_over_a_mebibyte_is_413(engine) -> None:
    """HTTP-7: a body sent in pieces with no ``Content-Length`` is read only up to
    1 MiB, then refused."""
    app, mock = create_app(signed_config(engine)), OpenAIMock()
    piece = b"x" * 65536

    async def pieces():
        for _ in range(17):  # 17 x 64 KiB: one piece past 1 MiB
            yield piece

    async with serving(app, mock) as served:
        reply = await served.http.post(
            "/backends/openai/events",
            content=pieces(),
            headers=signed(b""),
        )
    assert reply.status_code == 413
    assert reply.json()["error"] == "too_large"
