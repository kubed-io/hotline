"""An `a2a` turn's request, and a `Message` answer (BCK-25)."""

from __future__ import annotations

import gzip
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest

from kubed.hotline.backends import NoCredential
from kubed.hotline.backends.a2a import A2ABackend
from kubed.hotline.backends.outbound import StrangerClient
from kubed.hotline.domain import DataPart, TaskState, TextPart
from tests.mock_a2a import (
    CARD_PATH,
    ELSEWHERE,
    FOO,
    HITL_CARD,
    HITL_URI,
    KAGENT,
    RPC_URL,
    SOURCE,
    SOURCE_RPC,
    A2AMock,
    backend_on,
    bare,
    card_on,
    http,
    live,
    resolved,
    said,
    task,
)
from tests.mock_backends import FakeTask, text
from tests.stranger import guard

pytestmark = pytest.mark.unit


async def test_a_send_is_a_jsonrpc_send_message() -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [said("hello")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        await backend.send(agent, FakeTask(), "hi there")
    (seen,) = mock.seen
    assert seen.method == "SendMessage"
    assert seen.headers["a2a-version"] == "1.0"
    assert seen.headers["content-type"] == "application/json"
    assert "a2a-extensions" not in seen.headers
    message = seen.params["message"]
    assert (message["role"], message["parts"]) == ("ROLE_USER", [{"text": "hi there"}])
    assert message["messageId"] and "taskId" not in message
    assert "contextId" not in message, "the first turn has no remote context"
    assert seen.params["configuration"] == {"returnImmediately": True}
    assert set(seen.params) == {"message", "configuration"}, "no tenant, no metadata"


async def test_the_interfaces_tenant_is_echoed() -> None:
    mock = A2AMock(card_on(RPC_URL, tenant="t1"))
    mock.answers["SendMessage"] = [said("hello")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        await backend.send(agent, FakeTask(), "hi")
    assert mock.seen[0].params["tenant"] == "t1"


async def test_a_message_answer_completes_the_turn() -> None:
    answer = said("the pods are fine")
    data = {"data": {"pods": 3}, "mediaType": "application/json"}
    answer["result"]["message"]["parts"] += [data, {"url": "https://x.example/f"}]
    mock = A2AMock()
    mock.answers["SendMessage"] = [answer]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.send(agent, FakeTask(), "how are the pods?")
    assert (result.state, text(result)) == (TaskState.COMPLETED, "the pods are fine")
    assert result.message is not None
    assert result.message.parts == [
        TextPart(text="the pods are fine"),
        DataPart(data={"pods": 3}, mime_type="application/json"),
    ], "a part with neither text nor data is left out"
    assert result.cursor == "ctx-remote-1"
    assert result.backend_state == {"cursor": "ctx-remote-1"}


async def test_a_message_with_no_context_id_keeps_the_prior_cursor() -> None:
    """Review Focus 4."""
    mock = A2AMock()
    mock.answers["SendMessage"] = [said("ok", context_id=None)]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        task = FakeTask(backend_state={"cursor": "ctx-0"})
        result = await backend.send(agent, task, "go on")
    assert (result.cursor, result.backend_state) == ("ctx-0", {"cursor": "ctx-0"})


async def test_the_second_turn_sends_the_cursor_as_context_id() -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [said("one"), said("two")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        first = await backend.send(agent, FakeTask(), "one")
        await backend.send(agent, FakeTask(backend_state=first.backend_state), "two")
    assert mock.seen[1].params["message"]["contextId"] == "ctx-remote-1"


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (
            {"error": {"code": -32001, "message": "secret detail"}},
            "the agent answered an error (-32001)",
        ),
        ((200, "<html>busy</html>"), "the agent's response is not JSON"),
        (
            (200, {"jsonrpc": "2.0", "id": "1"}),
            "the agent's response could not be read",
        ),
        (
            {"result": {"message": {"role": "ROLE_AGENT"}}},
            "the agent's response could not be read",
        ),
        ((500, {"error": "secret detail"}), "the agent answered HTTP 500"),
        ((302, ""), "the agent answered HTTP 302; redirects are not followed"),
    ],
    ids=["rpc-error", "not-json", "no-result", "not-a-message", "500", "302"],
)
async def test_an_answer_that_is_no_result_fails_the_turn(
    answer: Any, status: str
) -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [answer]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.send(
            agent, FakeTask(backend_state={"cursor": "c"}), "hi"
        )
    assert (result.state, result.status_message) == (TaskState.FAILED, status)
    assert result.cursor == "c", "a failed turn keeps the cursor"
    assert len(mock.seen) == 1, "a redirect is not followed"


async def test_a_missing_header_reference_sends_nothing(tmp_path) -> None:
    mock = A2AMock()
    entry = {**KAGENT, "headers": {"x-user-id": "env://USER_ID"}}
    agent = await resolved([entry], [FOO], tmp_path=tmp_path)
    async with backend_on(mock.app) as backend:
        with pytest.raises(NoCredential):
            await backend.send(agent, FakeTask(), "hi")
    assert (mock.card_reads, mock.seen) == (0, [])


async def test_a_rotated_header_file_is_sent_next_time(tmp_path) -> None:
    """Review Focus 5."""
    user = tmp_path / "user"
    user.write_text("one")
    mock = A2AMock()
    mock.answers["SendMessage"] = [said("1"), said("2")]
    entry = {**KAGENT, "headers": {"x-user-id": f"file://{user}"}}
    agent = await resolved([entry], [FOO], tmp_path=tmp_path)
    async with backend_on(mock.app) as backend:
        await backend.send(agent, FakeTask(), "1")
        user.write_text("two")
        await backend.send(agent, FakeTask(), "2")
    assert [s.headers["x-user-id"] for s in mock.seen] == ["one", "two"]


async def test_hotlines_own_headers_win_over_a_header_key() -> None:
    mock = A2AMock(HITL_CARD)
    mock.answers["SendMessage"] = [said("ok")]
    headers = {
        "content-type": "text/plain",
        "a2a-version": "0.3",
        "AUTHORIZATION": "x",
        "A2A-Extensions": "other",
    }
    agent = await resolved([{**KAGENT, "headers": headers}], [FOO])
    async with backend_on(mock.app) as backend:
        await backend.send(agent, FakeTask(), "hi")
    seen = mock.seen[0].headers
    assert (
        seen["content-type"],
        seen["a2a-version"],
        seen["authorization"],
        seen["a2a-extensions"],
    ) == ("application/json", "1.0", "Bearer kagent-token", HITL_URI)


async def test_a_card_that_declares_the_extension_has_it_activated() -> None:
    """BCK-30 on every request, and neither of kagent's call-chain ids."""
    mock = A2AMock(HITL_CARD)
    mock.answers["SendMessage"] = [task("WORKING")]
    mock.answers["GetTask"] = [bare("COMPLETED", "done")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        sent = await backend.send(agent, FakeTask(), "hi")
        await backend.check(agent, FakeTask(backend_state=sent.backend_state))
    assert [(s.method, s.headers["a2a-extensions"]) for s in mock.seen] == [
        ("SendMessage", HITL_URI),
        ("GetTask", HITL_URI),
    ]
    chain = {"x-kagent-parent-context-id", "x-kagent-root-context-id"}
    assert not any(chain & set(s.headers) for s in mock.seen)


async def test_an_interface_on_another_origin_goes_through_the_guard_without_credentials() -> (
    None
):
    mock = A2AMock(card_on(f"https://{ELSEWHERE}/a2a"))
    strangers, _, network = guard({ELSEWHERE: [["8.8.8.8"]]}, http(said("far away")))
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app, strangers) as backend:
        result = await backend.send(agent, FakeTask(), "hi")
    assert (result.state, text(result)) == (TaskState.COMPLETED, "far away")
    (stream,) = network.streams
    written = stream.written.lower()
    assert b"post /a2a" in written and b"a2a-version: 1.0" in written
    assert b"authorization" not in written and b"x-user-id" not in written
    assert mock.seen == [], "the shared client sent nothing"


async def test_a_live_agents_card_on_its_sources_origin_carries_credentials() -> None:
    mock = A2AMock(card_on(SOURCE_RPC))
    mock.answers["SendMessage"] = [said("ok")]
    async with backend_on(mock.app) as backend:
        result = await backend.send(live(f"{SOURCE}{CARD_PATH}"), FakeTask(), "hi")
    assert result.state is TaskState.COMPLETED
    sent = [*mock.card_seen, *(s.headers for s in mock.seen)]
    assert [(h["authorization"], h["x-user-id"]) for h in sent] == [
        ("Bearer kagent-token", "hotline")
    ] * 2


async def test_a_request_to_a_stranger_reads_no_header(tmp_path) -> None:
    """Only the card read, on card_url's origin, carries the header: once the card is
    read, a missing reference doesn't stop the stranger's request (BCK-24)."""
    user = tmp_path / "user"
    user.write_text("hotline")
    mock = A2AMock(card_on(f"https://{ELSEWHERE}/a2a"))
    strangers, _, network = guard(
        {ELSEWHERE: [["8.8.8.8"], ["8.8.8.8"]]}, http(said("ok"))
    )
    entry = {**KAGENT, "headers": {"x-user-id": f"file://{user}"}}
    agent = await resolved([entry], [FOO], tmp_path=tmp_path)
    async with backend_on(mock.app, strangers) as backend:
        await backend.send(agent, FakeTask(), "1")
        user.unlink()
        result = await backend.send(agent, FakeTask(), "2")
    assert result.state is TaskState.COMPLETED
    assert len(network.streams) == 2


async def test_a_strangers_tls_failure_names_no_host() -> None:
    """Only the guard's WARNING names a stranger's host: a handshake that fails
    after the dial is named by its type (BCK-37)."""
    mock = A2AMock(card_on(f"https://{ELSEWHERE}/a2a"))
    strangers, _, _ = guard(
        {ELSEWHERE: [["8.8.8.8"]]},
        tls_failure=f"certificate is not valid for '{ELSEWHERE}'",
    )
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app, strangers) as backend:
        result = await backend.send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "could not reach the agent (ConnectError)",
    )


async def test_a_refused_interface_fails_with_the_guards_reason() -> None:
    """Review Focus 2: no fallback to the shared client, no credential sent."""
    mock = A2AMock(card_on(f"http://{ELSEWHERE}/a2a"))
    strangers, resolver, network = guard({ELSEWHERE: [["8.8.8.8"]]})
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app, strangers) as backend:
        result = await backend.send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == (
        TaskState.FAILED,
        "the agent's interface was refused: not https",
    )
    assert (mock.seen, network.dialled, dict(resolver.calls)) == ([], [], {})


MIB = 1_048_576


def zipped(mib: int) -> bytes:
    """A good answer behind ``mib`` MiB of blanks, a few KiB on the wire."""
    answer = {"jsonrpc": "2.0", "id": "1", **said("hello")}
    return gzip.compress(b" " * mib * MIB + json.dumps(answer).encode())


UNREAD = "the agent's response could not be read"
TOO_LARGE = ["agent kagent/foo: its answer could not be read (TooLarge)"]


@pytest.mark.parametrize("stranger", [False, True], ids=["configured", "stranger"])
@pytest.mark.parametrize(
    ("mib", "outcome", "logged"),
    [
        (7, (TaskState.COMPLETED, None), []),
        (8, (TaskState.FAILED, UNREAD), TOO_LARGE),
    ],
    ids=["under", "past"],
)
async def test_an_answer_past_eight_mib_decoded_fails(
    caplog: pytest.LogCaptureFixture,
    stranger: bool,
    mib: int,
    outcome: tuple[TaskState, str | None],
    logged: list[str],
) -> None:
    """BCK-25: counted as decoded, for every agent."""
    caplog.set_level(logging.WARNING, logger="kubed.hotline.backends.a2a")
    body = zipped(mib)
    assert len(body) < 100_000
    headers = {"content-type": "application/json", "content-encoding": "gzip"}
    mock = A2AMock()
    mock.answers["SendMessage"] = [(200, body, headers)]
    strangers, agent = StrangerClient(), await resolved([KAGENT], [FOO])
    if stranger:
        mock.card = card_on(f"https://{ELSEWHERE}/a2a")
        agent = live(SOURCE + CARD_PATH)
        head = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        head = f"HTTP/1.1 200 OK\r\n{head}Content-Length: {len(body)}\r\n\r\n"
        strangers, _, _ = guard({ELSEWHERE: [["8.8.8.8"]]}, head.encode() + body)
    async with backend_on(mock.app, strangers) as backend:
        result = await backend.send(agent, FakeTask(), "hi")
    assert (result.state, result.status_message) == outcome
    assert [
        r.getMessage() for r in caplog.records if r.name == "kubed.hotline.backends.a2a"
    ] == logged


async def test_a_long_answer_is_stopped_part_way() -> None:
    """The rest is never read, and an error's body isn't at all."""
    sent: list[int] = []

    class Endless(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(16):
                sent.append(1)
                yield b" " * MIB

    statuses = [200, 500]

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(200, json=card_on(RPC_URL))
        return httpx2.Response(statuses.pop(0), stream=Endless())

    agent = await resolved([KAGENT], [FOO])
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
        backend = A2ABackend(client, StrangerClient())
        cut = await backend.send(agent, FakeTask(), "hi")
        assert (cut.status_message, len(sent)) == (UNREAD, 9)
        failed = await backend.send(agent, FakeTask(), "hi")
    assert (failed.status_message, len(sent)) == ("the agent answered HTTP 500", 9)
