# A send without task_id is a new message: Implementation Plan (#193)

> **History.** Planned on 2026-12-28 on the branch `issue-193`, against `main`, from #193's
> design, which Dr K approved. He answered both questions: a send with no `task_id` answers an
> open message only when the agent lookup refuses `to` (`answer-rule`), and a send that answered
> says so in a `status_message` line (`answer-shown`). The spec rows are written in the wiki's
> `superpowers/specs/`: MAIL-33 (`mail.md`), MCP-8, MCP-9, MCP-11 and MCP-21 (`mcp-surface.md`)
> carry the change as *(proposed)*, MAIL-33 has a Mismatch note until Task 2, and TNT-14 (`tenants.md`) is
> reworded. MCP-24's "unless it answers mail" stays true as written. The two choices the design
> left to the pull request are settled here: the door learns of an answer from a flag on
> `Accepted` (Decided 3), and the tests that relied on the removed rule are listed in Task 1.
> Line numbers were checked against the branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A send without `task_id` to an agent the lookup finds is always a new message, and a
send that did answer a message says so in its MCP result.

**Architecture:** `Hub.accept` loses its third answer path, the one for a `to` that is an inbox
(MAIL-33). `Accepted` gains `answered`, set wherever the hub answers mail. `Hub.send` passes the
`Accepted` to its `accepted` callback. MCP's `deliver` reads the flag on both paths, and `_answer`
writes MCP-11's line.

**Tech Stack:** Python 3.11+, pydantic, kubed-mcp, pytest.

**Spec:** the wiki's `superpowers/specs/mail.md` (MAIL-33), `mcp-surface.md` (MCP-8, MCP-9,
MCP-11, MCP-21), `tenants.md` (TNT-14).

The plan is small enough to build without subagents.

---

## Design

### Decided

1. **The rule (MAIL-33).** `Hub.accept` (`kubed/hotline/hub/hub.py:536-569`) keeps
   `_answer_mail` (by `task_id`, first of all) and the `except UnknownAgent:` branch (an unreachable
   `to`: one open answered, several refused with `SEVERAL_OPEN`). The block
   `if answers and card.inbox is not None:` (`:564-569`) goes. Such a send goes on to `_open` as
   new mail, which MAIL-32 already allows beside open ones.
2. **`_answered` always refuses several.** Its only caller passes `refuse_several=True`, so the
   parameter goes, and its docstring and `accept`'s (`:527-531`) say the new rule: a send without
   `task_id` answers only for a `to` the lookup refuses.
3. **The door learns of an answer from `Accepted.answered: bool = False`** (`hub.py:146`). The four
   `Accepted(...)` an answer returns (`:679`, `:688`, `:730`, `:744`) set it `True`: a first answer
   and a redelivered one alike. This was chosen over deriving it at the door from the record, which
   can't tell an answer from a new message when a name mails itself.
4. **`Hub.send`'s `accepted` callback takes the `Accepted`:** `accepted: Callable[[Accepted], None]
   | None`. A2A's two callbacks (`a2a/service.py:288`, `:334`) read `a.record.task_id`. A2A shows
   nothing new (MCP-11).
5. **MCP's line.** `mcp/tools.py` gains, beside `STILL_WORKING`:
   `ANSWERED_MAIL = "This answered task '{task_id}' from '{asker}'; it is completed with your
   message."`. `_answer(hub, caller, record, via, *, answered: bool = False)` sets it as
   `status_message` when `answered`. An answered task is `completed`, so the line never meets
   `STILL_WORKING`. `asker` is
   `(await hub.shown(caller.tenant, record.caller, soft=True))[record.caller]` (MAIL-24). The text
   names no address, so it doesn't go through `hints.written`.
6. **`deliver` carries the flag on both paths.** Path A reads `a.answered` after `hub.accept`, and
   passes it to the `_answer` of the `if a.mail or a.waits:` branch (`tools.py:275-286`), which is
   where an answer lands, as an answer is mail. Path B gives `hub.send` a callback that calls the
   existing `accepted(a.record)` and keeps `a.answered` for its `_answer` (`:320`). `_resume`'s leg
   answers inputs, never mail, so it has no line.

### Global Constraints

- Python 3.11 floor: no 3.12+ syntax. FastMCP and MCP symbols only through `kubed.mcp` in
  production code.
- MCP-11's output schema doesn't change: no new view field.
- A hub text that names an argument is a template (`HotlineError.worded`); `ANSWERED_MAIL` is a
  door's text, formatted in `_answer` as `STILL_WORKING` is.
- No task changes a file under `.github/`, and CI needs no change.
- Each task takes off the *(proposed)* marks of the rows it builds, and keeps true the
  `AGENTS.md` lines and the wiki pages that describe what it changes.
- The checks every task passes:
  - `ruff check .`
  - `ruff format --check .`
  - `pytest`
  - `python scripts/generate_wiki.py --check`
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - model-docs' check (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`, the script
    of the ultrapowers plugin's `skills/model-docs`): `ok`, or only the four `Specification.md`
    link problems the base has.

### Review Focus

1. **A send to a name that has several open messages to the caller,** with no `task_id`, is a
   new message and no refusal (Task 1, `test_a_send_without_task_id_with_two_open_is_a_new_message`,
   unchanged).
2. **A redelivered answer** returns the same task and still says it answered (Task 2).
3. **An answer to a configured agent's pending input** has no answered line (Task 2).
4. **A new mail send still working** keeps `STILL_WORKING`, not the answered line (Task 2).
5. **A2A's answer** to an anonymous asker returns the answered task with no new text (Task 2, the
   A2A half of `test_an_answer_shows_in_the_senders_mcp_and_a2a_views`, unchanged).

---

### Task 1: Only a `task_id` answers a `to` the lookup finds

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`accept` `:471-627`, `_answered` `:710-744`, Decided 1
  and 2); `kubed/hotline/mcp/tools.py:528-536` (the `task_id` description);
  `plugin/skills/hotline/SKILL.md:13-14`
- Test: `tests/test_mail.py`, `tests/test_tools.py:1125`, and whatever `pytest` finds in
  `tests/test_mail_e2e.py` and `tests/test_resources_e2e.py`
- Regenerate: `wiki/Tools.md` (`python scripts/generate_wiki.py`)
- Docs: `wiki/Inboxes-and-Mail.md:61-62`; `AGENTS.md`; `CHANGELOG.md`
- Spec: MAIL-33's *(proposed)* off, with its Mismatch cut to the second half; MCP-8's `task_id`
  row, MCP-9's last bullet and MCP-21's skill bullet lose their marks

**Interfaces:**
- Produces: `Hub._answered(self, tenant, caller, asker, text, message_id) -> Accepted | None`,
  with no `refuse_several`.

**Seams:**
- **`Hub.send`** with the store, the inbox and the fake Docket (`tests/test_mail.py`'s `hub`,
  `inbox`, `records`, `service`). Catches a send to an inbox that answers instead of posting, and
  an unreachable-`to` answer that stops working.
- **`send_message`'s input schema** (`tests/test_tools.py`'s exact schema). Catches a
  description that still says a send without `task_id` answers.

- [ ] **Step 1: Write the failing test** in `tests/test_mail.py`, beside the answer tests:
  `test_a_send_without_task_id_to_an_inbox_is_a_new_message`. `ops/x` and `default/alice` have
  inboxes (`inboxed(service)`, `inboxed(service, "alice", "default")`). `asked = await
  mailed(hub, "q")`, then `ops/x` sends `SendRequest(to="alice", message="new")`. Assert:
  the result's `task_id != asked.task_id`, its `(state, box) == (TaskState.SUBMITTED,
  "default/alice")`; `asked` is still `SUBMITTED` with `said(stored) == []`; `await
  open_ids(records) == [asked.task_id]`; `waiting(inbox, "default/alice")` texts are `["new"]`.
- [ ] **Step 2: Run it:** `pytest tests/test_mail.py -k to_an_inbox_is_a_new_message`. It fails:
  the send completes `asked`.
- [ ] **Step 3: Implement** Decided 1 and 2.
- [ ] **Step 4: Fix the tests that sent without `task_id` to an inbox to answer.** Run `pytest`.
  Each failure that answered an inbox's asker without `task_id` passes the asked task's
  `task_id` instead, so it still tests what it named. Known ones:
  - `test_a_by_the_way_send_with_nothing_open_is_a_new_message` (`:1032`): the answer at
    `:1040` passes `task_id=first.task_id`.
  - `test_an_answer_shows_in_the_senders_mcp_and_a2a_views` (`:1312`): the MCP half's answer
    to `CALLER` passes `task_id=task_id`. The A2A half (`to="a2a"`) is the unreachable path and
    stays.
  - `test_a_send_without_task_id_answers_the_only_open_task` (`:937`): its asker `alice` has no
    inbox, so it is the unreachable path and passes. Rename it
    `test_a_send_without_task_id_to_an_unknown_asker_answers_the_only_open_task`.
  - Check the race, redelivery and remembered-answer tests (`:1350` to `:1609`) and
    `test_two_names_need_only_send_message_and_resources` the same way. Those whose asker is
    `alice` with no inbox are the unreachable path and need nothing.
- [ ] **Step 5: The texts.**
  - The `task_id` description (`tools.py:532`) is exactly: `The task this answers: one of yours
    waiting on input, or a message in your inbox, by its task_id. Omit it to send a new message,
    even to an agent whose message to you is still open.` `tests/test_tools.py:1125` holds the same
    words.
  - The skill's bullet (`SKILL.md:13-14`) becomes: ``- A send without `task_id` is a new message,
    even to somebody with an open message to you. To answer that message, pass its `task_id`.``
  - `wiki/Inboxes-and-Mail.md:61-62`: ``A send without `task_id` is a new message. Only to a
    sender who can take none, such as an A2A caller, does it answer that sender's one open
    message.``
  - `python scripts/generate_wiki.py` (the Tools page).
  - AGENTS.md, the invariant "There is no reply; an answer is a send": add "A send without
    `task_id` answers only a `to` `Directory.require` refuses (`_answered`: one open is
    answered, several are `SEVERAL_OPEN`); to any other `to` it is new mail."
  - CHANGELOG `[Unreleased]` `### Changed`: "A send without `task_id` is a new message, even to
    someone with a message open to you: answer a message with its `task_id`."
  - Spec: the marks named under **Files** (MCP-21's is at `mcp-surface.md:700-702`); MAIL-33's
    Mismatch becomes "Mismatch: the code's
    result of a send that answered doesn't say so."
- [ ] **Step 6: The checks** (Global Constraints).

### Task 2: A send that answered says so

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`Accepted`, the four answer returns, `send`'s
  `accepted`); `kubed/hotline/a2a/service.py:288`, `:334`; `kubed/hotline/mcp/tools.py`
  (`ANSWERED_MAIL`, `_answer`, `deliver`)
- Test: `tests/test_mail.py`, `tests/test_mail_e2e.py`; the callbacks in
  `tests/test_hub_cancel.py:1309` and `tests/test_hub_turns.py:863`, `:1001`, `:1081` take the
  `Accepted` (`a.record`)
- Docs: `wiki/Inboxes-and-Mail.md` (one sentence after Task 1's: "The result says which task it
  answered."); `AGENTS.md`; `CHANGELOG.md`
- Spec: MCP-11's last paragraph loses its mark, and MAIL-33's Mismatch note goes

**Interfaces:**
- Consumes: Task 1's `_answered`.
- Produces: `Accepted.answered: bool = False`; `Hub.send(..., accepted: Callable[[Accepted],
  None] | None = None, ...)`; `tools.ANSWERED_MAIL`; `_answer(hub, caller, record, via, *,
  answered: bool = False) -> TaskView`.

**Seams:**
- **`send_message` called plainly (path B)** through the in-process client (`tests/test_tools.py`'s
  `call`). Catches a missing or wrong line, a line on a send that answered nothing, and a lost
  `STILL_WORKING`.
- **`send_message` as an MCP task (path A)** through the served app (`tests/served.py`'s
  `serving`, `call_tool_task`). Catches the flag lost on the path that holds mail.
- **`Hub.accept`'s `Accepted`** (`tests/test_mail.py`'s `hub`). Catches a redelivered answer
  that loses the flag.

- [ ] **Step 1: Write the failing tests.**
  - `tests/test_mail.py`, `test_an_answer_by_task_id_says_it_answered`: an MCP call from the test
    client (as `:1312` makes `CALLER`'s inbox), then `ops/x` sends `CALLER` a message with
    `hub.send`. The client answers with `send_message(to="ops/x", task_id=<it>, message="done")`.
    `structured_content["status_message"] == f"This answered task '{asked}' from 'ops/x'; it is
    completed with your message."` and its `state == "completed"`.
  - `test_an_answer_to_an_unknown_asker_says_it_answered`: `anonymous` sends `CALLER` one
    message. The client sends `{"to": "anonymous", "message": "done"}`, and the line names
    `from 'anonymous'`.
  - `test_a_new_message_says_nothing_of_answers`: a plain send to `ops/x` with
    `wait_seconds: 0` has `STILL_WORKING`'s text (written), not the answered line. An answer
    to a configured agent's `input_required` task (as `tests/test_tools.py`'s input tests make
    one) has a `status_message` with no `This answered task`.
  - `test_a_redelivered_answer_is_still_answered`: `hub.accept` twice with the same `task_id=`
    (the carried id), once by `task_id` and once for the unknown asker. Both return the same
    record with `answered` True. A new mail task's `Accepted` has `answered` False.
  - `tests/test_mail_e2e.py`, `test_an_answer_by_task_id_over_an_mcp_task_returns_the_completed_task`
    also asserts the line in `done["status_message"]`, naming the asker as shown.
- [ ] **Step 2: Run them:** `pytest tests/test_mail.py tests/test_mail_e2e.py -k "answered or
  answers or redelivered or over_an_mcp_task"`. The new ones fail.
- [ ] **Step 3: Implement** Decided 3 to 6, and the callback changes in the four tests listed
  under **Files**.
- [ ] **Step 4: Run `pytest` whole.**
- [ ] **Step 5: Docs and spec.**
  - The marks named under **Files**.
  - AGENTS.md, the same invariant: add "`Accepted.answered` marks every answer, a redelivered one
    too, and MCP's result says so (`tools.ANSWERED_MAIL`, MCP-11); `Hub.send`'s `accepted` is
    given the `Accepted`."
  - CHANGELOG `[Unreleased]` `### Changed`: "A send that answers a message says so in its
    result, naming the task and who sent it."
- [ ] **Step 6: The checks** (Global Constraints).
