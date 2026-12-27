# A held send notices a lost cancel, and outcomes never hide waiting mail: Implementation Plan (#177)

> **History.** Planned on 2026-12-27 on the branch `issue-177`, against `issue-142` at 5f6d6ec
> (#154 merged; the wiki at 35b5f3b). It is a follow-up of #152 in epic #142. The epic's agent
> approved the spec with one correction and two conditions, all written in below. The correction:
> on a cut, path B records the **accepted** task, never the ended record the caller didn't see.
> The conditions: a task nobody cancelled waits as before, and a stop still wins.
>
> This round writes the spec into the wiki: MCP-44 gains the lost cancel, MAIL-34's cut sentence
> covers a cut after the wait, and MCP-39 lists each part apart. Each new sentence stays
> *(proposed)* until the task that builds it. One change from the approved text, after the docs
> check: MAIL-34's new sentences name the doors a hang-up cuts (MCP's path B, A2A's
> `SendMessage`), and say that a path A call is cut only by its own cancel or a stop. As approved,
> they read as if path A also had to record last and record the accepted task, which Decided 5
> leaves out. The spec carries no history; this plan holds the
> order and the decisions. Line numbers were checked against the branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** a cancelled hold ends even when Python 3.11 lost the cancel; a call cut as it returns
still mails its task's end; and a full outcome list never hides waiting mail.

**Architecture:** `Hub._watched` is the one task wait, so it alone checks for a lost cancel.
MCP's path B builds its view before it records its return, and on a cut records the task it
accepted. `Mail.listing` caps the outcomes and the messages apart.

**Tech Stack:** Python 3.11+, anyio 4 on asyncio, kubed-mcp 0.17, pytest.

**Spec:** the wiki's `superpowers/specs/mcp-surface.md` (MCP-39, MCP-44) and
`superpowers/specs/mail.md` (MAIL-34).

The plan is small enough to build without subagents.

---

## Design

### Decided

1. **A lost cancel is read from the task's cancel count** (MCP-44). On 3.11, redis-py's
   `asyncio.wait_for` can return a finished read and drop the `CancelledError` without
   `uncancel()`, so `asyncio.current_task().cancelling()` stays above 0. `_watched` checks it on
   entry and again after its scope exits. It needs no new key and no index of held tasks in
   `TaskCancels`, and it covers all three callers: `settle` (`Hub.send`'s wait), `hold` and
   `Hub.wait`. A lost cancel ends the wait when it next wakes: a write to the task, or its timeout.
   `hold` wakes at least every `HOLD_EVERY` (60 s), so a held send ends within a minute (MCP-44).
   `settle` and `Hub.wait` end by their own timeout at the latest (`hub.max_wait`).
2. **The stop still wins.** `Hub.stop` cancels `_watched`'s own `CancelScope`, and anyio
   (4.16, `_backends/_asyncio.py`) calls `uncancel()` once for each of its own cancels when the
   scope exits. So after the scope the count holds only cancels from outside. A scope that caught
   the stop raises `WatchStopped` as it does today, before the second check. The check is never
   inside the scope.
3. **No shielded cleanup calls `_watched`:** its task is cancelling, so the check would raise at
   once. None does today (`_settled`'s `withdraw`, `Hub.send`'s `returned` and `_end_unrun` wait on
   nothing). `AGENTS.md` gains the rule.
4. **Path B records last** (MAIL-34). Today `deliver` records the record `Hub.send` returned, then
   awaits `_answer` (a store read in `hub.shown`). A cut there leaves the end told and the view
   unsent, so it is never mailed. A cut at the heartbeat's exit (kubed-mcp 0.17's `heartbeat`
   awaits its beat task in a `finally`) skips the record altogether. Path B now builds the view
   first, records it, and returns with nothing awaited in between. A cut after `Hub.send`
   returned, and before the record, records the accepted task: `TaskRecords.returned` with a
   pre-end state at the turn the task ended mails that end. A cut inside `Hub.send` stays
   `Hub.send`'s own.
5. **Path A's return is left as it is.** A cut there is `tasks/cancel` or a stop: the sender's own
   end (MAIL-34) or a held call that returns as it is. MAIL-34's new sentence says so, and limits
   "records the accepted task" and "records last" to the doors a hang-up cuts: MCP's path B and
   A2A's `SendMessage`. The stream keeps recording the last state it streamed.
6. **A2A needs nothing.** `a2a/service.py`'s `send_message` awaits nothing between `hub.send` and
   `returned`, and the stream records in a `finally`.
7. **The listing caps each part at `INBOX_ROWS`** (MCP-39): up to 100 outcomes, then up to 100
   messages, so up to 200 rows. `next` is unchanged: outcomes first.

## Global Constraints

- Python 3.11 floor: `Task.cancelling()` is 3.11's. CI runs a PR on 3.11 and 3.15, so every new
  test here runs on both. The fakes reproduce 3.11's lost cancel on every version.
- `CHANGELOG.md`: only `[Unreleased]`'s `### Fixed`, one short user-facing line per task.
- No task changes a file under `.github/`.
- **The wiki:** before its first wiki edit, each task checks
  `git -C wiki merge-base --is-ancestor <issue-142's wiki commit> HEAD`. If `issue-142`'s wiki
  moved, the task merges that commit inside `wiki/` as a real merge with both parents, and pushes
  that wiki commit before the pointer is committed. #155 builds beside this issue: whichever
  merges second merges `issue-142` first, its wiki as a real merge pushed by the builder.
- The checks every task passes:
  - `ruff check .`
  - `ruff format --check .`
  - `pytest`
  - `python scripts/generate_wiki.py --check`
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - model-docs' check: `python3 <model-docs>/scripts/check.py wiki/superpowers/specs`, the script
    of the ultrapowers plugin's `skills/model-docs`. It prints `ok`, or only the four
    `Specification.md` link problems the base has.

## Review Focus

1. **A task whose earlier cancel was taken back** (an anyio `move_on_after` that fired, or an
   `asyncio.timeout`) has a count of 0 again: its hold still waits (Task 1).
2. **A lost cancel under `Hub.wait`**: an `a2a://tasks/…?wait=` read, A2A's wait or `_waited`.
   The wait ends by its cancellation, never by `TaskNotFound` or a text (Task 1).
3. **A stop during a hold** is never turned into a cancel of the hold's caller: the caller goes on
   awaiting after `WatchStopped` (Task 1).
4. **A path B call cut while `Hub.send` still waits** records the accepted task once, through
   `Hub.send`, and `deliver` adds no second record (Task 2).
5. **An inbox with no outcomes** lists its messages as before, the oldest `INBOX_ROWS` (Task 3).

---

### Task 1: `_watched` raises a lost cancel (MCP-44)

**Files:**
- Modify: `kubed/hotline/hub/hub.py:2137-2156` (`_watched`)
- Modify: `AGENTS.md` (the `WatchStopped` bullet)
- Modify: `wiki/superpowers/specs/mcp-surface.md` (MCP-44: drop the *(proposed)* before "So it is
  even when the cancel was lost")
- Modify: `CHANGELOG.md`
- Test: `tests/test_hub_turns.py` (beside `test_hold_returns_the_task_when_the_bus_closes`)

**Seams:**
- `Hub.hold`, `Hub.wait` and `Hub.send` (path B's wait), with `TaskRecords.wait` faked to drop
  one cancel. They catch a wait that goes on after its cancel was lost.
- `deliver` as an MCP task (`Background()` context, as `tests/test_hub_cancel.py` calls it) on
  mail. It catches that the hold's cancel still withdraws the task (`_settled`).
- `Hub.hold` beside `Hub.stop`, with the real wait. It catches a stop turned into a cancel of the
  caller.

**Interfaces:**
- Produces: `_watched`'s contract grows one raise. On entry, and after its scope exits without
  catching a stop, a task whose `asyncio.current_task().cancelling()` is above 0 raises
  `asyncio.CancelledError()`. No other signature changes.

- [ ] **Step 1: Write the failing tests.** The fake, `lost_cancel(records, monkeypatch)`, swaps
  `records.wait`. Its first call waits on an `asyncio.Event` that is never set. When cancelled, it
  catches the `CancelledError`, does not call `uncancel()`, and returns
  `await records.get(tenant, task_id)`: 3.11's `wait_for` returning a finished read. Every later
  call is the real wait. Each test cancels once, with a bare `task.cancel()` from outside, never an
  anyio scope (which cancels again).
  - `test_a_lost_cancel_ends_a_hold`: a `working` task's `hub.hold` in its own task. Once the fake
    is waiting, one `cancel()`. The task ends with `CancelledError` within `ENDS`, never
    `HOLD_EVERY`.
  - `test_a_lost_cancel_ends_a_wait`: the same through `hub.wait(..., timeout=ENDS * 10)`.
  - `test_a_lost_cancel_records_path_bs_accepted_task`: `hub.send` to a touched inbox (mail, no
    turn)
    with `wait=ENDS * 10`, its `accepted` keeping the id; one cancel. The send ends cancelled, and
    the stored task's `told == "submitted:0"`.
  - `test_a_held_mail_send_withdraws_on_a_lost_cancel`: `deliver` as an MCP task to an inbox
    (`ops/x`, touched first through `Inboxes.touch`) with the fake; one cancel. It ends cancelled, the stored task is
    `cancelled` with `told` its own end, and `await records.outcomes(DEFAULT_TENANT,
    "default/alice") == []`.
- [ ] **Step 2: Run them:** `pytest tests/test_hub_turns.py -k lost_cancel -v`. Expected: each
  fails: the hold and the send go back to waiting until `ENDS` runs out, and the wait returns the
  task instead of ending cancelled.
- [ ] **Step 3: Write the guard tests**, which pass before and after (the epic's two conditions):
  - `test_a_hold_nobody_cancelled_holds_until_it_settles`: `HOLD_EVERY` monkeypatched to 0.05;
    a hold through several wake-ups and one non-settling write, then the task completed. It
    returns the completed record, and afterwards `asyncio.current_task().cancelling() == 0` and
    `await asyncio.sleep(0)` raises nothing.
  - `test_a_hold_after_a_taken_back_cancel_still_holds`: the same, after a
    `with anyio.move_on_after(0): await anyio.sleep(1)` in the same task.
  - `test_a_stop_during_a_hold_returns_the_task_as_it_is`: the real wait; once the hold waits
    (a spy on `records.wait`), `await hub.stop()`. The hold returns the `working` record, logs its
    one warning, and the task that ran it then awaits `asyncio.sleep(0)` without a cancel.
- [ ] **Step 4: Implement** in `_watched`: a module helper `_raise_lost_cancel() -> None`
  (`asyncio.current_task()` may be None; then nothing), called first, and again after the
  `with` block on the path that returns the wait's result. The `raise WatchStopped(task_id)`
  path is unchanged and comes first. Import `asyncio` in `hub.py`.
- [ ] **Step 5: Run** `pytest tests/test_hub_turns.py tests/test_hub_cancel.py
  tests/test_mcp_tasks_e2e.py -v`. Expected: PASS.
- [ ] **Step 6: Docs.**
  - `AGENTS.md`'s `WatchStopped` bullet gains: "`_watched` also raises a cancel its task was asked
    for and lost below it (`Task.cancelling()`, which 3.11's `wait_for` leaves raised), on entry
    and after its scope, never in place of a stop's `WatchStopped`. So no shielded cleanup calls
    `_watched`."
  - MCP-44 loses its *(proposed)*.
  - `CHANGELOG.md` `### Fixed`: "Cancelling a held `send_message` MCP task ends it within a minute
    on Python 3.11 too, where the cancel could be lost and the hold kept a worker."
- [ ] **Step 7: Run every check** in Global Constraints.

### Task 2: MCP path B records its return last, and the accepted task on a cut (MAIL-34)

**Files:**
- Modify: `kubed/hotline/mcp/tools.py:219-221` (`accepted` keeps the record), `:303-313` (path B)
- Modify: `AGENTS.md` (the "Who signed in" bullet, its sentence on `Hub.returned`)
- Modify: `wiki/superpowers/specs/mail.md` (MAIL-34: drop the *(proposed)* before "A call its
  caller hangs up")
- Modify: `CHANGELOG.md`
- Test: `tests/test_tools.py`

**Seams:**
- `deliver` called plainly (a `Plain(Beats)` context with `is_background_task = False`, as
  `test_a_refusal_is_a_tool_error_with_its_text` does), with `Hub.send` or `Hub.shown` wrapped to
  cut the call at one point. It catches an end that no call returned and no inbox got.
- `TaskRecords.outcomes` / `outcome_ids` for the sender: what MAIL-34 promises, read from the store
  the inbox reads.

**Interfaces:**
- Consumes: `Hub.returned(tenant, caller, record)` (shielded, never raises), `Hub.send`'s
  `accepted` callback.
- Produces: nothing new; `deliver`'s path B behaviour only.

- [ ] **Step 1: Write the failing test**
  `test_path_b_cut_as_its_heartbeat_ends_mails_the_end`: `hub.send` wrapped so it returns the real
  result and then calls `asyncio.current_task().cancel()`. The cut lands at the heartbeat's exit.
  A scripted agent completes within the wait. `deliver` raises `CancelledError`, and
  `await records.outcome_ids(DEFAULT_TENANT, "default/alice") == [task_id]`.
- [ ] **Step 2: Run it:** `pytest tests/test_tools.py -k path_b_cut -v`. Expected: FAIL, the
  outcome list empty.
- [ ] **Step 3: Write** `test_path_b_cut_while_its_view_is_built_mails_the_end`: `hub.shown`
  wrapped to cancel its own task once and then await. The task completed, the call cut in
  `_answer`, and the end is in the outcome list once. Expected: FAIL today, as `told` was already
  recorded.
- [ ] **Step 3b: Write** `test_path_b_cut_in_its_wait_records_the_accepted_task_once`: the call
  cut (one `cancel()`) while `Hub.send` waits on a scripted agent held by its gate. The stored
  `told == "submitted:0"`, and once the gate opens the end is in the outcome list once. It passes
  before and after.
- [ ] **Step 4: Implement.** `accepted()` also keeps the record it is given. Path B's body:

  ```python
  sent: TaskRecord | None = None
  try:
      async with heartbeat(...):  # as now, inside ``refusals``
          sent = await hub.send(...)
      view = await _answer(hub, caller, sent, via)
  except anyio.get_cancelled_exc_class():
      if sent is not None and first is not None:  # first: the accepted record
          await hub.returned(caller.tenant, caller.agent, first)
      raise
  await _returning(hub, caller, sent)
  return view
  ```

  The `deliver` docstring's MAIL-34 paragraph says that path B records last, and the accepted
  task on a cut.
- [ ] **Step 5: Run** `pytest tests/test_tools.py tests/test_signin.py tests/test_hub_cancel.py
  tests/test_mail_e2e.py -v`. Expected: PASS, `test_each_door_records_the_sender` included.
- [ ] **Step 6: Docs.**
  - In `AGENTS.md`, after "Those doors also call `Hub.returned` with the record they return
    (MAIL-34), a stream with its last frame's, in a `finally`", add: "MCP's path B records after
    its view is built, with nothing awaited after, and a cut after `Hub.send` returned records the
    accepted task. Path A records before it parks: a cut there is its own cancel or a stop."
  - MAIL-34 loses its *(proposed)*.
  - `CHANGELOG.md` `### Fixed`: "A `send_message` call cut just as it returned now mails its
    task's end to your inbox."
- [ ] **Step 7: Run every check** in Global Constraints.

### Task 3: the inbox lists its outcomes and its messages each up to 100 (MCP-39)

**Files:**
- Modify: `kubed/hotline/hub/mail.py:55-56` (the comment), `:235-243` (`listing` and its docstring)
- Modify: `kubed/hotline/mcp/library.py:104-109` (`INBOX_DESCRIPTION`)
- Modify: `wiki/Resources.md` (generated), `wiki/superpowers/specs/mcp-surface.md` (MCP-39's three
  *(proposed)*: the resource table row, "at most 100 messages", "an outcome never hides")
- Modify: `CHANGELOG.md`
- Test: `tests/test_inbox.py` (beside `test_an_outcome_is_listed_before_the_messages`)

**Seams:**
- The `a2a://inbox` folder through the MCP door (`mail_rows`), with `INBOX_ROWS` in
  `kubed.hotline.hub.mail` (`test_inbox.py`'s `mail_module`) monkeypatched to 2, never
  `test_resources_e2e.py`'s URI constant of the same name (as `test_records.py` shrinks `OPEN_MAX`). It catches a cap shared between
  the parts.

**Interfaces:**
- Produces: `Mail.listing(tenant, inbox) -> list[TaskRecord]`: at most `INBOX_ROWS` outcomes, then
  at most `INBOX_ROWS` open mail tasks, each oldest first.

- [ ] **Step 1: Write the failing tests** (`INBOX_ROWS` = 2):
  - `test_a_full_outcome_list_still_lists_the_mail`: two outcomes and one waiting message. The
    rows are the two outcomes, then the message.
  - `test_each_part_of_the_listing_is_capped_apart`: two outcomes and three messages. Four rows:
    both outcomes, then the two oldest messages.
  - `test_an_inbox_with_no_outcomes_lists_its_oldest_messages`: three messages, the two oldest
    listed (passes before and after).
  - `_index.md` lists the same rows as `_index.json` in the first test.
- [ ] **Step 2: Run them:** `pytest tests/test_inbox.py -k "outcome_list or capped_apart" -v`.
  Expected: FAIL.
- [ ] **Step 3: Implement:** `return [*outcomes[:INBOX_ROWS], *found[:INBOX_ROWS]]`. The docstring
  and `INBOX_ROWS`' comment say each part is capped. `INBOX_DESCRIPTION` starts "Your mail, oldest
  first: first up to 100 outcomes of your own sends …, then up to 100 messages waiting or taken
  and not answered, …", the rest as it is.
- [ ] **Step 4: Regenerate:** `python scripts/generate_wiki.py`; `wiki/Resources.md`'s
  `a2a://inbox` row changes, and nothing else.
- [ ] **Step 5: Run** `pytest tests/test_inbox.py tests/test_resources_e2e.py tests/test_library.py
  -v`. Expected: PASS, `test_next_gives_an_outcome_once_and_first` included.
- [ ] **Step 6: Docs.** MCP-39 loses its three *(proposed)*, and `grep -n "(proposed)"` shows none
  left on MCP-39, MCP-44 or MAIL-34. `CHANGELOG.md` `### Fixed`: "`a2a://inbox` lists up to 100
  outcomes and then up to 100 messages, so a full outcome list no longer hides waiting mail."
- [ ] **Step 7: Run every check** in Global Constraints.
