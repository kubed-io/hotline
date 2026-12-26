# A name is its inbox; joining and members go: Implementation Plan (#150)

> **History.** Planned on 2026-12-26 on the branch `issue-150`, against `issue-142` with #148,
> #146, #149 and #166 merged, from #150's spec, which Dr K approved. It is row 5 of the epic's plan
> (`2026-12-25-one-inbox-per-name.md`), after its first part, #166 (row 5a). The spec is the epic's
> rows in the wiki's `superpowers/specs/`, already marked *(to go)* and *(proposed)*. This plan
> settles these points in place:
> - a message's id is its task's id (MCP-39);
> - MCP-41's text gains the plugin's `agent` option (the epic's ruling);
> - the names `anonymous` and `a2a` are no names;
> - a configured agent's name has no inbox in any tenant (MAIL-15);
> - a read that may wait holds its name live for its own wait, never past `hub.max_wait`, plus
>   90 s, and liveness only extends (MAIL-30);
> - MAIL-3's facts move into MAIL-23 and MCP-2's into MCP-37, as both rows go.
>
> The spec carries no history; this plan holds the order and the decisions. Line numbers were
> checked against the branch at planning time.
>
> The epic's agent approved the plan with one change, made on 2026-12-26 before Task 1: a waiting
> read held its name live for `hub.max_wait` + 90 s, so a `?wait=5` read kept a name live, and its
> notifications paused, minutes after its reader hung up. It now holds it for its own wait, clamped
> to `hub.max_wait`, plus 90 s (Decided 2 and 8, MAIL-30).
>
> After Task 3, a stdio connection, which has no headers, could no longer send (MCP-41). Dr K chose
> on 2026-12-26 to give it the process's `HOTLINE_AGENT`, as `HOTLINE_TENANT` gives its tenant:
> Task 3b, built before Task 4.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** a connection's name is its inbox. Any MCP or A2A request with a name makes its inbox,
mail to the name waits there, and the name reads it with `a2a://inbox`, `a2a://inbox/{message_id}`
and `a2a://inbox/next`. Liveness, not presence, pauses the notifications. `join`, `leave`,
`member_id`, members, their proof, their notices and the `members` config are gone.

**Architecture:** a new service, `Inboxes` (`hub/inboxes.py`), over new records in
`hub/records.py`: the inbox record, the tenant's index of inboxes, the per-inbox list of open mail
tasks, and liveness. `Directory` serves inbox cards in place of member cards, `Hub.accept` posts mail
to the box named by the address, and the library reads the box and the tasks by the caller's name.
Then everything that only members used is removed.

**Tech Stack:** Python 3.11+, pydantic, kubed-mcp 0.16 (`Store`, `Bus`, `Inbox`, Docket,
resource libraries), pytest.

**Spec:** in the wiki's `superpowers/specs/`.
- **Built:** MAIL-14, MAIL-23, MAIL-27 to MAIL-30, MCP-37 (the name part), MCP-38, MCP-39, MCP-41,
  A2A-18, CFG-20, MCP-23's inbox part, DOM-1's `inbox` kind and status, TNT-4's inboxes, and STA-1's
  new rows.
- **Deleted:** `members.md` with every MBR row, MAIL-3 to MAIL-7, MAIL-21, MAIL-22, MCP-2, MCP-3,
  MCP-32, MCP-34, MCP-36, A2A-19, CFG-13 and TNT-7.
- **Struck from kept rows:** the member parts of MAIL-1, MAIL-11, MAIL-15, MAIL-36, MAIL-41,
  MCP-1, MCP-4, MCP-6, MCP-7, MCP-19, MCP-20, MCP-21, MCP-23, MCP-25, MCP-26, MCP-29, MCP-33,
  TNT-4, TNT-12, TNT-14, DOM-1, DOM-8, CFG-4, CFG-9 and STA-1.

---

## Design

### Decided

1. **Nine tasks, and Task 3b added after Task 3, ordered so each leaves `pytest` green.** The config, the records, the caller, then
   the notices (which hang on the member proof), mail to an inbox, reading it, liveness, members
   and the docs. A task that replaces a behaviour deletes the tests of the old one and adds the new
   one's tests. Between Task 5 and Task 6 mail lands in inboxes that nothing reads yet. That is
   acceptable inside this pull request, since `issue-142` only ever sees it whole.
2. **Keys** (STA-1), each built in `hub/records.py`; a Docket key's builder sits beside its timer,
   as `lapse_key` and `expire_key` do now. `<inbox>` is the canonical address, `<namespace>/<name>`:
   - `t:<tenant>:inbox:<inbox>`: the inbox record, `InboxRecord {tenant, address, created_at}`
     (`domain/records.py`), built by `inbox_record_key`. A touch creates it if it is absent, with
     `mail.inbox_ttl`. An inbox read and landing mail write it again, which resets the TTL. A send
     never refreshes it.
   - `t:<tenant>:idx:inboxes`: the tenant's index, `[address, …]` newest first, at most
     `INBOX_INDEX_MAX` (1000), with `mail.inbox_ttl` reset on every write (`inbox_index_key`). An
     address joins when its record is made. Each read of the index drops the addresses whose record
     is gone, by compare-and-set, so the selection never matches a dead inbox. Nothing calls
     `Store.keys()`.
   - `t:<tenant>:mail:<inbox>`: the ids of the inbox's open mail tasks, oldest first, at most
     `INBOX_MAIL_MAX` (1000), the oldest dropped as `open:` drops them, with `mail.answer_timeout`
     + 60 s (`inbox_mail_key`). A task joins when it is created and leaves on the write that ends
     it, as `open:` does, in calls of their own beside `_add_open` and `_drop_open`. The listing
     reads it.
   - `t:<tenant>:live:<inbox>`: present while the inbox is live (`live_key`). Its value is the
     expiry, and its TTL runs to that expiry: 90 s (`LIVE_FOR`) after an inbox read. A `next` that
     may wait holds it for its own wait, clamped to `hub.max_wait`, plus 90 s from its start
     (Decided 8), so a `?wait=5` read leaves the name live about 95 s. Liveness only ever extends:
     a write keeps the later of the stored expiry and its own, by compare-and-set, so one reader
     that finishes never cuts short another that still waits, and a replica whose clock is behind
     never shortens it. A reader that hangs up leaves the name live at most 90 s more.
   - The box `box_name(tenant, inbox)` is `t:<tenant>:<inbox>` (the store adds `inbox:`). It moves
     from `member_records.py` to `records.py`, and `TaskRecord.box` holds the inbox's address.
   - `series_key(tenant, inbox)` and `repeat_key(tenant, inbox, …)` take the inbox in place of the
     member key. `lapse_key(tenant, inbox)` stays in `hub/notifications.py`.
   - The bus topic `landed_topic(tenant, inbox)` is `topic(tenant, f"landed:{inbox}")`. `Mail.post`
     publishes on it after `Inbox.send`, and a waiting `next` listens on it.
3. **`Inboxes`** (`hub/inboxes.py`, a singleton `HubComponent` registers) over `InboxRecords`
   (`hub/records.py`):
   - `touch(tenant, address) -> None` makes the record if it is absent.
     - It writes at most once per name a minute per replica (`TOUCH_EVERY = 60`), from an
       in-process map of monotonic times, cleared whole once it holds `TOUCHED_MAX` (10 000) names.
     - It skips the address of any configured agent, enabled or not and whatever its `tenants`
       (`BackendRegistry.agents`). A configured agent's name has no inbox in any tenant, as
       MAIL-41's load check ignores `tenants`.
     - It never raises: a failure is one WARNING naming its type, cancellation aside.
   - `landed(tenant, address)` and `read(tenant, address)` refresh the record, throttled the same
     way.
     - `read` also sets `live:` to now + `LIVE_FOR`; liveness is never throttled.
     - Neither raises.
   - `live(tenant, addresses) -> list[bool]`, `exists(tenant, address) -> bool` and
     `listing(tenant) -> list[str]` read; `listing` leaves out configured addresses.
4. **Every request with a name touches its inbox** (MAIL-23's "any request"):
   - on MCP, a new `HotlineVisibility.on_request`, for every request that reaches it. An inbox
     read refreshes its inbox in the library's own hook too, so a read that kubed-mcp answers
     ahead of the middleware still makes it;
   - on A2A, the JSON-RPC handler (`a2a/rpc.py:228`, where it builds the `Caller`) and the card
     routes;
   - on plain HTTP, `GET /agents` and `POST /inbox/refuse`.

   The A2A and HTTP doors read the name with `caller.agent_of(request)` and touch only when the
   request sent one. A touch runs only for a named caller, and only after the tenant has been read
   without a refusal.
5. **The caller's name.**
   - `Caller.named` is false for `default/anonymous` and `default/a2a`, the two default callers.
     So a client that sends `Hotline-Agent: anonymous` has no name, no inbox, and can't send on MCP.
   - MCP-41's refusal is a `ToolError` in `HotlineVisibility.on_call_tool`, for `send_message` and
     every agent tool, before `_rewrite` and the tasks extension, so nothing is written on either
     path. The text, `NOT_JOINED` in `mcp/visibility.py`, follows the epic's ruling:
     `This connection has not joined Hotline. Give its server entry a Hotline-Agent header, or the hotline plugin its agent option, with a name for this workspace, then reconnect.`
   - `cancel_task` and every read stay open to a connection with no name.
6. **Mail to an inbox.**
   - `Directory`'s cards of kind `inbox` (`inbox_card(address, live)`):
     - title: the name; `given_title`: None;
     - description: `An inbox; mail to it waits until it is read.`;
     - one `mail` skill; `streaming` true, as every card's is (DOM-3: what Hotline offers its
       callers, and A2A-10 streams a mail task); `multi_turn` true, `approvals` false; no
       `accepts`;
     - status `online` while live, else `offline`.

     A2A-18's inbox paragraph states this card, since A2A-19, which stated a member's, goes.
   - Where an inbox card is served:
     - a selection's glob matches the tenant's index;
     - an exact item, `card` and `require` also match a name that `exists` or that a notifier
       covers (`NotifierRegistry.covers`);
     - with no selection, `cards()` lists the index after the configured agents.
   - `require` lets an offline inbox through, as it let a member.
   - `Hub.accept` takes `card.kind == "inbox"` where it took `member`: the box is
     `canonical(request.to)`.
   - `Mail.post` sends with `ttl=mail.inbox_ttl, max_age=mail.answer_timeout`, then calls
     `Inboxes.landed`.
   - An unknown name no notifier covers stays `UnknownAgent`.
   - A2A serves an inbox's card whatever its liveness, with no Mail extension (A2A-19 goes).
     `A2A.card` drops its offline check and `waiting`: `require` already refuses a disabled
     configured agent.
7. **A2A-18.**
   - `Hub.send(..., early: bool = False)`: with `early`, a new mail task to an inbox that isn't live
     (`Inboxes.live`) returns once it is posted, `submitted`, instead of waiting.
   - `A2A.send_message` passes `early=True`.
   - The streaming door and MCP are unchanged.
8. **Reading by name** (MCP-39). The caller's own name is the inbox, and an unnamed caller gets the
   plain miss.
   - **A message's id is its task's id.** The listing and `{message_id}` are built from the
     inbox's open mail tasks, not from the box, so a taken message stays in sight until its task
     ends (MAIL-29). `views.MessageView {id, from, task_id, context_id, text}` (`from` by alias)
     replaces `MailMessage`.
   - A row is `inbox/<task_id>`, its name the sender, its description
     `From <sender> (task <task_id>, <state>).`, and its `_meta` the sender, task, context and
     state. It never shows the text.
   - `{message_id}` is the plain miss unless the task is an open mail task of this inbox.
   - `next` is an `@item("inbox/next", waits="arrival")`. kubed-mcp matches a concrete path before
     `inbox/{message_id}`.
     - `Mail.next(tenant, inbox) -> tuple[MessageView | None, int]` takes one entry as the one reader
       `READER = "next"`: an entry idle for `RETAKE_IDLE` (30 s) first, then a new one.
     - It moves the entry's task from `submitted` to `working` by compare-and-set (box and state
       checked), then acks the entry.
     - An entry whose task isn't `submitted`, or that carries no task, is acked and the next is
       taken, up to the box's size read before the first take.
     - It answers `{message, uri, waiting}`, where `waiting` counts the inbox's tasks still
       `submitted`.
   - `RETAKE_IDLE` stays, though the epic's note lists it with `Mail.take`. `next` uses it today
     (`mail.py:420`), and without it a reader that dies between its take and its compare-and-set
     strands a `submitted` message the notifier keeps announcing.
   - The waits hook `arrival` returns None when a message waits or `hub.max_wait` is 0. Otherwise
     it returns a coroutine that waits on `Bus.wait_for(landed_topic, check, timeout=hub.max_wait)`,
     where `check` counts the inbox's `submitted` tasks, and calls `Inboxes.read` at its start and
     every `LIVE_FOR / 3` while it waits.
     - kubed-mcp 0.16.1 hands the hook the caller and the variables, not the read's seconds
       (`_libraries._pending`), and runs it under the read's own wait, clamped to the library's
       cap, cancelling it when that wait ends (`item`'s docstring). So the renewals hold the name
       live for exactly the read's own wait, never past `hub.max_wait`, and the `next` read that
       follows the wait sets the last 90 s. A hang-up cancels the coroutine, and the name lapses
       90 s after its last renewal.
     - Ruling: renewals, not a hold computed from `?wait=`. Reading `wait=` from the URI in
       `on_read_resource` would re-parse kubed-mcp's private `_wait` and stand in for an upstream
       feature (AGENTS.md: `upstream/` is gone). The cost: one `live:` write every 30 s per
       waiting reader.
   - Every inbox read (the folder, a message, `next`) calls `Inboxes.read`.
9. **Liveness drives the notifications**, in two steps.
   - **Task 5**, where the box becomes the address, owns the series' keying:
     - `Notifications.landed` and `repeat` read `InboxRecords.live` where they read
       `MemberRecords.present`;
     - `series_key` and `repeat_key` take the inbox;
     - `NotificationSeries` loses `member_key`, and its `address` is the inbox.
   - **Task 7** owns the lapse:
     - `Notifications.seen(tenant, inbox, until)` replaces the `lapse:<inbox>` timer to fire
       `LAPSE_MARGIN` after the `live:` expiry `Inboxes.read` wrote. `Inboxes.read` calls it, and
       it never raises;
     - `lapsed(tenant, inbox)` resumes the series when the inbox is no longer live (`_resume`);
     - `present`, `absent` and `_ended` go. (`_release_next` goes in Task 6, with `_next`.)
10. **What stays for others.** #151 owns `_me`, MCP-7's and HTTP-2's *(proposed)* lines and the
    roster's liveness beyond the card's status. #154 owns full addresses and `Hotline-Client`, #160
    sign-in and `listener`, #152 MAIL-34 and MCP-44, #153 the `inbox` prompt and MCP-20's mail
    sentence, and #155 the listen address. Their *(proposed)* text stays as it is.
11. **Where the facts of deleted rows go.**
    - MCP-2's are moved into MCP-37 by Task 8: the name is self-asserted, a gateway that keeps
      callers apart sets it from a verified claim, and it strips `agent` from the query on the
      routes where it doesn't set the header. Its citations (A2A-8, MCP-24, TNT-9, TNT-14,
      `state.md:50`, `responses-binding.md:42`) move to MCP-37.
    - MAIL-3's are moved into MAIL-23 by Task 5:
      - the order is arm `expire:`, record the task, then `Inbox.send`, so a crash ends by
        `mail.answer_timeout`;
      - an MCP task-mode send waits for the answer only a bounded time;
      - a path A send cancelled while it waits cancels the mail task, shielded, unless the hub is
        stopping, and the message stays in the box;
      - a sender Hotline can't identify is `anonymous` (`a2a` on A2A).

      Its citations (MCP-17 at `mcp-surface.md:537`, STA-13 at `state.md:206`, TNT-14) move to
      MAIL-23.
    - A configured agent's name has no inbox in any tenant: Task 2 adds "in any tenant, whatever
      its `tenants`" to MAIL-15.
    - A leftover `members` section fails the load through kubed-mcp's composed config, which
      forbids unknown keys (`Config`, `extra="forbid"`). Hotline adds no text of its own, and CFG-4
      says so.
12. **Each task that deletes a row moves its citations in the same task**, wherever they are:
    the spec files, `members.md` while it lives, and `Specification.md`. It finds them with
    `grep -rnE "\b(<IDs>)\b" wiki/superpowers/specs`. Task 1 also rewrites `mail.md`'s reading guide
    (`mail.md:34-38`) to its final form, citing no row that goes, so no later deletion reaches it.
13. **The epic's notes on #166.**
    - The test names the epic flagged go with their tests: the two `test_mail.py` hook tests
      (`:1292`, `:1343`) with `Mail.take` (Task 6), and `a_hooks_take` with presence (Task 7).
    - The `BOUND` text goes with `Members` (Task 8).
    - Task 8 folds the two label tests in `test_selection.py` into their parameter lists, and
      rewords CFG-18 and MCP-23 to "nothing carries labels".

### If #147 lands first

Merge `issue-142` before the last task's checks (`git fetch origin issue-142`, `git merge
origin/issue-142`). Keep each `TaskRecords.update` hook a separate call, and keep every STA-1 row
either side added.

## Global Constraints

- Python 3.11 floor: no 3.12+ syntax.
- No task changes a file under `.github/`. CI needs no change.
- Tenant is a required first parameter below the doors; every key goes through a builder, and only
  `domain.tenant_key` formats `t:`.
- A refusal or a load error quotes no value. A hub text that names an argument or a tool is
  `HotlineError.worded`.
- What a request does to an inbox (touch, refresh, liveness, the lapse timer) never fails that
  request: a failure is one WARNING naming its type.
- The checks every task passes:
  - `ruff check .`
  - `pytest`
  - `python scripts/generate_wiki.py --check`
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - model-docs' check (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`), which may
    print only the four `Specification.md` link problems the base has.

  A task that changes a route, a tool, a resource, the config or a `wiki/notes/*.notes.md` file runs
  `python scripts/generate_wiki.py` and `python -m kubed.mcp.generate kubed.hotline.main:create_app
  --write` first, and Redocly's lint (`npx @redocly/cli lint generated/openapi.yaml`) where it can.
- A task that builds a row takes its *(proposed)* off. A task that removes what a *(to go)* row or
  part describes deletes that text. No number is reused. A kept row's citation of a deleted row is
  dropped or moved to the row that says it now, in the same task. A Mismatch is a paragraph after
  its row, deleted by the task that ends it.
- Each task adds its user-facing line to `[Unreleased]` in `CHANGELOG.md`, and keeps true the
  `AGENTS.md` lines and the wiki pages that describe what it changes.

## Review Focus

1. Two connections of one name each hold `a2a://inbox/next?wait=30` and one message lands: exactly
   one read gives it, and the other answers `message: null` at its timeout (Task 6).
2. A message whose sender cancelled its task before anyone took it: `next` acks it, gives the next
   one, and the listing no longer shows it (Task 6).
3. A connection with no name still reads `a2a://agents`, its own `a2a://tasks/…` and calls
   `cancel_task`: MCP-41 refuses only sends (Task 3).
4. A configured agent listed only in another tenant: its name gets no inbox in this one, and a send
   to it is an unknown agent here (Task 2, Task 5).
5. `Hotline-Agent: anonymous` sent explicitly is no name: refused on a send, and no inbox is made
   (Task 3).

---

### Task 1: The `mail` config section

**Files:**
- Modify:
  - `kubed/hotline/config.py:146-207` (`MembersSettings` keeps `ttl`, `join_ttl` and `record_ttl`;
    `answer_timeout`, `message_ttl`, `mail_ttl` and `_mail_never_outlives_the_record` go);
  - `kubed/hotline/config.py:316-328` (the root check reads `mail`);
  - `kubed/hotline/components.py` (a `MailComponent`, section `MailSettings`, in
    `main.components()` before `HubComponent`);
  - `kubed/hotline/hub/mail.py` (`MailSettings`: `_due`, and `post`'s `ttl=inbox_ttl,
    max_age=answer_timeout`);
  - `kubed/hotline/hub/records.py:220-230, 300-325, 427` (`OPEN_MARGIN` after
    `mail.answer_timeout`);
  - `kubed/hotline/hub/notices.py` (its TTL becomes `mail.inbox_ttl`);
  - `kubed/hotline/hub/member_records.py` (a covered name's claim lives `record_ttl`);
  - `examples/config.yaml`.
- Regenerate: `generated/`, the wiki's `Configuration` page.
- Test: `tests/test_config.py`, `tests/test_members_config.py` (its `answer_timeout` and
  `message_ttl` tests move to `test_config.py` as `mail`'s), `tests/test_mail.py` (the lifetime
  tests).
- Spec: `config.md`, `mail.md`, `state.md`.

**Interfaces:**
- Produces: `config.MailSettings` (`@config("mail")`):
  - `answer_timeout: int`, `gt=0`, default 3600, env `MAIL_ANSWER_TIMEOUT`, arg
    `--mail-answer-timeout`;
  - `inbox_ttl: int`, `gt=0`, default 604800, env `MAIL_INBOX_TTL`, arg `--mail-inbox-ttl`.
  - The root check's text is `hub.task_ttl must be greater than mail.answer_timeout`.

**Seams:**
- The config load (`create_app({...})`, `load_config`) catches a default, a bound, the root check
  and the env and arg names.
- `Hub.accept` to a member's box, through the existing fake `Inbox` of `test_mail.py`, catches the
  `ttl` and `max_age` the message is sent with, and the `expire:` time.

- [ ] **Step 1: Write the failing tests.**
  - `test_mail_section_defaults`: `answer_timeout == 3600`, `inbox_ttl == 604800`.
  - `test_task_ttl_must_exceed_mail_answer_timeout`: `hub.task_ttl: 3600` with the default fails
    naming `hub.task_ttl must be greater than mail.answer_timeout`.
  - `test_mail_section_from_env`: `MAIL_INBOX_TTL=60` loads 60.
  - In `test_mail.py`: the post sends `ttl=604800, max_age=3600`, and the expiry is armed
    `answer_timeout` from now.
- [ ] **Step 2: Run** `pytest tests/test_config.py tests/test_mail.py -v`. The new tests fail.
- [ ] **Step 3: Implement** `MailSettings`, `MailComponent` and the reads above.
- [ ] **Step 4: Run** the step 2 tests. They pass.
- [ ] **Step 5: Spec.**
  - CFG-20 loses *(proposed)*, and its last sentence becomes: "`answer_timeout` is checked on the
    root against `hub.task_ttl`: a config whose `hub.task_ttl` is at or below it does not load
    (MAIL-27)."
  - CFG-4, and the Config row of `Specification.md:38`: `mail` joins the built list.
  - CFG-13 loses its `answer_timeout` and `message_ttl` rows and its paragraph.
  - STA-1:
    - the `open:` and `notify:` rows read `mail.answer_timeout`, and the `open:` row drops
      "(`mail.answer_timeout` once CFG-20 is built)";
    - the box row reads `mail.inbox_ttl` after its latest message, each message at most
      `mail.answer_timeout` old;
    - the `name:` row's covered-name claim reads `members.record_ttl`.
  - Delete MAIL-5: MAIL-27 says it now. Move its citations to MAIL-27 (Decided 12), among them
    MAIL-16's "(MAIL-5)", MAIL-3's, `Specification.md:17-18` ("MAIL-3, MAIL-5, MBR-5" becomes
    "MAIL-33") and `members.md`'s.
  - Rewrite `mail.md`'s reading guide (`mail.md:34-38`) to its final form (Decided 12):
    - addresses (MAIL-1, MAIL-2);
    - inboxes (MAIL-15, MAIL-23 to MAIL-30);
    - timers (MAIL-16, MAIL-9);
    - the bus (MAIL-19, MAIL-20; MAIL-11 to MAIL-13 are not planned);
    - transports (MAIL-14);
    - answering (MAIL-32 to MAIL-35);
    - notifying (MAIL-36 to MAIL-41).
- [ ] **Step 6: Docs.**
  - `AGENTS.md`: "A send to a member is mail" reads `mail.inbox_ttl` and
    `mail.answer_timeout`.
  - `CHANGELOG.md` → Changed: "`mail.answer_timeout` and `mail.inbox_ttl` replace
    `members.answer_timeout`, `members.message_ttl` and `members.record_ttl` for mail."
- [ ] **Step 7: Run the checks** in Global Constraints. All pass.

### Task 2: Inbox records and `Inboxes`

**Files:**
- Create: `kubed/hotline/hub/inboxes.py`, `tests/test_inboxes.py`
- Modify:
  - `kubed/hotline/hub/records.py` (the builders of Decided 2 and `InboxRecords`);
  - `kubed/hotline/domain/records.py` (`InboxRecord`);
  - `kubed/hotline/hub/__init__.py`;
  - `kubed/hotline/components.py` (`InboxRecords`, `Inboxes` singletons);
  - `kubed/hotline/hub/member_records.py:56-61` (`box_name` moves out; its importers take it from
    `records`).
- Spec: `state.md`.

**Interfaces:**
- Produces:
  - `InboxRecords(store: Store, settings: MailSettings)` with:
    - `touch(tenant: str, address: str) -> bool` (True when it made the record);
    - `refresh(tenant: str, address: str) -> None`;
    - `exists(tenant: str, addresses: list[str]) -> list[bool]`;
    - `listing(tenant: str) -> list[str]`;
    - `set_live(tenant: str, address: str, until: datetime) -> datetime`: the expiry it keeps,
      the later of the stored one and `until`;
    - `live(tenant: str, addresses: list[str]) -> list[bool]`.
  - `Inboxes(records: InboxRecords, backends: BackendRegistry)`, as Decided 3, with constants
    `TOUCH_EVERY`, `TOUCHED_MAX` and `LIVE_FOR = 90`.
  - The builders `inbox_record_key`, `inbox_index_key`, `inbox_mail_key`, `live_key`, `box_name`
    and `landed_topic`.

**Seams:**
- `Inboxes`, on the `engine` fixture (memory, and Redis in CI), catches what a request makes and
  sees: create-if-absent, the throttle, the configured-name skip, liveness, the index and its
  pruning.
- `InboxRecords` gets no tests of its own: `Inboxes` reaches every method.

- [ ] **Step 1: Write the failing tests** in `tests/test_inboxes.py`:
  - `test_a_touch_makes_an_inbox_once`: two `touch`es of `default/docs` under `racy`, at once.
    `exists` is True, and `listing` is `["default/docs"]`.
  - `test_a_touch_writes_once_a_minute`: touch, delete the record through the store, touch again.
    `exists` is False; with `TOUCH_EVERY` patched to 0 it is True.
  - `test_a_configured_name_has_no_inbox`: an agent configured only in tenant `work`; a touch of
    its address in `default` makes nothing.
  - `test_a_forgotten_inbox_leaves_the_index`: two inboxes; delete one's record. `listing` gives
    the other alone, and the stored index no longer holds it.
  - `test_a_read_is_live_for_90_seconds`: after `read`, `live` is `[True]` and the `live:` key's
    TTL is at most 90.
  - `test_liveness_only_extends`: a `read` at a patched clock of now + 30 s, then a `read` at now
    (a replica whose clock is behind). The stored expiry is still now + 120.
  - `test_a_failing_touch_never_raises`: a store whose `update` raises; `touch` returns and logs
    one WARNING naming the type.
- [ ] **Step 2: Run** `pytest tests/test_inboxes.py -v`. All fail.
- [ ] **Step 3: Implement** the builders, `InboxRecord`, `InboxRecords` and `Inboxes`.
- [ ] **Step 4: Run** `pytest tests/test_inboxes.py tests/test_records.py -v`. All pass.
- [ ] **Step 5: Spec.**
  - STA-1 gains the rows `t:<tenant>:inbox:<namespace>/<name>`, `t:<tenant>:idx:inboxes`,
    `t:<tenant>:mail:<namespace>/<name>` and `t:<tenant>:live:<namespace>/<name>`. Each states
    its value, cap and expiry as Decided 2 does.
  - MAIL-15: a name a configured agent holds never has an inbox "in any tenant, whatever its
    `tenants`".
- [ ] **Step 6: Docs.**
  - `AGENTS.md`: a layout row for `hub/inboxes.py`.
  - "Records live in `hub/records.py`" names `InboxRecords`.
- [ ] **Step 7: Run the checks.** All pass.

### Task 3: The caller is its name

**Files:**
- Modify:
  - `kubed/hotline/caller.py:76-100, 251-305` (`Caller.named`);
  - `kubed/hotline/mcp/visibility.py` (`on_request`, MCP-41 in `on_call_tool`);
  - `kubed/hotline/a2a/rpc.py:220-235` and `kubed/hotline/a2a/routes.py` (the card routes), the
    touch;
  - `kubed/hotline/http/routes.py` (`GET /agents`), `kubed/hotline/http/inbox.py`, the touch;
  - `kubed/hotline/hub/hub.py` (`Hub.touch(tenant, agent)`, delegating to `Inboxes.touch`).
- Test:
  - `tests/test_visibility.py`, `tests/test_caller.py`, `tests/test_a2a_rpc.py`,
    `tests/test_routes.py`;
  - a new `tests/test_names_e2e.py`;
  - every MCP test client that sends gets a `Hotline-Agent` (`tests/fakes.py`, `tests/served.py`
    and the tests that build their own).
- Spec: `mcp-surface.md`, `mail.md`.

**Interfaces:**
- Consumes: `Inboxes.touch` (Task 2).
- Produces:
  - `Caller.named: bool`;
  - `visibility.NOT_JOINED`, MCP-41's text;
  - `Hub.touch(tenant: str, agent: str) -> None`, which never raises.

**Seams:**
- The in-process MCP client (`tools/call`, `resources/read`, `tools/list`) catches the refusal, that
  nothing is written, and that any named request makes the inbox.
- A2A's JSON-RPC route catches the touch there.
- `serving` (`tests/served.py`) catches the concurrent `runner` sends end to end.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_send_with_no_name_is_refused`, for `send_message` and for an agent tool (`agents`
    mode), with and without the tasks extension:
    - the result is a tool error with exactly `NOT_JOINED`;
    - the store holds no `task:` record (read the caller index of `default/anonymous`);
    - no Docket key was added.
  - `test_anonymous_named_is_no_name`: `Hotline-Agent: anonymous` is refused the same.
  - `test_no_name_still_reads_and_cancels`: an unnamed connection reads `a2a://agents/_index.md`
    and calls `cancel_task` on an unknown id. The answer is the not-found text, not
    `NOT_JOINED`.
  - `test_the_first_request_makes_the_inbox`: a `tools/list` with `Hotline-Agent: web/code-12` and
    nothing else. `Inboxes.exists` is True.
  - `test_an_a2a_request_with_a_name_makes_its_inbox`: a `GetTask` with `Hotline-Agent: ops/bot`.
    The inbox exists.
  - `test_an_http_request_with_a_name_makes_its_inbox`: `GET /agents` with `Hotline-Agent:
    ops/cron`. The inbox exists; without the header nothing is made.
  - `test_runner_sends_from_many_connections` (`test_names_e2e.py`, `serving`, the mock Responses
    backend):
    - three clients with `Hotline-Agent: runner` each send to `echo` at once;
    - each gets its own `task_id`;
    - each answer `send_message(to="echo", task_id=…)` completes its own task only.
  - `test_a_lapsed_sender_sends_again_at_once`: `runner` sends, its inbox record is deleted
    through the store (the throttle still fresh), and `runner` sends again. The send succeeds.
    With `Inboxes.touch` patched to raise, a send still succeeds.
- [ ] **Step 2: Run** them. They fail.
- [ ] **Step 3: Implement.**
  - `Caller.named` is read in `caller_of` and on a worker from the carried agent.
  - `on_request` touches for a named caller.
  - `on_call_tool` refuses an unnamed `send_message` or agent tool with `NOT_JOINED` before
    `_member_id_of`.
  - `rpc.py`, the card routes and the two HTTP routes touch after the tenant is read.
- [ ] **Step 4: Run** `pytest`. Give every sending test client a name until all pass.
- [ ] **Step 5: Spec.**
  - MCP-41 loses *(proposed)*, and its text block becomes `NOT_JOINED`'s.
  - MCP-37 loses *(proposed)* for its name: "The caller is its name, from `Hotline-Agent` (or
    `?agent=`); *(proposed)* with AUTH-3 its subject and client too." The names `anonymous` and
    `a2a` are no names.
  - MCP-1's `Hotline-Agent` default reads "none: no name (`anonymous`)".
  - MAIL-23's first sentences are not built until Task 5; leave them.
- [ ] **Step 6: Docs.**
  - `AGENTS.md`: "The caller is an address" gains `named`.
  - A new invariant: "A send on MCP needs a name (MCP-41), refused in `on_call_tool` before
    anything is written; any named request touches its inbox, which never fails it."
  - `CHANGELOG.md` → Changed: "An MCP connection needs a `Hotline-Agent` name to send; any request
    with a name makes that name's inbox."
- [ ] **Step 7: Run the checks.** All pass.

### Task 3b: A stdio connection's name is `HOTLINE_AGENT`

**Files:**
- Modify: `kubed/hotline/caller.py` (`_process_agent`, read where `_process_tenant` is: a call with
  no request); `kubed/hotline/mcp/visibility.py` (`on_request` touches the process's name over
  stdio).
- Test: `tests/test_tenants.py` beside the `HOTLINE_TENANT` test, or `tests/test_caller.py`;
  `tests/test_visibility.py` for the send.
- Spec: `mcp-surface.md` (MCP-37, MCP-1).
- Docs: the lines Task 3 added that say stdio can't send (`wiki/Installing.md:118`,
  `wiki/Home.md:18`, `README.md:142`, the plugin's `SKILL.md`, `wiki/Deployment.md` if it says
  so), `wiki/notes/Configuration.notes.md` beside `HOTLINE_TENANT` (then `generate_wiki.py`),
  `wiki/Tenants-and-Selections.md:16` if it helps, `CHANGELOG.md`, `AGENTS.md`.

**Interfaces:**
- Produces: `caller._process_agent() -> str`: the process's `HOTLINE_AGENT` read as `_agent`
  reads a header (a name or `<namespace>/<name>`, canonical), else `anonymous` when unset or blank.
  One that is set and no address is refused naming the variable, never quoting it. Never read
  where a request exists, as `_process_tenant` is not.

**Seams:**
- `caller_of()` with no request catches the variable's rule, as the `HOTLINE_TENANT` test does.
- The in-process MCP client with no HTTP (stdio's shape) catches that a send works with the
  variable, is `NOT_JOINED` without it, and that the request touches the name's inbox.

- [ ] **Step 1: Write the failing tests.**
  - `test_the_processs_name_is_the_caller_off_http`: unset or blank, `caller_of().agent` is
    `default/anonymous` and not `named`; `HOTLINE_AGENT=ops/cron` gives `ops/cron`; `cron` gives
    `default/cron`; a bad value (`Bad Name`, `a:b`) is refused naming `HOTLINE_AGENT`, never quoting
    it. A request never reads it (extend `test_a_request_never_reads_the_processs_tenant`).
  - `test_a_stdio_send_takes_the_processs_name`: an in-process client with no HTTP and
    `HOTLINE_AGENT=ops/cron` sends to a configured agent; the task's caller is `ops/cron`, and
    `Inboxes.exists` is True for it. Without the variable the same send is `NOT_JOINED`.
- [ ] **Step 2: Run** them. They fail.
- [ ] **Step 3: Implement** `_process_agent` and its reads; `on_request` touches it when the
  request is none.
- [ ] **Step 4: Run** `pytest`. All pass.
- [ ] **Step 5: Spec.** MCP-37: "Over stdio, which has no headers, the name is the process's
  `HOTLINE_AGENT`, as the tenant is `HOTLINE_TENANT` (TNT-1); unset, the connection has none."
  MCP-1's `Hotline-Agent` row names it for stdio.
- [ ] **Step 6: Docs.** Each stdio line says to set `HOTLINE_AGENT` to send. `CHANGELOG.md` →
  Added: "`HOTLINE_AGENT` names a stdio connection, so it can send." `AGENTS.md`: "The caller is
  an address" says off HTTP it is `HOTLINE_AGENT`.
- [ ] **Step 7: Run the checks.** All pass.

### Task 4: A member's notices go (MAIL-22)

**Files:**
- Delete: `kubed/hotline/hub/notices.py`, `tests/test_notices.py`, `tests/test_notice_e2e.py`
- Modify:
  - `kubed/hotline/domain/records.py` (`TaskRecord.notice`, `told`);
  - `kubed/hotline/hub/records.py` (the `Notices` import, `due`/`mark` in `update`, `returned`);
  - `kubed/hotline/hub/hub.py` (`accept`'s and `send`'s `bound` and `member_key`, the `notice`
    resolution, `returned`, `UNNOTED`, `CANCELLED_BY_CALLER`'s import, which moves into `hub.py`);
  - `kubed/hotline/mcp/tools.py:160-210` (`_Returned`, the shielded `returned`);
  - `kubed/hotline/a2a/service.py`, `kubed/hotline/components.py` (`Notices`);
  - the tests that assert `notice` or `told` (`test_records.py`, `test_mail.py`,
    `test_hub_cancel.py`).
- Spec: `mail.md`, `domain.md`, `mcp-surface.md`.

**Seams:** none new: it removes behaviour.
- `test_hub_accept.py`, `test_hub_cancel.py` and `test_mail_e2e.py` hold the sends and the
  answers.
- The done-when is `grep -rn "notice\|told\|Notices" kubed/` printing nothing about MAIL-22.

- [ ] **Step 1: Remove** the code and tests above. `TaskRecord` stays `extra="forbid"`. The epic's
  upgrade drops the old Redis keys (its plan's line 66), so no record that holds `notice` is read
  again; the same holds for Task 5's `NotificationSeries`.
- [ ] **Step 2: Run** `pytest`. All pass.
- [ ] **Step 3: Spec.**
  - Delete MAIL-22, and DOM-8's `notice` and `told` rows.
  - Move its citations (Decided 12): MAIL-3 loses "a proven member asker gets the answer in its box
    as MAIL-22's notice"; MCP-32 (`mcp-surface.md:386`) loses its notice's `state` and
    `pending_inputs`; `members.md:54` and `members.md:62` drop theirs.
- [ ] **Step 4: Docs.**
  - `AGENTS.md`: delete "A member's task is told each settled state once".
  - `CHANGELOG.md` → Removed: "A member's notices: a finished task no longer reaches its
    sender's inbox as mail."
- [ ] **Step 5: Run the checks.** All pass.

### Task 5: Mail to an inbox

**Files:**
- Modify:
  - `kubed/hotline/hub/directory.py` (Decided 6: `inbox_card`, `_chosen`, `cards`, `card`,
    `require`, `members=` becomes `inboxes=`; `member_card`, `open_card` and the `Members`
    parameter go);
  - `kubed/hotline/hub/hub.py:470-560` (`kind == "inbox"`, the box, `send`'s `early`);
  - `kubed/hotline/hub/mail.py` (`box_for`, `waiting` and `_wire`'s notice fields go; `post` calls
    `Inboxes.landed`);
  - `kubed/hotline/hub/records.py` (the inbox's open mail list in `create` and `update`);
  - `kubed/hotline/hub/notifications.py` (`landed` and `repeat` read `InboxRecords.live`,
    Decided 9);
  - `kubed/hotline/hub/records.py` and `kubed/hotline/hub/work.py:38-56` (`series_key`,
    `repeat_key`, `join_series`, `waiting`, `advance` and `notify`, by inbox);
  - `kubed/hotline/domain/notifications.py` (`NotificationSeries.member_key` goes);
  - `kubed/hotline/a2a/service.py:220-300`, `kubed/hotline/a2a/mapping.py:30-60` (`MAIL_EXTENSION`
    goes);
  - `kubed/hotline/http/routes.py:73` ("members included" becomes "inboxes included").
- Test:
  - `tests/test_directory.py`, `tests/test_hub_accept.py`, `tests/test_a2a_cards.py`,
    `tests/test_a2a_send.py`, `tests/test_mail_e2e.py` and `tests/test_series.py`: member mail
    becomes inbox mail;
  - delete `tests/test_members_directory.py`, `tests/test_members_card.py` and
    `tests/test_member_send.py`.
- Regenerate: `generated/`, `Endpoints`.
- Spec: `mail.md`, `a2a.md`, `domain.md`, `mcp-surface.md`, `tenants.md`, `state.md`.

**Interfaces:**
- Consumes: `Inboxes` (Task 2), `NotifierRegistry.covers`.
- Produces:
  - `Directory(backends: BackendRegistry, inboxes: Inboxes, notifiers: NotifierRegistry)`;
  - `Directory.cards(..., inboxes: bool = True)`;
  - `Hub.send(..., early: bool = False)`;
  - `TaskRecords.inbox_mail(tenant: str, inbox: str) -> list[TaskRecord]`, the inbox's
    `submitted` and `working` mail tasks, oldest first.

**Seams:**
- `Directory` catches which inboxes a glob, an exact item and a bare lookup reach, and their
  status.
- `Hub.accept` (the `hub` fixture with `docketed`) catches the task, its box, the post's TTLs and
  the open mail list.
- A2A's routes (`a2a_client`) catch the card and A2A-18.
- MCP `send_message` catches the unknown name.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_glob_selects_the_tenants_inboxes`: inboxes `web/a` and `web/b` touched; `web/*`
    selects both, kind `inbox`, status `offline`; after `Inboxes.read(…, "web/a")`, `web/a` is
    `online`.
  - `test_an_exact_item_reaches_a_covered_name`: a notifier covers `jobs/*`, and nobody used
    `jobs/x`. `jobs/x` is a card of kind `inbox`, while `jobs/*` selects nothing.
  - `test_mail_to_an_inbox_waits_in_its_box`:
    - `docs` touched; alice sends to `docs`;
    - the task is `submitted` with `box == "default/docs"`;
    - the fake `Inbox` got `box_name("default", "default/docs")`, `ttl=604800, max_age=3600`;
    - `TaskRecords.inbox_mail` lists it.
  - `test_mail_to_an_unknown_name_is_an_unknown_agent`: a send to `nobody` is `UnknownAgent`;
    nothing is written.
  - `test_an_ended_mail_task_leaves_its_inbox_list`: the answer completes it, and `inbox_mail` is
    empty.
  - `test_an_inbox_card_is_served_on_a2a`: the card of a touched inbox that is not live is `200`,
    with no `capabilities.extensions`.
  - `test_a2a_to_an_inbox_not_live_returns_submitted`: a blocking `SendMessage` with
    `hub.max_wait` 30 returns within a second, `TASK_STATE_SUBMITTED`.
  - `test_a2a_to_a_live_inbox_waits`: after an `Inboxes.read`, the send waits and returns
    `COMPLETED` once the inbox answers (`send_message(task_id=…)` from `docs`).
  - In `test_series.py`, `test_a_series_is_keyed_by_its_inbox`: mail to a covered `jobs/x` starts
    the series at `series_key("default", "jobs/x")`, and its repeat 0 is queued under
    `repeat_key` with the inbox.
- [ ] **Step 2: Run** them. They fail.
- [ ] **Step 3: Implement** Decided 6 and 7.
- [ ] **Step 4: Run** `pytest`. Member mail tests either move onto inboxes or go with the deleted
  files. All pass.
- [ ] **Step 5: Spec.**
  - Built (*(proposed)* off):
    - MAIL-23, but for its MAIL-26 and AUTH-3 citations, which stay. Its "from every door: MCP, A2A
      and HTTP" becomes "from both doors that send, MCP and A2A" (HTTP-5 is not planned). It gains
      MAIL-3's facts (Decided 11).
    - MAIL-27 and MAIL-14.
    - A2A-18 with its second paragraph: "An inbox's card serves the A2A routes as any agent's
      does", citing MAIL-23 for MAIL-25, and stating the card of Decided 6.
    - DOM-1's `inbox` kind and status; the member wording of those two cells goes.
    - MCP-23's inbox paragraph up to "covers (MAIL-41)", and TNT-4's "So are inboxes".
  - Delete MAIL-3, MAIL-4, MAIL-6, A2A-19, MAIL-41's Mismatch, MAIL-36's Mismatch and MAIL-27's
    (Task 1's, "the code's inbox is a member's box"): the box is the address, the inbox record
    is what `mail.inbox_ttl` forgets, and Notifications reads liveness. `inbox_ttl`'s config doc
    (Task 1: "kept after its latest message") then reads as MAIL-27 does: kept until nobody reads
    it or sends to it for that long. Move their citations (Decided 12):
    - MAIL-3's to MAIL-23 (MCP-17 at `mcp-surface.md:537`, STA-13 at `state.md:206`, TNT-14 at
      `tenants.md:87`, `members.md:54`);
    - MAIL-6's (`state.md:36, 53, 61`, `members.md:37`) are dropped with their member wording.
  - MCP-23's Mismatch keeps only "the code refuses an alias or an exact item naming `join` or
    `leave`". Its first paragraph's member sentences ("reaches the members as well" to "while it's
    offline") become the inboxes'. In MCP-23 (`:310`), "a member joining never renames it" becomes
    "an inbox appearing never renames it".
  - MCP-25 (`:341`), "a selected member as much as a configured agent", becomes "a selected inbox
    …". MCP-26 (`:353`): "a member's `mail` skill" becomes "an inbox's".
  - MCP-7: "`""` for a member with none" becomes "`""` for an inbox".
  - `a2a.md`'s heading "Push notifications and members" becomes "Push notifications and inboxes",
    and the A2A row of `Specification.md:44` drops the Mail extension.
  - STA-1:
    - the box row is `t:<tenant>:<namespace>/<name>`, the inbox's `Inbox` box, living
      `mail.inbox_ttl` after its latest message, each message at most `mail.answer_timeout` old.
      The old box row goes;
    - the `notify:` rows are keyed by `<namespace>/<name>`, and the series' fields lose
      `member_key`;
    - delete its Mismatch ("the code keys a series by the member key").
- [ ] **Step 6: Docs.**
  - `AGENTS.md`: "A send to a member is mail" becomes "A send to an inbox is mail", with the box by
    address.
  - "`A2A.default_agent` counts configured agents only" reads `inboxes=False`.
  - `CHANGELOG.md`:
    - Changed: "Mail goes to a name's inbox; an A2A send to an inbox nobody reads returns at once,
      `submitted`."
    - Removed: "The Mail extension on member cards."
- [ ] **Step 7: Run the checks.** All pass.

### Task 6: Reading an inbox by name

**Files:**
- Modify:
  - `kubed/hotline/mcp/library.py:218-493` (the folder, `{message_id}` and `next` by name;
    `inbox_key`, `parsed`, `cursor`, `wired`, `_next`, `_granted` and `GRANT` go);
  - `kubed/hotline/hub/mail.py` (`next`, `message`, `listing`, `waiting`, `arrival`; `take`, `ack`,
    `_active`, `prove`, `redeem`, `peek`, `unread`, `MESSAGE_ID`, `MAX_COUNT` and the `BAD_*`
    texts go);
  - `kubed/hotline/hub/hub.py` (`unread`);
  - `kubed/hotline/mcp/hints.py` (the inbox link goes);
  - `kubed/hotline/mcp/instructions.py` (`MEMBER_MAIL` goes);
  - the grant and masking code: `mask_grants`, `GRANT_LOGGERS`, `Members.grant` and `redeem`,
    `MemberRecords.put_grant` and `take_grant`, and `grant_key`;
  - `kubed/hotline/mcp/membership.py` (join's view drops its read address);
  - `kubed/hotline/hub/notifications.py` (`_release_next`, and with it the `Inbox` parameter);
  - `kubed/hotline/views.py` (`MessageView`);
  - `kubed/hotline/domain/members.py` (`MailMessage` goes);
  - `kubed/hotline/plugin/skills/hotline/SKILL.md` (its `_next` line).
- Test:
  - rewrite `tests/test_inbox.py` and `tests/test_library.py`'s inbox tests onto names;
  - in `tests/test_mail.py`, delete the take, ack, `_next` and grant tests, the two hook tests
    with them;
  - in `tests/test_hints.py`, delete the inbox-link tests;
  - `tests/test_join_e2e.py`: drop its read-address tests;
  - `tests/test_visibility.py:669`: the instructions' length test loses `write(member=True)` and
    measures the longest instructions left.
- Regenerate: `Resources`, `Tools`.
- Spec: `mcp-surface.md`, `mail.md`, `state.md`, `members.md`.

**Interfaces:**
- Consumes: `TaskRecords.inbox_mail` (Task 5), `Inboxes.read` (Task 2), `landed_topic`.
- Produces:
  - `Mail.listing(tenant, inbox) -> list[TaskRecord]` (at most 100);
  - `Mail.message(tenant, inbox, task_id) -> MessageView | None`;
  - `Mail.next(tenant, inbox) -> tuple[MessageView | None, int]`;
  - `Mail.waiting(tenant, inbox) -> int`;
  - `Mail.arrival(tenant, inbox) -> Awaitable[None] | None`;
  - `READER = "next"`.

**Seams:**
- The library, through the in-process MCP client (`resources/read`), catches what each address
  answers, to whom, and what it takes.
- `Mail.next`, on `engine` with `racy`, catches two readers racing.

- [ ] **Step 1: Write the failing tests.**
  - `test_the_inbox_lists_waiting_and_taken_mail`: two sends to `docs`; `next` takes one.
    - `a2a://inbox/_index.json` as `docs` lists both, oldest first, with states `working` and
      `submitted`.
    - No row holds the text.
  - `test_a_taken_message_stays_readable_until_its_task_ends`: after `next`,
    `a2a://inbox/<task_id>` gives `{id: <task_id>, from: "alice", task_id, context_id, text}`. Once
    `docs` answers, it is the plain miss.
  - `test_two_readers_never_get_one_message` (`racy`, and Redis in CI): one message, two
    `Mail.next` at once. One gives it, the other `(None, 0)`; the task is `working` once.
  - `test_next_skips_a_cancelled_message`: two sends, the first cancelled by its sender. `next`
    gives the second, and the box is empty after.
  - `test_next_waits_for_mail`: `a2a://inbox/next?wait=5` as `docs`, and a send to `docs` 0.2 s
    later. The read answers that message, and `live` was `[True]` while it waited.
  - `test_a_short_wait_holds_the_name_for_its_own_wait`: with `hub.max_wait` 300, a
    `a2a://inbox/next?wait=` read as `docs` that times out. Its `live:` expiry is about the read's
    start + its wait + 90 s, well under start + 390 (the epic's `?wait=5` case: about 95 s). Keep
    the real wait at 0.2 s or under, or move a fake clock.
  - `test_two_waiting_readers_get_the_message_once`: the same with two readers; one gives the
    message, and the other `message: null` at its timeout.
  - `test_an_unnamed_or_other_reader_misses`: no `Hotline-Agent`, and `Hotline-Agent: bob`, each
    read `a2a://inbox/<docs' task_id>`: `Resource not found`.
  - `test_an_inbox_read_makes_the_name_live`: a read of `a2a://inbox` as `docs`; `live` is
    `[True]`.
  - `test_an_entry_with_no_task_is_skipped`: a raw entry put in the box; `next` acks it and answers
    `message: null`.
- [ ] **Step 2: Run** them. They fail.
- [ ] **Step 3: Implement** Decided 8, and remove what Files lists.
- [ ] **Step 4: Run** `pytest`. All pass.
- [ ] **Step 5: Spec.**
  - Built: MAIL-28, MAIL-29, and MCP-39, whose "or another subject's read of a covered name
    (MAIL-26)" stays *(proposed)*. MCP-39 says a message's id is its task's id.
  - MCP-19:
    - delete the `_next` and `nxt_<grant>` rows;
    - the `next` row and the folder row's caller's inbox are built;
    - the `{message_id}` row reads "one message, by its task's id";
    - the miss paragraph's member wording goes, and "the inbox's says `_next` in this folder"
      becomes "`next` in this folder".
  - Delete MCP-32, MCP-34 and MCP-36, MCP-33's inbox-link sentences, MCP-20's member sentences
    (the *(to go)* note's), MCP-21's `_next` clause, and the use case's *(to go)* `_next` line.
    Move their citations (Decided 12): an inbox read cites MCP-39.
  - MCP-20's figures: "The longest instructions, a member's in the `directory` mode with a tasks
    client, are 675 characters plain and 739 …" names the longest left, the `directory` mode
    with a tasks client, with the lengths the length test measures.
  - MCP-29 (`mcp-surface.md:374`) loses "a member key of another tenant is not found (MCP-34)".
    Its *(proposed)* AUTH-5 sentence stays.
  - STA-1: delete the `grant:` row.
  - `members.md`: drop every citation of MCP-32, MCP-34 and MCP-36, and MBR-24's read address.
- [ ] **Step 6: Docs.**
  - `AGENTS.md`:
    - delete "A read address is spent by its read" and "`mask_grants` writes `nxt_***`";
    - "The inbox is read only through `Mail`" is rewritten for names: the caller's own name, the
      CAS take, `READER`, `RETAKE_IDLE`;
    - "A hint never fails the send" loses the inbox count.
  - `CHANGELOG.md`:
    - Added: "`a2a://inbox/next` takes the next message, and waits for one with `?wait=`; the inbox
      lists taken messages until they are answered."
    - Removed: "`a2a://inbox/_next` and one-use read addresses."
- [ ] **Step 7: Run the checks.** All pass.

### Task 7: Liveness drives the notifications

**Files:**
- Modify:
  - `kubed/hotline/hub/notifications.py` (Decided 9's Task 7 part; `MemberRecords` leaves its
    parameters);
  - `kubed/hotline/hub/inboxes.py` (`read` calls `Notifications.seen` with the expiry
    `set_live` kept);
  - `kubed/hotline/hub/work.py:38-44` (`lapse` takes `inbox`);
  - `kubed/hotline/hub/members.py` (its `present` and `absent` calls go).
- Test: `tests/test_notifications.py` and `tests/test_series.py` (presence becomes liveness;
  `a_hooks_take` and the `_next` release tests go).
- Spec: `mail.md`, `state.md`.

**Interfaces:**
- Consumes: `InboxRecords.live` (Task 2), `Inboxes.read` (Task 2).
- Produces:
  - `Notifications(inboxes: InboxRecords, timers: NotificationTimers, tasks: TaskRecords,
    notifiers: NotifierRegistry)`;
  - `Notifications.seen(tenant: str, inbox: str, until: datetime) -> None`;
  - `Notifications.lapsed(tenant: str, inbox: str) -> None`.

**Seams:**
- `Notifications`, with a recording notifier (`NOTIFIERS.add`) and the fake Docket, catches when a
  series sends, pauses and resumes.
- `serving` catches the same end to end.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_live_inbox_pauses_its_series`: a covered `jobs/x` read (live), then mail lands. No
    repeat is queued.
  - `test_the_lapse_resumes_the_series`: then `live:` is deleted and `lapsed` runs. Repeat 0 is
    queued at now, with the series' id.
  - `test_a_read_moves_the_lapse`: two reads 10 s apart (patched clock). The `lapse:` timer is
    replaced to the later `live:` expiry + `LAPSE_MARGIN`.
  - `test_a_send_never_makes_a_name_live`: `jobs/x` sends to another agent; `live` is `[False]`
    and its series repeats.
  - `test_liveness_pauses_and_resumes_end_to_end` (`serving`, a webhook to the mock app): mail to
    `jobs/x`, one notification. A read of `a2a://inbox` as `jobs/x` (not taking), then no repeat
    while live; with `LIVE_FOR` patched to 1 s, the next repeat follows the lapse.
- [ ] **Step 2: Run** them. They fail.
- [ ] **Step 3: Implement** Decided 9.
- [ ] **Step 4: Run** `pytest`. All pass.
- [ ] **Step 5: Spec.**
  - Built: MAIL-30. "a listen stream is open on it (MCP-43)" stays *(proposed)*; its last
    sentence is true through the card's status.
  - MAIL-30 already says what Decided 2 settles (written with the epic's change before Task 1):
    a read that may wait holds the name live for its own wait, clamped to `hub.max_wait`, plus
    90 s, and liveness only ever extends. Check it still matches the code.
  - Delete MAIL-7 and MAIL-21, and move their citations (Decided 12).
  - STA-1:
    - the `lapse:` row is the inbox's: "a liveness's lapse (MAIL-30)", replaced by every inbox
      read;
    - take *(proposed)* off the sentence on inboxes, liveness and series records. `<caller>`
      becoming AUTH-3's stays *(proposed)*.
- [ ] **Step 6: Docs.**
  - `AGENTS.md`:
    - `hub/notifications.py`'s layout row (`lapse:` by inbox, no release);
    - "`Notifications` never fails what caused it" lists `seen`, `lapsed`, `landed` and `repeat`;
    - "A series repeats only through `Notifications.repeat`" reads "the inbox is live".
  - `CHANGELOG.md` → Changed: "A notifier pauses while an inbox is read, not while a member is
    present."
- [ ] **Step 7: Run the checks.** All pass.

### Task 8: Members go

**Files:**
- Delete:
  - `kubed/hotline/hub/members.py`, `kubed/hotline/hub/member_records.py`,
    `kubed/hotline/mcp/membership.py`, `kubed/hotline/domain/members.py` (`SLUG` moves to
    `domain/tenant.py`, its one importer);
  - `tests/member_setup.py`, `tests/test_members.py`, `tests/test_members_records.py`,
    `tests/test_members_config.py`, `tests/test_join_e2e.py`, `tests/test_member_e2e.py`.
- Modify:
  - `kubed/hotline/caller.py` (`MEMBER_KEY`, `MEMBER_TOKEN`, `CARRIED_MEMBER`, `CARRIED_KEY`,
    `BOUND_MEMBER`, `BOUND_KEY`, `bound_member`, `bound_key`, `member_of`, `Caller.bound`,
    `member_key`);
  - `kubed/hotline/mcp/visibility.py` (`_bind_member`, `_identify`, `_member_id_of`,
    `NO_MEMBER_ID`, the `members` parameter, `membership.TOOLS` in `REGISTERED`);
  - `kubed/hotline/mcp/instructions.py`;
  - `kubed/hotline/hub/mail.py` (`key_of`, the `Members` parameter);
  - `kubed/hotline/hub/__init__.py`, `kubed/hotline/domain/__init__.py`;
  - `kubed/hotline/domain/selection.py:19, 140` (`MEMBER_TOOLS`, `TOOL_NAME`);
  - `kubed/hotline/backends/base.py:55` (the `join`/`leave` agent check);
  - `kubed/hotline/config.py` (`MembersSettings` goes);
  - `kubed/hotline/components.py` (`MembersComponent`, `membership.register`);
  - `kubed/hotline/main.py`, `examples/config.yaml`;
  - the tests that import any of these;
  - `tests/test_selection.py` (fold the two label tests into their parameter lists).
- Regenerate: `generated/`, `Configuration`, `Tools`.
- Spec: every file; `members.md` is deleted.

**Interfaces:**
- Produces: no new name. A leftover `members` section fails the load through kubed-mcp's composed
  config, which forbids unknown keys (Decided 11).

**Seams:**
- The config load catches the leftover section.
- `tools/list` with no request (the wiki generator) catches the two tools.
- Otherwise none: it removes behaviour.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_members_section_fails_the_load`: `{members: {ttl: 300}}` fails, and the message names
    `members`.
  - `test_two_tools_are_registered`: `tools/list` with no request lists exactly `send_message` and
    `cancel_task`.
  - `test_join_and_leave_are_names`: a configured agent named `join` loads, and a selection
    `join` is a good exact item.
- [ ] **Step 2: Run** them. They fail.
- [ ] **Step 3: Remove** the code and tests above.
- [ ] **Step 4: Run** `pytest`, then `grep -rniE "member|join_ttl|presence|bound_key|member_id"
  kubed/ tests/ examples/ generated/`. Only words about something else remain ("remember",
  "members" of a list). All pass.
- [ ] **Step 5: Spec.**
  - Delete `members.md`, its `Specification.md` row and the intro's member sentences, MCP-2,
    MCP-3, MCP-4's Mismatch, MCP-6's `join` and `leave` rows, CFG-13, CFG-9's Mismatch, TNT-7,
    STA-1's `member:`, `presence:`, `name:`, `mid:` and `idx:members` rows, and its *(to go)*
    box paragraph.
  - Built:
    - MCP-38, and TNT-12's configured-only `accepts`;
    - CFG-4's "`members` goes": a config that still has the section fails the load, as kubed-mcp
      refuses any unknown section;
    - MCP-37's last sentence, as "No member header and no `member_id`: nothing proves a caller.
      *(proposed)* AUTH-1 will.", since AUTH-1 is #160's. MCP-37 also gains MCP-2's facts
      (Decided 11), and their citations move to it.
  - MCP-1 loses its member headers row. MCP-23 loses its `join`/`leave` sentences and Mismatch,
    and CFG-18 and MCP-23 say "nothing carries labels".
  - MAIL-1 loses the member's namespace, its Mismatch and "or a member's repository". MAIL-15
    loses its Mismatch.
  - MAIL-11's "`members.bus_ingress: false` turns this door off" becomes "a `bus_ingress` switch
    would have turned this door off".
  - TNT-4 and TNT-14, DOM-1's `namespace` and `name`, `a2a.md`'s intro, `state.md`'s intro and
    `package.md:32` lose their member wording. TNT-14 drops MBR-5.
  - The use cases: `mail.md`'s second becomes an inbox's (a chat that reads `a2a://inbox` and
    answers by `task_id`), and `mcp-surface.md:23`'s "the Antigravity session joined under that
    name" becomes "the Antigravity session's name".
  - Run model-docs' check until no MBR citation is left. Then `grep -rniE "member|\bjoin(ed|s)?\b"
    wiki/superpowers/specs` names nothing of members or joining.
- [ ] **Step 6: Docs.**
  - `AGENTS.md`: delete the layout rows of `hub/members.py`, `member_records.py` and
    `mcp/membership.py`, and every member invariant:
    - "A registration marks its name claim", "Member records live", "A member's token",
      "Every member compare-and-set", "`Members` refuses a key";
    - "A member's address is the caller", "`_identify` keeps a member", "A member is proven per
      request", "`Members.renew`", "`join` and `leave` are no agent's name", "A presence a join …",
      "A presence carries the token hash", "Direct-store mode";
    - the member parts of "The caller is an address", "An accept list" and "Tenant is a required
      first parameter";
    - `members` in `config.py`'s layout row (`AGENTS.md:22`), and MAIL-3, MAIL-5 and MBR-5 in
      "There is no reply; an answer is a send", which cites MAIL-23, MAIL-27 and MAIL-33.
  - `CHANGELOG.md` → Removed: "`join`, `leave`, `member_id` and the `members` config section; a
    config that still has `members` fails to load."
- [ ] **Step 7: Run the checks.** All pass.

### Task 9: The docs

**Files:**
- Rename: `wiki/Members-and-Mail.md` → `wiki/Inboxes-and-Mail.md`. Fix its links in `_Sidebar.md`,
  `Home.md`, the other pages and `README.md`. The heading "When nobody is running" stays, since
  `wiki/Configuration.md:132` (generated from `wiki/notes/Configuration.notes.md:27`) links its
  anchor; that note links the new page.
- Modify:
  - `wiki/Architecture.md`, `wiki/Getting-Started.md`, `wiki/Clients.md`,
    `wiki/Tenants-and-Selections.md`, `wiki/notes/*.notes.md`, and through `generate_wiki.py`
    the pages generated from those notes;
  - `README.md:7` ("coding sessions and CI jobs join the same directory") and `README.md:202`;
  - `wiki/superpowers/specs/mail.md` (its intro and its `.mcp.json` use case);
  - `AGENTS.md`, `CHANGELOG.md`.

**Seams:** none: docs. `tests/test_wiki.py` holds the generated pages.

- [ ] **Step 1: The inbox page.** `Inboxes-and-Mail.md` says, for a user:
  - a name in the server entry's `Hotline-Agent` header, or the plugin's `agent` option, is an
    inbox;
  - mail waits there; `a2a://inbox`, `a2a://inbox/next?wait=` and the answer by `task_id`;
  - liveness and the notifiers, linking MAIL-36 and MAIL-37.

  Nothing on the page about joining remains.
- [ ] **Step 2: `mail.md`.**
  - The `.mcp.json` use case reads "the server entry's `Hotline-Agent` header, or the plugin's
    `agent` option, gives Hotline the name `docs`".
  - The intro drops "boxes that keep mail for an absent member". (Task 1 rewrote the reading
    guide.)
- [ ] **Step 3: `AGENTS.md`.** Check every line against the code. Add the invariants:
  - "An inbox is touched by every named request and refreshed only by inbox reads and landing
    mail; a touch never fails its request."
  - "`next` takes as `READER` and moves the task by compare-and-set before it acks."
  - "Liveness is `live:`, set only by inbox reads."
- [ ] **Step 4: `CHANGELOG.md`.** One line each, user-facing, under `[Unreleased]`; merge the
  lines of Tasks 1 to 8 that say one thing twice.
- [ ] **Step 5: Done-when.**
  - `grep -rniE "join|member" wiki/*.md wiki/notes README.md AGENTS.md` names nothing of joining
    or members.
  - `grep -rn "MBR-" wiki docs/superpowers/plans/2026-12-26-a-name-is-its-inbox.md` prints only
    this plan's history.
- [ ] **Step 6: Run the checks.** All pass.
