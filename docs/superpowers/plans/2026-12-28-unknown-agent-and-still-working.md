# An unknown agent names the inboxes, and a running task says to wait: Implementation Plan (#197)

> **History.** Planned on 2026-12-28 on the branch `issue-197`, against `main` at 85c91d6, from
> #197's design, which Dr K approved. He chose how a running task's own status and the hint
> combine (`own-status`: its own message, then the hint, on the read and the send alike). The
> spec is the wiki's `superpowers/specs/mcp-surface.md`. This plan finishes no draft: it adds a
> *(proposed)* part to MCP-9, MCP-13 and MCP-18, each with its Mismatch. The spec carries no
> history; this plan holds the order and the decisions. Line numbers were checked against the
> branch at planning time.
>
> #198 may change these texts to name `a2a://agents`. Whichever of the two merges second updates
> the other's texts.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On MCP, the unknown-agent refusal with no selection says that chats' inboxes take mail
too, and a task still `submitted` or `working` says to read it again with `?wait=30`, both on a
read of `a2a://tasks/{task_id}` and in a send's result. A2A answers as it does now.

**Architecture:** The refusal keeps one writer, `Directory.unknown`, which picks one of two
templates by whether there is a selection; the unselected one ends with a new `Words` field, so
each door says its own. The running-task text gets one writer, `hints.still_working`, called by
the send's `_answer` and by the library's `task` hook.

**Tech Stack:** Python 3.11+, pydantic, kubed-mcp (`kubed.mcp.gateway`, `kubed.mcp.resources`),
pytest.

**Spec:** the wiki's `superpowers/specs/mcp-surface.md`: MCP-9 (task 1), MCP-13 and MCP-18
(task 2). MCP-11 already says the read and the call say the same, and MCP-24's selected text
stands.

The plan is small enough to build without subagents.

## Global Constraints

- Python 3.11 floor: no 3.12+ syntax.
- A hub text that names a tool or an argument is a template rendered through `Words`
  (`HotlineError.worded`), never an f-string (AGENTS.md).
- Every address Hotline writes into a tool result goes through `hints.written` (GW-11).
- A2A's texts do not change: `a2a/errors.py`'s `WORDS` renders today's words, and
  `a2a/mapping.py` reads the stored `record.status_message`, which nothing here writes.
- `CHANGELOG.md`: only `[Unreleased]`, one short user-facing line per task.

## Design

1. **Two templates in `hub/directory.py`.** `UNKNOWN_AGENT` becomes the unselected text,
   `"Unknown agent '{agent}'. Available agents: {listed}. {unlisted}"`, and a new
   `UNKNOWN_SELECTED` keeps MCP-24's,
   `"Unknown agent '{agent}'. Available agents in this session's Hotline-Agents selection: {listed}. {inspect} to inspect."`.
   `Directory.unknown` (`directory.py:396-420`) picks by `scope.items is None` and drops `where`.
   The list is built as now: no inbox without a selection.
2. **`Words.unlisted`** (`domain/errors.py:15`), commented `# the unselected unknown-agent
   refusal's end: that inboxes take mail too, and where to see them all`. `MCP_WORDS.unlisted =
   "Chats' inboxes take mail too. Read a2a://agents/_index.md to see them all."`;
   `a2a.errors.WORDS.unlisted = "Call GET /agents to inspect."`, so A2A's text is unchanged
   (A2A reads no selection, so it only ever renders the unselected template). `inspect` stays:
   the selected template uses it. `NotAccepted`'s ghost text is the same refusal, so it changes
   with it.
3. **`hints.still_working(view: TaskView) -> TaskView`** in `mcp/hints.py`: for a view in
   `RUNNING`, a copy whose `status_message` is the join below; any other view as it is. It is pure
   but for `written`, and never raises on a view (a running view's `status_message` is
   `str | None`).
   - The hint is `written(STILL_WORKING.format(task_id=view.task_id))`. Only the hint is written:
     the own message can be a backend's progress text (`TaskRecords.progress`), and GW-11 covers
     the addresses Hotline writes, not an agent's.
   - The own message is `(view.status_message or "").rstrip()`. Empty: the hint alone. Ends in
     `.`, `!` or `?`: `f"{own} {hint}"`. Otherwise `f"{own}. {hint}"`.
4. **One home for the constants.** `STILL_WORKING` and `RUNNING` move from `mcp/tools.py:86-90`
   to `mcp/hints.py`. `tools.py` imports `RUNNING` from `hints` for its control flow;
   `hints._links` uses `RUNNING` in place of its own tuple. Tests that read
   `tools.STILL_WORKING` read `hints.STILL_WORKING`.
5. **Both MCP views of a running task go through it.** `tools._answer` (`tools.py:460-466`)
   becomes `hints.still_working(await _view(...))`. `A2ALibrary.task` (`library.py:383-393`)
   wraps its `TaskView.of(...)` in it. kubed-mcp also writes a library read's addresses;
   `written` is idempotent, so the second write leaves the text as it is.

## Review Focus

1. A backend's progress text that ends in a newline or spaces: the hint follows the trimmed text,
   and a blank one is no own message (task 2, `test_hints.py`).
2. An own message that already ends in `?` or `!`: no `.` is added (task 2, `test_hints.py`).
3. Behind a gateway prefix, the read's hint carries the prefix once, never `hl+hl+`
   (task 2, `test_prefix.py`).
4. Under a selection, the refusal and the ghost keep MCP-24's text, with no inbox sentence
   (task 1: the existing selected tests stay as they are and must pass unchanged).
5. A task in `input_required` or ended reads as before: MCP-11's prompt, or its own status alone
   (task 2, `test_hints.py`).

---

### Task 1: The unknown-agent refusal says inboxes take mail too (MCP-9)

**Files:**
- Modify: `kubed/hotline/domain/errors.py:15-43` (`Words.unlisted`, `MCP_WORDS`)
- Modify: `kubed/hotline/a2a/errors.py:58-65` (`WORDS.unlisted`)
- Modify: `kubed/hotline/hub/directory.py:46-47`, `:396-420` (templates, `unknown`)
- Modify: `wiki/superpowers/specs/mcp-surface.md` (MCP-9)
- Modify: `CHANGELOG.md` (`[Unreleased]` → `### Changed`)
- Test: `tests/test_tools.py`, `tests/test_directory.py`, `tests/test_hub_accept.py`,
  `tests/test_visibility.py`, `tests/test_accepts.py`, `tests/test_prefix.py`

**Interfaces:**
- Produces: `Words.unlisted: str`; `directory.UNKNOWN_AGENT` (unselected) and
  `directory.UNKNOWN_SELECTED`. `Directory.unknown`'s signature does not change.

**Seams:**
- `send_message` called through the in-process MCP client (`tests/test_tools.py`,
  `test_visibility.py`, `test_prefix.py` over HTTP): the words a chat sees, with the prefix.
  Catches a template or `Words` value that renders wrong on MCP; misses A2A.
- `Directory.unknown(...)` rendered with `str()` and with `.text_for(a2a.errors.WORDS)`
  (`tests/test_tools.py::test_an_unknown_agent_says_to_read_the_directory`): one template, both
  doors' words. Catches an A2A text that changed. No other seam is added.

- [ ] **Step 1: Update the pinned unselected texts to the new one.** Each of these expects
  `"Unknown agent '<x>'. Available agents: <list>. Chats' inboxes take mail too. Read a2a://agents/_index.md to see them all."`:
  `tests/test_tools.py:219-221` and `:236-238`, `tests/test_directory.py:194-197` and `:204-206`,
  `tests/test_hub_accept.py:190-192`, `tests/test_visibility.py:200-203`,
  `tests/test_accepts.py:101-104`. In `tests/test_prefix.py:132` the unselected `INSPECT` becomes
  `f"Read {PREFIX}a2a://agents/_index.md to see them all."` (both tests at `:135-152` use no
  selection). `tests/test_tools.py:243-245` keeps A2A's old text exactly:
  `"Unknown agent 'nobody'. Available agents: assistant. Call GET /agents to inspect."`.
  The selected texts (`test_hub_accept.py:205`, `test_directory.py:412`, `:425`,
  `test_selection_e2e.py:264`, `test_tools.py:1176`, `test_agent_tools.py:272`, `:358`,
  `test_accepts.py:130`) do not change.
- [ ] **Step 2: Add `test_with_no_selection_the_refusal_names_no_inbox`** in
  `tests/test_tools.py`, with `mcp_hub`: touch the inbox `ops/x` (`(await
  app.resolve(Inboxes)).touch(DEFAULT_TENANT, "ops/x")`), call `send_message(to="nobody",
  message="hi")`, and assert the refusal equals `"Unknown agent 'nobody'. Available agents:
  assistant. Chats' inboxes take mail too. Read a2a://agents/_index.md to see them all."` (no
  `ops/x` in it).
- [ ] **Step 3: Run them and see them fail.** `pytest tests/test_tools.py tests/test_directory.py
  tests/test_hub_accept.py tests/test_visibility.py tests/test_accepts.py tests/test_prefix.py -q`:
  the MCP texts fail, the A2A one passes.
- [ ] **Step 4: Implement design points 1 and 2.**
- [ ] **Step 5: Run them and see them pass,** then the whole suite.
- [ ] **Step 6: Spec and changelog.** In MCP-9's first bullet take *(proposed)* off and delete its
  `Mismatch:` line. Add under `### Changed`: `- Sending to an unknown agent now says that chats'
  inboxes take mail too, and where to see them all.`

**Checks:** `ruff check .`, `ruff format --check .`, `pytest`,
`python scripts/generate_wiki.py --check`,
`python -m kubed.mcp.generate kubed.hotline.main:create_app --check`, and model-docs' check
(`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`): nothing new beyond the base's
four `Specification.md` link problems.

### Task 2: A running task says to read it again with `?wait=30` (MCP-13, MCP-18)

**Files:**
- Modify: `kubed/hotline/mcp/hints.py` (`STILL_WORKING`, `RUNNING`, `still_working`, `_links`)
- Modify: `kubed/hotline/mcp/tools.py:86-90`, `:460-466` (constants out, `_answer`)
- Modify: `kubed/hotline/mcp/library.py:1-8` (its docstring: `still_working` writes too),
  `:383-393` (`task`)
- Modify: `wiki/superpowers/specs/mcp-surface.md` (MCP-13, MCP-18), `AGENTS.md`, `CHANGELOG.md`
- Test: `tests/test_hints.py`, `tests/test_library.py`, `tests/test_queue_e2e.py`,
  `tests/test_tools.py`, `tests/test_mail.py`, `tests/test_visibility.py`, `tests/test_prefix.py`

**Interfaces:**
- Consumes: nothing from task 1.
- Produces: `hints.STILL_WORKING: str`, `hints.RUNNING: frozenset[TaskState]`,
  `hints.still_working(view: TaskView) -> TaskView`.

**Seams:**
- `hints.still_working(view)` (`tests/test_hints.py`), with views built by `TaskView.of` from a
  `TaskRecord`: the join rule and the states it leaves alone. Catches a wrong join, a double stop,
  a blank own message; misses whether a door calls it.
- Reading `a2a://tasks/{task_id}` through the in-process MCP client (`tests/test_library.py`):
  catches a read that has no hint. Over HTTP with a gateway prefix (`tests/test_prefix.py`):
  catches a missing or doubled prefix.
- `send_message`'s result over the served app (`tests/test_queue_e2e.py`): catches a send that
  still replaces its own message, or one that stores the hint.

- [ ] **Step 1: Move the imports.** `tests/test_tools.py:36`, `tests/test_mail.py:32` and
  `tests/test_visibility.py:141`, `:162` read `STILL_WORKING` from `kubed.hotline.mcp.hints`.
  Their asserted texts do not change, as long as those tasks have no own message at the moment
  the send returns (a gated scripted turn, and mail, set none). If one does, its expected text
  becomes design point 3's join, never the bare hint.
- [ ] **Step 2: `test_hints.py` tests of `still_working`,** each with the exact text, `<id>` the
  view's `task_id` and `H` = `f"Still working; read a2a://tasks/{id}?wait=30 for completion."`:
  - `working`, own `None` → `H`;
  - `submitted`, own `"waiting for the tasks before it in this conversation"` →
    `"waiting for the tasks before it in this conversation. " + H`;
  - `working`, own `"halfway?"` → `"halfway? " + H`; own `"done!"` → `"done! " + H`; own
    `"step 2."` → `"step 2. " + H`;
  - `working`, own `"halfway\n  "` → `"halfway. " + H`; own `"   "` → `H`;
  - `input_required` → the view unchanged (MCP-11's prompt); `completed` with own `"ok"` → `"ok"`.
- [ ] **Step 3: Read tests in `tests/test_library.py`.** The existing
  `(read["state"], read["status_message"]) == ("working", "halfway")` (`:549`) becomes
  `("working", f"halfway. Still working; read a2a://tasks/{task_id}?wait=30 for completion.")`.
  Add `test_a_submitted_task_s_read_says_to_wait`: a task left `submitted` with no own message
  reads `H`. `:476` and `:691` read `input_required` tasks and stay as they are.
- [ ] **Step 4: A send result with its own status,** in `tests/test_queue_e2e.py`'s
  `test_a_second_message_runs_after_the_first`: the second send returns `submitted` behind the
  gated first, so assert `second["status_message"] == f"{WAITING}. Still working; read
  a2a://tasks/{second['task_id']}?wait=30 for completion."` (the file's own literal
  `WAITING`, `:28`). The stored `waiting.status_message` stays `WAITING`: the hint is never
  stored.
- [ ] **Step 5: A prefix test in `tests/test_prefix.py`,**
  `test_a_working_task_s_read_carries_the_prefix`: with `P`, send as
  `test_a_working_task_s_addresses_carry_the_prefix_on_both_paths` does (`still_working(...)`
  helper at its top), then `read_resource(f"{PREFIX}a2a://tasks/{task_id}")` and assert
  `status_message == f"Still working; read {PREFIX}a2a://tasks/{task_id}?wait=30 for completion."`
  and that no text holds `"hl+hl+"`.
- [ ] **Step 6: Run them and see the new ones fail.** `pytest tests/test_hints.py
  tests/test_library.py tests/test_queue_e2e.py tests/test_prefix.py -q`.
- [ ] **Step 7: Implement design points 3, 4 and 5.**
- [ ] **Step 8: Run them and see them pass,** then the whole suite.
- [ ] **Step 9: Spec, AGENTS.md, changelog.** In MCP-13 and MCP-18 take *(proposed)* off and
  delete their `Mismatch:` lines. In `AGENTS.md`'s *Learned invariants*, add: `- **An MCP view of a
  task still running goes through `hints.still_working`** (MCP-13, MCP-18): the send's `_answer`
  and the library's `task`. Its own status message comes first, then `STILL_WORKING`, written in
  the request's prefix; A2A shows the stored status.` Add under `### Changed`: `- Reading a task
  that is still running now says to read it again with ?wait=30, after the task's own status.`

**Checks:** as task 1's.

## Self-review

- Spec coverage: MCP-9's *(proposed)* part is task 1; MCP-13's and MCP-18's are task 2. A2A's
  unchanged text is pinned in task 1, step 1.
- Names: `Words.unlisted`, `UNKNOWN_AGENT`, `UNKNOWN_SELECTED`, `hints.STILL_WORKING`,
  `hints.RUNNING` and `hints.still_working` are the same in every step.
