"""Epic #142 end to end: nothing of the old design is left in what ships, and the epic's parts
work together as people use them (the plan of #156)."""

from __future__ import annotations

import asyncio
import json
import pathlib
import re
from datetime import timedelta
from typing import Any

import pytest

from kubed.hotline.hub import notifications as notifications_module
from kubed.hotline.hub import records as records_module
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving
from tests.sockets import socket
from tests.test_inbox import DOCS, mail_rows
from tests.test_listen import ALICE, SECRET, listened, mail, renewing_fast, status
from tests.test_shown_e2e import read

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


# --- A cold start (#156's Task 2) ---

COLD = "web/code-12"
COLD_HOOK = {
    "kind": "webhook",
    "addresses": "web/*",
    "url": "https://hooks.example.com/notify",
}


async def test_a_cold_start_is_notified_until_a_job_answers(
    engine, monkeypatch
) -> None:
    """Mail to a name no job has used yet is notified, again and again, until a job
    connects under it, takes the message and answers it; then the series stops, and the
    sender's socket hears the outcome (MAIL-23, MAIL-34, MAIL-36, MCP-43). No
    notification carries the message's text."""
    # Repeat 1 is otherwise due 30 s after repeat 0 (MAIL-36), on Docket's own clock.
    monkeypatch.setattr(notifications_module, "PAUSES", (0.3,))
    app = create_app({**config(engine), "notifiers": [COLD_HOOK]})
    mock = OpenAIMock()

    def notified() -> list[dict[str, Any]]:
        return [s.json for s in mock.requests if s.path == "/notify"]

    async with (
        serving(app, mock) as served,
        asyncio.timeout(ENDS),
        served.mcp(ALICE, mode="legacy") as alice,
        socket(served.asgi, await listened(alice)) as ws,
    ):
        await ws.accepted()
        await ws.silent(0.2)
        sent = await alice.call_tool(
            "send_message", {"to": COLD, "message": SECRET, "wait_seconds": 0}
        )
        task_id = sent.structured_content["task_id"]
        await until(lambda: len(notified()) >= 2, timeout=ENDS)
        async with served.mcp({"Hotline-Agent": COLD}, mode="legacy") as job:
            taken = await read(job, "a2a://inbox/next")
            await job.call_tool(
                "send_message",
                {
                    "to": taken["message"]["from"],
                    "task_id": taken["message"]["task_id"],
                    "message": "done",
                    "wait_seconds": 0,
                },
            )
        task = await read(alice, f"a2a://tasks/{task_id}")
        frame = await ws.text()
        outcome = await read(alice, "a2a://inbox/next")
        # The real-time contract: the series repeats on Docket's own clock. A repeat
        # already on its way at the answer lands within a pause; after it, more than
        # three pauses with none sent, and the socket says nothing more.
        await ws.silent(0.5)
        counted = len(notified())
        await ws.silent(1.0)
        bodies = notified()
    assert sent.structured_content["state"] == "submitted"
    first, second = bodies[:2]
    assert (first["address"], first["repeat"]) == (COLD, 0)
    assert (second["address"], second["repeat"]) == (COLD, 1)
    assert second["notification_id"] == first["notification_id"]
    assert (taken["message"]["text"], taken["message"]["from"]) == (SECRET, "alice")
    assert taken["message"]["task_id"] == task_id
    assert (task["state"], task["message"]) == ("completed", "done")
    assert frame == (
        f"Your message to {COLD} ended (completed): "
        "read a2a://inbox/next until its message is null"
    )
    assert (outcome["message"]["task_id"], outcome["message"]["text"]) == (
        task_id,
        "done",
    )
    assert len(bodies) == counted
    assert SECRET not in json.dumps(bodies)


# --- An answer after ten minutes (#156's Task 3) ---


async def test_an_answer_after_ten_minutes_reaches_the_listening_chat(
    engine, monkeypatch
) -> None:
    """The epic's ten minutes (R18) on path B: a chat that sent and returned at once
    hears the answer that comes 600 s on ``records.clock`` later, once, on its socket,
    and takes it once from its inbox (MAIL-34, MCP-43). Its open socket keeps its name
    online through the ten minutes, still under the socket's hour."""
    now = renewing_fast(monkeypatch)
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(DOCS, mode="legacy") as docs,
        served.mcp(ALICE, mode="legacy") as alice,
        socket(served.asgi, await listened(alice)) as ws,
    ):
        await ws.accepted()
        await ws.silent(0.2)
        task_id = await mail(alice, to="docs")
        taken = await read(docs, "a2a://inbox/next")
        later = now + timedelta(minutes=10)
        monkeypatch.setattr(records_module, "clock", lambda: later)
        await ws.silent(0.2)
        await mail(docs, to="alice", task_id=task_id, message="pong")
        online = await status(docs, "alice")
        frame = await ws.text()
        # The real-time contract: told once, so nothing more reaches the socket.
        await ws.silent(0.5)
        outcome = await read(alice, "a2a://inbox/next")
        listed = [r for r in await mail_rows(alice) if task_id in r["uri"]]
        again = await read(alice, "a2a://inbox/next?wait=0")
    assert taken["message"]["task_id"] == task_id
    assert online == "online"
    assert frame == (
        "Your message to docs ended (completed): "
        "read a2a://inbox/next until its message is null"
    )
    assert (outcome["message"]["task_id"], outcome["message"]["text"]) == (
        task_id,
        "pong",
    )
    assert listed == []
    assert again["message"] is None
