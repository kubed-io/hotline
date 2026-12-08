# A2A and Hub Loose Ends Implementation Plan

> **History.** Gave each door its own wording of the hub's refusals, stopped a path B hang-up from
> stranding a task, and ended waits on a closed bus. SHIPPED in PR #37 (Epic 1, kubed-io/hotline#2,
> its #42, closing #39). Its requirements are in MCP-22, A2A-1 to A2A-16 and STA-5 in the wiki spec.
> **Do not execute: this plan is history.**

**Goal:** Close #39's deferred gaps (#42). Each door words the hub's refusals in its own terms. A path B send whose caller hangs up before its turn is queued no longer strands its task. No wait spins on a closed bus: an A2A stream ends naming the task to poll, and a blocking send returns the task as it is. `historyLength` (streaming) and `statusTimestampAfter` (`ListTasks`) are honoured. A message to a finished task is -32004. The route test reads only operations.

**Architecture:**
- **The words, not the rules, move to the doors.** A `HotlineError` built with `worded(template, **values)` keeps its template. `str()` renders it in MCP's words, so MCP doesn't change. `a2a.errors.refusals` renders it in A2A's.
- **The rest are local fixes:**
  - `Hub.send` handles its own cancellation, shielded, as `Hub.abandon` does for path A;
  - `TaskRecords.wait` tells a closed bus from a wait that ran out;
  - two request fields reach the hub;
  - one new `TaskNotAcceptingInput` subclass;
  - one test helper.

**Tech Stack:**
- Python ≥ 3.11 and `kubed-mcp[tasks,store]>=0.10.2,<0.11` (`Store`, `Bus`, Docket).
- Tests: pytest with pytest-asyncio, the `engine` and `racy` fixtures, `tests/fakes.py`, `tests/a2a_client.py`, `tests/streaming_asgi.py`, and `a2a-sdk>=1.4,<2`.

**Spec:** #42 is a Bug. The debug agent's notes (in #42, with #2's rulings of 2026-12-06 20:34 folded in) stand for the spec. This plan's Design section is the record of what they settle. There is no draft spec on the branch, and this plan writes no separate spec file, following the earlier plans. The spec rows it amends are the wiki's `wiki/superpowers/specs/a2a.md` A2A-9, A2A-10 and A2A-13, on the wiki's `issue-42` branch. What the plan adds to the notes is marked **Found** (read in the code on `issue-2` after #44) or **Decided** (a choice the notes left open).

---

## Design

### Scope

- **In:** the notes' items 1 to 5 and 7. Item 6 is documentation only.
- **Out:**
  - **Item 6's code fix.** It needs a public stop signal from kubed-mcp, which is #2's upstream ask.
  - **MCP's texts.** They stay byte-identical, and so do MCP-9's wiki rows and every MCP test.
- **#8 changed nothing here (Found).** #44 left `hub/` and `a2a/` alone except `Hub.stop`'s docstring, so the notes' line references still hold.

### 1. Per-door wording (ruling: option a)

**The model (Decided),** in `kubed/hotline/domain/errors.py`:

```python
@dataclass(frozen=True)
class Words:
    """How a door names what a refusal mentions."""
    send: str          # the send operation
    task_id: str
    context_id: str
    input_id: str
    decision: str
    list_agents: str
    page_token: str
    given: str         # an argument with its value: "{name}" and "{value}"

@dataclass(frozen=True)
class Given:
    """A value shown with its argument's name: ``arg`` is a ``Words`` field."""
    arg: str
    value: str
```

- `MCP_WORDS = Words(send="send_message", task_id="task_id", context_id="context_id", input_id="input_id", decision="decision", list_agents="list_agents", page_token="page_token", given="{name}='{value}'")` lives in `domain/errors.py`, because `str()` uses it.
- `WORDS = Words(send="SendMessage", task_id="message.taskId", context_id="message.contextId", input_id="inputId", decision="a decision data part", list_agents="GET /agents", page_token="pageToken", given="{name} '{value}'")` lives in `kubed/hotline/a2a/errors.py`.
- **`HotlineError`:**
  - `HotlineError(text)` is unchanged: a plain text, the same on every door. Most refusals are like this, and many quote a client's id, which may hold `{`.
  - `@classmethod worded(cls, template: str, /, **values: str | Given) -> Self` builds the error.
    - Its `args[0]` is the MCP rendering, so `str()`, `repr` and logging need no change.
    - It keeps `template` and `values`.
  - `text_for(self, words: Words) -> str` returns the plain text, or the template rendered in `words`.
    - Rendering is `template.format_map({**asdict(words), **rendered})`, where each `Given` becomes `words.given.format(name=getattr(words, g.arg), value=g.value)`.
    - Values are substituted, never parsed, so a client's `{0}` or `{send}` reads as it is.
    - A template holds no literal brace.
- **The doors:**
  - `mcp/tools.py`'s `refusals` and `mcp/visibility.py` keep `str(refused)`, which is MCP's words.
  - `a2a/errors.py`'s `refusals` uses `refused.text_for(WORDS)`.

**The eight texts become templates (Found: these are all of them).** Each is a module constant next to its raise.

| Where | Constant | Template |
|---|---|---|
| `hub/hub.py:260` | `NO_MESSAGE` | `{send} needs a message, or a decision with {task_id}.` |
| `hub/hub.py:264` | `DECISION_NEEDS_TASK` | `{decision} requires {task_id} for an input_required approval task.` |
| `hub/hub.py:134` (`_no_input`) | `NO_INPUT` | `Task '{task}' is {state} and takes no input. Send with {context} to start a new turn.` (`context=Given("context_id", record.context_id)`) |
| `hub/hub.py:142` (`_not_pending`) | `NOT_ONE_PENDING` | `Task '{task}' has pending inputs {pending}: pass {input_id}, one of them.` |
| `hub/hub.py:288` | `ANSWER_WITH_DECISION` | `Task '{task}' is waiting on input {pending}: answer it with {decision}.` |
| `hub/hub.py:412` | `NO_CONTEXT` | `Context '{context}' not found for agent '{agent}'; omit {context_id} to start a new conversation.` |
| `hub/directory.py:143` | `UNKNOWN_AGENT` | `Unknown agent '{agent}'. {where}: {listed}. Call {list_agents} to inspect.` |
| `hub/records.py:83` | `NOT_OUR_TOKEN` | `{page_token} is not one this server issued` (no final period, as today) |

- **A2A renders them as, for example:**
  - "SendMessage needs a message, or a decision with message.taskId.";
  - "Context 'ctx_missing' not found for agent 'assistant'; omit message.contextId to start a new conversation.";
  - "Task 't' is completed and takes no input. Send with message.contextId 'c' to start a new turn.";
  - "pageToken is not one this server issued".
- **#35's split is already per door (Found):** `a2a/errors.py`'s `POLL_*` name `GetTask` and `mcp/tools.py`'s name `get_task`. It stays as it is.
- **Not flipped (Found):** `tests/test_a2a_cards.py:218` pins "Call list_agents to inspect." on the `card://` resource. That is MCP's door, so it stays.

### 2. A path B hang-up (accepted)

**Found:**
- `Hub.send` (`hub.py:809-849`) catches only `Exception` around `start`, so a cancellation skips `_unqueued`.
- A cancel landing inside `accept`'s write has the same effect: `_open`'s `create`, or `_answer`'s `take`, then nothing queued.

**Decided:**
- **`send` mints its id first.** It calls `request_id = new_id("tsk")` and `accept(..., task_id=request_id)`, as path A does with its carried id. Then even a cancel inside `accept` knows its task (`request.task_id or request_id`) and its own message (`message_id_for(request_id)`).
  - The cost is one extra `get` in `_open` per new path B task.
  - The message id keeps its shape (`msg_<hex>`).
- **One predicate, shared with `abandon`:** `_unsent(old: TaskRecord, message_id: str, runner: str | None) -> bool`. It holds when all of these do:
  - the state is `submitted` or `working`;
  - `old.runner_key in (None, runner)`;
  - the latest user message is `message_id`;
  - its turn isn't marked `sent_turn`.

  `abandon` calls it with its runner, so its behaviour is unchanged.
- **`_end_unrun(self, task_id: str, message_id: str, ending: dict[str, object], what: str) -> TaskRecord | None`:**
  - It writes `ending` only while `_unsent(old, message_id, None)` holds, which means no runner.
  - A failure is logged, redacted, and never raised.
  - It returns the task as written, or None.
  - `_unqueued(task_id, message_id)` becomes `_end_unrun(..., {"state": FAILED, "status_message": NOT_QUEUED}, ...)`.
- **`send`'s shape:**
  - `accept`, `accepted(...)` and `start` sit inside one `try`.
  - On `anyio.get_cancelled_exc_class()`: shielded, `_end_unrun(task, message_id, self._ended(), "a hung-up send's task wasn't ended")`, then re-raise. That gives cancelled with `cancelled by the caller`, or failed with `the server stopped; send again` while stopping.
  - On `Exception` from `start`: `_unqueued`, then re-raise, as today.
  - The wait loop after `start` is not covered. The turn is queued by then, and a client that hangs up during the wait leaves it running (A2A-10's "ends only the stream").
- **Why it is safe:**
  - If the enqueue landed anyway, the queued claim finds the task terminal and sends nothing (`_released` → the claim returns).
  - If a worker already claimed it, `runner_key` is set, so `_end_unrun` writes nothing and the turn runs on.

### 3. No wait spins on a closed bus (accepted; widened by Dr K)

**Found:**
- On a closed bus, kubed-mcp 0.10.2's `Bus.wait_for` returns None at once (`if self._closed: return None`, read in the installed source). Bus has no public `closed`.
- `records.wait` then re-reads the unchanged record, and `frames` yields a keep-alive and loops with no wait.
- **Two more loops spin the same way (Found in planning; added by Dr K, 2026-12-07 00:56):**
  - `Hub.send`'s wait after `start` loops until `hub.max_wait` runs out.
  - `mcp/tools.py`'s `deliver` path A redelivery wait (`while record.state == WORKING`) loops with no limit.

**Decided: one guard, in `TaskRecords.wait`, which all three loops go through.**
- It takes `started = monotonic()` before `Bus.wait_for`. A None from the bus in under half the `timeout`, with the record unchanged (same `version`, not settled), means the bus is closed: it raises `WatchStopped`.
- `WatchStopped(Exception)` lives in `domain/errors.py`. It is not a `HotlineError`, because it refuses nothing: "the bus closed under a wait, and no change will wake it again".
- `Hub.wait` lets it through. Each caller of a wait decides what it means:
  - **`frames`** logs one WARNING (`task %s: the bus closed under a stream; ending it`) and raises `A2AError(INTERNAL_ERROR, POLL_STOPPED.format(task_id=record.task_id))`, with `POLL_STOPPED = "Hotline stopped watching the task; poll GetTask with id '{task_id}'."` in `a2a/errors.py`. That error passes through `refusals` unchanged, and `rpc._events` sends it as the stream's last event (A2A-10). It is #35's wording: the task exists, so it names how to poll it.
  - **`Hub.send`** logs the same WARNING and returns the task as it is, as a wait that ran out does (MCP-13). MCP's caller gets `STILL_WORKING`; A2A's blocking `SendMessage` gets the working task.
  - **`deliver`'s redelivery wait** returns the task as it is, so its caller gets `STILL_WORKING` with the task to poll.
  - **Every other caller** of `Hub.wait` (`get_task`'s single wait, and any the Task 4 run finds by `grep -rn "\.wait(" kubed/`) returns the record as it read it, as a timeout does.
- A wait whose `timeout` is 0 never raises: half of nothing is nothing.

### 4. The two ignored fields (ruling: yes)

- **`historyLength` on the streaming send:**
  - `send_streaming_message` reads `configuration.historyLength` through `_history`, before `request_of`, as `send_message` does. A negative value is -32602 and creates no task.
  - It passes the value to `frames(..., history_length=...)`, which applies it to the first `task` frame only. Updates carry no history.
- **`statusTimestampAfter` on `ListTasks`:**
  - `wire.ListTasksRequest.status_timestamp_after: AwareDatetime | None = None`. A time with no zone fails pydantic and is -32602 through `_params`.
  - `TaskQuery.updated_after: AwareDatetime | None = None`.
  - `TaskRecords.list` keeps a record only when `datetime.fromisoformat(record.updated_at) >= query.updated_after`, in `matches`, before the sort and the page. So `total` and `totalSize` agree.
  - **`>=` (Found):** it matches a2a-sdk's `InMemoryTaskStore`, which keeps a task whose status timestamp is at or after the bound. `updated_at` is what `status.timestamp` shows (`a2a/mapping.py:122`).
- **`generated/`: Found that it doesn't change.** The OpenAPI document doesn't list `ListTasks`' params (`grep pageToken generated/` is empty). The generator's `--check` proves it.

### 5. -32004 for a finished task (ruling: terminal only)

- `class TaskTerminal(TaskNotAcceptingInput)` goes in `domain/errors.py`: "The task is terminal: it will never take input again." It is exported from `domain`.
- `_no_input(record)` builds `TaskTerminal` when `record.state in TERMINAL_STATES`, else `TaskNotAcceptingInput`. The template is the same (`NO_INPUT`), so MCP's text doesn't change.
- `CODES` gains `(TaskTerminal, UNSUPPORTED_OPERATION)` before `(TaskNotAcceptingInput, INVALID_PARAMS)`.
- **a2a-sdk agrees (Found):** its `DefaultRequestHandler` raises `UnsupportedOperationError` ("Task … is in terminal state") for a message to a terminal task.

### 6. Shutdown (ruling: document only)

- **The README already says it (Found):** "Set `server.graceful_timeout` short (`GRACEFUL_TIMEOUT`, 15 seconds by default)" came with #8. `generated/config.schema.json` confirms the default of 15.
- What's left is the A2A-10 row: open A2A streams end when `server.graceful_timeout` runs out, so operators set it short.

### 7. The 4xx test (accepted)

- `tests/test_routes.py` gains `missing_4xx(paths: dict) -> list[str]`. It returns `"<METHOD> <path>"` for each operation under the HTTP method keys (`get`, `put`, `post`, `delete`, `patch`, `options`, `head`, `trace`) whose `responses` has no 4xx code. Any other key under a path is skipped.
- `test_every_hotline_operation_documents_a_4xx` asserts `missing_4xx(ours) == []`, so the failure message lists the operations.

### Docs

- **CHANGELOG `[Unreleased]`:**
  - **Changed:**
    - "A2A errors name A2A's fields and methods (`message.contextId`, `inputId`, `SendMessage`, `GET /agents`, `pageToken`), never MCP's."
    - "A message to a finished task is A2A error -32004 (`UnsupportedOperationError`), as a2a-sdk answers; a task still running stays -32602."
  - **Added:** "`SendStreamingMessage` honours `configuration.historyLength`, and `ListTasks` filters by `statusTimestampAfter`."
- **AGENTS.md:**
  - The A2A bullet gains "and renders a refusal with `text_for(WORDS)`".
  - A new bullet: "**A hub text that names an argument or a tool is a template:** `HotlineError.worded(template, **values)` with `Words`' placeholders, never an f-string. `str()` is MCP's words, and each door renders its own (`a2a.errors.WORDS`). A client's id is a value, never part of the template."
  - A new bullet: "**A message to a terminal task is `TaskTerminal`** (-32004 on A2A). A `submitted` or `working` task stays `TaskNotAcceptingInput` (-32602)."
- **Wiki, on the wiki's `issue-42` branch, committed by the job, with the pointer moved:**
  - **A2A-9:**
    - "Refusals name A2A's fields and methods (`message.taskId`, `message.contextId`, `inputId`, `SendMessage`, `GET /agents`, `pageToken`)";
    - "a message to a terminal task is `-32004` `UnsupportedOperationError`; to a submitted or working one, `-32602`".
  - **A2A-10:**
    - "`configuration.historyLength` applies to the first `task` frame";
    - "a stream whose wake-ups stop (the bus closed as the server stops) ends with an error event naming the task to poll with `GetTask`";
    - "open streams end when `server.graceful_timeout` runs out, so set it short".
  - **A2A-13:** "filtered by `statusTimestampAfter` (tasks whose status changed at or after it), before paging, so `totalSize` agrees".

---

## Global Constraints

- Python 3.11 floor, with no 3.12+ syntax (`typing.Self` is 3.11).
- **MCP's texts are byte-identical.** No test under `tests/test_hub_*.py`, `test_tools.py`, `test_agent_tools.py`, `test_visibility.py`, `test_directory.py` or `test_records.py` changes an expected text. A test that would have to is a bug in the template.
- **The family's invariants hold:**
  - a claim precedes any send;
  - a redelivered turn fails and is never resent (STA-11);
  - there is no turn-level retry;
  - context writes are compare-and-set with `CLAIM_GRACE`;
  - the cancel routes stay: path A `mcp:<id>` over `cancel:task:<id>`, path B `turn:<task_id>:<n>` through `docket.cancel`;
  - while stopping, an ended turn is `SERVER_STOPPED`;
  - another caller's task is -32001, and the push-config methods are -32003.
- **Front doors hold no rules.** The hub decides what is refused and which type it is. The doors only pick the words and the code.
- **No error text quotes a header, the version, an unknown method's name, or a params value** other than a task or context id (AGENTS.md's A2A bullet).
- Production code imports FastMCP names through `kubed.mcp`. Tests may import `a2a`, `httpx` and `fastmcp.Client` as in-process clients only.
- Every bounded wait in a test is `asyncio.timeout(ENDS)`, `asyncio.wait_for(..., ENDS)` or `until(..., timeout=ENDS)`. None is an assertion on timing, except Task 4's, which says so.
- **Every task ends with these passing:**
  - `ruff check .`;
  - `pytest`;
  - `python scripts/generate_wiki.py --check`;
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`, with `generated/` unchanged;
  - `npx @redocly/cli@2 lint --config redocly.yaml generated/openapi.yaml` (CI's `Lint OpenAPI`).

  Record tests run on Redis too with `HOTLINE_TEST_REDIS_HOST=127.0.0.1 HOTLINE_TEST_REDIS_PORT=6379` when a Redis is at hand, and always in CI's `Test` job.

## Review Focus

1. **A client's id holding braces** (`contextId: "{send}"` or `"{0}"`) in a worded refusal renders literally on both doors, with no `KeyError` or `IndexError` (Task 1: `test_a_value_is_never_a_placeholder`).
2. **A hang-up after a worker already claimed the turn.** The turn runs to completion, and the hang-up's cleanup writes nothing (Task 3: `test_a_hang_up_after_the_claim_leaves_the_turn_running`).
3. **A client that hangs up on an answer, then sends it again.** On A2A the second answer is -32004 in A2A's words, and a new message on the conversation is accepted at once, not `ContextBusy` (Task 3: `test_a_hung_up_answer_is_cancelled_and_its_conversation_free`).
4. **`statusTimestampAfter` with an offset (`+02:00`), or with no zone.** An offset names the same instant as its `Z` form and lists the same tasks; no zone is -32602 (Task 5: `test_list_tasks_reads_a_timestamp_with_an_offset_and_refuses_one_without`).
5. **A healthy stream on a slow agent** gets keep-alives and is never taken for a closed bus (Task 4: `test_a_slow_stream_is_never_taken_for_a_closed_bus`).

---

### Task 1: Per-door wording

**Files:**
- Modify:
  - `kubed/hotline/domain/errors.py`: `Words`, `Given`, `MCP_WORDS`, `HotlineError.worded`/`text_for`;
  - `kubed/hotline/domain/__init__.py`: export the three names;
  - `kubed/hotline/hub/hub.py:131-143,258-265,285-289,409-413`;
  - `kubed/hotline/hub/directory.py:130-144`;
  - `kubed/hotline/hub/records.py:72-84`;
  - `kubed/hotline/a2a/errors.py`: `WORDS`, and `refusals` uses `text_for`;
  - `AGENTS.md`, `CHANGELOG.md`.
- Test:
  - `tests/test_domain.py`;
  - `tests/test_a2a_send.py:257-275,325-335`;
  - `tests/test_a2a_stream.py:242-256`;
  - `tests/test_a2a_rpc.py:510-512`.
- Wiki (`issue-42`): `superpowers/specs/a2a.md` A2A-9's wording sentence.

**Interfaces:**
- Produces:
  - `domain.Words`, `domain.Given`, `domain.MCP_WORDS`;
  - `HotlineError.worded(template: str, /, **values: str | Given) -> Self`;
  - `HotlineError.text_for(words: Words) -> str`;
  - `a2a.errors.WORDS`;
  - `hub.hub.NO_INPUT` and `_no_input(record) -> TaskNotAcceptingInput` (Task 2 subclasses its result).

- [ ] **Step 1: Write the failing tests.**
  - In `tests/test_domain.py`:
    - `test_a_worded_error_renders_each_doors_words`: with `e = InvalidRequest.worded("{send} needs {task_id}; {context}.", context=Given("context_id", "c1"))`:
      - `str(e) == "send_message needs task_id; context_id='c1'."`;
      - `e.text_for(WORDS) == "SendMessage needs message.taskId; message.contextId 'c1'."`;
      - `isinstance(e, InvalidRequest)`.
    - `test_a_plain_error_is_the_same_on_every_door`: `TaskNotFound("Task '{x}' not found.").text_for(WORDS) == "Task '{x}' not found."`.
    - `test_a_value_is_never_a_placeholder` (Review Focus 1): values `"{send}"`, `"{0}"` and `"}{"` render as given, in both words, both bare and in a `Given`.
  - In `tests/test_a2a_send.py`, flip the pinned texts:
    - `test_context_id_continues_and_an_unknown_context_is_32602` expects "Context 'ctx_missing' not found for agent 'assistant'; omit message.contextId to start a new conversation.";
    - the `no-parts` case expects "SendMessage needs a message, or a decision with message.taskId.";
    - the `a-decision-without-a-task-id` case expects "a decision data part requires message.taskId for an input_required approval task.";
    - the comment above them says these are the hub's texts in A2A's words.
  - Still in `tests/test_a2a_send.py`:
    - `test_an_answer_without_a_decision_names_the_decision_part`: an `input_required` task (`asking("call-1")`), then a text-only message with its `taskId`, is `(-32602, f"Task '{id}' is waiting on input call-1: answer it with a decision data part.")`;
    - `test_a_decision_for_an_input_not_pending_names_input_id`: `asking("a", "b")`, then a decision with no `inputId`, is `(-32602, f"Task '{id}' has pending inputs a, b: pass inputId, one of them.")`.
  - In `tests/test_a2a_stream.py`, `test_a_streaming_refusal_is_plain_json` expects A2A's context text, as above.
  - In `tests/test_a2a_rpc.py`, `test_list_tasks_refuses_a_page_token_that_isnt_hotlines` asserts `error_of(...) == (-32602, "pageToken is not one this server issued")`.
- [ ] **Step 2: Run them.** Run `pytest tests/test_domain.py tests/test_a2a_send.py tests/test_a2a_stream.py tests/test_a2a_rpc.py -v`. Expected: FAIL. `Words` doesn't exist, and the flipped texts are still MCP's.
- [ ] **Step 3: Implement** per Design §1.
  - `worded` sets `self._template` and `self._values` on the instance. The class defaults are `_template: str | None = None` and `_values: dict = {}` (never mutated).
  - Every raise of the eight texts uses `worded` with its constant.
  - `UnknownAgent`'s `agent`, `where` and `listed` are values, and `_after`'s refusal is `InvalidRequest.worded(NOT_OUR_TOKEN)`.
  - `a2a.errors.refusals`' first branch becomes `raise A2AError(code_of(refused), refused.text_for(WORDS)) from None`.
- [ ] **Step 4: Run them.** Run the Step 2 command. Expected: PASS. Then run `pytest tests/test_hub_accept.py tests/test_hub_turns.py tests/test_hub_cancel.py tests/test_tools.py tests/test_agent_tools.py tests/test_visibility.py tests/test_directory.py tests/test_records.py tests/test_a2a_cards.py -v`. Expected: PASS with no expected text edited (Global Constraints).
- [ ] **Step 5: The texts are all templates.** Run `grep -rnE "(send_message|get_task|list_agents|task_id|context_id|input_id|page_token)" kubed/hotline/hub kubed/hotline/domain`. Every hit is a code name, a docstring or a `Words` value, never inside a refusal's f-string.
- [ ] **Step 6: Docs.**
  - AGENTS.md: the A2A bullet, and the template bullet, per Design "Docs".
  - CHANGELOG: the wording line under `### Changed`.
  - Wiki: A2A-9's wording sentence.
- [ ] **Step 7: Checks.** Run `ruff check .`, `pytest`, both `--check`s and the Redocly lint. All pass.
- [ ] **Step 8: Commit.** `fix: word the hub's refusals in each door's terms (A2A names SendMessage, message.contextId, inputId)`

### Task 2: -32004 for a message to a finished task

**Files:**
- Modify:
  - `kubed/hotline/domain/errors.py`, `kubed/hotline/domain/__init__.py`: `TaskTerminal`;
  - `kubed/hotline/hub/hub.py` (`_no_input`);
  - `kubed/hotline/a2a/errors.py` (`CODES`);
  - `AGENTS.md`, `CHANGELOG.md`.
- Test: `tests/test_hub_accept.py`, `tests/test_a2a_send.py`, `tests/test_a2a_conformance.py`.
- Wiki (`issue-42`): A2A-9's error-code sentence.

**Interfaces:**
- Consumes: Task 1's `NO_INPUT`, `_no_input` and `WORDS`.
- Produces: `domain.TaskTerminal(TaskNotAcceptingInput)`.

- [ ] **Step 1: Write the failing tests.**
  - `tests/test_hub_accept.py::test_a_message_to_a_finished_task_is_task_terminal`:
    - a task run to `completed`, then `accept` with its `task_id` and a decision, raises `TaskTerminal`;
    - `str()` is today's MCP text, unchanged: `Task '<id>' is completed and takes no input. Send with context_id='<ctx>' to start a new turn.`
  - `tests/test_hub_accept.py::test_a_message_to_a_working_task_is_not_terminal`: a task held `working` (as `test_hub_cancel.held` sets it), then an answer, raises `TaskNotAcceptingInput` and is not a `TaskTerminal`.
  - `tests/test_a2a_send.py::test_a_message_to_a_finished_task_is_32004`:
    - a completed task, then `SendMessage` with its `taskId`, is `(-32004, f"Task '{id}' is completed and takes no input. Send with message.contextId '{ctx}' to start a new turn.")`;
    - a task held `working` answers -32602;
    - `docket.added` grows only by the first send.
  - `tests/test_a2a_conformance.py::test_the_sdk_reads_a_finished_task_as_unsupported`:
    - send `user()` to completion, then `send(client, user(task_id=done.id))` raises a2a-sdk's `UnsupportedOperationError`;
    - import it from `a2a.types`, beside `PushNotificationNotSupportedError`;
    - if a2a-sdk 1.4 exports it only from `a2a.utils.errors`, import it from there and say so in the commit.
- [ ] **Step 2: Run them.** Run `pytest tests/test_hub_accept.py tests/test_a2a_send.py tests/test_a2a_conformance.py -v`. Expected: FAIL (`TaskTerminal` doesn't exist; the A2A code is -32602).
- [ ] **Step 3: Implement** per Design §5.
- [ ] **Step 4: Run them.** Run the Step 2 command. Expected: PASS.
- [ ] **Step 5: Docs.**
  - AGENTS.md: the `TaskTerminal` bullet.
  - CHANGELOG: the -32004 line under `### Changed`.
  - Wiki: A2A-9's code sentence.
- [ ] **Step 6: Checks.** Run `ruff check .`, `pytest`, both `--check`s and the Redocly lint.
- [ ] **Step 7: Commit.** `fix(a2a): a message to a finished task is -32004, as a2a-sdk answers`

### Task 3: A path B hang-up never strands its task

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`_unsent`, `abandon`, `send`, `_end_unrun`, `_unqueued`)
- Test: `tests/test_hub_cancel.py` (a new section, "A path B hang-up (#42)"), `tests/test_a2a_send.py`

**Interfaces:**
- Consumes: Task 2's `TaskTerminal`, and Task 1's A2A wording, for Review Focus 3.
- Produces: `_unsent(old: TaskRecord, message_id: str, runner: str | None) -> bool`, and `Hub._end_unrun(task_id: str, message_id: str, ending: dict[str, object], what: str) -> TaskRecord | None`. Both are private, and `Hub.send`'s signature is unchanged.

- [ ] **Step 1: Write the failing tests.** Every one takes `racy`.
  - The helper is `hung_up(monkeypatch, hub, at)`. It replaces `hub.start` (or, with `at="create"`, the `records` instance's `create` and `update`, called through to the real one first) with a coroutine that sets an `asyncio.Event` and then awaits forever.
  - The send runs as `asyncio.ensure_future(hub.send("alice", request, wait=0))`. The test waits for the event, calls `.cancel()`, and expects `CancelledError` within `ENDS`.
  - `test_a_new_task_hung_up_before_its_queue_is_cancelled`:
    - the stored task is `cancelled` with "cancelled by the caller" and `runner_key is None`;
    - `scripted.sent == []` and `docket.added == []`;
    - `hub.accept("alice", SendRequest(to="assistant", message="again", context_id=stored.context_id))` gives a new task.
  - `test_a_task_hung_up_inside_its_create_is_cancelled`: as above, with the cancel delivered right after `create`'s real write (`await asyncio.sleep(0)` after `send.cancel()`, as `after_the_claim` does).
  - `test_a_hung_up_answer_is_cancelled_and_its_conversation_free` (Review Focus 3):
    - the task is `input_required` on `in_1`, then the answer (`task_id`, `decision="approve"`) is hung up in `start`;
    - the stored task is `cancelled`, with no pending input and `scripted.answered == []`;
    - the same answer again raises `TaskTerminal`;
    - a new message on its context is accepted.
  - `test_a2a_send.py::test_a_hung_up_answer_reads_as_finished`: after the hub-level hang-up above, an A2A `SendMessage` answering the same task is -32004 in A2A's words.
  - `test_a_hang_up_after_the_claim_leaves_the_turn_running` (Review Focus 2):
    - `wire(docket, hub)` with `scripted.gate` set to an unset event;
    - the `start` replacement calls the real `start`, waits `until` the record's `runner_key == turn_key(id, 1)`, then sets the event and awaits forever;
    - after the cancel, the task is still `working` under that key; once the gate opens, it is `completed` with `scripted.sent == ["hi"]`.
  - `test_a_queued_turn_after_a_hang_up_sends_nothing`:
    - the `start` replacement calls the real `start` (`docket` not wired, so it only records), then hangs;
    - after the cancel the task is `cancelled`;
    - `await hub.run_turn(id, 1, runner=turn_key(id, 1))` returns it still `cancelled`, with `scripted.sent == []`.
  - `test_a_hang_up_while_stopping_fails_with_sta_14s_reason`: `await hub.stop()` before the cancel; the task is `failed` with "the server stopped; send again".
  - `test_a_failing_hang_up_cleanup_never_replaces_the_cancellation`:
    - `_end_unrun`'s store write raises `RuntimeError("redis://user:hunter2@store.example.com is down")`;
    - the send still raises `CancelledError`;
    - the log names `RuntimeError` and never `hunter2`.
  - The existing `_unqueued` tests and #35's `abandon` tests pass unchanged.
- [ ] **Step 2: Run them.** Run `pytest tests/test_hub_cancel.py tests/test_a2a_send.py -v`. Expected: the new tests FAIL, with the tasks left `submitted` or `working`, except `test_a_hang_up_after_the_claim_leaves_the_turn_running`, which may already pass.
- [ ] **Step 3: Implement** per Design §2.
  - `send` mints `request_id`, and the `try` covers `accept`, `accepted` and `start`.
  - Cancellation goes to the shielded `_end_unrun` with `self._ended()`. `start`'s `Exception` goes to `_unqueued`.
  - `abandon`'s `end` uses `_unsent(old, message_id, runner)`.
- [ ] **Step 4: Run them.** Run the Step 2 command, then `pytest tests/test_hub_accept.py tests/test_hub_turns.py tests/test_tools.py tests/test_e2e.py -v`. Expected: PASS. A test that pins path B's store calls one by one may gain `_open`'s `get`. Update only that list, and say so in the commit.
- [ ] **Step 5: Checks.** Run `ruff check .`, `pytest` (with the Redis env if one is at hand), both `--check`s and the Redocly lint.
- [ ] **Step 6: Commit.** `fix(hub): a path B send hung up before its turn is queued ends its task, shielded`

### Task 4: No wait spins on a closed bus

**Files:**
- Modify:
  - `kubed/hotline/domain/errors.py`, `kubed/hotline/domain/__init__.py` (`WatchStopped`);
  - `kubed/hotline/hub/records.py` (`wait`'s guard);
  - `kubed/hotline/hub/hub.py` (`send`'s wait loop);
  - `kubed/hotline/mcp/tools.py` (`deliver`'s redelivery wait, `get_task`'s wait);
  - `kubed/hotline/a2a/service.py` (`frames`), `kubed/hotline/a2a/errors.py` (`POLL_STOPPED`).
- Test: `tests/test_records.py`, `tests/test_hub_turns.py`, `tests/test_tools.py`, `tests/test_a2a_stream.py`
- Wiki (`issue-42`): A2A-10's closed-bus sentence and the `server.graceful_timeout` note (item 6).

**Interfaces:**
- Produces: `domain.WatchStopped`, `a2a.errors.POLL_STOPPED`.
- `frames`' signature is unchanged here; Task 5 adds `history_length`.

- [ ] **Step 1: Write the failing tests.** Every closed bus is `monkeypatch.setattr(Bus, "wait_for", closed)`, where `async def closed(self, *args, **kwargs): return None` is what a closed bus answers.
  - `tests/test_records.py::test_a_wait_on_a_closed_bus_raises_watch_stopped` (`engine`): a `submitted` task, `wait(..., timeout=ENDS)` raises `WatchStopped` well within `ENDS`; with `timeout=0` it returns the record.
  - `tests/test_hub_turns.py::test_a_send_on_a_closed_bus_returns_the_task_as_it_is`: `hub.send(..., wait=ENDS)` with `docket` not wired returns the `submitted` task within `ENDS`, and one WARNING names it.
  - `tests/test_tools.py::test_a_redelivered_turn_on_a_closed_bus_is_still_working`: path A's redelivery (the task `working` under another runner, as #35's redelivery test sets it) returns `STILL_WORKING` within `ENDS`.
  - `test_a_closed_bus_ends_the_stream` (`docket` not wired, so the task stays `submitted`):
    - `monkeypatch.setattr(Bus, "wait_for", closed)`, where `async def closed(self, *args, **kwargs): return None` is what a closed bus answers (kubed-mcp 0.10);
    - `rpc(client, "SendStreamingMessage", message())` returns within `ENDS`;
    - its events are exactly two: the `task`, then `{"code": -32603, "message": errors.POLL_STOPPED.format(task_id=task_id)}`;
    - there is no `: keep-alive` line in `answer.text`, and one WARNING names the task.
  - `test_a_closed_bus_ends_a_subscription`: the same through `SubscribeToTask` on a task `hub.send(..., wait=0)` left `submitted`.
  - `test_a_slow_stream_is_never_taken_for_a_closed_bus` (Review Focus 5):
    - `KEEPALIVE` is patched to `0.05`, and the backend is gated;
    - the test lets three `: keep-alive` lines arrive, then opens the gate;
    - the stream's last event is a `TASK_STATE_COMPLETED` status update, and no event is an error.
    - This is the one assertion on timing: a live wait runs its whole timeout.
  - `test_keep_alive` passes unchanged.
- [ ] **Step 2: Run them.** Run `pytest tests/test_records.py tests/test_hub_turns.py tests/test_tools.py tests/test_a2a_stream.py -v`. Expected: the closed-bus tests FAIL, by `WatchStopped` not existing or by timing out on `ENDS` (the spin).
- [ ] **Step 3: Implement** per Design §3. `from time import monotonic` in `records.py`, and a module `log = logging.getLogger(__name__)` in `service.py`. `grep -rn "\.wait(" kubed/` lists every caller of a wait; each one handles `WatchStopped` as §3 says.
- [ ] **Step 4: Run them.** Run the Step 2 command, then `pytest tests/test_a2a_conformance.py tests/test_e2e.py -v`. Expected: PASS.
- [ ] **Step 5: Docs.** Wiki A2A-10: the closed-bus sentence and the `server.graceful_timeout` note, per Design "Docs". The README line is already there (Design §6).
- [ ] **Step 6: Checks.** Run `ruff check .`, `pytest`, both `--check`s and the Redocly lint.
- [ ] **Step 7: Commit.** `fix: no wait spins on a closed bus; a stream ends naming the task to poll`

### Task 5: `historyLength` on the streaming send, `statusTimestampAfter` on `ListTasks`

**Files:**
- Modify:
  - `kubed/hotline/a2a/wire.py:138-144` (`ListTasksRequest`);
  - `kubed/hotline/a2a/service.py` (`frames`, `send_streaming_message`, `list_tasks`);
  - `kubed/hotline/domain/commands.py:33-42` (`TaskQuery`);
  - `kubed/hotline/hub/records.py:223-255`;
  - `CHANGELOG.md`.
- Test: `tests/test_records.py`, `tests/test_a2a_stream.py`, `tests/test_a2a_rpc.py`
- Wiki (`issue-42`): A2A-10's `historyLength` sentence, and A2A-13.

**Interfaces:**
- Consumes: Task 4's `frames`.
- Produces:
  - `frames(hub, caller, agent, record, *, history_length: int | None = None)`;
  - `TaskQuery.updated_after: AwareDatetime | None`;
  - `wire.ListTasksRequest.status_timestamp_after: AwareDatetime | None`.

- [ ] **Step 1: Write the failing tests.**
  - `tests/test_records.py::test_list_filters_on_updated_after_before_paging` (`engine`):
    - three tasks are created, and then the first is updated (so its `updated_at` is the newest);
    - with `updated_after` equal to the second task's `updated_at` (parsed), the list holds the second, the third and the first, and none older;
    - `total == 3` (the first included, because of `>=`);
    - at `page_size=1`, `total` is still 3 on every page, and the pages together hold those three.
  - `tests/test_a2a_rpc.py::test_list_tasks_filters_by_status_timestamp_after`: `ListTasks` with `statusTimestampAfter` set to the middle task's `status.timestamp` lists it and the newer ones, and `totalSize` equals that count.
  - `tests/test_a2a_rpc.py::test_list_tasks_reads_a_timestamp_with_an_offset_and_refuses_one_without` (Review Focus 4):
    - the same instant written as `+02:00` lists the same ids;
    - `"2026-12-07T00:00:00"` is -32602, and its text names `statusTimestampAfter`.
  - `tests/test_a2a_stream.py::test_a_stream_honours_history_length`:
    - an `input_required` task (`asking("call-1")`) is answered through `SendStreamingMessage` with `configuration: {historyLength: 1}`, where the first frame's `task.history` is one message, the answer;
    - with `historyLength: 0`, there is no `history`;
    - with `-1`, the answer is plain JSON `(-32602, "historyLength must be 0 or more.")`, and `docket.added` doesn't grow.
- [ ] **Step 2: Run them.** Run `pytest tests/test_records.py tests/test_a2a_rpc.py tests/test_a2a_stream.py -v`. Expected: FAIL. `updated_after` doesn't exist, `statusTimestampAfter` is ignored, and the history is whole.
- [ ] **Step 3: Implement** per Design §4. `list_tasks` passes `updated_after=params.status_timestamp_after`.
- [ ] **Step 4: Run them.** Run the Step 2 command. Expected: PASS.
- [ ] **Step 5: `generated/` stays.** Run `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`. Expected: no change (Design §4). If it does change, run `--write`, run the Redocly lint, and commit `generated/` with this task.
- [ ] **Step 6: Docs.**
  - CHANGELOG: the Added line.
  - Wiki: A2A-10's `historyLength` sentence, and A2A-13.
- [ ] **Step 7: Checks.** Run `ruff check .`, `pytest` (with Redis when at hand), `python scripts/generate_wiki.py --check` and the Redocly lint.
- [ ] **Step 8: Commit.** `feat(a2a): historyLength on SendStreamingMessage, statusTimestampAfter on ListTasks`

### Task 6: The 4xx test reads only operations

**Files:**
- Modify: `tests/test_routes.py:99-108`

**Interfaces:**
- Produces: `missing_4xx(paths: dict[str, dict]) -> list[str]` and `HTTP_METHODS`, both in `tests/test_routes.py`.

- [ ] **Step 1: Write the failing test.** `test_missing_4xx_reads_only_operations` gives `missing_4xx` this input:

  ```python
  {
      "/a": {
          "parameters": [{"name": "x", "in": "query"}],
          "summary": "s",
          "servers": [],
          "get": {"responses": {"200": {}}},
          "post": {"responses": {"404": {}}},
      }
  }
  ```

  It expects `["GET /a"]`.
- [ ] **Step 2: Run it.** Run `pytest tests/test_routes.py -v`. Expected: FAIL (`missing_4xx` isn't defined).
- [ ] **Step 3: Implement** per Design §7, and make `test_every_hotline_operation_documents_a_4xx` assert `missing_4xx(ours) == []`.
- [ ] **Step 4: Run it.** Run `pytest tests/test_routes.py -v`. Expected: PASS.
- [ ] **Step 5: Checks.** Run `ruff check .`, `pytest`, both `--check`s and the Redocly lint.
- [ ] **Step 6: Commit.** `test: the 4xx route test reads only HTTP operations, and names what it misses`
