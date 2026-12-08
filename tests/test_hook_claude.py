"""``hotline hook claude <event>``: its input, its output, its exits (MBR-6)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from kubed.hotline import hooks
from kubed.hotline.hooks import claude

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


def test_a_subagents_hook_does_nothing(tmp_path, capsys) -> None:
    def factory(*_a, **_k):
        raise AssertionError("a subagent's hook made a call")

    stdin = json.dumps({"session_id": "S", "agent_id": "sub-1"})
    code, out = _run(
        ["claude", "PostToolBatch"], stdin, tmp_path, client_factory=factory
    )
    assert (code, out) == (0, "")
    assert capsys.readouterr().err == ""
    assert not (tmp_path / "state").exists()


def test_an_input_is_never_echoed(tmp_path, capsys) -> None:
    code, out = _run(["claude", "Stop"], "secret-not-json", tmp_path)
    assert code == 0
    assert "secret-not-json" not in out + capsys.readouterr().err


def test_a_failure_is_quiet_and_exits_0(tmp_path, monkeypatch, capsys) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("do not print me")

    monkeypatch.setattr(hooks, "_handle", boom)
    code, out = _run(["claude", "Stop"], json.dumps({"session_id": "S"}), tmp_path)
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
