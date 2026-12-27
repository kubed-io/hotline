# Credentials take references, and `{env:}` goes: Implementation Plan (#168)

> **History.** Planned on 2026-12-27 on the branch `issue-168`, against `issue-169`, from #168's
> spec, which the epic's agent approved for Dr K. It is wave 1 of the epic's plan
> (`2026-12-27-agents-on-other-servers.md`, decision 1). This plan finishes the epic's CFG-21 to
> CFG-23 rather than replacing them: `headers` moved from CFG-21 to BCK-24 for #24, at the epic
> agent's word, and CFG-22 and CFG-23 gained their details. The built rows this change rewrites
> carry a "Mismatch: the code …" note until the task that makes them true deletes it. The epic's
> agent added A2A-5, A2A-7 and MCP-23 to the rows tied to offline, and the A2A case of the
> two-agents test. The `kubed-mcp` 0.18.2 facts were tried on that release itself. Line numbers
> were checked against the branch at planning time. The spec carries no history; this plan holds
> the order and the decisions.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A backend's and a notifier's token, a backend's `events_secret` and a secret `params`
value are `kubed-mcp` references. `{env: NAME}` is refused, and a reference that finds nothing
stops only what needs it.

**Architecture:** The three fields become `kubed-mcp` items with `references="optional"`. A
missing reference then loads, and raises `kubed.mcp.ConfigError` only when it is read, and no
validator reads one. A token is read where it is used: a failed read is `NoCredential`, which
fails the turn with one fixed text. A `params` value is read once, when `BackendRegistry` is built
as the server starts. An agent whose read fails keeps its card and is `offline`, which every door
already refuses.

**Tech Stack:** Python 3.11+, pydantic 2, `kubed-mcp` `>=0.18.2,<0.19` (`kubed.mcp.Field`,
`ConfigError`, `load_config`), pytest.

**Spec:** the wiki's `superpowers/specs/`: CFG-21, CFG-22 and CFG-23 *(proposed)*, CFG-2
*(to go)*, and the Mismatch notes under CFG-8, CFG-15, CFG-16, CFG-17, CFG-19 (`config.md`),
BCK-15, BCK-27, BCK-33, BCK-34 (`backends.md`), DOM-1 (`domain.md`), MCP-9, MCP-19, MCP-23
(`mcp-surface.md`), A2A-5, A2A-7 (`a2a.md`) and HTTP-1 (`http.md`).

---

## Design

### Decided

1. **The pin** is `kubed-mcp[tasks,store]>=0.18.2,<0.19` and `kubed-mcp[telemetry]>=0.18.2,<0.19`
   (`pyproject.toml:46`, `:62`). Alone, it changes only `generated/` (`"references": true` on five
   items) and `wiki/Endpoints.md` (`/health`'s `config` block).
2. **Each credential is an item with `references="optional"`.**
   - `AgentAuth.token` (`backends/base.py:226`) and `BackendConfig.events_secret` (`:142`) become
     `SecretStr | None`, through `kubed.mcp.Field`.
   - `AgentEntry.params` (`:319`) becomes `dict[str, str | SecretStr]`. `kubed.mcp.Field` refuses
     `json_schema_extra=`, so `params` keeps pydantic's `Field`, with
     `json_schema_extra={"propertyNames": {"pattern": PARAM_KEY}, "references": "optional"}`.
     `"references"` is the key `kubed.mcp.Field` itself writes there.
   - In that union, `kubed-mcp` makes a value a reference only when a connection answers its
     scheme (CFG-21).
3. **No validator reads a credential.** In `mode="before"`, a literal reaches a validator as `str`
   and a reference as a `SecretStr`. A `bool()` of a held reference is always true and reads
   nothing. So:
   - `{env: NAME}` is refused while it is still a `Mapping`, in a `mode="before"` validator on each
     field, with `ENV_GONE`. A `params` value is checked one by one, and the error names
     `params`, never the key.
   - A blank token is refused only as a literal. A `mode="before"` model validator on `AgentAuth`
     reads the raw `token`. With a `type` other than `none`, it refuses a token that is absent,
     `None`, or a `str` that is blank once stripped, with today's text,
     `auth type <type> needs a token` (`:242`). It never strips the value it keeps.
   - `events_secret`'s base64 check runs in `mode="before"` on a `str` only, on the text as given.
     Neither it nor `webhooks.key_of` calls `.strip()` any more.
   - An unknown scheme on a token or an `events_secret` is `kubed-mcp`'s to refuse as the
     lifespan is entered (CON-6). Hotline only stops reading it at load.
4. **`NoCredential` is the one signal of a credential that can't be read.**
   `class NoCredential(Exception)` and `NO_CREDENTIAL = "the agent's backend has no credential"`
   live in `backends/base.py`, exported from `backends`. `base.auth_headers` raises it when the
   token's read raises `ConfigError`. `BackendRegistry.line` and `resolved` raise it for an
   unresolved agent (Decided 6). The hub maps it:
   - A turn (`hub/hub.py:1404-1423`): `except NoCredential` before `except Exception` gives
     `TurnResult(state=FAILED, status_message=NO_CREDENTIAL)`, logged at WARNING by type.
   - `check_job` (`:1691`): `NoCredential` from `_line` is `_fail_job(record, NO_CREDENTIAL,
     limit=True)`, as `KeyError` is `AGENT_GONE`. `NoCredential` from `line.check` falls to the
     existing `except Exception`, so the check is armed again (CFG-23).
   - `job_lapsed` (`:1750`): `NoCredential` from `_line` writes `NO_CREDENTIAL` (BCK-34).
   - `_cancel_backend` (`:1985`) already logs any failure by type and sends nothing.
   - `_on_backend` (`:1900`) is False for an unresolved agent, so an event acts on none of its
     tasks, and its `check:` timer fails it instead.
5. **`openai_responses` sends nothing without its token.** `_request`, `_create_conversation` and
   `_post_cancel` build their headers through `auth_headers`, so `NoCredential` comes before any
   request. `_exchange` and `check` let it out to the hub. `_post_cancel` catches it with its
   other failures, logged at DEBUG. `_token` (`:214`) returns None when its read raises
   `ConfigError`, so `_scrub` never raises.
6. **`params` are checked at load with no read, and read once as the server starts.**
   `resolve(entry, backend, kinds=None, *, read: bool = True)`:
   - With `read=False`, each `params` value that is a `SecretStr` fills its placeholder with
     `UNREAD = "unread"`. Every load-time caller passes it: `config._entries_hold_together`
     (`config.py:281`), and `job_timeouts` (`:372`), which `components.py:246` also calls.
   - With `read=True`, a `ConfigError` from a value's read raises
     `UnreadParam(agent: str, key: str)`, a new `Exception` in `registry.py`. It never chains
     the `ConfigError`, whose text names the reference.
   - `BackendRegistry.__init__` resolves with `read=True`. On `UnreadParam` it keeps the agent
     with no resolved config and logs one WARNING, `agent <namespace>/<name>: params key <key>
     could not be read; it is offline until a restart`. On a `ValueError` from `resolve` (a read
     value whose URL CFG-3 refuses), it does the same, with `agent <namespace>/<name>: its params
     leave a URL that is refused; it is offline until a restart`. Neither text quotes a value or
     `resolve`'s own message.
   - `resolved()` and `line()` raise `NoCredential` for such an agent. `kind()` reads the agent's
     backends entry, so it serves both. `is_resolved(name, namespace="default") -> bool` says
     which.
   - `BackendsComponent` builds the registry once, in `start`. The `register` factory and `start`
     share one closure, so the singleton is that same instance whichever runs first. `health`
     (`components.py:105`) reports `offline` for an agent that is disabled or unresolved. Before
     the registry is built, it reports `enabled` alone, as today. That is a test app that never
     ran its lifespan.
7. **An unresolved agent's card is `offline`** (DOM-1). `Directory._card` (`hub/directory.py:213`)
   gives `status="offline"` when the agent isn't enabled or isn't resolved. When there is no
   resolved config, it reads `kind` and `stream` from the backends entry
   (`BackendRegistry.entry(entry.backend)`). Every door already refuses an offline card, so no
   door changes:
   - `Directory.online`, through `require`, refuses a send and an answer by `task_id` alike
     (`Hub.accept`, `hub.py:547`), on MCP and on A2A;
   - A2A's card routes give 404 (`a2a/routes.py:110`);
   - MCP-19's card read refuses.

   `a2a/routes.py:55`'s `NO_AGENT` becomes `"No such agent, or it is offline."`.
8. **`secrets_of` skips a secret whose read raises `ConfigError`** (`backends/sanitize.py:36`), so
   redaction never fails a turn.
9. **The webhook notifier** (`notifiers/webhook.py:55`) turns `NoCredential` from `auth_headers`
   into `NotifyFailed("no credential")`.
10. **An event's key is read before its signature.** `Hub.job_event` (`hub.py:1826`) calls
    `key = webhooks.key_of(secret)` first. A `ValueError`, `ConfigError` included, logs one
    WARNING, `backend <name>: its events_secret can't be read (<Type>)`, and raises
    `EventsOff(EVENTS_OFF)`. Then `webhooks.verify(key: bytes, delivery, now)` takes the key, not
    the secret, so a missing secret is never a 401.
11. **`EnvRef` and `read_env` go** (`base.py:198-216`, `backends/__init__.py:23,47`) in Task 4,
    once nothing reads them. `ENV_GONE = "{env: NAME} is no longer read: write env://NAME in its
    place"` lives in `base.py` from Task 1.
12. **A test that uses a reference loads a file.** A config given in code can't hold one, and
    `load_config(config=…, environ=…)` is a `TypeError`. `tests/fakes.py` gains
    `load_file(tmp_path: Path, text: str, **environ: str) -> LoadedConfig`. It writes
    `config.yaml` and returns
    `load_config(components=components(), environ={"CONFIG_FILE": str(path), **environ})`. An app
    is `build(load_file(...))`. A test of a literal keeps `create_app({...})`.
13. **The marks.** Each task deletes the Mismatch notes of the rows it makes true:
    - Task 1: CFG-17 and CFG-19.
    - Task 3: CFG-15.
    - Task 4: CFG-16 and BCK-15. CFG-8's note loses its `{env:}` half, and CFG-22 loses
      *(proposed)*.
    - Task 5: CFG-8, BCK-27, DOM-1, MCP-9, MCP-19, MCP-23, A2A-5, A2A-7 and HTTP-1. CFG-21 loses
      *(proposed)*, since its `params` value is read when the registry is built.
    - Task 6: BCK-33 and BCK-34. CFG-23 loses *(proposed)*.
    - Task 7: CFG-2 is deleted.

### Global Constraints

- Python 3.11 floor: no 3.12+ syntax. FastMCP and MCP symbols only through `kubed.mcp` in
  production code. `ConfigError` comes from `kubed.mcp`, and no production code names
  `_ReferencedStr` or anything else under `kubed.mcp._*`.
- CFG-21's last paragraph and CFG-22 hold for every text a task adds. A `ConfigError`'s own text
  names its reference, so only its type is ever logged.
- No task changes a file under `.github/`, and CI needs no change.
- Every test that writes `{env:}` for a field a task changes moves, in that task, to a literal or
  to `load_file`. `grep -rn '"env"' tests/` lists them. The hits in `test_backend_mapping.py`,
  `mock_backends.py` and `test_packaging.py` are unrelated.
- A task that changes `examples/config.yaml`, a config model, a route's text or the pin
  regenerates `generated/` (`python -m kubed.mcp.generate kubed.hotline.main:create_app --write`)
  and the wiki pages (`python scripts/generate_wiki.py`).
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

1. **A token env var with a trailing newline** is sent as written. httpx2 refuses the header, the
   turn fails, and nothing stored or logged holds the token (Task 2).
2. **A token file that appears after the start** is used from the next turn on (Task 2).
3. **`{env: X}` in `HOTLINE_BACKENDS`' JSON** is refused with the file's words (Task 1).
4. **A `params` value of `https://example.com/x`** fills its URL as text (CFG-21; Task 4).
5. **The sole agent unresolved:** the server serves, its default card is `404`, and `GET /agents`
   lists it `offline` (Task 5).

---

### Task 1: The pin, and a token that takes references

**Files:**
- Modify:
  - `pyproject.toml:46,62`;
  - `kubed/hotline/backends/base.py` (`ENV_GONE`, `AgentAuth`);
  - `examples/config.yaml` (its `auth.token` lines only);
  - `tests/fakes.py` (`load_file`);
  - `tests/test_upstream_pins.py:1` (its docstring's `0.17`).
- Test: `tests/test_config.py`, and the token cases moved per the constraints
  (`tests/test_config.py:59` `BEARER_REF`, `tests/test_backend_configured.py`,
  `tests/test_notifiers.py`).
- Regenerate: `generated/`, `wiki/Endpoints.md`, `wiki/Configuration.md`.
- Spec: delete the Mismatch notes under CFG-17 and CFG-19.

**Interfaces:**
- Produces:
  - `base.ENV_GONE: str`;
  - `AgentAuth.token: SecretStr | None`, an optional reference;
  - `tests.fakes.load_file(tmp_path, text, **environ) -> LoadedConfig`.

**Seams:**
- **`load_file`,** `kubed-mcp`'s `load_config` over a file and an `environ`. It catches a
  reference that isn't followed, `{env:}` still taken, a load that reads a missing reference, and
  a blank literal let through.
- **`base.auth_headers(resolved.auth)`** on an agent `resolve` gave. It catches a token read once
  and kept, so that a rotation isn't seen.
- **The app's lifespan** (`tests/served.py`'s `serving`). It catches an unknown scheme refused at
  load rather than at the start.

- [ ] **Step 1: Write the failing tests** in `tests/test_config.py`:
  - `test_a_token_follows_a_file_and_reads_it_again`: `token: file://<tmp>/tok`, the file
    holding `one\n`, gives `{"Authorization": "Bearer one"}`. After `two` is written to the
    file, it gives `Bearer two`, with no reload.
  - `test_an_env_token_is_taken_as_written`: `env://TOK` with `TOK=" tok "` gives `Bearer  tok `.
  - `test_env_form_is_refused`, parametrized over a backend's `auth`, a `webhook` notifier's
    `auth`, and the backend given as JSON in `HOTLINE_BACKENDS`. The `ConfigError` contains
    `ENV_GONE` and `auth.token`, and neither the variable's name nor its value.
  - `test_a_missing_token_reference_loads`: `env://NOPE`, with no `NOPE`, loads.
  - `test_a_blank_literal_token_fails_the_load`, parametrized `""`, `"   "` and absent, with
    `type: bearer`. The `ConfigError` contains `auth type bearer needs a token`.
  - `test_the_server_token_reference_must_be_found`: `auth: {token: env://NOPE}`, the server's
    own section, fails the load.
  - `test_an_unknown_scheme_is_refused_at_the_start`: `token: vault://a/b` loads. Entering the
    lifespan of `build(loaded)` raises `ConfigError` naming `auth.token`, with no `vault` in its
    text.
- [ ] **Step 2: Run them:** `pytest tests/test_config.py -k "token or env_form or scheme"`. They
  fail: `env://` is a literal, and `{env:}` is read.
- [ ] **Step 3: Implement** Decided 1, and Decided 2 and 3 for `AgentAuth`. Move the token's
  `{env:}` tests and the example's token lines. The example-config tests in `test_config.py` give
  `ASSISTANT_TOKEN` in the load's `environ`, or keep `monkeypatch.setenv` where that load reads
  `os.environ`.
- [ ] **Step 4: Regenerate,** delete the two Mismatch notes, and run the checks.

### Task 2: A token that finds nothing fails only what needs it

**Files:**
- Modify:
  - `kubed/hotline/backends/base.py` (`NoCredential`, `NO_CREDENTIAL`, `auth_headers`);
  - `kubed/hotline/backends/__init__.py`;
  - `kubed/hotline/backends/sanitize.py` (`secrets_of`);
  - `kubed/hotline/backends/openai_responses.py` (`_token`, `_post_cancel`);
  - `kubed/hotline/hub/hub.py` (the turn's `except`);
  - `kubed/hotline/notifiers/webhook.py`.
- Test: `tests/test_references_e2e.py` (new), `tests/test_backend_sanitize.py`,
  `tests/test_notifiers.py`.

**Interfaces:**
- Consumes: `load_file` (Task 1).
- Produces: `backends.NoCredential(Exception)` and `backends.NO_CREDENTIAL: str`. `auth_headers`
  raises `NoCredential`, and `secrets_of` never raises on a reference.

**Seams:**
- **An app over a loaded file, served:** `build(load_file(...))` under `serving`, with the mock
  backend behind it, sent to through the MCP client. It catches:
  - a request sent without its token;
  - a turn failed with the generic text;
  - a check not armed again;
  - a cancel that is sent;
  - a raise out of redaction;
  - a second backend that is harmed.
- **`secrets_of`** on a config that holds references. It catches a missing reference that raises,
  and a present one that isn't scrubbed.
- **`WebhookNotifier.notify`.** It catches a missing token that escapes as anything but
  `NotifyFailed`.

- [ ] **Step 1: Write the failing tests.** In `tests/test_references_e2e.py`, two backends share
  one mock: `a`, with `token: file://<tmp>/a`, and `b`, with a literal token.
  - `test_a_missing_token_fails_only_its_backends_turn`, parametrized over a missing file and
    `env://TOK` with `TOK="   "`, which `kubed-mcp` reads as unset:
    - a send to `a`'s agent ends `failed` with `NO_CREDENTIAL`, and the mock got no request for
      `a`;
    - a send to `b`'s agent completes;
    - `a`'s agent is listed `online`;
    - `/health`'s `config.failed` has a key with `auth.token` in it.
  - `test_a_token_file_that_appears_is_used_next`: after that, write the file. The next send to
    `a` completes, and the mock saw `Bearer <the file's text>`.
  - `test_an_unread_token_check_is_armed_again`: a background turn on `a` returns pending while
    the file exists. Delete the file and fire its check, as `tests/test_jobs_e2e.py` fires one.
    The task stays `working`, and a later `check:` is armed.
  - `test_a_cancel_without_its_token_sends_nothing`: the same pending task, file deleted,
    cancelled. It ends `canceled`, and the mock got no cancel request.
  - `test_a_newline_in_an_env_token_leaks_nothing`: `env://TOK` with `TOK="s3cr3t\n"`. The turn
    ends `failed`, and neither the stored task nor the log has `s3cr3t`.
  - In `tests/test_backend_sanitize.py`: `test_secrets_of_skips_a_reference_that_finds_nothing`
    and `test_secrets_of_gives_a_referenced_secret`, on `load_file` configs.
  - In `tests/test_notifiers.py`: `test_a_missing_notifier_token_is_a_failed_send`. `notify`
    raises `NotifyFailed("no credential")`, and no request reaches the mock.
- [ ] **Step 2: Run them:** `pytest tests/test_references_e2e.py tests/test_backend_sanitize.py
  tests/test_notifiers.py`. They fail on a `ConfigError` raised out of `auth_headers` and
  `secrets_of`.
- [ ] **Step 3: Implement** Decided 4's turn, 5, 8 and 9.
- [ ] **Step 4: Run the checks.**

### Task 3: `events_secret` takes references

**Files:**
- Modify:
  - `kubed/hotline/backends/base.py` (`events_secret`, `_resolve_events_secret`);
  - `kubed/hotline/backends/webhooks.py` (`verify`, `key_of`);
  - `kubed/hotline/hub/hub.py` (`job_event`);
  - `examples/config.yaml` (its `events_secret`).
- Test: `tests/test_job_events.py`, `tests/test_webhooks.py`, `tests/test_config.py:1007`,
  `tests/test_backend_sanitize.py`.
- Regenerate: `generated/`, the wiki pages.
- Spec: delete CFG-15's Mismatch note.

**Interfaces:**
- Consumes: `ENV_GONE` (Task 1).
- Produces: `webhooks.verify(key: bytes, delivery: Delivery, now: float) -> None`, and
  `webhooks.key_of(secret: SecretStr) -> bytes`, which raises `ValueError` (`ConfigError`
  included).

**Seams:**
- **`POST /backends/{name}/events`** on an app over a loaded file, posting a signed delivery as
  `tests/test_job_events.py` does. It catches a 401 or a 500 where CFG-23 gives 404, a secret
  read at load, and a log that quotes the value.
- **`load_file`.** It catches `{env:}` still taken, and a bad literal let through.
- **`webhooks.verify`.** Its existing tests move to the key.

- [ ] **Step 1: Write the failing tests:**
  - `test_events_follow_a_referenced_secret`: with `events_secret: file://<tmp>/s`, a signed
    delivery is taken.
  - `test_an_unread_events_secret_refuses_as_none`, parametrized over a missing file, an
    `env://` variable set to `"  "`, and a file whose text isn't base64. The load succeeds. A delivery, signed or not, is `404` with
    `EVENTS_OFF`'s body. One WARNING names `events_secret` and the backend, and not the text.
  - `test_env_form_is_refused` gains `events_secret`.
  - `test_a_bad_literal_events_secret_fails_the_load` keeps today's case.
  - `test_secrets_of_gives_a_referenced_events_secret`.
- [ ] **Step 2: Run them:** `pytest tests/test_job_events.py tests/test_config.py -k events`. They
  fail.
- [ ] **Step 3: Implement** Decided 2, 3 and 10 for `events_secret`.
- [ ] **Step 4: Regenerate,** delete the note, and run the checks.

### Task 4: `params` take references, checked at load with no read; `EnvRef` goes

**Files:**
- Modify:
  - `kubed/hotline/backends/base.py` (`params`, `_params_keys_are_placeholder_keys`; delete
    `EnvRef` and `read_env`);
  - `kubed/hotline/backends/__init__.py`;
  - `kubed/hotline/backends/registry.py` (`resolve(..., read=)`, `UNREAD`, `UnreadParam`);
  - `kubed/hotline/config.py:281,372`;
  - `examples/config.yaml` (its `params` lines and the comment at `:47`).
- Test: `tests/test_config.py` (`:20`, `:351-392`, `:419`), `tests/test_hub_turns.py:584,600`,
  `tests/test_redaction_e2e.py:60-75`.
- Regenerate: `generated/`, the wiki pages.
- Spec: delete the notes under CFG-16 and BCK-15. Cut CFG-8's note to
  `Mismatch: the code lists an agent offline only when it is disabled.` Take *(proposed)* off
  CFG-22.

**Interfaces:**
- Consumes: `ENV_GONE` (Task 1).
- Produces:
  - `resolve(entry, backend, kinds=None, *, read: bool = True) -> BackendConfig`;
  - `registry.UNREAD = "unread"`;
  - `registry.UnreadParam(agent: str, key: str)`;
  - `AgentEntry.params: dict[str, str | SecretStr]`.

**Seams:**
- **`load_file`.** It catches:
  - a missing `params` reference that fails the load;
  - a placeholder or key check skipped because the value is held;
  - `{env:}` still taken;
  - an `https://` value turned into a reference.
- **`resolve`.** It catches `read=False` reading, and a `read=True` failure that isn't
  `UnreadParam` or that quotes the reference.
- **The redaction end-to-end test** (`tests/test_redaction_e2e.py`, moved to `load_file`). It
  catches a referenced `params` value that reaches a stored text.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_missing_params_reference_loads`: `params: {key: env://NOPE}`, on a URL that uses
    `{key}`, loads.
  - `test_held_params_are_still_checked`, parametrized. With `key: env://NOPE`, a URL without
    `{key}` fails the load naming the agent and `key`. So does a URL with an unfilled `{other}`.
  - `test_a_url_param_is_text`: `params: {base: https://example.com/x}` is a `str`, and the
    resolved URL holds it as written.
  - `test_env_form_is_refused` gains a `params` value. The error names `params`, and not the
    key.
  - `test_resolve_without_read_reads_nothing`. On a value that refers to a missing file,
    `resolve(..., read=False)` fills it with `UNREAD`. `resolve(...)` raises `UnreadParam` with
    the agent and the key, and its `str()` has no path.
  - The moved redaction test: a `params` secret from `env://` reaches no stored text.
- [ ] **Step 2: Run them:** `pytest tests/test_config.py tests/test_redaction_e2e.py -k params`.
  They fail.
- [ ] **Step 3: Implement** Decided 2, 3, 6's `resolve`, and 11. Afterwards,
  `grep -rn "EnvRef\|read_env" kubed/ tests/` prints nothing.
- [ ] **Step 4: Regenerate,** edit the marks, and run the checks.

### Task 5: An unresolved agent is offline

**Files:**
- Modify:
  - `kubed/hotline/backends/registry.py` (`BackendRegistry`);
  - `kubed/hotline/components.py` (`BackendsComponent.start`, `health`);
  - `kubed/hotline/hub/directory.py` (`_card`);
  - `kubed/hotline/hub/hub.py` (`_on_backend`);
  - `kubed/hotline/a2a/routes.py:55` (`NO_AGENT`), and the tests that quote it.
- Test: `tests/test_references_e2e.py`.
- Regenerate: `wiki/Endpoints.md`, `generated/openapi.yaml`.
- Spec: delete the notes under CFG-8, BCK-27, DOM-1, MCP-9, MCP-19, MCP-23, A2A-5, A2A-7 and
  HTTP-1. Take *(proposed)* off CFG-21.

**Interfaces:**
- Consumes: `resolve(read=)` and `UnreadParam` (Task 4); `NoCredential` (Task 2); `load_file`
  (Task 1).
- Produces: `BackendRegistry.is_resolved(name, namespace="default") -> bool`. `resolved` and
  `line` raise `NoCredential` for an unresolved agent.

**Seams:**
- **An app over a loaded file, served,** reached through MCP, A2A's routes, `GET /agents` and
  `/health`. It catches:
  - an unresolved agent listed `online`, sent to, or answered;
  - a load or a start that fails over it;
  - a neighbour it takes down;
  - a door that answers other than as for a disabled agent.
- **Its log** (`caplog`). It catches a WARNING that quotes the reference or the value.

- [ ] **Step 1: Write the failing tests** in `tests/test_references_e2e.py`. One backend has two
  agents: `good`, with `params: {deployment: env://GOOD}` set, and `bad`, with `env://MISSING`
  unset.
  - `test_an_unread_param_takes_only_its_agent_offline`, parametrized over `MISSING` unset and
    set to `"  "`, which `kubed-mcp` reads as unset. The load and the start succeed. Then:
    - `GET /agents` and `/health` list `bad` `offline` and `good` `online`;
    - MCP `send_message(to="bad")` is refused with `Agent 'bad' is currently offline.`;
    - reading `a2a://agents/default/bad` gives that same text;
    - A2A `SendMessage` on `bad`'s route is refused with `-32602`, with the text a disabled agent
      gets there (`a2a/errors.py:74`), and
      `GET /agents/bad/.well-known/agent-card.json` is `404`;
    - a `Hotline-Agents: bad` selection still matches it;
    - a send to `good` completes on the mock;
    - one WARNING names `default/bad` and `deployment`, and nothing logged or stored holds
      `MISSING`;
    - `/health`'s `config.failed` has a key with `params` in it.
  - `test_an_answer_to_an_unresolved_agent_is_refused`: seed `bad`'s task in `input_required`,
    and answer it by `task_id`. It is refused as offline. A2A `GetTask` on `bad`'s route still
    reads the task (A2A-7).
  - `test_a_param_whose_value_breaks_its_url_is_offline`: `params: {host: env://H}`, with `H`
    set to text that puts userinfo in the URL's host. The agent is `offline`, and the WARNING
    quotes neither the value nor `@`.
  - `test_the_sole_agent_unresolved_still_serves`: only `bad` is configured. The server serves,
    `GET /.well-known/agent-card.json` is `404`, and `GET /agents` lists `bad` `offline`.
- [ ] **Step 2: Run them:** `pytest tests/test_references_e2e.py -k "unresolved or unread_param or
  breaks or sole"`. They fail: building the registry raises `ConfigError`.
- [ ] **Step 3: Implement** Decided 6's registry and component, 7, and Decided 4's
  `_on_backend`.
- [ ] **Step 4: Regenerate,** delete the notes, and run the checks.

### Task 6: An unresolved agent's open tasks fail

**Files:**
- Modify: `kubed/hotline/hub/hub.py` (`check_job`, `job_lapsed`).
- Test: `tests/test_references_e2e.py`.
- Spec: delete the notes under BCK-33 and BCK-34. Take *(proposed)* off CFG-23.

**Interfaces:**
- Consumes: `is_resolved`; `line` raising `NoCredential` (Task 5); `NO_CREDENTIAL` (Task 2).

**Seams:**
- **A task of `bad`, seeded in a store and Docket that the app shares,** with its timer or turn
  fired as `tests/test_jobs_e2e.py` and the queue tests fire them. It catches:
  - a `KeyError` or a generic failure text where CFG-23 gives `NO_CREDENTIAL`;
  - a chain armed again;
  - a timer that writes `JOB_LATE`.

- [ ] **Step 1: Write the failing tests,** with Task 5's two agents:
  - `test_a_pending_check_of_an_unresolved_agent_fails`: `bad`'s task is `working`, with `job`
    set. Its check fires. The task is `failed` with `NO_CREDENTIAL`, and no further `check:` is
    armed.
  - `test_a_job_timer_of_an_unresolved_agent_writes_no_credential`: the same task's `job:` fires,
    and it is `failed` with `NO_CREDENTIAL`.
  - `test_a_queued_turn_of_an_unresolved_agent_fails`: `bad`'s `submitted` task has its turn
    queued (`Hub.enqueue`). It ends `failed` with `NO_CREDENTIAL`.
- [ ] **Step 2: Run them:** `pytest tests/test_references_e2e.py -k "pending_check or job_timer or
  queued_turn"`. The first two fail. The third passes already, through Task 2's catch: keep it
  as the guard.
- [ ] **Step 3: Implement** Decided 4's `check_job` and `job_lapsed`.
- [ ] **Step 4: Edit the marks, and run the checks.**

### Task 7: The docs, the changelog, and CFG-2 gone

**Files:**
- Modify:
  - `README.md:36-42,165`;
  - `wiki/Getting-Started.md:20`, `wiki/Deployment.md:93`, `wiki/Installing.md:42`,
    `wiki/Inboxes-and-Mail.md:114`, `wiki/Fronting-Agents.md:31,67,74,88,109,111`;
  - `AGENTS.md:113,137`, its invariant on `resolve`, and one new invariant;
  - the comments that cite CFG-2: `kubed/hotline/hub/hub.py:352`, `tests/test_hub_turns.py:1147`;
  - `CHANGELOG.md`, under `[Unreleased]`.
- Spec: delete CFG-2.

No seam: docs and comments only. The checks hold the generated pages, and `test_wiki` the rest.

- [ ] **Step 1: Rewrite each `{env: NAME}`** as `env://NAME`, in the flow form and in YAML's block
  form (`token:`, then `env: NAME` on the next line). Where a page says how a credential reaches
  Hotline, add `file://PATH` and its re-read, linking CFG-21. `Deployment.md` also says that a
  missing credential stops only what needs it, and that `/health` counts it (CFG-23).
- [ ] **Step 2: `AGENTS.md`:**
  - In `:113`, the last sentence becomes: "A credential is a `kubed-mcp` reference (`env://`,
    `file://`): a test that uses one loads a file with `tests.fakes.load_file` and gives its
    variables as `environ`."
  - In `:137`, `(CFG-2)` becomes `(BCK-15)`. The same invariant adds: "a credential that can't be read
    is `the agent's backend has no credential` instead (`NoCredential`, CFG-23)."
  - In the invariant "A backend's methods get the resolved config", "the root validator runs it
    at load, so an unresolvable agent never boots" becomes: "the root validator runs it at load
    with `read=False`, so an agent whose placeholders or keys don't fit never boots; the registry
    resolves it again, reading its `params`, and an agent whose read fails is `offline` (CFG-23)."
  - New invariant: "**No validator reads a credential.** A token, an `events_secret` and a
    `params` value are optional references. A check reads only a `str` in `mode="before"`. A token
    is read where it is used, and a `ConfigError` there is `NoCredential`. A `params` value is
    read once, when `BackendRegistry` is built in `BackendsComponent.start`."
- [ ] **Step 3: `CHANGELOG.md`, under `[Unreleased]`:**
  - under Changed, as breaking: `{env: NAME}` is refused; write `env://NAME`.
  - under Changed: an env var's text is no longer trimmed.
  - under Added: a token, an `events_secret` or a `params` value may be `file://PATH`, and a
    token file is read again when it changes, with no restart.
  - under Changed: a missing credential no longer stops the server. It stops only its backend's
    requests, or takes only its agent offline.
- [ ] **Step 4: Delete CFG-2's paragraph.** Then:
  - `grep -rn "CFG-2[^0-9]" wiki/ AGENTS.md kubed/ tests/` prints nothing;
  - `grep -rnE "\{env:|^\s+env: [A-Z_]+$" README.md wiki/*.md wiki/notes examples/ AGENTS.md`
    prints nothing;
  - `grep -rnE ": (env|file)://" tests/ examples/` shows no value meant as literal text.
- [ ] **Step 5: Run the checks.**
