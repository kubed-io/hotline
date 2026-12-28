# The outbound `a2a` backend over JSON-RPC: Implementation Plan (#24)

> **History.** Planned on 2026-12-28 on the branch `issue-24`, against `issue-169`, from #24's
> spec, which the agent of epic #169 approved for Dr K. #24 is in wave 2 of the epic's plan
> (`2026-12-27-agents-on-other-servers.md`, decisions 3, 4, 9 and 10). It builds on #168 (tokens as
> references), #183 (the outbound guard) and #158 (the AI Catalog, which put the card models in
> `a2a/wire.py`).
>
> This plan's first commit writes the approved rows into the wiki, still *(proposed)*. They are
> BCK-24, BCK-25, BCK-26 and BCK-38 in `superpowers/specs/backends.md`, and CFG-15's `a2a` table in
> `config.md`. They settle the Unsettled notes under BCK-24 and BCK-26. BCK-30 (kagent's approvals)
> and BCK-28 (the Responses binding) stay *(proposed)*, and BCK-30 keeps its Unsettled note: the
> epic split BCK-30 into a sub-issue after this one, and BCK-28 is #26's.
>
> kagent's docs and a2a.proto v1.0 were re-read on 2026-12-28 (`a2a/wire.py` follows v1.0.1). `SendMessage` answers a `task`
> or a `message`, and `GetTask` and `CancelTask` answer a `Task`. kagent serves a card per agent,
> with its JSON-RPC interface first and no `tenant`, and requires `A2A-Version: 1.0`.
>
> The issue's sketch had eight tasks. This plan had seven, as the wire gaps and the mapping go with the
> first task whose tests reach them, and has eight since its approval (below).
>
> Details the brief left open are settled here, after a check by the docs editor:
> - `job_timeout` is an agent's own setting too, as it is for `openai_responses`.
> - The `capabilities` say `approvals: false` until BCK-30 is built.
> - An `AUTH_REQUIRED` turn also cancels the remote task, as BCK-16 does for a failed background
>   turn. That cancel is the hub's, never the backend's own (see the change below).
> - A failed card read is tried again after 60 seconds, so a remote that is down doesn't cost
>   every turn a `timeout`.
> - Hotline's own headers win over a `headers` key of the same name. A request to a stranger reads
>   no `headers` value, so a missing reference doesn't stop it.
> - An interface on another entry's origin still goes through the guard, as the epic's brief says.
>   That is stricter than BCK-37 needs.
> - The rows that list credentials (CFG-21, CFG-23 and BCK-15) gain a *(proposed)* sentence for
>   `headers`.
>
> **Changed at approval** (the agent of epic #169, 2026-12-28,
> https://github.com/kubed-io/hotline/issues/169#issuecomment-8134913363). The plan had the `a2a`
> backend send its own `CancelTask` on `AUTH_REQUIRED`, because the hub tells a backend to cancel
> after a failed turn or check only when its `backend_state` has `response_id` (`hub.py`'s
> `_store_result`). That made a second cancel path beside the hub's, and the design keeps one
> (BCK-16, BCK-33). So the hub's gate goes instead (decision 11, Task 6), and the backend sends no
> cancel of its own on any path. Its `cancel` sends `CancelTask` only while the remote state it last
> saw was not terminal (decision 10). The plan has eight tasks.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `kind: a2a` backend entry reaches any A2A 1.0 server over JSON-RPC, kagent's among
them. Its agents are configured by hand, as any backend's are.

**Architecture:** `kubed/hotline/backends/a2a.py` holds the config, the card cache and the
requests. `kubed/hotline/backends/a2a_mapping.py` turns a remote answer into a `TurnResult`. The
wire models stay in `a2a/wire.py`, and the part mapping in `a2a/mapping.py` beside its other
direction. A request picks its client by origin: the shared `httpx2.AsyncClient` with the entry's
credentials, or `StrangerClient` with none. A remote task still running is a pending turn that the
hub's `check:` timer carries (BCK-32), so the backend never waits in a turn.

**Tech Stack:** Python 3.11+, httpx2, anyio, pydantic, kubed-mcp 0.18, pytest.

**Spec:** the wiki's `superpowers/specs/backends.md` (BCK-24, BCK-25, BCK-26, BCK-38; BCK-36 and
BCK-37's Mismatch notes) and `config.md` (CFG-15's `a2a` table).

The tasks share interfaces closely, so build them in order. Each task is small enough to build
without subagents.

---

## Design

### Decided

1. **The config** (CFG-15).
   - `A2AConfig(BackendConfig)` keeps `model_config = STRICT`. It has `kind: Literal["a2a"]` and
     `url_fields = ("card_url",)`, and these fields:
     - `card_url: AgentUrl`;
     - `auth: AgentAuth` and `timeout`, declared as in `HttpBackendConfig` (which it can't
       subclass: that one requires `url`);
     - `card_ttl: int`, greater than 0, default 3600;
     - `headers: dict[str, str | SecretStr]`, declared as `AgentEntry.params` is, with
       `json_schema_extra={"references": "optional"}`;
     - `sender: bool = False`.
   - A `headers` value written as a mapping is refused with `ENV_GONE` by a `mode="before"`
     validator, as `AgentAuth._no_env_form` refuses one. No validator reads a reference.
   - The backend's `agent_fields` are `("timeout", "job_timeout", "sender")`.
   - The entry point is `a2a = "kubed.hotline.backends.a2a:A2ABackend"`.
2. **The backend.**
   - `A2ABackend(Backend[A2AConfig])` has `__init__(self, client: httpx2.AsyncClient, strangers:
     StrangerClient)`, both from the container.
   - Its `capabilities` are `AgentCapabilities(approvals=False)` (BCK-24).
   - It holds one cache, a dict from `(agent.backend, agent.card_url)` to `(RemoteCard, read_at)`.
     `read_at` comes from the module's `_clock = time.monotonic`, which a test patches.
3. **The client's wire** (`a2a/wire.py`). The server's models stay as they are. Three are added:
   - `RemoteInterface(Wire)`: `url: str`, `protocol_binding: str | None = None`,
     `protocol_version: str | None = None` and `tenant: str | None = None`. The server's
     `AgentInterface` has defaults that would take an unnamed binding for `JSONRPC 1.0`, so a client
     must not read with it.
   - `RemoteCard(Wire)`: `supported_interfaces: list[RemoteInterface] = []`, and nothing else.
     Hotline reads no streaming flag, since it never subscribes, so the server's `streaming=True`
     default can't mislead it. BCK-30's sub-issue adds the extensions it reads.
   - `SendMessageResult(Wire)`: `task: Task | None = None` and `message: Message | None = None`. A
     validator requires exactly one of them.
4. **Parts in, the other way** (`a2a/mapping.py`). Beside `part_of` go these:
   - `part_from(part: wire.Part) -> Part | None`. Text gives a `TextPart`. Data gives a `DataPart`
     with its `mediaType`. A part with neither gives `None`, and is left out (BCK-26).
   - `message_from(message: wire.Message) -> Message`, with role `agent`, the remote's
     `messageId`, and `created_at` now.
   - `artifact_from(artifact: wire.Artifact) -> Artifact`.
   - `result_of` maps `REJECTED` and `AUTH_REQUIRED` itself, before it calls `state_of`.
     `state_of` would give Hotline's own `rejected` for the first and `None` for the second.
5. **The texts are constants of `a2a_mapping.py`**, word for word from BCK-24 to BCK-26. Two are
   templates: `NO_INTERFACE` (`{offered}`, written as `"JSONRPC 0.3, GRPC 1.0"`, or `"none"`) and
   `RPC_ERROR` (`{code}`). The others are `CARD_UNREAD`, `REFUSED` (`{reason}`), `TASK_FAILED`,
   `REJECTED`, `AUTH_REQUIRED` and `ASKS`. `REPLY = "reply"` is the generic input's id.
6. **BCK-14's texts get one home.** `_UNREACHED` and `_transport_failure` move out of
   `openai_responses.py` into a new `backends/errors.py`, as `UNREACHED` and
   `transport_failure(exc) -> str`. `_retry_after` moves too, as `retry_after(value: str | None) ->
   float | None`, taking the header's text as it does today. `openai_responses` imports all three
   and changes no behaviour. Its tests cover the move.
7. **One request path**, `A2ABackend._rpc(agent, method, params) -> Any`, returns the JSON-RPC
   `result`. Its errors carry their turn text, and are raised as `RpcFailed(text)`, an `Exception`
   that `a2a.py` keeps to itself. Its steps:
   - It takes the interface from `interface(agent)` (BCK-24).
   - It adds `tenant` to the params when the interface has one.
   - It builds `origins = [origin_of(agent.card_url)]`, and chooses the client first. With
     `carries_credentials(url, origins)` it sends through the shared client with each `headers`
     value read now, then `auth_headers(agent.auth)`, then `Content-Type` and `A2A-Version:
     <interface protocolVersion>` over them, matched in any case (BCK-25). Otherwise it sends
     through `self._strangers.client()` with only Hotline's own headers, and reads no credential.
   - A `headers` value whose reference finds nothing raises `NoCredential` before anything is sent,
     and the hub fails the turn (CFG-23).
   - It sends with `follow_redirects=False`, under `anyio.fail_after(agent.timeout)`.
   - It maps errors as follows:
     - `StrangerRefused` gives `REFUSED`;
     - a transport error gives `transport_failure`;
     - a 3xx gives BCK-14's redirect text;
     - any other status that is not 2xx gives `the agent answered HTTP <n>`;
     - a body that is not JSON gives `the agent's response is not JSON`;
     - a JSON-RPC `error` gives `RPC_ERROR` with its `code` alone.
8. **A result is mapped once.** `result_of(answer: wire.Task | wire.Message, prior: Mapping[str,
   Any]) -> TurnResult` lives in `a2a_mapping.py`.
   - `prior` is the task's `backend_state`, and the result's `backend_state` keeps its `cursor`.
     A `Task` answer sets `task_id` and `remote_state`, the remote's state as its ProtoJSON name
     (`TASK_STATE_AUTH_REQUIRED`). A `Message` answer drops both: no remote task is open.
   - A `Task` that is `SUBMITTED` or `WORKING` gives `state=WORKING` and `job=<task id>`: a pending
     result (BCK-32).
   - `send`, `answer` and `check` all return `result_of`'s result. None of them sends a cancel.
9. **`check` follows BCK-33.** A transport error, a timeout, a `429` or a `5xx` returns the prior
   state again with `job` kept, and a `429` sets `check_after` from `retry_after`.
   `NoCredential` is left to the hub, which arms the check again (CFG-23).
10. **`cancel`** sends one `CancelTask` within `CANCEL_TIMEOUT = 2.0` seconds, shielded. It
    swallows everything `_rpc` raises, `NoCredential` and `TimeoutError` included, and never
    raises (BCK-16). It sends nothing with no `task_id` in `backend_state`, or when
    `remote_state` is terminal (with no card read yet, it reads the card first, within the same
    bound, since the `unjob:` and `input:` timers run on any replica; changed at #190's review): `TASK_STATE_COMPLETED`, `TASK_STATE_FAILED`,
    `TASK_STATE_CANCELED` or `TASK_STATE_REJECTED`. `AUTH_REQUIRED`, `INPUT_REQUIRED`,
    `SUBMITTED` and `WORKING` are not terminal.
11. **The hub tells every backend to cancel after a failed turn or check it wrote.**
    `Hub._store_result` drops its `"response_id" in result.backend_state` condition and keeps the
    rest (`line`, `wrote or runner is not None`, `FAILED`). A backend with nothing running sends
    nothing: `openai_responses.cancel` already needs a `response_id` and `background: true`, and
    the `a2a` backend's cancel follows decision 10.

### Global Constraints

- Python 3.11 floor: no 3.12+ syntax.
- `backends/a2a.py` and `a2a_mapping.py` import only pydantic, httpx2, anyio, `kubed.mcp`'s config
  types and Hotline's `domain`, `backends` and `a2a.wire`/`a2a.mapping`, so `hotline schema` still
  loads no FastMCP (`tests/test_main.py::test_schema_loads_no_fastmcp`).
- No turn text quotes a remote's own error message, a header or a reference (BCK-25, BCK-15).
  The only exception text a turn shows is BCK-14's, through `transport_failure`, and the guard's
  errors are fixed texts. Only the remote's status text and parts reach the caller, and the hub redacts them.
- The mock A2A server's bodies are literal ProtoJSON written from a2a.proto v1.0, never dumped
  from `a2a/wire.py`, so a wire model that drifts from the proto fails a test.
- No test resolves a real name or opens a socket. An interface on another origin goes through
  `StrangerClient(resolve=..., network=...)`.
- No task changes a file under `.github/`.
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

1. **Two entries with one `card_url` but different credentials:** each reads its own card, because
   the cache key holds the entry's name (Task 2).
2. **A card whose JSON-RPC interface is on another origin, written `http://`:** the guard refuses
   it with `REFUSED` and sends no credential. It never falls back to the shared client (Task 3).
3. **A remote that answers a terminal `Task` on the first turn:** the next turn sends the
   `contextId` and no `taskId`, so a remote that refuses messages to an ended task isn't sent one
   (Task 4).
4. **A remote that answers a `Message` with no `contextId`:** the prior cursor is kept, never
   cleared (Task 3).
5. **A rotated `headers` file:** the next request sends the new value with no restart, as a token
   does (Task 3).

---

## Seams

The code agent writes tests at these seams and no others.

| Seam | What its tests catch | Task |
|---|---|---|
| The config load: `create_app({...})`, and `BackendRegistry` resolving an agent | An entry that loads or fails, placeholders, an agent's own fields | 1 |
| `A2ABackend.interface(agent) -> wire.RemoteInterface`, against the mock A2A server | Card URL rules, caching, a failed refetch, the interface pick | 2 |
| `A2ABackend.send`, `answer`, `check`, `cancel` (BCK-1), against the mock A2A server and a fake guard | What goes out on the wire, and the `TurnResult` that comes back | 3 to 5, 7 |
| The hub's cancel after a failed turn or check: `openai_responses`' existing tests, and the end-to-end seam below | Which failed results reach `cancel`, for each kind | 6 |
| End to end: `tests/served.py`'s `serving` with the mock A2A server, driven by an MCP client | The hub and the backend together: pending checks, an answer, a cancel, an interface on another origin | 6, 8 |

The mapping functions (`part_from`, `result_of`) are tested only through the backend's methods.

---

### Task 1: Config, entry point and a blank backend

**Files:**
- Create: `kubed/hotline/backends/a2a.py`
- Modify: `pyproject.toml` (the `backends.hotline.kubed.io` group), `examples/config.yaml`,
  `generated/` (regenerated), `wiki/Configuration.md` (regenerated),
  `wiki/superpowers/specs/config.md`, `wiki/superpowers/specs/backends.md` (BCK-22)
- Test: `tests/test_backend_a2a_config.py`

**Interfaces:**
- Produces: `A2AConfig`, and `A2ABackend` with `kind`, `config`, `agent_fields`, `capabilities` and
  `__init__(client, strangers)`. `send` is a blank: `raise NotImplementedError("BCK-24, BCK-25,
  BCK-26: kubed-io/hotline#24")`.

- [ ] **Step 1: Write the failing tests**, each loading through `create_app` (or `load_config` as
  `Cli` calls it):
  - `test_the_kagent_entry_of_cfg_15_loads`: the `kagent` backend and `kagent/foo` from CFG-15's
    example load, and the registry resolves `card_url` to
    `https://gateway.example.com/kagent/agents/kagent/foo/.well-known/agent-card.json`.
  - `test_a_card_url_with_userinfo_fails_the_load` (CFG-3).
  - `test_a_header_written_env_form_fails_with_env_gone`: the error has `ENV_GONE`'s text and
    quotes nothing else.
  - `test_a_header_reference_to_a_missing_variable_loads`: loaded with `tests.fakes.load_file` and
    no such variable in `environ`.
  - `test_card_ttl_must_be_positive`: `0` fails.
  - `test_an_agent_sets_its_own_sender_timeout_and_job_timeout`, and
    `test_an_agent_may_not_set_card_ttl`.
  - `test_a2a_is_discovered`: `discover()` has `a2a`, and the agent's card has `approvals` false.
- [ ] **Step 2: Run** `pytest tests/test_backend_a2a_config.py -v`. Expected: FAIL, since there is
  no kind `a2a`.
- [ ] **Step 3: Implement** decision 1 and the class shell of decision 2, and add the entry point.
  Run `pip install -e .` again, so the entry point exists.
- [ ] **Step 4: Add the kagent entry to `examples/config.yaml`** as CFG-15 writes it, with a
  comment that `headers` take references.
- [ ] **Step 5: Regenerate** with `python -m kubed.mcp.generate kubed.hotline.main:create_app
  --write` and `python scripts/generate_wiki.py`.
- [ ] **Step 6: Spec.**
  - Take *(proposed)* off CFG-15's `a2a` table and off BCK-22's `card_url`.
  - Delete CFG-15's paragraph "*(proposed)* The `kagent` backend and its agent `kagent/foo` load
    only once …".
- [ ] **Step 7: Run** the global checks.

### Task 2: The card and its interface (BCK-24)

**Files:**
- Modify: `kubed/hotline/backends/a2a.py`, `kubed/hotline/a2a/wire.py` (`RemoteInterface`,
  `RemoteCard`)
- Create: `tests/mock_a2a.py`
- Test: `tests/test_backend_a2a_card.py`

**Interfaces:**
- Consumes: Task 1's classes.
- Produces:
  - `async A2ABackend.interface(agent: A2AConfig) -> wire.RemoteInterface`, which raises
    `RpcFailed(text)`.
  - `tests/mock_a2a.py`'s `A2AMock` has:
    - `.app`, a Starlette app that serves `card` at `card_path` and JSON-RPC at `rpc_path`;
    - `.card: dict`, literal ProtoJSON;
    - `.answers: dict[str, list[dict | Callable]]`, the next answers by method: a `result`, an
      `error`, or a raw `(status, body)`;
    - `.seen: list[Seen]`, each with the method, the params and the headers;
    - `.card_reads: int`;
    - `.release()`, a no-op.
  - It is reached with `tests.mock_backends.client_for(mock.app)`.

- [ ] **Step 1: Write the failing tests**:
  - `test_a_card_url_with_an_empty_path_gets_the_well_known_path`, and the same for `/`. A
    `card_url` with any other path is fetched as given.
  - `test_the_card_is_read_with_auth_and_headers`: the mock saw `Authorization: Bearer t` and
    `x-user-id: hotline`.
  - `test_the_first_jsonrpc_1_0_interface_is_taken`: a card listing `GRPC 1.0`, `JSONRPC 0.3`,
    `JSONRPC 1.0.2` and `JSONRPC 1.0` gives `1.0.2`.
  - `test_a_card_with_no_jsonrpc_1_0_fails_naming_what_it_offered`: `RpcFailed` with
    `the agent's card offers no A2A 1.0 JSON-RPC interface (offered: GRPC 1.0, JSONRPC 0.3)`. An
    interface with no `protocolBinding` is not taken.
  - `test_the_card_is_read_once_within_card_ttl` and `test_it_is_read_again_after_card_ttl`, with
    `_clock` patched.
  - `test_a_failed_refetch_keeps_the_last_card`: a refetch that answers `500` still gives the
    interface. The card is not read again for 60 seconds, then it is.
  - `test_a_card_never_read_fails`: a `500` gives `the agent's card could not be read`, a connect
    error gives BCK-14's `could not reach the agent` text, and a `302` is not followed.
  - `test_two_entries_with_one_card_url_read_their_own` (Review Focus 1).
- [ ] **Step 2: Run** `pytest tests/test_backend_a2a_card.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `interface`, the cache and the two wire models. The card request goes
  through the shared client, with credentials and no redirect, within `timeout`. A failed read
  stores when the next read is due: 60 seconds on, or `card_ttl` when that is shorter.
- [ ] **Step 4: Spec.** Take *(proposed)* off BCK-24.
- [ ] **Step 5: Run** the global checks.

### Task 3: The request, and a `Message` answer (BCK-25)

**Files:**
- Create: `kubed/hotline/backends/errors.py`, `kubed/hotline/backends/a2a_mapping.py`,
  `tests/stranger.py`
- Modify: `kubed/hotline/backends/a2a.py`, `kubed/hotline/backends/openai_responses.py`
  (imports from `errors.py`), `kubed/hotline/a2a/wire.py` (`SendMessageResult`),
  `kubed/hotline/a2a/mapping.py` (`part_from`, `message_from`, `artifact_from`),
  `tests/test_outbound.py` (imports its fakes from `tests/stranger.py`)
- Test: `tests/test_backend_a2a_send.py`

**Interfaces:**
- Consumes: `interface` (Task 2).
- Produces:
  - `_rpc` (decision 7) and `result_of` (decision 8), with only the `Message` branch so far;
  - `transport_failure`, `retry_after` and `UNREACHED` in `backends/errors.py`;
  - `tests/stranger.py` with `FakeStream`, `FakeNetwork`, `FakeResolver` and `guard`, moved from
    `tests/test_outbound.py` unchanged.

- [ ] **Step 1: Write the failing tests**, each a `send` against `A2AMock`:
  - `test_a_send_is_a_jsonrpc_send_message`:
    - the method is `SendMessage`;
    - the headers have `A2A-Version: 1.0` and `Content-Type: application/json`;
    - `params.message` has `role: ROLE_USER`, one text part, a `messageId` and no `taskId`;
    - `params.configuration.returnImmediately` is `true`;
    - there is no `tenant`, no `metadata` and no `A2A-Extensions`.
  - `test_the_interfaces_tenant_is_echoed`: an interface with `tenant: "t1"` gives
    `params.tenant == "t1"`.
  - `test_a_message_answer_completes_the_turn`: the answer's text is the turn's message, its
    `contextId` is the `cursor`, and a data part is kept.
  - `test_a_message_with_no_context_id_keeps_the_prior_cursor` (Review Focus 4).
  - `test_the_second_turn_sends_the_cursor_as_context_id`.
  - `test_a_jsonrpc_error_fails_with_its_code_alone`: `-32001` with message `secret detail` gives
    `the agent answered an error (-32001)`, with no `secret detail`.
  - `test_a_body_that_is_not_json_fails` and `test_a_302_is_not_followed`.
  - `test_a_missing_header_reference_sends_nothing`: `send` raises `NoCredential`, and the mock
    saw nothing.
  - `test_a_rotated_header_file_is_sent_next_time` (Review Focus 5).
  - `test_hotlines_own_headers_win_over_a_header_key`: `headers: {content-type: text/plain,
    a2a-version: "0.3", Authorization: x}` with a bearer `auth` still sends `application/json`,
    `1.0` and the bearer.
  - `test_a_request_to_a_stranger_reads_no_header`: a missing `headers` reference doesn't stop a
    request to an interface on another origin.
  - `test_an_interface_on_another_origin_goes_through_the_guard_without_credentials`: the fake
    network's `written` has no `Authorization` and no `x-user-id`, and the turn completes.
  - `test_a_refused_interface_fails_with_the_guards_reason`: an `http://` interface on another
    origin gives `the agent's interface was refused: not https`, and the shared client saw
    nothing (Review Focus 2).
- [ ] **Step 2: Run** `pytest tests/test_backend_a2a_send.py -v`. Expected: FAIL on the blank.
- [ ] **Step 3: Move** the fakes into `tests/stranger.py`. (BCK-14's helpers went into
  `backends/errors.py` in Task 2, whose card read needs them, with `timed_out(seconds)` beside
  them.) Run `pytest tests/test_backend_send.py tests/test_backend_background.py
  tests/test_outbound.py`. Expected: PASS, unchanged.
- [ ] **Step 4: Implement** decisions 3 (`SendMessageResult`), 4, 7, and 8's `Message` branch.
  `send` fills the blank.
- [ ] **Step 5: Spec.** Take *(proposed)* off BCK-25, and off the `headers` sentences in CFG-21
  and BCK-15. CFG-23's waits for Task 5: it also says what a check and a cancel do.
- [ ] **Step 6: Run** the global checks.

### Task 4: A `Task` answer (BCK-26's states)

**Files:**
- Modify: `kubed/hotline/backends/a2a.py`, `kubed/hotline/backends/a2a_mapping.py`
- Test: `tests/test_backend_a2a_tasks.py`

**Interfaces:**
- Consumes: `_rpc`, `result_of` (Task 3).
- Produces: `result_of` for every state, with `remote_state` in its `backend_state` (decision 8).

- [ ] **Step 1: Write the failing tests**, each a `send` whose answer is a literal `task`:
  - `test_a_completed_task_gives_its_status_message_and_artifacts`. The `backend_state` has
    `task_id` and `cursor`.
  - `test_a_failed_task_fails_with_its_status_text`, and with none, `the agent's task failed`.
  - `test_a_canceled_task_is_cancelled`.
  - `test_a_rejected_task_fails_with_its_status_text`. The state is `failed`, never `rejected`.
  - `test_auth_required_fails_and_sends_no_cancel_of_its_own`: the text is `the agent asked for an
    authorization Hotline can't give`, `backend_state` has `remote_state:
    TASK_STATE_AUTH_REQUIRED`, and the mock saw only the `SendMessage`. The cancel is the hub's
    (Task 6).
  - `test_a_working_task_is_pending_on_its_id`: `state` is `working`, `job` is the remote id, and
    nothing else was sent. The same holds for `submitted`.
  - `test_input_required_is_one_open_question`: the input is `reply`, of kind `question`, with no
    options, and its prompt is the status text. With no status text, the prompt is `the agent asks
    for more input`.
  - `test_a_file_part_is_left_out`.
  - `test_after_a_terminal_task_the_next_turn_sends_no_task_id` (Review Focus 3).
- [ ] **Step 2: Run** `pytest tests/test_backend_a2a_tasks.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the rest of decision 8.
- [ ] **Step 4: Run** the global checks.

### Task 5: `check` and `cancel`

**Files:**
- Modify: `kubed/hotline/backends/a2a.py`
- Test: `tests/test_backend_a2a_jobs.py`

**Interfaces:**
- Consumes: `_rpc` and `result_of` (Tasks 3 and 4).
- Produces: `check` (decision 9) and `cancel` (decision 10).

- [ ] **Step 1: Write the failing tests**:
  - `test_a_check_is_one_get_task_on_the_job`: `params.id` is the job, and a `completed` answer is
    the result.
  - `test_a_check_that_finds_it_working_stays_pending`: same `job`.
  - `test_a_check_that_meets_a_500_or_a_connect_error_stays_pending`.
  - `test_a_429_sets_check_after_from_retry_after`.
  - `test_a_check_answered_an_error_fails`: `-32001` gives `the agent answered an error (-32001)`.
  - `test_a_check_that_finds_auth_required_fails`: the mock saw the `GetTask` and no `CancelTask`.
  - `test_cancel_sends_cancel_task_on_a_remote_task_still_open`: after `AUTH_REQUIRED`,
    `INPUT_REQUIRED` or `WORKING`.
  - `test_cancel_sends_nothing_after_a_terminal_remote_state`: after `FAILED`, `COMPLETED`,
    `CANCELED` or `REJECTED`, and after a `Message` answer.
  - `test_cancel_never_raises`: an error answer, a hang past 2 seconds (`anyio` virtual time, or a
    held mock), a missing header reference, and no `task_id`, which sends nothing.
- [ ] **Step 2: Run** `pytest tests/test_backend_a2a_jobs.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** decisions 9 and 10.
- [ ] **Step 4: Spec.** Take *(proposed)* off CFG-23's `headers` sentence.
- [ ] **Step 5: Run** the global checks.

### Task 6: The hub's cancel after a failed turn or check (BCK-16, BCK-33)

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`_store_result`), `tests/served.py` (`serving` takes any mock
  with `.app` and `.release()`), `wiki/superpowers/specs/backends.md` (BCK-26, BCK-33)
- Test: `tests/test_a2a_backend_e2e.py`, and the existing tests of `openai_responses`' cancel

**Interfaces:**
- Consumes: `cancel` (Task 5).
- Produces: decision 11.

- [ ] **Step 1: Find the tests that already count `openai_responses`' cancels** after a failed turn
  and after a failed check, one with a background response and one without. They are Test 1: they
  pass unchanged before and after. Where one of the four cases has no test, add it at that file's
  seam.
- [ ] **Step 2: Write the failing tests** in `tests/test_a2a_backend_e2e.py`, each with `async with
  serving(app, A2AMock(...))` driven through `Served.mcp()`:
  - `test_after_auth_required_the_remote_gets_one_cancel_from_the_hub`: the mock saw exactly one
    `CancelTask`, on the remote task's id.
  - `test_after_a_remote_failed_it_gets_none`.
- [ ] **Step 3: Run** both files. Expected: the first new test FAILS (no cancel reaches the
  backend), the rest PASS.
- [ ] **Step 4: Implement** decision 11.
- [ ] **Step 5: Spec**, backend-neutral:
  - BCK-33: a `failed` result it writes tells the backend to cancel, whatever its kind; a backend
    with nothing running sends nothing.
  - BCK-26: `AUTH_REQUIRED`'s remote task is still open, so the hub's cancel after the failed turn
    or check reaches it as one `CancelTask`; the backend sends none of its own. `cancel` sends
    nothing once the remote state it last saw is terminal.
- [ ] **Step 6: Run** the global checks.

### Task 7: The answer, and the sender (BCK-26's input, BCK-38)

**Files:**
- Modify: `kubed/hotline/backends/a2a.py`, `wiki/superpowers/specs/backends.md`
- Test: `tests/test_backend_a2a_answer.py`

**Interfaces:**
- Consumes: `send`'s request body (Task 3), and `result_of`.
- Produces: `answer`, and the `metadata` of decision 1's `sender`.

- [ ] **Step 1: Write the failing tests**:
  - `test_an_answer_is_a_send_message_on_the_task`: `{"reply": "yes, go on"}` gives one
    `SendMessage` whose message has the text `yes, go on`, the task's `taskId` and `contextId`, and
    `returnImmediately`. Its answer is mapped as a send's.
  - `test_an_answer_to_an_unknown_input_is_refused`: another key raises `UnknownInputError`, as
    the base does.
  - `test_with_the_sender_off_nothing_names_who_sends`: with a task whose caller is
    `default/alice@sub.claude` and whose tenant, task and context ids are known, no header, no
    `metadata` and no text of the request holds any of them.
  - `test_with_the_sender_on_metadata_names_the_plain_caller`: `params.metadata ==
    {"hotline_sender": "default/alice"}`, on a send and on an answer.
- [ ] **Step 2: Run** `pytest tests/test_backend_a2a_answer.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `answer` and the sender (`domain.identity.plain(task.caller)`).
- [ ] **Step 4: Spec.** Take *(proposed)* off BCK-26 and BCK-38.
- [ ] **Step 5: Run** the global checks.

### Task 8: End to end, and the docs

**Files:**
- Modify: `wiki/Fronting-Agents.md`, `CHANGELOG.md`, `AGENTS.md`,
  `wiki/superpowers/specs/backends.md` (the Mismatch notes of BCK-36 and BCK-37)
- Test: `tests/test_a2a_backend_e2e.py`

**Interfaces:**
- Consumes: everything above. Nothing inside Hotline is faked.

- [ ] **Step 1: Write the failing tests.** Each test serves an app whose config has the `kagent`
  entry and `kagent/foo`, with `async with serving(app, A2AMock(...))`, and drives it through
  `Served.mcp()`:
  - `test_send_message_reaches_the_remote_and_returns_its_answer`.
  - `test_a_working_remote_task_is_finished_by_a_check`: the first answer is `WORKING`, and
    `GetTask` answers `COMPLETED`. Under `fast_checks`, a path B send's task ends `completed` with
    the remote's text.
  - `test_an_input_required_remote_task_is_answered_through_send_message`: `send_message(to,
    task_id, message="yes")` reaches the mock as a `SendMessage` with its `taskId`.
  - `test_cancel_task_reaches_the_remote_as_cancel_task`: a pending task is cancelled, and the mock
    sees `CancelTask` through `unjob:`.
  - `test_an_interface_on_another_origin_is_reached_without_credentials`:
    `app.override(StrangerClient, guard(...)[0])` before `serving`. The answer comes back, and no
    stream written has the entry's token.
  - `test_a_missing_header_reference_fails_with_no_credential`: the task fails with `the agent's
    backend has no credential`, and the agent stays `online`.
- [ ] **Step 2: Run** `pytest tests/test_a2a_backend_e2e.py -v`. Expected: PASS, since every piece
  is built; a FAIL is a gap between the tasks.
- [ ] **Step 3: Docs.**
  - `wiki/Fronting-Agents.md` gets a section "An A2A agent (kagent)". It covers the entry,
    `headers` as references, a stranger's interface getting no credential, `sender`, and an
    input-required pause as one question. It links BCK-24 to BCK-26 and BCK-38, and copies none of
    them.
  - `CHANGELOG.md` gets under `[Unreleased]` / Added: "Configure an agent on any A2A 1.0 server
    with `kind: a2a` and its card's address."
  - `AGENTS.md` gets a Layout row for `kubed/hotline/backends/a2a.py` and `a2a_mapping.py`, and
    one for `backends/errors.py`. The invariant "No validator reads a credential." gains "an `a2a`
    entry's `headers` value" beside the token. It also gets a new Learned invariant: "An `a2a` request picks its
    client by `carries_credentials` against `card_url`'s origin, and a client reads a card with
    `wire.RemoteCard`, never the server's `AgentCard`."
- [ ] **Step 4: Spec.** Take the `a2a` backend out of both Mismatch notes, and keep the catalog,
  which is #159's:
  - BCK-36: "Mismatch: the code has no catalog, so it reaches no catalog's entry."
  - BCK-37: "Mismatch: the code has no catalog, so no catalog lists networks."
  - The `backends.md` intro: "A second, `a2a`, is a client of any A2A 1.0 server, such as
    kagent's."
- [ ] **Step 5: Run** the global checks, model-docs' among them.
