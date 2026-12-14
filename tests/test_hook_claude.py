"""``hotline hook claude <event>``: its input, its output, its exits (MBR-6)."""

from __future__ import annotations

import asyncio
import io
import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from kubed.mcp.store import StoreUnavailable

from kubed.hotline import hooks, member_cli
from kubed.hotline.domain import DEFAULT_TENANT, SendRequest
from kubed.hotline.hooks import claude
from kubed.hotline.hooks.state import SessionState, StateFile
from kubed.hotline.hub import Hub, Mail, Members, TaskRecords
from kubed.hotline.hub import mail as mail_module
from kubed.hotline.member_cli import Refused
from tests.member_seams import Loop, OnLoop, Setup

NOT_UNDERSTOOD = "hotline hook: the hook input was not understood\n"


def _run(argv, stdin: str, tmp_path: Path, **kwargs):
    out = io.StringIO()
    code = hooks.run(
        argv,
        {},
        stdin=io.StringIO(stdin),
        stdout=out,
        state_root=tmp_path / "state",
        **kwargs,
    )
    return code, out.getvalue()


@pytest.mark.parametrize(
    "argv",
    [[], ["claude"], ["codex", "Stop"], ["claude", "Bogus"], ["claude", "Stop", "x"]],
)
def test_an_unknown_harness_or_event_exits_1_with_usage(argv, tmp_path, capsys) -> None:
    code, out = _run(argv, "{}", tmp_path)
    assert code == 1
    assert out == ""
    assert capsys.readouterr().err.strip() == hooks.USAGE


@pytest.mark.parametrize(
    "stdin",
    ["", "nope", "[]", json.dumps({"session_id": "../x"}), "{}"],
)
def test_unreadable_input_exits_0_quietly(stdin, tmp_path, capsys) -> None:
    code, out = _run(["claude", "PostToolBatch"], stdin, tmp_path)
    assert code == 0
    assert out == ""
    assert capsys.readouterr().err == NOT_UNDERSTOOD


def test_an_input_is_never_echoed(tmp_path, capsys) -> None:
    code, out = _run(["claude", "Stop"], "secret-not-json", tmp_path)
    assert code == 0
    assert "secret-not-json" not in out + capsys.readouterr().err


def test_a_failure_is_quiet_and_exits_0(tmp_path, monkeypatch, capsys) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("do not print me")

    monkeypatch.setattr(claude, "handle", boom)
    stdin = json.dumps({"session_id": "S"})
    code, out = _run(["claude", "Stop"], stdin, tmp_path, members_of=lambda: None)
    assert (code, out) == (0, "")
    assert capsys.readouterr().err == "hotline hook: failed (RuntimeError)\n"


def test_render_shapes_each_events_output() -> None:
    for event in ("PostToolBatch", "UserPromptSubmit", "SessionStart"):
        assert json.loads(claude.render(event, "x")) == {
            "hookSpecificOutput": {"hookEventName": event, "additionalContext": "x"}
        }
    titled = json.loads(claude.render("SessionStart", "x", "code-245"))
    assert titled == {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": "x",
            "sessionTitle": "code-245",
        }
    }
    assert json.loads(claude.render("Stop", "x")) == {
        "decision": "block",
        "reason": "x",
    }
    for event in claude.EVENTS:
        if event == "SessionStart":
            assert claude.render(event, None) is None
            assert claude.render(event, None, "t") is not None
        else:
            assert claude.render(event, None) is None
    assert claude.render("SessionEnd", "x") is None
    assert claude.render("SessionEnd", "x", "t") is None


def test_claude_input_reads_what_it_needs_and_ignores_the_rest() -> None:
    got = claude.ClaudeInput.model_validate(
        {"session_id": "S", "cwd": "/w", "transcript_path": "/t", "agent_id": "a"}
    )
    assert (got.session_id, got.cwd, got.agent_id, got.stop_hook_active) == (
        "S",
        "/w",
        "a",
        False,
    )
    with pytest.raises(ValueError):
        claude.ClaudeInput.model_validate({"session_id": "../x"})


def test_mail_text_is_the_fixed_copy() -> None:
    text = claude.mail_text(
        "cluster/cluster-15",
        [
            {"from": "a/b", "task_id": "t1", "text": "one"},
            {"from": "c/d", "task_id": "t2", "text": "two"},
        ],
    )
    assert text == (
        "Hotline mail for cluster/cluster-15; answer with send_message(to=<from>), "
        "no task_id."
        "\n\nfrom a/b (task t1):\none"
        "\n\nfrom c/d (task t2):\ntwo"
    )


def test_a_notice_names_the_state_of_the_sessions_own_task() -> None:
    text = claude.mail_text(
        "cluster/alice",
        [{"from": "a/b", "task_id": "t1", "state": "completed", "text": "done"}],
    )
    assert text.endswith("\n\nfrom a/b (your task t1, completed):\ndone")


# --- SessionStart: bind a joined member or register the session (Task 4) ---

T0 = 1_000_000.0


@pytest.fixture
def loop() -> Iterator[Loop]:
    one = Loop()
    yield one
    one.close()


@pytest.fixture(params=["http", "store"])
def setup(request: pytest.FixtureRequest, app: Any, loop: Loop) -> Setup:
    return Setup(app, request.param, loop)


class Hook:
    """One session's hooks over ``setup``: its state root, clock and request log."""

    def __init__(self, setup: Setup, root: Path, env: dict[str, str]) -> None:
        self.setup, self.root, self.env, self.now = setup, root, env, T0
        self.requests: list[tuple[str, str]] = []
        self.timeouts: list[Any] = []

    def _log(self, request: Any) -> None:
        self.requests.append((request.method, request.url.path))

    def run(
        self,
        event: str,
        session_id: str = "S",
        out: Any = None,
        **fields: Any,
    ) -> tuple[int, str]:
        out = io.StringIO() if out is None else out
        seams: dict[str, Any]
        if self.setup.mode == "http":

            def factory(**kw: Any) -> Any:
                self.timeouts.append(kw.get("timeout"))
                return self.setup.client(event_hooks={"request": [self._log]}, **kw)

            seams = {"client_factory": factory}
        else:

            async def members() -> OnLoop:
                return OnLoop(await self.setup.app.resolve(Members), self.setup.loop)

            async def mail() -> OnLoop:
                return OnLoop(await self.setup.app.resolve(Mail), self.setup.loop)

            seams = {"members_of": members, "mail_of": mail}
        payload = json.dumps({"session_id": session_id, **fields})
        code = hooks.run(
            ["claude", event],
            self.env,
            stdin=io.StringIO(payload),
            stdout=out,
            state_root=self.root,
            now=lambda: self.now,
            **seams,
        )
        return code, out.getvalue() if isinstance(out, io.StringIO) else ""

    def state(self, session_id: str = "S") -> Any:
        return StateFile(self.root, "claude").load(session_id)

    def registers(self) -> int:
        return sum(1 for _, path in self.requests if path == "/members/register")


@pytest.fixture
def hook(setup: Setup, tmp_path: Path) -> Hook:
    return Hook(setup, tmp_path / "state", setup.env(HOTLINE_NAMESPACE="cluster"))


def specific(out: str) -> dict[str, Any]:
    return json.loads(out)["hookSpecificOutput"]


def joined_env(setup: Setup, capsys: Any, name: str = "code-245") -> dict[str, str]:
    argv = ["join", "--namespace", "selenium-flow", "--name", name]
    assert setup.cli(argv, setup.env()) == 0
    got = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    return setup.env(**got)


def roster(setup: Setup, tenant: str = DEFAULT_TENANT) -> list[Any]:
    async def read() -> list[Any]:
        members = await setup.app.resolve(Members)
        return [m.record for m in await members.roster(tenant)]

    return setup.loop.call(read())


def test_session_start_binds_a_joined_member(setup: Setup, tmp_path, capsys) -> None:
    env = joined_env(setup, capsys)
    token = env["HOTLINE_MEMBER_TOKEN"]
    one = Hook(setup, tmp_path / "state", env)
    code, out = one.run("SessionStart", source="startup")
    assert code == 0
    got = specific(out)
    assert got["additionalContext"].startswith(
        "You are selenium-flow/code-245 on Hotline."
    )
    assert got["sessionTitle"] == "code-245"
    record = setup.record("selenium-flow", "code-245")
    assert (record.member_id, record.name) == ("claude:S", "code-245")
    saved = one.state()
    assert saved.member_token is None and saved.joined
    assert token not in (tmp_path / "state" / "claude" / "S.json").read_text()
    # A session that names itself keeps its own title: no sessionTitle.
    other = joined_env(setup, capsys, name="code-246")
    two = Hook(setup, tmp_path / "other", other)
    code, out = two.run("SessionStart", "S2", session_title="other")
    assert code == 0
    assert "sessionTitle" not in specific(out)
    assert setup.record("selenium-flow", "code-246").name == "code-246"


def test_session_start_registers_a_session_by_its_name(
    hook: Hook, setup: Setup
) -> None:
    code, out = hook.run("SessionStart", source="startup", session_title="cluster-15")
    assert code == 0
    got = specific(out)
    assert got["additionalContext"].startswith("You are cluster/cluster-15 on Hotline.")
    assert "sessionTitle" not in got
    record = setup.record("cluster", "cluster-15")
    assert (record.member_id, record.harness) == ("claude:S", "claude")
    saved = hook.state()
    assert saved.member_key == record.member_key and saved.member_token
    assert not saved.joined


def test_a_session_with_no_title_gets_mbr1s_name(hook: Hook, setup: Setup) -> None:
    assert hook.run("SessionStart", source="startup")[0] == 0
    (member,) = roster(setup)
    assert re.fullmatch(r"claude-cluster-[0-9a-f]{4}", member.name)


def test_a_second_session_with_the_same_title_gets_a_suffix(
    hook: Hook, setup: Setup
) -> None:
    for sid in ("S1", "S2"):
        assert hook.run("SessionStart", sid, session_title="cluster-15")[0] == 0
    names = sorted(m.name for m in roster(setup))
    assert names[0] == "cluster-15"
    assert re.fullmatch(r"cluster-15-[0-9a-f]{4}", names[1])


def test_resume_keeps_the_member_and_its_name(hook: Hook, setup: Setup) -> None:
    hook.run("SessionStart", source="startup", session_title="cluster-15")
    key = hook.state().member_key
    hook.requests.clear()
    code, _ = hook.run("SessionStart", source="resume", session_title="cluster-15")
    assert code == 0
    assert hook.state().member_key == key
    assert [m.name for m in roster(setup)] == ["cluster-15"]
    if setup.mode == "http":
        assert hook.registers() == 0
        assert [p for _, p in hook.requests] == [
            f"/members/{key}/heartbeat",
            f"/members/{key}/inbox/take",
        ]


def test_the_tenant_is_hotline_tenant(hook: Hook, setup: Setup, capsys) -> None:
    hook.env["HOTLINE_TENANT"] = "work"
    assert hook.run("SessionStart", session_title="cluster-15")[0] == 0
    assert [m.name for m in roster(setup, "work")] == ["cluster-15"]
    assert roster(setup) == []
    capsys.readouterr()
    hook.env["HOTLINE_TENANT"] = "Bad Tenant"
    code, out = hook.run("SessionStart", "S2", session_title="cluster-16")
    err = capsys.readouterr().err
    assert (code, out) == (0, "")
    assert "HOTLINE_TENANT" in err and "Bad" not in err
    assert [m.name for m in roster(setup, "work")] == ["cluster-15"]
    assert roster(setup) == []


def test_a_joined_member_without_its_key_is_not_registered(
    hook: Hook, setup: Setup, capsys
) -> None:
    hook.env["HOTLINE_MEMBER"] = "selenium-flow/code-245"
    code, out = hook.run("SessionStart")
    assert (code, out) == (0, "")
    assert capsys.readouterr().err == (
        "hotline hook: HOTLINE_MEMBER is set without HOTLINE_MEMBER_KEY and "
        "HOTLINE_MEMBER_TOKEN\n"
    )
    assert roster(setup) == []


def test_a_taken_over_member_is_told_once(setup: Setup, tmp_path, capsys) -> None:
    env = joined_env(setup, capsys)
    one = Hook(setup, tmp_path / "state", env)
    assert one.run("SessionStart")[0] == 0
    joined_env(setup, capsys)  # the same name again: a new token
    one.now += 61
    code, out = one.run("UserPromptSubmit")
    assert code == 0
    assert specific(out)["additionalContext"] == claude.LOST.format(
        address="selenium-flow/code-245"
    )
    assert one.state().lost
    one.requests.clear()
    one.now += 61
    assert one.run("UserPromptSubmit") == (0, "")
    assert one.run("PostToolBatch") == (0, "")
    assert one.requests == []


def test_a_superseded_registration_registers_again(
    hook: Hook, setup: Setup, tmp_path: Path
) -> None:
    hook.run("SessionStart", session_title="cluster-15")
    first = hook.state()
    second = Hook(setup, tmp_path / "second", hook.env)
    assert second.run("SessionStart", session_title="cluster-15")[0] == 0
    assert second.state().member_key == first.member_key  # the same member
    hook.now += 61
    code, out = hook.run("UserPromptSubmit", session_title="cluster-15")
    assert code == 0
    assert "now" not in out  # no MOVED
    again = hook.state()
    assert again.address == first.address
    assert again.member_key == first.member_key
    assert again.member_token != first.member_token
    assert [m.name for m in roster(setup)] == ["cluster-15"]


# --- Mail delivered mid-turn, acknowledged once (Task 5) ---

ME = "cluster/cluster-15"


def mail_to(setup: Setup, docket: Any, text: str = "hello", to: str = ME) -> str:
    """A message from alice to ``to``; its task id."""
    from kubed.mcp.tasks import Docket

    async def go() -> str:
        setup.app.override(Docket, docket)
        hub = await setup.app.resolve(Hub)
        record = await hub.send(
            DEFAULT_TENANT, "alice", SendRequest(to=to, message=text), wait=0
        )
        return record.task_id

    return setup.loop.call(go())


def task_state(setup: Setup, task_id: str) -> str:
    async def read() -> str:
        records = await setup.app.resolve(TaskRecords)
        return (await records.get(DEFAULT_TENANT, task_id)).state.value

    return setup.loop.call(read())


def waiting(setup: Setup) -> int:
    async def read() -> int:
        mail = await setup.app.resolve(Mail)
        namespace, _, name = ME.partition("/")
        return await mail.waiting(DEFAULT_TENANT, namespace, name)

    return setup.loop.call(read())


@pytest.fixture
def member(hook: Hook) -> Hook:
    """``hook``, with its session already registered as ``cluster/cluster-15``."""
    assert hook.run("SessionStart", session_title="cluster-15")[0] == 0
    hook.requests.clear()
    return hook


@pytest.mark.parametrize("event", ["SessionStart", "UserPromptSubmit", "PostToolBatch"])
def test_each_event_delivers_waiting_mail(
    event: str, member: Hook, setup: Setup, docket
) -> None:
    task_id = mail_to(setup, docket)
    member.now += 61
    code, out = member.run(event, session_title="cluster-15")
    assert code == 0
    assert f"from alice (task {task_id}):\nhello" in specific(out)["additionalContext"]
    assert task_state(setup, task_id) == "working"
    assert waiting(setup) == 0
    member.now += 61
    code, out = member.run(event, session_title="cluster-15")
    assert code == 0
    assert "Hotline mail" not in out  # SessionStart still says who you are


def test_stop_blocks_once_with_the_mail(member: Hook, setup: Setup, docket) -> None:
    task_id = mail_to(setup, docket)
    code, out = member.run("Stop", session_title="cluster-15")
    assert code == 0
    assert json.loads(out) == {
        "decision": "block",
        "reason": claude.mail_text(
            ME, [{"from": "alice", "task_id": task_id, "text": "hello"}]
        ),
    }
    assert waiting(setup) == 0
    other = mail_to(setup, docket, "again")
    member.requests.clear()
    assert member.run("Stop", stop_hook_active=True) == (0, "")
    assert member.requests == []
    assert waiting(setup) == 1
    assert task_state(setup, other) == "submitted"


def test_a_subagents_hook_does_nothing(
    member: Hook, setup: Setup, docket, capsys
) -> None:
    mail_to(setup, docket)
    member.now += 61
    member.timeouts.clear()
    capsys.readouterr()
    code, out = member.run("PostToolBatch", session_title="cluster-15", agent_id="sub")
    assert (code, out) == (0, "")
    assert member.requests == [] and member.timeouts == []
    assert capsys.readouterr().err == ""
    assert waiting(setup) == 1  # still in the box: the main agent's to take


def test_stop_prints_nothing_to_a_taken_over_member(
    setup: Setup, tmp_path, capsys
) -> None:
    env = joined_env(setup, capsys)
    one = Hook(setup, tmp_path / "state", env)
    assert one.run("SessionStart")[0] == 0
    joined_env(setup, capsys)  # the same name again: a new token
    one.now += 61
    capsys.readouterr()
    assert one.run("Stop") == (0, "")
    assert not one.state().lost  # the next prompt or tool batch says so
    code, out = one.run("UserPromptSubmit")
    assert code == 0
    assert specific(out)["additionalContext"] == claude.LOST.format(
        address="selenium-flow/code-245"
    )


def test_stop_does_not_attach_or_say_who_you_are(hook: Hook, setup: Setup) -> None:
    root = hook.root
    assert Away().run("SessionStart", root, session_title="cluster-15")[0] == 0
    hook.now = T0 + 61  # Hotline is back
    assert hook.run("Stop", session_title="cluster-15") == (0, "")
    assert roster(setup) == []
    assert hook.state().member_key is None
    code, out = hook.run("UserPromptSubmit", session_title="cluster-15")
    assert code == 0
    assert specific(out)["additionalContext"].startswith(f"You are {ME}")


class Broken(io.StringIO):
    def write(self, text: str) -> int:
        raise OSError("closed")


def test_mail_is_acked_only_after_it_is_written(
    member: Hook, setup: Setup, docket
) -> None:
    mail_to(setup, docket)
    code, _ = member.run("PostToolBatch", out=Broken())
    assert code == 0
    assert waiting(setup) == 1


@pytest.fixture
def quick_retake(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mail_module, "RETAKE_IDLE", 0)


def test_a_failed_ack_is_owed_and_never_printed_twice(
    member: Hook, setup: Setup, docket, quick_retake, monkeypatch
) -> None:
    calls: list[list[str]] = []

    def spy(cls: type) -> None:
        real = cls.ack

        async def ack(self: Any, key: str, token: str, ids: list[str]) -> int:
            calls.append(ids)
            if len(calls) == 1:
                raise Refused("Hotline could not be reached", None)
            return await real(self, key, token, ids)

        monkeypatch.setattr(cls, "ack", ack)

    spy(member_cli.HttpTransport)
    spy(member_cli.DirectTransport)
    task_id = mail_to(setup, docket)
    code, out = member.run("PostToolBatch", session_title="cluster-15")
    assert code == 0
    assert f"(task {task_id})" in specific(out)["additionalContext"]
    (taken,) = calls[0]
    assert member.state().owed == [taken]
    assert waiting(setup) == 1
    code, out = member.run("PostToolBatch", session_title="cluster-15")
    assert (code, out) == (0, "")
    assert calls[1] == [taken]
    assert member.state().owed == []
    assert waiting(setup) == 0


def test_an_ack_that_fails_unexpectedly_is_owed_too(
    member: Hook, setup: Setup, docket, quick_retake, monkeypatch, capsys
) -> None:
    calls: list[list[str]] = []

    def spy(cls: type) -> None:
        real = cls.ack

        async def ack(self: Any, key: str, token: str, ids: list[str]) -> int:
            calls.append(ids)
            if len(calls) == 1:
                raise RuntimeError("not a refusal")
            return await real(self, key, token, ids)

        monkeypatch.setattr(cls, "ack", ack)

    spy(member_cli.HttpTransport)
    spy(member_cli.DirectTransport)
    task_id = mail_to(setup, docket)
    code, out = member.run("PostToolBatch", session_title="cluster-15")
    assert code == 0 and f"(task {task_id})" in specific(out)["additionalContext"]
    assert capsys.readouterr().err == "hotline hook: failed (RuntimeError)\n"
    assert member.state().owed == calls[0]
    assert member.run("PostToolBatch", session_title="cluster-15") == (0, "")
    assert calls[1] == calls[0]
    assert member.state().owed == []


def test_at_most_ten_messages_an_event(member: Hook, setup: Setup, docket) -> None:
    for number in range(12):
        mail_to(setup, docket, f"m{number}")
    _, first = member.run("PostToolBatch", session_title="cluster-15")
    assert specific(first)["additionalContext"].count("(task ") == 10
    _, second = member.run("PostToolBatch", session_title="cluster-15")
    assert specific(second)["additionalContext"].count("(task ") == 2
    assert member.run("PostToolBatch", session_title="cluster-15") == (0, "")


def test_heartbeats_at_most_once_a_minute(member: Hook, setup: Setup) -> None:
    start = member.now
    for later in (61, 91, 122):
        member.now = start + later
        assert member.run("PostToolBatch", session_title="cluster-15")[0] == 0
    if setup.mode == "http":
        beats = [p for _, p in member.requests if p.endswith("/heartbeat")]
        assert len(beats) == 2
    assert member.state().beat_at == start + 122


def test_a_new_title_moves_the_session_to_its_slug(
    member: Hook, setup: Setup, docket
) -> None:
    """A rename works as if the session had that name the whole time (MBR-1): the
    session registers again at once, is told its new address, and mail sent to the
    old one before is still its own."""
    key = member.state().member_key
    task_id = mail_to(setup, docket)
    member.now += 5  # not due: only the new title brings the call
    code, out = member.run("UserPromptSubmit", session_title="renamed")
    assert code == 0
    if setup.mode == "http":
        assert [p for _, p in member.requests if p.endswith("/register")]
    context = specific(out)["additionalContext"]
    assert claude.MOVED.format(address="cluster/renamed") in context
    assert f"(task {task_id})" in context
    record = setup.record("cluster", "renamed")
    assert (record.title, record.member_key) == ("renamed", key)
    assert member.state().address == "cluster/renamed"
    assert [m.name for m in roster(setup)] == ["renamed"]


# --- Quiet failure, and SessionEnd (Task 6) ---

UNREACHABLE = "hotline hook: Hotline is unreachable at HOTLINE_URL\n"
URL = "http://hotline.invalid"


class Away:
    """A Hotline that answers every request one way: unreachable, a status, a body.
    The default body is a Hotline route's refusal, so a 403 or 404 is Hotline's."""

    def __init__(
        self,
        status: int | None = None,
        body: str = '{"error": "refused", "detail": "refused"}',
    ) -> None:
        self.status, self.body = status, body
        self.paths: list[str] = []
        self.kwargs: list[dict[str, Any]] = []

    def factory(self, **kw: Any) -> httpx2.Client:
        self.kwargs.append(kw)

        def answer(request: httpx2.Request) -> httpx2.Response:
            self.paths.append(request.url.path)
            if self.status is None:
                raise httpx2.ConnectTimeout("timed out", request=request)
            return httpx2.Response(self.status, text=self.body)

        return httpx2.Client(transport=httpx2.MockTransport(answer), **kw)

    def run(
        self,
        event: str,
        root: Path,
        now: float = T0,
        session_id: str = "S",
        **fields: Any,
    ) -> tuple[int, str]:
        out = io.StringIO()
        code = hooks.run(
            ["claude", event],
            {"HOTLINE_URL": URL, "HOTLINE_NAMESPACE": "cluster"},
            stdin=io.StringIO(json.dumps({"session_id": session_id, **fields})),
            stdout=out,
            state_root=root,
            client_factory=self.factory,
            now=lambda: now,
        )
        return code, out.getvalue()


@pytest.mark.parametrize("event", ["SessionStart", "UserPromptSubmit", "PostToolBatch"])
def test_an_unreachable_hotline_is_quiet_and_bounded(event, tmp_path, capsys) -> None:
    away = Away()
    assert away.run(event, tmp_path / "state") == (0, "")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == UNREACHABLE
    assert URL not in captured.err
    assert away.kwargs and all(kw["timeout"] == 2.0 for kw in away.kwargs)


def test_an_unreachable_hotline_is_not_asked_again_for_a_minute(
    tmp_path, capsys
) -> None:
    away, root = Away(), tmp_path / "state"
    assert away.run("SessionStart", root)[0] == 0
    asked = len(away.paths)
    assert asked
    capsys.readouterr()
    assert away.run("PostToolBatch", root, T0 + 30) == (0, "")
    assert len(away.paths) == asked
    assert capsys.readouterr().err == ""
    assert away.run("PostToolBatch", root, T0 + 61) == (0, "")
    assert len(away.paths) > asked


def test_a_hotline_that_comes_back_is_joined_by_the_next_event(
    setup: Setup, tmp_path
) -> None:
    root = tmp_path / "state"
    assert Away().run("SessionStart", root, session_title="cluster-15")[0] == 0
    back = Hook(setup, root, setup.env(HOTLINE_NAMESPACE="cluster"))
    back.now = T0 + 61
    assert back.run("PostToolBatch")[0] == 0
    assert [(m.namespace, m.name) for m in roster(setup)] == [("cluster", "cluster-15")]
    assert back.state().address == ME


def test_no_transport_is_silent(tmp_path, capsys) -> None:
    root = tmp_path / "state"
    files = StateFile(root, "claude")
    files.save(SessionState(session_id="S", quiet_until=0, address="a/b"))
    code = hooks.run(
        ["claude", "PostToolBatch"],
        {},
        stdin=io.StringIO(json.dumps({"session_id": "S"})),
        stdout=io.StringIO(),
        state_root=root,
    )
    captured = capsys.readouterr()
    assert (code, captured.out, captured.err) == (0, "", "")
    assert files.load("S").quiet_until == 0


@pytest.mark.parametrize("event", claude.EVENTS)
@pytest.mark.parametrize(
    "away",
    [
        {"status": None},
        {"status": 403},
        {"status": 404},
        {"status": 409},
        {"status": 500},
        {"status": 200, "body": "<html>not json</html>"},
    ],
    ids=["unreachable", "403", "404", "409", "500", "not-json"],
)
def test_a_hook_never_exits_2(event, away, tmp_path, capsys) -> None:
    code, out = Away(**away).run(event, tmp_path / "state")
    assert (code, out) == (0, "")
    err = capsys.readouterr().err
    assert err.count("\n") <= 1
    assert URL not in err and "html" not in err


@pytest.mark.parametrize("event", claude.EVENTS)
def test_an_unexpected_error_names_its_type_only(
    event, tmp_path, monkeypatch, capsys
) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("secret")

    monkeypatch.setattr(claude, "handle", boom)
    assert Away().run(event, tmp_path / "state") == (0, "")
    assert capsys.readouterr().err == "hotline hook: failed (RuntimeError)\n"


def test_the_token_never_reaches_stdout_or_stderr(
    member: Hook, setup: Setup, docket, tmp_path, capsys
) -> None:
    hook = member
    seen = [hook.run("SessionStart", session_title="cluster-15")[1]]
    task_id = mail_to(setup, docket)
    for event in ("SessionStart", "UserPromptSubmit", "PostToolBatch", "Stop"):
        hook.now += 61
        seen.append(hook.run(event, session_title="cluster-15")[1])
    assert f"(task {task_id})" in "".join(seen)
    token = hook.state().member_token
    # A taken-over joined member.
    env = joined_env(setup, capsys)
    joined = Hook(setup, tmp_path / "joined", env)
    seen.append(joined.run("SessionStart")[1])
    joined_env(setup, capsys)
    joined.now += 61
    seen.append(joined.run("UserPromptSubmit")[1])
    seen.append(joined.run("SessionEnd")[1])
    seen.append(hook.run("SessionEnd")[1])
    captured = capsys.readouterr()
    everything = "".join(seen) + captured.out + captured.err
    for secret in (token, env["HOTLINE_MEMBER_TOKEN"]):
        assert secret and secret not in everything


def test_session_end_leaves_a_self_registered_member(
    member: Hook, setup: Setup
) -> None:
    assert member.state().member_key
    member.timeouts.clear()
    assert member.run("SessionEnd") == (0, "")
    record = setup.record("cluster", "cluster-15")
    assert record is None or record.left
    assert [m.name for m in roster(setup) if not m.left] == []
    assert member.state() is None
    assert not (member.root / "claude" / "S.json").exists()
    if setup.mode == "http":
        assert member.timeouts == [2.0, 1.0]  # the hook's, then the leave's


def test_session_end_never_leaves_a_joined_member(
    setup: Setup, tmp_path, capsys
) -> None:
    env = joined_env(setup, capsys)
    one = Hook(setup, tmp_path / "state", env)
    assert one.run("SessionStart")[0] == 0
    one.requests.clear()
    assert one.run("SessionEnd", reason="clear") == (0, "")
    record = setup.record("selenium-flow", "code-245")
    assert record is not None and not record.left
    assert one.state() is None
    assert not [p for m, p in one.requests if m == "DELETE"]
    assert one.run("SessionStart", session_id="S2")[0] == 0
    assert setup.record("selenium-flow", "code-245").member_id == "claude:S2"


def test_session_end_clears_its_state_even_when_hotline_is_down(
    member: Hook, tmp_path, capsys
) -> None:
    capsys.readouterr()
    away = Away()
    code, out = away.run("SessionEnd", member.root, member.now + 5)
    assert (code, out) == (0, "")
    assert not (member.root / "claude" / "S.json").exists()
    assert member.state() is None


def _direct(root: Path, members_of, now: float, session_id: str = "S", env=None):
    started = time.monotonic()
    code = hooks.run(
        ["claude", "PostToolBatch"],
        {"STORE_ENGINE": "memory", **(env or {})},
        stdin=io.StringIO(json.dumps({"session_id": session_id})),
        stdout=io.StringIO(),
        state_root=root,
        members_of=members_of,
        mail_of=members_of,
        now=lambda: now,
    )
    return code, time.monotonic() - started


def test_a_slow_store_is_cut_off_at_the_budget(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(hooks, "HOOK_BUDGET", 0.2)
    calls: list[int] = []

    async def never() -> None:
        calls.append(1)
        await asyncio.Event().wait()

    root = tmp_path / "state"
    code, took = _direct(root, never, T0)
    assert code == 0 and took < 2
    assert capsys.readouterr().out == ""
    asked = len(calls)
    assert asked
    # The budget ran out: as good as away, so the next event within the minute
    # makes no call and returns at once.
    code, took = _direct(root, never, T0 + 30)
    assert code == 0 and took < 0.1
    assert len(calls) == asked
    _direct(root, never, T0 + 61)
    assert len(calls) > asked


def test_an_unreachable_store_is_not_asked_again_for_a_minute(tmp_path, capsys) -> None:
    calls: list[int] = []

    async def down() -> None:
        calls.append(1)
        raise StoreUnavailable("down")

    root = tmp_path / "state"
    assert _direct(root, down, T0)[0] == 0
    asked = len(calls)
    assert asked
    assert "can't be reached" in capsys.readouterr().err
    assert _direct(root, down, T0 + 30)[0] == 0
    assert len(calls) == asked
    assert capsys.readouterr().err == ""


def test_a_joined_member_without_credentials_never_starts_the_quiet_minute(
    tmp_path,
) -> None:
    root = tmp_path / "state"
    env = {"HOTLINE_URL": URL, "HOTLINE_MEMBER": "a/b"}
    for _ in range(2):
        hooks.run(
            ["claude", "PostToolBatch"],
            env,
            stdin=io.StringIO(json.dumps({"session_id": "S"})),
            stdout=io.StringIO(),
            state_root=root,
            client_factory=Away().factory,
            now=lambda: T0,
        )
    saved = StateFile(root, "claude").load("S")
    assert saved is None or saved.quiet_until == 0


@pytest.mark.parametrize("title", ["x" * 201, "two\nlines", "!!!", "   "])
def test_a_title_hotline_refuses_falls_back_to_mbr1s_name(
    title, hook: Hook, setup: Setup
) -> None:
    code, out = hook.run("SessionStart", session_title=title)
    assert code == 0
    (only,) = roster(setup)
    assert re.fullmatch(r"claude-cluster-[0-9a-f]{4}", only.name), only.name
    assert only.namespace == "cluster"
    assert specific(out)["additionalContext"].startswith(f"You are cluster/{only.name}")


def test_a_refusal_goes_to_stderr_and_never_to_stdout(
    tmp_path, capsys, monkeypatch
) -> None:
    for status in (403, 409):
        code, out = Away(status).run("SessionStart", tmp_path / f"s{status}")
        assert (code, out) == (0, "")
    err = capsys.readouterr()
    assert err.out == ""
    assert all(line.startswith("hotline hook: ") for line in err.err.splitlines())
    out = io.StringIO()
    code = hooks.run(
        ["claude", "SessionStart"],
        {"HOTLINE_URL": URL, "HOTLINE_TENANT": "Not A Slug!"},
        stdin=io.StringIO(json.dumps({"session_id": "S"})),
        stdout=out,
        state_root=tmp_path / "t",
        client_factory=Away().factory,
    )
    err = capsys.readouterr()
    assert (code, out.getvalue(), err.out) == (0, "", "")
    assert err.err.startswith("hotline hook: ")
    assert "Not A Slug" not in err.err


@pytest.fixture
def failing_take(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    def spy(cls: type) -> None:
        async def take(self: Any, *_a: Any, **_k: Any) -> Any:
            calls.append(1)
            raise Refused("the take failed", 500)

        monkeypatch.setattr(cls, "take", take)

    spy(member_cli.HttpTransport)
    spy(member_cli.DirectTransport)
    return calls


def test_a_failed_take_after_attach_still_saves_the_registration(
    hook: Hook, setup: Setup, failing_take, monkeypatch
) -> None:
    code, _ = hook.run("SessionStart", session_title="cluster-15")
    assert code == 0 and failing_take
    first = hook.state()
    assert first.member_key and first.member_token
    monkeypatch.undo()
    hook.now += 5
    assert hook.run("PostToolBatch", session_title="cluster-15")[0] == 0
    assert hook.state().member_token == first.member_token
    assert [m.name for m in roster(setup)] == ["cluster-15"]


# --- The example settings and MCP config (Task 7) ---

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "claude-code"


def test_the_example_settings_hook_every_event() -> None:
    hooked = json.loads((EXAMPLES / "settings.json").read_text())["hooks"]
    assert list(hooked) == list(claude.EVENTS)
    for event, groups in hooked.items():
        [group] = groups
        assert "matcher" not in group
        [one] = group["hooks"]
        assert one == {
            "type": "command",
            "command": f"hotline hook claude {event}",
            "timeout": 5 if event == "SessionEnd" else 10,
        }


def test_the_example_mcp_config_carries_the_member_headers() -> None:
    servers = json.loads((EXAMPLES / "mcp.json").read_text())["mcpServers"]
    assert servers == {
        "hotline": {
            "type": "http",
            "url": "https://hotline.example.com/mcp",
            "headers": {
                "Hotline-Member-Key": "${HOTLINE_MEMBER_KEY:-}",
                "Hotline-Member-Token": "${HOTLINE_MEMBER_TOKEN:-}",
                "Hotline-Tenant": "${HOTLINE_TENANT:-default}",
            },
        }
    }


# --- What a saved state may be resumed by, and the cases the mutants showed ---


def test_a_state_from_another_tenant_is_started_afresh(
    hook: Hook, setup: Setup
) -> None:
    assert hook.run("SessionStart", session_title="cluster-15")[0] == 0
    assert hook.state().tenant is None
    hook.env["HOTLINE_TENANT"] = "work"
    hook.now += 5
    assert hook.run("PostToolBatch", session_title="cluster-15")[0] == 0
    assert hook.state().tenant == "work"
    assert [m.name for m in roster(setup, "work")] == ["cluster-15"]


def test_a_joined_state_resumed_without_the_job_starts_afresh(
    setup: Setup, tmp_path, capsys
) -> None:
    env = joined_env(setup, capsys)
    root = tmp_path / "state"
    assert Hook(setup, root, env).run("SessionStart")[0] == 0
    assert Hook(setup, root, env).state().joined
    capsys.readouterr()
    later = Hook(setup, root, setup.env(HOTLINE_NAMESPACE="cluster"))
    later.now = T0 + 5
    later.run("PostToolBatch", session_title="cluster-16")
    err = capsys.readouterr().err
    assert "no member key" not in err  # it did not carry the job's state on
    assert (
        not later.state().joined and later.state().address != "selenium-flow/code-245"
    )


def test_a_self_registered_state_resumed_in_a_job_binds_the_job_member(
    setup: Setup, tmp_path, capsys
) -> None:
    root = tmp_path / "state"
    StateFile(root, "claude").save(
        SessionState(session_id="S", address="cluster/old", member_key="mbr_old")
    )
    job = Hook(setup, root, joined_env(setup, capsys))
    job.now = T0 + 5
    assert job.run("PostToolBatch")[0] == 0
    assert job.state().joined
    assert job.state().address == "selenium-flow/code-245"
    assert setup.record("selenium-flow", "code-245").member_id == "claude:S"


def test_a_self_registered_session_with_no_title_gets_no_session_title(
    hook: Hook,
) -> None:
    code, out = hook.run("SessionStart", source="startup")
    assert code == 0
    assert "sessionTitle" not in specific(out)


@pytest.mark.parametrize("source", ["resume", "compact", "clear"])
def test_session_start_after_a_resume_says_who_you_are_again(
    source: str, member: Hook
) -> None:
    code, out = member.run("SessionStart", source=source, session_title="cluster-15")
    assert code == 0
    assert specific(out)["additionalContext"] == claude.YOU_ARE.format(address=ME)


def test_a_bind_to_a_member_id_held_elsewhere_is_quiet_and_not_asked_again(
    setup: Setup, tmp_path, capsys
) -> None:
    first = Hook(setup, tmp_path / "one", joined_env(setup, capsys))
    assert first.run("SessionStart", "S2")[0] == 0
    two = Hook(setup, tmp_path / "two", joined_env(setup, capsys, name="code-246"))
    capsys.readouterr()
    assert two.run("SessionStart", "S2") == (0, "")  # claude:S2 is code-245's
    assert capsys.readouterr().err == ""
    assert two.state("S2").lost
    two.requests.clear()
    two.now += 61
    assert two.run("UserPromptSubmit", "S2") == (0, "")
    assert two.requests == []


def test_a_leave_hotline_refuses_is_reported_unless_gone_or_taken_over(
    member: Hook, capsys
) -> None:
    saved, files = member.state(), StateFile(member.root, "claude")
    capsys.readouterr()
    for status, reported in ((403, False), (404, False), (500, True)):
        files.save(saved)
        assert Away(status).run("SessionEnd", member.root, member.now) == (0, "")
        err = capsys.readouterr().err
        assert err.startswith("hotline hook: ") if reported else err == ""
        assert member.state() is None  # the state goes either way


def test_session_end_in_the_quiet_minute_only_deletes_the_state(
    member: Hook, setup: Setup
) -> None:
    saved = member.state()
    saved.quiet_until = member.now + 1000
    StateFile(member.root, "claude").save(saved)
    member.requests.clear()
    assert member.run("SessionEnd") == (0, "")
    assert member.state() is None
    assert [r for r in member.requests if r[0] == "DELETE"] == []
    record = setup.record("cluster", "cluster-15")
    assert record is not None and not record.left
    # The record kept its name: a later session with the title comes back suffixed.
    assert member.run("SessionStart", "S2", session_title="cluster-15")[0] == 0
    assert member.state("S2").address != ME
    assert member.state("S2").address.startswith(ME + "-")
