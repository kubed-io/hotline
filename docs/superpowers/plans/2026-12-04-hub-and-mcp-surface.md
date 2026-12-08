# Hub and MCP Surface Implementation Plan

> **History.** Built `Hub`, the turns and the MCP front door: `list_agents`, `send_message`,
> `get_task`, both execution paths. SHIPPED in PR #37 (Epic 1, kubed-io/hotline#2, its #6). Its
> requirements are MCP-1 to MCP-22 and STA-5 to STA-14 in the wiki spec. A `reply` field of the task
> view is `message` (MCP-11, DOM-10), and a "peer" is a member. Hotline registers four tools,
> `check_inbox` being the fourth (MBR-7), and it serves no `agent://`: an agent's card is `card://`
> (MCP-19). **Do not execute: this plan is history.**

**Goal:** Join the records, the backends and the MCP front door, so that a caller can list agents, send one a message and get the reply or a task to poll, on either path. A turn runs as Docket work, or inside an MCP task's own execution, and any replica can cancel it (#6).

**Architecture:**
- `Hub` (`hub/hub.py`) is the only place with rules. Its flow is accept (validate, then create or answer), start (queue on Docket), run_turn (claim, send once, apply) and wait (on the bus).
- `Turns` resolves Docket only when it is used, because Docket exists only while the server serves.
- The MCP tools translate their arguments, call the hub through one `deliver()` and return a `TaskView`. They hold no rules.
- The visibility middleware shapes `tools/list` from a table keyed by mode, and runs before the tasks extension on `tools/call`.

**Tech Stack:**
- Python ≥ 3.11 and pydantic 2.
- `kubed-mcp[tasks,store]>=0.10.0,<0.11`:
  - `TasksComponent`, `Docket` and `heartbeat` from `kubed.mcp.tasks`;
  - `TaskConfig` from `kubed.mcp.protocol`;
  - `Store`/`StoreConflict` from `kubed.mcp.store`, and `Bus` from `kubed.mcp.bus`;
  - `request_values` from `kubed.mcp.request`.
- anyio, for cancel scopes and shielding.
- pytest with pytest-asyncio (`asyncio_mode = "auto"`), on the memory engine and, in CI, on Redis (the `engine` fixture).

**Spec:** this plan's Design section, plus the wiki rows pinned by this branch's `wiki` submodule:
- `wiki/superpowers/specs/state.md`: STA-5 to STA-15.
- `wiki/superpowers/specs/mcp-surface.md`: MCP-1 to MCP-22, within the scope below.
- `wiki/superpowers/specs/config.md`: CFG-5.
- `wiki/superpowers/specs/domain.md`: DOM-10.
- `wiki/superpowers/specs/backends.md`: the hub halves of BCK-15, BCK-17 and BCK-19.

Issue #6's notes are the approved draft spec: #2 ruled on 2026-12-04 at 21:25 UTC, and Dr K approved it. No draft spec file is on this branch, and this plan does not write a separate one. The Design below is those notes, checked against `issue-2` at `f823739` or later. What this plan adds to them is marked **Found** or **Decided**.

---

## Design

### Scope

- **In:**
  - STA-5 to STA-15, and CFG-5.
  - MCP-1 and MCP-2. MCP-3, except `check_inbox`. MCP-4, for `directory` and `off`.
  - MCP-5 to MCP-18. MCP-19, for `task://` only. MCP-20, for `directory` and `off`. MCP-21 and MCP-22.
  - DOM-10, and the hub halves of BCK-15, BCK-17 and BCK-19.
  - `Hub.list_tasks`, and #32's follow-up (a cancel after a failed background turn).
- **Out:**
  - MCP-23 to MCP-28, and the `agents` parts of MCP-4, MCP-11 and MCP-20, go to **#33**. Each `agents` branch here is `NotImplementedError("MCP-4, MCP-25: kubed-io/hotline#33")`.
  - `agent://` and the A2A routes go to #7. `agent://` isn't served in this PR: kubed-mcp's PLUG-72 reserves it for plugins (Task 1). Its blank stays, unregistered, renamed to `NotImplementedError("MCP-19, A2A-5: kubed-io/hotline#7")`, and #7 picks the card's scheme (`card://<namespace>/<name>` is a starting point). Ruled by the owner on #34, 2026-12-05: keep the skill, stop serving `agent://`.
  - `check_inbox` is Epic 2's.
  - The two-replica end-to-end run is #8's.

### Rulings this plan carries (parent, 2026-12-04)

1. The hub **replaces** `pending_inputs` with each `TurnResult`'s list. It never merges them.
2. A `progress` callback that raises is logged, and never fails the turn.
3. There is **no turn-level retry**: a failed turn is final.
4. #31's rules:
   - `get` and `wait` refuse another caller's task as `TaskNotFound`;
   - `accept` calls `require(agent)` before `context()`;
   - `accept` retries `StoreConflict` on create;
   - MCP-1 refuses `:`, whitespace and control characters.
5. Path A's runner key: Task 1 picks the branch and records it below. Either way, any replica can cancel a turn.

### Turns and keys

- `turn_key(task_id, n) = "turn:<task_id>:<n>"`. It is built already, and is path B's Docket key and `runner_key`.
- `cancel_topic(task_id) = "cancel:task:<task_id>"`. It lives in `hub/records.py`, beside `changed_topic`, and is used only in Branch 2.
- **Docket resolves only while serving.** **Found:** kubed-mcp 0.10 registers `Docket` with a recipe that raises "Docket resolves only while the server serves" outside the lifespan.
  - So `Turns` takes `docket: Callable[[], Awaitable[Docket]]`. `HubComponent` registers it as `mcp.singleton(Turns, lambda: Turns(lambda: mcp.resolve(Docket)))`, the same closure pattern as `BackendsComponent.build`.
  - `Hub`, `Turns` and every tool still resolve outside serving, and so do `/started` and the existing graph test.
- `Turns.enqueue(task_id, n)` is `(await docket()).add(work.turn, key=turn_key(task_id, n))(task_id, n)`. It imports `work` inside the method, because `work` imports `hub`. Docket ignores a key that exists already.
- `Turns.cancel(key)` is `(await docket()).cancel(key)`, which is best effort.

### The turn number and the request's message (**Decided**)

- **Every turn has exactly one user message.** That is the task's first message, or an answer.
- **The turn number of a user message** is its 1-based position among the record's `role == "user"` messages. `turn_of(record, message_id) -> int | None` gives it, and a new request's turn is that count after appending.
- **The message id comes from the request id.**
  - It is `"msg_" + <request id's hex>`, where the request id is path A's carried id (`tsk_<hex>`).
  - Otherwise it is `new_id("msg")`.
- **An answer's message** has `parts=[DataPart(data={"input_id": <id>, "decision": "approve"|"reject"}), TextPart(text=<message>)]`. The `TextPart` is there only when `message` is given.
- **A redelivered path A request** finds its own message by id, so it learns its turn without guessing. This settles Review Focus 2:
  - A redelivered new task finds the task under its carried id, at turn 1.
  - A redelivered answer finds its answer message.
  - `accept` returns either one unchanged, and `run_turn`'s claim and guard decide what happens.

### Context writes in `hub/records.py` (Dr K, 22:13)

"Context busy" exists so that one conversation runs one turn at a time. Two new `TaskRecords` methods make every context write a compare-and-set. Each is one `Store.update(context_key(...), fn, create=True, ttl=context_ttl)`, whose mutator is pure:
- **`claim_context(caller, agent, context_id, *, task_id, expected: str | None) -> bool`.** It writes `latest_task_id=task_id` and `updated_at=utc_now()`, and keeps `backend_cursor`, only when:
  - the stored record's `latest_task_id == expected`; or
  - nothing is stored and `expected is None` (a new context).

  Otherwise it returns `Store.KEEP`, and the method returns False. The method returns True when it wrote, or when the stored `latest_task_id` is already `task_id` (a redelivery).
- **`set_cursor(caller, agent, context_id, cursor, *, task_id) -> None`.** It sets `backend_cursor=cursor` and `updated_at`, and keeps `latest_task_id`. With nothing stored, it creates `ContextRecord(latest_task_id=task_id, backend_cursor=cursor, …)`.
- **`put_context` stays, but the hub never calls it.** **Found:** `tests/test_records.py` uses it to set up a context (lines 143 to 220), so deleting it would churn #4's tests for no gain. Its docstring gains: "A blind write, for setup. The hub writes a context only through `claim_context` and `set_cursor`."

### `Hub` (`hub/hub.py`)

`Hub(settings: HubSettings, directory: Directory, backends: BackendRegistry, records: TaskRecords, turns: Turns, bus: Bus)` keeps `self._running: dict[str, str]` (task id → runner) for `stop`.

`@dataclass(frozen=True) class Accepted: record: TaskRecord; turn: int`. The class goes in `hub/hub.py` and is exported from `hub/__init__.py`.

**`clamp_wait(w)` (MCP-10):** `default_wait` when `w is None`, otherwise `min(max(w, 0), max_wait)`.

**`accept(caller, request, *, task_id=None) -> Accepted` (MCP-9, STA-3, STA-10).** `task_id` is path A's carried id. For a new task it is the task's id; for an answer it names only the request's message. The checks, in this order (the texts are MCP-9's or **Decided**, and none quotes a header or a secret):

1. `card = await directory.require(request.to)`. Then `agent = canonical(request.to)`, and `shown = display(card.namespace, card.name)`.
2. With neither `message` nor `decision`: `InvalidRequest("send_message needs a message, or a decision with task_id.")`
3. With a `decision` and no `task_id`: `InvalidRequest("decision requires task_id for an input_required approval task.")`
4. **With `request.task_id`** (an answer, or a message sent to a task):
   - **Not found.** No record, `record.caller != caller` or `record.agent != agent` → `TaskNotFound(f"Task '{id}' not found.")`.
   - **Redelivered.** The request's message id is already in `record.messages` → return `Accepted(record, turn_of(...))` unchanged.
   - **Terminal or working** → `TaskNotAcceptingInput(f"Task '{id}' is {state} and takes no input. Send with context_id='{ctx}' to start a new turn.")`.
   - **`input_required` with no `decision`** → `DecisionRequired(f"Task '{id}' is waiting on input {ids}: answer it with decision.")`, where `ids` is the pending `input_id`s, comma-separated.
   - **Which input the decision answers:**
     - With no `input_id` and one input pending, the decision answers that one.
     - With an `input_id` that isn't pending, or none while several are pending: `InvalidRequest(f"Task '{id}' has pending inputs {ids}: pass input_id, one of them.")`.
   - **The write.** One `records.update`: while the record is still `input_required`, set `state=working` and `status_message=None`, and append the answer message.
     - A change that finds another state raises `TaskNotAcceptingInput`, with the text above.
     - The write also requires the answered input to be still pending. A change that finds it isn't refuses with the `InvalidRequest` above, which lists the record's current pending ids.
     - It returns `Accepted(updated, turn)`.
5. **A new task:**
   - **A carried id that exists.** With `task_id` set and a record under it, it returns `Accepted(record, 1)`, after the caller check. This check comes before the context check, because the task is its own context's latest.
   - **The ids.** `new = task_id or new_id("tsk")`; `context_id = request.context_id or new_id("ctx")`.
   - **Continuing a context.** With `request.context_id` set:
     - `ctx = records.context(caller, agent, context_id)`. None → `ContextNotFound(f"Context '{c}' not found for agent '{shown}'; omit context_id to start a new conversation.")`.
     - `busy(ctx, own=new)`, below, gives a task → `ContextBusy(f"Context '{c}' is busy with task '{t}' ({state}); poll or answer it first.")`.
   - **The claim (Dr K, 22:13).** `claimed = await records.claim_context(caller, agent, context_id, task_id=new, expected=ctx.latest_task_id if ctx else None)`. It comes **before** the task is created, so a loser leaves no task behind.
     - A lost claim re-reads the context and makes the two checks above again. The loser gets the `ContextBusy` (or `ContextNotFound`) it would have got a moment later.
     - When the re-check passes anyway, `accept` raises `ContextBusy` naming the context's `latest_task_id` with state `submitted`. That case is a third sender's claim that hasn't created its task yet.
   - **The record.** `TaskRecord(task_id=new, context_id=context_id, agent=agent, caller=caller, state=submitted, turn=0, messages=[user message], backend_state=…, created_at=updated_at=utc_now())`.
     - `backend_state` is `{"cursor": ctx.backend_cursor}` when the context has a cursor (BCK-19), and `{}` otherwise.
   - **The write.** `records.create`, retried up to 3 times on `StoreConflict`.
   - It returns `Accepted(stored, 1)`.

**`busy(ctx, *, own: str) -> tuple[str, TaskState] | None`** is a private helper of `Hub`, and **Decided**. Its result is the task that keeps the context busy, with its state:
- `latest = records.get(ctx.latest_task_id)`.
- A latest task that is `submitted`, `working` or `input_required` → `(latest.task_id, latest.state)`.
- **No latest record, with `ctx.updated_at` under `CLAIM_GRACE` (10 seconds) old** → `(ctx.latest_task_id, submitted)`. That is a claim whose task is still being created.
  - Without this, a racer that reads the context between the winner's claim and its create would find no task and claim over it.
  - A sender that died between the claim and the create blocks the context for at most 10 seconds.
  - A redelivered path A request gets past it either way:
    - when the task was created, its carried id finds its own record first;
    - when it wasn't, `busy` is given the request's own id (`busy(ctx, own=new)`), and a `latest_task_id` equal to `own` is never busy. The claim then gives True (`claim_context`'s redelivery case).
- Otherwise → None.

`CLAIM_GRACE = 10.0` is a module constant in `hub/hub.py`.

**`start(task_id, turn) -> str` (STA-7):** returns `await turns.enqueue(task_id, turn)`.

**`run_turn(task_id, number, *, runner, progress=None) -> TaskRecord` (STA-9, STA-11, BCK-15, BCK-17, BCK-19, #32).** `progress` is the caller's optional `Progress`, which path A and path B use for the heartbeat.

1. **Claim.** This is one `records.update`. The change leaves the record as it is (and nothing is sent) when:
   - the record is terminal; or
   - a later user message exists (this turn was answered), so a stale runner of an earlier turn never resends it (STA-9); or
   - `runner_key` is neither None nor `runner` (another runner holds it); or
   - `record.turn >= number` and the state isn't `working` (this turn is done already).

   Otherwise it sets `runner_key=runner`, `turn=number` and `state=working`. The task counts as claimed only when the returned record has `runner_key == runner`, `turn == number` and `state == working`. If it isn't claimed, `run_turn` returns the record.
2. **Guard (STA-11).** When the claimed record's `backend_state.get("sent_turn") == number`, the task is marked failed, and nothing is sent:
   - `state=failed`, `status_message="interrupted by a restart; send again"`, `runner_key=None`;
   - written only while the record is still `working` under `runner`.
3. **Mark sent.** One update sets `backend_state["sent_turn"] = number`, only while the record is `working` under `runner`. When that doesn't hold (a cancel came first), it returns the record and sends nothing. **Changed (final review):** it also writes nothing when `sent_turn` is `number` already (a duplicate under the same key marked first), and a runner whose mark didn't write sends nothing.
4. **Send.** `namespace, name = address(record.agent)`, then `line = await backends.line(name, namespace)` (`line` takes the name first). The turn's input is user message number `number`:
   - **An answer** (a `DataPart` with `decision`) calls `line.answer(task, input_id, decision == "approve", text or None, progress=p)`.
   - **Otherwise** it calls `line.send(task, text, progress=p)`.
   - **Failures.** `UnknownInputError` becomes `TurnResult(state=failed, status_message="that input is no longer pending; send again")`. Any other `Exception` is logged with its traceback, redacted with the agent's secrets (CFG-2), and becomes `TurnResult(state=failed, status_message=f"the agent's backend failed ({type(exc).__name__})")` (MCP-22).
5. **Context (BCK-17/19), before Apply:** Apply makes the task terminal, which frees the context, so a send in between would copy the previous cursor.
   - `result.forget_context` → `records.forget_context(caller, agent, context_id)`.
   - Otherwise, when `result.cursor is not None`, it calls `records.set_cursor(caller, agent, context_id, result.cursor, task_id=task_id)`. That is a compare-and-set that changes only `backend_cursor`, so it never undoes a newer task's claim.
6. **Apply.** One update, only while the record is `working` under `runner`; otherwise a cancel won, and it writes nothing. It sets:
   - `state=result.state`;
   - `messages += [result.message]` when there is one;
   - `artifacts += result.artifacts`;
   - `pending_inputs = result.pending_inputs`, **replaced**;
   - `status_message = redact(result.status_message, secrets_of(line.agent))`, when there is one;
   - `backend_state = result.backend_state` without `sent_turn`;
   - `runner_key=None`.
7. **#32's follow-up.** A `failed` result whose `backend_state` has a `response_id` gets one `line.cancel(applied)`, in `try/except Exception` with a log line.
   - **Found:** `openai_responses` already cancelled in `_exchange`, so it receives a second `/cancel`. That is harmless and best effort.
   - The hub's call is for third-party backends. AGENTS.md's `_exchange` invariant is about the backend's own code and is not touched.
8. **Cancellation (STA-13, MCP-17).** Steps 3 to 7 run under `try … except anyio.get_cancelled_exc_class()`. On cancellation, inside `anyio.CancelScope(shield=True)`:
   - one update sets `state=cancelled` unless terminal, and clears `runner_key` when it equals `runner`;
   - then a best-effort `line.cancel(task)`;
   - then it re-raises.
9. **Progress.** The backend gets `p(text)`, which:
   - **Changed (final review):** acts at most once per `hub.poll_interval` per turn, by the module's `monotonic` clock. A text inside the interval is dropped (Apply overwrites the status), and the text it acts on is redacted only then;
   - calls `records.progress(task_id, redact(text, secrets))`;
   - then calls `progress(text)` when given, under the same throttle;
   - wraps each call in `try/except Exception` with `logger.warning` (ruling 2).
10. **`self._running`.** `self._running[task_id] = runner` from the claim until a `finally` pops it.

**`send(caller, request, *, wait=None, accepted=None) -> TaskRecord` (MCP-13):**
- It runs `a = await accept(...)`, calls `accepted(a.record)` when given (the heartbeat's message reads the id from it), then `await start(a.record.task_id, a.turn)`.
- **Changed (final review):** when `start` raises, one best-effort update fails the task (`"the turn couldn't be queued; send again"`) while it isn't terminal and has no `runner_key`, so its context isn't left busy, and the original error is re-raised. `refusals()` turns it into a fixed tool error that names no host.
- It waits until the task is settled (terminal or `input_required`) or `clamp_wait(wait)` runs out, calling `records.wait(..., after=<the version it last saw>)` in a loop. **Found (Task 5):** a single wait wakes on the claim's own write, and would return `working` at once.
- A task still `working` is returned as it is.

**`get(caller, task_id)` (MCP-18):** a missing record, or `record.caller != caller`, raises `TaskNotFound(f"Task '{task_id}' not found.")`.

**`wait(caller, task_id, *, after=None, timeout)` (STA-5):** `record = await get(...)`, then `records.wait(task_id, after=record.version if after is None else after, timeout=timeout)`.

**`cancel(caller, task_id)` (STA-13):**
1. `get(...)` first.
2. One update that, unless the task is terminal, sets `state=cancelled` and `status_message="cancelled by the caller"`. It keeps `runner_key` (the runner clears it) and records the `runner_key` it saw. A terminal task raises `TaskNotCancelable(f"Task '{task_id}' is already {state}.")`.
3. Then it reaches the runner:
   - a `runner_key` starting `mcp:` → `bus.publish(cancel_topic(task_id), runner_key)` (Branch 2 only);
   - any other `runner_key` → `turns.cancel(runner_key)`;
   - no runner → a best-effort `line.cancel(record)`.
4. A turn queued but not yet claimed needs nothing more, because its claim sees `cancelled`.

**`list_tasks(caller, query)`:** `records.list(caller, query)`.

**`stop()` (STA-14):** for each `(task_id, runner)` in `self._running`:
- an update that, while the task is `working` under `runner`, sets `state=failed`, `status_message="the server stopped; send again"` and `runner_key=None`;
- then a best-effort `line.cancel`.

Queued turns stay on Docket. The drain then cancels the running turns, and their shielded cleanup finds the tasks terminal.

**`secrets_of(config: BaseModel) -> list[str]`** goes in `backends/sanitize.py`. It returns every `SecretStr` value in the model, walking nested models, lists and dicts. That is the hub's BCK-15 half, for every backend.

### Path A, path B and the runner key (MCP-12 to MCP-17, STA-7, STA-10)

- **`send_message`** is registered with `task=TaskConfig(mode="optional", poll_interval=<HubSettings.poll_interval>)`. `tools.register` reads the setting through `mcp`'s loaded config (Task 7 settles how).
- **`deliver(hub, caller, ctx, request, *, wait_seconds, via) -> TaskView`**, in `mcp/tools.py`, is `send_message`'s whole body. An agent tool (#33) will call it with its own name as `via` and a bound `to`.
  - **Path A** (the call runs as an MCP task, detected by Task 1's `in_task(ctx)`):
    - `request_id = carried_task() or new_id("tsk")`. On stdio there is no carry, so the id is minted here; a single process redelivers nothing.
    - `runner` is `"mcp:" + request_id` (Branch 2, per Task 1's findings).
    - Inside `heartbeat(ctx, every=5, message=<callable>)`, it runs `a = await hub.accept(caller.agent, request, task_id=request_id)`, then `record = await hub.run_turn(a.record.task_id, a.turn, runner=runner)`. **Changed (final review):** it passes no `progress`: a backend step never beats, so the heartbeat's 5-second report, with MCP-14's text, is the MCP task's only status.
    - While `record.state == working` (another runner held it), it loops `record = await hub.wait(caller.agent, id, after=record.version, timeout=hub.settings.max_wait)`. Path A has no foreground cap.
    - It never enqueues (QUE-10).
  - **Path B:** inside the heartbeat, `record = await hub.send(caller.agent, request, wait=wait_seconds, accepted=<sets the id>)`.
  - **The heartbeat's message** is a callable that reads `f"{shown} ({task_id or '…'}) working..."` (MCP-14).
  - **It returns** `TaskView.of(record, via=via)`. When path B's record is still `working`, `status_message` is `f"Still working; call get_task(task_id='{id}') to poll for completion."` (MCP-13).
- **`carried(request) -> Mapping[str, str | None]`**, in `caller.py`: `{"hotline-carried-agent": caller_of(request).agent, "hotline-carried-task": new_id("tsk")}`. kubed-mcp's carry overwrites any client-sent values (MCP-16).
- **`carried_task() -> str | None`:** the snapshotted `hotline-carried-task` on a worker, and None otherwise.
- **Runner key, the fork.** Task 1 settled it: **Branch 2** (see "Task 1 findings").
  - ~~Branch 1, the key is readable.~~ *Not taken:* kubed-mcp 0.10 and FastMCP 4.2.7's `Context` expose no public reader of the execution's Docket key.
  - **Branch 2, the key is not readable.** `runner_key = "mcp:" + request_id`. The carried id is in the snapshot, so it is stable across a redelivery, an answer's included.
    - `run_turn`, for an `mcp:` runner, opens `bus.listen(cancel_topic(task_id))` **before the claim**. It runs steps 3 to 7 in a task group with a listener, and a message on the topic cancels that scope.
    - The turn then ends through step 8's cleanup, but `run_turn` returns the cancelled record instead of re-raising: the cancel came from the hub, not from the execution.
    - `Hub.cancel` publishes for `mcp:` keys.
  - **Either way, a test cancels a path A turn from a second `Hub`** on the same store and bus (Task 6).
- **MCP-15:** `input_required` ends the call or task leg, and `deliver` returns it with its pending inputs.
- **MCP-17:** `tasks/cancel` cancels the execution, and step 8's shielded cleanup marks the task cancelled.

### Caller (MCP-1, MCP-2, MCP-16)

- **The model.** `Caller(agent: str = "anonymous", tasks: Literal["auto", "off"] = "auto", tools: Literal["directory", "agents", "off"] = "directory")`.
- **`caller_of(request=None, *, default=ANONYMOUS)`.** A header beats a query parameter, and values are stripped. It refuses with `InvalidRequest`, naming the header and never the value:
  - `agent` that doesn't match `^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$`, which also refuses `:`, whitespace and control characters: `"Hotline-Agent must be a slug: lowercase letters, digits and hyphens, at most 64 characters."`
  - `tasks` outside its two values: `"Hotline-Tasks must be auto or off."`
  - `tools` outside its three values: `"Hotline-Tools must be directory, agents or off."`
- **On a worker** (Task 1's `on_worker()`), `agent` is the snapshotted `hotline-carried-agent`. On a live request, `hotline-carried-*` is ignored.
- **Off HTTP** (stdio, the wiki generator), every value is its default.
- `Hotline-Agents` is #33's, and isn't read here.

### Visibility, instructions, views, resources, skill

- **`HotlineVisibility.on_list_tools` (MCP-4).**
  - With no request, it lists the three tools.
  - Otherwise it reads `caller_of()` and calls `LISTINGS[caller.tools](names, tasks_client)`:
    - `"directory"`: every tool, minus `get_task` when the client declares `io.modelcontextprotocol/tasks` and `caller.tasks == "auto"`;
    - `"off"`: nothing;
    - `"agents"`: the #33 blank.
  - It filters `call_next`'s result by name.
- **`on_call_tool`.** Step 1 is `context = _rewrite(context)` (identity here; #33 maps an agent tool to `send_message`). Step 2: with `caller.tasks == "off"`, it removes the per-request tasks setting from the field Task 1 names (MCP-5). Both run before the tasks extension (Task 1 finds the order, Task 2 places the components, Task 8 pins it).
- **Instructions (MCP-20)** come from `INSTRUCTIONS[caller.tools](caller)`, under 800 characters:
  - `directory` names the caller and `list_agents`/`send_message`, with one line each on `context_id`, approvals and `get_task`;
  - `off` reads only `"Hotline is driven by a plugin in this session; it calls its tools itself."`;
  - `agents` is the #33 blank.
- **`TaskView.of(record, *, via="send_message")` (MCP-11, DOM-10):**
  - `agent` is `display(*address(record.agent))`.
  - `reply` is `"".join` of the text parts of the latest `role == "agent"` message, or None.
  - It never shows `backend_state`.
  - In `input_required`, `status_message` is `f"Waiting for approval: call send_message(to='{agent}', task_id='{id}', decision='approve'|'reject')."` for `via == "send_message"`, and `f"Waiting for approval: call {via}(task_id='{id}', decision='approve'|'reject')."` otherwise.
- **`task://{task_id}` (MCP-19):** `(await hub.get(caller.agent, task_id)).model_dump(mode="json", exclude={"backend_state"})`. `TaskNotFound` is raised as the not-found error kubed-mcp gives resources (Task 1 names it), with the same text.
- **MCP-21:** `kubed/hotline/plugin/skills/hotline/SKILL.md`, added with `mcp.add_plugin(<that plugin directory>)` in `McpComponent`, and served at `skill://hotline/hotline/SKILL.md`. It ships as package data (`"kubed.hotline" = ["py.typed", "plugin/**/*"]`).
  - `McpComponent` no longer registers `agent://{name}`: with a plugin, kubed-mcp's PLUG-72 reserves `agent://` for plugins (Task 1), so #7 serves the card under another scheme.
- **MCP-22:** every refusal goes through `refusals()`. A backend failure is a `failed` task returned, never a tool error.
  - A raw `StoreConflict` that outlasts kubed-mcp's retries (`Hub.accept`) is mapped by `refusals()` to the tool error `"Hotline's store is busy; send again."`; its text names a key, so neither the error nor the log quotes it.

### Wiring (CFG-5, STA-8, STA-12, STA-14)

- `main.components()` gains `TasksComponent(concurrency=20, work=WORK, before_drain=(stop_hub,), carry=carried)`, **last**, after `McpComponent`, so `HotlineVisibility` runs before `_Carry` (Task 1). Every component's middleware is before the tasks extension wherever it sits.
- `hub/work.py` gains `async def stop_hub(hub: Inject[Hub]) -> None: await hub.stop()`.
- `HubComponent` drops `register_awaited`, and `kubed/hotline/upstream/state.py` is deleted. `upstream/` keeps only `routes.py`, which is #7's.
- No config section is added, so `generated/` is unchanged (`--check`).

### Task 1 findings

Probed on kubed-mcp 0.10.0, FastMCP and fastmcp-tasks 4.2.7, pydocket 0.33.2. Each line has a pin in `tests/test_upstream_pins.py`, except those marked *(observed)*: seen at runtime or in the source, and not pinned.

- **Runner key: Branch 2.** No public `kubed.mcp` name and no public `Context` attribute gives the execution's Docket key (`test_a_task_tool_body_has_no_public_execution_key`).
  - *(observed)* It is read only through `docket.dependencies.current_execution` or fastmcp-tasks' private helpers.
  - `ctx.task_id` is public, but it is the MCP task id (`TSK-…`), not the Docket key; the pin checks it holds no `:`.
  - *(observed)* The key's shape is `anon:<task id>:tool:tool%3A<name>%40` (`auth:<scope>:…` when authenticated), plus `#leg<n>` on a re-entered leg (`fastmcp_tasks/keys.py`).
  - *(observed)* `ctx.task_id` is stable across legs: the worker's `Context` takes it from the key with the leg stripped (`fastmcp_tasks/context.py`, `get_task_context`, `make_task_context`).
- **`in_task(ctx)`** is `ctx.is_background_task`, a public FastMCP `Context` property. It is True only in the worker's run of a tasked call (`test_in_task_is_true_only_in_a_task_execution`).
- **`on_worker()`** is `WORKER.get() is not None`, with `from kubed.mcp.container import WORKER`. `TasksComponent` sets it for the Docket worker's task and resets it before serving, so a request handler never sees it.
  - It is a public name of kubed-mcp's `container` module, though no `__all__` lists it. `kubed.mcp.tasks` and `kubed.mcp.inject` import it from there.
  - Pinned by `test_on_worker_is_false_in_a_request_handler`.
- **Middleware order.** FastMCP composes every extension's `intercept_tool_call` inside the whole middleware chain (`fastmcp/server/server.py` 1710–1726, `_compose_tool_call_interceptors`). So any component's middleware runs before the tasks extension, wherever its component sits (`test_a_middleware_added_by_a_component_sees_tools_call_before_the_tasks_extension`).
  - A component's middleware goes in at its component's position, after kubed-mcp's built-ins. `TasksComponent(carry=…)` adds `_Carry` at its own position (`test_a_component_middleware_goes_in_at_its_components_position`, both orders).
  - **Put `TasksComponent` after `McpComponent`** (last in `components()`). Then `HotlineVisibility` runs before `_Carry` (`test_a_component_middleware_goes_in_at_its_components_position`).
  - This order matters: `_Carry` turns any exception from `carry`, `caller_of`'s `InvalidRequest` included, into `MCPError(INTERNAL_ERROR, "the request's carried values failed")` (`test_a_carry_that_raises_fails_the_call_as_an_internal_error`). With `HotlineVisibility` first, a bad `Hotline-Agent` is refused with its own text (Task 8 pins this).
- **The field MCP-5 strips** is `context.fastmcp_context.request_context.meta[types.CLIENT_CAPABILITIES_META_KEY]["extensions"]["io.modelcontextprotocol/tasks"]`, where `from kubed.mcp.protocol import types`.
  - *(observed)* `request_context.meta` is a mutable dict, a shallow copy of the request's `_meta` (`fastmcp/server/dependencies.py`, `_lift_meta`). The extension reads it through `ctx.client_extension_settings(...)` at the interceptor.
  - Replace the nested dicts with copies that lack the entry; don't edit the shared nested dicts in place. The call then runs in the foreground.
  - `context.message.meta` is *not* the field: FastMCP rebuilds the message with only its version meta.
  - Pinned by `test_the_tasks_setting_lives_at_the_request_contexts_meta`.
- **Where a client's declared extensions are read:** `ctx.client_extension_settings(TasksExtension.identifier) is not None`, with `from kubed.mcp.protocol import TasksExtension` (`identifier == "io.modelcontextprotocol/tasks"`).
  - It reads the per-request `_meta`, which is what the extension itself checks, and it works in `on_list_tools` too.
  - `ctx.client_supports_extension(...)` reads the session's capabilities instead, and stays True after MCP-5's strip (`test_the_tasks_setting_lives_at_the_request_contexts_meta`).
  - Pinned by `test_a_clients_declared_extensions_are_read_per_request`.
- **The in-process client** is `fastmcp.Client(mcp.server)`. Built with a `TasksComponent`, it runs the lifespan with a real Docket on `memory://`, and `await mcp.resolve(Docket)` works inside it. kubed-mcp offers no client, so a test imports `fastmcp.Client` directly.
  - `client.call_tool` runs a tasked call to completion transparently.
  - For the handle, use `from fastmcp_tasks.client import call_tool_task`. `task = await call_tool_task(client, name, args)` gives `task.task_id` and `await task.result()` (pinned), and `task.status()` and `task.cancel()` (`tasks/cancel`) *(observed, in `fastmcp_tasks/client.py`)*.
  - There is no `call_tool(..., task=True)`, and no `tasks/result` method: the methods are `tasks/get`, `tasks/update` and `tasks/cancel`. Task 7's path A tests use `call_tool_task` (`test_the_task_methods_are_get_update_and_cancel`).
  - `call_tool_task` raises `ToolError` ("did not run as a task") when the server runs the call in the foreground, as under MCP-5 (`test_the_tasks_setting_lives_at_the_request_contexts_meta`).
  - A 2026-07-28 `tools/list` carries no `execution`: only a legacy-era listing (`Client(mcp.server, mode="legacy")`) shows `execution.taskSupport`. The tool's own `task_config.mode` holds it (`test_task_support_is_listed_only_on_the_legacy_era`).
  - The in-memory transport has no HTTP request, so there is no carry. For a carried value, serve `mcp.server.http_app()` under `asgi.router.lifespan_context(asgi)`, through `StreamableHttpTransport("http://test/mcp", httpx_client_factory=…)` over `httpx2.ASGITransport`. It binds no port.
  - Pinned by `test_the_in_process_client_runs_the_lifespan_and_a_real_docket`.
- **The carry.** On the worker, `request_values()` (`kubed.mcp.request`) returns `({}, <snapshotted headers>)`. The headers hold what `carry` wrote, and never the client's value under that name; a `None` value removes the header (`test_a_task_body_reads_the_carried_values_not_the_clients`).
  - Off HTTP it is `None`, so `carried_task()` is None on stdio (`test_off_http_a_task_body_has_no_request_values`).
  - `_Carry` also writes on every live HTTP `tools/call`, tasked or not, so a live request does see `hotline-carried-*`. `caller_of` must ignore them unless `on_worker()` (`test_a_live_tools_call_sees_the_carried_values_too`).
- **`add_plugin`'s argument** is the plugin directory, the one holding `skills/`: `mcp.add_plugin(Path(__file__).parent / "plugin")`, a `str` or `PathLike`. It needs no `plugin.json`.
  - With no `namespace`, the namespace is the server's name, so the skill's URI is **`skill://hotline/hotline/SKILL.md`**. It adds no tool (`test_add_plugin_serves_a_skill_from_a_directory`).
  - **Conflict, ruled:** kubed-mcp's PLUG-72 reserves `prompt://`, `agent://` and `rule://` for plugins. On `create_app()` as it is before Task 8, which serves `agent://{name}`, `add_plugin` raises `PluginError("… the server has its own resource at agent://{name}, and prompt://, agent:// and rule:// are the plugins'")`. Registering `agent://…` after a plugin raises `ValueError`. Both are pinned by `test_add_plugin_is_refused_beside_hotlines_agent_resource`.
  - **Ruling:** MCP-21 stays in this PR, and Task 8 stops registering `agent://{name}` (its blank stays, for #7). #7 serves the card under another scheme.
- **The resource not-found error.** kubed-mcp's own (FastMCP's) is `MCPError(INVALID_PARAMS, "Resource not found: '<uri>'", data={"uri": <uri>})`, for an unknown URI.
  - From a resource body, raise `MCPError(INVALID_PARAMS, str(error), data={"uri": uri})`, matching FastMCP's own, with `from kubed.mcp.protocol import INVALID_PARAMS, MCPError`. It reaches the client with code -32602, the text as written and the `data` (`test_a_resource_keeps_its_not_found_text_only_as_an_mcp_error`, `test_an_unknown_uri_is_resource_not_found`).
  - A `kubed.mcp.NotFoundError` raised in a template's body is rewrapped as `INTERNAL_ERROR` "Error reading resource '<uri>': <text>", so don't use it (`test_a_resource_keeps_its_not_found_text_only_as_an_mcp_error`).
- **Also found:** `TaskConfig.poll_interval` (`kubed.mcp.protocol.TaskConfig`) is a `timedelta`, so Task 7 passes `timedelta(seconds=settings.poll_interval)` (`test_task_config_poll_interval_is_a_timedelta`).

## Global Constraints

- Python 3.11 floor, with no 3.12+ syntax. FastMCP and Docket are imported only through `kubed.mcp` (AGENTS.md rule 2).
- `kubed/` gets no `__init__.py`. Adding the non-Python `plugin/` directory adds a package-data entry, not a package.
- A blank is `NotImplementedError("<rows>: kubed-io/hotline#<n>")`. After this PR, `grep -rn NotImplementedError kubed/` shows only #33's `agents` branches and #7's.
- No refusal or `status_message` quotes a header value, a URL's userinfo or a token.
- Records are written only through `TaskRecords`, and every task and context write is `Store.update` (STA-2). No `Store.keys()`. A context the hub writes is a compare-and-set (`claim_context`, `set_cursor`).
- A race test on the memory engine takes the `racy` fixture.
- `ruff check .`, `pytest`, `python scripts/generate_wiki.py --check` and `python -m kubed.mcp.generate kubed.hotline.main:create_app --check` pass at the end of every task. The last is expected unchanged throughout.

## Review Focus

1. **A redelivered path A request, a new one or an answer, after the send.** It is never refused as `working`, never resent, and ends `failed` "interrupted by a restart; send again" (Task 5: `test_a_redelivered_answer_after_its_send_fails_without_resending`).
2. **A cancel racing a completion.** Whichever writes first wins. A result never overwrites `cancelled`, and a cancel after `completed` is `TaskNotCancelable` (Task 5: `test_a_result_after_a_cancel_leaves_it_cancelled`).
3. **Two runners claiming one task at once.** Exactly one sends (Task 5: `test_two_runners_one_send`, with `racy`).
4. **A third-party backend that raises, or leaks a token in `status_message`.** The task is `failed` with a safe text, and the tool returns it (Task 5: `test_a_raising_backend_fails_the_task_safely`).
5. **A bad `Hotline-Agent` (`a:b`, `"a b"`, `"a\x07"`, 65 characters).** It is refused naming the header, and the value is never echoed (Task 3: `test_a_bad_agent_is_refused_naming_the_header`).

---

### Task 1: Upstream probe, and recording the fork

**Files:**
- Create: `tests/test_upstream_pins.py`
- Modify: this plan's "Task 1 findings" section

**Interfaces:**
- Produces: the findings above, and one pinned test for each. Each later task takes its import and attribute names from here.

- [ ] **Step 1: Read the installed sources.**
  - kubed-mcp 0.10's `kubed/mcp/tasks.py`, `request.py`, `protocol.py` and `__init__.py`;
  - FastMCP's tasks extension, and how a `task=True` tool body is run on the worker;
  - pydocket's execution context.

  Answer each line of the findings. Branch 1 requires a public `kubed.mcp` name, or an attribute on FastMCP's `Context`.
- [ ] **Step 2: Write one pin test per finding.** Build each pin with `create_app` and a throwaway tool registered on it. For example:
  - `test_a_task_tool_body_reads_its_execution_key` (Branch 1), or `test_a_task_tool_body_has_no_public_execution_key` (Branch 2), which asserts that the public names are absent;
  - `test_in_task_is_true_only_in_a_task_execution`;
  - `test_on_worker_is_false_in_a_request_handler`;
  - `test_a_middleware_added_by_a_component_sees_tools_call_before_the_tasks_extension`;
  - `test_the_tasks_setting_lives_at_<field>`;
  - `test_add_plugin_serves_a_skill_from_a_directory`.
- [ ] **Step 3: Run them.** `pytest tests/test_upstream_pins.py -v`. Expected: PASS. A pin that can't pass is a finding: record what is true instead.
- [ ] **Step 4: Fill in "Task 1 findings"** with the branch, the exact imports, and the order in which `TasksComponent` must sit in `components()`. When it is Branch 1, strike Branch 2's bullets in Design and Task 6 Step 3 (and the reverse).
- [ ] **Step 5: Checks.** `ruff check .` and `pytest`. Both pass.
- [ ] **Step 6: Commit.** `test: pin kubed-mcp 0.10's task facts the hub relies on`

### Task 2: CFG-5, `Turns` on a lazy Docket, and the stand-in deleted

**Files:**
- Modify: `kubed/hotline/main.py`, `components.py`, `hub/turns.py`, `hub/work.py` and `hub/records.py` (`cancel_topic`)
- Delete: `kubed/hotline/upstream/state.py`
- Create: `tests/fakes.py` (`FakeDocket`)
- Test: `tests/test_turns.py`, `tests/test_skeleton.py`

**Interfaces:**
- Produces:
  - `Turns(docket: Callable[[], Awaitable[Docket]])`, with `enqueue(task_id: str, number: int) -> str` and `cancel(key: str) -> None`;
  - `cancel_topic(task_id: str) -> str`;
  - `work.stop_hub(hub: Inject[Hub]) -> None`;
  - `tests/fakes.py: FakeDocket`, with `added: list[tuple[str, tuple]]` and `cancelled: list[str]`. Its `add(fn, *, key)` returns a callable that records the call and, when given `run`, schedules `run(*args, key)` as an asyncio task kept by key. `cancel(key)` cancels that task.

- [ ] **Step 1: Write the failing tests.**
  - `test_enqueue_adds_the_turn_under_its_key`: with `mcp.override(Docket, fake)`, `await turns.enqueue("tsk_1", 2) == "turn:tsk_1:2"`, and `fake.added == [("turn:tsk_1:2", ("tsk_1", 2))]`.
  - `test_cancel_cancels_the_key`.
  - `test_turns_and_the_hub_resolve_outside_serving`: `await mcp.resolve(Hub)` succeeds, and `GET /started` is 200 on the `http` fixture.
  - `test_the_tasks_component_is_wired`: `components()` holds one `TasksComponent` with concurrency 20, `work == WORK`, `before_drain == (stop_hub,)` and `carry is carried`, at Task 1's position.
  - `test_cancel_topic`: `cancel_topic("tsk_1") == "cancel:task:tsk_1"`.
  - `test_the_docket_stand_in_is_gone`: `upstream/state.py` doesn't exist.
- [ ] **Step 2: Run them.** `pytest tests/test_turns.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement the wiring per Design.**
  - `carried` is needed by `main` now. Add it to `caller.py` as Design gives it; Task 3 adds its tests.
  - `stop_hub` raises nothing new: `Hub.stop` is still a blank until Task 6.
  - Update `test_skeleton.test_everything_the_container_builds_resolves`, which still resolves `Turns` and `Hub`.
- [ ] **Step 4: Run them.** `pytest tests/test_turns.py tests/test_skeleton.py tests/test_main.py -v`. Expected: PASS, including the test that `hotline schema` loads no FastMCP. If that test fails, `components()` imports `TasksComponent` and `WORK` inside the function body.
- [ ] **Step 5: Checks.** `ruff check .`, `pytest`, and `python -m kubed.mcp.generate kubed.hotline.main:create_app --check` (unchanged).
- [ ] **Step 6: Commit.** `feat: run the tasks component with the hub's work (CFG-5)`

### Task 3: The caller and the carried headers (MCP-1, MCP-2, MCP-16)

**Files:**
- Modify: `kubed/hotline/caller.py`
- Test: `tests/test_caller.py`, `tests/test_skeleton.py` (`test_the_caller_defaults_off_http` expects `tools="directory"`)

**Interfaces:**
- Produces: `Caller` per Design; `caller_of(request=None, *, default=ANONYMOUS) -> Caller`; `carried(request) -> Mapping[str, str | None]`; `carried_task() -> str | None`; `CARRIED_AGENT = "hotline-carried-agent"`; `CARRIED_TASK = "hotline-carried-task"`.

- [ ] **Step 1: Write the failing tests.** Build each request with `starlette.requests.Request` from a scope.
  - `test_a_header_beats_the_query`: header `Hotline-Agent: alice` with `?agent=bob` gives `alice`.
  - `test_defaults`: `Caller()` is `("anonymous", "auto", "directory")`.
  - `test_a_bad_agent_is_refused_naming_the_header` (Review Focus 5): it is parametrised over `"a:b"`, `"a b"`, `"a\x07"`, `"A"` and `"a" * 65`. Each raises `InvalidRequest` whose text contains `Hotline-Agent` and not the value.
  - `test_tasks_and_tools_values`: `tasks=maybe` → `"Hotline-Tasks must be auto or off."`; `tools=on` → `"Hotline-Tools must be directory, agents or off."`; `tools=agents` is accepted.
  - `test_a_live_request_ignores_carried_headers`: with `hotline-carried-agent: mallory` and no `Hotline-Agent`, the agent is `anonymous`.
  - `test_carried_overwrites_and_mints`: `carried(req)` gives the validated agent and a `tsk_` id, and two calls give two ids.
  - `test_a_worker_reads_the_carried_agent`: this uses Task 1's worker setup.
- [ ] **Step 2: Run them.** `pytest tests/test_caller.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement per Design.** Use `SLUG` from `backends.base` for the agent pattern.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Checks.** `ruff check .` and `pytest`.
- [ ] **Step 6: Commit.** `feat: validate the caller's headers and carry them to the worker`

### Task 4: `accept` with the context claim, `get`, `wait`, `list_tasks` and `clamp_wait`

**Files:**
- Modify: `kubed/hotline/hub/hub.py`, `hub/__init__.py` (export `Accepted`), `hub/records.py` (`claim_context`, `set_cursor`, and `put_context`'s docstring)
- Modify: `tests/fakes.py` (add `Scripted`, beside Task 2's `FakeDocket`)
- Test: `tests/test_hub_accept.py`, `tests/test_records.py`

**Interfaces:**
- Consumes: `TaskRecords`, `Directory.require`, `Turns`.
- Produces:
  - `TaskRecords.claim_context(caller, agent, context_id, *, task_id, expected: str | None) -> bool`;
  - `TaskRecords.set_cursor(caller, agent, context_id, cursor: str, *, task_id: str) -> None`;
  - `CLAIM_GRACE = 10.0`, in `hub/hub.py`;
  - `Hub(settings, directory, backends, records, turns, bus)`;
  - `Accepted(record: TaskRecord, turn: int)`;
  - `accept(caller, request, *, task_id=None) -> Accepted`;
  - `turn_of(record: TaskRecord, message_id: str) -> int | None`;
  - `message_id_for(request_id: str | None) -> str`;
  - `clamp_wait`, `get`, `wait`, `list_tasks`.
  - `tests/fakes.py: Scripted`, a `Backend` whose constructor takes `results: list[TurnResult]`, `gate: asyncio.Event | None = None` and `raises: Exception | None = None`. It records `sent: list[str]` (text), `answered: list[tuple[str, bool, str | None]]` and `cancelled: list[str]` (task ids), and is installed with `app.override(OpenAIResponsesBackend, scripted)`.
  - A fixture `hub(app)`: the app's `Hub`, with `Scripted` and a `FakeDocket` installed.

- [ ] **Step 1: Write the failing tests** (`engine`-parametrised through `app`):
  - In `tests/test_records.py`:
    - `test_claim_context_creates_a_new_context`: `expected=None` on an absent key gives True, with `latest_task_id == "tsk_1"`.
    - `test_claim_context_moves_only_from_the_expected_task`: stored latest `tsk_1`. Claiming `tsk_2` with `expected="tsk_0"` gives False and leaves it unchanged. With `expected="tsk_1"` it gives True, and `backend_cursor` is kept.
    - `test_claim_context_is_true_for_its_own_task`: the stored latest is already `tsk_2`, so claiming `tsk_2` gives True (a redelivery).
    - `test_set_cursor_keeps_the_latest_task`: stored latest `tsk_2`. `set_cursor(..., "resp_9", task_id="tsk_1")` leaves `latest_task_id == "tsk_2"` and `backend_cursor == "resp_9"`.
  - `test_clamp_wait`: `None → 30.0`, `-1 → 0`, `500 → 90.0`, `12 → 12`.
  - `test_a_new_task_is_submitted_with_its_message`: `turn == 1`; the record is `submitted`, `turn=0`, with one user message whose text is the message; `agent == "default/assistant"`; the context's `latest_task_id` is the task.
  - `test_a_continued_context_seeds_the_cursor`: a context with `backend_cursor="resp_1"` gives a new task with `backend_state == {"cursor": "resp_1"}`.
  - One test for each MCP-9 refusal, asserting the exact text from Design:
    - an unknown agent, an offline agent (`reviewer`);
    - neither message nor decision; a decision without a task;
    - another caller's task, and a task of another agent (`Task 'tsk_x' not found.`);
    - a terminal task; a `working` task;
    - `input_required` without a decision;
    - two pending inputs without an `input_id`, and an `input_id` that isn't pending;
    - a missing context; a busy context.
  - `test_an_answer_makes_the_task_working_with_its_decision`: `turn == 2`, and the user message carries `DataPart(data={"input_id": "call-1", "decision": "approve"})`.
  - `test_a_redelivered_new_task_returns_the_record_unchanged`: `accept(..., task_id="tsk_<hex>")` twice gives one record, the same `version` and `turn == 1`.
  - `test_a_redelivered_answer_is_found_by_its_message`: the second `accept` of the same answer, with the task now `working`, returns `turn == 2` and doesn't refuse.
  - `test_accept_retries_a_store_conflict_on_create`: `records.create` is patched to raise `StoreConflict` once.
  - `test_two_sends_on_one_context_accept_exactly_one` (Dr K, 22:13; takes `racy`):
    - Set up a context whose latest task is `completed`.
    - `results = await asyncio.gather(*(hub.accept("alice", SendRequest(to="assistant", message=m, context_id=c)) for m in ("a", "b")), return_exceptions=True)`.
    - Exactly one is an `Accepted`. The other is a `ContextBusy` whose text names the winner's task id.
    - The context's `latest_task_id` is the winner's, and `records.list(...)` for that context holds the old task and the winner only: the loser left no task.
  - `test_a_claim_without_its_task_is_busy_within_the_grace`: a context claimed for `tsk_gone` (no record), `updated_at` now → `ContextBusy` naming `tsk_gone`, `submitted`.
  - `test_a_claim_without_its_task_is_free_after_the_grace`: the same with `updated_at` 11 seconds old → accepted.
  - `test_a_redelivery_whose_create_died_after_its_claim_is_accepted`: the context is claimed for the carried `tsk_<hex>`, with no record. `accept(..., task_id="tsk_<hex>", context_id=c)` creates it, with `turn == 1`.
  - `test_get_and_wait_refuse_another_callers_task`.
  - `test_wait_returns_on_a_change`: a write from another task wakes it well before its timeout.
  - `test_list_tasks_is_the_records_list`.
- [ ] **Step 2: Run them.** `pytest tests/test_hub_accept.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement per Design.** The sections are "Context writes in `hub/records.py`", "`Hub`" and "The turn number and the request's message".
  - Add `bus: Bus` to `Hub.__init__`, imported from `kubed.mcp.bus`.
  - The context is claimed before the task is created.
  - `busy()` compares `ctx.updated_at` with `utc_now()` by parsing both with `datetime.fromisoformat`. The `Z` suffix parses on 3.11.
- [ ] **Step 4: Run them.** Expected: PASS on memory; on Redis when `HOTLINE_TEST_REDIS_HOST` is set.
- [ ] **Step 5: Checks.** `ruff check .` and `pytest`.
- [ ] **Step 6: Commit.** `feat: accept a message or an answer per MCP-9, one turn per context`

### Task 5: `run_turn`, `start` and `send`

**Files:**
- Modify: `kubed/hotline/hub/hub.py`, `backends/sanitize.py` (`secrets_of`)
- Test: `tests/test_hub_turns.py`, `tests/test_backend_sanitize.py`

**Interfaces:**
- Consumes: Task 4's `Accepted`, `turn_of`, `Scripted` and `TaskRecords.set_cursor`; Task 2's `Turns` and `FakeDocket`.
- Produces:
  - `run_turn(task_id, number, *, runner, progress: Progress | None = None) -> TaskRecord`;
  - `start(task_id, turn) -> str`;
  - `send(caller, request, *, wait=None, accepted: Callable[[TaskRecord], None] | None = None) -> TaskRecord`;
  - `secrets_of(config: BaseModel) -> list[str]`.

- [ ] **Step 1: Write the failing tests:**
  - `test_secrets_of_finds_nested_secret_strs`: a config with `auth.token=SecretStr("sk-1")` gives `["sk-1"]`.
  - `test_a_turn_claims_sends_once_and_applies`: `Scripted([TurnResult(state=completed, message=agent_message("hi"), backend_state={"response_id": "r1"}, cursor="r1")])`. The result is `completed`, `runner_key is None`, `"sent_turn" not in backend_state`, `scripted.sent == ["hello"]`, and the context's `backend_cursor == "r1"`.
  - `test_pending_inputs_are_replaced`: a second `input_required` result with one input leaves exactly that one.
  - `test_status_message_is_redacted_for_any_backend`: a result's `"failed: https://u:p@x.example.com sk-1"` with token `sk-1` is stored as `"failed: https://***@x.example.com ***"`.
  - `test_forget_context_drops_the_context` (BCK-17/19): `records.context(...)` is None afterwards.
  - `test_a_failed_background_turn_is_cancelled_once`: a failed result with `backend_state={"response_id": "r1"}` gives `scripted.cancelled == [task_id]`, and a `cancel` that raises is swallowed.
  - `test_a_redelivered_turn_after_its_send_fails_without_resending` (STA-11): a record `working`, `runner_key=turn_key(id, 1)`, `backend_state={"sent_turn": 1}` ends `failed` with `"interrupted by a restart; send again"`, and `scripted.sent == []`.
  - `test_a_redelivered_answer_after_its_send_fails_without_resending` (Review Focus 1): the same for turn 2 of an answered task, reached through `accept` with the same request id.
  - `test_a_turn_not_yet_sent_is_sent` (`sent_turn` behind `turn`).
  - `test_a_done_turn_is_returned_unchanged` (a completed task, same `number`).
  - `test_two_runners_one_send` (Review Focus 3, `racy`): `gather(run_turn(id, 1, runner="a"), run_turn(id, 1, runner="b"))` gives `len(scripted.sent) == 1`.
  - `test_a_result_after_a_cancel_leaves_it_cancelled` (Review Focus 2): with a `gate`, the cancel's update is written while the turn is sending, then the gate opens; the state stays `cancelled`.
  - `test_cancelling_the_runner_marks_cancelled_and_cancels_the_backend`: the `run_turn` task is cancelled. The record is `cancelled`, `runner_key is None`, `scripted.cancelled == [id]`, and `CancelledError` propagates.
  - `test_a_raising_backend_fails_the_task_safely` (Review Focus 4): `raises=RuntimeError("https://u:p@h sk-1")` gives `failed` with `"the agent's backend failed (RuntimeError)"`.
  - `test_a_raising_progress_callback_is_logged`: the turn completes, and `caplog` has the warning.
  - `test_progress_sets_status_message_while_working`.
  - `test_send_returns_a_working_task_after_the_wait`: `wait=0.05`, with a gated backend; it returns `working`.
  - `test_send_returns_the_reply_in_time`: the `FakeDocket` is wired to run `hub.run_turn`.
- [ ] **Step 2: Run them.** `pytest tests/test_hub_turns.py tests/test_backend_sanitize.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement per Design**, steps 1 to 10 of `run_turn`. Each update's change is a pure function of the record it is given, because it may rerun.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Checks.** `ruff check .` and `pytest`.
- [ ] **Step 6: Commit.** `feat: run a turn once, claimed, and store its result`

### Task 6: `cancel`, `stop`, and cancel from any replica

**Files:**
- Modify: `kubed/hotline/hub/hub.py`
- Test: `tests/test_hub_cancel.py`

**Interfaces:**
- Consumes: Task 5's `run_turn`, and Task 2's `cancel_topic` and `FakeDocket`.
- Produces: `cancel(caller, task_id) -> TaskRecord` and `stop() -> None`. In Branch 2, also `run_turn`'s bus listener for `mcp:` runners.

- [ ] **Step 1: Write the failing tests:**
  - `test_cancel_a_terminal_task_is_refused`: `"Task 'tsk_…' is already completed."`
  - `test_cancel_another_callers_task_is_not_found`.
  - `test_cancel_reaches_a_docket_runner`: a record with `runner_key="turn:tsk_1:1"` gives `fake.cancelled == ["turn:tsk_1:1"]`.
  - `test_cancel_with_no_runner_cancels_the_backend`.
  - `test_a_second_hub_cancels_a_path_a_turn` (the fork's proof). Hub 2 is `Hub(...)`, built over the same app's `settings`, `directory`, `backends`, `records`, `turns` and `bus`: its own instance, the same store and bus.
    - **Branch 2 (taken):** hub 1 runs `run_turn(id, 1, runner="mcp:tsk_1")` against a gated backend. `await hub2.cancel(caller, id)` ends hub 1's call with a `cancelled` record (no exception), and `scripted.cancelled == [id]`.
    - ~~Branch 1~~ *Not taken (Task 1).*
  - `test_stop_fails_the_turns_running_here`: one running gated turn. After `await hub.stop()`, the record is `failed`, `"the server stopped; send again"`, and the backend got a cancel.
- [ ] **Step 2: Run them.** `pytest tests/test_hub_cancel.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement per Design.** Add the bus listener to `run_turn` (Branch 2, taken), opened before the claim.
- [ ] **Step 4: Run them.** Expected: PASS on memory and Redis.
- [ ] **Step 5: Checks.** `ruff check .` and `pytest`.
- [ ] **Step 6: Commit.** `feat: cancel a task from any replica, and fail ours on stop`

### Task 7: The view, `deliver`, path A and `get_task`

**Files:**
- Modify: `kubed/hotline/views.py`, `mcp/tools.py`
- Test: `tests/test_tools.py`, `tests/test_skeleton.py` (drop `test_a_blank_tool_fails_naming_its_issue`)

**Interfaces:**
- Consumes: Tasks 3 to 6.
- Produces:
  - `TaskView.of(record, *, via="send_message") -> TaskView`;
  - `deliver(hub: Hub, caller: Caller, ctx: Context, request: SendRequest, *, wait_seconds: float | None, via: str) -> TaskView`;
  - `STILL_WORKING = "Still working; call get_task(task_id='{task_id}') to poll for completion."`.

- [ ] **Step 1: Write the failing tests:**
  - `test_the_view_reply_is_the_latest_agent_text` (DOM-10): two text parts are joined; with no agent message it is None; `backend_state` is not a field.
  - `test_the_view_tells_how_to_answer`: in `input_required` with `via="send_message"` the text is exact; with `via="reviewer"` it is `"Waiting for approval: call reviewer(task_id='tsk_1', decision='approve'|'reject')."`.
  - `test_send_message_path_b_returns_the_reply`: `call_tool("send_message", {"to": "assistant", "message": "hi"})` with `Scripted` and a `FakeDocket` that runs the turn gives `structuredContent["reply"] == "hi back"`.
  - `test_send_message_path_b_still_working`: `wait_seconds=0.05`, gated; `status_message` is `STILL_WORKING` with the id.
  - `test_a_refusal_is_a_tool_error_with_its_text`: an unknown agent gives an error with MCP-9's text and no traceback.
  - `test_send_message_path_a_returns_a_task_and_its_result` (Task 1's in-process client, lifespan running, a real Docket): `task = await call_tool_task(client, "send_message", {...})` gives a task id, and `await task.result()` gives MCP-11's output. `Turns.enqueue` is patched to fail the test, so nothing is enqueued (QUE-10).
  - `test_path_a_input_required_ends_the_leg` (MCP-15).
  - `test_tasks_cancel_cancels_a_path_a_turn` (MCP-17): `await task.cancel()` (`tasks/cancel`); the record is `cancelled`, and the backend got a cancel.
  - `test_get_task_waits_after_the_version_it_read` (MCP-18): with `wait_seconds=1`, on a `working` task that is written 0.1 s later, it returns the new state in under 1 s.
  - `test_get_task_cancel`.
  - `test_send_message_declares_optional_task_support`: `(await mcp.get_tool("send_message")).task_config.mode == "optional"`. A 2026-07-28 `tools/list` carries no `execution`; only a legacy-era listing shows `execution.taskSupport` (Task 1).
- [ ] **Step 2: Run them.** `pytest tests/test_tools.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement per Design** ("Path A, path B and the runner key"). `send_message` builds the `SendRequest` and returns `await deliver(..., via="send_message")` inside `refusals()`. `get_task` reads with `hub.get`, then with `wait_seconds` calls `hub.wait(after=record.version, timeout=hub.clamp_wait(wait_seconds))`. Delete the two TODOs.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Checks.**
  - `ruff check .` and `pytest`.
  - `python scripts/generate_wiki.py`. Expected: `wiki/Tools.md` changes. Commit it, then run `--check`.
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`. Expected: unchanged.
- [ ] **Step 6: Commit.** `feat: send_message on both paths, and get_task waits for a change`

### Task 8: Visibility, instructions, `task://` and the skill

**Files:**
- Modify: `kubed/hotline/mcp/visibility.py`, `mcp/instructions.py`, `mcp/resources.py` (`agent://{name}` unregistered), `components.py` (`add_plugin`), `pyproject.toml` (package-data)
- Create: `kubed/hotline/plugin/skills/hotline/SKILL.md`
- Test: `tests/test_visibility.py`, `tests/test_skeleton.py` (`test_the_resource_templates` loses `agent://{name}`)

**Interfaces:**
- Consumes: Task 3's `Caller` and Task 7's view.
- Produces:
  - `LISTINGS: dict[str, Callable[[tuple[str, ...], bool], tuple[str, ...]]]`;
  - `INSTRUCTIONS: dict[str, Callable[[Caller], str]]`;
  - `_rewrite(context) -> context` (identity);
  - `task(task_id, hub, caller) -> dict[str, Any]`.

- [ ] **Step 1: Write the failing tests:**
  - `test_no_request_lists_three`.
  - `test_directory_lists_three`.
  - `test_off_lists_none_but_every_tool_still_runs`: with `Hotline-Tools: off`, `tools/list` is empty and `list_agents` still runs.
  - `test_a_tasks_client_is_not_shown_get_task`, and `test_a_tasks_client_with_tasks_off_is_shown_get_task`.
  - `test_agents_mode_is_the_33_blank`: the error names `kubed-io/hotline#33`.
  - `test_tasks_off_runs_path_b`: a tasks client (FastMCP's `Client` declares the extension in each request's `_meta`) with `Hotline-Tasks: off` gets a plain result: `call_tool_task(client, "send_message", {...})` raises `ToolError` ("did not run as a task") (MCP-5).
  - `test_visibility_runs_before_the_tasks_extension`: it pins the order and the field Task 1 found, and fails if FastMCP moves it.
  - `test_instructions_per_mode`: `directory` names the caller and both tools, in under 800 characters; `off` is the exact sentence.
  - `test_task_resource_hides_backend_state`, and `test_task_resource_is_not_found_for_another_caller`.
  - `test_the_hotline_skill_is_served`: `skill://hotline/hotline/SKILL.md` mentions `context_id`, `decision` and `get_task`.
  - `test_agent_uri_is_not_served_beside_the_plugin`: no resource or template is under `agent://`.
- [ ] **Step 2: Run them.** `pytest tests/test_visibility.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement per Design** ("Visibility, instructions, views, resources, skill").
  - The skill is about 40 lines:
    - reuse the `context_id` a reply returns;
    - answer `input_required` with `send_message(task_id, decision, input_id)`;
    - poll a working task with `get_task(wait_seconds=…)` instead of in a tight loop;
    - never resend a message after a timeout: poll its task.
  - Unregister `agent://{name}` in `resources.register`, then call `add_plugin`. The `agent()` blank stays, renamed to `NotImplementedError("MCP-19, A2A-5: kubed-io/hotline#7")`, its docstring saying PLUG-72 reserves `agent://` for plugins, so #7 serves the card under another scheme.
  - `tests/test_skeleton.py::test_the_resource_templates` loses `agent://{name}`.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Checks.** `ruff check .`, `pytest` (including `test_packaging`), `python scripts/generate_wiki.py --check` and the generator `--check`.
- [ ] **Step 6: Commit.** `feat: tool modes, instructions, task:// and the hotline skill`

### Task 9: Changelog, wiki and AGENTS.md

**Files:**
- Modify:
  - `CHANGELOG.md` (`[Unreleased]` only) and `AGENTS.md`;
  - `wiki/superpowers/specs/state.md`, `mcp-surface.md`, `config.md`, `domain.md` and `backends.md`;
  - `wiki/superpowers/plans/2026-12-03-skeleton.md`.

- [ ] **Step 1: CHANGELOG `[Unreleased]`.**
  - **Added:**
    - `send_message` delivers a message to a configured agent and returns its reply, or a task to poll with `get_task`; approvals are answered with `decision`.
    - MCP clients that support tasks get `send_message` as an MCP task, with progress every 5 seconds and `tasks/cancel`.
    - The `task://<task_id>` resource, and a bundled `hotline` skill.
    - `Hotline-Tools: directory | off` chooses whether the model sees Hotline's tools, and `Hotline-Tasks: off` keeps calls synchronous.
  - **Changed:**
    - The `hello-world` line drops "which answer 'not implemented' until Epic 1 lands".
    - A bad `Hotline-Agent`, `Hotline-Tasks` or `Hotline-Tools` value is refused, naming the header.
- [ ] **Step 2: AGENTS.md "Learned invariants"**, one bullet each:
  - A turn runs only as Docket work (`Turns.enqueue`), or inside path A's own execution. Never in a request handler (QUE-10).
  - `run_turn` claims before it sends, and writes a result only while the task is `working` under its runner, so a cancel that wrote first wins.
  - The hub replaces `pending_inputs` and never merges them.
  - The hub writes a context only through `claim_context`, a compare-and-set from the latest task it read, made before the task is created, and `set_cursor`. Never with `put_context`, which is a blind write for test setup.
  - An agent tool goes through `mcp/tools.py`'s `deliver()`.
  - Docket resolves only while serving: `Turns` resolves it per use, and nothing else takes `Docket` at construction.
  - Tests may import `fastmcp.Client`, `fastmcp.client.transports` and `fastmcp_tasks.client` directly, for the in-process client only: kubed-mcp ships no client. Production code still goes through `kubed.mcp`.
- [ ] **Step 3: Wiki.** The job commits these to the wiki's `issue-6` branch.
  - **Drop *(proposed)*** from STA-6 to STA-15, CFG-5, DOM-10, MCP-2, MCP-5 to MCP-10, MCP-12 to MCP-18, MCP-21, MCP-22 and BCK-15/17/19.
  - **Keep it on MCP-1, MCP-3, MCP-4, MCP-11, MCP-19 and MCP-20**, each with a one-line note naming the part #33 or #7 owns.
  - **MCP-19's note:** `agent://` is reserved by kubed-mcp's PLUG-72 in a server with a plugin, so its card URI moves to #7, which picks the scheme. `task://` is unchanged.
  - **STA-9:** the runner's key is path B's Docket key, or path A's `mcp:<request id>` (Task 1: Branch 2).
  - **STA-11:** a redelivered request finds its own message by id.
  - **The skeleton plan:** its four left-out items are marked built by #6.
- [ ] **Step 4: Checks.** `ruff check .`, `pytest`, `python scripts/generate_wiki.py --check`, and `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`. All pass; `grep -rn NotImplementedError kubed/` shows only #33's and #7's blanks.
- [ ] **Step 5: Commit.** `docs: changelog, invariants and spec rows for the hub and MCP surface`
