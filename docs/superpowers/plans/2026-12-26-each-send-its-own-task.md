# Each send is a task of its own, and an answer names it: Implementation Plan (#148)

> **History.** Planned on 2026-12-26 on the branch `issue-148`, against `issue-142`, from #148's
> notes, which the agent of epic #142 approved as the spec. No draft spec was on the branch: the
> epic's rows (MAIL-32, MAIL-33, MCP-9's proposed note, STA-1's `open:` row, MCP-20's sentence)
> were there, and this round finished them in the wiki's `superpowers/specs/` (`mail.md`,
> `mcp-surface.md`, `state.md`, `members.md`, `tenants.md`) on the wiki branch `issue-142`. The
> spec carries no history. This plan holds the order and the decisions. Every line number below
> was checked against the branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every send to an inbox is a task of its own, nothing supersedes another, an answer
names its task by `task_id`, and the one-task-per-pair index becomes a list of open tasks.

**Architecture:** `hub/records.py` keeps `t:<tenant>:open:<asker>:<answerer>`, a list that a mail
task joins when it is created and leaves when it ends. `Hub.accept` answers a mail task by its
`task_id` before the agent lookup, answers without one only when the list holds exactly one open
task, and stops superseding. A mail task no longer makes its conversation busy. The texts that say
how to answer mail name the `task_id`.

**Tech Stack:** Python 3.11 to 3.15, `kubed-mcp`'s `Store` (memory and Redis), pytest.

**Spec:** MAIL-32 (its mail part), MAIL-33, MAIL-3, MAIL-16, MAIL-22, MCP-8's `task_id` row,
MCP-9, MCP-20, MCP-21's `task_id` sentence, MCP-24's exception for an answer, STA-1's `pair:` and
`open:` rows, TNT-4, TNT-14, MBR-5 and MBR-7, in the wiki's `superpowers/specs/`. The epic's plan is
[2026-12-25-one-inbox-per-name.md](2026-12-25-one-inbox-per-name.md).

---

## Design

### Decided

1. **The open list replaces `pair:` outright** (STA-1). Only `hub/records.py` builds
   `open_key`. `TaskRecords.create` adds a mail task that is not ended; `TaskRecords.update`
   drops one that turns terminal, whatever ended it. Writes are compare-and-sets, so two creates
   at once both land. Adding an id also prunes the ids whose record has ended or gone. A failed
   drop is logged by type and never raised: the reader skips ended ids anyway. No migration: old
   `pair:` keys expire on their own TTL.
2. **An answer by `task_id` comes first in `Hub.accept`** (MAIL-33, MCP-9), before
   `directory.require`. So it needs no card, and it passes the asker's accept list and the
   session's selection (TNT-14). It applies when the request has a `task_id` and a `message` and
   no `inputs`, and the record is mail (`box` set) whose canonical `caller` is `to` and whose
   canonical `agent` is the caller. Any other `task_id` goes on to today's `_answer`, which still
   finds it not found.
3. **A second answer is `TaskTerminal`,** with its own text, `ANSWERED` (MCP-9's
   `Task 'tsk_…' is <state> and takes no answer.`), so -32004 on A2A. `_no_input`'s text would
   point the answerer at a `context_id` it cannot use. The same answer delivered again returns
   the task: through `ans:` (`records.answered`), or through the record already holding its
   message id.
4. **The several-open refusal is raised where `directory.require` raises `UnknownAgent`.** That is
   the epic's condition ("a new message could only be an unknown agent"), and it needs no extra
   lookup. `NotAccepted` subclasses `UnknownAgent`, so a `to` whose accept list leaves the caller
   out gets the refusal too. That is intended: the ids are the caller's own mail. A test holds it
   (Task 5), so nobody narrows the catch by accident. The refusal is `InvalidRequest`, which
   `a2a/errors.py`'s `CODES` already maps to -32602. `SEVERAL_OPEN` is a `HotlineError.worded`
   template whose `{task_id}` placeholder is `Words`'. On A2A the route answers an unknown or
   refusing agent with its `404` before the hub runs (TNT-13), so the refusal is MCP's in practice,
   and MCP-9 names no A2A text for it.
5. **An answer without `task_id`** completes the only open task, by the same compare-and-set as
   Decided 2. When that compare-and-set loses to another answer, the send goes on as if it had
   found none: a new message, or an unknown agent. That matches a read a moment later.
6. **Mail never makes a conversation busy** (MAIL-32). For mail, `_free_context` checks only that
   the conversation exists, and `_open` re-reads the context and claims again when a racing send
   moved it, up to `CREATE_RETRIES` times, then raises `StoreConflict` (the store-busy text). A
   configured agent keeps `ContextBusy`. That is #146's to change.
7. **`hotline member send`, its route and the hooks' text stay without `task_id`.** They answer
   only a single open task, and with several open they send a new message (MBR-5). Both go with
   members in #150. MCP-20's Mismatch names the hooks' text.
8. **MCP-21's `task_id` sentence is built here,** though MCP-21 is #153's. Once two messages can
   wait, the skill's "Don't pass `task_id`" is wrong. #153 keeps the rest of MCP-21.
9. **Not built here:** MCP-9's follow-up bullet (#101), MAIL-32's configured agent sentence and
   MCP-9's second bullet (#146), MAIL-16's *(proposed)* refuse and cancel (#149, with MAIL-35), and the
   *(to go)* marks of MAIL-3, MAIL-22, MBR-5 and MBR-7 (#150).

### Left unchanged

`Mail` (`hub/mail.py`, but for one comment), the `expire:` timer, `ans:`, notices other than `SUPERSEDED`, path A's
abandon and withdraw (an answer's message is never the asker's task's latest user message, so
`Hub.abandon` and `_end_unrun` leave the asker's task alone), and "superseded" said of a member
token (`hub/members.py`, `http/members.py`, `domain/errors.py`): that belongs to members and goes in #150.

## Global Constraints

- Python 3.11 floor: no 3.12+ syntax (AGENTS.md rule 3).
- Every key goes through a records builder under `t:<tenant>:`; `open:` is built only in
  `hub/records.py`, with `canonical` addresses.
- A refusal text that names an argument is a `HotlineError.worded` template; ids and addresses are
  values, never part of the template.
- A race test on the memory engine takes `racy`. A test on a store takes `engine` (through
  `state`/`app`), so CI runs it on Redis too.
- The done-when grep:
  `grep -rn "SUPERSEDED\|_supersede\|supersedes\|pair_key\|claim_pair\|release_pair\|PAIR_MARGIN\|records.pair\|:pair:\|pair key\|newer message" kubed/ tests/`
  prints nothing, and `grep -rn "pair:" wiki/superpowers/specs` prints nothing. "Superseded"
  said of a member token stays (Left unchanged).
- Every task passes, from the repository root: `ruff check .`, `pytest`,
  `python scripts/generate_wiki.py --check`,
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`, and, when it touches the
  spec, model-docs' check (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`): only
  the four `Specification.md` link problems the base already has.
- A task that builds a spec row takes its *(proposed)* off and deletes the Mismatch it fixes, on
  the wiki branch `issue-142`, and the submodule pointer moves with it.

## Review Focus

1. **`to` written as a bare name or as `default/x`** in an answer by `task_id`: both answer the
   same task (canonical addresses). Test in Task 4.
2. **A `task_id` no key can hold** (whitespace, a control character) in an answer: `Task '…' not
   found.`, never a store `ValueError`. Test in Task 4.
3. **An answer by `task_id` carrying an unrelated `context_id`** answers anyway: the context is the
   asker's, not the answerer's. Test in Task 4.
4. **An open list holding an id whose record expired, or ended without its drop:** the reader
   skips it, and the next add prunes it. Test in Task 1.
5. **An answer where there is no Docket** (`queued=True` on a hub with none): it still answers,
   since it needs no scheduler. Test in Task 4.

---

### Task 1: The open list in `hub/records.py`

**Files:**
- Modify: `kubed/hotline/hub/records.py:47-49` (`PAIR_MARGIN` becomes `OPEN_MARGIN = 60`, which
  `claim_pair` uses until Task 2), `:95` (add `open_key` beside `pair_key`), `:185-223`
  (`create`), `:250-302` (`update`)
- Test: `tests/test_records.py`
- Spec: `wiki/superpowers/specs/state.md` (STA-1's `open:` row)

**Interfaces:**
- Produces: `open_key(tenant: str, caller: str, agent: str) -> str` →
  `t:<tenant>:open:<canonical caller>:<canonical agent>`;
  `TaskRecords.open_tasks(tenant: str, caller: str, agent: str) -> list[TaskRecord]`: the mail
  tasks (`box` set) from `caller` to `agent` still `SUBMITTED` or `WORKING`, oldest first, read
  with one `get_many`; `create` adds and `update` drops as Decided 1 says (private helpers
  `_add_open`, `_drop_open`). The list lives `members.answer_timeout + OPEN_MARGIN`, reset on
  every write; an empty list is deleted.

**Seam:** `TaskRecords` (`create`, `update`, `open_tasks`) on the `engine` fixture. Its tests catch
the list's membership, order, TTL and races. They miss how the hub uses it (Tasks 2 to 5).

- [ ] **Step 1: Write the failing tests** in `tests/test_records.py`:
  - `test_a_mail_task_joins_the_open_list_and_leaves_when_it_ends`: create two mail tasks `a`
    then `b` from `ops/x` to `alice`; `[r.task_id for r in await records.open_tasks(T, "ops/x", "default/alice")] == [a, b]`;
    end `a` through `update` (`CANCELLED`) → `== [b]`; end `b` → `[]`, and the key is gone.
  - `test_a_task_with_no_box_never_joins_the_open_list`.
  - `test_the_open_list_skips_and_prunes_ended_ids` (Review Focus 4): write an id whose record is
    missing and one whose record is `COMPLETED` straight into `open_key` (a test-setup write),
    create a new mail task → `open_tasks` holds only the new one, and the stored list holds only
    its id.
  - `test_two_mail_creates_at_once_both_join` (`racy`, 6 rounds): both ids are in the list.
  - `test_the_open_list_lives_answer_timeout_plus_60`: the key's TTL is
    `members.answer_timeout + 60` after a create.
  - `test_a_failed_drop_does_not_fail_the_update`: a store that raises on the `open:` write
    still returns the updated record, with one WARNING naming only the error's type.
- [ ] **Step 2: Run them:** `pytest tests/test_records.py -k open -v`. They fail
  (`open_tasks` is not defined).
- [ ] **Step 3: Implement** Decided 1 in `records.py`. Keep `pair_key`, `pair`, `claim_pair` and
  `release_pair` working: Task 2 removes them.
- [ ] **Step 4: STA-1:** take the `open:` row's *(proposed)* off.
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 2: Superseding goes; the answer without `task_id` reads the open list

**Files:**
- Modify: `kubed/hotline/hub/hub.py:76` (import), `:427-445` (the docstring), `:509-552` (the mail
  branch of `accept`), `:554-594` (`_post`), `:596-653` (`_answered`), delete `:655-695`
  (`_supersede`, `_end_superseded`)
- Modify: `kubed/hotline/hub/notices.py:33-37` (`SUPERSEDED` goes; `_OWN` keeps
  `CANCELLED_BY_CALLER`)
- Modify: `kubed/hotline/hub/records.py`: delete `pair_key`, `pair`, `claim_pair`,
  `release_pair`, and the release in `update` (`:295-299`)
- Modify: `kubed/hotline/hub/mail.py:249` (the comment names the open list, not the pair key)
- Modify: `kubed/hotline/http/members.py:353-357` (the `send` docstring: no "replaces it")
- Modify: `AGENTS.md`, the invariant "There is no reply; an answer is a send"
- Test: every test that reads `pair` or expects a supersede: `tests/test_mail.py`,
  `tests/test_records.py:759-861`, `tests/test_tenant_isolation.py:503-535,662-707,819`,
  `tests/test_tenants.py:32,292-308,572-576`, `tests/test_tenants_e2e.py:224-257`,
  `tests/test_mail_e2e.py:157-178`, `tests/test_caller_address.py:132-168` (the `open:` keys in
  place of `pair:`), `tests/test_member_send.py:441` (its name), `tests/test_resources_e2e.py:113`
  (its comment)
- Spec: `wiki/superpowers/specs/state.md`, `mail.md`

**Interfaces:**
- Consumes: `TaskRecords.open_tasks` (Task 1).
- Produces: `Hub._complete(tenant: str, task_id: str, asker: str, sender: str, text: str, message_id: str) -> TaskRecord | None`:
  the compare-and-set that completes a mail task from `asker` to `sender` while it is
  `SUBMITTED` or `WORKING` (today's `complete` closure), then `remember_answer` (failure logged)
  and `_mail.disarm`. Returns the completed record, or None when it wrote nothing. Task 4 also
  calls it. `_answered(tenant, caller, to, text, message_id) -> Accepted | None` keeps its
  redelivery check through `records.answered`, then completes the one task `open_tasks(to,
  caller)` lists, or returns None for none or several.

**Seam:** `Hub.send` and `Hub.accept`, with the `service`, `inbox`, `records` and `docket` fixtures
of `tests/test_mail.py`. Its tests catch what a sender and an answerer see. They miss the MCP
door's texts (Task 6).

- [ ] **Step 1: Rewrite the tests that expect a supersede,** as the new behaviour:
  - `test_a_new_send_supersedes_the_open_one_and_keeps_its_message` becomes
    `test_two_sends_to_one_member_both_stay_open`: two sends from `ops/x` to `alice`, two
    different task ids, both `SUBMITTED`, both messages in the box, `open_tasks` lists both, oldest
    first.
  - `test_two_senders_under_one_name_do_not_cancel_each_other`: two sends under the anonymous
    caller to one member (two clients that share a name): neither is `CANCELLED`.
  - `test_a_send_without_task_id_answers_the_only_open_task` (today's
    `test_an_answer_completes_the_open_task_and_posts_nothing`, reading `open_tasks` in place of
    `pair`).
  - `test_a_send_without_task_id_with_two_open_is_a_new_message`: `alice` (a member) sent `ops/x`
    two messages; `ops/x` sends to `alice` with no `task_id` → a new mail task to `alice`; both of
    hers stay `SUBMITTED`.
  - Delete `test_a_supersede_settles_the_context_for_the_new_send`,
    `test_a_send_that_answers_never_also_supersedes`,
    `test_a_redelivered_send_does_not_supersede_itself`,
    `test_an_answer_and_a_supersede_end_in_one_state`,
    `test_a_redelivered_older_send_supersedes_nothing`; rename `..._clears_the_pair` and
    `test_the_pair_and_answer_keys_expire` to the open list. Keep
    `test_two_answers_race_to_one_completion` as it is: the loser is still `UnknownAgent`.
  - The other files' hits read `open_tasks` in place of `pair`, or expect both tasks open.
- [ ] **Step 2: Run them:** `pytest tests/test_mail.py -v`. The rewritten ones fail.
- [ ] **Step 3: Implement.** In `accept`'s mail branch, drop `supersedes`, the `pair` read, the
  `_free_context(..., ignore=held)` pre-check and `_supersede`; keep arm, `_open`, the unused
  expiry cleanup and `_post`. `_post` only posts and wakes. `_free_context` and `_busy` lose
  `ignore`. Rewrite `accept`'s docstring for the new order.
- [ ] **Step 4: AGENTS.md:** the invariant reads that the open mail tasks of a pair are found by
  `open:<A>:<B>`, in `hub/records.py`, a list each mail task joins at its create and leaves when it
  ends; `open:` lives `answer_timeout` + 60 s and `ans:` lives `hub.task_ttl`; MAIL-33 joins
  MAIL-3, MAIL-5 and MBR-5.
- [ ] **Step 5: Spec:** delete STA-1's `pair:` row. In MAIL-32's Mismatch keep only the busy
  conversation. MBR-5's Mismatch says only that the code takes no `task_id` for an answer.
- [ ] **Step 6: Run the checks** in Global Constraints, and the done-when grep. All pass.

### Task 3: Mail on a busy conversation

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`_open` `:754-839`, `_free_context` `:867-894`)
- Modify: `AGENTS.md`: a Learned invariant, "A mail task never makes its conversation busy"
  (MAIL-32): `_free_context` skips `_busy` for mail, and `_open` retries a lost claim for mail
  only.
- Test: `tests/test_mail.py`
- Spec: `wiki/superpowers/specs/mail.md` (MAIL-32), `mcp-surface.md` (MCP-9)

**Interfaces:**
- Produces: `_free_context(..., *, own: str, mail: bool = False)`; `_open` passes
  `mail=box is not None` and retries as Decided 6.

**Seam:** `Hub.send`. Its tests catch a second mail send on one conversation, and a configured
agent still refused. They miss nothing at the doors: the refusal text is unchanged.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_second_mail_send_on_one_conversation_is_accepted`: send to `alice`, then send again
    with the first's `context_id` → a new task on the same `context_id`; both `SUBMITTED`.
  - `test_two_mail_sends_racing_on_one_conversation_are_both_accepted` (`racy`, 6 rounds): both
    return a task, and both are in `open_tasks`.
  - `test_a_mail_send_to_an_unknown_conversation_is_still_not_found` (`ContextNotFound`).
  - Keep the configured agent's `ContextBusy` test as it is (find it with
    `grep -rn ContextBusy tests/`).
- [ ] **Step 2: Run them:** `pytest tests/test_mail.py -k conversation -v`. They fail.
- [ ] **Step 3: Implement** Decided 6.
- [ ] **Step 4: Spec:** take MAIL-32's first *(proposed)* and its Mismatch off, and MCP-9's first
  bullet's *(proposed)*. MCP-9's Mismatch drops "lets mail past it only by superseding (MAIL-3)"
  and says the code refuses a second task on a configured agent's conversation.
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 4: An answer by `task_id`

**Files:**
- Modify: `kubed/hotline/hub/hub.py`: `ANSWERED = "Task '{task}' is {state} and takes no answer."`
  beside `NO_INPUT` (`:155-160`); the new branch at the top of `accept` (`:450-456`)
- Test: `tests/test_mail.py`, `tests/test_mail_e2e.py`
- Spec: `mail.md` (MAIL-33), `mcp-surface.md` (MCP-9's third bullet), `tenants.md` (TNT-14)

**Interfaces:**
- Consumes: `Hub._complete` (Task 2).
- Produces: `Hub._answer_mail(tenant: str, caller: str, request: SendRequest, message_id: str) -> Accepted | None`:
  None when the request is not an answer by `task_id` to a mail task the caller received from
  `request.to` (Decided 2). Otherwise it returns `Accepted(record, 1)` for a completion or a
  redelivery, or raises `TaskTerminal.worded(ANSWERED, task=..., state=...)` for a task that has
  ended.

**Seams:** `Hub.send` (the hub's answer, its races and its refusals), and `send_message` over the
in-process MCP client in `tests/test_mail_e2e.py` (the answer as a model makes it, path B and
path A). The second catches a door that drops `task_id` or rewrites the call. Neither catches
A2A's rendering of `TaskTerminal`, which `a2a/errors.py`'s `CODES` already maps (-32004).

- [ ] **Step 1: Write the failing tests** in `tests/test_mail.py`:
  - `test_two_sends_are_each_answered_by_their_task_id`: `ops/x` sends `alice` `a` and `b`;
    `alice` answers `b` by its `task_id` → `b` is `COMPLETED` with her text, `a` is still
    `SUBMITTED` and in `open_tasks`; then she answers `a` → `COMPLETED`.
  - `test_two_answers_by_task_id_race_to_one_completion` (`racy`, 6 rounds; on Redis through
    `engine`): result types sorted are `["TaskRecord", "TaskTerminal"]`, the record holds one
    agent message, and the loser's text is `Task '<id>' is completed and takes no answer.`
  - `test_an_answer_by_task_id_to_an_ended_task_is_task_terminal`: the asker cancels its task;
    answering it by `task_id` → `TaskTerminal`, `Task '<id>' is cancelled and takes no answer.`
  - `test_a_redelivered_answer_by_task_id_returns_the_same_task`: `accept` twice with the same
    carried `task_id=` → the same completed record, one agent message.
  - `test_an_answer_by_task_id_passes_the_askers_accept_list_and_selection`: the asker is
    `alice2`, a member whose `accepts` leave `alice` out, and `alice`'s `scope` leaves it out.
    The answer still completes.
  - `test_a_task_id_of_another_pairs_mail_is_not_found`: `bob` names `alice`'s task, or `alice`
    names it with the wrong `to` → `TaskNotFound`.
  - Review Focus 1: `test_an_answer_by_task_id_reads_to_canonically`: `to="ops/x"` vs a
    `default` asker written `alice` and `default/alice`.
  - Review Focus 2: `test_an_answer_by_task_id_no_key_can_hold_is_not_found` (`"tsk_ x"`).
  - Review Focus 3: `test_an_answer_by_task_id_ignores_an_unrelated_context`.
  - Review Focus 5: `test_an_answer_by_task_id_needs_no_docket` (as
    `test_an_answer_without_a_docket_still_works` sets it up).
  And in `tests/test_mail_e2e.py`:
  - `test_a_member_answers_each_message_by_its_task_id`: two messages reach a member's inbox;
    it reads each and calls `send_message(to=<from>, task_id=<task_id>, message=...)`; each
    sender's task is `completed` with its own answer.
  - `test_an_answer_by_task_id_over_an_mcp_task_returns_the_completed_task` (path A).
- [ ] **Step 2: Run them:** `pytest tests/test_mail.py tests/test_mail_e2e.py -k task_id -v`.
  They fail with `TaskNotFound`.
- [ ] **Step 3: Implement** Decided 2 and 3. It comes before `directory.require` and before
  `_turns.ready()`. The redelivery check is `records.answered(message_id)` naming this task, or
  the record holding an agent message with `message_id`.
- [ ] **Step 4: Spec:** take MCP-9's third bullet's *(proposed)* off, and the one in its `task_id`
  bullet ("or name a mail task the caller received from `to`"). MCP-9's Mismatch drops "answers
  mail only without a `task_id`". Delete MBR-5's Mismatch. MAIL-33 keeps its mark until Task 5,
  and its Mismatch loses "takes no `task_id` for an answer".
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 5: Several open tasks and a `to` the lookup refuses

**Files:**
- Modify: `kubed/hotline/hub/hub.py`: `SEVERAL_OPEN = "Several messages from '{agent}' wait for your answer: {ids}. Answer one with {task_id}=<its id>."`;
  `_answered`; the `except UnknownAgent` branch of `accept` (`:461-468`)
- Test: `tests/test_mail.py`
- Spec: `mail.md` (MAIL-33), `mcp-surface.md` (MCP-9's last bullet), `tenants.md` (TNT-14)

**Interfaces:**
- Produces: `_answered(..., several: bool = False)`, or another flag the implementer prefers. In
  the `except UnknownAgent` branch, two or more open tasks raise
  `InvalidRequest.worded(SEVERAL_OPEN, agent=<to as display shows it>, ids=", ".join(ids))`,
  oldest first. In the member branch they are a new message (Task 2).

**Seam:** `Hub.send`: when the refusal comes, and when it doesn't. Its tests catch the text and
its ids. A2A is not a seam here (Decided 4).

- [ ] **Step 1: Write the failing tests:**
  - `test_several_open_from_an_unknown_asker_is_refused_naming_them`: the anonymous caller
    (`anonymous`) sends `alice` two messages; `alice` sends to `anonymous` with no `task_id` →
    `InvalidRequest`, `str()` ==
    `Several messages from 'anonymous' wait for your answer: <a>, <b>. Answer one with task_id=<its id>.`
  - `test_several_open_from_an_asker_whose_accepts_refuse_you_is_refused_naming_them`: the asker
    is a member whose `accepts` leave the answerer out (`NotAccepted`) → the same refusal (the
    epic's test: the catch stays on `UnknownAgent`, which `NotAccepted` subclasses).
  - `test_several_open_from_a_member_is_a_new_message` (Task 2's test stays green).
  - `test_one_open_from_an_unknown_asker_is_answered` and `test_none_open_is_an_unknown_agent`
    (today's behaviour, kept).
- [ ] **Step 2: Run them:** `pytest tests/test_mail.py -k several -v`. They fail
  (`UnknownAgent`).
- [ ] **Step 3: Implement** Decided 4 and 5.
- [ ] **Step 4: Spec:** take MAIL-33's *(proposed)* and its Mismatch off, MCP-9's last bullet's
  *(proposed)* and TNT-14's *(proposed)*. MCP-9's Mismatch now names the configured agent's busy
  conversation and the follow-up only.
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 6: The texts that say how to answer

**Files:**
- Modify: `kubed/hotline/mcp/instructions.py:24-34` (`MEMBER_MAIL`, `CALLER_MAIL`:
  `send_message(to=<its from>, task_id=<its task_id>, message=...)`, no "no task_id")
- Modify: `kubed/hotline/mcp/library.py:105-108` (`MESSAGE_DESCRIPTION`: the same call)
- Modify: `kubed/hotline/mcp/tools.py:504-507` (`task_id`'s description: "The task this answers:
  one of yours waiting on input, or a message in your inbox, by its task_id.", no address)
- Modify: `kubed/hotline/plugin/skills/hotline/SKILL.md:80-85` (answer by `task_id`; a send
  without one answers only a single open task; nothing replaces another)
- Modify: `wiki/Members-and-Mail.md:44-46,64` (answer by `task_id` over MCP; `hotline member
  send` answers only a single open task)
- Regenerate: `python scripts/generate_wiki.py` and
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --write`
- Modify: `CHANGELOG.md` `[Unreleased]` → `### Changed`: "A second message to an inbox no longer
  cancels the first: each is a task of its own, answered with its `task_id`."
- Test: `tests/test_visibility.py` (`test_instructions_per_mode`), `tests/test_inbox.py` (the
  message item's description)
- Spec: `mcp-surface.md` (MCP-8's row, MCP-20, MCP-21)

**Seams:** what a client receives: `client.instructions`, the inbox item's description in
`resources/list`, and `send_message`'s input schema. Their tests catch a text that still says
"no task_id", or instructions over 800 characters behind the 16-character prefix.

- [ ] **Step 1: Write the failing tests:** the instructions with and without the member key
  header hold `task_id=<its task_id>` and not `no task_id`; the message item's description does
  the same; `test_the_instructions_fit_behind_a_prefix` stays green.
- [ ] **Step 2: Run them:** `pytest tests/test_visibility.py tests/test_inbox.py -v`. They fail.
- [ ] **Step 3: Change the texts** above, and regenerate.
- [ ] **Step 4: Measure** the longest instructions (a member's, `directory`, tasks client),
  plain and with the 16-character prefix. MCP-20 says 675 and 739: correct the figures if they
  differ.
- [ ] **Step 5: Spec:** MCP-8's `task_id` cell reads "The task being answered: one of yours
  waiting on input, or a message in your inbox, by its `task_id` (MAIL-33)", with no mark. Take
  MCP-20's "Every text…" *(proposed)* and MCP-21's "It teaches answering mail…" *(proposed)*
  off. Delete MCP-21's and MBR-7's Mismatch, and leave in MCP-20's only the hooks' text (MBR-6).
- [ ] **Step 6: Run the checks** in Global Constraints and the done-when grep. All pass.

## Log

- 2026-12-26: the plan, and the spec rows finished on the wiki's `issue-142`: MAIL-32's mail part
  apart from its configured agent sentence, MAIL-33's place for the several-open refusal (where the
  lookup refuses `to`), MCP-9's texts (`ANSWERED`, `SEVERAL_OPEN`), MCP-24's exception, the
  instruction lengths, and Mismatch notes on the rows the code does not meet yet.
- 2026-12-26: built, one task per commit. The whole-branch review added two decisions: the open
  list keeps at most `OPEN_MAX` (100) ids, the oldest dropped (STA-1), and a failed join is
  logged by type as a failed drop is, so the message is still posted. Decided 7 stands: the member
  route, `hotline member send` and the hooks' text get `task_id` in #150, before the epic
  releases.
