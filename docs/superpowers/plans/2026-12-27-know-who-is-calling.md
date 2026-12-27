# Know who is calling: Implementation Plan (#160)

> **History.** Planned on 2026-12-27 on the branch `issue-160`, against `issue-142` with #150
> merged, from #160's spec, which the epic's agent approved for Dr K. It is row 7 of the epic's
> plan (`2026-12-25-one-inbox-per-name.md`). The spec is the epic's rows in the wiki's
> `superpowers/specs/`, already *(proposed)*: AUTH-1, AUTH-2, AUTH-6, AUTH-7, CFG-17 and DOM-8's
> `sender`, with MAIL-37's `from.subject` and `from.username`. This plan adds two marks of its own,
> both *(proposed)*: MCP-39's `sender` on a message and its row, and MCP-37's sentence on what
> sign-in proves. AUTH-2 also names the routes kubed-mcp itself keeps open: the OpenAPI document and
> the config's schema. AUTH-3 to AUTH-5, which use the person to keep inboxes apart, are #154's.
>
> The epic's agent answered the one question: the server token's sender is
> `{subject: "admin", username: "admin"}` (`admin-sender`). It added three things: a card fetch
> without a bearer is `401` and makes no inbox record (#150's M1); the wiki must descend from
> `issue-142`'s; and the siblings #151, #152 and #153 may land first.
>
> The spec carries no history; this plan holds the order and the decisions. Line numbers were
> checked against the branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Hotline uses kubed-mcp 0.17's sign-in. With `auth.token` or `oidc` set, every door but
health and the events route needs a valid bearer. Each task records who sent it, and an inbox
message and a notification show that person.

**Architecture:** kubed-mcp's `TokenAuth()` and `OidcAuth()` join `main.components()`. The routes
that are open now only because they say `public=True` lose that flag. `caller.sender_of()` turns
kubed-mcp's `principal()` into a `Person`. `Caller` carries it, and each door hands it to
`Hub.accept` or `Hub.send`, which write it onto the new task. Everything that shows a sender reads
it from the task.

**Tech Stack:** Python 3.11+, pydantic, kubed-mcp 0.17 (`kubed.mcp.auth`), FastMCP's JWT
verifier, pytest.

**Spec:** the wiki's `superpowers/specs/`: `auth.md`, `config.md` (CFG-17), `domain.md` (DOM-8),
`mail.md` (MAIL-37), `mcp-surface.md` (MCP-37, MCP-39), `http.md` (HTTP-6) and `package.md`
(PKG-5).

---

## Design

### Decided

1. **Five tasks, each leaving `pytest` green.** First the pin and the components, then the doors,
   then the person on the task, then the proof that no token leaks, then where the person shows.
   Each task builds its own rows. The plan is small enough to build without subagents.
2. **The components go right before `TasksComponent`,** which stays last (AGENTS.md). Their carry
   reads no Hotline header, so it can't fail on a bad `Hotline-Agent` the way Hotline's own carry
   would. `kubed.mcp.auth` loads FastMCP lazily, so `main.py` imports `TokenAuth` and `OidcAuth`
   at the top and `hotline schema` still loads no FastMCP.
3. **A route is checked unless it says `public=True`** (kubed-mcp 0.17). The three card routes
   (the flag at `a2a/routes.py:104`, `:121`, `:137`) and `GET /agents` (`http/routes.py:72`) carry
   `public=True` today. Under 0.16 that flag only changed the OpenAPI document, so these routes
   lose it to come behind the bearer (AUTH-2). `POST /backends/{name}/events` (`http/events.py:114`)
   keeps it. The A2A JSON-RPC routes and `POST /inbox/refuse` have no flag, so they are checked
   already. `/mcp` is checked by FastMCP's own auth. Health and kubed-mcp's own
   `/openapi.yaml`, `/openapi.json` and `/config.schema.json` are `public=True` in kubed-mcp, and
   AUTH-2 says so.
4. **The 401 is kubed-mcp's, and on `/mcp` FastMCP's.** A checked route sends
   `{"error": "unauthorized"}` with `WWW-Authenticate: Bearer`. `/mcp` sends FastMCP's bearer
   refusal, whose `WWW-Authenticate` starts with `Bearer` and adds its own parameters. Both answer
   before any Hotline code runs, so a refused request touches no inbox and quotes nothing it was
   sent. No route adds a `401` to its `errors=`. The committed OpenAPI document
   is generated with sign-in off, and kubed-mcp writes each route's `security` when sign-in is on.
5. **`Person` is DOM-8's sender:** `domain/records.py`, frozen, `extra="forbid"`, with
   `subject: str` and `username: str`. `TaskRecord.sender: Person | None = None`, so a record
   stored before this change loads with no sender.
6. **`caller.sender_of() -> Person | None` is the one reader of who signed in.** It calls
   `kubed.mcp.auth.principal()` and maps the answer:
   - `token` gives `Person("admin", "admin")`;
   - `oidc` gives `Person(p.subject, p.username or p.subject)`. A JWT with no `sub` has kubed-mcp's
     `preferred_username:<name>` as its subject;
   - `anonymous` or `None` gives `None`. AUTH-1's "one subject" with no auth is kubed-mcp's
     `anonymous`, which #154 scopes by. DOM-8 records no sender for it;
   - `LookupError` (a server built without Hotline's components) and `RuntimeError` (no request
     to a QuickMCP, as when a unit test builds a bare `Request`) give `None`.

   It reads the live request itself, as `principal()` does. In an MCP task's worker it reads the
   carried principal, which kubed-mcp keeps after the bearer expires. Docket work never calls it.
7. **`Caller` gains `sender: Person | None = None`,** filled by `caller_of()` and by the `Caller`
   that `a2a/rpc.py:227` builds. Nothing in this change reads it except the sends. #154 will scope
   by it.
8. **The hub writes the sender once, on the task it creates.** `Hub.accept(..., sender=None)` and
   `Hub.send(..., sender=None)` pass it to `_open`, which puts it on the new `TaskRecord`
   (`hub.py:860`). An answer, whether to mail (`_answer_mail`, `_answered`) or to pending inputs
   (`_answer`), changes nothing, so the task keeps its first sender. The keyword defaults to None:
   235 test calls reach the hub directly. Instead of a required argument, each door's test pins
   that the door passes it.
9. **The doors pass `sender=caller.sender`:** `mcp/tools.py`'s `deliver` (path A's `hub.accept` at
   `:232` and path B's `hub.send` at `:288`) and `a2a/service.py`'s two `hub.send` calls (`:272`,
   `:312`). `mcp/tools.py`'s `_resume` (its `hub.accept` at `:328`) passes none, since an answer creates no task.
10. **Where the person shows** (MCP-39, MAIL-37, AUTH-7):
    - `MessageView` gains `sender: Person | None`, after `from`;
    - `library.inbox_entry` names the user name in its description: `From docs, signed in as dana
      (task …, submitted).` Its `_meta` is unchanged;
    - `hub/notifications.py`'s `_notification` fills `Sender.subject` and `Sender.username` from
      the oldest waiting task's `sender`.

    The box's own payload (`Mail.post`) does not change: every view reads the task.
11. **The OIDC tests use a real issuer.** `tests/signin.py` serves a JWKS over loopback HTTP and
    signs JWTs with FastMCP's `RSAKeyPair`, the way kubed-mcp's own `tests/jwks.py` does (that
    module isn't shipped). The JWKS fetch uses FastMCP's own HTTP client. `tests/served.py`'s
    override of `httpx2.AsyncClient` reaches only the backends, so a fake issuer would test only
    the fake.
12. **The wiki.** The spec edits are plain wiki commits on top of the epic's. Before the last
    task's checks, Task 5 merges `issue-142` if it has moved, and the wiki inside it if that moved
    too, as #150 did.

### Global Constraints

- `kubed-mcp[tasks,store]>=0.17.0,<0.18` and `kubed-mcp[telemetry]>=0.17.0,<0.18`: the two ranges
  stay equal (PKG-5, PKG-6).
- Python 3.11 floor: no 3.12+ syntax. Production code imports FastMCP and MCP symbols only through
  `kubed.mcp`.
- No token reaches a log line, a stored task or a backend's request (AUTH-7). No text quotes a
  bearer.
- No task changes a file under `.github/`, and CI needs no change.
- Tenant stays the first required parameter below the doors. `sender` is a keyword after it.
- Each task builds its own rows and takes their *(proposed)* off. A Mismatch the task ends is
  deleted, and one it changes is reworded to stay true.
- Each task adds its user-facing line to `[Unreleased]` in `CHANGELOG.md` and keeps true the
  `AGENTS.md` lines and wiki pages that describe what it changes.
- The checks every task passes:
  - `ruff check .`
  - `ruff format --check .`
  - `pytest`
  - `python scripts/generate_wiki.py --check`
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - model-docs' check (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`, the script
    of the ultrapowers plugin's `skills/model-docs`): `ok`, or only the four `Specification.md`
    link problems the base has.

  A task that changes the config or a route also runs `python scripts/generate_wiki.py` and
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --write` first. Where it can, it runs
  Redocly's lint: `npx --yes @redocly/cli@2 lint --config redocly.yaml generated/openapi.yaml`.

### Review Focus

1. **A bearer sent while sign-in is off is ignored.** Every door answers as today, a junk
   `Authorization` header included (Task 2).
2. **A JWT with no `preferred_username` records its `sub` as the user name** (Task 3).
3. **With both `auth.token` and `oidc` set, either bearer gets in.** The token records the admin,
   the JWT its own subject (Tasks 2 and 3).
4. **An answer never changes the sender.** A mail answer or an input answer by another person
   leaves the task's `sender` as its first sender recorded it (Task 3).
5. **A refused request quotes nothing.** The 401's body holds neither the bearer nor a header
   value, and the refused request touches no inbox (Task 2).

---

### Task 1: kubed-mcp 0.17 and the two sign-in components

**Files:**
- Create: `tests/signin.py`
- Modify: `pyproject.toml:46`, `:62`; `kubed/hotline/main.py:16-43`
- Modify: `tests/test_packaging.py:138`, `:159`; `tests/test_upstream_pins.py` (its docstring
  names 0.16)
- Test: `tests/test_config.py`, `tests/test_upstream_pins.py`
- Regenerate: `generated/`, `wiki/Configuration.md`; edit `wiki/notes/Configuration.notes.md`
- Spec: `config.md` (CFG-17, the mark in the section list at line 33, and line 26's "credentials
  go in `auth`", which now says a backend entry's `auth`), `package.md` (PKG-5's
  range, and the sign-in components among what kubed-mcp gives), `Specification.md` (the Config
  row's mark)

**Interfaces:**
- Produces:
  - `main.components()` ends `..., HttpComponent(), TokenAuth(), OidcAuth(), TasksComponent()`,
    and the config takes `auth` and `oidc`;
  - in `tests/signin.py`: `TOKEN = "s3cret-token"` and `bearer(value: str) -> dict[str, str]`;
    `Issuer`, with `.issuer`, `.audience`, `.jwks_uri`, `.oidc(**items) -> dict` (the `oidc`
    section) and `.mint(*, subject="6b0f", claims=None, **overrides) -> str` (a JWT with
    `preferred_username: "alice"` unless `claims` says otherwise); and the `issuer` fixture.

**Seams:**
- `create_app(config)` loading a config: catches a section that isn't taken, an `oidc` with only
  some of its three set, and a load that would let in a value it shouldn't.
- `tests/test_packaging.py`'s pins: catch the two ranges drifting apart.
- `tests/test_upstream_pins.py`, kubed-mcp's facts that Hotline relies on: catch an upstream
  change of meaning before it reaches the doors.

- [ ] **Step 1: Write the failing tests**
  - `test_packaging`: both ranges are `>=0.17.0,<0.18`.
  - `test_config`:
    - `create_app({"auth": {"token": "s3cret"}})` loads;
    - `create_app({"oidc": {"issuer": "https://id.example.com", "audience": "hotline", "jwks_uri":
      "https://id.example.com/jwks"}})` loads;
    - an `oidc` with only `issuer` fails the load, naming `oidc.audience` and `oidc.jwks_uri`;
    - `create_app({})` still loads.
  - `test_upstream_pins`, one fact per test, on a bare `QuickMCP` with `TokenAuth()` (and
    `TasksComponent()` where needed), served the way the file already serves one over HTTP:
    - `test_a_checked_route_answers_401_bearer`: a route declared without `public` answers `401`,
      `WWW-Authenticate: Bearer` and `{"error": "unauthorized"}` with no bearer, and runs with the
      token;
    - `test_a_public_route_runs_without_a_bearer`: a route with `public=True` runs with no bearer;
    - `test_principal_kinds`: `principal()` is `Principal("token", "admin")` for the token, and
      `Principal("anonymous", "anonymous")` over the in-memory client;
    - `test_a_task_worker_keeps_the_principal_after_expiry`: a `task=True` tool's worker reads the
      JWT's principal after FastMCP's JWT clock is moved past `exp`, as kubed-mcp's
      `test_a_task_worker_gets_it_after_the_jwt_expired` does, with `tests/signin.py`'s issuer.
- [ ] **Step 2: Run them:** `pytest tests/test_packaging.py tests/test_config.py
  tests/test_upstream_pins.py`. They fail, on the pin and on the unknown `auth` section.
- [ ] **Step 3: Implement.** Move both pins, add the two components (Decided 2), and
  `pip install -e ".[test,build]"`.
- [ ] **Step 4: Run `pytest` whole.** It passes with no other change: with sign-in off, nothing is
  checked (AUTH-1).
- [ ] **Step 5: Docs and spec.**
  - Regenerate `generated/` and the wiki pages.
  - `Configuration.notes.md`: `auth.token` makes its bearer the admin, and `oidc` lets in an
    issuer's JWTs; each works alone; with neither set Hotline is open; stdio is never checked.
  - Take CFG-17's mark off. Update PKG-5.
  - AGENTS.md: the test-imports invariant adds `fastmcp.server.auth.providers.jwt`
    (`RSAKeyPair`) and `joserfc`, for `tests/signin.py` only.
  - CHANGELOG: "Sign-in: set `auth.token`, or `oidc`, and every door asks for a bearer." The
    `[Unreleased]` line "Requires `kubed-mcp` 0.16." becomes 0.17.
- [ ] **Step 6: The checks** (Global Constraints), Redocly's lint included.

### Task 2: Every door behind the bearer

**Files:**
- Create: `tests/test_signin.py`
- Modify: `kubed/hotline/a2a/routes.py:104`, `:121`, `:137` and `kubed/hotline/http/routes.py:72`
  (drop `public=True`)
- Docs: `wiki/Deployment.md` (its "self-declared" bullet at line 57, and a gateway passing the
  bearer on); `wiki/Architecture.md:49`, `wiki/Clients.md:37` and
  `wiki/Tenants-and-Selections.md:35`, which call callers self-declared (the name still is; the
  person is proven once sign-in is on, and a client then sends a bearer); `AGENTS.md`
- Spec: `auth.md` (AUTH-2 and AUTH-6 built, AUTH-2 naming kubed-mcp's open routes; the intro's "Every requirement here is
  *(proposed)*" now names only what is still proposed), `http.md` and `mail.md` (the HTTP-6 and
  MAIL-35 Mismatch: it now says that any caller who gets in may refuse any mail task of the
  tenant, because who may read an inbox is AUTH-5's)

**Interfaces:**
- Consumes: `tests/signin.py` (Task 1).

**Seams:**
- HTTP through `httpx2.ASGITransport(app=app.server.http_app())`, as `tests/test_a2a_cards.py`'s
  `client` does: the status, `WWW-Authenticate` and the body of each door. Catches a door left
  open, a door shut that must stay open, and a refusal that quotes its request.
- The inbox records, read as `tests/test_a2a_cards.py` reads them (`Inboxes`): catch a refused
  request that still touched one.

- [ ] **Step 1: Write the failing tests** in `tests/test_signin.py`, parametrized over three
  configs: token alone, OIDC alone, both.
  - `test_each_door_refuses_no_bearer`: `POST /mcp` (an `initialize` body), `GET
    /.well-known/agent-card.json`, `GET /agents/assistant/.well-known/agent-card.json`, `GET
    /agents/default/assistant/.well-known/agent-card.json`, the three JSON-RPC routes, `GET
    /agents` and `POST /inbox/refuse`. Each answers `401` with a `WWW-Authenticate` that
    starts with `Bearer`, both with no `Authorization` and with `Bearer wrong`. The body contains neither `wrong` nor the
    `Hotline-Agent` sent.
  - `test_each_door_lets_a_good_bearer_in`: the same requests, with the token or a minted JWT, get
    what they get today (not `401`).
  - `test_health_and_events_stay_open`: `/health` (and kubed-mcp's other probes) answer with no
    bearer. `POST /backends/{name}/events` with no bearer answers its own `401` for a bad
    signature or `404` for a backend that takes no events, never sign-in's (its body isn't
    `{"error": "unauthorized"}`).
  - `test_a_refused_card_fetch_makes_no_inbox`: with sign-in on, a card fetch with
    `Hotline-Agent: docs` and no bearer is `401`, and `docs` has no inbox record.
  - `test_admin_refuses_any_message` (AUTH-6): with the token, `POST /inbox/refuse` refuses a mail
    task sent to an inbox that isn't the admin's own name. It answers `200`.
  - `test_a_bearer_is_ignored_when_sign_in_is_off`: with no `auth` and no `oidc`, each door above
    answers as without the header, `Bearer junk` included.
- [ ] **Step 2: Run them:** `pytest tests/test_signin.py`. The card and `/agents` cases fail
  open. The AUTH-6 test passes already: it pins the admin's right before #154 narrows everyone
  else's.
- [ ] **Step 3: Implement.** Drop the four `public=True` flags (Decided 3). Change nothing else.
- [ ] **Step 4: Run `pytest` whole.**
- [ ] **Step 5: Docs and spec.**
  - Deployment: with sign-in on, a gateway must pass the bearer on, or Hotline refuses everyone
    behind it. agentgateway removes a JWT it checked unless the route's policy sets
    `backend.auth.passthrough`. The events route stays open for a backend's signed events.
  - AGENTS.md:
    - a learned invariant: every route is behind sign-in unless it says `public=True`, and only
      the events route does (kubed-mcp serves health);
  - Build AUTH-2 and AUTH-6, and reword the two Mismatches.
  - CHANGELOG: "With sign-in on, the A2A cards and `GET /agents` need a bearer too."
- [ ] **Step 6: The checks.** Regenerate first: dropping `public=True` may change
  `generated/openapi.yaml`.

### Task 3: The person on the task

**Files:**
- Modify:
  - `kubed/hotline/domain/records.py` (`Person`, `TaskRecord.sender`) and `domain/__init__.py`
    (export `Person`);
  - `kubed/hotline/caller.py` (`sender_of`, `Caller.sender`, `caller_of`);
  - `kubed/hotline/a2a/rpc.py:227`;
  - `kubed/hotline/hub/hub.py` (`accept` at `:438`, `send` at `:1890`, `_open` at `:829`);
  - `kubed/hotline/mcp/tools.py` (`deliver`, `:232`, `:288`);
  - `kubed/hotline/a2a/service.py:272`, `:312`
- Test: `tests/test_signin.py` (through the doors), `tests/test_hub_accept.py` (answers keep the
  sender), `tests/test_domain.py` (an old record loads)
- Docs: `AGENTS.md`
- Spec: `auth.md` (AUTH-1 built), `domain.md` (DOM-8's `sender` built), `mcp-surface.md` (MCP-37's
  sentence built)

**Interfaces:**
- Produces:
  - `domain.Person(subject: str, username: str)`;
  - `TaskRecord.sender: Person | None`;
  - `caller.sender_of() -> Person | None`;
  - `Caller.sender: Person | None`;
  - `Hub.accept(tenant, caller, request, *, task_id=None, scope=EVERY, queued=False,
    sender: Person | None = None)`;
  - `Hub.send(..., sender: Person | None = None)`, passed to its `accept`.

**Seams:**
- The stored task (`tests/served.py`'s `stored`), after a send through each door over HTTP: catches
  a door that doesn't pass the sender, and a mapping of the principal that's wrong.
- `Hub.accept` with `sender=`, then an answer through `Hub.accept` by another sender: catches an
  answer that overwrites it.
- `TaskRecord.model_validate` of a record with no `sender`: catches a stored task that no longer
  loads.

- [ ] **Step 1: Write the failing tests.**
  - `test_signin.py`, on a served app (`serving`) with sign-in on:
    - `test_mcp_send_records_the_sender`: a send to `assistant` over `/mcp` records
      `{"subject": "admin", "username": "admin"}` for the token and `{"subject": "6b0f",
      "username": "alice"}` for a JWT;
    - `test_mcp_task_send_records_the_sender`: the same send as an MCP task (`call_tool_task`)
      records the same senders;
    - `test_a2a_send_records_the_sender`: `SendMessage` on `/agents/assistant/a2a` records the
      same senders;
    - `test_a_jwt_without_a_user_name_records_its_sub`: a JWT minted with
      `claims={"preferred_username": None}` (or without the claim) records `{"subject": "6b0f",
      "username": "6b0f"}`;
    - `test_no_sign_in_records_no_sender`: with sign-in off, a send over each door records
      `sender: None`.
  - `test_hub_accept.py`: `test_an_answer_keeps_the_first_sender`. A mail task accepted with
    `sender=Person("u-1", "dana")` is answered by its receiver with `sender=Person("u-2", "eve")`.
    It keeps `Person("u-1", "dana")`, and so does a configured agent's task whose pending input is
    answered with another sender.
  - `test_domain.py`: `test_a_record_without_a_sender_loads`. A stored task's dict with no
    `sender` key validates with `sender is None`.
- [ ] **Step 2: Run them.** They fail on `sender` unknown.
- [ ] **Step 3: Implement** Decided 5 to 9.
- [ ] **Step 4: Run `pytest` whole.**
- [ ] **Step 5: Docs and spec.**
  - AGENTS.md, a learned invariant: who signed in is read only by `caller.sender_of()`, from
    `principal()`, never from a header. It is written onto a task only when `_open` creates it,
    and Docket work reads it from the task.
  - Build AUTH-1, DOM-8's `sender` and MCP-37's sentence.
  - CHANGELOG: "A task records who sent it: the signed-in subject and user name."
- [ ] **Step 6: The checks.**

### Task 4: No token anywhere

**Files:**
- Test: `tests/test_signin.py`
- Modify: only what the tests find. A leak found here is fixed at its source in the same task.

**Seams:**
- A served app end to end (`serving`), with no fake inside Hotline: catches a bearer that reaches
  a stored task, a backend request or a log line.

- [ ] **Step 1: Write the tests**, with sign-in on, for the token and a JWT, each sent as the
  bearer:
  - `test_no_bearer_in_a_stored_task`: after a send to `assistant` over `/mcp`, as an MCP task and
    over A2A, the stored record's `model_dump_json()` doesn't contain the bearer.
  - `test_no_bearer_reaches_a_backend`: none of `posts(mock)`'s requests carries the bearer in a
    header value or in its JSON body. The backend's own `Bearer sk-test` is still there.
  - `test_no_bearer_in_the_logs`: with `caplog` at DEBUG for every logger, the sends above, a
    refused request and a send that fails at the backend log nothing that contains the bearer.
- [ ] **Step 2: Run them.** They should pass. A failure is a leak: fix it at its source, and keep
  the test.
- [ ] **Step 3: Docs and spec.** AUTH-7's no-token sentence is true now, and its mark comes off
  in Task 5 along with the rest of the row. This task adds no CHANGELOG line.
- [ ] **Step 4: The checks.**

### Task 5: The sender shown

**Files:**
- Modify:
  - `kubed/hotline/views.py:141-163` (`MessageView.sender`);
  - `kubed/hotline/mcp/library.py:173-189` (`inbox_entry`);
  - `kubed/hotline/hub/notifications.py:281-296` (`_notification`, and its docstring's "No
    caller is signed in")
- Test: `tests/test_library.py` or `tests/test_inbox.py` (the message and the row),
  `tests/test_notifications.py` (the payload)
- Regenerate: `wiki/Resources.md`, if the message's schema is on it
- Docs: `wiki/Inboxes-and-Mail.md` (a message shows its sender's user name)
- Spec: `mcp-surface.md` (MCP-39's `sender` built), `mail.md` (MAIL-37's Mismatch deleted),
  `auth.md` (AUTH-7 built, and the intro now names only AUTH-3 to AUTH-5 as proposed),
  `Specification.md` (the Auth row: signing in is built, the caller as a name, a subject and a
  client is *(proposed)*)

**Interfaces:**
- Consumes: `TaskRecord.sender`, `Person` (Task 3).

**Seams:**
- The MCP library as a reader reads it: `a2a://inbox/{id}`, `a2a://inbox/next` and the
  `a2a://inbox` folder (its row's description and `_meta`). Catches a view that drops the sender,
  or writes one for an unsigned sender.
- The body the `webhook` notifier posts (`hook.sent`, as `test_repeat_0_carries_mail_37s_payload`
  reads it). Catches a notification without the person.

- [ ] **Step 0: Merge the base if it moved.** `git fetch origin issue-142`. If `HEAD` isn't up to
  date with it (#151, #152 or #153 may have landed), merge it with `git merge --no-ff`. In the
  merge, keep every hook in `TaskRecords.update` a call of its own, and every spec row from both
  sides. If the wiki pointer moved, merge `origin/issue-142`'s wiki commit inside `wiki/` (a real
  merge, both parents) and push that wiki commit before committing the pointer, as #150 did. Check
  with `git -C wiki merge-base --is-ancestor <issue-142's wiki commit> HEAD`. If the push can't be
  made, stop and say so: Dr K makes it.
- [ ] **Step 1: Write the failing tests.** Each seeds mail through `Hub.accept` with
  `sender=Person("u-1", "dana")`, and once with none.
  - `test_a_message_shows_its_sender`: `a2a://inbox/{id}` and `next`'s `message` have `"sender":
    {"subject": "u-1", "username": "dana"}` beside `"from"`, and `"sender": null` for none.
  - `test_a_row_shows_the_user_name`: the row's description is `From alice, signed in as dana (task
    <id>, submitted).` For none it stays `From alice (task <id>, submitted).`
  - `test_notifications.py`: `test_repeat_0_carries_the_senders_sign_in`. The payload's `from` is
    `{"name": "alice", "subject": "u-1", "username": "dana"}`. The existing test keeps the nulls
    for a sender with none.
- [ ] **Step 2: Run them.** They fail.
- [ ] **Step 3: Implement** Decided 10.
- [ ] **Step 4: Run `pytest` whole.**
- [ ] **Step 5: Docs and spec.**
  - Build MCP-39's `sender`, MAIL-37 and AUTH-7.
  - Update `auth.md`'s intro and `Specification.md`'s Auth row.
  - Inboxes-and-Mail.
  - CHANGELOG: "An inbox message and a notification show the sender's signed-in user name."
- [ ] **Step 6: The checks.** Then confirm that no AUTH-1, AUTH-2, AUTH-6, AUTH-7, CFG-17, DOM-8
  `sender`, MCP-37 sign-in or MCP-39 `sender` text still carries *(proposed)*: `grep -n
  "proposed" wiki/superpowers/specs/auth.md wiki/superpowers/specs/config.md`.
