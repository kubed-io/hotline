"""Wiki generation and structure checks."""

from __future__ import annotations

import pathlib
import sys

import pytest

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parent.parent
WIKI = REPO / "wiki"

sys.path.insert(0, str(REPO / "scripts"))
import generate_wiki  # noqa: E402


def _require_wiki() -> None:
    if not (WIKI / "Home.md").exists():
        pytest.skip("wiki submodule not initialized")


def test_generated_wiki_pages_are_current() -> None:
    _require_wiki()
    for path, expected in generate_wiki.pages().items():
        actual = path.read_text(encoding="utf-8") if path.exists() else None
        assert actual == expected, (
            f"{path.relative_to(REPO)} is out of date; run `python scripts/generate_wiki.py`"
        )


def test_wiki_notes_do_not_shadow_root_pages() -> None:
    _require_wiki()
    notes_dir = WIKI / "notes"
    if not notes_dir.is_dir():
        return
    root_names = {p.name for p in WIKI.glob("*.md")}
    for note in notes_dir.rglob("*.md"):
        assert note.name not in root_names, (
            f"{note.relative_to(REPO)} shadows root wiki page {note.name}; "
            "name notes <Page>.notes.md instead"
        )
