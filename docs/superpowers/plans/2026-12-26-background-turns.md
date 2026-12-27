# Long-running answers: background turns for `openai_responses`, Implementation Plan (#147)

> **History.** Planned on 2026-12-26 on the branch `issue-147`, against `issue-142`, after #146
> merged there. The spec is #147's notes, which the agent of epic #142 approved with five answers
> (`index-and-metadata`, `standard-webhooks`, `one-hour`, `signature-only`, `one-change`) and its
> points: two limits and their load check, a pending result that lets go of its worker, checks
> with a 60 s ceiling, a signed event route outside sign-in, first lands wins, one cancel on every
> end, and the no-worker test. No draft spec was on the branch. This round wrote the rows into the
> wiki's `superpowers/specs/` on the wiki branch `issue-147`: BCK-1, BCK-3, BCK-14, BCK-16,
> BCK-18, BCK-29, BCK-32 to BCK-35 (new), CFG-15, DOM-8, MCP-12, STA-1, STA-11, STA-12, STA-13,
> STA-14, STA-19 (new), TNT-4, HTTP-3, HTTP-7 (new) and AUTH-2. Four rulings depart from the notes,
> each argued below (Decided 2, 3, 4 and 9). Function names, not line numbers, locate the code: #149 still
> builds in the same files.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A background job behind `openai_responses` can run for as long as its own limit allows,
holding no worker, surviving a restart, and finishing by a check or by a signed event.

**Architecture:** `timeout` becomes one request's limit and `job_timeout` the job's. A create
that answers `queued` or `in_progress` returns a pending `TurnResult` naming its `job`; the hub
arms two Docket timers (`check:` and `job:`), writes a response index, and writes the task
`working` with `job` set and no runner. A check is one short Docket run that calls
`Backend.check`; an event at `POST /backends/{name}/events` is verified, matched to its task,
and either arms a check now or applies the whole response it carries. The result applies by the
usual compare-and-set, so the first to land wins.

**Tech Stack:** Python 3.11 to 3.15, `kubed-mcp` 0.16 (`Store`, `Bus`, Docket through the tasks
component, `mcp.route`), `httpx2`, pytest.

**Spec:** BCK-1, BCK-3, BCK-14, BCK-16, BCK-18, BCK-29, BCK-32 to BCK-35, CFG-15, DOM-8, MCP-12,
STA-1, STA-11, STA-12, STA-13, STA-14, STA-19, TNT-4, HTTP-3, HTTP-7 and AUTH-2, in the wiki's
`superpowers/specs/`. The epic's plan is
[2026-12-25-one-inbox-per-name.md](2026-12-25-one-inbox-per-name.md).

---

## Design

### Decided

1. **`job_timeout` and `events_secret` are on `BackendConfig`** (CFG-15), so the hub reads the
   job limit from any resolved agent, whatever its kind. `job_timeout: float = Field(3600, gt=0)`;
   `events_secret: SecretStr | EnvRef | None = None`, resolved by `read_env` as `AgentAuth.token`
   is. `OpenAIResponsesBackend.agent_fields` becomes `("model", "body", "timeout",
   "job_timeout")`. The load check is a root validator on `HotlineConfig`,
   `_job_timeout_is_under_task_ttl`, written as `_answer_timeout_is_under_task_ttl` is (both
   sections through `getattr`), over every agent resolved with `resolve` (its own `job_timeout`,
   else its backend's; a backend entry with no agent is not checked); its text is `hub.task_ttl must be greater than every job_timeout`. An `events_secret` that is
   not base64 after an optional `whsec_` fails the load with `events_secret is not a Standard
   Webhooks secret`.
2. **A pending result is `TurnResult.job: str | None`** (BCK-1), the id of the job, plus
   `TurnResult.check_after: float | None`, the wait a `429` asked for. The notes had `pending:
   bool`; the hub needs the id for the index, and the id is a backend's own key in
   `backend_state`, which the hub never reads (BCK-19), so it travels as its own field. A result
   with `job` set is pending whatever its `state`. `TaskRecord.job: str | None` (DOM-8) holds it;
   `finished()` clears it, and a new `pending_at(old, result, status)` in `hub/records.py` sets it,
   with `state: working`, `runner_key: None`, `status_message: BACKGROUND`
   (`"the agent is working in the background"`) and the result's `backend_state` less `sent_turn`.
3. **The `b:<backend>:` keys carry no tenant** (STA-1). OpenAI's events carry only `data.id`,
   never a tenant, so an index under `t:<tenant>:` could never be read by an event. The response
   index `b:<backend>:resp:<response_id>` holds `{tenant, task_id}` for `hub.task_ttl`; the
   delivery note `b:<backend>:evt:<sha256 hex of webhook-id>` lives 24 h. Both are built only by
   `backend_key(backend, rest)` in `hub/records.py`, and AGENTS.md's key invariant gains them as
   the second exception after `changed:`. The notes' `evt:` key had no tenant either; the index
   had one, which nothing could have read.
4. **`hotline_tenant` joins `METADATA_KEYS`** (BCK-3), so the metadata fallback the epic chose
   (`index-and-metadata`) can find a task: `hotline_task_id` alone names no tenant. The fallback
   matters only for a whole-response event whose index write failed. An event that beats the
   create reply finds its task not yet pending (no `job`), and changes nothing; the first check
   brings the result 2 s later.
5. **The backend owns the wire, the hub the task.** `Backend.check(agent, task, payload=None) ->
   TurnResult` and `Backend.event(entry, body: Mapping) -> JobEvent | None` (BCK-1), with
   `JobEvent(job: str, tenant: str | None, task_id: str | None, payload: dict | None)` in
   `backends/base.py`. `Line.check(task, payload=None)` passes the agent. `BackendRegistry.entry(name)
   -> tuple[BackendConfig, type[Backend]]` and `async built(kind)` find a backend by its entry's
   name (`KeyError`). `openai_responses.check` maps `payload` without a request, or makes one
   `GET`; it answers pending (`job` kept) for `queued`, `in_progress`, a `429` (with
   `check_after`), a `5xx`, a transport error and a timeout, and a turn result for anything else.
6. **The check-back** (BCK-33) is `work.check_job(tenant, task_id, turn, attempt)` under
   `check_key(tenant, task_id, turn)`, armed with `docket.replace`, so a run re-arms its own key as
   `work.queued` does (#146's Decided 6). `PAUSES = (2.0, 4.0, 8.0, 16.0, 32.0, 60.0)`: attempt 1
   is armed `PAUSES[0]` out by `_store_pending`, and an unfinished attempt `n` arms attempt `n + 1`
   `PAUSES[min(n, 5)]` out, so checks come at 2, 4, 8, 16, 32, 60, 60 s; a `check_after` replaces
   that pause, clamped to `[PAUSES[0], 60.0]`. `Hub.check_job` calls the backend only for a task
   `working` at `turn` with its `job`; one still `working` at `turn` under a runner with no `job`
   (the pending write not landed yet) is re-armed without a call, on the same pauses, while
   `attempt < 3`; anything else ends the chain.
7. **One way to store a result.** `_send_and_store`'s tail (cursor or forget, `_redacted`, the
   input timer, the guarded write, the #32 cancel) becomes `Hub._store_result(record, result,
   line, secrets, guard)`, where `guard(old) -> bool` says whether the result may apply: "held by
   this runner" for a turn, "`working` at that turn with that `job`" for a check or an event. Its
   #32 cancel of a `failed` result that keeps a `response_id` so serves a failed check too
   (BCK-33). A pending result goes through `_store_pending` instead, after `_redacted` as every
   result: arm, index, then `pending_at`.
8. **The turn's claim skips a pending task** (STA-11): `claim` returns None when `old.job` is set
   and `old.turn >= number`, so a Docket turn redelivered after its pending write runs nothing,
   and is never failed by STA-11's guard. Path A's redelivered leg sees the same record.
9. **Timers are cancelled by whoever ends the task, never by the hook** (BCK-32). `docket.cancel`
   cancels a running execution too (AGENTS.md: a cancel reaches path B that way), so a hook in
   `TaskRecords.update` that cancelled both keys would cut the very run making the write, before
   its own `_next_in_queue` and notice ran. So each ender cancels only the others: a cancel
   (`Hub._cancel`) and an event cancel `check:` and `job:`; a check that applies cancels `job:`;
   the job limit cancels `check:`. A late timer finds the task ended and does nothing. The epic
   asked that every end cancel both timers; this keeps that for every end that can, and leaves a
   run's own key to end itself.
10. **One backend cancel, through the hook** (BCK-16). `TaskRecords.update` gains `_end_job(old,
    new)`, its own call beside `_drop_open`, `_next_in_queue` and #149's series hook: a write
    that ends a task whose `job` is still set (an end other than its result) adds
    `work.unjob(tenant, task_id, turn)` under `unjob_key`, best effort, one WARNING by type.
    `Hub.unjob` reads the task and calls `line.cancel(record)` (its `backend_state` has the
    `response_id`). `Hub._cancel_backend` and `Hub._cancelled` skip the backend's `cancel` for a
    record with `job` set, so neither `cancel_task`'s `_reach_runner` nor a path A cancel landing
    after the pending write posts a second one. `TaskRecords` takes `Jobs` as it takes `Turns`.
11. **`Jobs`** (`hub/jobs.py`) is the Docket side, built like `InputTimers`: `check_key`,
    `job_key`, `unjob_key` (tenant-keyed, through `tenant_key`), and `arm(tenant, task_id, turn,
    deadline)` (the `job:` timer by `add`, then the first `check:` 2 s out), `recheck(tenant,
    task_id, turn, attempt, after)`, `check_now(...)`, `unjob(...)` and `drop(tenant, task_id,
    turn, *, check: bool = False, limit: bool = False)`, each best effort with one WARNING by
    type, except `arm`, whose failure `_store_pending` logs (BCK-32).
12. **Events** (BCK-35): the route holds no rule. `kubed/hotline/http/events.py` declares it with
    `public=True`, builds a `domain.Delivery(webhook_id, timestamp, signature, body: bytes)` from
    the three headers (missing ones empty) and the raw body, and calls `Hub.job_event(backend,
    delivery, now=time())`. The hub does the rest, in this order: the entry and its secret
    (`BackendRegistry.entry`; none, no secret, or a kind whose `event` is the default:
    `EventsOff`, 404), `webhooks.verify(secret, delivery, now)` (`BadSignature`, 401), the
    delivery note by create-if-absent (a repeat: return), `Backend.event` (None: return), then the
    task (Task 8). A store failure, or a failed `check_now`, after the note forgets it, best
    effort, and raises `StoreUnavailable` (503). `kubed/hotline/backends/webhooks.py` holds
    `verify` and `key_of(secret) -> bytes`, pure.
13. **Path A** (MCP-12): a turn that returns a record with `job` set is waited on as a waiting
    queue task is: `hub.settle(record, wait_seconds)`, and a cancel of that wait calls
    `hub.withdraw`, shielded. The same holds for a resumed leg (`_resume`).

### Left unchanged

Streaming turns (never pending), n8n (no `background`, so never pending), the conversation's queue
(a pending head holds it, and its ending write queues the next head as any end does), the input
timer, `stop()` (a pending task is in no `_running`), and A2A and path B, which already wait
bounded and read the record.

## Global Constraints

- Python 3.11 floor: no 3.12+ syntax (AGENTS.md rule 3).
- Every `t:` key goes through `tenant_key`; every `b:` key through `backend_key`.
- No text quotes a value: the load checks name settings; the route's answers quote nothing the
  request sent; no log holds a URL, a header or a secret.
- A store test takes `engine`, a race test `racy`; an end-to-end test uses `tests/served.py`'s
  `serving` with `async with` in the test; a replica test runs on Redis only.
- Every task passes, from the repository root: `ruff check .`, `pytest`,
  `python scripts/generate_wiki.py --check`,
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`, and, as it touches the
  spec, model-docs' check (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`): only
  the four `Specification.md` link problems the base already has.
- A task that builds a row takes its *(proposed)* off and deletes the Mismatch it fixes, in the
  wiki on the branch `issue-147`, and the submodule pointer moves with it.
- No task changes a file under `.github/`.

## Review Focus

1. **A Docket turn redelivered after its pending write:** nothing is sent again and the task stays
   pending (Decided 8). Test in Task 3.
2. **A check and an event bringing the result together:** one write applies, the message is
   stored once, and the `job:` timer is cancelled once. Test in Task 8 (`racy`).
3. **A whole-response event whose `data.id` is another turn's response:** nothing changes. Test in
   Task 8.
4. **A `Retry-After` of a day, or a date years out:** the next check is 60 s out. Test in Task 4.
5. **A pending task cancelled by its caller:** the backend gets one `POST …/cancel`, not two.
   Test in Task 5.

---

### Task 1: Two limits and the event secret in the config

**Files:**
- Modify: `kubed/hotline/backends/base.py` (`BackendConfig.job_timeout`, `.events_secret` and its
  validator; `HttpBackendConfig.timeout`'s description: "Seconds per HTTP request.")
- Modify: `kubed/hotline/backends/openai_responses.py` (`agent_fields`)
- Modify: `kubed/hotline/config.py` (`_job_timeout_is_under_task_ttl`)
- Modify: `examples/config.yaml` (an agent with its own `timeout`)
- Test: `tests/test_config.py`, `tests/test_backend_configured.py`
- Regenerate: `generated/`, `wiki/Configuration.md`
- Spec: CFG-15's *(proposed)* marks and its Mismatch go, and BCK-29's sentence

**Interfaces:**
- Produces: `BackendConfig.job_timeout: float` (default 3600), `BackendConfig.events_secret:
  SecretStr | None` once loaded; an agent's resolved `timeout` and `job_timeout`.

**Seams:** the load, `create_app({...})`. Its tests catch an agent's own `timeout` and
`job_timeout` winning over its backend's, `hub.task_ttl: 3600` with the default job limit failing
with the text above and no number in it, an agent's `job_timeout: 90000` failing under the
default `task_ttl` of 86400, an `{env: NAME}` secret resolving (`monkeypatch.setenv`), and a
non-base64 secret failing without quoting it. They miss the limits' use (Tasks 2 and 5).

- [ ] **Step 1:** Write the five load tests above, then
  `test_an_agent_sets_its_own_timeout_and_job_timeout` in `tests/test_backend_configured.py`
  (`registry.resolved(...).timeout == 900`, its neighbour's 300).
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 1.
- [ ] **Step 4:** `python -m kubed.mcp.generate kubed.hotline.main:create_app --write` and
  `python scripts/generate_wiki.py`.
- [ ] **Step 5:** CFG-15's and BCK-29's marks, then every check in Global Constraints.

### Task 2: A background create returns pending; `check` reads it

**Files:**
- Modify: `kubed/hotline/backends/base.py` (`TurnResult.job`, `.check_after`; `JobEvent`;
  `Backend.check`, `Backend.event` defaults; `BackendTask.tenant`)
- Modify: `kubed/hotline/backends/registry.py` (`Line.check`, `BackendRegistry.entry`, `built`)
- Modify: `kubed/hotline/backends/openai_responses.py` (`_exchange` without the poll loop,
  `POLL_INTERVAL` and `_Seen.retry_after` go; `check`; `METADATA_KEYS` gains `hotline_tenant`;
  `_retry_after` falls back to `None`)
- Test: `tests/test_backend_background.py` (rewritten), `tests/test_backend_send.py` (metadata)
- Test fakes: `tests/mock_backends.py` (`OpenAIMock`: a background create answers `queued`, and
  `GET /responses/{id}` answers `in_progress` until `finish(id, status="completed")`; a scripted
  status per GET for 429, 5xx and 404)
- Spec: BCK-1's, BCK-3's, BCK-14's and BCK-18's marks and Mismatches go

**Interfaces:**
- Produces: `TurnResult.job: str | None`, `TurnResult.check_after: float | None`;
  `Backend.check(agent, task, payload: Mapping[str, Any] | None = None) -> TurnResult` (default: a
  failed result, `the agent's backend has no background jobs`); `Backend.event(entry, body) ->
  JobEvent | None` (default None); `JobEvent`; `Line.check(task, payload=None)`;
  `BackendRegistry.entry(name) -> tuple[BackendConfig, type[Backend]]`,
  `await BackendRegistry.built(kind) -> Backend`.

**Seams:** `OpenAIResponsesBackend.send` and `.check` against `OpenAIMock` over `client_for`.
Their tests catch a background create returning at once with `job == "resp_1"`,
`backend_state["response_id"]` and no GET made; a streamed or id-less unfinished reply still
failing; `timeout` bounding each request alone (a create at 0.4 s and three checks at 0.4 s each
under `timeout: 0.5` all succeed); `check` mapping `completed`, staying pending for `in_progress`,
`429` (`check_after == 7.0` for `Retry-After: 7`), `503` and a `ConnectError`, failing for `404`
and a `302`; `check(payload=...)` making no request. `request_body` sends four metadata keys, and
the limit counts four. They miss the hub (Task 3).

- [ ] **Step 1:** Replace the poll tests in `tests/test_backend_background.py` with:
  `test_a_background_create_is_pending_at_once`,
  `test_an_unfinished_reply_with_no_id_or_streamed_fails`, `test_timeout_bounds_each_request`,
  `test_check_maps_a_finished_response`, `test_check_stays_pending_while_unfinished`,
  `test_a_429_is_pending_with_its_retry_after`,
  `test_a_5xx_or_a_lost_connection_is_pending`, `test_a_missing_response_fails_the_turn`,
  `test_a_redirect_on_check_is_not_followed`, `test_a_payload_is_mapped_without_a_request`.
  Keep `test_retry_after_is_seconds_or_a_date_else_the_poll_interval`, renamed
  `..._else_none`. In `tests/test_backend_send.py`, `hotline_tenant` is sent, and a body with 13
  keys of its own fails the load.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 2 and 5, backend side. The cancel paths of BCK-16 in `_exchange` stay.
- [ ] **Step 4:** `pytest tests/test_backend_*.py` passes.
- [ ] **Step 5:** The spec marks, then every check in Global Constraints.

### Task 3: The hub writes a pending result and lets go

**Files:**
- Create: `kubed/hotline/hub/jobs.py` (Decided 11)
- Modify: `kubed/hotline/domain/records.py` (`TaskRecord.job`)
- Modify: `kubed/hotline/hub/records.py` (`backend_key`, `pending_at`, `finished` clears `job`,
  `index_job(backend, job, tenant, task_id)`, `job_task(backend, job) -> tuple[str, str] | None`;
  `TaskRecords` takes `Jobs`)
- Modify: `kubed/hotline/hub/hub.py` (`BACKGROUND`, `_store_pending`, `_store_result` extracted,
  the claim's guard; `Hub` takes `Jobs`)
- Modify: `kubed/hotline/hub/work.py` (`check_job`, `job_lapse`, `unjob`, in `WORK`, calling
  `Hub.check_job`, `Hub.job_lapsed` and `Hub.unjob`, which raise
  `NotImplementedError("BCK-33: kubed-io/hotline#147")`, `("BCK-34: …")` and `("BCK-16: …")` until
  Tasks 4 and 5), `kubed/hotline/hub/__init__.py`, `kubed/hotline/components.py` (`Jobs`)
- Modify: `AGENTS.md`: the key invariant ("Only `domain.tenant_key` formats a `t:` segment") adds
  "…except the store's `changed:` topic, and the `b:<backend>:` keys of a backend's events, built
  only by `records.backend_key`, which hold a tenant as a value (STA-1)"; and the tenant-parameter
  invariant ("Tenant is a required first parameter below the doors") adds "except a backend's event
  lookup (`TaskRecords.job_task`, `Hub.job_event`), which reads the tenant from the `b:` index or
  the signed body"
- Test: `tests/test_jobs.py` (new), `tests/test_records.py`
- Spec: DOM-8's `job`, STA-1's `check:`, `job:` and `resp:` rows, its `b:` sentences and TNT-4's,
  STA-11's sentences (BCK-32's mark waits for Task 5)

**Interfaces:**
- Consumes: Task 2's `TurnResult.job`.
- Produces: `TaskRecord.job`; `Jobs` and its keys; `TaskRecords.index_job`, `job_task`;
  `Hub._store_result(record, result, line, secrets, guard) -> TaskRecord`.

**Seams:** `Hub.run_turn` with the `scripted` fake returning `TurnResult(state=WORKING,
job="resp_1", backend_state={"response_id": "resp_1"})`, over `FakeDocket`. Its tests catch the
task stored `working` with `job`, no `runner_key` and `BACKGROUND`; `job:` armed at the send plus
`job_timeout` and `check:` 2 s out, both before the write; the index naming the task; a
redelivered turn after the write claiming nothing and sending nothing; a pending result landing
on a task a cancel ended telling the backend once. `TaskRecords` with `engine`: `index_job` and
`job_task` round-trip, and `backend_key` refuses an unsafe id. They miss the timers' runs.

- [ ] **Step 1:** In `tests/test_jobs.py`: `test_a_pending_result_leaves_the_task_working_and_free`,
  `test_both_timers_are_armed_before_the_write`, `test_the_index_names_the_pending_task`,
  `test_a_redelivered_turn_after_the_pending_write_sends_nothing`,
  `test_a_pending_result_on_a_cancelled_task_cancels_the_job`,
  `test_a_failed_arm_still_writes_the_result` (one WARNING naming the type). In
  `tests/test_records.py`: `test_the_response_index_round_trips` (`engine`).
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 2, 3, 7, 8 and 11. Run `pytest tests/test_hub_turns.py` to see the
  extraction keep every turn test green.
- [ ] **Step 4:** `pytest tests/test_jobs.py tests/test_records.py tests/test_hub_turns.py
  tests/test_tenants.py` passes.
- [ ] **Step 5:** The spec marks, then every check in Global Constraints.

### Task 4: Checking back

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`Hub.check_job`, filled), `kubed/hotline/hub/jobs.py`
  (`PAUSES`, `MAX_PAUSE = 60.0`)
- Test: `tests/test_jobs.py`
- Spec: BCK-33

**Interfaces:**
- Consumes: Task 3's `Jobs.recheck`, `_store_result`; Task 2's `Line.check`.
- Produces: `Hub.check_job(tenant, task_id, turn, attempt) -> None`.

**Seams:** `Hub.check_job` with the `scripted` fake's `check`. Its tests catch the pauses 2, 4, 8,
16, 32, 60, 60 by attempt; `check_after` 7 giving 7, 86400 giving 60 and 0 giving 2; a check
before the pending write re-armed with no backend call; a failed result telling the backend to
cancel once; an early check re-armed only three times; a finished result applied
through `_redacted` (a secret in its message comes out redacted), the cursor written first, the
`job:` timer dropped, `job` cleared; `input_required` arming its input timer; a check on an ended
task, at another turn or another `job`, doing nothing and arming nothing; a backend exception
logged by type and re-armed.

- [ ] **Step 1:** `test_checks_slow_down_to_a_minute`,
  `test_retry_after_is_honoured_between_two_seconds_and_a_minute`,
  `test_a_check_before_the_pending_write_waits_for_it`, `test_a_failed_check_cancels_the_job`,
  `test_a_finished_check_applies_the_result_once`, `test_a_finished_check_drops_the_job_limit`,
  `test_a_check_that_asks_arms_the_input_timer`, `test_a_check_of_an_ended_task_does_nothing`,
  `test_a_check_at_another_turn_does_nothing`, `test_a_failing_check_is_armed_again`.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 6, with Decided 9's `drop(..., limit=True)` on the winning write.
- [ ] **Step 4:** `pytest tests/test_jobs.py` passes, and `grep -rn "BCK-33: kubed-io/hotline#147"
  kubed` finds nothing.
- [ ] **Step 5:** BCK-33's mark, then every check in Global Constraints.

### Task 5: The job limit and the one cancel

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`JOB_LATE = "the agent did not finish within {seconds} s"`;
  `Hub.job_lapsed`, `Hub.unjob`, filled; `_cancel_backend` skips a `job` task; `_cancel` drops
  both timers for one; `_cancelled` skips `line.cancel` for one)
- Modify: `kubed/hotline/hub/records.py` (`_end_job` in `update`)
- Test: `tests/test_jobs.py`, `tests/test_hub_cancel.py`
- Spec: BCK-34, BCK-16's paragraph, BCK-32 (every bullet built now), STA-1's `unjob:` row and
  STA-13's sentence

**Interfaces:**
- Produces: `Hub.job_lapsed(tenant, task_id, turn) -> TaskRecord | None`, `Hub.unjob(tenant,
  task_id, turn) -> None`.

**Seams:** `Hub.job_lapsed`, `Hub.cancel` and `Hub.unjob` with the `scripted` fake and
`FakeDocket`. Their tests catch a pending task past its limit failed with `the agent did not
finish within 3600 s`, no pending inputs, `check:` dropped and `unjob:` added once; a task that
moved on left alone; `cancel_task` on a pending task cancelling both timers, adding `unjob:`, and
the backend's `cancel` called once in all (Review Focus 5); a result's ending write adding no
`unjob:`; a failing `unjob:` add logged and the end kept.

- [ ] **Step 1:** `test_a_cancelled_run_after_the_pending_write_posts_one_cancel` (the runner
  cancelled inside `_send_and_store` once `pending_at` is written),
  `test_a_job_past_its_limit_fails_and_is_cancelled`,
  `test_the_limit_leaves_a_finished_task_alone`,
  `test_cancelling_a_pending_task_cancels_the_job_once`,
  `test_a_result_posts_no_cancel`, `test_a_lost_unjob_keeps_the_end`.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 9 and 10. The hook is its own call in `update`, after `_drop_open` and
  `_next_in_queue`.
- [ ] **Step 4:** `pytest tests/test_jobs.py tests/test_hub_cancel.py` passes; `grep -rn
  "kubed-io/hotline#147" kubed` finds nothing.
- [ ] **Step 5:** The spec marks, then every check in Global Constraints.

### Task 6: No worker, a stop and a restart

**Files:**
- Test: `tests/test_jobs_e2e.py` (new), `tests/test_replicas.py`, `tests/test_hub_turns.py`
- Test fakes: `tests/served.py` (`fast_checks(monkeypatch)`: `PAUSES` at 0.2 s)
- Spec: STA-12's, STA-14's and STA-19's marks

**Interfaces:**
- Consumes: Tasks 2 to 5.

**Seams:** the served app (`serving`) with `OpenAIMock` on the real Docket, and two replicas on
Redis. Their tests catch 25 background jobs held unfinished with `tasks.concurrency` 20 while a
send to another agent completes in its wait (STA-19); a job finished by the checks alone; a
`stop()` leaving a pending task `working` with its `job`; a replica stopped mid-job and the other
replica's check completing it, with one `POST /responses` at the mock. They miss nothing the unit
tests hold.

- [ ] **Step 1:** In `tests/test_jobs_e2e.py`: `test_a_job_longer_than_one_request_completes_by_checks`
  (agent `timeout: 0.5`, the mock finishes after 2 s),
  `test_background_jobs_past_concurrency_never_delay_another_agent` (as #146's
  `test_queued_turns_past_concurrency_never_delay_another_agent`),
  `test_a_slow_agent_with_its_own_timeout_outlasts_its_neighbour` (n8n mock held 1 s; its agent
  `timeout: 3`, the other `0.5`). In `tests/test_hub_turns.py`:
  `test_stop_leaves_a_pending_task_alone`. In `tests/test_replicas.py`:
  `test_a_job_started_on_a_stopped_replica_is_finished_by_the_other`.
- [ ] **Step 2:** Run them; whatever fails is a bug in Tasks 2 to 5, fixed there in this turn.
- [ ] **Step 3:** The spec marks, then every check in Global Constraints.

### Task 7: The signed event route

**Files:**
- Create: `kubed/hotline/backends/webhooks.py` (`verify`, `key_of`, `TOLERANCE = 300`)
- Create: `kubed/hotline/http/events.py` (`register(mcp)`: the route, `EventBody` with a
  validating example, `responses` for 401, 404 and 503)
- Modify: `kubed/hotline/http/routes.py` (calls it), `kubed/hotline/domain/errors.py`
  (`EventsOff`, `BadSignature`), `kubed/hotline/domain/commands.py` (`Delivery`), `kubed/hotline/hub/records.py` (`first_delivery(backend,
  webhook_id) -> bool`, `forget_delivery`), `kubed/hotline/hub/hub.py` (`Hub.job_event`: the
  entry, the note; finding the task is Task 8's, which `job_event` leaves as "nothing" until then)
- Modify: `kubed/hotline/backends/openai_responses.py` (`event`: the four types, `data.id`, and
  `data` as a whole response when it has `status` and `output`)
- Test: `tests/test_job_events.py` (new), `tests/test_webhooks.py` (new), `tests/test_routes.py`
- Regenerate: `generated/`, `wiki/Endpoints.md`
- Spec: HTTP-7, HTTP-3, STA-1's `evt:` row (BCK-35's mark waits for Task 8). AUTH-2's sentence
  stays *(proposed)* with the rest of AUTH: #160 builds sign-in

**Interfaces:**
- Produces: `domain.Delivery`; `verify(secret: SecretStr, delivery: Delivery, now: float) ->
  None`; `Hub.job_event(backend: str, delivery: Delivery, *, now: float) -> None` (raises
  `EventsOff`, `BadSignature`, `StoreUnavailable`).

**Seams:** `verify`, with the Standard Webhooks libraries' own test vector (secret
`whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw`, id `msg_p5jXN8AQM9LWM0D4loKWxJek`, timestamp
`1614265330`, body `{"test": 2432232314}`, signature
`v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=`): accepted at that time and among other
entries, refused with one bit changed, 301 s off, or a header missing. The route through the
served app's HTTP client: `404` for an unknown backend and one without a secret, `401` for an
unsigned or stale event with a body that quotes nothing sent, `200` for a repeat, an unknown type
and a body that isn't an object, `503` when the store fails (and the note released).

- [ ] **Step 1:** `tests/test_webhooks.py`: `test_the_standard_vector_verifies`,
  `test_one_of_several_signatures_is_enough`, `test_a_changed_body_is_refused`,
  `test_a_stale_or_future_timestamp_is_refused`, `test_a_missing_header_is_refused`.
  `tests/test_job_events.py`: `test_a_backend_without_a_secret_has_no_event_route`,
  `test_an_unsigned_event_is_401_and_quotes_nothing`, `test_a_repeat_is_200_and_ignored`,
  `test_an_unknown_type_is_200_and_ignored`, `test_a_store_failure_is_503_and_the_event_can_come_again`.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 12, without the task lookup.
- [ ] **Step 4:** `python -m kubed.mcp.generate kubed.hotline.main:create_app --write`, `python
  scripts/generate_wiki.py`; `pytest tests/test_webhooks.py tests/test_job_events.py
  tests/test_routes.py` passes.
- [ ] **Step 5:** The spec marks, then every check in Global Constraints.

### Task 8: An event finds its task, and the first to land wins

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`Hub.job_event`: the index, then `hotline_tenant` and
  `hotline_task_id`; the match; `Jobs.check_now`, or the payload through `Line.check` and
  `_store_result`; `drop(check=True, limit=True)` on the winning write)
- Test: `tests/test_job_events.py`, `tests/test_jobs.py`
- Spec: BCK-35's mark (every bullet built now)

**Interfaces:**
- Consumes: Task 3's `job_task`, Task 4's `_store_result` guard, Task 7's route.

**Seams:** `Hub.job_event` with the `scripted` fake, and the route end to end. Their tests catch an
id-only event arming `check:` now; a whole-response event completing the task with no GET at the
mock; the metadata fallback finding a task whose index write failed; an event for another
backend's agent, an ended task, another `job` (Review Focus 3) or an unknown response changing
nothing; a check and an event racing (`racy`) storing the message once (Review Focus 2).

- [ ] **Step 1:** `test_an_id_only_event_checks_at_once`,
  `test_a_whole_response_event_completes_the_task_without_a_request`,
  `test_metadata_finds_a_task_the_index_missed`,
  `test_an_event_for_another_backend_changes_nothing`,
  `test_an_event_for_an_ended_task_changes_nothing`,
  `test_an_event_for_another_response_changes_nothing`,
  `test_a_check_and_an_event_together_apply_once` (`racy`).
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 4, 9 and 12's lookup.
- [ ] **Step 4:** `pytest tests/test_job_events.py tests/test_jobs.py` passes.
- [ ] **Step 5:** The spec marks, then every check in Global Constraints.

### Task 9: Path A waits on a pending task without holding its worker

**Files:**
- Modify: `kubed/hotline/mcp/tools.py` (`_deliver` and `_resume`: Decided 13)
- Test: `tests/test_mcp_tasks_e2e.py`
- Spec: MCP-12's mark

**Interfaces:**
- Consumes: `Hub.settle`, `Hub.withdraw`.

**Seams:** an MCP client that opts into tasks, on the served app. Its tests catch a background
job's MCP task returning `working` with MCP-13's still-working text once `wait_seconds` runs out,
then the task completing by a check for a later `a2a://tasks/<id>` read; `tasks/cancel` of that
MCP task cancelling the Hotline task and posting the backend cancel once.

- [ ] **Step 1:** `test_a_background_job_on_path_a_returns_working_and_completes_later`,
  `test_cancelling_a_path_a_background_wait_cancels_the_job`.
- [ ] **Step 2:** Run them and see them fail.
- [ ] **Step 3:** Decided 13.
- [ ] **Step 4:** `pytest tests/test_mcp_tasks_e2e.py tests/test_tools.py` passes.
- [ ] **Step 5:** MCP-12's mark, then every check in Global Constraints.

### Task 10: Both doors end to end, the docs and the changelog

**Files:**
- Test: `tests/test_jobs_e2e.py`
- Modify: `wiki/Fronting-Agents.md` (a section on background agents: `background: true`,
  `job_timeout`, `events_secret` and the URL to give OpenAI), `CHANGELOG.md` (`[Unreleased]`),
  `AGENTS.md` (Learned invariants: "A pending task is carried by
  its timers: only `_store_pending` writes `job`, a result clears it, an ender cancels only the
  other timers, and `_end_job` posts its one cancel")

**Seams:** the served app over A2A and MCP. Its tests catch an A2A `SendMessage` to a background
agent answered `working`, then `completed` on `GetTask` after an event; an MCP `send_message` the
same by checks; a job past its `job_timeout` failed with BCK-34's text and one cancel at the mock.

- [ ] **Step 1:** If #149 has merged into `issue-142`, merge `origin/issue-142` into this branch
  (`git merge --no-ff`, never a rebase), keep both sides' hooks in `TaskRecords.update` as separate
  calls and every STA-1 row of both, merge the wiki's `issue-142` commits into the wiki branch the
  same way, and settle the submodule pointer on the merged wiki commit.
- [ ] **Step 2:** `test_a2a_send_to_a_background_agent_completes_by_an_event`,
  `test_mcp_send_to_a_background_agent_completes_by_checks`,
  `test_a_job_past_its_limit_fails_and_the_agent_is_told`. Run them; fix in place.
- [ ] **Step 3:** The docs above. CHANGELOG lines: "A background agent's job can now run past one
  request's `timeout`, up to its own `job_timeout`, and survives a restart." and "`POST
  /backends/{name}/events` takes OpenAI's signed `response.*` webhooks when the backend has an
  `events_secret`."
- [ ] **Step 4:** `grep -n "(proposed)" wiki/superpowers/specs/*.md` shows none of this plan's rows
  but BCK-24 to BCK-30's own, AUTH's and the epic's; every check in Global Constraints.

## Self-review

- **Coverage.** BCK-1, BCK-3, BCK-14 and BCK-18: Task 2. CFG-15 and BCK-29: Task 1. DOM-8,
  STA-1's `resp:`, `check:`, `job:` and `b:` text, TNT-4, STA-11: Task 3. BCK-33: Task 4.
  BCK-32, BCK-34, BCK-16, STA-1's `unjob:`, STA-13: Task 5. STA-12, STA-14, STA-19: Task 6.
  HTTP-3, HTTP-7, STA-1's `evt:`: Task 7. BCK-35: Task 8. MCP-12: Task 9. AUTH-2's sentence stays
  *(proposed)* until #160. The done-when list of #147 is Tasks 6, 8 and 10's tests.
- **Names.** `TurnResult.job`, `TaskRecord.job`, `Jobs`, `check_key`/`job_key`/`unjob_key`,
  `backend_key`, `Hub.check_job`/`job_lapsed`/`unjob`/`job_event`, `work.check_job`/`job_lapse`/
  `unjob`, `Delivery`, `verify` are used with one spelling throughout.
- **Departures from the notes** are Decided 2, 3, 4 and 9, and the epic's "every end cancels both
  timers" is kept for every end but a run's own key.
