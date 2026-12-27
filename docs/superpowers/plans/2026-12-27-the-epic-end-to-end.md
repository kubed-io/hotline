# The epic end to end: Implementation Plan (#156)

> **History.** Planned on 2026-12-27 on the branch `issue-156`, against `issue-142` at 7329f5d
> (every other sub-issue of epic #142 merged, #155 the last), from #156's spec, which the epic's
> agent approved for Dr K. It is row 14 of the epic's plan (`2026-12-25-one-inbox-per-name.md`) and
> proves the design's requirements 14 and 18 (`2026-12-24-one-inbox-per-name-design.md`). The
> epic's agent added four checks to the approved spec, each in the task that owns it: the held
> chat mails no outcome (Task 3), the listening chat is told once (Task 3), no notification
> carries the message's text (Task 2), and every allowed hit of the guard names its reason
> (Task 1). It kept MCP-41's "has not joined Hotline", the text Dr K set on 2026-12-26.
>
> Two departures from the approved spec, both from checking it against the code (Decided 7 and
> 8): the held chat's ten minutes extend the test that already proves that story rather than adding
> a second one, and the listening chat stays `online` through the ten minutes, since its socket
> renews it.
>
> No requirement row is added or changed: R14 and R18 are proven by tests of the rows that
> already say them (MCP-12, MCP-19, MAIL-34, MAIL-36, MCP-43). The spec edits are the index's
> rows and the use cases' stale *(proposed)* marks (Task 1). Line numbers were checked against the
> branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prove the epic's parts together as people use them, and leave nothing of the old design
in the code, the config schema, the spec or the wiki.

**Architecture:** One new test file, `tests/test_epic_e2e.py`: a static guard over the shipped
texts, and two stories run through `tests/served.py`'s `serving` with nothing inside Hotline
faked, on the `engine` fixture (memory, and Redis in CI). A third story extends
`tests/test_mail_e2e.py`'s held send. Time is moved on `records.clock`, as
`tests/test_listen.py::test_a_socket_ends_after_an_hour` does, and Docket's waits are shortened
through the module constants the existing tests already patch. The rest is text: the package
description, two spec pages, `Deployment.md` and the changelog.

**Tech Stack:** Python 3.11+, pytest, kubed-mcp 0.17, `fastmcp.Client`, `tests/sockets.py`.

**Spec:** the wiki's `superpowers/specs/` (`Specification.md`, `mail.md`), and the design's
requirements 14 and 18.

Each task is one build turn. The plan is small enough to build without subagents.

---

## Design

### Which test proves each criterion

| Criterion | Proven by |
|---|---|
| A shared name: two clients, and two people, each read only their own mail | Already: `test_callers_e2e.py` (`test_two_clients_of_one_name_share_nothing`, `test_two_people_of_one_name_share_nothing`, `test_two_a2a_callers_of_one_name_share_nothing`), `test_shown_e2e.py::test_mail_waiting_in_the_first_inbox_survives_the_second`, `test_listen.py::test_only_this_inbox_wakes_the_socket` |
| A cold start, notified until a job takes and answers | Task 2's `test_a_cold_start_is_notified_until_a_job_answers` |
| A slow answer reaches the chat that asked, without a prompt (R18) | Task 3: `test_mail_e2e.py::test_a_held_send_gets_its_answer_after_the_old_bound`, extended to ten minutes, and the new `test_an_answer_after_ten_minutes_reaches_the_listening_chat` |
| Two messages in a row, to an inbox and to a configured agent | Already: `test_mail_e2e.py::test_a_name_answers_each_message_by_its_task_id`; `test_queue_e2e.py` (`test_a_second_message_runs_after_the_first`, `test_two_messages_both_answered_over_a2a`, `test_the_second_continues_the_first_backend_conversation`) |
| R14's listing | Already: `test_visibility.py::test_the_directory_mode_lists_send_message`, `test_mcp_tasks_e2e.py::test_cancel_task_is_listed_to_a_client_without_tasks` |
| Nothing of the two tables is left (R14) | Task 1's guard and text edits, and Task 4's |

### Decided

1. **One new file,** `tests/test_epic_e2e.py`, holds the guard and the two new stories. It
   imports the helpers that exist rather than copying them: `tests/test_listen.py`'s `listened`,
   `renewing_fast`, `status` and `SECRET`; `tests.fakes.until`; `tests/served.py`'s `config`,
   `serving` and `ENDS`; `tests/sockets.py`'s `socket`. A pause constant is patched on its module
   (`from kubed.hotline.hub import hub as hub_module`, `notifications as notifications_module`), as
   `tests/test_hub_turns.py` patches `HOLD_EVERY`.
2. **The guard's tokens** are regular expressions, matched case-sensitively, line by line:
   - the members: `member_id`, `member_key`, `member_token`, `HOTLINE_MEMBER`, `Hotline-Member`,
     `/members`, `members\.namespaces`, `mailbox`;
   - joining: `["'\x60](join|leave)["'\x60]` (the tools by name, quoted or in backticks) and
     `\bjoin(s|ed|ing)? (Hotline|and get mail)\b` (the verb);
   - presence: `join_ttl`, `presence`;
   - the commands: `hotline member`, `hook claude`;
   - reads: `nxt_`, `inbox/_next`, `inbox/take`, `read address`;
   - wakes: `wake/claim`, `wake topic`, `redrive`, `\bstuck\b`;
   - one task per pair: `supersede`, `pair index`;
   - labels: `Hotline-Labels`.

   Rows with no token, and why: "binding" and "renames by title" (both words mean other things
   here: A2A's protocol binding, a selection's rename); `label:` in an accept list (every hit
   refuses it on purpose: `domain/selection.py`, `notifiers/base.py`, CFG-19, and its refusal is
   tested); a member's own `accepts` (no member is left to have one). The design's plugin table is
   talent-show's, in its own repository.
3. **What the guard reads:** every text file under `kubed/` (the plugin's skill and prompt
   included), `generated/`, `pyproject.toml`, `examples/` and `README.md`, always; and, when the
   wiki is checked out, `wiki/*.md` (`_Sidebar.md` and `_Footer.md` included), `wiki/notes/` and
   `wiki/superpowers/specs/`. Not `wiki/superpowers/plans/` nor `docs/superpowers/`, which are
   dated history, nor `CHANGELOG.md`, whose *Removed* section names what went on purpose, nor
   `tests/`. `generated/openapi.yaml` wraps the package description over two lines, so its old
   text is caught at its source, `pyproject.toml`, and a stale `generated/` by the generator's
   `--check`.
4. **The allowed hits** are a dict of `(path, token)` to its reason. At planning time there are
   seven, each with its reason beside it:
   - `kubed/hotline/domain/names.py`, the verb: MCP-41's text, which Dr K set on 2026-12-26;
   - `wiki/superpowers/specs/mcp-surface.md`, the verb: the same text, in MCP-41;
   - `wiki/superpowers/specs/mail.md`, `Hotline-Labels`: MAIL-31, *(not planned)*, the record that
     labels went;
   - `wiki/superpowers/specs/mail.md`, `supersede`: MAIL-32 says nothing is superseded;
   - `wiki/superpowers/specs/http.md`, `inbox/take`: HTTP-5, *(not planned)*;
   - `wiki/superpowers/specs/state.md`, `read address` and `pair index`: the upgrade note, which
     says what an older store holds that doesn't load.

   A hit not in the dict fails, with its path, line and token. An entry that no longer hits fails
   too, so the list stays the truth.
5. **The cold start's repeats** come from `notifications.PAUSES`, patched to `(0.3,)`: Docket's
   clock can't be moved, and repeat 1 is otherwise due 30 s after repeat 0 (MAIL-36).
6. **Ten minutes is `records.clock` moved 600 s** (`renewing_fast`, then a later fixed clock), the
   way #155's hour test moves it. What reads that clock (liveness, a listen's hour) sees the ten
   minutes. The store's TTLs and Docket's timers run on real time and are far longer than the
   test, so they can't fire in it.
7. **The held chat extends its existing test.** `test_mail_e2e.py`'s
   `test_a_held_send_gets_its_answer_after_the_old_bound` already proves that a held MCP task gets
   its answer past `max_wait` and mails no outcome. Dr K's first point says a criterion already
   met needs no second test, so the ten minutes and the inbox listing go into that test, not a
   copy of it.
8. **The listening chat stays `online`.** The approved spec said its liveness lapses in the ten
   minutes. It doesn't: an open socket renews it (MCP-43;
   `test_listen.py::test_the_name_is_live_while_the_socket_is_open`). Task 3 checks that it is
   still `online` after the move, its socket under the hour.
9. **The wiki** gets a branch `issue-156`, started at the pointer this branch has (9cba96a). The
   build commits there, pushes it, and commits the pointer. Task 5 merges the wiki's `issue-142`
   into it as a real merge with both parents, when that branch has moved.

### Global Constraints

- Python 3.11 floor: no 3.12+ syntax.
- An end-to-end test fakes nothing inside Hotline: only `serving`'s `httpx2.AsyncClient`, module
  constants that set a pause, and `records.clock`.
- A test that sends right after a socket's open waits `silent(0.2)` first.
- No task changes a file under `.github/`.
- `CHANGELOG.md`: only `[Unreleased]` changes.
- The checks every task passes:
  - `ruff check .`
  - `ruff format --check .`
  - `pytest`
  - `python scripts/generate_wiki.py --check`
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - model-docs' check, for a task that touches `wiki/superpowers/specs`
    (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`, the script of the ultrapowers
    plugin's `skills/model-docs`): `ok`, or only the four `Specification.md` link problems the base
    has.

### Review Focus

1. **A repeat already on its way when the job's read lands** may still send one more
   notification. Task 2 takes the count a pause after the answer, then checks that it stays.
2. **An outcome told twice:** to the socket and again by `next`, or listed after `next` took it.
   Task 3's listening chat checks one frame, one `next`, and nothing after.
3. **A held MCP task that also mails its outcome,** so the chat hears the answer twice. Task 3's
   held chat checks its inbox lists none.
4. **A notification that carries the message's text** to a system outside Hotline. Task 2 checks
   every body the mock received.
5. **A clock past ten minutes that closes the socket early or drops the chat's name.** Task 3
   checks the socket still hears the outcome and the chat is still `online`.

---

### Task 1: The leftovers and the guard

**Files:**
- Create: `tests/test_epic_e2e.py`
- Modify: `pyproject.toml:3`; `generated/openapi.yaml` (regenerated)
- Modify (wiki): `wiki/superpowers/specs/Specification.md:44-45`;
  `wiki/superpowers/specs/mail.md:11-13,19-20,28-29`
- Modify: `AGENTS.md` (Learned invariants); `wiki` (the pointer)

**Seams:**
- **The shipped texts, read from disk** by `test_nothing_of_the_old_design_is_left`. Catches a
  token of the design's table that comes back in code, schema, skill, examples or wiki, and an
  allowance that outlived its hit. It can't catch a word for an old idea that no token names.

- [ ] **Step 0: The wiki's branch.** In `wiki/`, `git checkout -b issue-156` at the pointer.
- [ ] **Step 1: Write the guard,** `test_nothing_of_the_old_design_is_left`, parametrized over two
  roots, `repo` and `wiki`; the `wiki` case skips when `wiki/` has no `superpowers/specs/`, as
  `tests/test_wiki.py` does. Tokens, paths and `ALLOWED` as Decided 2 to 4. It fails listing
  every `path:line: token` not allowed, and every allowance with no hit.
- [ ] **Step 2: Run it.** `pytest tests/test_epic_e2e.py -v`. Expected: FAIL on `repo` with
  `pyproject.toml:3` (the verb) and nothing else; PASS on `wiki`.
- [ ] **Step 3: The package description.** `pyproject.toml`'s `description` becomes `"Reach n8n
  and Responses API agents over MCP and A2A, and give every connection an inbox."` Run
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --write`.
- [ ] **Step 4: The spec.**
  - `Specification.md:45`, the Mail row: "Addresses with namespaces, an inbox for each name whose
    box keeps mail while its agent is away, answering a task, notifiers, listening; outside apps
    send through A2A, not the bus".
  - `Specification.md:44`, the HTTP row: "`/health`, `GET /agents`, `POST /inbox/refuse`, `POST
    /backends/{name}/events`, the listen socket, the OpenAPI document, the Endpoints page".
  - `mail.md`'s use cases 1, 3 and 7 (lines 11-13, 19-20 and 28-29) lose *(proposed)*: each says
    that dispatching or starting the job is the notifier's receiver's work, another system's, and
    that Hotline notifies it (MAIL-36) until the mail is taken or refused. MAIL-1's *(proposed)*
    on namespaces stays: it is the `a2a` backend's (#24).
- [ ] **Step 5: AGENTS.md.** One Learned invariant: "**Nothing of the old design comes back.**
  `tests/test_epic_e2e.py`'s guard scans the shipped texts for the tokens of epic #142's table of
  what goes away; a hit that must stay goes in its `ALLOWED` with its reason."
- [ ] **Step 6: The wiki.** Commit in `wiki/` on `issue-156`, `git push origin issue-156`, and
  stage the pointer. If the push can't be made, stop and say so: Dr K makes it.
- [ ] **Step 7: The checks** (Global Constraints), model-docs' included. The guard passes on both
  roots.

### Task 2: A cold start

**Files:**
- Modify: `tests/test_epic_e2e.py`

**Seams:**
- **The served app, over MCP, the listen socket and the notifier's webhook to the mock**
  (`serving`, `served.mcp`, `socket`, `OpenAIMock.requests` at `/notify`). Catches a series that
  never repeats, one that runs on after the take, a notification with the message's text, an
  outcome that never reaches a listening sender, and a covered name that can't take mail sent
  before its first use. It can't catch the real pauses (MAIL-36), which `test_notifications.py`
  holds.

- [ ] **Step 1: Write `test_a_cold_start_is_notified_until_a_job_answers(engine, monkeypatch)`.**
  - Setup: `notifications.PAUSES` is `(0.3,)`; the app is `config(engine)` with one `webhook`
    notifier, `addresses` `web/*`, `url` `https://hooks.example.com/notify`.
  - `alice` (`mode="legacy"`) reads `a2a://inbox/_listen` and opens the socket; `silent(0.2)`.
  - `alice` sends `SECRET` to `web/code-12`, `wait_seconds` 0: the result's `state` is
    `submitted`. Nobody has used `web/code-12`.
  - Notified: `until` the mock has two `/notify` bodies, with `address` `web/code-12` and
    `repeat` 0, then 1, under one `notification_id`.
  - The job connects as `{"Hotline-Agent": "web/code-12"}` and reads `a2a://inbox/next`: its
    message is `SECRET`, from `alice`, with the task id `alice` got. It answers by `send_message`
    with `to` its `from`, that `task_id` and `"done"`.
  - Asserts:
    - `alice`'s read of `a2a://tasks/<id>` is `completed` with the message `"done"`;
    - the socket's next frame is `Your message to web/code-12 ended (completed): read
      a2a://inbox/<id>`;
    - `alice`'s `a2a://inbox/next` gives that outcome;
    - the count of `/notify` bodies, taken `silent(0.5)` after the answer, is the same after a
      further `silent(1.0)` (more than three pauses);
    - no `/notify` body, dumped as JSON, contains `SECRET`.
- [ ] **Step 2: Run it** on memory, and on Redis if one is up
  (`HOTLINE_TEST_REDIS_HOST=127.0.0.1 pytest tests/test_epic_e2e.py -v`). Expected: PASS, since
  every part is built. A failure is a defect: fix it here when it is a few lines, with its own
  test at its seam; otherwise stop and report it on the issue with the evidence.
- [ ] **Step 3: The checks** (Global Constraints).

### Task 3: An answer after ten minutes

**Files:**
- Modify: `tests/test_mail_e2e.py:331-355`; `tests/test_epic_e2e.py`

**Seams:**
- **The served app over MCP: a client with MCP tasks (path A)**, through `sent_to_docs`'s
  `call_tool_task`. Catches a hold that gives up after many wake-ups or a moved clock, and a held
  send that also mails its outcome (MAIL-34).
- **The served app over MCP in `mode="legacy"` (path B), with the listen socket.** Catches an
  outcome that a ten-minute-old send never gets, an outcome told twice, and a socket or a name
  that a moved clock ends under the hour.

- [ ] **Step 1: Extend `test_a_held_send_gets_its_answer_after_the_old_bound`** (its app stays
  `build(engine, {"answer_timeout": 30}, default_wait=0.1, max_wait=0.2)`, which `still_waits`
  needs):
  - before serving, `hub.HOLD_EVERY` is `0.05` and the clock is `renewing_fast`'s;
  - after `still_waits` and `docs`'s take, the clock moves to +600 s and the test sleeps 0.5 s,
    ten wake-ups of the hold; then `docs` answers as it does now;
  - besides its asserts, the chat's `a2a://inbox/_index.json`, read after the result, lists no
    row for that task. Its docstring says it is the epic's ten minutes (R18).
- [ ] **Step 2: Write `test_an_answer_after_ten_minutes_reaches_the_listening_chat(engine,
  monkeypatch)`** in `tests/test_epic_e2e.py`, on `config(engine)`.
  - `renewing_fast`. `docs` connects first (`mode="legacy"`), which makes its inbox; the chat is
    `alice` in `mode="legacy"`.
  - `alice` reads `_listen`, opens the socket, `silent(0.2)`, and sends `SECRET` to `docs`,
    `wait_seconds` 0.
  - `docs` reads `a2a://inbox/next` and gets it. The clock moves to +600 s; `silent(0.2)`.
  - `docs` answers by `task_id` with `"pong"`.
  - Asserts:
    - `status(docs, "alice")`, read after the move, is `online`;
    - the socket's one frame is `Your message to docs ended (completed): read
      a2a://inbox/<id>`, and it is silent for 0.5 s after;
    - `alice`'s `a2a://inbox/next` gives that outcome with the message `"pong"`;
    - after it, `a2a://inbox/_index.json` lists no row for it, and `a2a://inbox/next?wait=0`
      gives no outcome.
- [ ] **Step 3: Run both,** on memory and on Redis if one is up. Expected: PASS. A failure is a
  defect, handled as in Task 2's Step 2.
- [ ] **Step 4: The checks** (Global Constraints).

### Task 4: The changelog and the deployment page, read as a user who upgrades

**Files:**
- Modify: `CHANGELOG.md` (`[Unreleased]` only); `wiki/Deployment.md:55-60` (Behind a proxy);
  `wiki` (the pointer)

**Seams:** none: no behaviour changes. `tests/test_wiki.py` and the guard hold the pages.

- [ ] **Step 1: Remove what a later line undid.** *Removed*'s "A member's notices: a finished task
  no longer reaches its sender's inbox as mail" goes: *Added*'s outcome line says the opposite.
- [ ] **Step 2: Fold the fixes of this release's own work.** The three *Fixed* lines on the lost
  cancel on 3.11, the cut return, and the 100 + 100 listing go into their *Added* or *Changed*
  lines, as what they do, with no "fixed". The unreachable-Redis line stays: it fixes released
  code.
- [ ] **Step 3: #153's line.** "An `inbox` prompt reads your waiting mail and answers each message,
  and 'check your mail' does the same." becomes: the `inbox` prompt reads your waiting mail and
  answers each message, and the server's instructions tell a model that "check your mail" means
  that.
- [ ] **Step 4: Every breaking change once, with what to do.** Check each is there, and add what's
  missing:
  - sign-in: a gateway in front must pass the bearer on;
  - the upgrade: start on an empty store or a new `store.prefix` (there);
  - a `members` section or a `label:` item fails the load (there);
  - with OIDC, a notifier's `listener` must be set, to a `sub` or `admin` (there);
  - a client names itself with `Hotline-Agent`, or `HOTLINE_AGENT` on stdio, or the plugin's
    `agent` option, in place of joining;
  - listening needs WebSockets through any gateway in front.
- [ ] **Step 5: `Deployment.md`, Behind a proxy.**
  - The sign-in bullet (lines 56-60) lists the listen socket among the doors that ask no bearer:
    its one-use address is its proof (AUTH-2, HTTP-8).
  - One new bullet: a gateway in front must pass WebSocket upgrades on `/inbox/listen/` for
    listening, and the listen address starts from `a2a.public_url` when it is set.
  - Commit in `wiki/` on `issue-156`, push, and stage the pointer.
- [ ] **Step 6: Read `[Unreleased]` whole once more:** no line twice, and none that a later one
  contradicts.
- [ ] **Step 7: The checks** (Global Constraints).

### Task 5: The whole-branch review and the merge into the epic

**Files:** whatever the review finds; `wiki` (the pointer)

- [ ] **Step 1: Merge the base if it moved.** `git fetch origin issue-142`; if `HEAD` lacks it,
  `git merge --no-ff origin/issue-142`. In `wiki/`, if the wiki's `issue-142` is not an ancestor
  of `issue-156`, merge it as a real merge with both parents, push, and stage the pointer. If the
  push can't be made, stop and say so: Dr K makes it.
- [ ] **Step 2: Review the branch whole** against the spec and this plan: the guard's
  allowances each have a reason, the stories fake nothing inside Hotline, and nothing in the
  changelog contradicts the wiki.
- [ ] **Step 3: The checks** (Global Constraints), and `pytest tests/test_epic_e2e.py
  tests/test_mail_e2e.py tests/test_replicas.py` with Redis.
