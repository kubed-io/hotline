# MCP tasks replace `decision` Implementation Plan (#100)

> **History.** Proposed; not built. Planned on 2026-12-10 on the branch `issue-100`, cut from
> `main` (Hotline 0.3.0 plus #99) with the homework at `b745aa2`
> (`docs/superpowers/research/2026-12-09-mcp-tasks-homework.md`). The wiki submodule is on its
> branch `issue-100`, cut from wiki master at `9b25f12`. Nothing is pushed.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://superpowers/subagent-driven-development/SKILL.md (recommended) or skill://superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `send_message` only sends. On path A, an approval keeps the MCP task open in
`input_required` and is answered with `tasks/update`. `tasks/cancel` cancels the A2A task,
including a parked task and mail. A client without MCP tasks answers and cancels with two shims,
`answer_task` and `cancel_task`. An `input_required` task fails after `hub.input_timeout`.

**Architecture:**
- **Parking.** Path A's `deliver` returns an `InputRequiredResult` when its record reaches
  `input_required`. Each pending input becomes a no-field form elicitation, keyed by Hotline's
  `input_id`. fastmcp-tasks parks the task.
- **Resuming.** On `tasks/update` the tool body runs again. The new leg finds its A2A task id in
  `ctx.request_state` and its answers in `ctx.input_responses`. It answers each one through the
  hub's existing answer path (`Hub.accept`, with a request id derived from the MCP task and the
  input) and runs the turn inline. It never accepts the original message again.
- **Cancelling a parked task.** The tool body isn't running, so `tasks/cancel` never reaches
  Hotline's code. A park index `t:<tenant>:mcp:<mcp task id>` and a small middleware
  (`TaskCancels`, on `tasks/cancel`) cancel the A2A task.
- **The timeout** is a Docket timer, `t:<tenant>:input:<task_id>:<turn>`. It is armed before the
  `input_required` result is written, as `expire:` is for mail.

**Tech Stack:** Python 3.11 floor; kubed-mcp 0.12 (`TasksComponent(execution_ttl=)`,
`kubed.mcp.protocol.types`: `InputRequiredResult`, `ElicitRequest`, `ElicitRequestFormParams`,
`ElicitResult`); FastMCP 4.2.8 and fastmcp-tasks 4.2.8 through `kubed.mcp` (SEP-2663); pytest.
Tests use `fastmcp_tasks.client.call_tool_task` and FastMCP `Client(elicitation_handler=)`.

**Spec:** issue #100's "Proposed solution" (settled with Dr K, 2026-12-09) and its homework,
`docs/superpowers/research/2026-12-09-mcp-tasks-homework.md`. The rows are in
`wiki/superpowers/specs/`:
- `mcp-surface.md`: MCP-3, -4, -6, -8, -9, -11, -12, -15, -17, -18, -20, -21, -26, and the new
  MCP-35;
- `state.md`: the keys table, STA-13, and the new STA-16;
- `config.md`: CFG-5 and CFG-6;
- `mail.md`: MAIL-3.

Task 1 writes them as *(proposed)*.

---

## Design

### Found (read 2026-12-10 in this worktree; FastMCP 4.2.8, fastmcp-tasks 4.2.8, kubed-mcp 0.12.0)

1. **Hotline's code never hears a `tasks/cancel` on a parked task.** A parked leg's Docket
   execution has already completed. `tasks_cancel` writes a cancel marker, clears the outstanding
   inputs and calls `docket.cancel` on that completed execution, which does nothing
   (`fastmcp_tasks/handlers.py:520-533`). No `CancelledError` reaches `deliver`, so neither
   `Hub.abandon` nor `run_turn`'s cleanup runs, and without new code the A2A task would stay
   `input_required`. A running leg is cancelled for real, as R1 and R2 showed.
2. **FastMCP middleware sees `tasks/cancel`.** The root dispatch runs the `"outer"` pass,
   `on_message` and `on_request`, for every request that has no component interior, extension
   methods included (`fastmcp/server/low_level.py:150-180`, `:240-275`). `context.method` is
   `"tasks/cancel"`, and `context.message` holds `taskId`.
3. **A leg knows its MCP task.** It has `ctx.task_id` (`fastmcp/server/context.py:247`),
   `ctx.input_responses` (`:391`, keyed by the tool's own keys) and `ctx.request_state` (`:412`, a
   string, `None` on the first leg).
4. **A re-entered leg restores the same request snapshot.** The snapshot is one key per MCP task,
   and it slides with polls (`fastmcp_tasks/context.py:137-155`, `handlers.py:172`). So
   `carried_task()` is the original carried `tsk_…` id on every leg, and `caller_of()` is the
   original caller. This is inferred from the code; Task 5 pins it.
   - **The consequence:** `message_id_for(carried_task())` is the *original* user message's id.
     An answer accepted under that id would make `_answer` find turn 1 and return it as a
     redelivery (`hub.py:590-592`). An answer needs its own request id.
5. **`tasks/update` re-enters only when every outstanding key is answered**
   (`handlers.py:440-447`). An answer whose action is `cancel` counts as answered. Unknown keys
   and keys already answered do nothing. `INPUT_TTL_SECONDS = 3600` is a constant
   (`input_store.py:50`).
6. **A bare re-run would not send twice anyway.** `accept` returns the existing record under the
   carried id (`hub.py:301-303`), and `run_turn`'s claim refuses a turn that is done. This is a
   second line of defence. The rule is still `request_state`.
7. **`TasksComponent(execution_ttl=900)` takes the value in code** (`kubed/mcp/tasks.py:362`).
   Hotline passes none (`components.py:201`). `mcp.config.hub` can be read inside `register`, as
   `tools._hub_settings` does.
8. **The listings already know a tasks client.** `LISTINGS[mode](names, tasks_client)`
   (`visibility.py:68-85`) gets `caller.tasks == "auto"` and the client's per-request tasks
   extension (`:273`). Nothing uses that flag yet.
9. **The test client can answer inputs.** `ToolTask.result()` answers `inputRequests` through
   `Client(elicitation_handler=…)` and sends `tasks/update` (`fastmcp_tasks/client.py:174-247`).
   `served.mcp()` is a tasks client; `served.mcp(mode="legacy")` is not. The handler's signature
   is `(message, response_type, params, context)`, and it returns an `ElicitResult`.
10. **`serving` takes only `OpenAIMock`**, which raises OpenAI `mcp_approval_request`s (agent
    `deployer`). `N8nMock` raises two n8n `approval_request`s (`call-1`, `call-2`) for the agent
    `assistant` and answers `POST …/approvals/run-1/<call>` with `{approved}`. It has no
    `release()`.
11. **What answers an approval today.** `via` and `via_of` exist only to name the tool in
    MCP-11's prompt (`views.py:89-95`, `library.py:349`, `tools.py:292-305`). The A2A door keeps
    its own decision data part (`a2a/service.py`) and `domain.SendRequest.decision`/`input_id`.
    Only the MCP tool's parameters go.
12. **The tests that call MCP with `decision`:** `test_tools.py`, `test_agent_tools.py`,
    `test_visibility.py`, `test_hints.py`, `test_library.py`, `test_e2e.py`, `test_replicas.py`,
    `test_tenant_isolation.py`, `test_tenants.py`, `test_caller_address.py`,
    `test_member_send.py`, `test_mesh_e2e.py`, `test_skeleton.py`. The hub and A2A tests use the
    domain's `decision` and stay as they are.
13. **The baseline** (memory engine, no Redis host): `1 failed, 2411 passed, 1418 skipped in
    135s`. The one failure is `test_packaging.py::test_the_wheel_ships_the_skill_without_a_warning`:
    `.venv/bin/python: No module named pip`. That is the worktree's venv, not Hotline. Install pip
    (`.venv/bin/python -m ensurepip`) before Task 1, and re-run on the shared Redis.

### Decided

1. **`send_message(to, message, context_id?, wait_seconds?)`.**
   - `decision`, `input_id` and `task_id` go. `task_id` has no use left: on MCP it only named the
     task being answered or cancelled (Question 5).
   - `message` becomes required, with `min_length=1`. This is BREAKING, and there is no
     back-compat. The agent tools lose the same three fields.
2. **The shims** are plain tools (no `TaskConfig`). Both return MCP-11's view and MCP-33's links:
   - `answer_task(task_id, input_id, response: ElicitResult)`. `accept` answers approve,
     `decline` answers reject, and `content` is ignored for an approval.
     - `cancel` answers nothing: the view comes back unchanged.
     - The answer is `Hub.send` with
       `SendRequest(to=<record.agent>, task_id, decision, input_id)` and `hub.default_wait`. So it
       is path B's answer, queued on Docket.
   - `cancel_task(task_id)` is `Hub.cancel` with `agent=None`.
   - Neither takes `to`: a task is the caller's, and its agent is on the record.
3. **Who sees the shims.** `directory` and `agents` list them unless the client is a tasks
   client (`tasks_client`). `off` lists nothing. Every tool stays callable by name (MCP-4).
4. **MCP-11's prompt** no longer depends on `via`. `TaskView.of(record)` loses the parameter,
   and `via_of` goes. In `input_required`:
   `Waiting for approval: call answer_task(task_id='<id>', input_id='<a>'|'<b>', response={'action': 'accept'|'decline'}).`
5. **The elicitation** for a pending input (`mcp/inputs.py`):
   `{"method": "elicitation/create", "params": {"mode": "form", "message": "<prompt>. Approve? (task <tsk_…>)", "requestedSchema": {"type": "object", "properties": {}}}}`.
   It is keyed by `input_id`. `request_state` is `json.dumps({"task_id": "<tsk_…>"})`.
6. **The answer's request id on path A** is
   `"tsk_" + sha256(f"{mcp_task_id}:{input_id}".encode()).hexdigest()[:32]`. It is deterministic,
   so a redelivered leg finds its own answer (`turn_of`), and it never collides with the carried
   id (Found 4).
7. **What a resumed leg does,** in this order:
   - It reads the task with `hub.get(tenant, caller, task_id)`.
   - For each of the record's pending inputs, in order, that has a response:
     - `accept` or `decline` → `hub.accept` with the answer's id, then `hub.run_turn` inline as
       `mcp:<carried id>`;
     - `cancel` → skipped.
   - It then returns the view (terminal), parks again (still `input_required`: inputs skipped or
     new), or waits on another runner's turn as the redelivery wait does.
   - A cancel before the answer's claim is abandoned with the answer's message id. One after the
     claim is `run_turn`'s own.
8. **The park index** `t:<tenant>:mcp:<mcp task id>` holds `{"task_id", "caller"}` and lives
   `hub.input_timeout + PARK_MARGIN` (300 s).
   - It is written by `Hub.park` before `InputRequiredResult` is returned.
   - `TaskCancels.on_request` runs only for `tasks/cancel`, and only after fastmcp-tasks' own
     handler succeeded. It calls `Hub.cancel_parked(tenant_of(), mcp_task_id)`, which cancels as
     the recorded caller. `TaskNotCancelable` and `TaskNotFound` are ignored, and any other
     failure is logged by type.
   - The index outlives the park on purpose: a cancel of a resumed leg's task is still a cancel
     (STA-13). It is never cleared.
9. **Mail on path A.** A cancelled wait calls `Hub.withdraw(tenant, caller, task_id)`, shielded.
   That is `Hub.cancel` unless the hub is stopping, with refusals and failures logged, never
   raised. The message stays in its box (MAIL-5). The wait stays bounded by `wait_seconds`
   (Question 8).
10. **The input timeout** (Question 2):
    - `hub.input_timeout`: an `int` in seconds, `gt=0`, `le=3000`, default `1800`; env
      `HUB_INPUT_TIMEOUT`, arg `--hub-input-timeout`. It is under `task_ttl` (a `HubSettings`
      validator).
    - `_send_and_store` arms `input:<task_id>:<turn>` before it applies an `input_required`
      result. Arming is best effort: one WARNING by type.
    - `Hub.input_lapsed(tenant, task_id, turn)` is a compare-and-set. A task still
      `input_required` at that `turn` is failed with `NO_INPUT_ANSWER = "no answer to its input
      in time; send again"` and `pending_inputs: []`, then `_cancel_backend` runs, best effort.
      Anything else is left as it is.
    - Hotline's `TasksComponent` passes
      `execution_ttl = max(900, hub.input_timeout + PARK_MARGIN)`.
11. **Headless approvals end `cancelled`** (Question 1). The skill and README tell a headless
    caller to send `Hotline-Tasks: off`, which is MCP-5's existing knob: path B, then
    `answer_task`.

### Not in scope

- A member raising `input-required` itself (#21). The shim's `content` and the form shape leave
  room for it.
- The Claude Code plugin (#19).
- The A2A door's decision data part: A2A keeps it.
- A redrive of n8n's own run when an input lapses (Question 2).
- Making MCP and Hotline task ids equal (Question 3).

## Global Constraints

- Python 3.11 floor; no 3.12+ syntax. FastMCP and MCP symbols come through `kubed.mcp`
  (`kubed.mcp.protocol.types`). Tests may import `fastmcp.Client` and `fastmcp_tasks.client`.
- A front door holds no rules: the shims, the parking and `TaskCancels` call `Hub`.
- Every key and Docket key is built in `hub/records.py` (`mcp_task_key`) or `hub/inputs.py`
  (`input_key`), with its tenant first, through `domain.tenant_key`.
- Every terminal write sets `pending_inputs: []` (`input_lapsed` included).
- Every address in a result or a refusal goes through `hints.written` or `refusals()` (GW-11).
- MCP-20's instructions stay under 800 characters for the longest caller behind a 16-character
  prefix.
- Exact texts: `NO_INPUT_ANSWER = "no answer to its input in time; send again"`, MCP-11's prompt
  (Decided 4), and the elicitation message (Decided 5).
- `hub.input_timeout`: default `1800`, `gt=0`, `le=3000`, `< task_ttl`; `PARK_MARGIN = 300`;
  `execution_ttl = max(900, input_timeout + 300)`.
- Tests take `engine` (memory and, in CI, Redis) and go through MCP over HTTP with
  `tests/served.py`'s `serving`, on both paths. Never flush Redis; print no secrets.
- Wiki commits come before their pointer commit. Every commit is signed (`-S`) and stages exact
  paths only.
- A change to the config regenerates `generated/` and the wiki pages in the same task.

## Review Focus

1. **A leg redelivered after its answer was accepted** must find its own answer and send nothing
   new. Expected: one POST per turn. Task 5 tests a repeated `tasks/update` and a resumed leg
   that finds the input already answered.
2. **A parked task answered another way** (`answer_task` called by name, or A2A): the later
   `tasks/update` leg finds the input no longer pending and returns or waits, never answering
   twice. Test in Task 5.
3. **`tasks/cancel` with another tenant's header**, or for an MCP task Hotline never parked:
   nothing in Hotline changes. Test in Task 6.
4. **An input timer that fires after the task moved on** (answered, cancelled, re-asked at a
   later turn) changes nothing. Test in Task 3.
5. **A `cancel` answer** (a dismissed dialog) re-parks the same input with nothing sent, and the
   task stays `input_required`. Test in Task 5.

---

### Task 1: The spec rows, *(proposed)*, on wiki `issue-100`

**Files:**
- Modify: `wiki/superpowers/specs/mcp-surface.md`, `state.md`, `config.md`, `mail.md`

- [ ] **Step 1: `mcp-surface.md`.** Rewrite each row to Decided's design and mark it
  *(proposed)*:
  - **MCP-3:** the tools are `send_message`, plus `answer_task` and `cancel_task` for a client
    without tasks.
  - **MCP-4:** add the shims column to the table. Shims are listed in `directory` and `agents`
    unless the client is a tasks client (`Hotline-Tasks: auto` and the extension declared on
    `tools/list`).
  - **MCP-6:** add the annotations:

    | Tool | readOnly | destructive | idempotent | openWorld |
    |---|---|---|---|---|
    | `answer_task` | false | false | false | true |
    | `cancel_task` | false | true | true | true |

  - **MCP-8:** the inputs are `to`, `message` (required, non-empty), `context_id` and
    `wait_seconds`. Drop the cancel paragraph.
  - **MCP-9:** drop the decision, `task_id` and pending-input rows.
  - **MCP-11:** Decided 4's prompt; drop `via`.
  - **MCP-12:** path A returns MCP-11's output when the task is terminal, and parks it when it is
    `input_required` (MCP-15).
  - **MCP-15:** park and resume (Decided 5 to 7), and the headless note (Decided 11). Claude Code
    `-p` and the Agent SDK cancel a task that asks without running `Elicitation` hooks, so they
    end `cancelled`. Name `Hotline-Tasks: off`.
  - **MCP-17:** `tasks/cancel` cancels the A2A task on path A, whether it is working, parked
    (through the park index) or waiting on mail.
  - **MCP-18:** cancel with `cancel_task` or `tasks/cancel`.
  - **MCP-20:** the Approvals and WORKING lines name `answer_task` and `cancel_task` (Task 7's
    copy).
  - **MCP-21:** the skill teaches answering and cancelling.
  - **MCP-26:** the agent tool's schema is MCP-8's without `to`.
  - **New MCP-35:** the shims (Decided 2 and 3).
- [ ] **Step 2: `state.md`.**
  - Add two rows to the keys table:
    - `t:<tenant>:mcp:<mcp_task_id>`: `{task_id, caller}` of a parked path A task;
      `hub.input_timeout + 300`.
    - Docket `t:<tenant>:input:<task_id>:<turn>`: an `input_required` task's timeout; until it
      runs.
  - **STA-13:** a parked task is cancelled through the index.
  - **New STA-16:** the input timeout (Decided 10).
- [ ] **Step 3: `config.md`.**
  - **CFG-6:** add `input_timeout | int, seconds, > 0, <= 3000, < task_ttl | 1800 |
    HUB_INPUT_TIMEOUT | --hub-input-timeout`.
  - **CFG-5:** `execution_ttl = max(900, hub.input_timeout + 300)`.
- [ ] **Step 4: `mail.md` MAIL-3.** A path A send whose MCP task is cancelled during its wait
  cancels the mail task. The message stays in the box.
- [ ] **Step 5: Commit, wiki first.**

```bash
git -C wiki add superpowers/specs/mcp-surface.md superpowers/specs/state.md \
  superpowers/specs/config.md superpowers/specs/mail.md
git -C wiki commit -S -m "docs: #100's rows, proposed: MCP tasks replace decision (#100)"
git add wiki
git commit -S -m "docs: #100's spec rows, proposed (#100)"
```

### Task 2: `hub.input_timeout` and the MCP task's TTL

**Files:**
- Modify: `kubed/hotline/config.py` (`HubSettings`), `kubed/hotline/components.py`
  (`TasksComponent.register`), `generated/*`, `examples/config.yaml` (only if it lists every hub
  key)
- Test: `tests/test_config.py`, `tests/test_mcp_tasks_e2e.py` (new)

**Interfaces:**
- Produces: `HubSettings.input_timeout: int`; `config.PARK_MARGIN = 300`;
  `config.execution_ttl(hub: HubSettings) -> float`.

- [ ] **Step 1: Write the failing tests.**

```python
# tests/test_config.py
def test_input_timeout_defaults_to_half_an_hour() -> None:
    assert HubSettings().input_timeout == 1800

@pytest.mark.parametrize("bad", [0, 3001])
def test_input_timeout_is_bounded(bad) -> None:
    with pytest.raises(ValidationError):
        HubSettings(input_timeout=bad)

def test_input_timeout_is_under_task_ttl() -> None:
    with pytest.raises(ValidationError, match="task_ttl must be greater than input_timeout"):
        HubSettings(task_ttl=600, input_timeout=600)

def test_execution_ttl_covers_a_parked_task() -> None:
    assert execution_ttl(HubSettings(input_timeout=1800)) == 2100
    assert execution_ttl(HubSettings(input_timeout=60)) == 900
```

```python
# tests/test_mcp_tasks_e2e.py: the module's header, as test_e2e.py's, with the app fixture
async def test_a_task_lives_past_its_input_timeout(engine) -> None:
    app = create_app(config(engine, input_timeout=1200))
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        task = await call_tool_task(client, "send_message", {"to": "assistant", "message": "hi"})
        ttl = task.create_result.task.ttl_ms  # the CreateTaskResult's ttlMs
        await task.result()
    assert ttl == 1_500_000
```

- [ ] **Step 2: Run them.** Run: `pytest tests/test_config.py -k input_timeout
  tests/test_mcp_tasks_e2e.py -v`. Expected: FAIL (no field, and `ttl == 900000`).
- [ ] **Step 3: Implement.**
  - The field: `Item(1800, gt=0, le=3000, doc="Seconds a task waits in input_required for an
    answer before it fails; under task_ttl.", env="HUB_INPUT_TIMEOUT",
    arg="--hub-input-timeout")`.
  - Extend `_max_wait_covers_default_wait` into a second validator on `HubSettings`, with the
    text `task_ttl must be greater than input_timeout`.
  - `execution_ttl` sits in `config.py`.
  - `TasksComponent.register` passes
    `execution_ttl=execution_ttl(cast(HubSettings, mcp.config.hub))`.
  - Run `python -m kubed.mcp.generate kubed.hotline.main:create_app --write` and
    `python scripts/generate_wiki.py`.
- [ ] **Step 4: Run them again.** Expected: PASS, and `--check` on both generators exits 0.
- [ ] **Step 5: Commit**

```bash
git -C wiki add Configuration.md && git -C wiki commit -S -m "docs: hub.input_timeout (#100)"
git add kubed/hotline/config.py kubed/hotline/components.py generated tests/test_config.py \
  tests/test_mcp_tasks_e2e.py wiki
git commit -S -m "feat: hub.input_timeout, and the MCP task outlives it (#100)"
```

### Task 3: An `input_required` task fails after `hub.input_timeout`

**Files:**
- Create: `kubed/hotline/hub/inputs.py` (`input_key`, `InputTimers`)
- Modify: `kubed/hotline/hub/hub.py` (`Hub.__init__`, `_send_and_store`, `input_lapsed`,
  `NO_INPUT_ANSWER`), `kubed/hotline/hub/work.py` (`input_lapse`, `WORK`),
  `kubed/hotline/components.py` (`HubComponent`: `InputTimers`), `kubed/hotline/hub/__init__.py`
- Test: `tests/test_mcp_tasks_e2e.py`

**Interfaces:**
- Produces:
  - `input_key(tenant: str, task_id: str, turn: int) -> str`, which is
    `tenant_key(tenant) + f"input:{task_id}:{turn}"`, in the same shape as `expire_key`;
  - `InputTimers(docket: Callable[[], Awaitable[Docket]])` with
    `.schedule(tenant, task_id, turn, when: datetime) -> None`, in the shape of `MailTimers`;
  - `Hub.input_lapsed(tenant: str, task_id: str, turn: int) -> TaskRecord | None`;
  - `work.input_lapse(tenant, task_id, turn, hub: Inject[Hub])`.

- [ ] **Step 1: Write the failing tests** (both paths; `deployer` asks for approval).

```python
async def test_an_unanswered_input_fails_on_path_b(engine) -> None:
    app = create_app(config(engine, input_timeout=1))
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as client:
        asked = (await client.call_tool("send_message", {"to": "deployer", "message": "deploy"})).structured_content
        record = await settles(app, asked["task_id"], TaskState.FAILED)
    assert asked["state"] == "input_required"
    assert (record.status_message, record.pending_inputs) == ("no answer to its input in time; send again", [])

async def test_a_lapse_after_the_answer_changes_nothing(engine) -> None:
    # Review Focus 4: answered (Task 4's shim) before the timer, the turn moved on.
    app = create_app(config(engine, input_timeout=1))
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as client:
        asked = ...  # as above
        done = await answer(client, asked, "accept")
        await asyncio.sleep(1.5)
        record = await stored(app, asked["task_id"])
    assert (done["state"], record.state) == ("completed", TaskState.COMPLETED)
```

  `settles(app, task_id, state)` is a helper in the new file: `until` the stored state, then
  return the record.
  - Until Task 4 lands, the second test answers with the old
    `send_message(..., decision="approve")`. Task 4's step 6 switches it to `answer`, which is
    `answer_task` with `ElicitResult(action=…)`.
  - Add a path A variant of the first test once Task 5 lands (Task 5, Step 1).
- [ ] **Step 2: Run.** Run: `pytest tests/test_mcp_tasks_e2e.py -k lapse -v`. Expected: the
  first test FAILs (the task stays `input_required`). The second passes before and after: it is
  the guard.
- [ ] **Step 3: Implement.**
  - **Arming:** in `_send_and_store`, after `status` is computed and before `apply`, when
    `result.state == TaskState.INPUT_REQUIRED`, call
    `await self._inputs.arm(record.tenant, task_id, number)`. `arm` wraps `schedule` with
    `now + input_timeout` and logs a failure as one WARNING naming its type.
  - **The lapse:** `input_lapsed` is a `Store.update` closure. It writes only when
    `old.state == INPUT_REQUIRED and old.turn == turn`, then calls `_cancel_backend` on the
    written record.
  - **Wiring:** register `InputTimers` as `MailTimers` is, and add `input_lapse` to `WORK`.
- [ ] **Step 4: Run.** Expected: PASS, and `pytest tests/test_hub_turns.py tests/test_work*.py`
  stays green.
- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/hub/inputs.py kubed/hotline/hub/hub.py kubed/hotline/hub/work.py \
  kubed/hotline/hub/__init__.py kubed/hotline/components.py tests/test_mcp_tasks_e2e.py
git commit -S -m "feat: an input_required task fails after hub.input_timeout (#100)"
```

### Task 4: `send_message` only sends; `answer_task` and `cancel_task`

**Files:**
- Modify: `kubed/hotline/mcp/tools.py`
  - `send_message`: drop `task_id`, `decision` and `input_id`; `message` is required.
  - Add the shims and their annotations; `TOOLS = (send_message, answer_task, cancel_task)`.
  - Rename the old helper `cancel_task` to nothing: delete it. Delete `via_of`, `Answer`,
    `CANCEL_*`, and the `via` parameters of `deliver` and `_answer`.
- Modify: `kubed/hotline/views.py` (`TaskView.of`: no `via`, Decided 4),
  `kubed/hotline/mcp/library.py:349`, `kubed/hotline/mcp/visibility.py` (listings)
- Test: `tests/test_mcp_tasks_e2e.py`, `tests/test_e2e.py`, and the sweep (Found 12)

**Interfaces:**
- Produces:
  - `answer_task(hub: Inject[Hub], task_id: str, input_id: str, response: ElicitResult) -> ToolResult`;
  - `cancel_task(hub: Inject[Hub], task_id: str) -> ToolResult`;
  - `TASK_SHIMS = ("answer_task", "cancel_task")` in `visibility.py`;
  - `TaskView.of(record: TaskRecord) -> TaskView`.

- [ ] **Step 1: Write the failing tests** (`tests/test_mcp_tasks_e2e.py`).

```python
async def answer(client, asked, action: str) -> dict:
    [pending] = asked["pending_inputs"]
    args = {"task_id": asked["task_id"], "input_id": pending["input_id"], "response": {"action": action}}
    return (await client.call_tool("answer_task", args)).structured_content

@pytest.mark.parametrize(("action", "approve"), [("accept", True), ("decline", False)])
async def test_answer_task_answers_an_approval(engine, action, approve) -> None:
    app = create_app(config(engine))
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        asked = (await client.call_tool("send_message", {"to": "deployer", "message": "deploy"})).structured_content
        done = await answer(client, asked, action)
        seen = posts(mock)
    assert asked["status_message"] == (
        f"Waiting for approval: call answer_task(task_id='{asked['task_id']}', "
        f"input_id='{asked['pending_inputs'][0]['input_id']}', "
        "response={'action': 'accept'|'decline'})."
    )
    assert done["task_id"] == asked["task_id"]
    [item] = [i for i in seen[1].json["input"] if i["type"] == "mcp_approval_response"]
    assert item["approve"] is approve

async def test_a_cancel_answer_changes_nothing(engine) -> None:
    ...  # answer(client, asked, "cancel") returns state input_required; one POST only

async def test_cancel_task_cancels(engine) -> None:
    ...  # worker (stuck) via legacy send with wait_seconds=0, then cancel_task: view cancelled,
       # "cancelled by the caller"; a second cancel_task is "Task 'tsk_…' is already cancelled."

async def test_send_message_takes_no_decision(engine) -> None:
    ...  # call_tool("send_message", {"to": "deployer", "message": "x", "decision": "approve"})
       # raises ToolError (additionalProperties: false); {"to": "assistant"} with no message too

@pytest.mark.parametrize(
    ("headers", "legacy", "shown"),
    [
        ({}, True, True),
        ({}, False, False),
        ({"Hotline-Tasks": "off"}, False, True),
        ({"Hotline-Tools": "agents", "Hotline-Agents": "assistant"}, True, True),
        ({"Hotline-Tools": "off"}, True, False),
    ],
)
async def test_the_shims_are_listed_to_a_client_without_tasks(engine, headers, legacy, shown) -> None:
    ...  # names = {t.name for t in await client.list_tools()}
       # assert ({"answer_task", "cancel_task"} <= names) is shown
       # and in every case call_tool("cancel_task", {"task_id": "tsk_x"}) is
       # "Task 'tsk_x' not found." (callable by name)
```

- [ ] **Step 2: Run.** Run: `pytest tests/test_mcp_tasks_e2e.py -k "answer or cancel or decision or shims" -v`.
  Expected: FAIL (unknown tool `answer_task`; `decision` still accepted).
- [ ] **Step 3: Implement.**
  - **`answer_task`:** read the record with `hub.get(caller.tenant, caller.agent, task_id)`.
    Map the action with `{"accept": "approve", "decline": "reject"}`. A `cancel` returns
    `TaskView.of(record)` with no write. Otherwise call `hub.send(..., SendRequest(to=record.agent,
    task_id=task_id, decision=…, input_id=input_id), wait=None, scope=caller.agents,
    bound=caller.bound)`. The result is `_answer(record)` and `hints.result(...)`, all inside
    `refusals()`.
  - **`cancel_task`:** `hub.cancel(caller.tenant, caller.agent, task_id)`, then
    `hints.result(view, links)`.
  - **The shims' parameter descriptions** name no address (MCP-20). The tools' own descriptions:
    - `answer_task`: "Answer a task waiting in input_required: response is {action: accept |
      decline}."
    - `cancel_task`: "Cancel one of your tasks."
  - **The callers** are read with `caller_of()`, as in `send_message`.
  - **Listing:**
    - `_directory` drops `TASK_SHIMS` when `tasks_client`.
    - The `agents` branch appends the registered shims unless `tasks_client`.
    - `REGISTERED` follows `TOOLS`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Sweep.** Rewrite every MCP call in Found 12's files:
  - an approval becomes `answer_task`;
  - `decision="cancel"` becomes `cancel_task`;
  - a test of the removed refusals (`CANCEL_*`, `decision requires task_id`, pending input
    choice over MCP) is deleted. The hub tests keep those rules for A2A.

  Rewrite `test_an_approval_round_trip_over_mcp` with `answer_task`. Run `pytest -q`. Expected:
  all green.
- [ ] **Step 6:** Switch Task 3's second test to `answer`, then run
  `python scripts/generate_wiki.py` (the Tools page).
- [ ] **Step 7: Commit**

```bash
git -C wiki add Tools.md && git -C wiki commit -S -m "docs: the Tools page: answer_task, cancel_task (#100)"
git add kubed/hotline/mcp/tools.py kubed/hotline/views.py kubed/hotline/mcp/library.py \
  kubed/hotline/mcp/visibility.py tests/<each swept file> tests/test_mcp_tasks_e2e.py wiki
git commit -S -m "feat!: send_message only sends; answer_task and cancel_task (#100)"
```

### Task 5: Path A parks at an input and resumes on `tasks/update`

**Files:**
- Create: `kubed/hotline/mcp/inputs.py`
- Modify:
  - `kubed/hotline/mcp/tools.py` (`deliver` returns `TaskView | InputRequiredResult`;
    `send_message` returns an `InputRequiredResult` unchanged);
  - `kubed/hotline/hub/hub.py` (`Hub.park`);
  - `kubed/hotline/hub/records.py` (`mcp_task_key`, `TaskRecords.park`, `TaskRecords.parked`);
  - `tests/served.py` (`n8n_config`; `serving` takes `OpenAIMock | N8nMock`);
  - `tests/mock_backends.py` (`N8nMock.release`, a no-op).
- Test: `tests/test_mcp_tasks_e2e.py`

**Interfaces:**
- Consumes: Task 3's timer (it is armed as on path B), and Task 4's `TaskView.of(record)`.
- Produces (`mcp/inputs.py`):
  - `ask(record: TaskRecord) -> InputRequiredResult` (Decided 5);
  - `resumed(ctx: Context) -> str | None`: the task id in `request_state`, or `None` when it is
    absent or holds no `task_id` string;
  - `decisions(ctx: Context, record: TaskRecord) -> list[tuple[str, Decision | None]]`: the
    pending inputs with a response, in record order; `None` for `cancel`;
  - `answer_id(mcp_task_id: str, input_id: str) -> str` (Decided 6).
- Produces (`hub/records.py` and `Hub`):
  - `mcp_task_key(tenant: str, mcp_task_id: str) -> str`;
  - `TaskRecords.park(tenant, mcp_task_id, task_id, caller) -> None`;
  - `TaskRecords.parked(tenant, mcp_task_id) -> tuple[str, str] | None`;
  - `Hub.park(tenant: str, mcp_task_id: str, record: TaskRecord) -> None`.

- [ ] **Step 1: Write the failing tests.** Each uses `served.mcp(elicitation_handler=handler)`,
  where `handler` records `params.message` and returns `ElicitResult(action=…)` from a list.

```python
async def test_path_a_parks_and_resumes_on_accept(engine, queued) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with serving(app, mock) as served, served.mcp(elicitation_handler=handler(["accept"])) as client:
        task = await call_tool_task(client, "send_message", {"to": "deployer", "message": "deploy"})
        status = await until_status(task, "input_required")   # polls task.status()
        out = (await task.result()).structured_content
        record = await stored(app, out["task_id"])
        seen = posts(mock)
    [request] = status.input_requests.values()
    assert request["params"]["requestedSchema"] == {"type": "object", "properties": {}}
    assert request["params"]["message"].endswith(f". Approve? (task {out['task_id']})")
    assert (out["state"], out["message"]) == ("completed", "deployed")
    assert len(seen) == 2, "the deploy once, the answer once"
    assert queued == [], "path A answers inline"
    assert record.caller == "default/anonymous"
    assert [m.role for m in record.messages].count("user") == 2

async def test_path_a_decline_rejects(engine) -> None: ...      # approve is False in the second POST
async def test_path_a_cancel_answer_asks_again(engine) -> None: ...
    # handler(["cancel", "accept"]): two elicitations, same message; one approval POST; completed
async def test_n8n_approvals_resume_one_at_a_time(engine) -> None: ...
    # n8n_config, N8nMock, "send an email": two inputRequests in one park; handler accepts both;
    # mock saw POST approvals/run-1/call-1 and call-2, each {"approved": true}; completed "call-2 approved"
async def test_a_second_update_sends_nothing(engine) -> None: ...
    # Review Focus 1: after completion, a raw tasks/update with the old key is a no-op; posts unchanged
async def test_an_answer_by_shim_wins_over_the_park(engine) -> None: ...
    # Review Focus 2: park; answer_task(accept) by name on the same tasks client; then the handler
    # accepts too; one approval POST; result completed
async def test_an_unanswered_input_fails_on_path_a(engine) -> None: ...
    # input_timeout=1; park; wait for the stored record failed; then the handler answers:
    # the result is the failed view with NO_INPUT_ANSWER
```

- [ ] **Step 2: Run.** Run: `pytest tests/test_mcp_tasks_e2e.py -k "path_a or n8n or update or shim_wins" -v`.
  Expected: FAIL. Today path A returns the `input_required` view: `task.result()` is `completed`
  with `state: input_required`, and `until_status` times out.
- [ ] **Step 3: Implement `mcp/inputs.py`, and `park`/`parked`** (TTL
  `input_timeout + PARK_MARGIN`, `is_key_safe` on the MCP id).
- [ ] **Step 4: Implement the leg in `deliver`'s path A branch.**
  - If `resumed(ctx)` gives a task id, run Decided 7.
  - Otherwise run today's accept-and-run.
  - Either way, a record left `input_required` with pending inputs goes to
    `await hub.park(caller.tenant, ctx.task_id, record)` and returns `ask(record)`, outside the
    heartbeat.
  - The cancel handler abandons with the message id of the request that was in flight (the
    carried one or the answer's).
- [ ] **Step 5: Run.** Expected: PASS. Also run `pytest tests/test_e2e.py tests/test_replicas.py -q`.
- [ ] **Step 6: Commit**

```bash
git add kubed/hotline/mcp/inputs.py kubed/hotline/mcp/tools.py kubed/hotline/hub/hub.py \
  kubed/hotline/hub/records.py tests/served.py tests/mock_backends.py tests/test_mcp_tasks_e2e.py
git commit -S -m "feat: path A parks at an approval and resumes on tasks/update (#100)"
```

### Task 6: `tasks/cancel` cancels a parked task and mail

**Files:**
- Create: `kubed/hotline/mcp/cancels.py` (`TaskCancels(Middleware)`)
- Modify:
  - `kubed/hotline/hub/hub.py` (`Hub.cancel_parked`, `Hub.withdraw`);
  - `kubed/hotline/mcp/tools.py` (the mail branch of `deliver`);
  - `kubed/hotline/components.py` (`McpComponent` adds `TaskCancels(lambda: mcp.resolve(Hub))`
    after `HotlineVisibility`).
- Test: `tests/test_mcp_tasks_e2e.py`; `tests/test_replicas.py` (Redis only)

**Interfaces:**
- Produces:
  - `Hub.cancel_parked(tenant: str, mcp_task_id: str) -> TaskRecord | None`;
  - `Hub.withdraw(tenant: str, caller: str, task_id: str) -> None`;
  - `TaskCancels.on_request(context, call_next)`.

- [ ] **Step 1: Write the failing tests.**

```python
async def test_tasks_cancel_cancels_a_parked_task(engine) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with serving(app, mock) as served, served.mcp(elicitation_handler=handler([])) as client:
        task = await call_tool_task(client, "send_message", {"to": "deployer", "message": "deploy"})
        await until_status(task, "input_required")
        [record] = ...  # only_task(app, "deployer")
        await task.cancel()
        ended = await settles(app, record.task_id, TaskState.CANCELLED)
        seen = posts(mock)
    assert (ended.status_message, ended.pending_inputs) == ("cancelled by the caller", [])
    assert len(seen) == 1

async def test_tasks_cancel_of_another_tenant_changes_nothing(engine) -> None: ...
    # Review Focus 3: park under Hotline-Tenant: work; a second tasks client with
    # Hotline-Tenant: default sends tasks/cancel for that MCP task id; the record stays
    # input_required (fastmcp's own cancel may still answer)

async def test_tasks_cancel_cancels_mail_on_path_a(engine) -> None: ...
    # a member joins (member_seams); a tasks client sends to it with wait_seconds=30; cancel
    # while waiting: the mail task ends cancelled "cancelled by the caller"; the message is
    # still in the box (a2a://inbox read as the member)
```

  In `test_replicas.py`, add a test where replica 1 parks and replica 2 takes the `tasks/cancel`:
  cancelled.
- [ ] **Step 2: Run.** Expected: FAIL (parked: the record stays `input_required`, Found 1;
  mail: the record stays `submitted`).
- [ ] **Step 3: Implement.**
  - **`TaskCancels.on_request`:** when `context.method != "tasks/cancel"`, return
    `await call_next(context)`. Otherwise:
    - run `result = await call_next(context)` first;
    - read the id from `context.message` (`taskId`, a str), then call
      `hub.cancel_parked(tenant_of(), id)`;
    - catch and log every exception by type, so the cancel's own answer stands;
    - return `result`.
  - **The mail branch:** wrap `hub.settle` in `except get_cancelled_exc_class()`, then
    `CancelScope(shield=True)`, `hub.withdraw(...)`, and `raise`.
- [ ] **Step 4: Run.** Expected: PASS, and the full suite is green.
- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/mcp/cancels.py kubed/hotline/hub/hub.py kubed/hotline/mcp/tools.py \
  kubed/hotline/components.py tests/test_mcp_tasks_e2e.py tests/test_replicas.py
git commit -S -m "feat: tasks/cancel cancels a parked task, and mail on path A (#100)"
```

### Task 7: Instructions, skill, README, AGENTS.md, CHANGELOG; the rows are built

**Files:**
- Modify: `kubed/hotline/mcp/instructions.py`, `kubed/hotline/plugin/skills/hotline/SKILL.md`,
  `README.md`, `AGENTS.md`, `CHANGELOG.md`, the wiki specs (drop *(proposed)*), the generated
  wiki pages
- Test: `tests/test_visibility.py` or wherever the 800-character test lives (it holds the bound)

- [ ] **Step 1: Instructions.**
  - The `directory` Approvals line: `- Approvals: answer a task in input_required with
    answer_task(task_id, input_id, response={action: accept|decline}).\n`
  - The `agents` Approvals line: the same.
  - WORKING: `- A task still working: read a2a://tasks/<task_id>?wait=30, never resend;
    cancel_task(task_id) cancels it.\n`
  - Run the 800-character test. Expected: PASS. If it fails, trim CONTEXT before anything else.
- [ ] **Step 2: Skill.** Rewrite "Answer an approval":
  - a tasks client is asked by its client, and answering resumes the task;
  - otherwise call `answer_task`;
  - headless Claude Code (`-p`, the SDK) cancels a task that asks, so send `Hotline-Tasks: off`
    and answer with `answer_task`;
  - cancel with `cancel_task`, or the client's own task cancel (`TaskStop`).

  Rewrite the bullet that names `decision="cancel"`.
- [ ] **Step 3: README.** Rewrite `send_message`'s row ("Message an agent; get its answer, or a
  handle to a long turn"), and add rows for `answer_task` and `cancel_task`.
- [ ] **Step 4: AGENTS.md.**
  - Replace the invariant on line 150 with: "Path A's `accept`, an answer's `accept` and
    `run_turn` are abandoned on cancellation through `Hub.abandon`, shielded, in `deliver`, each
    with its own message id."
  - Add:
    - **Path A parks.** An `input_required` record returns `inputs.ask(record)` after `Hub.park`.
      A leg with `request_state` resumes: it answers under `answer_id(ctx.task_id, input_id)`,
      never under the carried id, and never accepts the original message again.
    - **A parked task hears `tasks/cancel` only through `TaskCancels` and the park index.** The
      tool body is not running.
    - **`input:` timers are armed before the `input_required` write** and act only at their own
      turn.
  - Extend line 167's builder list with `input_key` and `mcp_task_key`.
- [ ] **Step 5: CHANGELOG `[Unreleased]`.**

```markdown
### Added
- A client without MCP tasks answers an approval with `answer_task` and cancels a task with `cancel_task`.
- A task waiting on an answer fails after `hub.input_timeout` (default 30 minutes).

### Changed
- BREAKING: `send_message` only sends; it takes no `decision`, `input_id` or `task_id`.
- Run as an MCP task, `send_message` stays open through an approval: the client asks, and `tasks/update` resumes it; `tasks/cancel` cancels the task, mail included.
```

- [ ] **Step 6: The rows are built.** Drop *(proposed)* from Task 1's rows, then run
  `python scripts/generate_wiki.py`, `ruff check .`, `ruff format --check .`, `pytest`, and both
  `--check`s. Expected: all green.
- [ ] **Step 7: Commit**

```bash
git -C wiki add superpowers/specs Tools.md Resources.md Configuration.md
git -C wiki commit -S -m "docs: #100's rows are built (#100)"
git add kubed/hotline/mcp/instructions.py kubed/hotline/plugin/skills/hotline/SKILL.md \
  README.md AGENTS.md CHANGELOG.md tests/<the instructions test> wiki
git commit -S -m "docs: MCP tasks replace decision: instructions, skill, changelog (#100)"
```

---

## Batches

One implementer at a time, one commit per task:
- **Batch A, the spec and the hub:** Tasks 1 to 3.
- **Batch B, the tool surface:** Task 4. The sweep is large, so it is alone.
- **Batch C, path A:** Tasks 5 and 6.
- **Batch D, the docs:** Task 7.

Then a final whole-branch review.

## Self-review

- **#100's asks:**
  1. `decision`/`input_id` leave (Task 4).
  2. Path A parks and resumes from `request_state` (Task 5).
  3. `tasks/cancel` for real: parked (Task 6, Found 1), mail (Task 6), and a running turn
     (unchanged, already proven by R1 and R2).
  4. The shims, per caller (Task 4).
  5. The timeout under the TTLs (Tasks 2 and 3).
  6. The docs (Tasks 1 and 7).
- **The homework's traps:** the re-run is Found 4 to 6 and Decided 6 and 7; the TTLs are Decided
  10; headless is Decided 11 and Question 1.
- **Types:**
  - `answer_id`, `ask`, `resumed` and `decisions` (Task 5) are used only in `deliver`.
  - `Hub.park`, `TaskRecords.park` and `parked` (Task 5) are consumed by `Hub.cancel_parked`
    (Task 6).
  - `input_key`, `InputTimers` and `Hub.input_lapsed` (Task 3); `execution_ttl` and
    `PARK_MARGIN` (Task 2) are reused by `TaskRecords.park`'s TTL.
- **Review Focus:** 1, 2 and 5 are in Task 5; 3 is in Task 6; 4 is in Task 3.
- **Baseline:** Found 13. The implementer re-runs it on the shared Redis before Task 1.

## Questions for the controller

1. **Headless approvals end with the A2A task cancelled.** Claude Code under `-p` or the SDK
   sends `tasks/cancel` as soon as a task asks, and #100 makes that a real cancel.
   - **Recommendation:** accept it, and point headless callers at `Hotline-Tasks: off` (MCP-5's
     existing knob). They then get path B's view at `input_required` and answer with
     `answer_task`. The skill, README and MCP-15 say so.
   - **The alternative:** a `tasks/cancel` that finds the task parked leaves the A2A task
     `input_required`. Then `TaskStop` at an approval would not cancel at all, the task would wait
     out `hub.input_timeout`, and Hotline would need a second cancel path for "really cancel".
     Nothing at `tools/call` tells a headless client from an interactive one.
2. **The timeout.**
   - **Recommendation:** `hub.input_timeout` defaults to 1800 s, is `<= 3000` (ten minutes of
     slack under fastmcp-tasks' fixed 3600 s input TTL) and is `< task_ttl`. The MCP task's
     `execution_ttl = max(900, input_timeout + 300)`, so a parked task outlives its timeout.
   - **The end state:** `failed`, with "no answer to its input in time; send again". It matches
     MAIL-5's failed "no answer from X", and `pending_inputs` is emptied.
   - The backend gets only `_cancel_backend`, best effort, which does nothing for n8n. n8n's run
     keeps its approval open until n8n drops it. The alternative POSTs `{approved: false}` on
     lapse: that is a turn, and a decision nobody made. Not recommended.
   - A parked MCP task whose A2A task lapsed stays `input_required` in fastmcp-tasks until its
     client answers (the leg then returns the failed view) or its TTL ends. Hotline can't end a
     parked MCP task from outside.
3. **The id mismatch.**
   - **Recommendation:** no change.
     - `TaskStop` uses the MCP id, and `TaskCancels` maps it through the park index.
     - The result, its links and `a2a://tasks/{id}` all use `tsk_…`.
     - The elicitation's message names `tsk_…` (Decided 5), so a person or a model can tie the
       two.
   - The extension mints the MCP id, so they can't be made equal. kagent encodes its reference
     into its own id, which Hotline can't do.
4. **quick-mcp issues.**
   - **Recommendation:** file none.
   - `execution_ttl` needs no config key: Hotline derives it from `hub.input_timeout` in code
     (Task 2).
   - `INPUT_TTL_SECONDS` is fastmcp-tasks', not kubed-mcp's. Hotline's `le=3000` fits under it,
     and Hotline is its only caller here, so it fails the two-callers rule.
   - A `TasksComponent(on_cancel=)` hook would replace `TaskCancels` (Question 7), but Hotline is
     its only caller too.
5. **`task_id` leaves `send_message` too.** With `decision` gone, it only produced refusals
   (`DecisionRequired`, `NO_INPUT`).
   - **Recommendation:** remove it, and make `message` required and non-empty, so `send_message`
     only sends.
   - #21 (a member asking) would be answered through `answer_task`'s `content`.
6. **A reject's reason is lost.** `ElicitResult` has no reason, and the form has no fields.
   - **Recommendation:** drop it. n8n's `reason` and OpenAI's are both optional.
   - **The alternative:** an optional `reason` string property in `requestedSchema`, read only on
     `decline`. That makes the dialog a form and departs from the homework's no-field shape.
7. **Hearing `tasks/cancel` on a parked task** (Found 1) takes Hotline's own middleware and a park
   index.
   - **Recommendation:** `TaskCancels`. It observes a protocol request after fastmcp-tasks
     handled it, which is Hotline's own business, like `HotlineVisibility`'s, not a stand-in for
     kubed-mcp.
   - **The alternative:** ask quick-mcp for a cancel hook, which has one caller.
8. **Mail on path A after the wait.** The MCP task completes with the still-working view after
   `wait_seconds`, so a later `TaskStop` does nothing, and a tasks client isn't listed
   `cancel_task`.
   - **Recommendation:** accept it. The mail task ends with the answer, with MAIL-5's supersede
     (send again) or with its expiry, and `cancel_task` stays callable by name.
   - **The alternative:** hold the worker until the answer. That means up to
     `members.answer_timeout` (3600 s), past `execution_ttl`.
9. **`pending_inputs` carrying the elicitation** (homework 7's last bullet).
   - **Recommendation:** no new field. The elicitation's message is the input's `prompt` plus the
     task, and its schema is empty for every approval. The view's `status_message` names the
     answer.
   - Revisit with #21, when a question has fields.
10. **The shim's answer shape** (homework 7, the unticked box).
    - **Recommendation:** `response` is `mcp_types.ElicitResult`, byte for byte a
      `tasks/update` value (its schema shows `_meta`, which is harmless).
    - `cancel` is a no-op that returns the view.
    - `accept` and `decline` approve and reject.

## Controller rulings

*(to be filled in)*
