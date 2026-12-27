# `send_message` as an MCP task holds until the answer: Implementation Plan (#152)

> **History.** Planned on 2026-12-27 on the branch `issue-152`, against `issue-142` with #147,
> #150, #151 and #160 merged, from #152's spec, which the epic's agent approved for Dr K. It is
> row 10 of the epic's plan (`2026-12-25-one-inbox-per-name.md`). The spec is in the wiki's
> `superpowers/specs/`: CFG-5 and CFG-6 (`config.md`), DOM-8's `told` (`domain.md`), STA-1's
> `outcomes:` row, STA-12 and STA-19 (`state.md`), MAIL-34 (`mail.md`), and MCP-12, MCP-19,
> MCP-39, MCP-40 and MCP-44 (`mcp-surface.md`), each *(proposed)* where it isn't built yet.
>
> The epic's agent chose the answers recommended: more task workers and a hub cap on backend
> turns (`no-worker-wait`), the ended task itself as the outcome (`outcome-mail`), and any task
> of a named sender (`outcome-scope`). It approved the calls the spec made: `hub.max_running_turns`
> and 256 workers, `execution_ttl`'s formula with its load check, path A ignoring `wait_seconds`
> while it holds, `told` by compare-and-set with the doors recording what they returned, no mail
> for a later `input_required`, the outcome's shape, and no series nor `waiting` count for an
> outcome. It added one condition: the outcome list is bound as #148's open list is, at most
> `OPEN_MAX`, the oldest dropped, living `mail.inbox_ttl` from its last write, and the drop is
> tested.
>
> Three points were settled while checking the approved spec against the code, and the rows say
> them (Decided 7 and 11). `told` carries the turn, so an answer to an input is never mailed
> beside the call that returns it. The sender's own cancel records itself as told. The outcome
> lives only in its list, with no box entry, because a mail landing trims every box entry older
> than `mail.answer_timeout`. The approved sketch had six tasks, and so has this plan: its fourth
> is cut in two (records, then doors) and its docs task is folded into each task. The spec
> carries no history; this plan holds the order and the decisions. Line numbers were checked
> against the branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `send_message` run as an MCP task holds until its task settles, for mail and for a
configured agent's late or background answer; its result outlives the longest wait by an hour;
twenty such holds never delay another send; and an outcome that no call returned lands once in
the sender's inbox.

**Architecture:** The lifetime is `config.execution_ttl`, passed to kubed-mcp's tasks component
and checked against `hub.task_ttl` at load. Path A's wait becomes `Hub.hold`, with no bound.
Room for other sends comes from 256 task workers, while a hub semaphore caps the backend
exchanges at `hub.max_running_turns`. `TaskRecord.told` records what the sender was given. Only
`TaskRecords` writes it, posting an outcome to a per-inbox list when an end is not told. `Mail`
and the `a2a://inbox` library read that list beside the open mail.

**Tech Stack:** Python 3.11+, anyio, pydantic, kubed-mcp 0.17 (tasks, store, bus, inbox),
fastmcp-tasks 4.2, pydocket 0.36, pytest.

**Spec:** the wiki's `superpowers/specs/` rows above.

---

## Design

### Decided

1. **The lifetime (CFG-5, MCP-44).** `config.execution_ttl(hub: HubSettings, mail: MailSettings,
   job_timeouts: Iterable[float]) -> int` returns the largest of `TTL_FLOOR` (900), `hub.input_timeout
   + PARK_MARGIN` (300), `mail.answer_timeout + RESULT_KEPT` (3600), and `max(job_timeouts) +
   RESULT_KEPT` when there is any, rounded up to a whole second. `config.job_timeouts(config:
   HotlineConfig) -> list[float]` is the resolved `job_timeout` of each configured agent, as
   `_job_timeout_is_under_task_ttl` (`config.py:291`) reads them. A root validator,
   `_task_ttl_covers_execution_ttl`, goes after that one. It skips a bare root, as the others do,
   and raises `ValueError("hub.task_ttl must be at least the MCP task's execution_ttl, from
   hub.input_timeout, mail.answer_timeout and every job_timeout")`, quoting no value.
   `TasksComponent.register` (`components.py:224`) passes
   `execution_ttl(config.hub, config.mail, job_timeouts(config))`.
2. **The hold (MCP-12, MCP-44, STA-19).** `Hub.hold(record: TaskRecord) -> TaskRecord` waits for
   the task with no deadline. It loops `self._records.wait(tenant, task_id, after=record.version,
   timeout=HOLD_EVERY)`, with `HOLD_EVERY = 60.0`, until the state is in `SETTLED`. A `None` is
   `_found`'s `TaskNotFound`. `WatchStopped` logs one warning and returns the task as it is, as
   `settle` does (`hub.py:2009-2018`). `mcp/tools.py`'s `_settled(hub, caller, record)` drops its
   `wait_seconds` and calls `hub.hold`; its cancel still calls `Hub.withdraw`, shielded
   (`tools.py:361-374`). `deliver`'s three waits (mail, a queued task, a pending job) use it, so
   `RUNNING` after one means the hub stopped. `Hub.settle` and `clamp_wait` stay path B's. Nothing
   new calls `line.cancel`: `withdraw` is `cancel`, which leaves a `job` task to its `unjob:`
   (BCK-16).
3. **`wait_seconds`'s description** gains its path: "How long to wait for the agent's message
   before returning a task that is still working. As an MCP task the call holds until the task
   settles instead. Defaults to the server's." It names no address. The Tools page is
   regenerated.
4. **The cap (CFG-6, STA-12).** `HubSettings.max_running_turns: int = Item(20, gt=0, doc="The
   most backend exchanges a replica runs at once: a turn's send or answer, or a job's check.",
   env="HUB_MAX_RUNNING_TURNS", arg="--hub-max-running-turns")`. `Hub.__init__` makes
   `self._slots = anyio.Semaphore(settings.max_running_turns)`; anyio 4 makes one outside a loop.
   In `_send_and_store` (`hub.py:1244`), the place is taken before the `sent_turn` mark and given
   back once `line.send` or `line.answer` returns or raises, before anything is stored. So a turn
   that waits for a place is not yet marked sent, and a redelivery of it sends it. In `check_job`
   (`hub.py:1606`), `line.check(record)` runs under it. `_on_event`'s `line.check(record, payload)`
   makes no request and takes no place, nor does a cancel.
5. **The workers (CFG-5).** `components.py` gets `TASK_WORKERS = 256`, given as `concurrency=`.
6. **`told` (DOM-8).** `TaskRecord.told: str | None = None` (`domain/records.py`), described like
   `job`: never returned to a caller. Only `hub/records.py` writes it. `records.told_of(state:
   TaskState, turn: int) -> str` gives `f"{state}:{turn}"` (`completed:2`), and
   `records.told_turn(told: str) -> int` reads the turn back. No view, no A2A `task_of` and no
   `MessageView` carries it: each builds its fields one by one, and a test holds that.
7. **What a write does with `told`.** Each rule is inside the one compare-and-set it names. Only
   the writer whose compare-and-set wins posts.
   - `TaskRecords.update`'s write (`records.py:728`): when the change ends the task (`ended`)
     and leaves `told` as it was, with `old.told` set and `told_turn(old.told) == new.turn`, it
     sets `new.told = told_of(new.state, new.turn)` and notes a post. After the store write, a
     noted post runs `_post_outcome(new)`. `told` empty (a call waits) or naming an earlier turn
     (an answer's call waits) posts nothing.
   - `TaskRecords.returned(tenant: str, caller: str, task_id: str, state: TaskState, turn: int)
     -> None`. It writes nothing when `canonical(old.caller) != canonical(caller)`, or when
     `old.told` is already `told_of(old.state, old.turn)` with `old.state` terminal (told or
     mailed). It also writes nothing when `turn < old.turn`, since a later call is waiting. When
     `old.state` is terminal, `old.turn == turn` and `old.state != state`, it sets
     `told_of(old.state, old.turn)` and posts. Otherwise it sets `told_of(state, turn)` and posts
     nothing.
   - **The sender's own ends set `told` to themselves in their write,** so nothing is mailed:
     `Hub._cancel`'s `cancel` (`hub.py:2199`, which `cancel`, `cancel_parked` and `withdraw` reach),
     `abandon`'s `end` (`hub.py:2254`), `_end_unrun`'s `end` (`hub.py:2057`) and `_unclaimed`
     (`hub.py:963`).
8. **The outcome list (STA-1, MAIL-34).** `records.outcomes_key(tenant: str, inbox: str) -> str`
   gives `t:<tenant>:outcomes:<namespace>/<name>`, through `tenant_key`, beside
   `inbox_mail_key`. `TaskRecords.__init__` also takes `backends: BackendRegistry`, which the
   container builds.
   - `_post_outcome(record)` posts nothing for a `caller` in `NO_NAMES` or in
     `backends.addresses`. Otherwise it appends `task_id` to the list, once, by
     `Store.update(create=True, ttl=mail.inbox_ttl)`. That write drops the ids whose task is gone
     and keeps the last `OPEN_MAX`, so the oldest go. Then it publishes `landed_topic(tenant,
     caller)` so a waiting `next` wakes. A failure is one warning by type and never raises: the
     end stands.
   - `TaskRecords.outcomes(tenant: str, inbox: str) -> list[TaskRecord]` reads the listed tasks
     that still exist, oldest first.
   - `TaskRecords.take_outcome(tenant: str, inbox: str) -> TaskRecord | None` (Task 6) removes
     the oldest id whose task still exists, by compare-and-set, dropping gone ones on the way,
     and returns that task. An emptied list is deleted.
9. **The doors record what they return (MAIL-34).** `Hub.returned(tenant: str, caller: str,
   record: TaskRecord) -> None` calls `TaskRecords.returned(tenant, caller, record.task_id,
   record.state, record.turn)` inside `shielded("its return wasn't recorded", record.task_id)`.
   It never raises: a failure is one warning by type, and cancellation propagates. It checks the
   caller itself, so a door that returns another's task changes nothing (an inbox's answer
   returns the asker's task, `hub.py:614`). The doors are the ones that pass `sender=`:
   - **MCP's `deliver`, both paths.** It calls `returned` with the record behind every return:
     `_answer(...)`, the park (`forms.ask(record)`, state `input_required`), the final `TaskView`,
     and path B's `hub.send` result. `cancel_task` needs nothing (Decided 7).
   - **A2A `send_message`** (`a2a/service.py:246`): it records the record it returns.
   - **A2A `send_streaming_message`** (`a2a/service.py:285`): `frames` gains a keyword `shown:
     Callable[[TaskRecord], None] | None`, called with each record whose frame it yields. The
     service keeps the last one and records it in a `finally`, so a client that hangs up still
     records what it was given.
10. **Reading outcomes (MCP-39, MAIL-34).** In `hub/mail.py`, `Mail.listing` returns
    `list[TaskRecord]` of outcomes (`TaskRecords.outcomes`) then open mail, cut to `INBOX_ROWS`
    together. The library tells them apart by `record.box` against the inbox. `Mail.message`
    returns `MessageView | OutcomeView | None`: an open mail task of the inbox is a message; a
    terminal task whose `caller` is the inbox and whose id is listed is an outcome. `Mail.next`
    first calls `take_outcome`, and gives `OutcomeView.of(record)` when there is one, before
    anything is taken from the box. `Mail.arrival` returns None at once when an outcome is
    listed, as when a message waits. `Mail.waiting` is unchanged, so `_me` and `next`'s
    `waiting` count messages only.
    - `views.OutcomeView` has `id`, `from` (alias of `from_`), `task_id`, `context_id`, `state`
      and `text`. `OutcomeView.of(record)` takes `from` from `display(*address(record.agent))`,
      `state` from `record.state`, and `text` from DOM-10's message when completed, else
      `record.status_message`, `""` when none.
    - `mcp/library.py`'s `outcome_entry(record) -> Entry` is the row: `inbox/<task_id>`, named
      by `from`, showing the state.
11. **No box entry for an outcome.** `Inbox.send(max_age=...)` trims every entry older than its
    `max_age` before each add (kubed-mcp 0.17 `queue.py:155-187`). So an outcome in the box
    would vanish at the next mail an hour on, while its list lives `mail.inbox_ttl`. The list is
    its only home, and `next` gives outcomes before messages.
12. **A read is no call** (MAIL-34 says so): a sender that holds an `a2a://tasks/<id>?wait=`
    read while its path B task ends gets the end there and in its inbox. Nothing marks a read as
    waiting, and the end's write posts before the read wakes. A call whose worker dies leaves
    `told` empty, so nothing is mailed (MAIL-34 says so).
13. **The bundled skill and the instructions are #153's** (MCP-20, MCP-21), building beside this
    change. This plan doesn't touch `kubed/hotline/plugin/` or `mcp/instructions.py`. Telling a
    model that outcomes arrive in its inbox is for them.

### Global Constraints

- Python 3.11 floor: no 3.12+ syntax. FastMCP and MCP symbols only through `kubed.mcp` in
  production code.
- Tenant stays the first required parameter below the doors. Every new key goes through a
  `records` builder and `tenant_key`.
- No task changes a file under `.github/`, and CI needs no change.
- Each task builds its own rows and takes their *(proposed)* off, as each task lists. MCP-44's
  three paragraphs carry a mark each.
- Each task keeps true the `AGENTS.md` lines, the CHANGELOG's `[Unreleased]` and the wiki pages
  that describe what it changes. It regenerates the wiki pages (`python scripts/generate_wiki.py`)
  and `generated/` (`python -m kubed.mcp.generate kubed.hotline.main:create_app --write`) when
  their checks fail.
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

1. **A sender answers its own task's input on path B.** The answering call returns the end, so
   nothing is mailed. The asking call's `told` names the earlier turn (Task 4).
2. **An inbox answers mail.** The answerer's door returns the asker's task, and that call records
   nothing on it. The asker still gets its outcome only when no call of its own returned it
   (Task 5).
3. **An A2A caller with no name** sends with `returnImmediately`: nothing is mailed, and nothing
   fails (Task 5).
4. **An outcome whose task expired** (`hub.task_ttl` is under `mail.inbox_ttl`) is neither listed
   nor given by `next`, and is dropped from the list (Task 6).
5. **A name that mails itself.** Its message is read as a message while open, and its end is read
   as an outcome after (Task 6).

---

### Task 1: The MCP task's lifetime

**Files:**
- Modify: `kubed/hotline/config.py:109-116` (`execution_ttl`, `job_timeouts`, the constants),
  the root validator after `config.py:291`; `kubed/hotline/components.py:224-235`
- Test: `tests/test_config.py` (`:604`'s test replaced, `ITEMS`'s `HUB_TASK_TTL` row),
  `tests/test_mcp_tasks_e2e.py:61` (`test_a_task_lives_past_its_input_timeout`),
  `tests/test_records.py:150,169` (the two expiry tests), `tests/test_mail_e2e.py:72`
- Docs: `CHANGELOG.md` `### Changed`: "An MCP task of `send_message` lives an hour past the
  longest answer it can wait for, and the load refuses a `hub.task_ttl` shorter than that."
- Spec: `config.md` (CFG-5's `execution_ttl` bullet loses its mark and its "Today" sentence),
  `mcp-surface.md` (MCP-44's second paragraph loses its mark)

**Interfaces:**
- Produces: `config.execution_ttl(hub, mail, job_timeouts) -> int`, `config.job_timeouts(config)
  -> list[float]`, `config.RESULT_KEPT = 3600`, `config.TTL_FLOOR = 900` (Decided 1).

**Seams:**
- **`config.execution_ttl`**, a pure function. Catches a wrong term or a lost floor.
- **The load** (`create_app({...})`, and `load_config` as `Cli` calls it). Catches a config that
  boots with a `hub.task_ttl` under the lifetime, and a text that quotes a value.
- **The `CreateTaskResult` a tasks client gets** (`task.create_result.ttl_ms`, as
  `test_a_task_lives_past_its_input_timeout` reads it). Catches a component given the old
  value.

- [ ] **Step 1: Write the failing tests.**
  - `test_execution_ttl_outlasts_the_longest_wait`: with the defaults (`HubSettings()`,
    `MailSettings()`, `[3600.0]`) it is `7200`. With `input_timeout=3000`, `answer_timeout=60` and
    no job timeouts it is `3660`. With `answer_timeout=60` and `[1.0]` it is `3660`. With
    `answer_timeout=1` and `[7200.0]` it is `10800`. With `input_timeout=60`, `answer_timeout=1`
    and `[1.0]` it is `3601`.
  - `test_task_ttl_must_cover_execution_ttl`: `create_app` with `hub: {task_ttl: 5000}` and the
    default mail and agents fails with `hub.task_ttl must be at least the MCP task's
    execution_ttl`, and the text has no digit. With `task_ttl: 7200` it loads.
  - `test_an_agents_job_timeout_lengthens_execution_ttl`: an agent with `job_timeout: 10000` and
    `task_ttl: 86400` loads, and `job_timeouts` of it holds `10000.0`.
  - In `tests/test_mcp_tasks_e2e.py`, `test_a_task_lives_past_its_input_timeout` now expects
    `ttl == 7_200_000`.
- [ ] **Step 2: Run them.** `pytest tests/test_config.py tests/test_mcp_tasks_e2e.py -k "ttl"`
  fails.
- [ ] **Step 3: Implement** Decided 1.
- [ ] **Step 4: Mend the tests that load a short `task_ttl`.** `test_records_expire` and
  `test_the_indexes_expire_with_their_records` build their own `TaskRecords` from the app's
  `Store`, `Bus`, `Turns` and `Jobs`, with `HubSettings(task_ttl=2, context_ttl=1,
  input_timeout=1)` and `MailSettings(answer_timeout=1, inbox_ttl=1)`: the root check holds a
  config, not a record store. `test_an_unanswered_mail_expires_on_the_real_worker` drops
  `task_ttl=60`. `ITEMS`'s `HUB_TASK_TTL` row reads `"90000"`, and every row still loads beside
  `beside`.
- [ ] **Step 5: Run `pytest` whole.**
- [ ] **Step 6: Docs and spec,** as listed. Then the checks.

### Task 2: Path A holds until the task settles

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`Hub.hold`, `HOLD_EVERY`, beside `settle` at `:1997`);
  `kubed/hotline/mcp/tools.py` (`_settled` `:361`, `deliver` `:161` and its docstring, the module
  docstring, `wait_seconds`' description `:476`)
- Test: `tests/test_mail.py:303`, `tests/test_mcp_tasks_e2e.py:1061,1144` (rewritten),
  `tests/test_mail_e2e.py`, `tests/test_hub_turns.py`
- Regenerate: `wiki/Tools.md`
- Docs: `wiki/Clients.md` (Claude Code: "a long `send_message` turn arrives as a task, which holds
  until the answer, mail and background turns too"); `AGENTS.md` (the "A turn runs only as Docket
  work" invariant, both its clauses, the queued task's and the pending turn's: each such wait
  is `_settled`, held by `Hub.hold` with no bound, never `wait_seconds`, in a worker of its own); `CHANGELOG.md` `### Changed`: "`send_message` run as an MCP task now holds
  until its task settles, for mail, a queued message and a background turn alike, instead of
  returning "Still working" after `wait_seconds`."
- Spec: `mcp-surface.md` (MCP-12's mark and its "today" clause; MCP-44's first paragraph),
  `state.md` (STA-19's mark and its "today" clause)

**Interfaces:**
- Produces: `Hub.hold(record: TaskRecord) -> TaskRecord`; `_settled(hub, caller, record)`.

**Seams:**
- **`send_message` called as an MCP task** (`call_tool_task` on `served.mcp()`, as
  `tests/test_mcp_tasks_e2e.py` does), with a short `hub.max_wait`. Catches a hold that still
  ends at `wait_seconds`, and a cancel that leaves the task.
- **`Hub.hold`**, with the bus closed under it (as `tests/test_hub_turns.py:879`'s test closes
  it). Catches a stop that hangs the hold.

- [ ] **Step 1: Write and rewrite the tests.**
  - `tests/test_mail_e2e.py`, `test_a_held_send_gets_its_answer_after_the_old_bound`: with
    `config(engine, default_wait=0.1, max_wait=0.2)`, `tester` sends to `docs` (opened) as a task
    with `wait_seconds: 0`. After 0.5 s the MCP task is still `working` (`still_waits`). `docs`
    answers with `task_id`, and the MCP task's result is `completed` with the answer as its
    `message`.
  - `tests/test_mail_e2e.py`, `test_cancelling_a_held_send_cancels_its_task`: the same send is
    cancelled with `tasks/cancel`. The Hotline task reads `cancelled`, and its message stays in
    `docs`'s box.
  - `tests/test_mail.py`'s `test_mcp_path_a_waits_bounded_and_runs_no_turn` becomes
    `test_mcp_path_a_holds_and_runs_no_turn`. The result comes once the task is answered, not at
    `wait_seconds`, and still queues and runs no turn.
  - `tests/test_mcp_tasks_e2e.py`'s `test_a_waiting_mcp_task_runs_on_docket_and_returns_at_its_wait`
    becomes `test_a_waiting_mcp_task_runs_on_docket_and_holds_until_it_ends`: the result is
    `completed`, `turn 2`, and its turn was Docket work.
    `test_a_background_job_on_path_a_returns_working_and_completes_later` becomes
    `test_a_background_job_on_path_a_holds_until_it_completes`: both cases return `completed` with
    `done`, and `cancelled == []`. Add `test_cancelling_a_held_background_job_cancels_once`: a
    `tasks/cancel` of a pending job's hold cancels the task. The mock is told to cancel that job
    once (its `unjob:`), never twice.
  - `tests/test_hub_turns.py`, `test_hold_returns_the_task_when_the_bus_closes`: a `Hub.hold` on a
    `working` task returns it `working` when the bus closes, well before `HOLD_EVERY`.
- [ ] **Step 2: Run them.** They fail.
- [ ] **Step 3: Implement** Decided 2 and 3.
- [ ] **Step 4: Run `pytest` whole.** A test that asserted "Still working" from a path A wait is
  rewritten to its settled result. Path B's (`test_mail.py:288`, `tests/test_prefix.py`) pass
  unchanged.
- [ ] **Step 5: Docs, the Tools page and spec,** as listed. Then the checks.

### Task 3: The turn cap and the workers

**Files:**
- Modify: `kubed/hotline/config.py` (`HubSettings.max_running_turns`), `kubed/hotline/hub/hub.py`
  (`_slots`, `_send_and_store` `:1244`, `check_job` `:1575`), `kubed/hotline/components.py`
  (`TASK_WORKERS`)
- Test: `tests/test_mcp_tasks_e2e.py`, `tests/test_jobs_e2e.py`, `tests/test_config.py` (an
  `ITEMS` row)
- Regenerate: `generated/`, `wiki/Configuration.md`; `examples/config.yaml` gains
  `max_running_turns: 20` under `hub` with a comment
- Docs: `AGENTS.md`, a learned invariant: "**A backend exchange runs under the hub's cap**
  (`Hub._slots`, `hub.max_running_turns`): `_send_and_store`'s send or answer, its place taken
  before the `sent_turn` mark, and `check_job`'s check; never a cancel, an event's payload or a
  wait. The task workers are `TASK_WORKERS` (256), because a path A hold keeps one." CHANGELOG
  `### Added`: "`hub.max_running_turns` caps the backend turns a replica runs at once (20)."
  `### Changed`: "The task workers rise to 256, so waiting sends never delay a turn."
- Spec: `config.md` (CFG-5's concurrency bullet and CFG-6's row and paragraph lose their marks,
  and the "today" sentences go), `state.md` (STA-12's mark and its "Today" sentences),
  `mcp-surface.md` (MCP-44's third paragraph; MCP-44 now has no mark)

**Interfaces:**
- Consumes: Task 2's hold, so a path A send to an inbox keeps its worker.
- Produces: `HubSettings.max_running_turns: int`; `components.TASK_WORKERS = 256`.

**Seams:**
- **Real Docket workers under `serving`** (`tests/served.py`), with `OpenAIMock` and its gate.
  Catches workers too few for holds, a cap that isn't one, and a pending job that keeps its place.
- **The load** (`create_app`, `ITEMS`). Catches a bad bound or env name.

- [ ] **Step 1: Write the failing tests.**
  - `tests/test_mcp_tasks_e2e.py`, `test_twenty_held_sends_leave_room_for_a_turn` (the name
    MCP-44 cites): with the default `tasks` component, `tester` sends twenty messages to
    `docs` (opened) as MCP tasks, and each is `working`. A legacy client's `send_message` to
    `assistant` then returns `completed` within 5 seconds, and the twenty are still `working`. They
    are cancelled at the end.
  - `test_a_turn_past_the_cap_waits_for_a_place`: with `hub: {max_running_turns: 1}`, one send
    to `assistant` is held at the mock's gate, and a second (another conversation, `wait_seconds:
    0`) is sent. The mock has seen one request after 0.3 s. Once the gate opens both complete,
    and the mock has seen two.
  - `tests/test_jobs_e2e.py`, `test_a_pending_job_holds_no_turn_place`: with `max_running_turns:
    1`, a background job is left pending at the mock, and a second send to `assistant` completes
    at once.
  - `tests/test_config.py`: an `ITEMS` row `("HUB_MAX_RUNNING_TURNS", "--hub-max-running-turns",
    "hub", "max_running_turns", "5", 5)`, and `max_running_turns: 0` fails the load.
- [ ] **Step 2: Run them.** The twenty-holds test fails on twenty workers, and the cap test on
  no cap.
- [ ] **Step 3: Implement** Decided 4 and 5.
- [ ] **Step 4: Run `pytest` whole.**
- [ ] **Step 5: Regenerate, docs and spec,** as listed. Then the checks.

### Task 4: `told`, and the outcome list

**Files:**
- Modify: `kubed/hotline/domain/records.py` (`told`), `kubed/hotline/hub/records.py`
  (`told_of`, `told_turn`, `outcomes_key`, `TaskRecords.__init__`, `update`, `returned`,
  `_post_outcome`, `outcomes`), `kubed/hotline/hub/hub.py` (the sender's own ends, Decided 7's
  last bullet), `kubed/hotline/components.py` if the container needs telling about
  `BackendRegistry`
- Test: `tests/test_records.py`, `tests/test_hub_cancel.py`, `tests/test_domain.py`
- Docs: `AGENTS.md` (Layout: `records.py` gains `outcomes_key` among the builders in the "Only
  `domain.tenant_key`" invariant; a learned invariant: "**An end is told once** (MAIL-34). Only
  `TaskRecords` writes `told`: `update`'s end at the turn `told` names posts the outcome, and
  `returned` records a door's return; the sender's own ends (`_cancel`, `abandon`, `_end_unrun`,
  `_unclaimed`) set it to themselves. `_post_outcome` skips `NO_NAMES` and configured names, keeps
  `OPEN_MAX` ids for `mail.inbox_ttl`, and never raises."); no CHANGELOG line yet (Task 5's
  says it)
- Spec: `domain.md` (DOM-8's `told` row loses its mark), `state.md` (STA-1's `outcomes:` row
  loses its mark)

**Interfaces:**
- Produces: `TaskRecord.told`; `records.told_of(state, turn) -> str`; `records.told_turn(told) ->
  int`; `records.outcomes_key(tenant, inbox) -> str`; `TaskRecords.returned(tenant, caller,
  task_id, state, turn) -> None`; `TaskRecords.outcomes(tenant, inbox) -> list[TaskRecord]`.

**Seams:**
- **`TaskRecords`** on the `engine` fixture: `update`, `returned` and `outcomes`, with the store
  read for the list's TTL (`tests.fakes`' TTL helper, as `test_records.py:1040` reads `open:`'s).
  Catches a double post, a missed post, a post to no name, a list that grows past its bound or
  outlives `mail.inbox_ttl`.
- **`Hub.cancel` and `Hub.abandon`** (`tests/test_hub_cancel.py`'s setups). Catches a sender's own
  cancel that gets mailed.

- [ ] **Step 1: Write the failing tests** in `tests/test_records.py`. Each makes a task of
  `alice` to `default/docs` and ends it with `update`, as the open-list tests do.
  - `test_an_end_after_a_return_is_mailed_once`: `returned(..., WORKING, 1)`, then an end
    `completed` at turn 1. `outcomes(T, "default/alice")` is that task, and `told` is
    `completed:1`. A second write of the ended task posts nothing more.
  - `test_an_end_while_a_call_waits_is_not_mailed`: an end with `told` empty lists nothing. A
    `returned(..., COMPLETED, 1)` after it lists nothing either.
  - `test_a_return_after_the_end_mails_it`: an end `failed`, then `returned(..., WORKING, 1)`,
    lists the task once, `told` `failed:1`.
  - `test_an_answers_turn_is_not_mailed_until_returned`: `returned(..., INPUT_REQUIRED, 1)`, the
    task moves to turn 2 and ends: nothing listed. Then `returned(..., WORKING, 2)` and a later
    end at turn 2 would list it, and `returned(..., COMPLETED, 2)` lists nothing (Review Focus 1).
  - `test_another_callers_return_changes_nothing`: `returned` with `caller="default/docs"` writes
    no `told`.
  - `test_no_name_and_a_configured_name_get_no_outcome`: parametrized over `default/anonymous`,
    `default/a2a` and `default/assistant` as the caller, a returned-then-ended task lists nothing.
  - `test_the_outcome_list_drops_its_oldest`: with `records_module.OPEN_MAX` set to 3, five
    mailed ends list the last three, oldest first.
  - `test_the_outcome_list_lives_inbox_ttl`: the `outcomes:` key's TTL is `mail.inbox_ttl`,
    within a second, after each post.
  - `test_an_expired_outcome_is_skipped`: a listed task whose record is deleted isn't read, and
    the next post drops its id.
  - `test_a_racing_end_and_return_mail_once`, with `racy`: `returned(..., WORKING, 1)` and the
    ending `update` race, under `asyncio.gather`, twenty times. Each lists the task once. On
    Redis in CI too, through `engine`.
  - `tests/test_hub_cancel.py`, `test_a_senders_own_end_is_never_mailed`: for `Hub.cancel` after a
    `returned(..., WORKING, 1)`, for `Hub.abandon` and for `Hub.withdraw`, the task ends with `told`
    its own end and lists nothing.
  - `tests/test_domain.py`, `test_told_is_never_shown`: a `TaskView`, an A2A `task_of` and a
    `MessageView` of a record with `told` set have no `told` anywhere in their JSON.
- [ ] **Step 2: Run them:** `pytest tests/test_records.py tests/test_hub_cancel.py
  tests/test_domain.py -k "told or outcome or mailed or senders_own"`. They fail.
- [ ] **Step 3: Implement** Decided 6, 7 and 8 (but `take_outcome`).
- [ ] **Step 4: Run `pytest` whole.**
- [ ] **Step 5: Docs and spec,** as listed. Then the checks.

### Task 5: The doors record what they return

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`Hub.returned`), `kubed/hotline/mcp/tools.py`
  (`deliver`), `kubed/hotline/a2a/service.py` (`send_message`, `send_streaming_message`,
  `frames`' `shown`)
- Test: `tests/test_mail_e2e.py`, `tests/test_mcp_tasks_e2e.py`, `tests/test_a2a_send.py`,
  `tests/test_a2a_stream.py`, `tests/test_jobs_e2e.py`
- Docs: `AGENTS.md`, the "Who signed in" invariant: the doors that pass `sender=` also call
  `Hub.returned` with what they return. CHANGELOG `### Added`: "An answer nobody waited for
  reaches its sender's inbox, once." (Task 6 makes it readable.)

**Interfaces:**
- Consumes: Task 4's `TaskRecords.returned` and `outcomes`.
- Produces: `Hub.returned(tenant, caller, record) -> None`; `frames(..., shown=)`.

**Seams:**
- **`send_message` over MCP**, path A (`call_tool_task`) and path B (`mode="legacy"`), under
  `serving`, then `TaskRecords.outcomes` of the sender. Catches a door that records nothing or the
  wrong state, and an answer's door that writes on the asker's task.
- **A2A `SendMessage` and `SendStreamingMessage`** through `tests/a2a_client.py`, named with
  `Hotline-Agent`. Catches the A2A doors.

- [ ] **Step 1: Write the failing tests.**
  - `tests/test_mail_e2e.py`, `test_a_late_answer_reaches_the_senders_inbox`: `tester` sends to
    `docs` on path B with `wait_seconds: 0` and gets `submitted`. `docs` answers it. `tester`'s
    outcomes are that task, `completed`, once.
  - `test_a_held_send_that_returns_the_answer_mails_nothing`: the same on path A. The MCP task
    returns `completed`, and nothing is listed.
  - `test_an_answer_records_nothing_on_the_askers_task`: `docs`'s answering call leaves the
    task's `told` as `tester`'s call set it (Review Focus 2).
  - `tests/test_mcp_tasks_e2e.py`, `test_an_input_answered_on_path_b_is_not_mailed`: `nightly`'s approval is answered with
    `send_message(task_id, inputs)` on path B, waiting to the end. Nothing is listed (Review
    Focus 1, end to end).
  - `tests/test_jobs_e2e.py`, `test_a_configured_agents_late_answer_is_mailed`: a path B send to
    `assistant` with `wait_seconds: 0` returns `working`. The mock then answers, and `tester`'s
    outcomes are the task, `completed`.
  - `tests/test_a2a_send.py`, `test_an_a2a_send_records_what_it_returned`: named
    `Hotline-Agent: alice`, a `returnImmediately` send whose turn completes later is listed once.
    A blocking send that returns `completed` lists nothing. With no `Hotline-Agent` (`default/a2a`)
    nothing is listed and nothing fails (Review Focus 3).
  - `tests/test_a2a_stream.py`, `test_a_stream_cut_before_the_end_is_mailed`: a named stream
    closed by its client after the first frame, then the turn completes: listed once. A stream
    read to its end lists nothing.
- [ ] **Step 2: Run them.** They fail.
- [ ] **Step 3: Implement** Decided 9.
- [ ] **Step 4: Run `pytest` whole.**
- [ ] **Step 5: Docs,** as listed. Then the checks.

### Task 6: Outcomes in the inbox

**Files:**
- Modify: `kubed/hotline/hub/records.py` (`take_outcome`), `kubed/hotline/hub/mail.py`
  (`listing`, `message`, `next`, `arrival`), `kubed/hotline/views.py` (`OutcomeView`),
  `kubed/hotline/mcp/library.py` (`outcome_entry`, the folder, `{message_id}`, `next`, and
  `INBOX_DESCRIPTION`'s and the message's descriptions, which name no absolute address)
- Test: `tests/test_inbox.py`, `tests/test_mail_e2e.py`, `tests/test_me.py`
- Regenerate: `wiki/Resources.md`
- Docs: `wiki/Inboxes-and-Mail.md` (a paragraph: what nobody waited for arrives as an outcome,
  `{id, from, task_id, context_id, state, text}`, listed until `next` takes it, never answered,
  linking MAIL-34); `AGENTS.md` (the "The inbox is read only through `Mail`" invariant: the
  folder and `{message_id}` are the inbox's outcomes, then its open mail tasks; `next` takes an
  outcome by `take_outcome` before anything from the box, and the `next` invariant says so too); CHANGELOG `### Added`: "The inbox
  lists the outcomes of your sends that nobody waited for, and `a2a://inbox/next` gives them
  first."
- Spec: `mail.md` (MAIL-34's mark), `mcp-surface.md` (MCP-39's outcome paragraph, the MCP-19
  table's three marks and the miss sentence's, MCP-40's `waiting` mark)

**Interfaces:**
- Consumes: Task 4's `outcomes`, Task 5's doors.
- Produces: `TaskRecords.take_outcome(tenant, inbox) -> TaskRecord | None`;
  `views.OutcomeView` and `OutcomeView.of(record)`; `Mail.message(...) -> MessageView |
  OutcomeView | None`; `Mail.next(...) -> tuple[MessageView | OutcomeView | None, int]`.

**Seams:**
- **The `a2a://inbox` reads** through the in-process MCP client (`tests/test_inbox.py`'s
  `connections` and `naming`): the folder's `_index.json`, `a2a://inbox/{id}`, `a2a://inbox/next`
  with and without `?wait=`, and `a2a://agents/_me`. Catches a wrong shape or order, an outcome
  given twice, a wait that sleeps through one, and a count that includes it.
- **`send_message`** with an outcome's `task_id`. Catches an answer that is taken.

- [ ] **Step 0: Merge the base if it moved.** `git fetch origin issue-142`. If `HEAD` isn't up to
  date with it (#153 may have landed), merge it with `git merge --no-ff`, keeping every spec row
  from both sides. If the wiki pointer moved, merge `origin/issue-142`'s wiki commit inside
  `wiki/` (a real merge, both parents), and push that wiki commit before committing the pointer,
  as #150 did. Check with `git -C wiki merge-base --is-ancestor <issue-142's wiki commit> HEAD`.
  If the push can't be made, stop and say so: Dr K makes it.
- [ ] **Step 1: Write the failing tests.** Each makes an outcome as Task 5's
  `test_a_late_answer_reaches_the_senders_inbox` does, `tester` to `docs`.
  - `test_an_outcome_is_listed_before_the_messages`: `tester` has one outcome and one message
    from `bob`. Its folder's rows are the outcome (named `docs`, state `completed`), then the
    message.
  - `test_an_outcome_reads_as_its_end`: `a2a://inbox/<id>` is exactly `{"id": id, "from":
    "docs", "task_id": id, "context_id": ctx, "state": "completed", "text": "done"}`. A refused
    one (`POST /inbox/refuse` with reason `not mine`) reads `state` `rejected`, `text` `not
    mine`. An expired mail reads `failed`, `text` `no answer from docs`.
  - `test_next_gives_an_outcome_once_and_first`: with an outcome and a waiting message, `next`
    gives the outcome, then the message, then `null`. The folder no longer lists the outcome,
    `{id}` misses, and the message's task is `working`.
  - `test_two_reads_of_next_never_share_an_outcome`, with `racy`: two `next` at once give it to
    one.
  - `test_a_waiting_next_wakes_for_an_outcome`: `next?wait=5` is open when the answer lands, and
    returns `{message: <the outcome>, uri: "a2a://inbox/<id>", waiting: 0}` in well under 5
    seconds.
  - `test_me_does_not_count_an_outcome`: `_me` reads `waiting` 0 with one outcome listed.
  - `test_an_outcome_is_never_answered`: `send_message(to="docs", task_id=<it>, message="thanks")`
    is refused as a message to an ended task, and the outcome stays listed.
  - `test_an_expired_outcomes_task_is_neither_listed_nor_given` (Review Focus 4): the task's
    record is deleted, so the folder doesn't list it, `next` gives `null`, and the list is empty
    after.
  - `test_a_name_that_mails_itself` (Review Focus 5): `docs` sends to `docs` with `wait_seconds:
    0` and answers itself. While open, `{id}` reads a message (`sender`, no `state`). After the
    answer it reads an outcome.
- [ ] **Step 2: Run them:** `pytest tests/test_inbox.py tests/test_mail_e2e.py tests/test_me.py -k
  outcome`. They fail.
- [ ] **Step 3: Implement** Decided 8's `take_outcome`, 10 and 11.
- [ ] **Step 4: Run `pytest` whole.**
- [ ] **Step 5: Regenerate, docs and spec,** as listed. Then the checks. Confirm that no
  *(proposed)* mark is left on #152's rows: `grep -n "proposed" wiki/superpowers/specs/*.md`
  shows none in CFG-5, CFG-6, DOM-8's `told`, STA-1's `outcomes:`, STA-12, STA-19, MAIL-34,
  MCP-12, MCP-19's inbox rows, MCP-39, MCP-40 or MCP-44.
