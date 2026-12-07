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
