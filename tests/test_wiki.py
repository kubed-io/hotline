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


def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CONFIG_FILE", "HOTLINE_AGENTS", "HOTLINE_BACKENDS", "A2A_ENABLED"):
        monkeypatch.delenv(name, raising=False)


def _written(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """Generate every page into a fresh wiki folder and return it."""
    _clean_env(monkeypatch)
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    monkeypatch.setattr(generate_wiki, "WIKI", wiki)
    assert generate_wiki.main([]) == 0
    return wiki


def test_generated_wiki_pages_are_current(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_wiki()
    _clean_env(monkeypatch)
    assert generate_wiki.main(["--check"]) == 0, (
        "the wiki's generated pages are out of date; run `python scripts/generate_wiki.py`"
    )


def test_a_stale_page_fails_the_check_and_a_regenerate_fixes_it(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wiki = _written(tmp_path, monkeypatch)
    with (wiki / "Tools.md").open("a", encoding="utf-8") as page:
        page.write("edited by hand\n")
    capsys.readouterr()
    assert generate_wiki.main(["--check"]) == 1
    err = capsys.readouterr().err
    assert "Tools.md" in err
    assert "Run `python scripts/generate_wiki.py` to regenerate." in err
    assert generate_wiki.main([]) == 0
    assert generate_wiki.main(["--check"]) == 0


def test_a_missing_page_fails_the_check(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = _written(tmp_path, monkeypatch)
    (wiki / "Endpoints.md").unlink()
    assert generate_wiki.main(["--check"]) == 1


def test_notes_follow_their_page_after_a_rule(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = _written(tmp_path, monkeypatch)
    (wiki / "notes").mkdir()
    (wiki / "notes" / "Configuration.notes.md").write_text(
        "Operator note.\n", encoding="utf-8"
    )
    assert generate_wiki.main([]) == 0
    page = (wiki / "Configuration.md").read_text(encoding="utf-8")
    assert page.endswith("\n---\n\nOperator note.\n")
    assert generate_wiki.main(["--check"]) == 0


def test_a_missing_wiki_fails_without_creating_it(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _clean_env(monkeypatch)
    wiki = tmp_path / "wiki"
    monkeypatch.setattr(generate_wiki, "WIKI", wiki)
    assert generate_wiki.main([]) == 1
    assert "not found" in capsys.readouterr().err
    assert not wiki.exists()


def test_an_unusable_app_is_exit_2(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _clean_env(monkeypatch)
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    monkeypatch.setattr(generate_wiki, "WIKI", wiki)
    monkeypatch.setattr(generate_wiki, "APP", "kubed.hotline.main:nope")
    assert generate_wiki.main(["--check"]) == 2
    assert "Run `python scripts/generate_wiki.py`" not in capsys.readouterr().err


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
