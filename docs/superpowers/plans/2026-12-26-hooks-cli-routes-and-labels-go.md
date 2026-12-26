# Hooks, the member CLI, the /members routes and labels go: Implementation Plan (#166)

> **History.** Planned on 2026-12-26 on the branch `issue-166`, against `issue-142` with #148, #146
> and #149 merged, from #166's spec, which the epic's agent (#142) approved for Dr K. It is row 5a of
> the epic's plan (`2026-12-25-one-inbox-per-name.md`), the first part of #150. The spec is the
> epic's rows in the wiki's `superpowers/specs/`, already marked *(to go)* and *(proposed)*. This
> plan settles two of them in place: MCP-23's Unsettled note goes, since Dr K ruled that `label:`
> leaves the grammar, CFG-18 says how the load fails, and CFG-4 no longer cites CFG-18 for the
> sections that join. The spec carries no history. This plan
> holds the order and the decisions. Line numbers were checked against the branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** everything of members that no model sees is gone: the Claude Code hooks, `hotline
member`, the six `/members` routes and labels. `join`, `leave`, member mail and its MCP reads keep
working for #150.

**Architecture:** almost all removal. One new grammar rule (a `label:` item is a bad item, except in
a notifier's `addresses`, which keeps #149's text) and one new test module, `tests/member_setup.py`,
that sets members up through the hub so the tests that stay no longer need a route.

**Tech Stack:** Python 3.11+, pydantic, kubed-mcp 0.16, pytest.

**Spec:** in the wiki's `superpowers/specs/`. Deleted: MBR-3, MBR-4, MBR-6, MBR-8 to MBR-20.
Built: MCP-23's no-`label:` item, CFG-18, HTTP-2 without `label=`, DOM-1 without `labels`, MCP-7
without its labels key, TNT-12 by address alone. Struck from kept rows: MBR-1, MBR-2, MBR-5, MBR-7,
MBR-21 to MBR-26, MCP-2, MCP-20, MCP-25, MCP-32, MCP-33, A2A-19, MAIL-1, MAIL-4, MAIL-21, TNT-7,
HTTP-3, and the Members row of `Specification.md`.

---

## Design

### Decided

1. **Five areas, six tasks.** Hooks, then the test setup, then the CLI, the routes, the `label:`
   grammar and the labels themselves. The test setup moves before anything it needs goes, so every
   task leaves `pytest` green on its own.
2. **What stays for #150** (the epic's rulings on `header-proof` and `dead-hub-code`): the header
   proof (`Hotline-Member-Key`, `Hotline-Member-Token`, MCP-34), runner-joined members, and the hub
   code only the removed doors reach: `Members.heartbeat` and its binding, `Mail.take` and
   `Mail.ack` with `RETAKE_IDLE`, and `Members.register` without `member_id`. Their service tests
   (`test_members.py`, `test_mail.py`, `test_members_records.py`) stay. The `Heartbeat` model stays,
   because `Members.heartbeat` takes it.
3. **The routes' wire models go with the routes:** `TakeRequest`, `AckRequest`, `MemberSend`,
   `Taken`, `Acked` and `Sent` (`domain/members.py`, `domain/__init__.py`). `http/errors.py`'s
   `_FIELDS` keeps `RefuseRequest`'s fields alone. `REFUSALS` and `FIXED` stay as they are.
4. **`tests/member_setup.py`** (Task 2) is the one way a test that stays gets a member. It works
   through the app's services, so it needs no route:
   - `async def join(app, namespace, name, *, tenant=DEFAULT_TENANT, accepts=None, labels=None)
     -> dict[str, str]`: `Members.register` with a join `Registration`, answering
     `Joined.model_dump()` (`member_key`, `member_token`, `address`), the shape the route answered.
     Task 6 drops `labels`.
   - `async def take(app, joined, *, tenant=DEFAULT_TENANT) -> list[dict[str, Any]]`:
     `Mail.take(tenant, key, token, wait=1)` in a loop until it gives mail, under
     `asyncio.timeout(ENDS)`.
   - `async def ack(app, joined, ids, *, tenant=DEFAULT_TENANT) -> int` and
     `async def leave(app, joined, *, tenant=DEFAULT_TENANT) -> None`: `Mail.ack` and
     `Members.leave`.
   - `def member_headers(joined) -> dict[str, str]`: the two member headers.
   - `async def answer(served, joined, to, text, *, task_id=None) -> dict[str, Any]`:
     `send_message` over `served.mcp(member_headers(joined), mode="legacy")`. It answers the
     `structured_content`, so a member's answer goes through MCP, the door that stays.
   - `async def runner_joined(app, namespace, name, member_id, *, tenant=DEFAULT_TENANT)
     -> dict[str, str]`: `join`, then `Members.heartbeat` with `Heartbeat(member_id=member_id)`.
5. **A `label:` item.** `_label`, `LabelCondition`, `_decoded` and the `labels` argument of
   `SelectionItem.matches` and `Selection.matches` go. `_condition` raises `LabelItem(ValueError)`
   for a part that starts with `label:`. `_item` turns it into `NO_LABEL` when `source ==
   ADDRESSES` and into `SHAPE` otherwise, so #149's `addresses item N can't name a label.` stays
   word for word and `addresses_of` loses its own loop. The new texts are:
   - `SHAPE = "must be [alias=]name, [alias=]namespace/name or a glob, joined with ';'."`
   - `ALIASED = "can't give an alias to a glob or a ';' condition."`
   - CFG-18 needs no code of its own: `AgentEntry._accepts_is_a_selection` already fails the
     load at `agents[N].accepts`, naming the item by position.
6. **Accept lists by address alone** (TNT-12). `Directory._labels_of` goes, and so does the
   `bound` keyword of `Directory._accepting`, `cards`, `card`, `unknown` and `require`, with the
   callers that pass it to `Directory` (`hub/hub.py:463`, `:504`, `:1518`,
   `mcp/visibility.py:212`). `Hub.accept` keeps its own `bound`: MAIL-22's notice needs it.
   `Caller.bound` stays, with its comment reworded to the notice.
7. **`GET /agents?label=…`** is ignored, as any unknown parameter is. The `LABEL` param, its loop
   in `http/routes.py:102-110` and `Directory.cards(labels=)` go.
8. **No compatibility for stored records.** `MemberRecord` keeps `extra="forbid"`, so a record
   written with `labels` before this no longer reads. Nothing between this and #150 is deployed:
   the epic ships whole, drops old keys at its upgrade (STA-1), and #150 deletes member records.
9. **`caller._ascii` stays.** A valid selection is ASCII, but the carry copies the raw text,
   so the function still keeps the carry latin-1. Its docstring loses the label, and its test
   carries a non-label text.
10. **`hotline` keeps no commands of its own:** `cli = Cli(SERVER_NAME, build=build,
    components=components())`.

### If #147 lands first

Merge `issue-142` into this branch before Task 6's checks. Keep each hook in `TaskRecords.update`
as its own call, keep every row of STA-1 from both sides, and settle the wiki pointer by merging
the wiki commits.

## Global Constraints

- Python 3.11 floor: no 3.12+ syntax.
- No task changes a file under `.github/`. CI needs no change: `examples/**` still holds
  `config.yaml`, and the package job's `hotline --help` still runs.
- A refusal or a load error quotes no value: an item is named by its position.
- A hub text that names an argument or a tool is `HotlineError.worded`.
- The checks every task passes: `ruff check .`, `pytest`, `python scripts/generate_wiki.py
  --check`, `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`, and model-docs'
  check (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`), which may print only the
  four `Specification.md` link problems the base has. A task that changes a route, a tool or the
  config runs `python scripts/generate_wiki.py` and `python -m kubed.mcp.generate
  kubed.hotline.main:create_app --write` first, and Redocly's lint (`npx @redocly/cli lint
  generated/openapi.yaml`) where it can.
- A task that removes what a *(to go)* row or part describes deletes that text. A task that builds
  a row takes its *(proposed)* off. No number is reused. A kept row's reference to a deleted row is
  dropped or replaced by the row that still says it, in the same task: model-docs' check fails on a
  citation defined nowhere, so each task's spec step ends by running it. A Mismatch line is a
  paragraph after its row.
- Each task adds its own line under `[Unreleased]` → `### Removed` in `CHANGELOG.md`, and keeps
  `AGENTS.md` and the wiki pages it touches true.

## Review Focus

1. A `label:` item in a notifier's `addresses` still fails the load with `can't name a label`, not
   the bad-item text: `test_notifiers.py`'s existing test holds it (Task 5).
2. A member that answers over MCP with its headers still completes an A2A or MCP asker's task, as
   the send route did: `test_mail_e2e.py`'s answers go through `answer` (Task 2).
3. A config that kept `label:team=x` in an agent's `accepts` fails to load with the entry's
   position and never the text (Task 5).
4. A client that still sends `GET /agents?label=team=x` gets the whole roster, not a `400` (Task 5).
5. With no `/members` route in the app, `join`, `leave`, the `member_id` proof and the inbox reads
   are untouched: `test_join_e2e.py`, `test_inbox.py` and `test_member_e2e.py` pass with only their
   route parts removed (Task 4).

---

### Task 1: The hooks go

**Files:**
- Delete: `kubed/hotline/hooks/` (all four files), `examples/claude-code/` (`settings.json`,
  `mcp.json`), `tests/test_hook_claude.py`, `tests/test_hook_state.py`, `tests/test_hooks_e2e.py`
- Modify: `kubed/hotline/main.py` (`_hook_arguments`, `_hook`, the `hook` command, the module
  docstring and the comment above `cli`), `pyproject.toml:123` (`kubed.hotline.hooks`),
  `pyproject.toml:95-96` (the comment: "whose ``member`` command parses its own arguments"),
  `tests/test_main.py:152-200` (the four hook tests), `README.md:81` (the hook sentence),
  `kubed/hotline/plugin/skills/hotline/SKILL.md:86` (the sentence on Hotline's hooks)
- Spec: `members.md`, `mcp-surface.md`, `mail.md`, `Specification.md`
- Docs: `wiki/Members-and-Mail.md` ("A Claude Code session that joins on its own"),
  `wiki/Installing.md:66`, `AGENTS.md`, `CHANGELOG.md`

**Seams:** none new: it removes behaviour. `test_packaging.py` holds the package list, and
`test_main.py`'s other help tests hold the CLI.

- [ ] **Step 1: Remove** the files and code above.
- [ ] **Step 2: Run** `pytest tests/test_main.py tests/test_packaging.py -v`. All pass.
- [ ] **Step 3: Spec.**
  - `members.md`: delete MBR-6, MBR-8 with its paragraphs and its "Later." note, and MBR-9 to
    MBR-14, with the Claude Code, Antigravity and Codex CLI headings. From the intro, delete
    "Inbound messages reach it through its harness's hooks." and the hook-facts sentence, and drop
    "and no hook takes mail" from the file's header. Delete the first use case (a Claude Code
    session reaching an Antigravity session before its next model step).
    - MBR-1's `member_id` comes "from the session's own id", not from the hooks.
    - MBR-3: delete its `/hooks/claude` table row and "the `/hooks/claude` row is *(proposed)*
      (MBR-9)".
    - MBR-7's "A client with no hooks reads" becomes "A client reads".
    - MBR-16: delete from "A session's hooks bind or register, never both (MBR-8)." to the end of
      the row.
    - MBR-21: delete the state file ("a hook of a member that registered itself keeps them … the
      session ends."), and "and every `hotline` hook uses it, so a rename never breaks a hook"
      becomes "uses it".
    - MBR-22: delete "its next hook call gets `403` … and is told only when its address changed."
    - MBR-26: drop "(MBR-8)", and "A member with no hooks is made present" becomes "A member is
      made present".
  - `mcp-surface.md`: delete MCP-2's *(proposed)* hook sentences ("A hook sends its session's name
    … is open (MBR-8).") and MCP-20's "Mismatch: the hooks' text (MBR-6) …".
  - `mail.md`, the first use case: "the turn joins under that name, and its first hook takes the
    comment" becomes "and the job reads the comment from its inbox (MAIL-23)".
  - `Specification.md`'s Members row: drop "hook endpoints, and the Claude Code, Antigravity and
    Codex integrations".
- [ ] **Step 4: Docs.**
  - `AGENTS.md`: delete the `hooks/` layout row, and the invariants "A hook never fails its
    session", "A hook acks only after its output is written", "A subagent's hook does nothing",
    "`SessionEnd` never leaves a joined member", "A hook imports neither FastMCP nor the hub over
    HTTP" and "The state file is the only place …". Take `hook` out of `main.py`'s layout row and
    out of "`main.cli` is kubed-mcp's `Cli`".
  - `CHANGELOG.md`: "`hotline hook claude` and the example Claude Code settings in
    `examples/claude-code/`."
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 2: Tests set members up through the hub

**Files:**
- Create: `tests/member_setup.py` (Decided 4)
- Modify, each route call that sets up a test that stays (`POST /members/register`, `…/inbox/take`,
  `…/inbox/ack`, `…/send` and `DELETE /members/{key}`) now goes through `member_setup`:
  - `tests/test_mail_e2e.py`: its `join`, `take`, `answer` and `ack` helpers, in all seven tests;
  - `tests/test_resources_e2e.py:90`, and `tests/test_mcp_tasks_e2e.py`'s
    `test_tasks_cancel_cancels_mail_on_path_a`, which import `test_mail_e2e`'s `join` and `take`;
  - `tests/test_mesh_e2e.py`: `join`, `take`, and `route_send` where it is not the door under test
    (`:436`, `:491`, `:498`), in `two_tenants_share_names…`, `mail_sent_in_a_tenant…`,
    `a2a_client_echoes_its_cards_tenant`, `glob_selection_follows_a_renamed_member` (its
    registration as below, for `test_join_e2e.py`),
    `label_group_reaches_each_other` and `accept_list_refuses_an_outsider…`;
  - `tests/test_accepts_e2e.py`: `join`, and the asker's send at `:206`;
  - `tests/test_tenants_e2e.py`: `join`, `take` and the send at `:228`; `default_still_works…`
    joins through `member_setup.join`;
  - `tests/test_refuse_route.py`: `mailed`;
  - `tests/test_notifications.py`: `ends` (`leave`) and `a_hooks_take` (`Mail.take`, then a box
    that is empty);
  - `tests/test_join_e2e.py`: `runner_bound` becomes `member_setup.runner_joined`. The
    registrations at `:301` and `:514`, and `test_mesh_e2e.py:353`'s, register a session (a
    `member_id`, its `harness`, an `alias`): they call `Members.register` with that
    `Registration` directly, since `member_setup.join` is a join by name.
- Test: the files above

**Seams:** none new. Only the tests' setup changes. Each test asserts what it asserted before, and
the route tests themselves (`test_members_routes.py`, `test_mail_routes.py`,
`test_member_send_route.py`, and the route doors of the multi-door tests) stay until Task 4.

- [ ] **Step 1: Write** `tests/member_setup.py`.
- [ ] **Step 2: Move** each setup call above onto it.
- [ ] **Step 3: Run** `pytest tests/test_mail_e2e.py tests/test_resources_e2e.py
  tests/test_mcp_tasks_e2e.py tests/test_mesh_e2e.py tests/test_accepts_e2e.py
  tests/test_tenants_e2e.py tests/test_refuse_route.py tests/test_notifications.py
  tests/test_join_e2e.py -v`. All pass.
- [ ] **Step 4: Check** that `grep -nE '"/members|/members/' tests/test_mail_e2e.py
  tests/test_resources_e2e.py tests/test_tenants_e2e.py tests/test_refuse_route.py
  tests/test_notifications.py` prints nothing, and that what is left in `test_mesh_e2e.py`,
  `test_accepts_e2e.py` and `test_join_e2e.py` is a route under test.
- [ ] **Step 5: Run the checks** in Global Constraints. All pass. This task changes no spec row,
  doc or changelog line.

### Task 3: The member CLI goes

**Files:**
- Delete: `kubed/hotline/member_cli.py`, `kubed/hotline/workspace.py`, `tests/member_seams.py`,
  `tests/test_member_cli.py`, `tests/test_workspace.py`
- Modify:
  - `kubed/hotline/main.py`: `_member_arguments`, `_member` and the `member` command, with the
    `argparse` and `Invocation` imports (Decided 10);
  - the comments that name `hotline member` on the store: `hub/mail.py:122`, `hub/turns.py:38`
    and `hub/hub.py:417`, which now say "outside a serving app";
  - `tests/test_main.py:121-150`: the two member tests become
    `test_help_lists_no_member_or_hook_command`;
  - `tests/test_tenant_isolation.py`: its import from `test_member_cli` (`:40`) and
    `the_cli_is_unreachable_with_another_tenant`;
  - `tests/test_accepts_e2e.py`: `member_send` and its three tests (`:286-390`), and the
    `Bridge` and `OnLoop` import;
  - `tests/test_notifications.py`: `no_docket_means_no_notification_and_no_error` joins and leaves
    through `member_setup` on an app outside serving, so it has no Docket;
  - `README.md`: the "Sessions and jobs that get mail" section, with its rule, and the
    `[wiki-members]` link it alone used. The line under the quick start says "📖 [Getting
    started][wiki-getting-started] goes on from here".
- Spec: `members.md`, `mcp-surface.md`, `mail.md`, `tenants.md`, `Specification.md`
- Docs: `wiki/Getting-Started.md` ("Join as a member", "Get mail and answer it", and the
  Members-and-mail line of "Next steps"), `wiki/Installing.md:66-67`, `wiki/Members-and-Mail.md`
  ("Join from a shell or a CI job", "Choose who may write to you", "Take, answer and leave", and
  the intro, which names the MCP reads and notifiers that remain), `wiki/Tenants-and-Selections.md`
  (`:37`, `:110-124`, `:158`: the member's `--tenant` and `--accepts`), `AGENTS.md`, `CHANGELOG.md`

**Seam:** `main.cli`. Its test, `test_help_lists_no_member_or_hook_command`, catches either
command coming back. It misses nothing else: the server's own commands are kubed-mcp's.

- [ ] **Step 1: Write the failing test:** `test_help_lists_no_member_or_hook_command` in
  `tests/test_main.py`. `cli(["--help"], {}) == 0`, and no line of the output, stripped, starts
  with `member` or `hook`.
- [ ] **Step 2: Run it:** `pytest tests/test_main.py -v`. It fails on `member`.
- [ ] **Step 3: Remove** the files and code above.
- [ ] **Step 4: Run** `pytest tests/test_main.py tests/test_tenant_isolation.py
  tests/test_accepts_e2e.py tests/test_notifications.py -v`. All pass.
- [ ] **Step 5: Spec.**
  - `members.md`: delete MBR-15, MBR-17, MBR-19 and MBR-20, the "Joining before the harness"
    heading, and the use case "A runner job joins as `selenium-flow/code-245` …".
    - MBR-1: "A member that joined (MBR-15)" becomes "A member that joined by name".
    - MBR-3's table: "(MBR-17)" goes.
    - MBR-5: delete "and `hotline member send TO TEXT` (`-` reads the text from stdin)".
    - MBR-21: delete "`member join` writes `HOTLINE_MEMBER_KEY` … beside `HOTLINE_MEMBER`" and the
      `--env-file` sentences to the end of the row.
    - MBR-22: "A join that replaces a presence (MBR-15)" becomes "A join that replaces a
      presence".
    - MBR-23: "at join (`--accepts`)" becomes "at join (`accepts`, MBR-24)".
    - MBR-25: "The acknowledgement of what `_next` gave (MCP-32) and mail still accepted stay as
      MBR-17 has them." becomes MBR-17's facts: "A member that has left keeps its record for
      `members.record_ttl`, mail to it is still accepted, what `_next` gave is acknowledged
      (MCP-32), and a join by its `member_id` revives it." "(MBR-15)" goes.
    - MBR-26: "(MBR-15)" goes.
    - Add after MBR-21, MBR-22 and MBR-26: "Mismatch: nothing hands out a member token since the
      member CLI is gone; the proof goes with members." Add after MBR-25: "Mismatch: nothing joins
      a member by name or binds a session to one since the member CLI is gone; the runner-joined
      member goes with members."
  - `mcp-surface.md`: the same token Mismatch line after MCP-2 and after MCP-34.
  - `mail.md`: delete MAIL-1's sentences from "A session that registers itself takes
    `HOTLINE_NAMESPACE`" to "else the first.", and MAIL-1's "(MBR-15, MBR-20)" becomes "(MBR-24)".
    MAIL-1's Mismatch becomes "Mismatch: the code takes a member's namespace from its join; it goes
    with members (MBR-24)." Delete MAIL-21's "A presence held through `hotline member` on the store
    … (MCP-32)."
  - `tenants.md`: TNT-7 becomes "A member joins one tenant, the request's (MBR-24)."
  - `Specification.md`'s Members row: drop "joining before the harness".
- [ ] **Step 6: Docs.**
  - `wiki/Members-and-Mail.md`'s "Read mail over MCP" no longer takes the key and token from
    `HOTLINE_MEMBER_KEY` and `HOTLINE_MEMBER_TOKEN`, and drops "with no hooks": a session joins
    with `join` and reads by following its `next` address (MCP-36).
  - `wiki/notes/Tools.notes.md:3-4`: delete "To make a session a member without a plugin, see
    [Members and mail](Members-and-Mail)."
  - `pyproject.toml:95-96`: the comment ends at "kubed-mcp's Cli (its CLI-2)."
  - `AGENTS.md`: delete the `member_cli.py` and `workspace.py` layout rows, `main.py`'s mention of
    its commands, the invariant "`main.cli` is kubed-mcp's `Cli`" and "Direct-store mode refuses a
    memory store", and "(MBR-15)" from "A presence carries the token hash".
  - `CHANGELOG.md`: "`hotline member` (`join`, `heartbeat`, `take`, `ack`, `send` and `leave`) and
    `HOTLINE_NAMESPACE`."
- [ ] **Step 7: Run the checks** in Global Constraints. All pass.

### Task 4: The /members routes go

**Files:**
- Delete: `kubed/hotline/http/members.py`, `tests/test_members_routes.py`,
  `tests/test_member_send_route.py`, `tests/test_mail_routes.py`
- Modify:
  - `kubed/hotline/components.py:211-216`: `MembersComponent` registers `inbox` alone, and its
    docstring loses "its control plane";
  - the wire models (Decided 3): `kubed/hotline/domain/members.py`, `domain/__init__.py`,
    `http/errors.py`;
  - `kubed/hotline/mcp/membership.py:84`: the comment names `POST /inbox/refuse`'s errors, not the
    `/members` routes'; `hub/member_records.py:66`'s comment (Step 6);
  - the route doors and route tests that are subjects:
    - `tests/test_accepts_e2e.py`: `the_members_route_reads_as_a_ghost`, and the `members`
      param of `an_answer_lands_through_every_door`;
    - `tests/test_mesh_e2e.py`: `route_send` and the route door of
      `mail_sent_in_a_tenant_reaches_only_its_own_member` and
      `accept_list_refuses_an_outsider…`;
    - `tests/test_tenant_isolation.py`: the `member` door of `send_work` and the tests that
      use it (`:206`, `:278`, `:456`, `:700`, `:750`), and the route parts of
      `a_take_is_in_its_tenant` and `a_member_is_unreachable_with_another_tenant`; their MCP
      `_next` parts stay;
    - `tests/test_tenants.py`: the member door of `a_send_to_an_agent_outside_the_tenant…`
      (`:715-721`);
    - `tests/test_caller_address.py`: `a_bad_address_never_reaches_the_member_routes`;
    - `tests/test_routes.py`: `a_body_a_route_reads_empty_is_optional…` goes; the
      `Registration`, `AckRequest` and `MemberSend` rows of
      `a_body_with_a_required_field_has_an_example…` go; and
      `the_tenant_is_a_parameter_of_the_agents_and_member_routes` becomes
      `the_tenant_is_a_parameter_of_the_agents_route`, asserting that no path starts with
      `/members`;
    - `tests/test_inbox.py`: `a_hook_retakes_what_next_gave_once_idle` (`test_mail.py` holds the
      retake at the service);
    - `tests/test_join_e2e.py`: the two route refusals of `a_member_tools_name_is_refused`
      (`:152-174`), and the heartbeat tests `a_heartbeats_title_renames_a_registered_session`,
      `a_heartbeats_title_never_renames_an_alias` and
      `a_runner_joined_member_keeps_its_name_whatever_its_title` (`test_members.py` holds the
      heartbeat at the service).
- Regenerate: `generated/`, `wiki/Endpoints.md`; edit `wiki/notes/Endpoints.notes.md:5-6`
  (the `{member_key}` and `Hotline-Member-Token` lines) and `:18` (`/members/*`)
- Spec: `members.md`, `mcp-surface.md`, `http.md`, `mail.md`, `state.md`
- Docs: `wiki/Members-and-Mail.md`, `AGENTS.md`, `CHANGELOG.md`

**Seam:** the OpenAPI document, through `test_routes.py`. Its test catches a `/members` path coming
back, and `generated_is_current` catches a stale `generated/`. The remaining tests of `join`,
`leave`, mail and the inbox hold that nothing else moved (Review Focus 5).

- [ ] **Step 1: Write the failing test:** `the_tenant_is_a_parameter_of_the_agents_route` asserts
  `not any(path.startswith("/members") for path in document["paths"])`.
- [ ] **Step 2: Run it:** `pytest tests/test_routes.py -v`. It fails.
- [ ] **Step 3: Remove** the files, code and tests above, and regenerate.
- [ ] **Step 4: Run** `pytest`. All pass, and `grep -rn '/members' kubed tests generated` prints
  nothing.
- [ ] **Step 5: Spec.**
  - `members.md`: delete MBR-3 with its table, MBR-4, MBR-16 and "The HTTP control plane"
    heading.
    - MBR-1: delete "and a joined member has none until its session binds (MBR-16)".
    - MBR-1, MBR-2 and MBR-22: strike what only a heartbeat or a route does (a heartbeat's
      rename, a heartbeat refreshing or reviving the presence, `409`, `403`, `404`), keeping what
      `join` and `leave` still do (MBR-24, MBR-25).
    - MBR-5: delete the sentence from "`POST /members/{member_key}/send`" to "a single open
      task."
    - MBR-21: delete "every `/members/{member_key}` route uses it".
    - MBR-22: "Taking, acknowledging, sending, heartbeating and leaving need the member's current
      `member_token`, sent as the `Hotline-Member-Token` header, else `403`" becomes "Reading the
      inbox and sending as the member need its current proof, else they are refused as MCP-34
      says"; "each is `403`" becomes "each is refused"; "A second `DELETE` …" and "A `member_key`
      that is unknown, expired or malformed is `404`" go; "(`409`, MAIL-15)" becomes
      "(MAIL-15)".
    - MBR-23: "or registration (`accepts` in the register body)" goes.
    - MBR-26: "The HTTP routes are unchanged." goes, and so does "as a registration by
      `member_id` over HTTP already allowed (MBR-1)".
  - `mail.md`: MAIL-5's "(MBR-4)" becomes "(MCP-32)"; MAIL-6's "after its session is bound
    (MBR-16)" goes; MAIL-22's "or the member routes' token, MBR-5" goes; MAIL-7's and MAIL-21's
    "each join and heartbeat" and "every join and heartbeat" lose the heartbeat.
  - `state.md`: the `mid:` row's "(MBR-16)" becomes "(MBR-24)".
  - `mcp-surface.md`:
    - MCP-2: delete "The member routes (`/members/...`) never read … not refused."
    - MCP-32: delete "apart from the hooks' and the member routes' reader (MBR-4)", the clause
      on "a take by a hook or `POST /members/{key}/inbox/take`", "(a hook's take included, so it
      can stay above 0 when `message` is null)", the sentence "a take by a hook or `POST
      …/inbox/take` retakes it once it has been idle `RETAKE_IDLE`", "or first by a hook's
      retake", ", and a hook retakes it" and "a take by a hook or the take route is left as it
      is". "one idle past the retake window (`RETAKE_IDLE`) first, then a new one (MBR-4's
      order)" becomes "a message another reader took and left unacknowledged for `RETAKE_IDLE`
      (30 seconds) first, then a new one": MBR-4 held the value, and the code keeps it for #150.
    - MCP-33: "so it counts a hook's take as `_next`'s `remaining` does" goes.
  - `http.md`: HTTP-3 drops "and the `/members/*` routes (*(to go)*", keeping `POST
    /inbox/refuse` (HTTP-6) in the list.
- [ ] **Step 6: Docs.** `wiki/Members-and-Mail.md` loses any route left in it. The comment at
  `hub/member_records.py:66` loses "the hooks' and the member routes' reader". `AGENTS.md`:
  delete the `http/members.py` layout row, and "`/members` routes" from `http/errors.py`'s row if
  it names them. In "The inbox is read only through `Mail`", "never a hook's take" becomes "never
  another reader's take" (the library hook's sentences stay). In "A member's task is told each
  settled state once", "the route's own key" goes. The invariant on `Members` refusing a key
  stays: MCP proves keys. `CHANGELOG.md`: "The `/members` routes: `register`, `heartbeat`,
  `inbox/take`, `inbox/ack`, `send` and `DELETE`."
- [ ] **Step 7: Run the checks** in Global Constraints, Redocly's lint included. All pass.

### Task 5: `label:` leaves the grammar

**Files:**
- Modify:
  - `kubed/hotline/domain/selection.py` (Decided 5, and its module docstring at `:4` and the
    comment at `:39`, which no longer name a label selector), `domain/__init__.py`
    (`LabelCondition`);
  - `kubed/hotline/hub/directory.py` (Decided 6: `_labels_of`, `_accepting`, `bound`, the
    `matches` calls at `:150` and `:298`, and `cards(labels=)`, Decided 7), `hub/hub.py:406-412,
    463, 504, 1518`, `mcp/visibility.py:212`;
  - `kubed/hotline/http/routes.py` (`LABEL`, its docstring and its loop, Decided 7; the
    `agents` param's description loses `label:KEY[=VALUE]`);
  - `kubed/hotline/caller.py:88` and `:136` (Decided 9), `backends/base.py:281` ("matched
    against the caller's address");
  - the tests that assert on `label:` items or `label=`:
    - `test_selection.py`: the label tests, the `label:` params, and every `matches(…, {})`;
    - `test_selection_e2e.py`: `agents_mode_lists_a_tool_per_selected_member`'s label item,
      `a2a_agents_is_the_selection` and `a_label_value_outside_latin_1_works_on_both_paths`;
      `a_bad_item_is_invalid_params…` uses `label:k=v` as its bad item;
    - `test_agent_tools.py`: `BAD` and the label row of `a_selection_lists_members_as_tools`;
    - `test_directory.py:274`;
    - `test_members_directory.py`: `labels_in_the_directory_match_every_pair`,
      `label_filter_pairs`, `a_malformed_label_filter…`, `a_label_filter_never_quotes…`,
      `a_label_item_selects_members`, `get_agents_ands_label_with_the_selection`,
      `get_agents_decodes_a_label_value`, and the label items in
      `an_exact_item_selects_a_covered_name`, `a_glob_clash_renames_the_member…`,
      `get_agents_takes_a_selection` and `a_bad_selection_is_a_400…`;
    - `test_accepts.py`: the eight label tests (`:148-330`);
    - `test_accepts_e2e.py`: `only_a_bound_member_lends_its_labels`;
    - `test_mesh_e2e.py`: `label_group_reaches_each_other`;
    - `test_caller.py`: `the_carried_selection_is_ascii_whatever_the_label`, as
      `the_carried_selection_is_ascii` (Decided 9), and the label half of
      `a_query_comma_may_be_encoded`;
    - `test_config.py:800`: `accepts_load_as_written` takes `"*/cluster-*, ops/a"`;
    - `test_members.py:142`: `a_registration_keeps_its_accepts` takes a name item.
- Regenerate: `generated/` (the `accepts` description and `GET /agents`' parameters),
  `wiki/Endpoints.md`, `wiki/Configuration.md`
- Spec: `mcp-surface.md`, `config.md`, `http.md`, `tenants.md`, `members.md`
- Docs: `wiki/Tenants-and-Selections.md`, `wiki/Clients.md:34`, `README.md:127`, `AGENTS.md`,
  `CHANGELOG.md`

**Seams:**
- `Selection.parse`, `accepts_of` and `addresses_of` (`domain/selection.py`). Their tests catch the
  refusal texts for a `label:` item in each place. They miss the door that renders them.
- The config load (`create_app`). Its test catches CFG-18's location and that the item's text is
  not echoed.
- `GET /agents` through the app's ASGI client. Its test catches that `label=` is ignored.
- `Directory.require` through `test_accepts.py`'s app. Its remaining tests catch an accept list
  matched by address, bound or not.

- [ ] **Step 1: Write the failing tests:**
  - `test_selection.py::test_a_label_item_is_a_bad_item`, with `label:team=party`, `label:team`
    and `*/x;label:k=v`: `InvalidSelection` whose text is `Hotline-Agents item 1 must be
    [alias=]name, [alias=]namespace/name or a glob, joined with ';'.`, with the item quoted as
    `named()` quotes it.
  - `test_selection.py::test_a_label_item_in_accepts_is_a_bad_item`: `accepts_of("ops/a,
    label:team=x")` is `accepts item 2 must be …`, never quoting `team`.
  - `test_config.py::test_a_label_item_in_accepts_fails_the_load`: `{**AGENT, "accepts":
    "ops/*, label:team=x"}` raises `ValueError` matching `agents\[0\]\.accepts .*item 2 must be`,
    and `"team"` is not in its text.
  - `test_members_directory.py::test_get_agents_ignores_a_label_parameter`: with two members,
    `GET /agents?label=team=x` is `200` and lists both.
  - `test_selection.py`: the existing tests of `SHAPE` and `ALIASED` with the new texts.
- [ ] **Step 2: Run them:** `pytest tests/test_selection.py tests/test_config.py
  tests/test_members_directory.py -v`. They fail.
- [ ] **Step 3: Implement** Decided 5, 6, 7 and 9, remove the label tests above, and regenerate.
- [ ] **Step 4: Run** `pytest`. All pass, `test_notifiers.py`'s
  `addresses_with_an_alias_or_a_label_item…` included.
- [ ] **Step 5: Spec.**
  - `mcp-surface.md`:
    - MCP-23: "a glob or a label test" becomes "or a glob". Delete the `label:KEY=VALUE` bullet,
      leaving the glob as the one other selector; delete "A glob or a label never selects" →
      "A glob never selects". The `;` example becomes `*/cluster-*;*/*-15`. "no glob, no label,
      no `;`" becomes "no glob and no `;`". Delete from "A label's key and value in an item are
      percent-decoded" to "rebuilds the selection from the same text." Write the two new
      refusal texts in its list. In the *(proposed)* paragraph, the `label:` sentence leaves the
      mark: it moves out as a built sentence after the selector list ("There is no `label:`
      item: … built on one."), adding "A notifier's `addresses` refuses one with its own text
      (CFG-19).", and the rest stays *(proposed)*. The Mismatch keeps "matches members and the
      names with a box (MAIL-4), and refuses an alias or an exact item naming `join` or
      `leave`".
    - MCP-23's "when a glob or a label gives an agent a name" and MCP-25's "each that a glob or a
      label gives" become "a glob".
    - The use case "`Hotline-Agents: */actions-*,label:team=party` …" becomes
      "`Hotline-Agents: */actions-*,ops/deploy` and its directory is every `actions-*` agent and
      `ops/deploy`".
  - `config.md`: CFG-18 loses *(proposed)*.
  - `http.md`: HTTP-2 drops "and by `label=KEY=VALUE` (repeatable, all must match, MBR-18; a
    repeated key is `400`)", "`label=KEY=VALUE` stays as shorthand for … match.", and the
    *(proposed)* "The `label=` filter goes with labels (MCP-23)."
  - `tenants.md`: TNT-12 says it is "matched against the caller's address", and the sentences on
    labels go ("and the labels of the member … name or glob item."). Its *(proposed)* note becomes
    "Only a configured agent declares one: the member part of this row goes with members
    (MAIL-23)."
  - `members.md`: MBR-23's "Its labels count for an accept list only when it is bound by key and
    token (TNT-12)." goes; MBR-18's "and a selection's `label:` items match them (MCP-23)" goes.
- [ ] **Step 6: Docs.**
  - `wiki/Tenants-and-Selections.md`: the two `label:` rows of the selector table, the labelled
    example and its rows, "with no glob, label or `;`", the refusal text at `:104`, and "its
    labels" at `:111`.
  - `wiki/Clients.md:34` and `README.md:127`: the example becomes `*/cluster-*`.
  - `AGENTS.md`: "The selection is read once and matched once" drops "A glob or label clash" to
    "A glob clash"; in "An accept list is checked once", "Caller labels are used only when
    `Caller.bound`: … gets no labels." becomes "A caller is matched by its address alone." and
    "Discovery is not filtered." stays. `CHANGELOG.md`: "`label:` items in a
    selection or an `accepts` (now a bad item, and a config with one fails to load), and `GET
    /agents?label=`."
- [ ] **Step 7: Run the checks** in Global Constraints. All pass.

### Task 6: Labels go from members and cards

**Files:**
- Modify:
  - `kubed/hotline/domain/members.py`: `LABEL_KEY`, `MAX_LABELS`, `MAX_LABEL_VALUE`,
    `SESSION_LABEL`, `MemberRecord.labels`, `Registration.labels` with its two validators, and the
    session-id check in `_join_or_session` (Decided 8);
  - `kubed/hotline/domain/cards.py:48-50`, `views.py:41-42`, `mcp/library.py:298-308` (the
    `_meta` key and docstring), `a2a/mapping.py:39-46` (the extension's `labels`),
    `hub/directory.py:48-83` (the member card and the covered name's card), `hub/members.py:246,
    255, 296, 402, 447`;
  - `kubed/hotline/mcp/membership.py:109-133` (the `labels` argument);
  - the comments that cite a deleted MBR row (Step 7's second grep), in `hub/members.py`,
    `hub/mail.py` and `domain/members.py`;
  - `tests/member_setup.py` (`join` loses `labels`);
  - the tests that assert on labels or pass them:
    - `test_members.py`: the label params of `a_bad_registration_is_refused…`, and the label
      assertions of `join_holds_a_name…` and `a_join_to_a_held_name_takes_it_over`, which
      shows the takeover by `title` instead;
    - `test_members_card.py`: the params are exactly `{presence, waiting}`;
    - `test_members_directory.py`: `member_is_listed_with_its_labels_and_status` becomes
      `…_with_its_status`, plus the labels of `get_agents_shows_labels_and_kind`, the covered
      name's card and `a2a_agents_shows_a_member`, and the `join` helper;
    - `test_library.py:96`, `:110` and `:128`: the `_meta` keys are exactly status, kind and
      title;
    - `test_skeleton.py:59`: `join`'s inputs lose `labels`;
    - `test_join_e2e.py`: `a_label_holding_the_session_id_is_refused`, and the label half of
      `a_bad_label_or_accepts_is_refused…`, as `a_bad_accepts_is_refused…`;
    - `test_mesh_e2e.py`: the label asserts of `two_tenants_share_names…` and `labels_on`;
    - `test_members_records.py:237`: `update_is_a_compare_and_set` changes `title`;
    - the `labels=` setup in `test_notifications.py`, `test_selection_e2e.py`,
      `test_agent_tools.py`, `test_accepts.py` and `test_accepts_e2e.py`.
- Regenerate: `generated/`, `wiki/Tools.md`, `wiki/Endpoints.md`, `wiki/Resources.md`; edit
  `wiki/notes/Tools.notes.md:8-9` (the label sentence)
- Spec: `domain.md`, `mcp-surface.md`, `a2a.md`, `members.md`, `mail.md`, `Specification.md`
- Docs: `wiki/Members-and-Mail.md`, `AGENTS.md`, `CHANGELOG.md`

**Seams:**
- `GET /agents` and an `a2a://agents` read through the app. Their tests catch a card, a row's
  `_meta` or a view that still carries `labels`.
- An A2A card fetch, through `test_members_card.py`. Its test catches the extension's params.
- The `join` tool's input schema, through `test_skeleton.py`. Its test catches `labels` coming
  back.

- [ ] **Step 1: Write the failing tests:** change the assertions above to the exact shapes without
  `labels`.
- [ ] **Step 2: Run them:** `pytest tests/test_members_card.py tests/test_library.py
  tests/test_skeleton.py tests/test_members_directory.py -v`. They fail.
- [ ] **Step 3: Remove** the code above, and regenerate.
- [ ] **Step 4: Run** `pytest`. All pass.
- [ ] **Step 5: Spec.**
  - `domain.md`: delete DOM-1's `labels` row.
  - `mcp-surface.md`: MCP-7 drops `io.kubed.hotline/labels` and "The labels key goes with labels
    (MCP-23)."
  - `a2a.md`: A2A-19's params are `{"presence": "online" | "offline", "waiting": <mail in the
    box>}`.
  - `members.md`: delete MBR-18. MBR-1 drops "and never a label". MBR-2's record is "(name,
    title, token hash)". MBR-23's "with its labels" goes. MBR-24's signature drops `labels?`, its
    refusals "a bad label, title" become "a bad title", and its last sentence ("A label whose value
    holds the caller's session id …") goes.
  - `mail.md`: MAIL-4's "(address and labels)" becomes "(its address)".
  - `Specification.md`'s Members row: drop "labels".
- [ ] **Step 6: Docs.** `wiki/Members-and-Mail.md` loses any label left in it. `AGENTS.md`:
  "`member_id` is a credential: never a label, a view, …" drops "a label". `CHANGELOG.md`:
  "Labels: `join`'s `labels`, and the `labels` of cards, `a2a://agents` rows and A2A cards."
- [ ] **Step 7: Run the done-when checks:**
  - `grep -rnE "member_cli|kubed\.hotline\.hooks|from \.hooks|workspace_namespace|/members|label:|hotline (member|hook)" kubed/`
    prints only #149's refusal of a `label:` item in `addresses`: `domain/selection.py` and
    `notifiers/base.py:40`.
  - `grep -rniE "label" kubed/ | grep -vE "server_label|domain/selection\.py|notifiers/base\.py"`
    prints nothing.
  - `grep -rnE "MBR-(3|4|6|8|9|1[0-9]|20)\b" kubed tests wiki/superpowers/specs AGENTS.md` prints
    nothing: a comment in kept code that cites a deleted row (`hub/members.py:2`, `:52`, `:56`,
    `:359`, `:778`, `hub/mail.py:40`, `:257`, `:273`, `domain/members.py:135`, `:220`, `:248`)
    cites the row that still says it, or none.
  - The checks in Global Constraints, Redocly's lint included. All pass.
