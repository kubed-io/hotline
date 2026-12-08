"""Claude Code's hooks end to end (MBR-6, MBR-8, MBR-16): the real composition, its
lifespan and Docket worker, the hook run as ``hotline hook claude`` on a thread over
the served app, and the member's MCP connection answering with the headers the example
config carries. The hook's inputs are recorded shapes of Claude Code's own."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest

from kubed.hotline import hooks
from kubed.hotline.domain import TaskState
from kubed.hotline.main import create_app
from kubed.hotline.member_cli import run
from tests.member_seams import Bridge
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, Served, config, serving, stored

pytestmark = pytest.mark.unit

KEY = "Hotline-Member-Key"
TOKEN = "Hotline-Member-Token"
SESSION = "5d3a6c52-0a1e-4f7e-9d0c-111111111111"


def build(engine: dict[str, Any]) -> Any:
    return create_app({**config(engine), "members": {}})


async def hook(
    served: Served,
    root: Path,
    environ: dict[str, str],
    event: str,
    **fields: Any,
) -> tuple[int, str]:
    """``hotline hook claude <event>`` on a thread, its input a recorded shape; its
    exit code and stdout."""
    loop = asyncio.get_running_loop()
    out = io.StringIO()
    payload = {
        "session_id": SESSION,
        "transcript_path": "/home/user/.claude/projects/x/t.jsonl",
        "cwd": "/work/repo",
        "hook_event_name": event,
        **fields,
    }
    code = await asyncio.to_thread(
        hooks.run,
        ["claude", event],
        {**environ, "HOTLINE_URL": "http://test"},
        stdin=io.StringIO(json.dumps(payload)),
        stdout=out,
        state_root=root,
        client_factory=lambda **kw: httpx2.Client(transport=Bridge(served, loop), **kw),
    )
    return code, out.getvalue()


async def join(served: Served, namespace: str, name: str, capfd: Any) -> dict[str, str]:
    """``hotline member join``: the variables a job would export."""
    loop = asyncio.get_running_loop()
    code = await asyncio.to_thread(
        run,
        ["join", "--namespace", namespace, "--name", name],
        {"HOTLINE_URL": "http://test"},
        None,
        client_factory=lambda **kw: httpx2.Client(transport=Bridge(served, loop), **kw),
    )
    out, err = capfd.readouterr()
    assert (code, err) == (0, "")
    return dict(line.split("=", 1) for line in out.splitlines())


async def test_blank_member_headers_are_no_member(engine) -> None:
    """``${VAR:-}`` gives blank headers outside a job: the call is its agent's."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            await served.http.post(
                "/members/register", json={"namespace": "default", "name": "bob"}
            )
            headers = {KEY: "", TOKEN: "", "Hotline-Agent": "alice"}
            async with served.mcp(headers, mode="legacy") as client:
                sent = (
                    await client.call_tool(
                        "send_message",
                        {"to": "bob", "message": "hi", "wait_seconds": 0},
                    )
                ).structured_content
            record = await stored(app, sent["task_id"], "default/alice")
    assert sent["state"] == "submitted"
    assert record.state == TaskState.SUBMITTED


async def test_a_runner_session_gets_its_mail_and_answers_it(
    engine, tmp_path, capfd
) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            env = await join(served, "selenium-flow", "code-245", capfd)
            code, out = await hook(
                served, tmp_path, env, "SessionStart", source="startup"
            )
            assert code == 0
            started = json.loads(out)["hookSpecificOutput"]
            assert started["additionalContext"].startswith(
                "You are selenium-flow/code-245 on Hotline."
            )
            async with served.mcp({"Hotline-Agent": "alice"}, mode="legacy") as alice:
                sent = (
                    await alice.call_tool(
                        "send_message",
                        {
                            "to": "selenium-flow/code-245",
                            "message": "run the suite",
                            "wait_seconds": 0,
                        },
                    )
                ).structured_content
            task_id = sent["task_id"]
            code, out = await hook(
                served, tmp_path, env, "PostToolBatch", tool_calls=[]
            )
            assert code == 0
            batch = json.loads(out)["hookSpecificOutput"]
            assert batch["hookEventName"] == "PostToolBatch"
            assert (
                f"from alice (task {task_id}):\nrun the suite"
                in (batch["additionalContext"])
            )
            member = {
                KEY: env["HOTLINE_MEMBER_KEY"],
                TOKEN: env["HOTLINE_MEMBER_TOKEN"],
            }
            async with served.mcp(member, mode="legacy") as runner:
                answered = (
                    await runner.call_tool(
                        "send_message",
                        {"to": "alice", "message": "done", "wait_seconds": 0},
                    )
                ).structured_content
            record = await stored(app, task_id, "default/alice")
    assert answered["task_id"] == task_id
    assert record.state == TaskState.COMPLETED
    [reply] = [m for m in record.messages if m.role == "agent"]
    assert [p.text for p in reply.parts] == ["done"]


async def test_a_registered_session_gets_mail_sent_to_its_name(
    engine, tmp_path
) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with asyncio.timeout(ENDS):
            env = {"HOTLINE_NAMESPACE": "cluster"}
            code, _ = await hook(
                served,
                tmp_path,
                env,
                "SessionStart",
                source="startup",
                session_title="cluster-15",
            )
            assert code == 0
            async with served.mcp({"Hotline-Agent": "alice"}, mode="legacy") as alice:
                sent = (
                    await alice.call_tool(
                        "send_message",
                        {
                            "to": "cluster/cluster-15",
                            "message": "hello",
                            "wait_seconds": 0,
                        },
                    )
                ).structured_content
            code, out = await hook(
                served,
                tmp_path,
                env,
                "UserPromptSubmit",
                prompt="go on",
                session_title="cluster-15",
            )
            assert code == 0
            got = json.loads(out)["hookSpecificOutput"]
            record = await stored(app, sent["task_id"], "default/alice")
    assert f"from alice (task {sent['task_id']}):\nhello" in got["additionalContext"]
    assert record.state == TaskState.WORKING
