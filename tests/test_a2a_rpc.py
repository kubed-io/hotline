"""A2A 1.0's JSON-RPC endpoint: the envelope, the version gate, the error table, and
GetTask, ListTasks and CancelTask (A2A-3, A2A-4, A2A-7, A2A-8, A2A-12 to A2A-15)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx2
import pytest
from kubed.mcp import QuickMCP
from kubed.mcp.store import StoreConflict, StoreUnavailable

from kubed.hotline.a2a import errors, mapping
from kubed.hotline.a2a.service import UNSUPPORTED
from kubed.hotline.caller import BAD_AGENT
from kubed.hotline.domain import (
    DEFAULT_TENANT,
    Artifact,
    DataPart,
    SendRequest,
    TaskNotFound,
    TaskQuery,
    TaskRecord,
    TaskState,
)
from kubed.hotline.hub import Hub, TaskRecords, turn_key
from kubed.hotline.main import create_app
from tests.a2a_client import rpc
from tests.conftest import AGENTS, BACKENDS, UNKEYABLE
from tests.fakes import completed, docketed, wire

pytestmark = pytest.mark.unit

OPS_A = {"name": "a", "namespace": "ops", "description": "Runs ops.", "backend": "main"}
ROSTER = [*AGENTS, OPS_A]
VERSION_TEXT = "A2A-Version must be 1.0 or 1.0.x: this server speaks A2A 1.0 only."
NOT_A_METHOD = (
    "That isn't an A2A 1.0 method; A2A 1.0 names them in PascalCase, such as "
    "SendMessage."
)
NOT_A_REQUEST = "The body isn't a JSON-RPC 2.0 request with a method and an id."
NO_PUSH = "Hotline doesn't send push notifications yet."
BAD_CALLER = BAD_AGENT
HELLO = {"message": {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "hi"}]}}
# How long a test lets a send wait for its turn, which the wired docket runs at once.
WAIT = 5.0


@pytest.fixture
def app(engine) -> QuickMCP:
    """The shared roster plus ``ops/a``, on each store engine; ``hub`` overrides its
    backend and Docket."""
    return create_app({**engine, "backends": BACKENDS, "agents": ROSTER})


@pytest.fixture
async def http(app, hub) -> AsyncIterator[httpx2.AsyncClient]:
    """A client of ``app``, made once ``hub`` has put its fakes in."""
    async with client_of(app) as c:
        yield c


def client_of(app: QuickMCP) -> httpx2.AsyncClient:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    return httpx2.AsyncClient(transport=transport, base_url="http://test")


def error_of(answer: httpx2.Response) -> tuple[int, str]:
    body = answer.json()
    assert set(body) == {"jsonrpc", "id", "error"}, body
    return body["error"]["code"], body["error"]["message"]


def result_of(answer: httpx2.Response) -> Any:
    assert answer.status_code == 200
    body = answer.json()
    assert set(body) == {"jsonrpc", "id", "result"}, body
    return body["result"]


def dumped(record: TaskRecord, **options: Any) -> dict[str, Any]:
    return mapping.task_of(record, **options).model_dump(
        mode="json", by_alias=True, exclude_none=True
    )


async def sent(
    hub: Hub, caller: str = "default/a2a", to: str = "assistant", **fields: Any
) -> TaskRecord:
    """A task the hub ran to its end with the backend's next result."""
    request = SendRequest(to=to, message="hi", **fields)
    return await hub.send(DEFAULT_TENANT, caller, request, wait=WAIT)


async def accepted(
    hub: Hub, caller: str = "default/a2a", to: str = "assistant"
) -> TaskRecord:
    """A submitted task, its turn queued and not run."""
    return (
        await hub.accept(DEFAULT_TENANT, caller, SendRequest(to=to, message="hi"))
    ).record


# --- The envelope (A2A-3, A2A-4, A2A-7) ---


async def test_not_json_is_32700(http) -> None:
    answer = await http.post(
        "/agents/assistant/a2a",
        content=b"{not json",
        headers={"A2A-Version": "1.0", "Content-Type": "application/json"},
    )
    assert answer.status_code == 400
    assert answer.json() == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "The body isn't JSON."},
    }


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            rb'{"jsonrpc":"2.0","id":1,"method":"GetTask","params":{"id":"a\ud800"}}',
            id="params-id",
        ),
        pytest.param(
            rb'{"jsonrpc":"2.0","id":1,"method":"ListTasks",'
            rb'"params":{"contextId":"\udc00b"}}',
            id="context-id",
        ),
        pytest.param(
            rb'{"jsonrpc":"2.0","id":"r\ud800","method":"ListTasks"}', id="rpc-id"
        ),
        pytest.param(
            b'{"jsonrpc":"2.0","id":1,"method":"GetTask","params":{"id":"a\xed\xa0\x80"}}',
            id="utf-8-encoded",
        ),
    ],
)
async def test_a_lone_surrogate_is_32700(http, caplog, body: bytes) -> None:
    """Fix round 1: a lone surrogate, escaped or encoded, is no store key, no log
    line and no answer can hold, so the body isn't JSON: never -32603 with a
    traceback, nor a 500."""
    with caplog.at_level(logging.DEBUG):
        answer = await http.post(
            "/agents/assistant/a2a",
            content=body,
            headers={"A2A-Version": "1.0", "Content-Type": "application/json"},
        )
    assert answer.status_code == 400
    assert answer.json() == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "The body isn't JSON."},
    }
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []


@pytest.mark.parametrize(
    ("body", "echoed"),
    [
        pytest.param(
            [{"jsonrpc": "2.0", "id": 1, "method": "ListTasks"}], None, id="batch"
        ),
        pytest.param({"jsonrpc": "2.0", "method": "ListTasks"}, None, id="no-id"),
        pytest.param(
            {"jsonrpc": "2.0", "id": True, "method": "ListTasks"}, None, id="bool-id"
        ),
        pytest.param({"jsonrpc": "1.0", "id": 7, "method": "ListTasks"}, 7, id="1.0"),
        pytest.param({"jsonrpc": "2.0", "id": "r1"}, "r1", id="no-method"),
    ],
)
async def test_not_a_request_is_32600(http, body: Any, echoed: Any) -> None:
    answer = await http.post(
        "/agents/assistant/a2a", json=body, headers={"A2A-Version": "1.0"}
    )
    assert answer.status_code == 400
    assert answer.json() == {
        "jsonrpc": "2.0",
        "id": echoed,
        "error": {"code": -32600, "message": NOT_A_REQUEST},
    }


@pytest.mark.parametrize(
    ("headers", "query"),
    [
        pytest.param({"A2A-Version": None}, "", id="none"),
        pytest.param({"A2A-Version": "0.3"}, "", id="header-0.3"),
        pytest.param({"A2A-Version": "1.1"}, "", id="header-1.1"),
        pytest.param({"A2A-Version": None}, "?A2A-Version=0.3", id="query-0.3"),
        pytest.param({"A2A-Version": None}, "?A2A-Version=1.1", id="query-1.1"),
        pytest.param({"A2A-Version": "0.3"}, "?A2A-Version=1.0", id="header-first"),
        pytest.param(
            {"A2A-Version": None}, "?A2A-Version=1.0.%D9%A3", id="non-ascii-digit"
        ),
    ],
)
async def test_no_version_is_refused_before_anything_runs(
    http, hub, docket, scripted, headers: dict, query: str
) -> None:
    wire(docket, hub)
    scripted.results = [completed()]
    answer = await rpc(
        http,
        "SendMessage",
        HELLO,
        path=f"/agents/assistant/a2a{query}",
        headers=headers,
        id=9,
    )
    assert answer.status_code == 200
    assert answer.json() == {
        "jsonrpc": "2.0",
        "id": 9,
        "error": {"code": -32009, "message": VERSION_TEXT},
    }
    assert scripted.sent == []
    assert docket.added == []
    page = await hub.list_tasks(
        DEFAULT_TENANT, "default/a2a", TaskQuery(agent="assistant")
    )
    assert page.tasks == []


async def test_a_1_0_x_version_in_the_query_alone_is_served(http) -> None:
    answer = await rpc(
        http,
        "ListTasks",
        path="/agents/assistant/a2a?A2A-Version=1.0.3",
        headers={"A2A-Version": None},
    )
    assert result_of(answer)["tasks"] == []


@pytest.mark.parametrize("method", ["message/send", "tasks/get", "getTask"])
async def test_0_3_method_names_are_not_found(http, method: str) -> None:
    code, text = error_of(await rpc(http, method, {"id": "tsk_1"}))
    assert (code, text) == (-32601, NOT_A_METHOD)
    assert method not in text


PUSH_CONFIG = [
    "CreateTaskPushNotificationConfig",
    "GetTaskPushNotificationConfig",
    "ListTaskPushNotificationConfigs",
    "DeleteTaskPushNotificationConfig",
]


@pytest.mark.parametrize("method", PUSH_CONFIG)
async def test_push_config_methods_are_32003(http, method: str) -> None:
    """A2A 1.0's PushNotificationNotSupportedError, as a2a-sdk's own server answers
    when the card's ``pushNotifications`` is false. A2A-17 serves them (Epic 2)."""
    answer = await rpc(http, method, {})
    assert answer.status_code == 200
    assert error_of(answer) == (-32003, NO_PUSH)


@pytest.mark.parametrize("method", sorted(UNSUPPORTED))
async def test_unsupported_methods_are_32004(http, method: str) -> None:
    assert method not in PUSH_CONFIG
    answer = await rpc(http, method, {})
    assert answer.status_code == 200
    assert error_of(answer) == (-32004, f"{method} isn't supported by Hotline.")


@pytest.mark.parametrize("params", [[], 0, False, "", [1], "x", 3.5])
async def test_params_that_arent_an_object_are_32602(http, params: Any) -> None:
    answer = await http.post(
        "/agents/assistant/a2a",
        json={"jsonrpc": "2.0", "id": 1, "method": "ListTasks", "params": params},
        headers={"A2A-Version": "1.0"},
    )
    assert error_of(answer) == (
        -32602,
        "Invalid params: Input should be a valid dictionary or instance of "
        "ListTasksRequest",
    )


async def test_null_or_missing_params_are_an_empty_object(http) -> None:
    for body in (
        {"jsonrpc": "2.0", "id": 1, "method": "ListTasks", "params": None},
        {"jsonrpc": "2.0", "id": 1, "method": "ListTasks"},
    ):
        answer = await http.post(
            "/agents/assistant/a2a", json=body, headers={"A2A-Version": "1.0"}
        )
        assert result_of(answer)["tasks"] == []


async def test_bad_params_are_32602(http) -> None:
    code, text = error_of(await rpc(http, "GetTask", {}))
    assert code == -32602
    assert text.startswith("Invalid params: id:")


async def test_a_bad_caller_is_32602(http) -> None:
    answer = await rpc(http, "ListTasks", {}, headers={"Hotline-Agent": "Not A Slug"})
    assert answer.status_code == 200
    assert error_of(answer) == (-32602, BAD_CALLER)


async def test_a_namespaced_caller_is_read(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [completed()]
    answer = await rpc(
        http, "SendMessage", HELLO, headers={"Hotline-Agent": "cluster/cluster-15"}
    )
    task_id = result_of(answer)["task"]["id"]
    record = await hub.get(DEFAULT_TENANT, "cluster/cluster-15", task_id)
    assert record.caller == "cluster/cluster-15"


async def test_a2a_reads_only_the_callers_agent(http, hub) -> None:
    """A2A routes by its URL: ``Hotline-Agents``, ``Hotline-Tools`` and
    ``Hotline-Tasks`` are never read, so never refused and never quoted."""
    record = await accepted(hub, caller="default/alice")
    ignored = {
        "Hotline-Agents": "UPPER",
        "Hotline-Tools": "bogus",
        "Hotline-Tasks": "bogus",
    }
    listed = await rpc(http, "ListTasks", {}, headers=ignored)
    assert result_of(listed)["tasks"] == []
    by_query = await rpc(
        http,
        "ListTasks",
        {},
        path="/agents/assistant/a2a?agents=SECRETVAL&tools=x&tasks=y",
    )
    assert result_of(by_query)["tasks"] == []
    found = await rpc(
        http,
        "GetTask",
        {"id": record.task_id},
        headers={**ignored, "Hotline-Agent": "alice"},
    )
    assert result_of(found)["id"] == record.task_id
    for answer in (listed, by_query, found):
        assert "UPPER" not in answer.text and "SECRETVAL" not in answer.text


async def test_the_caller_is_the_header_then_the_query_then_a2a(http, hub) -> None:
    record = await accepted(hub, caller="default/alice")
    params = {"id": record.task_id}

    by_header = await rpc(http, "GetTask", params, headers={"Hotline-Agent": "alice"})
    assert result_of(by_header)["id"] == record.task_id
    by_query = await rpc(
        http, "GetTask", params, path="/agents/assistant/a2a?agent=alice"
    )
    assert result_of(by_query)["id"] == record.task_id
    header_first = await rpc(
        http,
        "GetTask",
        params,
        path="/agents/assistant/a2a?agent=bob",
        headers={"Hotline-Agent": "alice"},
    )
    assert result_of(header_first)["id"] == record.task_id

    as_a2a = await rpc(http, "GetTask", params)
    assert error_of(as_a2a) == (-32001, f"Task '{record.task_id}' not found.")


async def test_an_a2a_request_with_a_name_makes_its_inbox(app, http) -> None:
    """MAIL-23: any request with a name; A2A's default caller has none."""
    from kubed.hotline.hub import Inboxes

    inboxes = await app.resolve(Inboxes)
    missing = await rpc(http, "GetTask", {"id": "tsk_1"})
    assert error_of(missing) == (-32001, "Task 'tsk_1' not found.")
    assert await inboxes.listing(DEFAULT_TENANT) == []
    named = await rpc(
        http, "GetTask", {"id": "tsk_1"}, headers={"Hotline-Agent": "ops/bot"}
    )
    assert error_of(named) == (-32001, "Task 'tsk_1' not found.")
    assert await inboxes.exists(DEFAULT_TENANT, "ops/bot")


async def test_the_answer_echoes_a_string_id(http) -> None:
    answer = await http.post(
        "/agents/assistant/a2a",
        json={"jsonrpc": "2.0", "id": "req-1", "method": "ListTasks"},
        headers={"A2A-Version": "1.0"},
    )
    assert answer.json()["id"] == "req-1"


# --- GetTask (A2A-12) ---


async def test_get_task(http, hub, docket, scripted, records) -> None:
    wire(docket, hub)
    scripted.results = [completed("hello")]
    record = await sent(hub)
    assert record.state == TaskState.COMPLETED
    stored = await records.get(DEFAULT_TENANT, record.task_id)

    whole = result_of(await rpc(http, "GetTask", {"id": record.task_id}))
    assert whole == dumped(stored)
    assert [m["role"] for m in whole["history"]] == ["ROLE_USER", "ROLE_AGENT"]
    assert whole["status"]["state"] == "TASK_STATE_COMPLETED"

    last = await rpc(http, "GetTask", {"id": record.task_id, "historyLength": 1})
    assert result_of(last)["history"] == whole["history"][1:]
    none = await rpc(http, "GetTask", {"id": record.task_id, "historyLength": 0})
    assert "history" not in result_of(none)

    negative = await rpc(http, "GetTask", {"id": record.task_id, "historyLength": -1})
    assert error_of(negative) == (-32602, "historyLength must be 0 or more.")


async def test_another_callers_or_agents_task_is_not_found(
    http, hub, scripted, records
) -> None:
    """Review Focus 3: nothing is read or cancelled across callers or endpoints."""
    bobs = await accepted(hub, caller="default/bob")
    ops = await accepted(hub, to="ops/a")
    for record in (bobs, ops):
        before = await records.get(DEFAULT_TENANT, record.task_id)
        for method in ("GetTask", "CancelTask"):
            answer = await rpc(http, method, {"id": record.task_id})
            assert error_of(answer) == (-32001, f"Task '{record.task_id}' not found.")
        assert await records.get(DEFAULT_TENANT, record.task_id) == before
    assert scripted.cancelled == []

    at_ops = await rpc(http, "GetTask", {"id": ops.task_id}, path="/agents/ops/a/a2a")
    assert result_of(at_ops)["id"] == ops.task_id


@pytest.mark.parametrize("method", ["GetTask", "CancelTask"])
@pytest.mark.parametrize("task_id", UNKEYABLE)
async def test_an_id_no_key_can_hold_is_32001(
    http, caplog, method: str, task_id: str
) -> None:
    """Dr K on PR #39: an id the store can't key is a missing task, not -32603 with
    a traceback logged per request."""
    with caplog.at_level(logging.DEBUG):
        answer = await rpc(http, method, {"id": task_id})
    assert answer.status_code == 200
    assert error_of(answer) == (-32001, f"Task '{task_id}' not found.")
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []


# --- ListTasks (A2A-13) ---


async def test_list_tasks(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    artifact = Artifact(artifact_id="art_1", parts=[DataPart(data={"n": 1})])
    scripted.results = [completed("one", artifacts=[artifact]), completed("two")]
    first = await sent(hub)
    second = await sent(hub)
    third = await accepted(hub)
    await accepted(hub, to="ops/a")
    await accepted(hub, caller="default/bob")

    page = result_of(await rpc(http, "ListTasks", {"pageSize": 2}))
    assert [t["id"] for t in page["tasks"]] == [third.task_id, second.task_id]
    assert (page["pageSize"], page["totalSize"]) == (2, 3)
    assert page["nextPageToken"]
    rest = result_of(
        await rpc(
            http, "ListTasks", {"pageSize": 2, "pageToken": page["nextPageToken"]}
        )
    )
    assert [t["id"] for t in rest["tasks"]] == [first.task_id]
    assert (rest["nextPageToken"], rest["totalSize"]) == ("", 3)

    whole = result_of(await rpc(http, "ListTasks", {}))
    assert whole["pageSize"] == 50
    assert all("artifacts" not in t for t in whole["tasks"])
    with_artifacts = result_of(await rpc(http, "ListTasks", {"includeArtifacts": True}))
    shown = {t["id"]: t.get("artifacts") for t in with_artifacts["tasks"]}
    assert shown[first.task_id] == [
        {
            "artifactId": "art_1",
            "parts": [{"data": {"n": 1}, "mediaType": "application/json"}],
        }
    ]
    assert shown[second.task_id] is None

    short = result_of(await rpc(http, "ListTasks", {"historyLength": 0}))
    assert all("history" not in t for t in short["tasks"])

    in_context = result_of(
        await rpc(http, "ListTasks", {"contextId": second.context_id})
    )
    assert [t["id"] for t in in_context["tasks"]] == [second.task_id]
    done = result_of(await rpc(http, "ListTasks", {"status": "TASK_STATE_COMPLETED"}))
    assert [t["id"] for t in done["tasks"]] == [second.task_id, first.task_id]
    rejected = result_of(
        await rpc(http, "ListTasks", {"status": "TASK_STATE_REJECTED"})
    )
    assert (rejected["tasks"], rejected["nextPageToken"], rejected["totalSize"]) == (
        [],
        "",
        0,
    )


async def test_list_tasks_filters_by_status_timestamp_after(
    http, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [completed("one"), completed("two"), completed("three")]
    first = await sent(hub)
    second = await sent(hub)
    third = await sent(hub)
    middle = dumped(second)["status"]["timestamp"]

    page = result_of(await rpc(http, "ListTasks", {"statusTimestampAfter": middle}))
    assert [t["id"] for t in page["tasks"]] == [third.task_id, second.task_id]
    assert page["totalSize"] == 2
    assert first.task_id not in [t["id"] for t in page["tasks"]]


async def test_list_tasks_reads_a_timestamp_with_an_offset_and_refuses_one_without(
    http, hub, docket, scripted
) -> None:
    """Review Focus 4: an offset names the same instant as its Z form."""
    wire(docket, hub)
    scripted.results = [completed("one"), completed("two")]
    await sent(hub)
    second = await sent(hub)
    zulu = dumped(second)["status"]["timestamp"]
    instant = datetime.fromisoformat(zulu)
    offset = instant.astimezone(timezone(timedelta(hours=2))).isoformat()
    assert offset.endswith("+02:00")

    by_z = result_of(await rpc(http, "ListTasks", {"statusTimestampAfter": zulu}))
    by_offset = result_of(
        await rpc(http, "ListTasks", {"statusTimestampAfter": offset})
    )
    assert [t["id"] for t in by_offset["tasks"]] == [t["id"] for t in by_z["tasks"]]
    assert by_offset["totalSize"] == by_z["totalSize"] == 1

    code, text = error_of(
        await rpc(http, "ListTasks", {"statusTimestampAfter": "2026-12-07T00:00:00"})
    )
    assert code == -32602
    assert "statusTimestampAfter" in text


@pytest.mark.parametrize(
    ("params", "text"),
    [
        ({"pageSize": 0}, "pageSize must be 1 to 100."),
        ({"pageSize": 101}, "pageSize must be 1 to 100."),
        ({"historyLength": -1}, "historyLength must be 0 or more."),
    ],
)
async def test_list_tasks_refuses_a_bad_bound(http, params: dict, text: str) -> None:
    assert error_of(await rpc(http, "ListTasks", params)) == (-32602, text)


@pytest.mark.parametrize("context_id", [c for c in UNKEYABLE if c])
async def test_list_tasks_in_a_context_no_key_can_hold_is_empty(
    http, hub, caplog, context_id: str
) -> None:
    """As a context with no tasks, never -32603 with a traceback logged."""
    await accepted(hub)
    with caplog.at_level(logging.DEBUG):
        answer = await rpc(http, "ListTasks", {"contextId": context_id})
    page = result_of(answer)
    assert (page["tasks"], page["nextPageToken"], page["totalSize"]) == ([], "", 0)
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_list_tasks_with_an_empty_context_id_has_no_filter(http, hub) -> None:
    """Ruling 2: A2A 1.0 is protobuf, where ``""`` is a string's default: an empty
    ``contextId`` is unset, as an empty ``pageToken`` is."""
    record = await accepted(hub)
    page = result_of(await rpc(http, "ListTasks", {"contextId": ""}))
    assert [t["id"] for t in page["tasks"]] == [record.task_id]


async def test_list_tasks_refuses_a_page_token_that_isnt_hotlines(http) -> None:
    answer = await rpc(http, "ListTasks", {"pageToken": "bm90IG91cnM="})
    assert error_of(answer) == (-32602, "pageToken is not one this server issued")


# --- CancelTask (A2A-14) ---


async def test_cancel_task(http, hub, docket, records) -> None:
    record = await accepted(hub)
    key = turn_key(DEFAULT_TENANT, record.task_id, 1)
    await records.update(
        DEFAULT_TENANT,
        record.task_id,
        lambda old: old.model_copy(
            update={"state": TaskState.WORKING, "turn": 1, "runner_key": key}
        ),
    )
    cancelled = result_of(await rpc(http, "CancelTask", {"id": record.task_id}))
    assert cancelled["id"] == record.task_id
    assert cancelled["status"]["state"] == "TASK_STATE_CANCELED"
    assert docket.cancelled == [key]

    again = await rpc(http, "CancelTask", {"id": record.task_id})
    assert error_of(again) == (
        -32002,
        f"Task '{record.task_id}' is already cancelled.",
    )
    missing = await rpc(http, "CancelTask", {"id": "tsk_missing"})
    assert error_of(missing) == (-32001, "Task 'tsk_missing' not found.")


# --- The error table (#35's split) ---


@pytest.mark.parametrize(
    ("raised", "text"),
    [
        (StoreConflict("hotline:task:tsk_secretkey"), errors.STORE_BUSY),
        (StoreUnavailable("redis://user:pw@host.example.com"), errors.STORE_DOWN),
        (ConnectionError("queue.example.com:6379 refused"), None),
    ],
)
async def test_store_errors_are_fixed_texts(
    http, monkeypatch, caplog, raised: Exception, text: str | None
) -> None:
    async def get(self: TaskRecords, tenant: str, task_id: str) -> TaskRecord | None:
        raise raised

    monkeypatch.setattr(TaskRecords, "get", get)
    with caplog.at_level(logging.DEBUG):
        answer = await rpc(http, "GetTask", {"id": "tsk_1"})
    assert answer.status_code == 200
    expected = text or errors.FAILED.format(type="ConnectionError")
    assert error_of(answer) == (-32603, expected)
    for secret in ("example.com", "tsk_secretkey", "user:pw"):
        assert secret not in answer.text
    assert "tsk_secretkey" not in caplog.text
    assert "user:pw" not in caplog.text


def test_the_poll_texts_name_get_task() -> None:
    assert errors.POLL_BUSY.format(task_id="tsk_1") == (
        "Hotline's store is busy; poll GetTask with id 'tsk_1'."
    )
    assert errors.POLL_DOWN.format(task_id="tsk_1") == (
        "Hotline's store can't be reached; poll GetTask with id 'tsk_1'."
    )
    assert errors.POLL_FAILED.format(type="OSError", task_id="tsk_1") == (
        "Hotline couldn't finish the call (OSError); poll GetTask with id 'tsk_1'."
    )


def test_refusals_name_the_task_once_it_was_taken() -> None:
    with pytest.raises(errors.A2AError) as busy, errors.refusals(lambda: "tsk_1"):
        raise StoreConflict("hotline:task:tsk_1")
    assert (busy.value.code, busy.value.message) == (
        -32603,
        errors.POLL_BUSY.format(task_id="tsk_1"),
    )
    with pytest.raises(errors.A2AError) as down, errors.refusals(lambda: "tsk_1"):
        raise StoreUnavailable("redis://host.example.com")
    assert down.value.message == errors.POLL_DOWN.format(task_id="tsk_1")
    with pytest.raises(errors.A2AError) as failed, errors.refusals(lambda: "tsk_1"):
        raise OSError("host.example.com")
    assert failed.value.message == errors.POLL_FAILED.format(
        type="OSError", task_id="tsk_1"
    )
    with pytest.raises(errors.A2AError) as passed, errors.refusals(lambda: "tsk_1"):
        raise errors.A2AError(-32004, "as it is")
    assert (passed.value.code, passed.value.message) == (-32004, "as it is")


# --- The endpoints (A2A-6, A2A-7) ---


async def test_the_default_endpoint(engine) -> None:
    app = create_app(
        {
            **engine,
            "backends": BACKENDS,
            "agents": ROSTER,
            "a2a": {"default_agent": "assistant"},
        }
    )
    docketed(app)
    hub = await app.resolve(Hub)
    mine = await accepted(hub)
    ops = await accepted(hub, to="ops/a")
    async with client_of(app) as http:
        found = await rpc(http, "GetTask", {"id": mine.task_id}, path="/a2a")
        assert result_of(found)["id"] == mine.task_id
        other = await rpc(http, "GetTask", {"id": ops.task_id}, path="/a2a")
        assert error_of(other)[0] == -32001


async def test_with_no_default_agent_the_default_endpoint_is_404(http) -> None:
    answer = await rpc(http, "ListTasks", path="/a2a")
    assert answer.status_code == 404
    assert answer.json() == {"error": "not_found", "detail": "No default agent."}


@pytest.mark.parametrize(
    "path", ["/agents/ghost/a2a", "/agents/ops/ghost/a2a", "/agents/nobody/a/a2a"]
)
async def test_an_rpc_to_an_unknown_agent_is_404(http, path: str) -> None:
    for answer in (
        await rpc(http, "ListTasks", path=path),
        await http.post(path, content=b"{not json"),
    ):
        assert answer.status_code == 404
        assert answer.json() == {"error": "not_found", "detail": "No such agent."}


async def test_a_disabled_agent_still_serves_reads(http, records) -> None:
    record = TaskRecord(
        tenant=DEFAULT_TENANT,
        task_id="tsk_reviewed",
        context_id="ctx_1",
        agent="default/reviewer",
        caller="default/a2a",
        state=TaskState.COMPLETED,
        created_at="2026-12-06T10:00:00Z",
        updated_at="2026-12-06T10:00:00Z",
    )
    await records.create(record)
    answer = await rpc(
        http, "GetTask", {"id": "tsk_reviewed"}, path="/agents/reviewer/a2a"
    )
    assert result_of(answer) == dumped(
        await records.get(DEFAULT_TENANT, "tsk_reviewed")
    )


# --- The tenant (TNT-6, TNT-10, A2A-7, A2A-8) ---

WORK, PERSONAL = "work", "personal"
DIFFER = "params.tenant and Hotline-Tenant name different tenants."
BAD_PARAMS_TENANT = "tenant must be a slug: lowercase letters, digits and hyphens, at most 64 characters."
TENANT_PATH = "/agents/assistant/a2a"


def with_tenant(tenant: Any, **fields: Any) -> dict[str, Any]:
    return {**HELLO, "tenant": tenant, **fields}


async def sent_in(http, tenant: Any = None, **kwargs: Any) -> str:
    """The id of the task a SendMessage in ``tenant`` made."""
    params = HELLO if tenant is None else with_tenant(tenant)
    return result_of(await rpc(http, "SendMessage", params, **kwargs))["task"]["id"]


async def where(hub: Hub, task_id: str) -> set[str]:
    """The tenants (of those a test uses) that hold the task."""
    found: set[str] = set()
    for tenant in (DEFAULT_TENANT, WORK, PERSONAL):
        try:
            await hub.get(tenant, "default/a2a", task_id)
        except TaskNotFound:
            continue
        found.add(tenant)
    return found


async def test_params_tenant_alone_routes_the_request(
    http, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [completed()]
    task_id = await sent_in(http, WORK)
    assert await where(hub, task_id) == {WORK}
    got = await rpc(http, "GetTask", {"id": task_id, "tenant": WORK})
    assert result_of(got)["id"] == task_id
    for params in ({"id": task_id}, {"id": task_id, "tenant": PERSONAL}):
        missing = await rpc(http, "GetTask", params)
        assert error_of(missing) == (-32001, f"Task '{task_id}' not found.")


async def test_a_header_alone_routes_it(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [completed()]
    task_id = await sent_in(http, headers={"Hotline-Tenant": WORK})
    assert await where(hub, task_id) == {WORK}


async def test_the_query_alone_routes_it(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [completed()]
    task_id = await sent_in(http, path=f"{TENANT_PATH}?tenant={WORK}")
    assert await where(hub, task_id) == {WORK}


async def test_params_tenant_and_header_that_differ_are_invalid_params(
    http, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [completed(), completed()]
    answer = await rpc(
        http, "SendMessage", with_tenant(WORK), headers={"Hotline-Tenant": PERSONAL}
    )
    assert answer.status_code == 200
    assert error_of(answer) == (-32602, DIFFER)
    assert scripted.sent == []
    for tenant in (DEFAULT_TENANT, WORK, PERSONAL):
        assert (
            await hub.list_tasks(tenant, "default/a2a", TaskQuery(agent="assistant"))
        ).tasks == []
    same = await rpc(
        http, "SendMessage", with_tenant(WORK), headers={"Hotline-Tenant": WORK}
    )
    assert await where(hub, result_of(same)["task"]["id"]) == {WORK}


async def test_an_empty_params_tenant_is_unset(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [completed(), completed()]
    blank = await sent_in(http, "")
    assert await where(hub, blank) == {DEFAULT_TENANT}
    spaces = await sent_in(http, "  ", headers={"Hotline-Tenant": WORK})
    assert await where(hub, spaces) == {WORK}


@pytest.mark.parametrize("tenant", ["Not A Slug", "a" * 65, "-x"])
async def test_a_bad_params_tenant_is_invalid_params_without_the_value(
    http, tenant: str
) -> None:
    answer = await rpc(http, "ListTasks", {"tenant": tenant})
    assert answer.status_code == 200
    assert error_of(answer) == (-32602, BAD_PARAMS_TENANT)
    assert tenant not in answer.text


@pytest.mark.parametrize("tenant", [5, True, ["work"], {"a": 1}, None])
async def test_a_non_string_tenant_is_invalid_params(http, tenant: Any) -> None:
    answer = await rpc(http, "ListTasks", {"tenant": tenant})
    assert error_of(answer) == (-32602, "tenant must be a string.")


async def test_every_method_takes_the_tenant(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [completed(), completed(), completed()]
    for tenant in (WORK, PERSONAL):
        other = PERSONAL if tenant == WORK else WORK
        # SendMessage and SendStreamingMessage.
        task_id = await sent_in(http, tenant)
        assert await where(hub, task_id) == {tenant}
        streamed = await rpc(http, "SendStreamingMessage", with_tenant(tenant))
        assert streamed.status_code == 200
        assert "data:" in streamed.text and "error" not in streamed.text, streamed.text
        # GetTask, ListTasks.
        got = await rpc(http, "GetTask", {"id": task_id, "tenant": tenant})
        assert result_of(got)["id"] == task_id
        listed = await rpc(http, "ListTasks", {"tenant": tenant})
        assert task_id in [t["id"] for t in result_of(listed)["tasks"]]
        theirs = await rpc(http, "ListTasks", {"tenant": other})
        assert task_id not in [t["id"] for t in result_of(theirs)["tasks"]]
        # CancelTask and SubscribeToTask find the task in its tenant only.
        for method in ("CancelTask", "SubscribeToTask"):
            lost = await rpc(http, method, {"id": task_id, "tenant": other})
            assert error_of(lost) == (-32001, f"Task '{task_id}' not found.")
        done = await rpc(http, "SubscribeToTask", {"id": task_id, "tenant": tenant})
        assert error_of(done)[0] == -32004  # found: it is settled
        cancelled = await rpc(http, "CancelTask", {"id": task_id, "tenant": tenant})
        assert error_of(cancelled)[0] == -32002  # found: it is not cancelable


async def test_the_order_of_refusals_is_unchanged(http) -> None:
    bad = {"Hotline-Tenant": "Not A Slug"}
    # The agent's 404 first, even for a body that isn't JSON.
    nowhere = await http.post(
        "/agents/nobody/a2a",
        content=b"{no",
        headers={"A2A-Version": "1.0", **bad},
    )
    assert nowhere.status_code == 404
    # Then the body, its shape, the version and the method, each before the tenant.
    raw = {"A2A-Version": "1.0", "Content-Type": "application/json", **bad}
    parse = await http.post(TENANT_PATH, content=b"{no", headers=raw)
    assert (parse.status_code, parse.json()["error"]["code"]) == (400, -32700)
    shape = await http.post(TENANT_PATH, json={"jsonrpc": "2.0"}, headers=raw)
    assert (shape.status_code, shape.json()["error"]["code"]) == (400, -32600)
    version = await rpc(http, "ListTasks", {}, headers={**bad, "A2A-Version": "0.3"})
    assert error_of(version)[0] == -32009
    push = await rpc(http, "GetTaskPushNotificationConfig", {}, headers=bad)
    assert error_of(push)[0] == -32003
    unsupported = await rpc(http, "GetExtendedAgentCard", {}, headers=bad)
    assert error_of(unsupported)[0] == -32004
    unknown = await rpc(http, "Nope", {}, headers=bad)
    assert error_of(unknown)[0] == -32601
    # Then the tenant, an agent that exists in default reaching it.
    last = await rpc(http, "ListTasks", {}, headers=bad)
    assert last.status_code == 200
    assert error_of(last)[0] == -32602 and "Not A Slug" not in last.text


async def test_an_agent_not_in_the_tenant_is_404(app, http) -> None:
    from kubed.hotline.domain import Registration
    from kubed.hotline.hub import Members

    members = await app.resolve(Members)
    await members.register(WORK, Registration(namespace="repo", name="cluster-1"))
    path = "/agents/repo/cluster-1/a2a"
    seen = await rpc(http, "ListTasks", {"tenant": WORK}, path=path)
    assert result_of(seen)["tasks"] == []
    for params in ({"tenant": PERSONAL}, {}):
        gone = await rpc(http, "ListTasks", params, path=path)
        assert (gone.status_code, gone.json()) == (
            404,
            {"error": "not_found", "detail": "No such agent."},
        )


async def test_the_default_endpoint_takes_the_tenant_too(
    engine, scripted, docket
) -> None:
    from kubed.mcp.tasks import Docket

    from kubed.hotline.backends.openai_responses import OpenAIResponsesBackend

    chosen = create_app(
        {
            **engine,
            "backends": BACKENDS,
            "agents": ROSTER,
            "a2a": {"default_agent": "assistant"},
        }
    )
    chosen.override(OpenAIResponsesBackend, scripted)
    chosen.override(Docket, docket)
    hub = await chosen.resolve(Hub)
    wire(docket, hub)
    scripted.results = [completed()]
    async with client_of(chosen) as http:
        answer = await rpc(http, "SendMessage", with_tenant(WORK), path="/a2a")
        task_id = result_of(answer)["task"]["id"]
        assert await where(hub, task_id) == {WORK}
        lost = await rpc(http, "GetTask", {"id": task_id}, path="/a2a")
        assert error_of(lost) == (-32001, f"Task '{task_id}' not found.")
        bad = await rpc(http, "ListTasks", {"tenant": "No Slug"}, path="/a2a")
        assert error_of(bad)[0] == -32602
