# A task that takes no input points at a new task: Implementation Plan (#101)

> **History.** Planned on 2026-12-27 on the branch `issue-101`, against `issue-142` with #146,
> #147, #148, #150 and #152 merged. It is row 11 of the epic's plan
> (`2026-12-25-one-inbox-per-name.md`). #101 asked for a follow-up message on a `working` task,
> run as that task's next turn. Dr K decided not to build it (`served-by-146`, 2026-12-27):
> since #146, a second message with the `context_id` is a task of its own that waits its turn
> on the conversation's cursor, which gives the caller the same thing. The follow-up would have
> reworked the result apply (`_store_result`, `_store_pending`, a check's and an event's apply),
> `Hub.hold`, `told` with `records.covers`, and `Mail.next`'s skip of entries that are no longer
> `submitted`. What is left is the refusal's words. The epic's agent approved the spec for Dr K,
> with two conditions, both kept below.
>
> The spec rows are in the wiki's `superpowers/specs/mcp-surface.md`, written this round. MCP-9's
> no-input bullet has the new text and a Mismatch. Its follow-up bullet is *(not planned)*, with
> its old Mismatch removed. MCP-35's last sentence names every task that isn't `input_required`, and no issue. The spec carries no
> history; this plan holds the decisions.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A message to a task that takes no input is refused with words that tell the caller to
send it now, with the `context_id` and no `task_id`, as a task of its own.

**Architecture:** One template, `NO_INPUT` in `kubed/hotline/hub/hub.py`, rendered by
`_no_input` for MCP and, through `a2a.errors.WORDS`, for A2A. Only its words change. No code path,
refusal type or JSON-RPC code changes.

**Tech Stack:** Python 3.11+, pytest.

**Spec:** the wiki's `superpowers/specs/mcp-surface.md`, MCP-9 (and A2A-9 in `a2a.md`, for the
refusal's A2A names, unchanged).

The plan is one task, small enough to build without subagents.

## Design

1. **The text is MCP-9's no-input bullet, word for word.** `NO_INPUT` becomes
   `"Task '{task}' is {state} and takes no input. Send your message now with {context} and
   without {task_id}: it becomes a task of its own in this conversation."`, split over lines as
   the module splits its other templates. It stays a template for `HotlineError.worded` (AGENTS.md:
   a hub text that names an argument is a template). `{task_id}` is the `Words` field, so it reads
   `task_id` on MCP and `message.taskId` on A2A. `{context}` stays `Given("context_id", …)`, so it
   reads `context_id='ctx_…'` on MCP and `message.contextId 'ctx_…'` on A2A. `_no_input` itself
   doesn't change.
2. **One text for every state that takes no input**, `submitted`, `working` and ended, because a
   conversation outlives its tasks. The one exception is a context a backend forgot (BCK-17's n8n
   `404`): that task failed with words to start a new conversation, and a send with its
   `context_id` gets `NO_CONTEXT`, which says to omit it. Nothing new is needed there. The types
   stay: `TaskTerminal` for an ended task (A2A `-32004`), `TaskNotAcceptingInput` otherwise
   (`-32602`). A call with `inputs` and no `message` gets the same text: "your message" is what it
   should send instead.
3. **No "after this one" in the text.** Mail and a `queue: false` backend take the new task at
   once, and a queued agent after the tasks before it (MAIL-32, BCK-31), so the text promises
   only "a task of its own in this conversation".
4. **`ANSWERED`, `REFUSED` and every other template stay as they are.** An answer to a mail task
   that has ended is MCP-9's `takes no answer`, which is another case.

## Global Constraints

- The template's words are MCP-9's, copied exactly. A test of the text compares the whole of it;
  `tests/test_hub_accept.py:552` matches only the state, and stays as it is.
- Python 3.11 floor; ruff's 88 columns.
- Keep the change to the template, its tests and the CHANGELOG, so a merge with #154 (which
  changes `hub.py` and some of the same test files) stays small (the epic's first condition).

## Review Focus

- **An A2A client reads the A2A names.** The text must say `message.contextId '…'` and
  `message.taskId`, never `context_id` or `task_id`. `tests/test_a2a_send.py`'s two refusals
  compare the whole A2A text.
- **The advice works.** A caller that does what the refusal says, on a `working` task with a
  queued agent, gets a new task that waits behind the first. Task 1's new test pins it.
- **No text anywhere still quotes the old words** (the epic's second condition): the tool
  descriptions, the instructions (`mcp/instructions.py`), the bundled skill and the `inbox` prompt
  (`kubed/hotline/plugin/`), the wiki's pages and its spec. Task 1's last step greps them.

---

### Task 1: The refusal's new words

Takes MCP-9's Mismatch off (`wiki/superpowers/specs/mcp-surface.md`, under the no-input bullet).
No row loses *(proposed)*: the bullet was built, and only its text changes.

**Files:**
- Modify: `kubed/hotline/hub/hub.py:193-196` (`NO_INPUT`)
- Modify: `tests/test_hub_accept.py:283-284`, `:301-302` (expected texts)
- Modify: `tests/test_mail_e2e.py:251-254` (expected text)
- Modify: `tests/test_a2a_send.py:360-364`, `:391-395` (expected texts)
- Test: `tests/test_hub_turns.py`, in the section `# A conversation's queue` (about line 1049)
- Modify: `wiki/superpowers/specs/mcp-surface.md` (drop MCP-9's Mismatch line)
- Modify: `CHANGELOG.md`, `[Unreleased]` › `### Changed`

**Seams:**
- `Hub.accept` (the one call every door makes). Its tests catch the MCP words, the state shown
  and the refusal type, and the advice working. They miss each door's rendering.
- `SendMessage` over JSON-RPC (`tests/test_a2a_send.py`'s `rpc`). It catches the A2A names and
  codes. The existing tests are updated; none is added.
- `send_message` over MCP, served (`tests/test_mail_e2e.py`). It catches the text a real MCP
  client reads for an ended mail task. The existing test is updated; none is added.

`tests/test_hub_accept.py:552` matches `is cancelled and takes no input`, which the new text still
holds: leave it.

- [ ] **Step 0: Merge the base if it moved** (the epic's first condition: #154 changes `hub.py`
  and some of the same test files). `git fetch origin issue-142`. If `HEAD` isn't up to date with
  it, merge it with `git merge --no-ff`, keeping #154's side of every hunk but this task's
  template and expected texts, and every spec row from both sides. If the wiki pointer moved,
  merge `origin/issue-142`'s wiki commit inside `wiki/` (a real merge, both parents) and push that
  wiki commit before committing the pointer. Check with `git -C wiki merge-base --is-ancestor
  <issue-142's wiki commit> HEAD`. If the push can't be made, stop and say so: Dr K makes it.

- [ ] **Step 1: Update the expected texts.** In each test listed under Files, the expected text
  becomes the new one:
  - MCP, in `test_hub_accept.py` (both tests, `now` as now) and `test_mail_e2e.py`:
    `f"Task '{id}' is {state} and takes no input. Send your message now with context_id='{ctx}' and without task_id: it becomes a task of its own in this conversation."`
  - A2A, in `test_a2a_send.py`'s two refusals, with `-32004` as now:
    `f"Task '{id}' is {state} and takes no input. Send your message now with message.contextId '{ctx}' and without message.taskId: it becomes a task of its own in this conversation."`

- [ ] **Step 2: Write the new test in `tests/test_hub_turns.py`**, beside
  `test_the_claim_clears_waiting`, with the section's helpers (`new_task`, `follow`, `WAITING`):

```python
async def test_a_message_to_a_working_task_points_at_a_task_that_waits(
    hub, records
) -> None:
    """MCP-9: the refusal's advice, followed, gives a new task in the same
    conversation, waiting behind the first (STA-18)."""
    first = await new_task(hub)
    await records.update(
        DEFAULT_TENANT,
        first.task_id,
        lambda old: old.model_copy(update={"state": TaskState.WORKING}),
    )
    with pytest.raises(TaskNotAcceptingInput) as refused:
        await hub.accept(
            DEFAULT_TENANT,
            "alice",
            SendRequest(to="assistant", task_id=first.task_id, message="more"),
        )
    assert not isinstance(refused.value, TaskTerminal)
    assert str(refused.value) == (
        f"Task '{first.task_id}' is working and takes no input. Send your message "
        f"now with context_id='{first.context_id}' and without task_id: it becomes "
        "a task of its own in this conversation."
    )
    second = await follow(hub, first)
    assert second.record.task_id != first.task_id
    assert second.record.context_id == first.context_id
    assert second.waits and second.record.status_message == WAITING
```

  Add `TaskNotAcceptingInput` and `TaskTerminal` to the file's `from kubed.hotline.domain import (…)`.

- [ ] **Step 3: Run them and see them fail.**
  Run: `pytest tests/test_hub_accept.py tests/test_hub_turns.py tests/test_a2a_send.py tests/test_mail_e2e.py -q`
  Expected: the updated tests and the new one fail on the text; nothing else fails.

- [ ] **Step 4: Change `NO_INPUT`** in `kubed/hotline/hub/hub.py` to Design 1's text, as a
  parenthesised run of string literals like its neighbours.

- [ ] **Step 5: Run them and see them pass.** The same command as Step 3. Expected: PASS.

- [ ] **Step 6: The spec and the CHANGELOG.**
  - In `wiki/superpowers/specs/mcp-surface.md`, delete the line
    `Mismatch: the code ends the refusal with …` under MCP-9's no-input bullet. It goes in the
    wiki with this turn's commit, as this round's rows did.
  - In `CHANGELOG.md`, under `[Unreleased]` › `### Changed`, add:
    `- A message to a task that takes no input is refused with how to send it now: with its \`context_id\` and no \`task_id\`, as a task of its own in the conversation.`

- [ ] **Step 7: No text quotes the old words.**
  Run: `grep -rn "start a new turn" kubed/ tests/ wiki/*.md wiki/notes wiki/superpowers/specs`
  Expected: no output. (`wiki/superpowers/plans/2026-12-03-hotline-design.md` is history: the grep
  leaves `wiki/superpowers/plans` out on purpose.)
  Run: `grep -rn "takes no input" kubed/hotline/plugin kubed/hotline/mcp wiki/*.md wiki/notes`
  Expected: no output.

- [ ] **Step 8: The checks.**
  - `ruff check .` and `ruff format --check .`: clean.
  - `pytest`: passes.
  - `python scripts/generate_wiki.py --check` and
    `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`: clean (no tool,
    route or config changes, so nothing is regenerated).
  - model-docs' check, `python3 <model-docs>/scripts/check.py wiki/superpowers/specs`: nothing new.
    The base fails it with four lines, all `Specification.md`'s links to the old design files
    (`2026-12-03-hotline-design` and three more); the run must print those four and no other.
