# A second message in a busy conversation waits its turn: Implementation Plan (#146)

> **History.** Planned on 2026-12-26 on the branch `issue-146`, against `issue-142`, after #148
> merged there. The spec is #146's notes, which the agent of epic #142 approved with four answers
> (`wait-for-answer`, `next-runs`, `conversation-only`, `on-with-switch`) and two conditions: a
> queued turn that isn't first never holds a Docket worker, and Hotline's `metadata` keys are
> `hotline_`-prefixed and win a clash. No draft spec was on the branch. This round wrote the rows
> into the wiki's `superpowers/specs/` on the wiki branch `issue-146`: MAIL-32, MCP-9, MCP-12,
> STA-1, STA-7, STA-13, STA-17 and STA-18 (new), BCK-3, BCK-19, BCK-31 (new), CFG-15 and DOM-8.
> The spec carries no history; this plan holds the order and the decisions. Line numbers were
> checked against the branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A second message in a configured agent's conversation becomes its own task. By default
it waits in the conversation's queue for the tasks before it; with `queue: false` it is sent at
once. Every Responses request tells the agent whose message it is.

**Architecture:** `ContextBusy` goes, and every send retries its conversation claim as mail does.
`hub/records.py` keeps a queue per conversation, which a task joins at its create and leaves at
its ending write. A task behind the head queues no turn: it arms a fallback timer. The ending
write that removes the head queues the next head's turn on Docket. The cursor is read when a turn
is claimed, not when its task is made. `openai_responses` adds
`hotline_context_id`, `hotline_task_id` and `hotline_sender` to `metadata`.

**Tech Stack:** Python 3.11 to 3.15, `kubed-mcp` 0.16 (`Store`, `Bus`, Docket through the tasks
component), pytest.

**Spec:** MAIL-32, MCP-9, MCP-12, STA-1, STA-7, STA-13, STA-17, STA-18, BCK-3, BCK-19, BCK-31,
CFG-15 and DOM-8, in the wiki's `superpowers/specs/`. The epic's plan is
[2026-12-25-one-inbox-per-name.md](2026-12-25-one-inbox-per-name.md).

---

## Design

### Decided

1. **No send is refused for a busy conversation** (MAIL-32, MCP-9). `_free_context` only checks
   that the conversation exists, for every send, and `_open` re-reads and claims again a lost
   claim for every send, up to `CREATE_RETRIES`, then `StoreConflict`, as #148 made it for mail.
   `ContextBusy`, `_busy`, `_context_busy`, `_BUSY_STATES`, `CLAIM_GRACE` and `_age` go, with the
   error's mappings in `a2a/errors.py`, `http/members.py` and `member_cli.py`. `_unclaimed` stays
   as it is: its ended create keeps the conversation's latest task one that exists (STA-13).
2. **`queue` is on `BackendConfig`** (BCK-31), since the queue is the hub's, not a backend's. It
   is not an agent field. The `previous_response_id` check is a model validator on
   `OpenAIResponsesConfig` that skips when `info.context` has `resolving` (a backends entry is
   checked once, by its own name).
3. **`TaskRecord.queue: bool = False`** (DOM-8) is set by `_open` from the agent's resolved config
   (`BackendRegistry.resolved(name, namespace).queue`), never for mail. The records layer reads
   only the record, so a task's own flag decides its joins and leaves even if the config changes.
4. **The queue lives in `hub/records.py`** (STA-17), with no cap: a cap would drop an entry whose
   task would then count as the head (STA-17) and run beside the real one. A leave costs one
   `get_many` over the queue. Its key is `queue_key(tenant, caller, agent,
   context_id)`, written only by compare-and-set. `create` joins the stored record when it has
   `queue` set, is `submitted` at turn 0 and has no entry yet, so a redelivery joins only when the
   first join failed. `update` leaves on a terminal write, as `_drop_open` does. Both prune entries
   whose task has ended or gone. A failed join or leave is one WARNING by type. `is_head` answers
   true for a task with no entry (STA-17).
5. **The head's leave starts the next turn** (STA-18). Only the write that makes a task terminal
   (its old state was not) leaves, so a second write to an ended task starts nothing.
   `_leave_queue` reads the entries' records first (one `get_many`), then removes the entry and
   the dead ones by compare-and-set. It returns the new head's `(task_id, turn)` when no live
   entry stood before the leaving task's own and the head has not run that turn (`submitted`,
   `turn` below the entry's). The read comes after the ending write, so of two tasks ending
   together the last to read sees both ended and starts the third. Ruling (Task 4): the build
   does not require that this write removed the entry, as first planned: a join prunes an ended
   task's entry, and one landing between a head's ending write and its leave would otherwise
   leave the next task to the 60-second fallback. An entry already pruned starts the head when
   its turn has not run; a second `add` of a turn is idempotent. `update` then calls
   `Turns.enqueue` for it. `TaskRecords` takes `Turns` (the
   container builds both; `Turns` needs nothing of records). A failure there, `NoScheduler`
   included (`hotline member` on the store), is one WARNING by type and never fails the write: the
   fallback runs it. `Hub.stop`'s writes leave their queues too, inside its one 10-second bound;
   the next head's turn then waits on Docket for a worker on any replica, or for the restart.
6. **A waiting task's turn is never queued until it is the head** (STA-18). Its fallback is its
   own Docket key, `t:<tenant>:queued:<task_id>:<n>` (`queued_key` in `hub/turns.py`), armed with
   `docket.replace` 60 seconds out (`QUEUE_RECHECK = 60.0`, `Turns.recheck`). `_open` arms it for
   every new `queue` task before its create, as mail arms its expiry first, so a crash between the
   create and anything after still leaves the task a timer; a head's fallback later finds its turn
   run and does nothing. It runs
   `work.queued` (`Hub.requeue`): nothing for a task that has ended or run that turn,
   `Turns.enqueue` for a head, and `Turns.recheck` again for a task still behind one. So no run
   that isn't the head ever holds the `turn:` key, and the leave's `add` of the new head's turn is
   never refused by one: no wake-up is lost. `add` is refused only while the head's own turn runs,
   which makes every way of starting a turn idempotent. This departs from the notes, which had a
   turn that isn't first re-arm its own `turn:` key: two runs under one `turn:` key share the
   runner key, so the second would take the first's sent turn for a redelivery and fail it
   (STA-11). The epic's condition stands: nothing waits in a worker, and the head's predecessor
   brings the next forward; the timer is the fallback. `work.queued` re-arms its own key while it
   runs: pydocket 0.36's `schedule.lua` lets a `replace` pass a key that holds a run and bumps its
   generation, and `terminal.lua` keeps the superseded run's ending from clobbering the new one.
   Task 5's end-to-end fallback test holds that on the real Docket. Should it ever fail, the
   re-arm goes under a per-attempt key, `queued:<task_id>:<n>:<attempt>`, as `stuck:` does.
   `FakeDocket` never frees a run's key, so the unit tests count calls; idempotence under the real
   Docket rests on the claim's `old.turn >= number` guard, which Task 5 tests through the hub.
7. **A turn still checks the queue before its claim** (`_claim_and_run`), as a guard: not the
   head, it calls `Turns.recheck` and ends with nothing written. No path queues such a turn
   (Decided 6), so the guard only keeps STA-18 true against a bug. A turn of a record with `queue`
   false never reads the queue.
8. **The cursor is taken in the claim** (BCK-19). `_claim_and_run` reads the context before its
   claim when `number == 1`, and the claim's mutator writes `backend_state["cursor"]` only on a
   claim that is no redelivery (`old.runner_key is None` and no `sent_turn`). `_open` stops
   copying it. The same claim clears the waiting `status_message` (`WAITING`).
9. **`Accepted.waits`** is true when the accepted task has `queue` set, is still `submitted` at
   turn 0, and is behind the head: read after the join, or after a redelivery found the task. A
   waiting task is written `status_message = WAITING` by one `update` while it is still
   `submitted` at turn 0 (STA-17). The read comes after the join, so a head that leaves after it
   starts this task's turn itself; one that left before it made this task the head.
10. **`Hub.enqueue(a: Accepted, message_id: str)`** starts an accepted task: nothing for one that
    waits (its fallback is armed), `Turns.enqueue` otherwise; a failure fails the task `NOT_QUEUED` and raises, as
    `send` does today. `send` (path B) calls it in place of `start`. Path A calls it for a task
    that waits, then waits with `hub.settle(a.record, wait_seconds)`, and a cancel of that wait
    withdraws the task, as mail's does (MCP-12). A head still runs inline. When the predecessor's
    leave also queued its Docket turn, the claim lets one runner have it; path A then waits as it
    does for any turn another runner holds.
11. **`metadata`** (BCK-3) is added by `request_body`, which takes the task: `BackendTask` gains
    `context_id` and `caller` (`TaskRecord` has both). `METADATA_KEYS = ("hotline_context_id",
    "hotline_task_id", "hotline_sender")`, `METADATA_MAX = 16`. The load check is a model
    validator on `OpenAIResponsesConfig` that runs on the entry and on each resolved agent, whose
    error `resolve` prefixes with the agent's name.

### Left unchanged

Mail and its open list (#148), the `expire:` and `input:` timers, path A's park and resume, the
A2A and HTTP doors (they call `Hub` and get the new behaviour), and `set_cursor` (still unchecked:
the last turn to end writes it). #101's follow-up uses the queue's `turn` but is not built here.

## Global Constraints

- Python 3.11 floor: no 3.12+ syntax (AGENTS.md rule 3).
- Every key goes through a builder under `t:<tenant>:`: `queue_key` in `hub/records.py`,
  `queued_key` in `hub/turns.py`, with `canonical` addresses.
- No text quotes a value: the load checks name the backend or the agent, never `body`'s content.
- A race test on the memory engine takes `racy`. A test on a store takes `engine` (through its
  fixtures), so CI runs it on Redis too. An end-to-end test uses `tests/served.py`'s `serving`
  with `async with` in the test.
- Every task passes, from the repository root: `ruff check .`, `pytest`,
  `python scripts/generate_wiki.py --check`,
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`, and, when it touches the
  spec, model-docs' check (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`): only
  the four `Specification.md` link problems the base already has.
- A task that builds a row takes its *(proposed)* off and deletes the Mismatch it fixes, in the
  wiki on the branch `issue-146`, and the submodule pointer moves with it.
- No task changes a file under `.github/`.

## Review Focus

1. **A head that ends between a waiting task's join and its `waits` read:** the waiting task
   runs within seconds, never only at the 60-second fallback (Decided 9). Test in Task 5.
2. **A queued task cancelled while it waits:** it leaves the queue and its fallback later does
   nothing; the head runs on. Test in Task 5.
3. **A head whose record expired (`hub.task_ttl`) without its leave:** readers skip it and the
   next task runs by its fallback. Test in Task 4 (skip) and Task 5 (run).
4. **An agent's `body.metadata` that already holds `hotline_task_id`:** Hotline's value wins, and
   the pair counts once toward 16. Test in Task 7.
5. **A redelivered path B send, or a redelivered path A leg, of a waiting task:** it joins the
   queue once and is still `waits`. Test in Task 4 (join) and Task 6 (path A).

---

### Task 1: Every send opens its own task; `ContextBusy` goes

**Files:**
- Modify: `kubed/hotline/hub/hub.py:83-96` (`CLAIM_GRACE`, `_BUSY_STATES` go), `:153-160` (`_age`
  goes), `:361-365` (`_context_busy` goes), `:441-443` (docstring), `:840-882` (`_open`: retry
  for all), `:884-895` (`_unclaimed` docstring), `:910-959` (`_free_context` without `mail=`,
  `_busy` goes)
- Modify: `kubed/hotline/domain/errors.py:121`, `kubed/hotline/domain/__init__.py:23,118`,
  `kubed/hotline/a2a/errors.py:16,75`, `kubed/hotline/http/members.py:29,72,86,346` (409 text:
  "The agent is offline."), `kubed/hotline/member_cli.py:32,79,375`
- Modify: `AGENTS.md`: the MAIL-32 invariant becomes "**No send makes its conversation busy**
  (MAIL-32): `_free_context` only checks that the conversation exists, and `_open` re-reads and
  claims again a lost claim, up to `CREATE_RETRIES`, then `StoreConflict`."
- Test: `tests/test_hub_accept.py`, `tests/test_hub_cancel.py`, `tests/test_tenants.py`,
  `tests/test_member_send_route.py`
- Regenerate: `generated/` and `wiki/Endpoints.md`
- Spec: MCP-9 (the busy line in its standing list goes, so does its first *(proposed)* bullet's
  mark and the Mismatch's `ContextBusy` clause), MAIL-32's first *(proposed)* sentence, STA-13's
  Mismatch

**Interfaces:**
- Produces: `Hub._free_context(tenant, caller, agent, shown, context_id) -> ContextRecord`
  (raises only `ContextNotFound`).

**Seams:** `Hub.accept` with the `hub` and `records` fixtures. Its tests catch a second task on a
conversation whose latest is `working` or `input_required` being accepted with its own id and the
same `context_id`, and two racing sends both landing (`racy`). They miss the order the two run in
(Task 5). `POST /members/{member_key}/send` in `test_member_send_route.py` catches that the route
no longer answers `context_busy`.

- [ ] **Step 1:** Turn `test_a_busy_context_is_refused` into
  `test_a_second_message_in_a_busy_conversation_is_its_own_task` (accepted, a new `task_id`, the
  same `context_id`, the first left `working`). Turn `test_two_sends_on_one_context_accept_exactly_one`
  into `test_two_sends_racing_on_one_conversation_are_both_accepted` (`racy`; both records exist,
  the context's `latest_task_id` is one of them). Delete
  `test_a_claim_without_its_task_is_busy_within_the_grace`,
  `test_a_lost_claim_whose_recheck_passes_is_busy` and
  `test_a_busy_conversation_is_a_409_context_busy`. Rename
  `test_a_claim_without_its_task_is_free_after_the_grace` (`:687`) to
  `test_a_claim_without_its_task_holds_nothing`, its claim made now (`ago(0)`). In
  `test_tenants.py:237` assert the second tenant's send is accepted. Update the docstrings of
  `tests/test_hub_cancel.py:1127` (`assert_free`), `:1401` and `:1479` (no grace, no
  `ContextBusy`).
- [ ] **Step 2:** Run `pytest tests/test_hub_accept.py tests/test_tenants.py` and see the new
  tests fail on `ContextBusy`.
- [ ] **Step 3:** Remove the busy path as the Files list says.
- [ ] **Step 4:** Run `grep -rn "ContextBusy\|context_busy\|CLAIM_GRACE\|_BUSY_STATES\|_busy(" kubed tests`
  and see nothing; run `python -m kubed.mcp.generate kubed.hotline.main:create_app --write` and
  `python scripts/generate_wiki.py`.
- [ ] **Step 5:** The spec edits above, then every check in Global Constraints.

### Task 2: The cursor is taken when the turn is claimed

**Files:**
- Modify: `kubed/hotline/hub/hub.py:832-836` (`_open` stops copying the cursor), `:1003-1032`
  (`_claim_and_run`: read the context for turn 1, write it in `claim`)
- Test: `tests/test_hub_accept.py:150`, `tests/test_hub_turns.py`
- Spec: BCK-19's Mismatch goes

**Interfaces:**
- Produces: a claim of turn 1 that is no redelivery sets `backend_state["cursor"]` to the
  context's `backend_cursor` when it has one, and leaves `backend_state` otherwise.

**Seams:** `Hub.accept` then `Hub.run_turn` with the `scripted` backend fake. Its tests catch a
task made while an earlier one runs sending the cursor the earlier one stored, and a redelivered
claim keeping the cursor it sent. They miss a real backend's use of it (Task 8).

- [ ] **Step 1:** Replace `test_a_continued_context_seeds_the_cursor` with
  `test_a_new_task_holds_no_cursor_until_its_turn_is_claimed` (after `accept`, `backend_state ==
  {}`). Add to `test_hub_turns.py`:
  `test_a_task_made_while_another_runs_sends_the_cursor_that_one_stored` (accept A, run A to a
  result with `cursor="resp_a"`; B, accepted before A ran, is handed `backend_state["cursor"] ==
  "resp_a"`), and `test_a_redelivered_claim_keeps_the_cursor_it_sent` (set the context's cursor
  to `resp_b` after the first claim; the redelivered turn's record still holds the first one).
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 8.
- [ ] **Step 4:** `pytest tests/test_hub_accept.py tests/test_hub_turns.py tests/test_tenants.py`
  passes, `test_the_backend_cursor_is_per_tenant` included.
- [ ] **Step 5:** BCK-19's Mismatch goes, then every check in Global Constraints.

### Task 3: The `queue` setting

**Files:**
- Modify: `kubed/hotline/backends/base.py:103-130` (`BackendConfig.queue: bool = Field(True,
  description=...)`), `kubed/hotline/backends/openai_responses.py:126-157` (the
  `previous_response_id` validator, Decided 2)
- Modify: `kubed/hotline/domain/records.py:15-51` (`TaskRecord.queue: bool = Field(False, ...)`),
  `kubed/hotline/hub/hub.py` `_open` (sets it, Decided 3)
- Test: `tests/test_config.py` or `tests/test_backends.py` (load), `tests/test_hub_accept.py`
- Regenerate: `generated/`, `wiki/Configuration.md`
- Spec: BCK-31's mark, CFG-15's `queue` mark, DOM-8's `queue` mark

**Interfaces:**
- Produces: `BackendConfig.queue: bool` (default `True`); `TaskRecord.queue: bool` (default
  `False`).

**Seams:** `create_app({...})` (the load) and `Hub.accept`. The load tests catch `queue: false`
with `continuity: previous_response_id` failing with a text that names the backend and no value,
and `queue: false` with `conversation` loading. The accept tests catch `record.queue` true for a
default agent, false for `queue: false` and false for mail. They miss what the flag does (Tasks 4
and 5).

- [ ] **Step 1:** `test_queue_false_needs_conversation_continuity`,
  `test_queue_false_loads_with_conversation_continuity`,
  `test_a_task_to_a_queuing_agent_is_marked_queue`, `test_a_task_with_queue_false_is_not`,
  `test_mail_is_never_queued`.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Add the fields and the validator.
- [ ] **Step 4:** Regenerate `generated/` and the wiki pages; `pytest`.
- [ ] **Step 5:** The marks above, then every check in Global Constraints.

### Task 4: The conversation's queue in `hub/records.py`

**Files:**
- Modify: `kubed/hotline/hub/records.py:96` (add `queue_key`), `:187-234` (`create` joins),
  `:313-371` (`update` leaves); the constructor takes `Turns` (`hub/turns.py`)
- Test: `tests/test_records.py`
- Spec: STA-17's mark (all but its `status_message` bullet, which Task 5 builds), STA-1's
  `queue:` row mark

**Interfaces:**
- Produces: `queue_key(tenant: str, caller: str, agent: str, context_id: str) -> str` →
  `t:<tenant>:queue:<canonical caller>:<canonical agent>:<context_id>`;
  `TaskRecords.head(tenant: str, caller: str, agent: str, context_id: str) -> tuple[str, int] | None`:
  the first entry whose task is live; `TaskRecords.is_head(record: TaskRecord) -> bool` (true
  with no entry); private `_join_queue(record)` and `_leave_queue(record) -> tuple[str, int] |
  None` (Decided 4 and 5). `update`'s leave calls `Turns.enqueue(tenant, *new_head)`. An emptied
  queue is deleted.

**Seam:** `TaskRecords` (`create`, `update`, `head`, `is_head`) on the `engine` fixture, with a
`FakeDocket`-backed `Turns`. Its tests catch membership, order, TTL, pruning, races and the one
`enqueue` a head's leave makes. They miss whether a turn obeys the queue (Task 5).

- [ ] **Step 1:** `test_a_queued_task_joins_its_conversations_queue_at_create` (entry `[id, 1]`),
  `test_a_redelivered_create_joins_once`, `test_a_task_created_ended_joins_no_queue`,
  `test_an_ending_write_leaves_the_queue_however_it_ends` (parametrized: completed, failed,
  cancelled), `test_a_task_at_an_input_stays_the_head`,
  `test_a_reader_skips_a_head_whose_record_is_gone` (delete the head's key; `head` names the
  second), `test_a_task_with_no_entry_is_the_head`,
  `test_a_redelivered_create_joins_when_its_first_join_failed`,
  `test_the_heads_leave_queues_the_next_turn_once` (`docket.added == [(turn_key(t, b,
  1), (t, b, 1))]`), `test_a_leave_behind_the_head_queues_nothing`,
  `test_a_head_and_its_successor_ending_together_start_the_third` (`racy`),
  `test_a_second_write_to_an_ended_task_queues_nothing`,
  `test_a_failed_enqueue_never_fails_the_write` (a `Turns` that raises `NoScheduler`; the update
  returns the ended record, one WARNING), `test_two_creates_racing_both_join_in_write_order`
  (`racy`), `test_a_queue_lives_context_ttl`.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 4 and 5; the container wiring of `TaskRecords` gets `Turns` in
  `components.py`. The leave is its own call in `TaskRecords.update`, beside `_drop_open`, never
  folded into it: #149 adds a series hook there too, and the merge must be two lines side by
  side (the epic's agent, 2026-12-26).
- [ ] **Step 4:** `pytest tests/test_records.py` on memory (and on Redis with
  `HOTLINE_TEST_REDIS_HOST` when one is to hand), then `pytest`.
- [ ] **Step 5:** The marks above, then every check in Global Constraints.

### Task 5: A turn waits for the head without a worker

**Files:**
- Modify: `kubed/hotline/hub/turns.py` (`queued_key`, `QUEUE_RECHECK`, `Turns.recheck`),
  `kubed/hotline/hub/work.py` (`queued`, added to `WORK`), `kubed/hotline/hub/hub.py`
  (`WAITING`, `Accepted.waits`, `_open` writes `WAITING`, `_claim_and_run`'s guard,
  `Hub.requeue`, `Hub.enqueue` and `send` at `:1458-1462`)
- Modify: `AGENTS.md`: `queued_key` joins the key-builder list ("Only `domain.tenant_key`
  formats…"), and a new invariant: "**A waiting task queues no turn** (STA-18). A task behind its
  queue's head arms only its `queued:` fallback (`Turns.recheck`). Only the head's leave
  (`TaskRecords.update`) and the fallback (`Hub.requeue`) queue a turn, by `add`, so no run that
  isn't the head holds a `turn:` key and nothing waits for a queue in a worker." Scope the
  sentence to a waiting task's turn: `Hub.enqueue` still queues every other.
- Test: `tests/test_hub_turns.py`, `tests/test_turns.py`, new `tests/test_queue_e2e.py`
- Spec: STA-17's `status_message` bullet, STA-14's *(proposed)* sentence, STA-18's mark (but its
  path A sentence, Task 6), STA-1's
  `queued:` row, MAIL-32's second *(proposed)*, MCP-9's second *(proposed)* bullet

**Interfaces:**
- Consumes: `TaskRecords.is_head`, `Turns.enqueue` (Task 4).
- Produces: `queued_key(tenant: str, task_id: str, number: int) -> str` →
  `t:<tenant>:queued:<task_id>:<n>`; `Turns.recheck(tenant, task_id, number) -> None` (`replace`
  at now + `QUEUE_RECHECK`); `work.queued(tenant, task_id, number, hub: Inject[Hub])` →
  `Hub.requeue(tenant, task_id, number) -> None` (Decided 6); `Accepted.waits: bool`;
  `Hub.enqueue(a: Accepted, message_id: str) -> None` (Decided 10);
  `WAITING = "waiting for the tasks before it in this conversation"`.

**Seams:** `Hub.send`, `Hub.accept` and `Hub.run_turn` with `FakeDocket` and the `scripted`
backend: they catch a waiting task queuing no turn and arming its fallback, `WAITING` on the record
and its clearing at claim, the guard, and the fallback's three outcomes. The end-to-end seam
(`serving` with `OpenAIMock`'s gate, real Docket) catches the order of two sends, the queue's
behaviour behind an input, a failure and a cancel, and the epic's concurrency condition. It
misses path A (Task 6).

- [ ] **Step 1:** In `test_hub_turns.py`: `test_a_waiting_send_queues_no_turn_and_arms_its_fallback`
  (no `turn:` key in `docket.added`; `docket.whens[queued_key(...)]` about 60 s out; the record
  `submitted` with `WAITING`), `test_every_queue_task_arms_its_fallback_before_its_create`
  (a `Turns.recheck` that raises: no record is made),
  `test_a_turn_queued_again_after_it_ran_does_nothing` (`run_turn` twice for turn 1 under one
  runner key after it completed: one backend call),
  `test_a_head_whose_record_expired_lets_the_next_run_by_the_fallback`, `test_a_head_that_ends_before_the_waits_read_leaves_no_wait`
  (the head ended inside a patched `TaskRecords.create`: `waits` false, the turn queued),
  `test_the_claim_clears_waiting`, `test_a_turn_that_isnt_the_head_ends_with_nothing_written`
  (the guard: `runner_key` None, the fallback re-armed),
  `test_the_fallback_queues_a_turn_whose_head_ended_unseen` (the head's leave's `enqueue`
  raises; `docket.fire(queued_key(...))` adds the turn, which runs: the restart case),
  `test_the_fallback_rearms_behind_a_live_head`,
  `test_the_fallback_does_nothing_for_an_ended_or_run_task`, and
  `test_cancelling_a_stuck_head_lets_the_next_run` (the head left `working` under its runner, as a
  cursor-write timeout leaves it: `Hub.cancel` on it queues the next task's turn, which runs; the
  `stuck-head` ruling the epic's agent accepted asks for it). In `test_turns.py`:
  `test_queued_key_carries_the_tenant`.
- [ ] **Step 2:** In `tests/test_queue_e2e.py`, through MCP path B on one conversation:
  `test_a_second_message_runs_after_the_first` (the first `gated`; the second is `submitted` with
  `WAITING` and the mock has seen one request; after `release()` both complete, the second's
  request after the first's response), `test_a_queued_message_waits_for_an_input_ahead`
  (it runs only once the input is answered; and, `hub.input_timeout` short, once it times out),
  `test_a_failed_or_cancelled_head_lets_the_next_run`, `test_cancelling_the_queued_one_leaves_the_head_alone`,
  `test_queued_turns_past_concurrency_never_delay_another_agent` (25 sends on one
  conversation behind a gated head, `tasks.concurrency` 20; a send to a second agent completes
  inside its wait), and `test_a_lost_bring_forward_runs_by_the_fallback_on_docket`
  (`QUEUE_RECHECK` patched to half a second, the leave's `enqueue` made to fail once: the waiting
  task completes, which also proves the real Docket takes `work.queued` re-arming its own key).
- [ ] **Step 3:** Run them and see them fail.
- [ ] **Step 4:** Decided 6, 7, 9 and 10 (`Hub.enqueue`, which `send` now calls).
- [ ] **Step 5:** `pytest`; then the spec marks and every check in Global Constraints.

### Task 6: Path A sends a waiting task to Docket

**Files:**
- Modify: `kubed/hotline/mcp/tools.py:280-325` (`a.waits`: `hub.enqueue`, then `hub.settle`, a
  cancel withdraws)
- Modify: `AGENTS.md` ("A turn runs only as Docket work… or inside path A's own execution": a
  waiting task's always on Docket)
- Test: `tests/test_mcp_tasks_e2e.py`, `tests/test_tools.py`
- Spec: STA-7's and MCP-12's *(proposed)* sentences, STA-18's path A sentence

**Interfaces:**
- Consumes: `Accepted.waits`, `Hub.enqueue` (Task 5).

**Seam:** the MCP task client (`fastmcp_tasks.client`) against `serving`. Its tests catch a
waiting path A send running on Docket and returned at `wait_seconds` as MCP-13's still-working
task, one that completes inside the wait returned whole, and `tasks/cancel` of a waiting task
cancelling it while the head runs on. They miss nothing the path B tests catch.

- [ ] **Step 1:** `test_a_waiting_mcp_task_runs_on_docket_and_returns_at_its_wait`,
  `test_a_waiting_mcp_task_that_settles_in_its_wait_is_returned_whole`,
  `test_cancelling_a_waiting_mcp_task_leaves_the_head_alone`,
  `test_a_redelivered_leg_of_a_waiting_task_still_waits` (`test_tools.py`, accept twice under one
  carried id).
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 10.
- [ ] **Step 4:** `pytest`; then the spec marks and every check in Global Constraints.

### Task 7: `metadata` in every Responses request

**Files:**
- Modify: `kubed/hotline/backends/base.py:345-350` (`BackendTask` gains `context_id: str`,
  `caller: str`), `kubed/hotline/backends/openai_responses.py:126-157` (`metadata: bool = True`,
  the validator), `:189-201` (`request_body(agent, input, cursor, task)`), `:285`, `:402`
- Modify: `tests/mock_backends.py:31` (`FakeTask` gets the two fields)
- Test: `tests/test_backend_send.py`, `tests/test_backend_answer.py`, `tests/test_config.py`
- Regenerate: `generated/`, `wiki/Configuration.md`
- Spec: BCK-3's *(proposed)*, CFG-15's `metadata` mark, the "*(proposed)* `metadata`" in
  backends.md's `openai_responses` intro

**Interfaces:**
- Produces: `request_body(agent: OpenAIResponsesConfig, input: str | list[dict[str, Any]],
  cursor: str | None, task: BackendTask) -> dict[str, Any]`; `METADATA_KEYS`, `METADATA_MAX`.

**Seam:** `OpenAIResponsesBackend.send` and `.answer` against `OpenAIMock`, reading
`mock.requests[i].body`; the load through `create_app`. They catch the three keys on a first
message and on an answer, the agent's keys kept, Hotline's winning a clash, `metadata: false`,
and the three load failures (not an object; 14 agent keys plus three; the agent named). They miss
a live n8n endpoint, which nobody has checked.

- [ ] **Step 1:** `test_every_request_carries_hotlines_metadata`,
  `test_an_answer_carries_hotlines_metadata`, `test_hotlines_metadata_wins_a_clash`,
  `test_metadata_false_sends_only_the_agents_own`,
  `test_metadata_past_16_pairs_fails_the_load_naming_the_agent`,
  `test_metadata_that_is_no_object_fails_the_load`,
  `test_n8n_takes_a_request_with_metadata` (`N8nMock`).
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 11.
- [ ] **Step 4:** Regenerate; `pytest`.
- [ ] **Step 5:** The marks above, then every check in Global Constraints.

### Task 8: Both doors end to end, and the docs

**Files:**
- Test: `tests/test_queue_e2e.py`
- Modify: `CHANGELOG.md` (`[Unreleased]` → `### Changed`: "A second message in a conversation
  is no longer refused: it waits for the tasks before it, or, with `queue: false`, goes at
  once." `### Added`: "Responses requests carry Hotline's context id, task id and sender in
  `metadata`; `metadata: false` turns it off.")
- Spec: any mark left; `grep -n "(proposed)" wiki/superpowers/specs/state.md` shows none of
  STA-17 or STA-18

**Seams:** `serving` with both mocks, over MCP and over A2A (`tests/a2a_client.py`). They catch
the issue's done-when lines end to end; they add no unit seam.

- [ ] **Step 1:** `test_two_messages_both_answered_over_a2a` (`SendMessage` twice with one
  `contextId`), `test_the_second_continues_the_first_backend_conversation` (`N8nMock`,
  `continuity: conversation`: the second request's `conversation` is the first's),
  `test_queue_false_sends_both_at_once_with_one_context_id` (`OpenAIMock` with `continuity:
  conversation`, the first gated: two requests seen before `release()`, both with the same
  `metadata.hotline_context_id`), and `test_cancelling_the_head_over_a2a_lets_the_second_run`.
- [ ] **Step 2:** Run them; a failure here is a bug in an earlier task, fixed in its file.
- [ ] **Step 3:** CHANGELOG, and every check in Global Constraints.
- [ ] **Step 4:** Once #149 has landed on `issue-142`, merge `issue-142` into this branch (the
  build agent's merge, left uncommitted for the job), keeping #149's series hook and this
  branch's queue leave as two calls in `TaskRecords.update` and both sets of STA-1 rows, then
  every check again. Not before #149 lands; the pull request is not marked ready without it.

---

## Self-review

- **Spec coverage:** MAIL-32 (Tasks 1, 5), MCP-9 (1, 5), MCP-12 (6), STA-1 (4, 5), STA-7 (6),
  STA-13 (1), STA-17 (4, 5), STA-18 (5, 6), BCK-3 (7), BCK-19 (2), BCK-31 (3), CFG-15 (3, 7),
  DOM-8 (3). The issue's done-when: both answered (5, 8), the second after the first on one
  backend conversation (5, 8), `queue: false` at once with one context id (8), a cancel leaves
  the other (5, 6, 8), a restart (5, the fallback).
- **Proportion:** eight tasks, one build turn each. The change is small enough per task to build
  without subagents.
