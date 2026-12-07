"""The namespace a session takes when it names none (MAIL-1)."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

from .domain import slug_of

DEFAULT = "default"
GIT_TIMEOUT = 5


def workspace_namespace(cwd: Path, environ: Mapping[str, str]) -> str:
    """``HOTLINE_NAMESPACE``, else the repository name of ``origin`` (else of the first
    remote), else the working directory's name; a slug, ``default`` if none is left.

    Git is best effort: a missing binary, a timeout, or no repository falls back."""
    named = environ.get("HOTLINE_NAMESPACE")
    if named:
        return slug_of(named) or DEFAULT
    remote = _remote_url(cwd)
    name = _repository_of(remote) if remote else ""
    return slug_of(name or cwd.resolve().name) or DEFAULT


def _git(cwd: Path, *args: str) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _remote_url(cwd: Path) -> str:
    url = _git(cwd, "remote", "get-url", "origin")
    if url:
        return url
    first = next(iter(_git(cwd, "remote").split()), "")
    return _git(cwd, "remote", "get-url", first) if first else ""


def _repository_of(url: str) -> str:
    """The last segment of a remote's path, without ``.git``."""
    segments = [s for s in re.split(r"[/:]", url.split("?")[0]) if s]
    last = segments[-1] if segments else ""
    return last.removesuffix(".git")
