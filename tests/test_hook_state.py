"""A session's state file (MBR-21): one 0600 file per session in a 0700 directory."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from kubed.hotline.hooks.state import (
    OWED_MAX,
    SESSION_ID,
    SessionState,
    StateFile,
    state_root,
)


def _files(tmp_path: Path) -> StateFile:
    return StateFile(tmp_path / "hooks", "claude")


def test_state_root_follows_xdg_state_home(tmp_path, monkeypatch):
    assert (
        state_root({"XDG_STATE_HOME": str(tmp_path)}) == tmp_path / "hotline" / "hooks"
    )
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert state_root({}) == tmp_path / "home" / ".local/state/hotline/hooks"
    assert (
        state_root({"XDG_STATE_HOME": ""})
        == tmp_path / "home" / ".local/state/hotline/hooks"
    )


def test_a_saved_state_reads_back_and_is_0600_in_a_0700_dir(tmp_path):
    files = _files(tmp_path)
    state = SessionState(
        session_id="abc-1",
        tenant="t1",
        address="ns/name",
        member_key="key",
        member_token="tok",
        title="work",
        beat_at=12.5,
        owed=["m1"],
    )
    files.save(state)
    assert files.load("abc-1") == state
    path = files.path("abc-1")
    assert path == tmp_path / "hooks" / "claude" / "abc-1.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_load_of_a_missing_state_is_none(tmp_path):
    assert _files(tmp_path).load("nope") is None


def test_save_replaces_the_file_whole(tmp_path):
    files = _files(tmp_path)
    files.save(SessionState(session_id="s", title="first", owed=["a", "b"]))
    files.save(SessionState(session_id="s", title="second", lost=True))
    got = files.load("s")
    assert got is not None
    assert (got.title, got.lost, got.owed) == ("second", True, [])
    assert [p.name for p in files.path("s").parent.iterdir()] == ["s.json"]


def test_delete_removes_the_file_and_is_idempotent(tmp_path):
    files = _files(tmp_path)
    files.save(SessionState(session_id="s"))
    files.delete("s")
    files.delete("s")
    assert files.load("s") is None


def test_a_symlinked_state_file_is_refused(tmp_path):
    files = _files(tmp_path)
    files.save(SessionState(session_id="other"))
    target = tmp_path / "target.json"
    target.write_text('{"session_id": "s", "title": "kept"}')
    link = files.path("s")
    link.symlink_to(target)
    assert files.load("s") is None
    with pytest.raises(OSError):
        files.save(SessionState(session_id="s", title="changed"))
    assert target.read_text() == '{"session_id": "s", "title": "kept"}'


@pytest.mark.parametrize("bad", ["", "../x", "a/b", ".x", "a" * 129])
def test_an_unsafe_session_id_is_refused(tmp_path, bad):
    files = _files(tmp_path)
    for call in (files.path, files.load, files.delete):
        with pytest.raises(ValueError):
            call(bad)
    with pytest.raises(ValueError):
        files.save(SessionState(session_id=bad))
    assert not (tmp_path / "hooks").exists()


def test_a_session_id_of_the_documented_shape_is_accepted():
    assert SESSION_ID.fullmatch("a" * 128)
    assert SESSION_ID.fullmatch("A1._-x")


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        "[1, 2]",
        '{"session_id": "s", "beat_at": "late"}',
        '{"title": "no id"}',
    ],
)
def test_a_corrupt_state_reads_as_none(tmp_path, body):
    files = _files(tmp_path)
    path = files.path("s")
    path.parent.mkdir(parents=True)
    path.write_text(body)
    assert files.load("s") is None


def test_a_state_of_another_session_reads_as_none(tmp_path):
    files = _files(tmp_path)
    path = files.path("s")
    path.parent.mkdir(parents=True)
    path.write_text('{"session_id": "other"}')
    assert files.load("s") is None


def test_unknown_fields_are_ignored(tmp_path):
    files = _files(tmp_path)
    path = files.path("s")
    path.parent.mkdir(parents=True)
    path.write_text('{"session_id": "s", "future": 1}')
    assert files.load("s") == SessionState(session_id="s")


def test_the_token_is_never_in_the_repr():
    state = SessionState(session_id="s", member_token="sekret-token")
    assert "sekret-token" not in repr(state)
    assert "sekret-token" not in str(state)


def test_owed_keeps_the_newest_1000():
    state = SessionState(session_id="s", owed=["old"])
    state.owe([f"m{i}" for i in range(OWED_MAX + 5)])
    assert len(state.owed) == OWED_MAX
    assert state.owed[-1] == f"m{OWED_MAX + 4}"
    assert state.owed[0] == "m5"
    assert "old" not in state.owed
