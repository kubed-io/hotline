"""Epic #142 end to end: nothing of the old design is left in what ships, and the epic's parts
work together as people use them (the plan of #156)."""

from __future__ import annotations

import pathlib
import re

import pytest

pytestmark = pytest.mark.unit

REPO = pathlib.Path(__file__).resolve().parent.parent
WIKI = REPO / "wiki"

# The tokens of epic #142's table of what goes away, matched case-sensitively, line by line.
OLD_DESIGN = {
    # The members.
    "member_id": r"member_id",
    "member_key": r"member_key",
    "member_token": r"member_token",
    "HOTLINE_MEMBER": r"HOTLINE_MEMBER",
    "Hotline-Member": r"Hotline-Member",
    "/members": r"/members",
    "members.namespaces": r"members\.namespaces",
    "mailbox": r"mailbox",
    # Joining: the tools by name, quoted or in backticks, and the verb.
    "join or leave, by name": r"[\"'`](join|leave)[\"'`]",
    "the verb join": r"\bjoin(s|ed|ing)? (Hotline|and get mail)\b",
    # Presence.
    "join_ttl": r"join_ttl",
    "presence": r"presence",
    # The commands.
    "hotline member": r"hotline member",
    "hook claude": r"hook claude",
    # Reads.
    "nxt_": r"nxt_",
    "inbox/_next": r"inbox/_next",
    "inbox/take": r"inbox/take",
    "read address": r"read address",
    # Wakes.
    "wake/claim": r"wake/claim",
    "wake topic": r"wake topic",
    "redrive": r"redrive",
    "stuck": r"\bstuck\b",
    # One task per pair.
    "supersede": r"supersede",
    "pair index": r"pair index",
    # Labels.
    "Hotline-Labels": r"Hotline-Labels",
}

# A hit that must stay, by (path from the repository, token), with why it may.
ALLOWED = {
    ("kubed/hotline/domain/names.py", "the verb join"): (
        "MCP-41's text, which Dr K set on 2026-12-26"
    ),
    (
        "wiki/superpowers/specs/mcp-surface.md",
        "the verb join",
    ): "the same text, in MCP-41",
    ("wiki/superpowers/specs/mail.md", "Hotline-Labels"): (
        "MAIL-31, (not planned): the record that labels went"
    ),
    (
        "wiki/superpowers/specs/mail.md",
        "supersede",
    ): "MAIL-32 says nothing is superseded",
    ("wiki/superpowers/specs/http.md", "inbox/take"): "HTTP-5, (not planned)",
    ("wiki/superpowers/specs/state.md", "read address"): (
        "the upgrade note: what an older store holds that doesn't load"
    ),
    ("wiki/superpowers/specs/state.md", "pair index"): "the same upgrade note",
}


def _files(root: str) -> list[pathlib.Path]:
    """The shipped texts of a root. Not the dated plans, the changelog (its *Removed* names
    what went on purpose), nor the tests."""
    if root == "repo":
        return [
            *(
                p
                for p in (REPO / "kubed").rglob("*")
                if p.is_file() and p.suffix != ".pyc"
            ),
            *(p for p in (REPO / "generated").rglob("*") if p.is_file()),
            *(p for p in (REPO / "examples").rglob("*") if p.is_file()),
            REPO / "pyproject.toml",
            REPO / "README.md",
        ]
    return [
        *WIKI.glob("*.md"),
        *(p for p in (WIKI / "notes").rglob("*") if p.is_file()),
        *(p for p in (WIKI / "superpowers" / "specs").rglob("*") if p.is_file()),
    ]


@pytest.mark.parametrize("root", ["repo", "wiki"])
def test_nothing_of_the_old_design_is_left(root: str) -> None:
    """A token of epic #142's table of what goes away is found only where `ALLOWED` says why,
    and every allowance still has its hit (R14)."""
    if root == "wiki" and not (WIKI / "superpowers" / "specs").is_dir():
        pytest.skip("wiki submodule not initialized")
    tokens = {name: re.compile(pattern) for name, pattern in OLD_DESIGN.items()}
    hits: set[tuple[str, str]] = set()
    unallowed = []
    for path in _files(root):
        where = path.relative_to(REPO).as_posix()
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for number, line in enumerate(lines, 1):
            for name, token in tokens.items():
                if token.search(line):
                    hits.add((where, name))
                    if (where, name) not in ALLOWED:
                        unallowed.append(f"{where}:{number}: {name}")
    stale = [
        f"{where}: {name}"
        for where, name in ALLOWED
        if where.startswith("wiki/") == (root == "wiki") and (where, name) not in hits
    ]
    assert unallowed == [], f"the old design is back: {unallowed}"
    assert stale == [], f"an allowance with no hit: {stale}"
