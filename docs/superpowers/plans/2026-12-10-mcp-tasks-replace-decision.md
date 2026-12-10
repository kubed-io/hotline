# MCP tasks replace `decision` Implementation Plan (#100)

> **History.** Proposed; not built. Planned on 2026-12-10 on the branch `issue-100`, cut from
> `main` (Hotline 0.3.0 plus #99) with the homework at `b745aa2`
> (`docs/superpowers/research/2026-12-09-mcp-tasks-homework.md`). The first version (`86330b8`)
> planned an `answer_task` shim. This revision follows #100's "Proposed solution" as Dr K
> rewrote it on 2026-12-10: `send_message` answers the A2A way, with `inputs`, and there is no
> `answer_task`. The wiki submodule is on its branch `issue-100`, cut from wiki master at
> `9b25f12`. Nothing is pushed.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://superpowers/subagent-driven-development/SKILL.md (recommended) or skill://superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- A reply on a task is its answer. `send_message(to, message?, context_id?, task_id?, inputs?,
  wait_seconds?)` answers an `input_required` task, and `inputs` (`{"<input_id>": value}`) answers
  several inputs at once. Every pending input carries its schema.
- On path A, the same inputs are one form elicitation that keeps the MCP task open, answered
  with `tasks/update`.
- `tasks/cancel` cancels for real, including a parked task and mail. `cancel_task` serves the
  clients without MCP tasks.
- An `input_required` task fails after `hub.input_timeout`.

**Architecture:**
- **One answer model.** The domain's `SendRequest.inputs` replaces `decision`/`input_id` on both
  doors: MCP's `inputs` argument and A2A's `{inputs}` data part.
- **The hub's answer rule.** Given `inputs`, it answers those inputs. With none, a reply accepts
  every pending input, and `message` is the reason or the free-text answer. It writes one user
  message per answer, and the turn calls `Backend.answer(…, answers, reason)` once.
- **Parking.** Path A's `deliver` returns an `InputRequiredResult` holding one form elicitation:
  its properties are the pending inputs' schemas, keyed by `input_id`. A `tasks/update` re-runs
  the body, and the body resumes from `ctx.request_state` and `ctx.input_responses`.
- **Cancelling a parked task.** The body isn't running, so a park index and the `TaskCancels`
  middleware carry `tasks/cancel` to the hub.
- **The timeout** is a Docket timer armed before the `input_required` write.
- **`cancel_task`** is listed by the rule kubed-mcp and selenium-flow already use: a tool that
  stands in for a client capability is listed only to a client without that capability, and
  stays callable by name (Found 14).

**Tech Stack:** Python 3.11 floor; kubed-mcp 0.12 (`TasksComponent(execution_ttl=)`,
`kubed.mcp.protocol.types`: `InputRequiredResult`, `ElicitRequest`, `ElicitRequestFormParams`,
`ElicitResult`); FastMCP 4.2.8 and fastmcp-tasks 4.2.8 through `kubed.mcp` (SEP-2663); pytest.
Tests use `fastmcp_tasks.client.call_tool_task`, FastMCP `Client(elicitation_handler=)` and
`tests/a2a_sdk.py`.

**Spec:** #100's "Proposed solution" (settled with Dr K, 2026-12-10) and the homework. The rows
are in `wiki/superpowers/specs/`:
- `mcp-surface.md`: MCP-3, -4, -6, -8, -9, -11, -12, -15, -17, -18, -20, -21, -26, and the new
  MCP-35 for `inputs` and the input schema;
- `domain.md`: DOM-7;
- `backends.md`: BCK-1, BCK-7, BCK-8, BCK-10 to BCK-12;
- `a2a.md`: A2A-9;
- `state.md`: the keys table, STA-13, and the new STA-16;
- `config.md`: CFG-5 and CFG-6;
- `mail.md`: MAIL-3.

Task 1 writes them as *(proposed)*.

---

## Design

### Found (read 2026-12-10 in this worktree; FastMCP 4.2.8, fastmcp-tasks 4.2.8, kubed-mcp 0.12.0)

1. **Hotline's code never hears a `tasks/cancel` on a parked task.** A parked leg's Docket
   execution has already completed. `tasks_cancel` writes its marker, clears the outstanding
   inputs and calls `docket.cancel` on that completed execution, which does nothing
   (`fastmcp_tasks/handlers.py:520-533`). No `CancelledError` reaches `deliver`. A running leg is
   cancelled for real (R1, R2).
2. **FastMCP middleware sees `tasks/cancel`.** The root dispatch runs the `"outer"` pass
   (`on_message`, `on_request`) for every request without a component interior, extension
   methods included (`fastmcp/server/low_level.py:150-180`, `:240-275`). `context.method` is
   `"tasks/cancel"`, and `context.message` holds `taskId`.
3. **A leg knows its MCP task.** It has `ctx.task_id` (`fastmcp/server/context.py:247`),
   `ctx.input_responses` (`:391`, keyed by the tool's own keys) and `ctx.request_state` (`:412`,
   `None` on the first leg).
4. **A re-entered leg restores the same snapshot.** There is one snapshot key per MCP task, and
   it slides with polls (`fastmcp_tasks/context.py:137-155`, `handlers.py:172`). So
   `carried_task()` and `caller_of()` are the original ones. This is inferred from the code;
   Task 6 pins it.
   - **The consequence:** `message_id_for(carried_task())` is the original user message's id. An
     answer accepted under it would be read as a redelivery of turn 1 (`hub.py:590-592`), so an
     answer needs its own request id.
5. **`tasks/update` re-enters only when every outstanding key is answered**
   (`handlers.py:440-447`). With one elicitation per park, that is one answer per leg. An
   unknown or already-answered key is a no-op. `INPUT_TTL_SECONDS = 3600` is a constant
   (`input_store.py:50`).
6. **A bare re-run would not send twice.** `accept` returns the existing record under the
   carried id (`hub.py:301-303`), and the claim refuses a turn that is done. This is a second
   line of defence only.
7. **`TasksComponent(execution_ttl=900)`** is set in code (`kubed/mcp/tasks.py:362`), and
   Hotline passes none (`components.py:201`). `mcp.config.hub` can be read in `register`.
8. **The listings know a tasks client.** `LISTINGS[mode](names, tasks_client)`
   (`visibility.py:68-85`) gets `caller.tasks == "auto"` and the client's per-request tasks
   extension (`:273`). Nothing uses the flag yet.
9. **The test client answers inputs.** `ToolTask.result()` answers `inputRequests` through
   `Client(elicitation_handler=…)`, whose signature is `(message, response_type, params,
   context)`, and sends `tasks/update` (`fastmcp_tasks/client.py:174-247`). `served.mcp()` is a
   tasks client; `served.mcp(mode="legacy")` is not.
10. **The mocks.**
    - `serving` takes only `OpenAIMock`, whose `deployer` raises an OpenAI
      `mcp_approval_request`.
    - `N8nMock` raises two n8n `approval_request`s (`call-1`, `call-2`) for `assistant`, answers
      `POST …/approvals/run-1/<call>` with `{approved, reason?}`, and has no `release()`.
11. **Today's answer path.**
    - It answers one input per message: a `DataPart {input_id, decision}`, then
      `Backend.answer(agent, task, input_id, approve, reason)` (BCK-1).
    - `openai_responses.answer` keeps the other inputs pending (BCK-12; lines 317-334).
    - `PendingInput` is `{input_id, kind, prompt, options, metadata}` (DOM-7). An approval's
      `options` are `["approve", "reject"]` (`mapping.py:151-157`), and nothing carries a type or
      `required`.
    - A2A answers with a `{decision, inputId?, message?}` data part (A2A-9, `a2a/wire.py:197`).
    - A text-only reply on an `input_required` task is `DecisionRequired` on both doors.
    - `via`/`via_of` name the tool in MCP-11's prompt (`views.py:89-95`, `library.py:349`). They
      stay, because agent tools still answer.
12. **Tests that use `decision`:**
    - Over MCP: `test_tools.py`, `test_agent_tools.py`, `test_visibility.py`, `test_hints.py`,
      `test_library.py`, `test_e2e.py`, `test_replicas.py`, `test_tenant_isolation.py`,
      `test_tenants.py`, `test_caller_address.py`, `test_member_send.py`, `test_mesh_e2e.py`,
      `test_skeleton.py`.
    - In the domain, hub and A2A: `test_hub_accept.py`, `test_hub_turns.py`,
      `test_hub_cancel.py`, `test_a2a_send.py`, `test_a2a_conformance.py`, `test_a2a_stream.py`,
      `test_a2a_mapping.py`.
    - The backend: `test_backend_answer.py`, `test_backend_configured.py`,
      `test_backend_mapping.py`.
13. **The baseline** (memory engine, no Redis host): `1 failed, 2411 passed, 1418 skipped in
    135s`. The one failure is `test_packaging.py::test_the_wheel_ships_the_skill_without_a_warning`:
    `.venv/bin/python: No module named pip`. That is the worktree's venv. Run
    `.venv/bin/python -m ensurepip` before Task 1, and re-run on the shared Redis.
14. **The tool-showing standard.** Hotline, kubed-mcp and selenium-flow all follow one rule: a
    tool that stands in for something a client can't do is listed only to a client that can't do
    it, and every tool stays callable by name.
    - **kubed-mcp DLV-6** (`kubed/mcp/_tools.py`, `delivery.py`).
      - `list_resources` and `read_resource` are listed only when the request resolves
        `Resources: off`. The resolver walks these levels in order: the header (`<Prefix>-Resources`,
        or the `X-MCP-Resources` alias), `?resources=`, the server's `delivery_default(clientInfo)`,
        the config's `delivery`, and the known-clients table (`vscode` → off). The default is
        `on`.
      - They stay callable by name (`_ResourceTools._get_tool`).
      - `Resolved.extensions` holds the extensions the client declares, and an instructions
        function is given it.
    - **selenium-flow `HideApps`** (`kubed/selenium_flow/mcp/apps.py:47-64`).
      - The MCP Apps tools are listed only when the client declares the UI extension
        (`client_supports_extension(UI_EXTENSION_ID)`) and the deployment's `mcp.apps` is on.
      - Hidden tools stay callable.
    - **mcp-kb** gets its resource tools from kubed-mcp, through the same DLV-6 resolver
      (`kubed/mcp_kb/mcp/tools.py`, `wiki/Scoping.md`).
    - **Hotline today.** `Hotline-Tasks: auto | off` (MCP-1, MCP-5) is the request's own switch
      for the tasks capability. `tasks_client` is that switch together with the declared
      extension, exactly as `HideApps` reads the UI extension.
15. **No reply rule exists today for an `input_required` task.** A2A's own pattern is that the
    reply on the `taskId` is the answer. A working task refuses a message
    (`TaskNotAcceptingInput`, MCP-9). Following up on a working task needs a design of its own
    (Question 6).

### Decided

1. **`send_message(to, message?, context_id?, task_id?, inputs?, wait_seconds?)`.**
   - `decision` and `input_id` go. `inputs` is a JSON object `{"<input_id>": bool | str}`.
   - `message` is optional only with `task_id`.
   - The agent tools take the same fields without `to`. This is BREAKING, with no back-compat.
2. **The domain.** `SendRequest.inputs: dict[str, bool | str] | None` replaces `decision` and
   `input_id`. `DecisionRequired` and `ANSWER_WITH_DECISION` go. `Words.decision` becomes
   `Words.inputs`: `inputs` on MCP, `an inputs data part` on A2A. The A2A door reads a
   `{"inputs": {...}}` data part in place of `{decision, inputId, message}` (Question 5).
3. **`PendingInput`** (DOM-7) is `{input_id, kind: "approval" | "question", prompt, options,
   required: bool = True, metadata}`. `options` is a choice's enum, and is empty for an approval
   or an open question; `mapping.py` stops writing `["approve", "reject"]`. Its value's schema is
   derived by `PendingInput.value_schema() -> dict`:
   - an approval: `{"type": "boolean", "title": prompt}`;
   - a question with options: `{"type": "string", "enum": options, "title": prompt}`;
   - an open question: `{"type": "string", "title": prompt}`.

   `TaskView.pending_inputs` is a list of `PendingInputView`, which is `PendingInput` plus
   `value_schema: dict`. That gives MCP-11 and `a2a://tasks/{id}` the schema, and A2A-9's data
   parts carry `valueSchema` and `required` too. The field is not named `schema`, which shadows
   `BaseModel.schema`.
4. **The hub's answer rule** (`Hub._answer`, MCP-35), on a task in `input_required`:
   - **With `inputs`:** every key must be pending. Otherwise it is
     `InvalidRequest` `"Task '<id>' has pending inputs <a>, <b>: pass inputs with those keys."`.
     Each value must fit its schema: a bool for an approval, one of `options` for a choice, a
     non-empty string for a question. Otherwise it is
     `"Input '<id>' takes <true or false | one of 'x', 'y' | text>."`. An input left out stays
     pending.
   - **With no `inputs`** and a `message`, every pending input is accepted: an approval is
     `true`, a question is the `message`, and a choice is the `message` when it is one of the
     options (otherwise the same refusal, naming the choice).
   - **The message.** One user message holds a `DataPart {"inputs": {...}}`, plus a `TextPart`
     when `message` is given. `message` is the reason sent with a `false` approval (n8n
     `reason`, OpenAI `reason`).
   - **Anything else.** A task that isn't `input_required` refuses `inputs` (`NO_INPUT`, as
     today). A `working` task refuses a message, as today (Question 6).
5. **`Backend.answer(agent, task, answers: Mapping[str, bool | str], reason, *, progress)`**
   (BCK-1).
   - **`openai_responses`, `openai` kind:** one request carries one `mcp_approval_response` item
     per answer, in `answers` order (BCK-10).
   - **`n8n` kind:** one `POST <approvals_url>/<path>` with `{approved, reason?}` per answer, in
     order, each threading the previous result's state. It stops at the first `failed` result
     (BCK-11).
   - **Inputs not answered** stay pending, merged as BCK-12 does today.
   - **Unknown ids.** An id the task doesn't have pending raises `UnknownInputError` before any
     request is made.
6. **Path A parks** (MCP-15, Decided 6 to 8).
   - A record in `input_required` with pending inputs makes `Hub.park` write the index, and
     `deliver` returns `inputs.ask(record)`.
   - `ask(record)` is one `elicitation/create` in form mode, keyed `"inputs"`:
     - `message`: `"<agent> asks: <prompt>; <prompt>. (task <tsk_…>)"`, the prompts joined with
       `; `;
     - `requestedSchema`: `{"type": "object", "properties": {<input_id>: value_schema},
       "required": [<required ids>]}`.
   - `request_state` is `json.dumps({"task_id": "<tsk_…>"})`.
   - The form's `content` is exactly the `inputs` object (MCP-35).
7. **What a resumed leg does.**
   - It reads the task with `hub.get(tenant, caller, task_id)`, then maps the `ElicitResult`:
     - `accept` → `inputs = content`, keeping only the keys still pending; an input left out
       stays pending;
     - `decline` → every pending approval `false`; questions stay pending (Question 9);
     - `cancel` → nothing is answered (it dismisses the question).
   - **When anything is answered,** it calls `hub.accept` with
     `SendRequest(to=record.agent, task_id, inputs)` under
     `answer_id(ctx.task_id, sorted keys)`, which is
     `"tsk_" + sha256(f"{mcp_task_id}:{','.join(keys)}".encode()).hexdigest()[:32]`. Then it runs
     `hub.run_turn` inline as `mcp:<carried id>`.
   - **Then:**
     - a terminal task returns its view;
     - an `input_required` task parks again with the inputs still pending;
     - a task another runner holds is waited on, as the redelivery wait does.
   - **A cancel before the answer's claim** is abandoned with the answer's message id.
8. **The park index** `t:<tenant>:mcp:<mcp task id>` holds `{task_id, caller}` and lives
   `hub.input_timeout + PARK_MARGIN` (300 s).
   - `TaskCancels.on_request` handles `tasks/cancel` after fastmcp-tasks' handler succeeds: it
     calls `Hub.cancel_parked(tenant_of(), mcp_task_id)`.
   - That cancels as the recorded caller. `TaskNotCancelable` and `TaskNotFound` are ignored,
     and other failures are logged by type.
   - The index is never cleared: a later `tasks/cancel` of the same MCP task is still a cancel
     (STA-13).
9. **Mail on path A.** A cancelled wait calls `Hub.withdraw(tenant, caller, task_id)`,
   shielded. That is `Hub.cancel` unless the hub is stopping, and it never raises. The message
   stays in its box. The wait stays bounded (Question 8).
10. **The input timeout** (Question 2).
    - `hub.input_timeout`: `int`, `gt=0`, `le=3000`, `< task_ttl`, default `1800`; env
      `HUB_INPUT_TIMEOUT`, arg `--hub-input-timeout`.
    - `_send_and_store` arms `input:<task_id>:<turn>` before it applies an `input_required`
      result, best effort.
    - `Hub.input_lapsed(tenant, task_id, turn)` fails a task still `input_required` at `turn`
      with `NO_INPUT_ANSWER = "no answer to its input in time; send again"` and
      `pending_inputs: []`, then calls `_cancel_backend`, best effort.
    - `execution_ttl = max(900, input_timeout + 300)`.
11. **`cancel_task(task_id)`.**
    - It is a plain tool that calls `Hub.cancel` with `agent=None` and returns MCP-11's view and
      MCP-33's links.
    - **Listed** in `directory` and `agents` exactly when `tasks_client` is false (Found 14):
      with `Hotline-Tasks: off`, or for a client that declares no tasks extension. Never listed
      in `off`.
    - Always callable by name. No new switch.
    - The WORKING line in the instructions names `cancel_task(task_id)`. When the handshake's
      `Resolved.extensions` holds the tasks extension and `Hotline-Tasks` is `auto`, it names
      "your client's task cancel" instead.
12. **Headless approvals end `cancelled`** (Question 1). The skill and README tell a headless
    caller to send `Hotline-Tasks: off` and answer with `send_message(task_id, inputs)`.

### Not in scope

- A follow-up message on a working task (Question 6).
- A member raising `input-required` (#21). `question` inputs and the schema leave room for it.
- The Claude Code plugin (#19).
- An always-show list in kubed-mcp (Question 11 drafts it).
- Making the MCP and Hotline ids equal (Question 3).

## Global Constraints

- Python 3.11 floor. MCP symbols come through `kubed.mcp` (`kubed.mcp.protocol.types`). Tests
  may import `fastmcp.Client` and `fastmcp_tasks.client`.
- Front doors hold no rules. `inputs` validation, the bare-reply rule, parking and the parked
  cancel live in `Hub`. The doors only translate.
- Every key is built in `hub/records.py` (`mcp_task_key`) or `hub/inputs.py` (`input_key`), with
  its tenant first.
- Every terminal write sets `pending_inputs: []`.
- Every address in a result or a refusal goes through `hints.written` or `refusals()` (GW-11).
- MCP-20's instructions stay under 800 characters for the longest caller behind a 16-character
  prefix.
- Exact texts: `NO_INPUT_ANSWER`, Decided 4's two refusals, Decided 6's elicitation message, and
  MCP-11's prompt:
  `Waiting for input: call <via>(<to='a', >task_id='<id>', inputs={'<id>': <value>, …}); a reply without inputs accepts them all.`
  `<value>` is `true|false` for an approval, `'x'|'y'` for a choice, and `'<text>'` for a
  question.
- `hub.input_timeout` is `1800`, `gt=0`, `le=3000` and `< task_ttl`. `PARK_MARGIN = 300`.
- Tests take `engine` and go through `tests/served.py`'s `serving`, over MCP on both paths, or
  over A2A for that door. Backend rows keep their backend unit tests. Never flush Redis; print no
  secrets.
- Wiki commits come before their pointer. Every commit is signed (`-S`) and stages exact paths.
- A change to the config or a tool regenerates `generated/` and the wiki pages in the same task.

## Review Focus

1. **A redelivered leg after its answer was accepted** finds its own answer and sends nothing
   new: one POST per turn (Task 6).
2. **A parked task answered another way** (`send_message(task_id, inputs)` by name, or A2A):
   the later `tasks/update` leg finds nothing pending to answer, and returns or waits (Task 6).
3. **`tasks/cancel` with another tenant's header**, or for an MCP task Hotline never parked,
   changes nothing (Task 7).
4. **An input timer that fires after the task moved on** changes nothing (Task 3).
5. **A partial `inputs`**, on n8n's two approvals: the inputs left out stay pending under their
   own ids, and the task returns to `input_required` with only those (Task 4). A wrong key or
   value is refused before anything is written or sent (Task 4).

---

### Task 1: The spec rows, *(proposed)*, on wiki `issue-100`

**Files:**
- Modify: `wiki/superpowers/specs/mcp-surface.md`, `domain.md`, `backends.md`, `a2a.md`,
  `state.md`, `config.md`, `mail.md`

- [ ] **Step 1: `mcp-surface.md`**, each row marked *(proposed)*:
  - **MCP-3:** the tools are `send_message` and `cancel_task`.
  - **MCP-4:** `cancel_task` is listed by Decided 11, and stays callable by name.
  - **MCP-6:** add `cancel_task | false | true | true | true`.
  - **MCP-8:** the inputs table with `inputs` in place of `decision`/`input_id`. `message` is
    required unless `task_id` is given. Drop the `decision="cancel"` paragraph.
  - **MCP-9:** Decided 4's refusals in place of the decision rows. An `input_required` task takes
    a reply.
  - **MCP-11:** the output's `pending_inputs` carry `value_schema` and `required`; the new prompt.
  - **MCP-12** and **MCP-15:** path A parks with one form (Decided 6 and 7). The headless note
    (Decided 12).
  - **MCP-17:** `tasks/cancel` cancels a working task, a parked one and mail. An elicitation's
    `cancel` only dismisses the question.
  - **MCP-18:** cancel with `cancel_task` or `tasks/cancel`.
  - **MCP-20:** Task 8's lines.
  - **MCP-21:** the skill.
  - **MCP-26:** the agent tool's schema is MCP-8's without `to`.
  - **New MCP-35:** `inputs` and the input schema (Decided 3 and 4). The form's `content` equals
    `inputs`.
- [ ] **Step 2: the other specs.**
  - `domain.md` DOM-7: Decided 3.
  - `backends.md`:
    - BCK-1: the `answer` signature;
    - BCK-7 and BCK-8: an approval's `options` are empty, its value is a boolean;
    - BCK-10 and BCK-11: Decided 5;
    - BCK-12: unchanged in substance, reworded for `answers`.
  - `a2a.md` A2A-9: the `{inputs}` data part, the bare reply, and each pending input's data part
    with `valueSchema` and `required`.
  - `state.md`:
    - the keys table gains `t:<tenant>:mcp:<mcp_task_id>` (`hub.input_timeout + 300`) and the
      Docket key `t:<tenant>:input:<task_id>:<turn>` (until it runs);
    - STA-13: the parked cancel;
    - new STA-16: Decided 10.
  - `config.md`: CFG-6 gains `input_timeout`; CFG-5 gains `execution_ttl`.
  - `mail.md` MAIL-3: a path A send cancelled while it waits cancels the mail task; its message
    stays.
- [ ] **Step 3: Commit, wiki first.**

```bash
git -C wiki add superpowers/specs/mcp-surface.md superpowers/specs/domain.md \
  superpowers/specs/backends.md superpowers/specs/a2a.md superpowers/specs/state.md \
  superpowers/specs/config.md superpowers/specs/mail.md
git -C wiki commit -S -m "docs: #100's rows, proposed: inputs, MCP tasks, cancel (#100)"
git add wiki
git commit -S -m "docs: #100's spec rows, proposed (#100)"
```

### Task 2: `hub.input_timeout` and the MCP task's TTL

**Files:**
- Modify: `kubed/hotline/config.py`, `kubed/hotline/components.py` (`TasksComponent.register`),
  `generated/*`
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
# tests/test_mcp_tasks_e2e.py: the module's header as test_e2e.py's
async def test_a_task_lives_past_its_input_timeout(engine) -> None:
    app = create_app(config(engine, input_timeout=1200))
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        task = await call_tool_task(client, "send_message", {"to": "assistant", "message": "hi"})
        ttl = task.create_result.task.ttl_ms
        await task.result()
    assert ttl == 1_500_000
```

- [ ] **Step 2: Run.** Run: `pytest tests/test_config.py -k "input_timeout or execution_ttl"
  tests/test_mcp_tasks_e2e.py -v`. Expected: FAIL (no field; `ttl == 900000`).
- [ ] **Step 3: Implement.**
  - The field: `Item(1800, gt=0, le=3000, doc="Seconds a task waits in input_required for an
    answer before it fails; under task_ttl.", env="HUB_INPUT_TIMEOUT",
    arg="--hub-input-timeout")`.
  - A second `HubSettings` validator.
  - `execution_ttl` in `config.py`, passed by `TasksComponent.register` from `mcp.config.hub`.
  - Regenerate: `python -m kubed.mcp.generate kubed.hotline.main:create_app --write`, then
    `python scripts/generate_wiki.py`.
- [ ] **Step 4: Run.** Expected: PASS, and both generators' `--check` exits 0.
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
- Modify:
  - `kubed/hotline/hub/hub.py` (`Hub.__init__` takes `InputTimers`, `_send_and_store` arms,
    `input_lapsed`, `NO_INPUT_ANSWER`);
  - `kubed/hotline/hub/work.py` (`input_lapse`, `WORK`);
  - `kubed/hotline/components.py` (`InputTimers`, registered as `MailTimers` is);
  - `kubed/hotline/hub/__init__.py`.
- Test: `tests/test_mcp_tasks_e2e.py`

**Interfaces:**
- Produces:
  - `input_key(tenant: str, task_id: str, turn: int) -> str`;
  - `InputTimers.schedule(tenant, task_id, turn, when: datetime) -> None`;
  - `Hub.input_lapsed(tenant: str, task_id: str, turn: int) -> TaskRecord | None`;
  - `work.input_lapse(tenant, task_id, turn, hub: Inject[Hub])`.

- [ ] **Step 1: Write the failing tests** (path B; Task 6 adds path A).

```python
async def test_an_unanswered_input_fails_on_path_b(engine) -> None:
    app = create_app(config(engine, input_timeout=1))
    async with serving(app, OpenAIMock()) as served, served.mcp(mode="legacy") as client:
        asked = (await client.call_tool("send_message", {"to": "deployer", "message": "deploy"})).structured_content
        record = await settles(app, asked["task_id"], TaskState.FAILED)
    assert asked["state"] == "input_required"
    assert (record.status_message, record.pending_inputs) == ("no answer to its input in time; send again", [])

async def test_a_lapse_after_the_answer_changes_nothing(engine) -> None:
    # Review Focus 4. Until Task 5, answer with today's decision="approve"; Task 5 switches
    # it to inputs.
    ...
    await asyncio.sleep(1.5)
    assert (done["state"], (await stored(app, asked["task_id"])).state) == ("completed", TaskState.COMPLETED)
```

  `settles(app, task_id, state)` is a helper in this file: it waits with `until` and returns the
  stored record.
- [ ] **Step 2: Run.** Run: `pytest tests/test_mcp_tasks_e2e.py -k lapse -v`. Expected: the first
  test FAILs; the second, the guard, passes.
- [ ] **Step 3: Implement.**
  - Arm before `apply` when `result.state == INPUT_REQUIRED`, at `now + input_timeout`. A
    failure to arm is one WARNING naming its type.
  - `input_lapsed` is a compare-and-set on `state == INPUT_REQUIRED and turn == turn`, then
    `_cancel_backend`.
- [ ] **Step 4: Run.** Expected: PASS, and `pytest tests/test_hub_turns.py -q` stays green.
- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/hub/inputs.py kubed/hotline/hub/hub.py kubed/hotline/hub/work.py \
  kubed/hotline/hub/__init__.py kubed/hotline/components.py tests/test_mcp_tasks_e2e.py
git commit -S -m "feat: an input_required task fails after hub.input_timeout (#100)"
```

### Task 4: One answer model: `inputs`, the input schema, `Backend.answer(answers)`, A2A

**Files:**
- Modify:
  - `kubed/hotline/domain/content.py` (`PendingInput.required`, `value_schema()`);
  - `kubed/hotline/domain/commands.py` (`SendRequest.inputs`; `Decision` goes);
  - `kubed/hotline/domain/errors.py` (`Words.inputs`; `DecisionRequired` goes);
  - `kubed/hotline/hub/hub.py` (`_answer`, `_turn_input`, `_send_and_store`, the texts);
  - `kubed/hotline/backends/base.py`, `registry.py`, `mapping.py` and `openai_responses.py`
    (`answer`);
  - `kubed/hotline/a2a/wire.py`, `service.py`, `mapping.py` and `errors.py` (the `{inputs}` data
    part and the input data parts);
  - `kubed/hotline/views.py` (`PendingInputView`).
- Test:
  - `tests/test_a2a_inputs_e2e.py` (new; A2A over `serving`);
  - `tests/test_backend_answer.py`;
  - the domain, hub and A2A sweep (Found 12, second and third lists);
  - `tests/served.py` (`n8n_config`; `serving` takes `OpenAIMock | N8nMock`);
  - `tests/mock_backends.py` (`N8nMock.release()`, a no-op).

**Interfaces:**
- Produces:
  - `SendRequest.inputs: dict[str, bool | str] | None`;
  - `PendingInput.value_schema() -> dict`;
  - `PendingInputView` (`PendingInput` plus `value_schema: dict`);
  - `Backend.answer(agent, task, answers: Mapping[str, bool | str], reason: str | None, *,
    progress=None) -> TurnResult`;
  - the hub texts `NOT_THOSE_INPUTS` and `BAD_INPUT_VALUE` (Decided 4).

- [ ] **Step 1: Write the failing tests.** Over A2A with `tests/a2a_sdk.py`, through `serving`:

```python
async def test_a2a_inputs_answer_two_approvals_in_one_reply(engine) -> None:
    app, mock = create_app(n8n_config(engine)), N8nMock()
    async with serving(app, mock) as served:
        asked = await a2a_send(served, "assistant", "send an email")
        parts = data_parts(asked.status.message)
        done = await a2a_send(served, "assistant", "", task_id=asked.id,
                              data={"inputs": {"call-1": True, "call-2": False}})
        approvals = [r for r in mock.requests if "/approvals/" in r.path]
    assert [p["valueSchema"] for p in parts] == [{"type": "boolean", "title": ANY}] * 2
    assert [(r.path.rsplit("/", 1)[1], r.json["approved"]) for r in approvals] == [("call-1", True), ("call-2", False)]
    assert status_of(done) == "completed"

async def test_a2a_a_partial_reply_leaves_the_rest_pending(engine) -> None:  # Review Focus 5
    ...  # inputs {"call-1": True}: input_required, pending ids == ["call-2"], one approvals POST

async def test_a2a_a_bare_reply_accepts_every_input(engine) -> None:
    ...  # text "go ahead", no data part: both POSTs approved true; completed

async def test_a2a_a_false_carries_the_reason(engine) -> None:
    ...  # inputs {"call-1": False, "call-2": False}, text "not now": each POST {"approved": false, "reason": "not now"}

@pytest.mark.parametrize(("inputs", "text"), [
    ({"call-9": True}, "Task '{id}' has pending inputs call-1, call-2: pass inputs with those keys."),
    ({"call-1": "yes"}, "Input 'call-1' takes true or false."),
])
async def test_a2a_a_wrong_input_is_refused_before_anything_is_sent(engine, inputs, text) -> None:
    ...  # -32602 with that text; no approvals POST; the record unchanged
```

  In `tests/test_backend_answer.py`:
  - OpenAI: one request carries two `mcp_approval_response` items, in order.
  - n8n: two POSTs, in order. One that fails stops the rest.
  - An unknown id raises `UnknownInputError` before any request.
- [ ] **Step 2: Run.** Run: `pytest tests/test_a2a_inputs_e2e.py tests/test_backend_answer.py -v`.
  Expected: FAIL (no `inputs`; one input per answer; no `valueSchema`).
- [ ] **Step 3: Implement** Decided 2 to 5, in this order: domain, backend, hub, A2A door, view.
  - `_turn_input` returns `(text, inputs | None)`.
  - `_send_and_store` calls `line.answer(marked, inputs, text or None, progress=report)`.
- [ ] **Step 4: Sweep** the domain, hub, A2A and backend tests (Found 12):
  - a `decision` becomes `inputs`;
  - a `DecisionRequired` test becomes the bare-reply rule;
  - an approval's `options` become `[]`.

  The MCP tool keeps `decision` until Task 5: its body maps `decision`/`input_id` onto `inputs`,
  so the MCP tests stay green in between. Run `pytest -q`. Expected: green.
- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/domain kubed/hotline/hub/hub.py kubed/hotline/backends kubed/hotline/a2a \
  kubed/hotline/views.py kubed/hotline/mcp/tools.py tests/served.py tests/mock_backends.py \
  tests/test_a2a_inputs_e2e.py tests/<each swept file>
git commit -S -m "feat!: one answer model: inputs and the input schema; A2A takes inputs (#100)"
```

### Task 5: `send_message` takes `inputs`; `cancel_task`, listed by the standard

**Files:**
- Modify:
  - `kubed/hotline/mcp/tools.py`: `send_message` drops `decision`/`input_id` and adds `inputs`;
    `cancel_task` becomes a registered tool; `CANCEL_*` goes;
  - `kubed/hotline/views.py`: MCP-11's prompt;
  - `kubed/hotline/mcp/visibility.py`: the listings;
  - `kubed/hotline/mcp/instructions.py`: the WORKING line takes the handshake's extensions.
- Test: `tests/test_mcp_tasks_e2e.py`, and the MCP sweep (Found 12, first list)

**Interfaces:**
- Consumes: Task 4's `SendRequest.inputs` and `PendingInputView`.
- Produces:
  - `send_message(..., task_id: str | None, inputs: dict[str, bool | str] | None, ...)`;
  - `cancel_task(hub: Inject[Hub], task_id: str) -> ToolResult`;
  - `TASK_TOOLS = ("cancel_task",)` in `visibility.py`.

- [ ] **Step 1: Write the failing tests** (path B, `deployer` and the n8n `assistant`):

```python
async def test_send_message_answers_with_inputs(engine) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        asked = (await client.call_tool("send_message", {"to": "deployer", "message": "deploy"})).structured_content
        [pending] = asked["pending_inputs"]
        done = (await client.call_tool("send_message", {"to": "deployer", "task_id": asked["task_id"],
                "inputs": {pending["input_id"]: False}, "message": "not today"})).structured_content
        seen = posts(mock)
    assert pending["value_schema"]["type"] == "boolean" and pending["required"] is True
    assert asked["status_message"] == (
        f"Waiting for input: call send_message(to='deployer', task_id='{asked['task_id']}', "
        f"inputs={{'{pending['input_id']}': true|false}}); a reply without inputs accepts them all."
    )
    [item] = [i for i in seen[1].json["input"] if i["type"] == "mcp_approval_response"]
    assert (item["approve"], item["reason"]) == (False, "not today")
    assert done["task_id"] == asked["task_id"]

async def test_a_bare_reply_approves(engine) -> None: ...         # message "ok", no inputs: approve True
async def test_a_read_shows_the_schema(engine) -> None: ...       # a2a://tasks/<id> pending_inputs carry value_schema
async def test_send_message_takes_no_decision(engine) -> None: ...  # "decision" is refused (additionalProperties: false)

async def test_cancel_task_cancels(engine) -> None: ...
    # worker (stuck) with wait_seconds=0, then cancel_task: cancelled "cancelled by the caller";
    # again: "Task 'tsk_…' is already cancelled."

@pytest.mark.parametrize(("headers", "legacy", "listed"), [
    ({}, True, True),                                   # no tasks extension
    ({}, False, False),                                 # a tasks client
    ({"Hotline-Tasks": "off"}, False, True),
    ({"Hotline-Tools": "agents", "Hotline-Agents": "assistant"}, True, True),
    ({"Hotline-Tools": "off"}, True, False),
])
async def test_cancel_task_is_listed_to_a_client_without_tasks(engine, headers, legacy, listed) -> None:
    ...  # ("cancel_task" in names) is listed; and in every case cancel_task(task_id="tsk_x") by name
       # is "Task 'tsk_x' not found."
```

  The instructions test: a tasks handshake's WORKING line names "your client's task cancel", and
  a legacy one names `cancel_task(task_id)`. Both stay under 800 at the bound.
- [ ] **Step 2: Run.** Run: `pytest tests/test_mcp_tasks_e2e.py -k "inputs or bare or schema or decision or cancel_task" -v`.
  Expected: FAIL.
- [ ] **Step 3: Implement.**
  - The `inputs` field's description names no address: "Answers to a task's pending inputs, by
    input_id: true or false for an approval, an option or text for a question. Only with
    task_id."
  - `send_message`'s description: "Send a message to an agent and get its message. …
    A state of input_required lists pending_inputs: reply with task_id and inputs. …"
  - `cancel_task`'s description: "Cancel one of your tasks."
  - The listings: `_directory` drops `TASK_TOOLS` when `tasks_client`, and the `agents` branch
    appends them unless `tasks_client`.
  - The instructions read `delivery.extensions`, the argument kubed-mcp already passes.
- [ ] **Step 4: Sweep** the MCP tests (Found 12, first list):
  - approvals go through `inputs`;
  - `decision="cancel"` becomes `cancel_task`;
  - tests of the removed `CANCEL_*` refusals are deleted.

  Switch Task 3's guard to `inputs`. Run `pytest -q` and `python scripts/generate_wiki.py`.
  Expected: green.
- [ ] **Step 5: Commit**

```bash
git -C wiki add Tools.md && git -C wiki commit -S -m "docs: the Tools page: inputs, cancel_task (#100)"
git add kubed/hotline/mcp kubed/hotline/views.py tests/test_mcp_tasks_e2e.py tests/<each swept file> wiki
git commit -S -m "feat!: send_message answers with inputs; cancel_task for clients without tasks (#100)"
```

### Task 6: Path A parks at an input and resumes on `tasks/update`

**Files:**
- Create: `kubed/hotline/mcp/inputs.py`
- Modify:
  - `kubed/hotline/mcp/tools.py`: `deliver` returns `TaskView | InputRequiredResult`, and
    `send_message` passes the latter through;
  - `kubed/hotline/hub/hub.py`: `Hub.park`;
  - `kubed/hotline/hub/records.py`: `mcp_task_key`, `TaskRecords.park`, `parked`.
- Test: `tests/test_mcp_tasks_e2e.py`

**Interfaces:**
- Produces (`mcp/inputs.py`):
  - `ask(record: TaskRecord) -> InputRequiredResult` (Decided 6);
  - `resumed(ctx: Context) -> str | None`;
  - `answered(ctx: Context, record: TaskRecord) -> dict[str, bool | str]` (Decided 7);
  - `answer_id(mcp_task_id: str, keys: Iterable[str]) -> str`.
- Produces (records and hub):
  - `mcp_task_key(tenant, mcp_task_id) -> str`;
  - `TaskRecords.park(tenant, mcp_task_id, task_id, caller)`;
  - `TaskRecords.parked(tenant, mcp_task_id) -> tuple[str, str] | None`;
  - `Hub.park(tenant, mcp_task_id, record)`.

- [ ] **Step 1: Write the failing tests.** Use `served.mcp(elicitation_handler=handler(answers))`,
  where the handler records `params` and returns the next `ElicitResult`.

```python
async def test_path_a_parks_with_one_form_and_resumes(engine, queued) -> None:
    app, mock = create_app(n8n_config(engine)), N8nMock()
    answers = [ElicitResult(action="accept", content={"call-1": True, "call-2": False})]
    async with serving(app, mock) as served, served.mcp(elicitation_handler=handler(answers)) as client:
        task = await call_tool_task(client, "send_message", {"to": "assistant", "message": "send an email"})
        status = await until_status(task, "input_required")
        out = (await task.result()).structured_content
        record = await stored(app, out["task_id"])
        approvals = [r for r in mock.requests if "/approvals/" in r.path]
    [request] = status.input_requests.values()
    schema = request["params"]["requestedSchema"]
    assert set(schema["properties"]) == {"call-1", "call-2"}
    assert schema["properties"]["call-1"]["type"] == "boolean"
    assert request["params"]["message"].endswith(f"(task {out['task_id']})")
    assert [r.json["approved"] for r in approvals] == [True, False]
    assert out["state"] == "completed" and queued == []
    assert record.caller == "default/anonymous"               # Found 4, pinned

async def test_path_a_a_partial_form_parks_again(engine) -> None: ...
    # content {"call-1": True} then {"call-2": True}: two elicitations, the second with only call-2
async def test_path_a_decline_rejects_every_approval(engine) -> None: ...
async def test_path_a_cancel_dismisses_and_asks_again(engine) -> None: ...
    # [cancel, accept…]: two elicitations, same properties; approvals POSTed once each
async def test_a_second_update_sends_nothing(engine) -> None: ...    # Review Focus 1
async def test_an_answer_by_send_message_wins_over_the_park(engine) -> None: ...  # Review Focus 2
async def test_an_unanswered_input_fails_on_path_a(engine) -> None: ...
    # input_timeout=1; park; the record fails; then the handler answers: the result is the failed view
```

- [ ] **Step 2: Run.** Run: `pytest tests/test_mcp_tasks_e2e.py -k "path_a or update or wins" -v`.
  Expected: FAIL (path A returns the `input_required` view).
- [ ] **Step 3: Implement** `mcp/inputs.py`, `park` and `parked` (TTL
  `input_timeout + PARK_MARGIN`, `is_key_safe` on the MCP id), and Decided 6 and 7 in
  `deliver`'s path A branch. The cancel handler abandons with the message id of the request in
  flight.
- [ ] **Step 4: Run.** Expected: PASS, and `pytest tests/test_e2e.py tests/test_replicas.py -q`
  passes.
- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/mcp/inputs.py kubed/hotline/mcp/tools.py kubed/hotline/hub/hub.py \
  kubed/hotline/hub/records.py tests/test_mcp_tasks_e2e.py
git commit -S -m "feat: path A parks at an input and resumes on tasks/update (#100)"
```

### Task 7: `tasks/cancel` cancels a parked task and mail

**Files:**
- Create: `kubed/hotline/mcp/cancels.py` (`TaskCancels(Middleware)`)
- Modify:
  - `kubed/hotline/hub/hub.py` (`Hub.cancel_parked`, `Hub.withdraw`);
  - `kubed/hotline/mcp/tools.py` (the mail branch);
  - `kubed/hotline/components.py` (`McpComponent` adds `TaskCancels(lambda: mcp.resolve(Hub))`
    after `HotlineVisibility`).
- Test: `tests/test_mcp_tasks_e2e.py`, `tests/test_replicas.py`

**Interfaces:**
- Produces:
  - `Hub.cancel_parked(tenant, mcp_task_id) -> TaskRecord | None`;
  - `Hub.withdraw(tenant, caller, task_id) -> None`;
  - `TaskCancels.on_request`.

- [ ] **Step 1: Write the failing tests.**
  - `test_tasks_cancel_cancels_a_parked_task`: park `deployer`, then `task.cancel()`. Expected:
    the record is cancelled, "cancelled by the caller", with no pending inputs, and one POST.
  - `test_tasks_cancel_of_another_tenant_changes_nothing` (Review Focus 3).
  - `test_tasks_cancel_cancels_mail_on_path_a`: a member joins, and a tasks client sends to it
    with `wait_seconds=30` and cancels while it waits. Expected: the mail task is cancelled, and
    its message is still in the box.
  - In `test_replicas.py`: replica 1 parks, and replica 2 takes the `tasks/cancel`.
- [ ] **Step 2: Run.** Expected: FAIL (the parked task stays `input_required`; the mail task
  stays `submitted`).
- [ ] **Step 3: Implement** Decided 8 and 9.
  - `TaskCancels` runs `call_next` first, then `cancel_parked`, and logs any exception by type.
  - The mail branch catches the cancellation, then runs `hub.withdraw` shielded and re-raises.
- [ ] **Step 4: Run.** Expected: PASS, and the full suite passes.
- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/mcp/cancels.py kubed/hotline/hub/hub.py kubed/hotline/mcp/tools.py \
  kubed/hotline/components.py tests/test_mcp_tasks_e2e.py tests/test_replicas.py
git commit -S -m "feat: tasks/cancel cancels a parked task, and mail on path A (#100)"
```

### Task 8: Instructions, skill, README, AGENTS.md, CHANGELOG; the rows are built

**Files:**
- Modify: `kubed/hotline/mcp/instructions.py`, `kubed/hotline/plugin/skills/hotline/SKILL.md`,
  `README.md`, `AGENTS.md`, `CHANGELOG.md`, the wiki specs, the generated wiki pages

- [ ] **Step 1: Instructions.**
  - Approvals, in both modes: `- Input: a task in input_required lists pending_inputs; reply
    with task_id and inputs={<input_id>: <value>}.\n`
  - WORKING keeps Task 5's two forms.
  - The 800-character test passes. If it doesn't, trim CONTEXT first.
- [ ] **Step 2: Skill.** Rewrite "Answer an approval" as "Answer an input":
  - `pending_inputs` and their `value_schema`;
  - `inputs`, a partial answer, a bare reply (it accepts every input), and `message` as the
    reason;
  - a tasks client is asked by its client;
  - headless Claude Code: `Hotline-Tasks: off`;
  - cancel with `cancel_task` or the client's task cancel (`TaskStop`).
- [ ] **Step 3: README.** Rewrite `send_message`'s row ("…; answer a task's inputs") and add a
  `cancel_task` row: "Cancel a task: listed to a client without MCP tasks".
- [ ] **Step 4: AGENTS.md.**
  - Line 150: path A abandons its own message, or an answer's, each by its own id.
  - Add:
    - **Path A parks.** `Hub.park`, then `inputs.ask(record)`. A leg with `request_state`
      answers under `answer_id`, never under the carried id.
    - **A parked task hears `tasks/cancel` only through `TaskCancels` and the park index.**
    - **`input:` timers are armed before the write** and act only at their turn.
    - **An answer is `SendRequest.inputs`.** The hub validates it against each
      `PendingInput.value_schema()`, and a reply without inputs accepts every input.
    - **A tool that stands in for a client capability** is listed only without it (DLV-6,
      `HideApps`), and stays callable by name.
  - Line 167's builder list gains `input_key` and `mcp_task_key`.
- [ ] **Step 5: CHANGELOG `[Unreleased]`.**

```markdown
### Added
- `send_message` answers a task waiting on input with `inputs`, several at once; each pending input shows the value it takes.
- `cancel_task` cancels a task, for clients without MCP tasks.
- A task waiting on an answer fails after `hub.input_timeout` (default 30 minutes).

### Changed
- BREAKING: `send_message` takes `inputs` in place of `decision` and `input_id`; a reply without `inputs` accepts every pending input. A2A answers with an `{inputs}` data part.
- Run as an MCP task, `send_message` stays open through an input: the client asks, and `tasks/update` resumes it; `tasks/cancel` cancels the task, mail included.
```

- [ ] **Step 6: The rows are built.** Drop *(proposed)*, then run `generate_wiki.py`,
  `ruff check .`, `ruff format --check .`, `pytest`, and both `--check`s. Expected: green.
- [ ] **Step 7: Commit**

```bash
git -C wiki add superpowers/specs Tools.md Resources.md Configuration.md
git -C wiki commit -S -m "docs: #100's rows are built (#100)"
git add kubed/hotline/mcp/instructions.py kubed/hotline/plugin/skills/hotline/SKILL.md \
  README.md AGENTS.md CHANGELOG.md tests/<the instructions test> wiki
git commit -S -m "docs: inputs and MCP tasks: instructions, skill, changelog (#100)"
```

---

## Batches

One implementer at a time, one commit per task:
- **Batch A, the spec and the timeout:** Tasks 1 to 3.
- **Batch B, the answer model:** Task 4. It holds the domain, hub, backend and A2A sweep.
- **Batch C, the MCP surface:** Task 5, with the MCP sweep.
- **Batch D, path A:** Tasks 6 and 7.
- **Batch E, the docs:** Task 8.

Then a final whole-branch review.

## Self-review

- **#100's points:**
  1. The reply is the answer (Tasks 4 and 5).
  2. `inputs` (Task 4 for the hub and A2A, Task 5 for MCP).
  3. The schema (Tasks 4 and 5).
  4. Path A's one form (Task 6).
  5. Cancel (Tasks 5 and 7).
  6. The tool-showing standard (Found 14, Task 5).
  7. The timeout (Tasks 2 and 3).
  8. The docs (Tasks 1 and 8).
- **The homework's traps:** the re-run (Found 4 to 6; Decided 7); the TTLs (Decided 10);
  headless (Decided 12).
- **Types:** `SendRequest.inputs` and `PendingInputView` (Task 4) are used by Tasks 5 and 6.
  `answer_id`, `ask`, `resumed` and `answered` are used only in `deliver`. `Hub.park` and
  `parked` (Task 6) are used by `cancel_parked` (Task 7). `execution_ttl` and `PARK_MARGIN`
  (Task 2) are used by `TaskRecords.park`.
- **Review Focus:** 1 and 2 are in Task 6; 3 in Task 7; 4 in Task 3; 5 in Task 4.
- **Baseline:** Found 13.

## Questions for the controller

1. **Headless approvals end with the A2A task cancelled** (stands, now without `answer_task`).
   - **Recommendation:** accept it. Headless callers send `Hotline-Tasks: off`, get path B's view
     at `input_required`, and answer with `send_message(task_id, inputs)`.
   - **The alternative:** leave the A2A task `input_required` when a parked MCP task is cancelled.
     Then `TaskStop` at an input would not cancel, and nothing at `tools/call` tells a headless
     client from an interactive one.
2. **The timeout** (as before).
   - **Recommendation:** 1800 s, `<= 3000` (under fastmcp-tasks' fixed 3600 s input TTL),
     `< task_ttl`, with `execution_ttl = max(900, input_timeout + 300)`.
   - **The end state:** `failed`, "no answer to its input in time; send again", with no pending
     inputs. n8n is not sent `{approved: false}`.
   - A parked MCP task whose A2A task lapsed stays `input_required` in fastmcp-tasks until its
     client answers (and gets the failed view) or its TTL ends.
3. **The id mismatch** (as before).
   - **Recommendation:** no change. `TaskStop` is mapped through the park index, the form's
     message names `tsk_…`, and the result and `a2a://tasks` use `tsk_…`.
4. **quick-mcp issues** (as before).
   - **Recommendation:** none for `execution_ttl` (set in code) or `INPUT_TTL_SECONDS` (it is
     fastmcp-tasks', and Hotline is its one caller here).
   - The always-show list is Question 11.
5. **A2A follows MCP: `{inputs}` replaces `{decision, inputId, message}`,** and a text-only reply
   accepts every input (today it is `-32602` `DecisionRequired`).
   - **Recommendation:** yes. It gives one domain model, and #100 calls `inputs` "A2A's
     structured data part". It is BREAKING on A2A too, and there is no second user.
   - A pending input's A2A data part gains `valueSchema` and `required`.
6. **A follow-up on a working task** ("on a working task it follows up").
   - **Recommendation:** keep refusing it in #100, and open an issue for it. A follow-up needs a
     queued next turn on a task whose runner holds it, the context cursor written between turns,
     and n8n's and OpenAI's ways to refine a running response. That is a design of its own, and
     nothing in #100's path needs it.
   - **The alternative:** accept it now as a turn queued after the current one ends.
7. **Hearing `tasks/cancel` on a parked task** (as before).
   - **Recommendation:** Hotline's own `TaskCancels` middleware and park index.
   - **The alternative:** a quick-mcp cancel hook, which has one caller.
8. **Mail on path A after the wait** (as before).
   - **Recommendation:** accept it. After `wait_seconds` the MCP task is done, so a later
     `TaskStop` does nothing. The mail task ends with the answer, with supersede or with MAIL-5's
     expiry, and `cancel_task` is callable by name, and listed to a client without tasks.
9. **The form's `decline` and `cancel`.**
   - **Recommendation:** `decline` answers every pending approval `false` and leaves questions
     pending, so a person's "no" means no. `cancel` only dismisses the question; the leg parks
     again with the same form (#100 point 5).
   - **The alternative:** `decline` answers nothing, as `cancel` does.
10. **The answer shape, mapped to `inputs`** (as before).
    - **Recommendation:** `inputs` values are `ElicitResult.content`'s primitives (`bool` or a
      string), validated by the hub against each `value_schema`.
    - The form's `content` is the `inputs` object byte for byte, so path A and path B answer with
      the same object.
    - An unknown key is refused on `send_message` (as kagent refuses it with -32602), while
      `tasks/update` ignores it (fastmcp-tasks' behaviour). The resumed leg keeps only pending
      keys.
11. **An always-show list in kubed-mcp.**
    - **Recommendation:** not needed for #100. `cancel_task` is listed by the existing standard
      (Found 14): it stands in for the tasks capability, so it is shown exactly when the request
      lacks it, and `Hotline-Tasks: off` is the knob that already exists.
    - The list would let a deployment show a tool that the client's capability hides. It has
      three callers in principle (kubed-mcp's resource tools, selenium-flow's app tools,
      Hotline's `cancel_task`), so it passes the two-callers rule if Dr K wants it.
    - The draft below is not filed:

    > **Title:** Always-show tools: a request input that lists tools to show whatever the
    > client's capabilities
    >
    > **Problem.** A kubed-mcp server lists a stand-in tool only to a client without the
    > capability it replaces: `list_resources`/`read_resource` when `Resources` resolves `off`
    > (DLV-6), selenium-flow's MCP Apps tools only to a UI host (`HideApps`), Hotline's
    > `cancel_task` only to a client without MCP tasks. Each stays callable by name, but a model
    > can't call what it never saw. A deployment sometimes wants one shown anyway: a headless
    > tasks client that can't run `TaskStop`, or a resources client whose model should still read
    > through a tool.
    >
    > **Proposal.** A delivery input `Show` (`<Prefix>-Show`, `X-MCP-Show`, `?show=`, the config's
    > `delivery.show`, `delivery_default`), resolved like the others (DLV-2 to DLV-5): a
    > comma-separated list of tool names. kubed-mcp's listing step adds back any registered tool
    > the list names that a server's or kubed-mcp's own filter removed. A name the server doesn't
    > serve is ignored with one warning. It shows, and never hides: hiding stays the filters' job.
    > `Resolved.show` carries it, so a server's own middleware (selenium-flow's, Hotline's) can
    > honour it in its own `on_list_tools`.
    >
    > **Callers.** kubed-mcp's resource tools, selenium-flow (`HideApps`), Hotline (`cancel_task`).

## Controller rulings (2026-12-10)

Dr K approved the plan with every recommendation as written: "yes i approve".

- **Q1:** headless callers send `Hotline-Tasks: off` and answer with `send_message(task_id, inputs)`. Without it, a headless approval ends `canceled`.
- **Q2:** `hub.input_timeout` is 1800 s by default and at most 3000 s. A timed-out task ends `failed` ("no answer to its input in time; send again"), and n8n is not told.
- **Q3, Q4, Q7, Q8 and Q10:** as recommended.
- **Q5:** A2A breaks the same way: an `{inputs}` data part, and a text-only reply accepts every input.
- **Q6:** a follow-up on a working task is still refused in #100. It is filed as kubed-io/hotline#101.
- **Q9:** the form's `decline` answers every pending approval `false`; `cancel` re-asks.
- **Q11:** not built in #100. Filed as kubed-io/quick-mcp#208; `cancel_task` is listed by the existing standard.

**Amended later on 2026-12-10 (Dr K):**
- **Q1 is revised: a cancel on a task paused at an input dismisses it.** `tasks/cancel` on a task parked at an input leaves the A2A task `input_required`, with its pending inputs, and doesn't cancel it. Headless Claude Code auto-cancels at an input, and Hotline can't tell that from a deliberate `TaskStop`, because `tasks/cancel` carries no reason. Dr K: "letting it time out is fine".
  - A parked task ends by an answer (`send_message(task_id, inputs)`), by `cancel_task`, or by `hub.input_timeout`.
  - `tasks/cancel` on a working task, or on a mail wait, still cancels (Task 7).
  - So headless callers need no `Hotline-Tasks: off`.
- **The instructions and skill (Task 8) say:** if your client cancelled a task because it asked a question it couldn't show, read `a2a://tasks/{task_id}` and answer with `send_message(task_id, inputs)`.
- **A resumed task's result says what the person answered (Task 6),** so the model sees the decision as well as the agent's reply.
- **Task 8 also sweeps** BCK-30 (`backends.md`) and RSB-7 (`responses-binding.md`), which still name `decision`, and MCP-20's 740/788-character figures.
- **MCP-9 as batch A wrote it** stands: a send needs `message`, or `task_id` with `inputs`.

Execution: one implementer per batch, A to E, one commit per task. Opus builds B to D (the answer model, the surface, and path A). A, plus the docs in E, may go to Sonnet if the tasks are mechanical. Then an Opus final review, a fix wave, and a PR to main.

