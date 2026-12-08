"""The namespace a session takes when it names none (MAIL-1)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from kubed.hotline.workspace import workspace_namespace

pytestmark = pytest.mark.unit


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "checkout"
    path.mkdir()
    git(path, "init", "-q")
    return path


def test_the_environment_wins(repo: Path) -> None:
    git(repo, "remote", "add", "origin", "https://example.com/org/other.git")
    assert workspace_namespace(repo, {"HOTLINE_NAMESPACE": "Ops_Team"}) == "ops-team"


@pytest.mark.parametrize(
    "remote",
    [
        "https://github.com/kubed-io/selenium-flow.git",
        "git@github.com:kubed-io/Selenium_Flow.git",
        "https://example.com/kubed-io/selenium-flow/",
    ],
)
def test_a_git_remote_names_the_repository(repo: Path, remote: str) -> None:
    git(repo, "remote", "add", "origin", remote)
    assert workspace_namespace(repo, {}) == "selenium-flow"


def test_no_remote_uses_the_directory(repo: Path) -> None:
    assert workspace_namespace(repo, {}) == "checkout"


def test_a_first_remote_other_than_origin_is_used(repo: Path) -> None:
    git(repo, "remote", "add", "upstream", "https://example.com/org/the-repo.git")
    assert workspace_namespace(repo, {}) == "the-repo"


def test_a_directory_that_does_not_exist_is_still_named(tmp_path: Path) -> None:
    assert workspace_namespace(tmp_path / "My Repo", {}) == "my-repo"


def test_nothing_sluggable_is_default(tmp_path: Path) -> None:
    bare = tmp_path / "___"
    bare.mkdir()
    assert workspace_namespace(bare, {}) == "default"
    assert workspace_namespace(bare, {"HOTLINE_NAMESPACE": "!!!"}) == "default"


def test_git_missing_falls_back(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git(repo, "remote", "add", "origin", "https://example.com/org/the-repo.git")
    monkeypatch.setenv("PATH", "")
    assert workspace_namespace(repo, {}) == "checkout"


def test_a_long_name_is_cut_to_a_valid_slug(tmp_path: Path) -> None:
    long = tmp_path / ("a" * 63 + "-" + "b" * 20)
    long.mkdir()
    found = workspace_namespace(long, {})
    assert found == "a" * 63
    assert len(found) <= 64


def test_a_hung_git_costs_one_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``hotline member join`` with no ``--namespace``: a ``git`` that never answers
    is waited for once, never once per lookup (#53)."""
    import httpx2

    from kubed.hotline import workspace
    from kubed.hotline.member_cli import run

    bin_dir, calls = tmp_path / "bin", tmp_path / "calls"
    bin_dir.mkdir()
    fake = bin_dir / "git"
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\nexec sleep 30\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(workspace, "GIT_TIMEOUT", 0.5)
    sent: list[bytes] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.content)
        joined = {"member_key": "mbr_k", "member_token": "mtk_t", "address": "w/a"}
        return httpx2.Response(200, json=joined)

    def factory(**kw: object) -> httpx2.Client:
        return httpx2.Client(transport=httpx2.MockTransport(answer), **kw)

    where = tmp_path / "work-dir"
    where.mkdir()
    env = {"HOTLINE_URL": "http://test"}
    assert run(["join", "--name", "a"], env, where, client_factory=factory) == 0
    assert len(calls.read_text().splitlines()) == 1
    assert b'"namespace":"work-dir"' in sent[0]
