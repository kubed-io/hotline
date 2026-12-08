# OpenAI Responses Adapter Implementation Plan

> **History.** Built the `openai_responses` backend and moved backend discovery onto kubed-mcp's
> entry-point `Group`. SHIPPED in PR #37 (Epic 1, kubed-io/hotline#2, its #5). Its requirements are
> BCK-2 to BCK-19, BCK-27 and BCK-29 in the wiki spec. It replaced the wiki's
> `plans/2026-12-03-responses-adapter`. **Do not execute: this plan is history.**

**Goal:** Fill `OpenAIResponsesBackend.send`, `answer` and `cancel`, so one brand-agnostic backend serves n8n Agents and OpenAI alike, chosen by per-agent settings. Then move backend discovery onto kubed-mcp 0.10's entry-point `Group`, with each backend built through `Implementations[Backend]`.

**Architecture:**
- Every backend method is handed the agent's resolved config (BCK-27), an `OpenAIResponsesConfig`.
- Three new modules: `backends/sanitize.py` (redaction), `backends/mapping.py` (a pure mapping from a Responses API body to a `TurnResult`) and `domain/ids.py` (ids and timestamps).
- The backend touches no store, bus, Docket or config section. The hub (#6) reaches it through `BackendRegistry.line(name)`.
- Discovery becomes `BACKENDS = Group(...)` plus Hotline's own checks, and the container builds each backend through `Implementations[Backend]`.

**Tech Stack:**
- Python ≥ 3.11, httpx2, anyio, pydantic 2.
- Starlette, for the mock servers.
- pytest with pytest-asyncio (`asyncio_mode = "auto"`).
- `kubed-mcp>=0.10.0,<0.11`: `kubed.mcp.entrypoints.Group` and `Implementations`, and `QuickMCP.add_group`, `resolve` and `override`.

**Spec:** this document's Design section, plus the wiki spec pages pinned by this branch's `wiki` submodule:
- `wiki/superpowers/specs/backends.md`: BCK-1 to BCK-19, BCK-27 and BCK-29, and BCK-20 to BCK-23 for Task 11.
- `wiki/superpowers/specs/domain.md`: DOM-5 and DOM-6's helpers, and the three DOM-8 fields a backend reads.
- The provider facts are §5 of `wiki/superpowers/plans/2026-12-03-hotline-design.md`, as BCK-4, BCK-5, BCK-10, BCK-16 and BCK-29 correct them.

Issue #5's notes are the approved draft: #2 approved them on 2026-12-04 and ruled that Task 11 stays in #5. This plan **replaces** the wiki plan `wiki/superpowers/plans/2026-12-03-responses-adapter.md` (the "wiki plan" below):
- It carries Tasks 1–10 over with #5's patches.
- It adds Task 11 (the `Group` port) and Task 12 (the spec pages).

The wiki plan's test files, fakes, mock servers and code blocks are the record for Tasks 1–10, as written there. This plan names each one by its task and step, and states every change to it in full. Read the wiki plan's task beside this one's. Leave the `wiki` submodule pointer where it is until Task 12.

---

## Design

### What it settles

**The adapter is the wiki plan's, with these patches:**

1. **The fakes are real resolved configs.** `OpenAIResponsesConfig(**entry)` with a `title` fails #3's `BackendConfig` guard ("title is an agent's, not a backend's"). So `openai_agent()` and `n8n_agent()` build with `OpenAIResponsesConfig.model_validate({**entry, **overrides}, context={"resolving": True})`, as `registry.resolve` does. Overrides such as `stream`, `continuity` and `title=None` still work. (Task 2)
2. **The resolved config is never changed.** Its nested values are shared with the backends entry. `request_body` starts from `copy.deepcopy(agent.body)`, and nothing assigns to `agent`, its fields or its nested values. (Tasks 5, 6)
3. **An `{env: NAME}` token is stripped.** `AgentAuth._resolve` returns `SecretStr(value.strip())`, so a secret file's trailing newline never reaches a header. The schema doesn't change. (Task 5)
4. **`await mcp.resolve(BackendRegistry)`** replaces `kubed.hotline.upstream.routes.resolve`, which #3 deleted. (Task 10)
5. **The wiki plan's constraint "don't change `base.py`, `registry.py` or `discovery.py`" is lifted.** #3 has merged, and Task 11 owns those files now.
6. **Every task ends with the gate below,** not only `ruff check` and its own tests.
7. **Redaction has one helper.** `_exchange` ends with `return _scrub(agent, result)`, and doesn't repeat the redaction inline as the wiki plan's Tasks 5, 8 and 9 do.

**Discovery is kubed-mcp's `Group` (#2's ruling 1).** These facts were read off kubed-mcp v0.10.0's `entrypoints.py` and `app.py`.

- `kubed.mcp.entrypoints.Group(name, *, base=None, name_attr=None, scheme_attr=None, lifetime="singleton", required=False, distribution=None)`.
  - `get(name)` imports each entry once.
  - `discover()` maps every name to `get(name)`.
  - `union(attr, *, discriminator)` is cached per `(attr, discriminator)`. With one implementation it returns that model; with more, it returns an `Annotated` union carrying a `Field` discriminator.
  - `add(name, implementation, *, replace=False)` runs the group's checks and returns an `Addition`. An `Addition` is a context manager that removes itself on exit.
  - `registered_by(implementation)` returns `registered by <dist>`, or `an added implementation`.
- `Group` raises:
  - `TypeError` for a class that isn't a `base` subclass, or whose `name_attr` isn't its entry name;
  - `TypeError` for two distributions registering one name;
  - `RuntimeError` for an empty required group;
  - `LookupError` for an unknown name;
  - `ImportError` for an entry that fails to import.

  Each message reads `<group>: '<name>' <detail> (registered by <dist>); installed: <names>`.
- `QuickMCP.add_group(group)` registers `Implementations[group.base]`, built as `Implementations(group, container)` with the group's lifetime. `Implementations.load(name)` gives the container a recipe for the class if it has none, then resolves it.
  - A test's `mcp.override(TheBackend, fake)` still wins, because an override counts as known.
  - When the container raises a `TypeError`, `load` re-raises one naming the group, its lifetime and the distribution.
- `kubed.mcp`'s top level exports neither `Group` nor `Implementations`. Import them from `kubed.mcp.entrypoints`, which imports no FastMCP.

**So, in Hotline:**

- **`backends.discovery`:**
  - `BACKENDS = Group(GROUP, base=Backend, name_attr="kind", required=True, distribution="kubed-hotline")`.
  - `discover()` returns `BACKENDS.discover()` after Hotline's own checks. Each failing check raises `BackendError`, a `TypeError`, that names the entry and its registrant and never a value:
    - `config` subclasses `BackendConfig`;
    - `config` declares `kind: Literal["<name>"]`;
    - **new:** every name in `agent_fields` is a field of `config`. This ends `_agent_properties`'s `KeyError`.
  - `discover()` is **no longer `@cache`d**. `Group` caches the imports and the union, so a loaded config's typing can't change. The checks are cheap. A test adds a backend with `with BACKENDS.add("echo", EchoBackend):`, and `discover()` sees it only inside the block.
- **`config._backend_entry`** calls `discover()`, then returns `BACKENDS.union("config", discriminator="kind")`. That is the same type as the hand-written union, for one kind and for more, so `generated/config.schema.json` must stay byte-identical. If it doesn't, keep the hand-written union and say why in the PR.
- **`BackendsComponent.register`** calls `mcp.add_group(BACKENDS)`, and stops registering each backend class with `mcp.singleton(cls)`.
  - The registry's `build` resolves `Implementations[Backend]` and calls `.load(cls.kind)`.
  - `registry.Build` stays the seam, so `tests/test_backends.py`'s hand-built registry is unchanged.
- **`_PLACEHOLDER` becomes the public `PLACEHOLDER`** in `base.py`, so `registry.py` imports no private name.
- **The stand-in notes go:** the `backends.discovery` bullet in `upstream/__init__.py`, and the quick-mcp#124 comment in `discovery.py`.

**This PR edits the spec pages (Task 12).** They live in the `wiki/` submodule, and the job commits them to the wiki's `issue-5` branch. They go live when the family PR merges, as #3's did.

### Not in this plan

- Resuming a stream from its `sequence_number`. BCK-5 names the cursor, and the adapter records it, but nothing reads it yet.
- The hub's halves, which are #6's:
  - redacting every backend's `status_message` (BCK-15);
  - deleting the context record on `forget_context` (BCK-17);
  - storing the cursor (BCK-19).
- Task and context records (DOM-8, DOM-9; #4), and the wire spellings of states and parts (#6, #7).
- The `a2a` backend (BCK-24 to BCK-26, BCK-28, BCK-30): a later epic.

## Global Constraints

- **Install** with `pip install -e ".[test,build]"` before running anything. A backend is an entry point, which exists only in an installed distribution.
- **The gate.** Every task ends with it, and every command in it must pass: CI's `Lint / Ruff` and `Test`, plus AGENTS.md's two generators. Run `ruff format .` first.
  ```bash
  ruff check . && ruff format --check . && pytest \
    && python scripts/generate_wiki.py --check \
    && python -m kubed.mcp.generate kubed.hotline.main:create_app --check
  ```
- **New modules:** `kubed/hotline/domain/ids.py`, `kubed/hotline/backends/sanitize.py` and `kubed/hotline/backends/mapping.py`. There's no new subpackage, so `[tool.setuptools].packages` stays as it is.
- **`backends/` imports nothing from the hub, a store or `kubed.hotline.config`.** Only `discovery.py` imports `kubed.mcp.entrypoints`, which loads no FastMCP. `test_schema_loads_no_fastmcp` holds this.
- **The signatures stay the skeleton's.** `agent` is the resolved `OpenAIResponsesConfig`, and `progress` is `backends.Progress`:
  - `send(agent, task, text, *, progress=None)`;
  - `answer(agent, task, input_id, approve, reason, *, progress=None)`;
  - `cancel(agent, task)`.
- **One `OpenAIResponsesBackend` serves every agent of its kind, concurrently.** `self` holds the client and nothing about an agent or a call.
- **Filling a blank deletes its `raise NotImplementedError(...)`.** `_ISSUE` goes with the last one (Task 8). After that, `grep -rn "hotline#5" kubed/` prints nothing.
- **Provider differences are config fields:** `continuity`, `approvals_url`, `conversations_url`, `body` and `stream`. Nothing reads the host or path of `url` to pick a behaviour.
- **An n8n item's `url` is never requested.** Only `approvals_url` joined with the part after `/approvals/` is.
- **n8n's webhook channel (BCK-29)** never receives a cancel (BCK-16) or a poll (BCK-18). Both depend on `body.background` and on an unfinished status, and an n8n entry never has either.
- **Every `status_message` passes `redact`** before a `TurnResult` leaves the backend (BCK-15).
- **Tests touch no network.** They use `httpx2.ASGITransport`, the test-only `StreamingASGITransport` or `httpx2.MockTransport`, and every host is under `example.com`. A test's agent is a real resolved config from `openai_agent()` or `n8n_agent()`; only the task is a fake.
- **Python 3.11 floor.** Every module starts with `from __future__ import annotations`. 88 columns.
- **kubed-mcp's error text is read off v0.10.0.** Where a test pins one, run it first and pin the real first line. Never loosen an assertion to a bare substring.
- **The PR takes the `no changelog` label.** Nothing reaches a user until the hub wires it in (#6).

## Review Focus

1. **A token from a mounted secret file that ends in `\n`.** The header must be `Bearer tok`. Task 5: `test_an_env_token_is_stripped`.
2. **Two agents on one backends entry, one of them with `body.tools`.** No turn changes the resolved config, whose nested `body` is shared with the entry, so every later request sends what the config says. Task 5: `test_request_body_leaves_the_resolved_config_as_it_was`. Task 6: `agent.body` is unchanged after an answer.
3. **An n8n approval `url` without a usable path:** no `/approvals/` segment, an empty path after it, or a `..` segment (percent-encoded too). The turn fails naming the item, and nothing is requested. Task 4.
4. **A gateway's `502` with an HTML body.** The turn fails with `the agent answered HTTP 502`, not a parse crash. Task 3.
5. **A third-party backend whose `__init__` asks for a type nobody registered.** Its first build fails with a `TypeError` naming the entry-point group, not a bare container `LookupError`. Task 11: `test_a_backend_that_cannot_be_built_names_its_group`.

The wiki plan's other Review Focus items stay pinned by its tests in Tasks 4–7: a stale `input_id`, `arguments` as a JSON string, a cut stream, two agents in flight, a first turn's conversation, and an answer under `conversation`.

---

### Task 1: Domain helpers: ids, timestamps and an agent's message (DOM-5, DOM-6)

**Files:**
- Create: `kubed/hotline/domain/ids.py`
- Modify: `kubed/hotline/domain/content.py` (`agent_message`) and `kubed/hotline/domain/__init__.py` (exports)
- Test: `tests/test_domain.py`

**Interfaces:**
- Produces, all exported from `kubed.hotline.domain`:
  - `utc_now() -> str`: ISO-8601 UTC ending in `Z`;
  - `new_id(prefix: str) -> str`: `f"{prefix}_{uuid4().hex}"`;
  - `agent_message(text: str) -> Message`: role `agent`, one `TextPart`, a new `msg_` id, and `created_at=utc_now()`.

- [ ] **Step 1: Write the failing tests:** `tests/test_domain.py` exactly as in the wiki plan's Task 1, Step 1. Its tests are `test_utc_now_is_iso_8601_ending_in_z`, `test_new_id_is_prefixed_and_unique` and `test_agent_message`.
- [ ] **Step 2: Run them.** `pytest tests/test_domain.py -v`. Expected: FAIL with `ImportError: cannot import name 'agent_message'`.
- [ ] **Step 3: Implement** as the wiki plan's Task 1, Step 3.
- [ ] **Step 4: Run** `pytest tests/test_domain.py tests/test_skeleton.py -v`, then the gate. Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat: domain helpers for ids, timestamps and an agent's message (#5)"`

---

### Task 2: Redaction, and the fakes the backend tests share (BCK-15)

**Files:**
- Create: `kubed/hotline/backends/sanitize.py`
- Create: `tests/mock_backends.py` (fakes only; Task 5 adds the mock servers)
- Test: `tests/test_backend_sanitize.py`

**Interfaces:**
- Produces:
  - `sanitize.redact(text: str, secrets: Iterable[str] = ()) -> str`. URL userinfo becomes `***@`, then each non-empty secret, longest first, becomes `***`.
  - `sanitize.USERINFO = re.compile(r"(?<=://)[^/\s'\"]+@")`.
  - In `tests/mock_backends.py`:
    - `FakeTask`;
    - `bearer(token) -> AgentAuth`;
    - `openai_agent(**overrides) -> OpenAIResponsesConfig`;
    - `n8n_agent(**overrides) -> OpenAIResponsesConfig`;
    - `text(result) -> str | None`.

    Their entries are the wiki plan's.

- [ ] **Step 1: Write the fakes and the tests.** Take both files from the wiki plan's Task 2, Step 1, with **patch 1**:
  - Add a helper `_resolved(entry, overrides) -> OpenAIResponsesConfig`. It returns `OpenAIResponsesConfig.model_validate({**entry, **overrides}, context={"resolving": True})`.
  - `openai_agent` and `n8n_agent` return `_resolved(entry, overrides)` in place of `OpenAIResponsesConfig(**{**entry, **overrides})`.
  - In `test_the_fakes_are_what_a_backend_is_handed`, add inside the loop: `assert agent.title == "Assistant", "only resolving sets an agent's title"`.
  - At the end of that test, add `assert openai_agent(title=None).title is None`.
- [ ] **Step 2: Run them.** `pytest tests/test_backend_sanitize.py -v`. Expected: FAIL with `ModuleNotFoundError: No module named 'kubed.hotline.backends.sanitize'`.
- [ ] **Step 3: Implement `sanitize.py`** as the wiki plan's Task 2, Step 3.
- [ ] **Step 4: Run** the file, then the gate. Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat: redact URL userinfo and secrets from a backend's messages (#5)"`

---

### Task 3: Mapping a response to a turn (BCK-6, BCK-17's mapping)

**Files:**
- Create: `kubed/hotline/backends/mapping.py`
- Test: `tests/test_backend_mapping.py`

**Interfaces:**
- Produces:
  - `failed(prior: Mapping[str, Any], message: str) -> TurnResult`;
  - `map_response(agent: OpenAIResponsesConfig, data: Mapping[str, Any], prior: Mapping[str, Any]) -> TurnResult`;
  - `map_error(status_code: int, body: bytes, prior: Mapping[str, Any]) -> TurnResult`.

  Their behaviour, messages and `backend_state` rules are exactly those of the wiki plan's Task 3 Interfaces block. `OpenAIResponsesConfig` is imported under `TYPE_CHECKING` only, because `openai_responses.py` imports this module.

- [ ] **Step 1: Write the failing tests:** `tests/test_backend_mapping.py` as in the wiki plan's Task 3, Step 1. That includes `test_a_non_json_error_names_the_status` (Review Focus 4).
- [ ] **Step 2: Run them.** Expected: FAIL with `ModuleNotFoundError: No module named 'kubed.hotline.backends.mapping'`.
- [ ] **Step 3: Implement the three functions.** Approval items are Task 4's: here they're left out of the artifacts and otherwise ignored.
- [ ] **Step 4: Run** the file, then the gate. Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat: map Responses API bodies and errors to a TurnResult (#5)"`

---

### Task 4: Approval items become pending inputs (BCK-7, BCK-8, BCK-9)

**Files:**
- Modify: `kubed/hotline/backends/mapping.py`
- Test: `tests/test_backend_mapping.py`

**Interfaces:**
- Produces `approval_path(url: str) -> str | None`, and the approval collection in `map_response`. This covers the prompt, the metadata, `backend_state["approvals"]` and both failure messages, exactly as the wiki plan's Task 4 Interfaces block gives them.

- [ ] **Step 1: Write the failing tests.** Change the imports and append the tests, as the wiki plan's Task 4, Step 1 does. They include `test_an_approval_url_without_a_usable_path_fails` (Review Focus 3).
- [ ] **Step 2: Run them.** Expected: FAIL with `ImportError: cannot import name 'approval_path'`.
- [ ] **Step 3: Implement** `approval_path` and the collection.
- [ ] **Step 4: Run** the file, then the gate. Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat: n8n and OpenAI approval items become pending inputs (#5)"`

---

### Task 5: Sending a turn (BCK-2, BCK-3, BCK-4, BCK-14, BCK-15, BCK-17), and the stripped env token

**Files:**
- Modify: `kubed/hotline/backends/openai_responses.py` (imports, `_token`, `auth_headers`, `request_body`, `_scrub`, `send`, `_exchange`, `_create_conversation`, `_request`)
- Modify: `kubed/hotline/backends/base.py` (`AgentAuth._resolve`; patch 3)
- Create: `tests/streaming_asgi.py`
- Modify: `tests/mock_backends.py` (imports, `Seen`, `client_for`, `N8nMock`, `OpenAIMock`)
- Test: `tests/test_backend_send.py`, `tests/test_config.py` (one test)

**Interfaces:**
- Produces, in `openai_responses.py`:
  - `auth_headers(agent) -> dict[str, str]` (BCK-2);
  - `request_body(agent, input: str | list[dict[str, Any]], cursor: str | None) -> dict[str, Any]` (BCK-3, BCK-4). It **starts from `copy.deepcopy(agent.body)`** (patch 2), then sets `input`, then `body[agent.continuity] = cursor` when a cursor is given, then `model` when it's set, then `stream`.
  - `_token(agent) -> str | None`.
  - `_scrub(agent, result) -> TurnResult`: `status_message` passed through `redact`, with the token as the secret.
  - `send`.
  - `_exchange(agent, task, url, body, progress, *, prior=None) -> TurnResult`, ending `return _scrub(agent, result)` (patch 7).
  - `_create_conversation(agent, prior) -> str | TurnResult`.
  - `_request(agent, method, url, body, prior, progress) -> TurnResult`.

  Behaviour and messages are as the wiki plan's Task 5 Interfaces block and Step 4 give them.
- Produces, in `tests/`: `StreamingASGITransport(app)`, `client_for(app, streaming=False)`, `Seen`, `N8nMock()` and `OpenAIMock(require_auth=True, stuck=False)`, as the wiki plan's Task 5, Step 1 gives them.

- [ ] **Step 1: Add the transport and the mocks:** `tests/streaming_asgi.py` and `tests/mock_backends.py`'s additions, verbatim from the wiki plan's Task 5, Step 1.
- [ ] **Step 2: Write the failing tests.**
  - `tests/test_backend_send.py`: as in the wiki plan's Task 5, Step 2, with these changes:
    - At the end of `test_the_first_turn_sends_body_then_hotlines_keys_and_no_cursor`, add `assert agent.body == body, "the resolved config is never changed"`.
    - Add this test after `test_request_body_puts_hotlines_keys_over_the_agents_body`:

      ```python
      def test_request_body_leaves_the_resolved_config_as_it_was() -> None:
          """The resolved config shares its nested values with the backends entry."""
          tools = [{"type": "mcp", "server_label": "ops"}]
          agent = openai_agent(model="gpt-5", body={"tools": tools, "input": "x"})
          before = agent.model_dump()
          body = request_body(agent, "hello", "resp_1")
          body["tools"][0]["server_label"] = "changed"
          assert body["tools"] is not agent.body["tools"]
          assert agent.model_dump() == before
      ```
  - `tests/test_config.py`, after `test_an_env_reference_in_hotline_backends_resolves`:

    ```python
    def test_an_env_token_is_stripped(monkeypatch) -> None:
        """A secret file's trailing newline never reaches a header (BCK-2)."""
        monkeypatch.setenv("ASSISTANT_TOKEN", "tok\n")
        config = agents(AGENT, backends=[with_auth(BEARER_REF)])
        assert config.backends[0].auth.token.get_secret_value() == "tok"
    ```
- [ ] **Step 3: Run them.** `pytest tests/test_backend_send.py "tests/test_config.py::test_an_env_token_is_stripped" -v`. Expected:
  - the send tests FAIL with `ImportError: cannot import name 'auth_headers'`;
  - the config test FAILS on `'tok\n' != 'tok'`.
- [ ] **Step 4: Implement.**
  - `base.py`: `AgentAuth._resolve` returns `SecretStr(value.strip())`. The emptiness check is unchanged.
  - `openai_responses.py`: as the wiki plan's Task 5, Step 4, with patches 2 and 7. Add `import copy`. The `.base` import already has `AgentUrl`.
  - `answer` and `cancel` keep their `NotImplementedError` until Tasks 6 and 8.
- [ ] **Step 5: Run** `pytest tests/test_backend_send.py tests/test_backend_mapping.py tests/test_backends.py tests/test_config.py tests/test_skeleton.py -v`, then the gate. Expected: PASS, with `generated/` unchanged.
- [ ] **Step 6: Commit.** `git commit -m "feat: openai_responses send with both continuity modes, against n8n and OpenAI mocks (#5)"`

---

### Task 6: Answering approvals (BCK-10, BCK-11, BCK-12, BCK-13)

**Files:**
- Modify: `kubed/hotline/backends/openai_responses.py` (`answer`)
- Test: `tests/test_backend_answer.py`

**Interfaces:**
- Produces `answer(...)` as the wiki plan's Task 6 gives it:
  - An unknown or no-longer-pending `input_id` raises `UnknownInputError` before any request.
  - An `openai` answer sends one `mcp_approval_response`, with `reason` as the item's own field, and exactly one cursor key.
  - An `n8n` answer posts to `approvals_url` joined with the stored path. It sends `{"approved": …}`, and `reason` only on a rejection. It never sends a `scope`.
  - While other inputs stay pending, the result stays `input_required` (BCK-12).
  - The cursor key is set on the copy `request_body` returns, never on `agent.body`.

- [ ] **Step 1: Write the failing tests:** `tests/test_backend_answer.py` as in the wiki plan's Task 6, Step 1. At the end of `test_openai_answers_resend_tools_and_continue_the_response`, add `assert agent.body == {"tools": [TOOL]}, "the resolved config is never changed"`.
- [ ] **Step 2: Run them.** Expected: all eight FAIL with `NotImplementedError: BCK-7 to BCK-13: kubed-io/hotline#5`.
- [ ] **Step 3: Implement `answer`** as in the wiki plan's Task 6, Step 3.
- [ ] **Step 4: Run** `pytest tests/test_backend_answer.py tests/test_backend_send.py -v`, then the gate. Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat: answer n8n and OpenAI approvals one input at a time (#5)"`

---

### Task 7: Streaming (BCK-5)

**Files:**
- Modify: `kubed/hotline/backends/openai_responses.py` (`_FINAL`, `_STARTED`, `_events`, `_read_stream`, and `_request`'s stream branch)
- Test: `tests/test_backend_stream.py`

**Interfaces:**
- Produces the SSE path exactly as the wiki plan's Task 7 Interfaces block gives it:
  - Parsing: `data:` lines dispatch on a blank line, the type is the JSON's `type`, and `[DONE]` ends the stream.
  - Text deltas await `progress`.
  - `_STARTED` events and unknown events are skipped.
  - A bare `error` event fails the turn.
  - A `_FINAL` event is mapped.
  - A stream that ends early fails with `the agent's stream ended before the response finished`.
  - The last `sequence_number` is kept in `backend_state`.

- [ ] **Step 1: Write the failing tests:** `tests/test_backend_stream.py` as in the wiki plan's Task 7, Step 1.
- [ ] **Step 2: Run them.** Expected: all six FAIL with `the agent's response is not JSON`.
- [ ] **Step 3: Implement** as in the wiki plan's Task 7, Step 3.
- [ ] **Step 4: Run** `pytest tests/test_backend_stream.py tests/test_backend_send.py tests/test_backend_answer.py -v`, then the gate. Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat: consume Responses SSE with progress callbacks (#5)"`

---

### Task 8: Cancellation (BCK-16)

**Files:**
- Modify: `kubed/hotline/backends/openai_responses.py` (`CANCEL_TIMEOUT` replaces `_ISSUE`; also `_Seen`, `cancel`, `_post_cancel`, `_exchange`, `_request` and `_read_stream`)
- Test: `tests/test_backend_cancel.py`

**Interfaces:**
- Produces, as the wiki plan's Task 8 gives them:
  - `CANCEL_TIMEOUT: float = 2.0`;
  - `_Seen(response_id: str | None = None)`, held per exchange and never on `self`;
  - `cancel(agent, task) -> None`, which posts only when `agent.body.get("background") is True` and a `response_id` is known, and never raises;
  - `_post_cancel(agent, response_id) -> None`, best effort and capped by `CANCEL_TIMEOUT`;
  - the shielded post in `_exchange` when the turn is cancelled.

- [ ] **Step 1: Write the failing tests:** `tests/test_backend_cancel.py` as in the wiki plan's Task 8, Step 1.
- [ ] **Step 2: Run them.** Expected: seven FAIL, as the wiki plan's Task 8, Step 2 lists. `test_cancelling_a_turn_closes_the_request_and_posts_nothing` already passes.
- [ ] **Step 3: Implement** as in the wiki plan's Task 8, Step 3, keeping `_exchange`'s `return _scrub(agent, result)` (patch 7).
- [ ] **Step 4: Run** `pytest tests/test_backend_cancel.py tests/test_backend_stream.py tests/test_backend_send.py tests/test_backend_answer.py -v`, then the gate. Expected: PASS, and `grep -rn "hotline#5" kubed/` prints nothing.
- [ ] **Step 5: Commit.** `git commit -m "feat: shielded cancellation and best-effort background cancel (#5)"`

---

### Task 9: Polling a background response (BCK-18)

**Files:**
- Modify: `kubed/hotline/backends/openai_responses.py` (`POLL_INTERVAL`, `_UNFINISHED`, `_exchange`)
- Test: `tests/test_backend_background.py`

**Interfaces:**
- Produces:
  - `POLL_INTERVAL: float = 2.0`;
  - `_UNFINISHED = frozenset({TaskState.SUBMITTED, TaskState.WORKING})`;
  - `_exchange`'s poll loop, inside its `fail_after(agent.timeout)`, as the wiki plan's Task 9, Step 3 gives it, ending `return _scrub(agent, result)`.

- [ ] **Step 1: Write the failing tests:** `tests/test_backend_background.py` as in the wiki plan's Task 9, Step 1.
- [ ] **Step 2: Run them.** Expected: the three `OpenAIMock` tests FAIL with `AttributeError` (no `POLL_INTERVAL`). The n8n test already passes; it pins BCK-29.
- [ ] **Step 3: Implement the poll.**
- [ ] **Step 4: Run** `pytest tests/test_backend_background.py tests/test_backend_cancel.py tests/test_backend_send.py -v`, then the gate. Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "feat: poll background responses until they finish (BCK-18, #5)"`

---

### Task 10: A configured agent end to end

**Files:**
- Test: `tests/test_backend_configured.py`

**Interfaces:**
- Consumes:
  - `create_app({"backends": [...], "agents": [...]})`;
  - `mcp.override(httpx2.AsyncClient, client)`;
  - `await mcp.resolve(BackendRegistry)`;
  - `Line.send` and `Line.answer`.
- Produces nothing new: the test pins the wiring.

- [ ] **Step 1: Write the test** as in the wiki plan's Task 10, Step 1, with **patch 4**:
  - drop `from kubed.hotline.upstream.routes import resolve`;
  - the registry line reads `line = await (await mcp.resolve(BackendRegistry)).line("assistant")`.

  The agents have no `title`, so `AgentEntry` defaults it to the name, and the prompt starts with `assistant`.
- [ ] **Step 2: Run it.** `pytest tests/test_backend_configured.py -v`. Expected: PASS.
- [ ] **Step 3: Run the gate.** Expected: PASS.
- [ ] **Step 4: Commit.** `git commit -m "test: a configured agent takes a turn and an answer through the registry (#5)"`

(The wiki plan's Task 10 Steps 3 and 5, the spec marks and the wiki commit, move to Task 12.)

---

### Task 11: Discovery on kubed-mcp's `Group`, built through `Implementations[Backend]` (BCK-20 to BCK-23)

**Files:**
- Modify: `kubed/hotline/backends/discovery.py` (`BACKENDS`, `discover`, `_checked`; drop `@cache`, the `entry_points` import and the quick-mcp#124 comment)
- Modify: `kubed/hotline/backends/base.py` (`_PLACEHOLDER` → `PLACEHOLDER`, both uses)
- Modify: `kubed/hotline/backends/registry.py` (import `PLACEHOLDER`)
- Modify: `kubed/hotline/backends/__init__.py` (export `BACKENDS`)
- Modify: `kubed/hotline/config.py` (`_backend_entry`; drop `Union` and the `noqa`)
- Modify: `kubed/hotline/components.py` (`BackendsComponent.register` and its docstring)
- Modify: `kubed/hotline/upstream/__init__.py` (drop the `backends.discovery` bullet)
- Modify: `AGENTS.md` (one Learned invariant)
- Test: `tests/test_backends.py`

**Interfaces:**
- Consumes, from `kubed.mcp.entrypoints`: `Group`, `Implementations`. From `QuickMCP`: `add_group(group) -> None` and `resolve(key)`.
- Produces:
  - `discovery.BACKENDS = Group(GROUP, base=Backend, name_attr="kind", required=True, distribution="kubed-hotline")`.
  - `discover() -> dict[str, type[Backend]]`: `{name: _checked(name, cls) for name, cls in BACKENDS.discover().items()}`. Not cached.
  - `_checked(name: str, cls: type[Backend]) -> type[Backend]`. Each failing check raises `BackendError` with the prefix `f"backend {name!r} ({BACKENDS.registered_by(cls)}): "`, followed by one of:
    - `config must subclass BackendConfig`;
    - `f"{model.__qualname__} must declare kind: Literal[{name!r}], so an entry is validated as its own kind"`;
    - `f"agent_fields names {field}, which {model.__qualname__} does not have"`, for the first field of `agent_fields` that isn't in `model.model_fields`.
  - `base.PLACEHOLDER`, public.
  - `kubed.hotline.backends.BACKENDS`, also in `__all__`.
  - `config._backend_entry()`: calls `discover()` (Hotline's checks first), then returns `BACKENDS.union("config", discriminator="kind")`.
  - `BackendsComponent.register`:
    - imports `Implementations` from `kubed.mcp.entrypoints`, and `BACKENDS` and `Backend` from `.backends`, inside `register`;
    - registers the `httpx2.AsyncClient` as now;
    - calls `mcp.add_group(BACKENDS)`;
    - defines a closure `async def build(cls)` that returns `await (await mcp.resolve(Implementations[Backend])).load(cls.kind)`;
    - registers `BackendRegistry` with `lambda: BackendRegistry(backends, agents, kinds, build)`.

    The closure is never handed to the container as a factory, so its annotations are never evaluated in this module.

- [ ] **Step 1: Rewrite the discovery tests** in `tests/test_backends.py`:
  - Imports: add `BACKENDS` from `kubed.hotline.backends`; drop `from kubed.hotline.backends.discovery import _checked`; add `from kubed.mcp.entrypoints import Implementations`.
  - Add `class Unregistered:` (docstring "Nothing registers it.") at module level.
  - Replace the four `_checked` tests (`test_discovery_accepts_a_well_formed_backend` to `test_discovery_refuses_a_config_that_does_not_narrow_kind`) with these. Each pins the first line of the real message, read by running it first:
    - `test_discovery_accepts_a_well_formed_backend`. Inside `with BACKENDS.add("echo", EchoBackend):`, `discover()["echo"] is EchoBackend`. After the block, `"echo" not in discover()`.
    - `test_discovery_refuses_what_is_not_a_backend`. `BACKENDS.add("echo", object)` raises `TypeError`, matching `backends.hotline.kubed.io: 'echo' is not a subclass of`.
    - `test_discovery_refuses_a_name_that_is_not_the_kind`. `BACKENDS.add("other", EchoBackend)` raises `TypeError`, matching `'other' has 'kind' = `.
    - `test_discovery_refuses_a_config_that_does_not_narrow_kind`. `Loose(EchoBackend)` has `config = BackendConfig`. Inside `with BACKENDS.add("echo", Loose):`, `discover()` raises `BackendError`, matching `r"backend 'echo' \(an added implementation\): BackendConfig must declare kind: Literal\['echo'\]"`.
    - `test_discovery_refuses_a_config_that_is_not_a_backend_config`. A subclass with `config = dict`; `discover()` raises `BackendError`, matching `config must subclass BackendConfig`.
    - `test_discovery_refuses_agent_fields_its_config_lacks` (new). A subclass with `agent_fields = ("shout", "volume")`; `discover()` raises `BackendError`, matching `r"agent_fields names volume, which EchoConfig does not have"`.
    - `test_a_backend_that_cannot_be_built_names_its_group` (new; Review Focus 5). `Needy(EchoBackend)` has `kind = "needy"` and `__init__(self, nothing: Unregistered)`. `mcp = create_app()`. Inside `with BACKENDS.add("needy", Needy):`, `implementations = await mcp.resolve(Implementations[Backend])`, and `await implementations.load("needy")` raises `TypeError` matching `backends\.hotline\.kubed\.io`.
  - Keep `test_the_built_in_is_registered_through_the_group_like_any_other`. It still asserts `discover() == {"openai_responses": OpenAIResponsesBackend}`.
  - Keep `test_the_container_builds_a_backend_with_what_its_init_asks_for`, `test_a_configured_agent_reaches_its_backend` and `test_a_test_replaces_a_backend_with_an_override` unchanged. The last one now proves an override wins over `Implementations.load`.
- [ ] **Step 2: Run them.** `pytest tests/test_backends.py -v`. Expected: FAIL with `ImportError: cannot import name 'BACKENDS'`.
- [ ] **Step 3: Implement** every change in the Interfaces block, in the files listed. Then:
  - Update `BackendsComponent`'s docstring: "registers the backends' entry-point group, so the container builds each backend through `Implementations[Backend]`".
  - Add to AGENTS.md's Learned invariants: "**Discovery is kubed-mcp's `Group`.** `backends.discovery.BACKENDS` plus Hotline's checks; the container builds a backend through `Implementations[Backend]`. A test adds a backend with `with BACKENDS.add(name, cls):`, never by editing entry points; `discover()` isn't cached, so the addition is seen only inside the block."
- [ ] **Step 4: Run** `pytest tests/test_backends.py tests/test_config.py tests/test_main.py tests/test_backend_configured.py -v`, then the gate.
  - Expected: PASS.
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check` passes with **no** regeneration. If the schema moved, revert `_backend_entry` to the hand-written union and record why in the PR.
  - `test_schema_loads_no_fastmcp` passes.
- [ ] **Step 5: Commit.** `git commit -m "refactor: discover backends with kubed-mcp's Group and build them through Implementations (#5)"`

---

### Task 12: The spec pages: the marks, BCK-21 and BCK-23, and the replaced plan

Prose only, in the `wiki/` submodule, so there's no test cycle. Write it last, so it describes what Tasks 1–11 built.

**Files:**
- Modify: `wiki/superpowers/specs/backends.md`
- Modify: `wiki/superpowers/plans/2026-12-03-responses-adapter.md` (its History header)

- [ ] **Step 1: Rewrite BCK-21 and extend BCK-23.** Each row keeps its number and position.
  - **BCK-21:**
    > Discovery is `kubed-mcp`'s entry-point `Group` over `backends.hotline.kubed.io` (base `Backend`, name attribute `kind`, required), plus Hotline's own checks. Each entry is imported once per process. Discovery fails, naming the entry and never a value, when: an entry isn't a `Backend` subclass; its name isn't the class's `kind`; two distributions register one name; the group is empty, which says the package isn't installed; its `config` doesn't subclass `BackendConfig` or doesn't declare `kind: Literal["<name>"]`; or its `agent_fields` names a field its `config` doesn't have.
  - **BCK-23:** append "The container builds it through `Implementations[Backend]`, which `kubed-mcp` injects for the group."
- [ ] **Step 2: Move the *(proposed)* marks.**
  - **Drop the mark from:** BCK-1 to BCK-14, BCK-16, BCK-18, BCK-20, BCK-21, BCK-23 and BCK-29.
  - **Keep it on:**
    - BCK-15, BCK-17 and BCK-19: the hub's halves are #6's;
    - BCK-22: `card_url` is the `a2a` backend's;
    - BCK-24 to BCK-26, BCK-28 and BCK-30.
- [ ] **Step 3: Mark the wiki plan replaced.** Append to the History blockquote on line 1 of `wiki/superpowers/plans/2026-12-03-responses-adapter.md`:
  > **Replaced 2026-12-04** by the hotline repo's `docs/superpowers/plans/2026-12-04-responses-adapter.md` (PR #29). That plan carries Tasks 1–10 over with #5's patches and adds the `Group` port. Read it beside this one.

  Leave the rest of the page as it is: the replacing plan cites its code blocks.
- [ ] **Step 4: Run the checks.** `ruff check . && ruff format --check . && pytest && python scripts/generate_wiki.py --check`. Expected:
  - PASS;
  - `git -C wiki status --short` lists exactly the two files;
  - `grep -n "(proposed)" wiki/superpowers/specs/backends.md` lists BCK-15, BCK-17, BCK-19, BCK-22, BCK-24, BCK-25, BCK-26, BCK-28 and BCK-30, and nothing else.
- [ ] **Step 5: Leave the edits in the working tree.** The job commits `wiki/` to the wiki's `issue-5` branch and moves the submodule pointer in this PR. Don't push the wiki's `master`: `wiki.yml` publishes it from `main` when the family PR merges.

---

## Spec coverage

| Requirement | Task |
|---|---|
| DOM-5, DOM-6 (making a message: ids, timestamps) | 1 |
| DOM-8 (`task_id`, `backend_state`, `pending_inputs` as `BackendTask`) | The skeleton; `FakeTask` in 2 |
| BCK-1 | The skeleton's interface; 5–9 fill it; 10 end to end |
| BCK-2, BCK-3, BCK-14 | 5 (and the stripped token, patch 3) |
| BCK-4 | 5 (one cursor key; a first turn's conversation); 6 (an OpenAI answer's cursor) |
| BCK-5 | 7 |
| BCK-6 | 3 |
| BCK-7, BCK-8, BCK-9 | 4 (mapping); 6 (the join on answer) |
| BCK-10 to BCK-13 | 6 |
| BCK-15 | 2 (`redact`); 5 (`_scrub` on every result); the hub's half is #6 |
| BCK-16 | 5 (the request closed, shielded); 8 |
| BCK-17 | 3 (`forget_context`); 5 (n8n end to end); the record's deletion is #6 |
| BCK-18 | 9 |
| BCK-19 | The skeleton's `TurnResult`; 3 and 5 (the cursor sent and returned); the hub's half is #6 |
| BCK-20, BCK-21, BCK-23 | 11; 12 (the rows) |
| BCK-22 | The skeleton and #3; 11 adds the `agent_fields` check |
| BCK-27 | #3 builds the resolution; every test here is handed a resolved config (patch 1); 10 holds it end to end |
| BCK-29 | 8 (no cancel); 9 (no poll); `N8nMock` (only `/responses` and `/approvals/…`, always `completed`) |
| The marks, and the replaced wiki plan | 12 |
