# Notifiers in place of wakes: Implementation Plan (#149)

> **History.** Planned on 2026-12-26 on the branch `issue-149`, against `issue-142` with #148
> merged, from #149's spec, which the epic's agent (#142) approved for Dr K. The spec is the epic's
> notifier rows, settled here: their details are written into the wiki's `superpowers/specs/` as
> *(proposed)*, on top of #148's wiki commits, and the submodule pointer moves with this branch. The
> spec carries no history. This plan holds the order and the decisions. Line numbers were checked
> against the branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** mail that waits for a covered name nobody is present under is announced again and again
until it is taken, refused or timed out; anyone the gateway admits can refuse a message; and the
wake, its claims, attempts, `stuck` and redrives are gone.

**Architecture:** a notifier is an entry point, as a backend is, chosen per `notifiers` entry by
`kind`; `webhook` ships. A box's notification series is one record in `hub/records.py`, holding the
box's mail tasks still `submitted`. Each repeat is a keyed one-shot Docket timer that moves the
series on by compare-and-set, so a stale or doubled timer sends nothing. `Notifications`
(`hub/notifications.py`) replaces `Wakes`: it starts a series where mail lands, pauses while the
member is present, resumes where a presence ends, and keeps the `lapse:` timer and MCP-32's release.

**Tech Stack:** Python 3.11+, pydantic, kubed-mcp 0.16 (`Store`, `Inbox`, `Group`,
`Implementations`, Docket), httpx2, pytest.

**Spec:** in the wiki's `superpowers/specs/`: MAIL-35 to MAIL-39, MAIL-41, HTTP-6, CFG-19 without
`listener`, PKG-12, DOM-4's `rejected`, STA-1's `notify:` rows, MAIL-9, MAIL-16's refuse and cancel,
MAIL-19, MAIL-20; the wake goes from MAIL-4, MAIL-7, MAIL-8, MAIL-10, MAIL-17, MAIL-18, MAIL-21,
MAIL-22, CFG-3, CFG-13, STA-1, HTTP-2, MCP-7, MCP-32, A2A-19, TNT-4 and MBR-3. The epic's plan is
`2026-12-25-one-inbox-per-name.md`, row 3.

---

## Design

### Decided

1. **On today's members.** A name is live while its member has a live presence (MAIL-7), and a
   series is the box's, keyed by its `member_key`. #150 rekeys it by inbox, so every series key and
   read goes through `records.py`'s builders, `series_key` and `repeat_key`. The rows that say
   "live", "inbox" or "signed in" get a Mismatch when built: MAIL-35 and HTTP-6 (Task 2), CFG-19
   (Task 4), STA-1's `notify:` rows (Task 5), MAIL-36 and MAIL-37 (Task 6), and MAIL-41 (Task 7).
2. **The series** (STA-1's `notify:` row) is `NotificationSeries {tenant, member_key, address,
   notification_id, repeat, waiting}` in `domain/notifications.py`. `address` is the box's address
   as the series started. `repeat` is the number the next repeat goes out as, and `waiting` is
   task ids, oldest first. A join reads the listed tasks first and drops those no longer
   `submitted`, as `_add_open` does. With none left it starts a new series (`ntf_` + `new_id`,
   repeat 0) and says so. The leave is in `TaskRecords.update`, on the write that moves a mail task
   out of `submitted`, beside #148's `_drop_open`. An emptied list deletes the record. A failed join
   or leave is logged by type and never raised. A task whose message aged out of its box
   (`message_ttl` under `answer_timeout`) still waits until `expire:` fails it: the series counts
   tasks, as MAIL-36's "timed out" does.
3. **Repeats.** `PAUSES = (30, 60, 120, 240, 300)`: after repeat `n` comes `PAUSES[min(n, 4)]`.
   The timer for repeat `n` follows these steps:
   1. It reads the series. It stops when there is none, or when the series has another id or a
      `repeat` above `n` (that repeat went out already).
   2. It stops when no listed task is still `submitted`, or when the member is present.
   3. It arms `n + 1` with `docket.add`, then advances the series' `repeat` to `n + 1` by
      compare-and-set while it is at most `n`, and stops if it loses.
   4. It calls each covering entry once.

   Arming comes before the write. After a crash between the two, the series still says `n`, and
   timer `n + 1` passes step 1 and sends: one repeat is lost, never the chain. A timer redelivered
   after its write finds `repeat` above `n` and sends nothing.
4. **Starting and resuming.** `Hub._post` calls `Notifications.landed(record)` where it calls
   `Wakes.landed` now (`hub/hub.py:588`). A series that starts while the member is absent queues
   repeat 0 at once, as a timer `when=now`. One that starts while the member is present queues
   nothing; its record still holds the id, and its first notification, repeat 0, goes out when the
   presence ends (MAIL-36). A presence that starts arms nothing. One that ends, by `Members.leave`
   or the `lapse:` timer, `replace`s the timer of the series' current `repeat` to now when tasks
   wait. `replace` schedules a key whether or not it ran before, as the `lapse:` timer relies on.
   Only a name a notifier covers gets a series.
5. **A notice starts no series.** MAIL-22's notice waits on no answer, so `Notices.post` stops
   waking (`hub/notices.py:138`) and starts nothing. MAIL-22 goes with members in #150 either way.
6. **Notifiers.** These live in `kubed/hotline/notifiers/` (`base.py`, `discovery.py`,
   `webhook.py`, `registry.py`).
   - `Notifier` is an ABC with `kind` and `config: type[NotifierConfig]`, and
     `async notify(entry, notification) -> None`. A failure raises.
   - `NotifierConfig` holds `kind` and `addresses`. `addresses` is MCP-23's grammar, parsed as
     `accepts` is, with `source="addresses"`. An alias or a `label:` item is a `ValueError`.
   - `NOTIFIERS = Group("notifiers.hotline.kubed.io", base=Notifier, name_attr="kind",
     required=True, distribution="kubed-hotline")`.
   - `WebhookNotifier` takes the shared `httpx2.AsyncClient` and POSTs under
     `anyio.fail_after(timeout)` with `auth_headers`, never following a redirect. A non-`2xx` raises
     `NotifyFailed("answered <status>")`, whose text holds no URL.
   - `NotifierRegistry(entries, build)` gives `covering(namespace, name) -> list[tuple[int,
     NotifierConfig]]` and `covers(...)`, and `send(index, notification)`. It only matches
     `addresses`. A configured agent's name, or `join` or `leave`, never gets a box, because
     `Members._reserved` refuses it before coverage is asked (Task 7), and a send to a configured
     agent goes to its backend.
   - `BackendsComponent.register` adds the group and the registry, because it owns the root section.
7. **The `notifiers` config** is a root field, as `backends` is: `HOTLINE_NOTIFIERS`,
   `--notifiers`, typed `NOTIFIERS.union("config", discriminator="kind")`. The root validator fails
   the load on an exact item that names a configured agent, naming the entry by its position.
   The check holds for an agent whether or not it is enabled, and whatever its `tenants`.
   `members.namespaces` goes whole in Task 7. A config that still has it fails as any unknown key
   does (`extra=forbid`, CFG-1), so no spec text names the removed key.
8. **Refusing.** `RefuseRequest {task_id, reason: 1..1000 chars}` is in `domain/commands.py`, and
   `Hub.refuse(tenant, request) -> TaskRecord` does the work:
   1. It refuses a key-unsafe id, a missing task or one with no `box` as `TaskNotFound`, and an
      ended one as `TaskTerminal`.
   2. `Mail.withdraw(record)` acks every entry of the box whose body names the task. It peeks up to
      `BOX_MAX`, and `Inbox.ack` removes an entry whether it was taken or not.
   3. It writes `rejected` by compare-and-set, with `status_message` set to the reason and
      `pending_inputs: []`. A task that ended in between is `TaskTerminal`.
   4. It disarms `expire:`.

   Removing the message before the write means no take after the refusal gets it. There is no skip
   rule for a take: `Inbox` can remove the message. A crash between the removal and the write
   leaves a `submitted` task with no message. Its series repeats until `expire:` fails it, which is
   accepted: the caller sees a `503` and refuses again. The open list, the series and MAIL-22's notice
   follow from `TaskRecords.update`, since `rejected` is terminal.
9. **`POST /inbox/refuse`** is in a new `http/inbox.py`. `refusals()`, `_read`, `REFUSALS`,
   `_body` and `_detail` move from `http/members.py` to a new `http/errors.py`, so #150 can delete
   `members.py` whole. `TaskNotFound` maps to `404 not_found` and `TaskTerminal` to `409
   task_terminal`. The route answers `200` with the `TaskView`.
10. **`Hub.cancel` disarms a mail task's `expire:`** (MAIL-16), as `_complete` does
    (`hub/hub.py:723`).

### Left unchanged

`lapse:` and `_release_next` (MCP-32) stay until #150, moved into `Notifications`. The `open:` name
claims (`claim_open`, `touch_open`) stay; only who gets one changes, in Task 7. `listener` waits for
#154, and `from.subject` and `from.username` are null until #160.

## Global Constraints

- Python 3.11 floor: no 3.12+ syntax.
- Every key, Docket key and box goes through a builder (`series_key`, `repeat_key` in
  `hub/records.py`, `lapse_key` in `hub/notifications.py`), under `tenant_key`.
- A hub text that names an argument or a tool is `HotlineError.worded`. No log or refusal holds a
  notifier's URL, a token or a reason's text.
- A notifier, a series write and a timer never fail or delay the send, leave or take that caused
  them: each logs by type and returns, cancellation aside.
- Store tests take the `engine` fixture; race tests take `racy`.
- No task changes a file under `.github/`. CI needs no change.
- The checks every task passes: `ruff check .`, `pytest`,
  `python scripts/generate_wiki.py --check`,
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`, and model-docs' check on
  `wiki/superpowers/specs`, which may show only the four `Specification.md` link problems the base
  has. A task that changes a route or the config runs `python scripts/generate_wiki.py` and
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --write` first.
- A task that builds a row takes its *(proposed)* off and adds the Mismatch the plan names. A task
  that removes what a *(to go)* row or part describes deletes that text.
- Done when both of these print nothing:
  `grep -rniE "wake|redrive|stuck_after|max_attempts|mailbox|NamespaceEntry|members\.namespaces|MEMBERS_NAMESPACES" kubed tests generated examples`
  and
  `grep -rniE "wake|redrive|mailbox" wiki/superpowers/specs wiki/notes wiki/Configuration.md wiki/Endpoints.md wiki/Resources.md wiki/Members-and-Mail.md | grep -v mail-and-wake-design`.

## Review Focus

1. A refusal racing an answer to the same task: one wins. The answer is `TaskTerminal`, or the
   refusal is `409`, and the task holds one outcome. Test in Task 1.
2. A webhook URL with a token in its query, or one that fails DNS: the log names the entry, the
   address and the failure's type, never the URL. Test in Task 4.
3. A member present when mail lands that leaves without taking it: repeat 0 goes out at the leave,
   not 30 seconds later. Test in Task 6.
4. Ten messages that land at once for one absent covered name start one series and queue one
   repeat 0. Test in Task 5 (the join) and Task 6 (the queue).
5. A glob `web/*` over a configured agent `web/docs`: a send there goes to the backend, makes no
   box and starts no series. Test in Task 7.

---

### Task 1: `rejected`, and refusing in the hub

**Files:**
- Modify: `kubed/hotline/domain/states.py` (`TaskState`, `TERMINAL_STATES`, both maps),
  `kubed/hotline/domain/commands.py` (`RefuseRequest`), `kubed/hotline/hub/hub.py` (`refuse`;
  `cancel` `:1613` disarms), `kubed/hotline/hub/mail.py` (`withdraw`)
- Test: `tests/test_refuse.py` (new), `tests/test_domain.py`
- Spec: `domain.md` (DOM-4), `mail.md` (MAIL-16)
- Regenerate: `generated/`, `wiki/Endpoints.md` (the state enum)

**Interfaces:**
- Produces: `TaskState.REJECTED = "rejected"`; `RefuseRequest(task_id: str, reason: str)` with an
  example in `json_schema_extra`; `Hub.refuse(tenant: str, request: RefuseRequest) -> TaskRecord`,
  raising `TaskNotFound` or `TaskTerminal`; `Mail.withdraw(record: TaskRecord) -> int`.

**Seams:**
- `Hub.refuse` and `Hub.cancel`, through an app with `FakeDocket`. Their tests catch the state, the
  reason, the message leaving its box, the disarmed `expire:`, the open list and the sender's
  notice. They miss the HTTP wire (Task 2).
- `a2a.mapping.task_status_of` and `MCP_TASK_STATUS`. Their tests catch the wire names. They miss
  how a client renders them.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_refused_message_ends_rejected_with_its_reason`: state `rejected`, `status_message ==
    reason`, `pending_inputs == []`.
  - `test_a_refused_message_leaves_its_box_taken_or_not`: once before a take and once after one;
    `Mail.peek` no longer shows it, and a later take gets nothing.
  - `test_refusing_disarms_the_expiry`: `expire_key(tenant, task_id)` is in `docket.cancelled`.
  - `test_a_refused_task_leaves_its_open_list`: `open_tasks` is empty, so a send without `task_id`
    to the recipient is a new message.
  - `test_a_proven_sender_is_told_its_message_was_refused`: a MAIL-22 notice with
    `state: rejected`.
  - `test_an_ended_task_or_a_second_refusal_is_task_terminal`.
  - `test_an_unknown_id_a_key_unsafe_id_or_a_turn_task_is_not_found`.
  - `test_a_refusal_racing_an_answer_ends_one_way` (`racy`, 6 rounds): exactly one of the two
    raises, and the task is `completed` or `rejected`.
  - `test_cancelling_a_mail_task_disarms_its_expiry`.
  - In `test_domain.py`: `rejected` is terminal, A2A `TASK_STATE_REJECTED`, MCP `failed`.
- [ ] **Step 2: Run them:** `pytest tests/test_refuse.py tests/test_domain.py -v`. They fail.
- [ ] **Step 3: Implement** Decided 8 and 10.
- [ ] **Step 4: Spec:** take *(proposed)* off DOM-4's `rejected` row and its sentence, and off
  MAIL-16's "answered, refused or cancelled". Add `rejected` to the states MAIL-22 tells
  ("`completed`, `input_required`, `failed`, `rejected`, and `cancelled` unless …"). In AGENTS.md,
  add `Hub.refuse` to "An ended task keeps no pending inputs".
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 2: `POST /inbox/refuse`

**Files:**
- Create: `kubed/hotline/http/inbox.py`, `kubed/hotline/http/errors.py` (moved from
  `http/members.py:66-135`, `refusals` and `_read`)
- Modify: `kubed/hotline/http/members.py` (imports), `kubed/hotline/components.py` (register
  `inbox` where `members` is, `:196-201`)
- Test: `tests/test_refuse_route.py` (new)
- Spec: `http.md` (HTTP-6, HTTP-3), `mail.md` (MAIL-35)
- Regenerate: `generated/`, `wiki/Endpoints.md`

**Interfaces:**
- Consumes: `Hub.refuse`, `RefuseRequest` (Task 1).
- Produces: `http.errors.refusals()` with `TaskNotFound` → `404 not_found` and `TaskTerminal` →
  `409 task_terminal`.

**Seam:** `POST /inbox/refuse` through the app's ASGI client, as `tests/test_mail_routes.py`
reaches routes. Its tests catch the status codes, the body, the tenant and that no text quotes the
reason. They miss nothing the hub's tests hold.

- [ ] **Step 1: Write the failing tests:**
  - `test_refuse_answers_200_with_the_rejected_task`.
  - `test_a_missing_empty_or_overlong_reason_is_400` (1,001 characters; the detail names `reason`,
    never its text).
  - `test_an_unknown_task_is_404_and_an_ended_one_409`.
  - `test_refuse_is_in_the_request_tenant`: a task of tenant `a`, refused under `Hotline-Tenant: b`,
    is `404`.
  - `test_any_admitted_caller_may_refuse`: no `Hotline-Agent` header, and another agent's.
- [ ] **Step 2: Run them:** `pytest tests/test_refuse_route.py -v`. They fail.
- [ ] **Step 3: Implement** Decided 9, and regenerate.
- [ ] **Step 4: Spec:** take *(proposed)* off HTTP-6, HTTP-3's `POST /inbox/refuse` and MAIL-35,
  except MAIL-35's last sentence ("The task leaves its notification series"): move the mark onto it
  for Task 5. Under MAIL-35 and HTTP-6, add: "Mismatch: the code lets any caller the gateway admits
  refuse any mail task of the tenant: no caller is signed in (AUTH-6)." In AGENTS.md's Layout, add
  rows for `http/inbox.py` (`POST /inbox/refuse`) and `http/errors.py` (the plain routes'
  refusals).
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 3: Wakes go

**Files:**
- Delete: `kubed/hotline/hub/wakes.py`, `kubed/hotline/domain/wakes.py`, `tests/test_wakes.py`,
  `tests/test_wakes_e2e.py`, `tests/test_wake_routes.py`, `tests/test_wake_webhook.py`,
  `tests/test_wake_listing.py`
- Create: `kubed/hotline/hub/notifications.py`. `Notifications` holds `present`, `absent`,
  `lapsed`, `_ended` and `_release_next`, moved from `Wakes`. `NotificationTimers` holds
  `replace_lapse` and `cancel_lapse`. `lapse_key` moves here too.
- Modify:
  - Hub: `hub/__init__.py` (exports), the `wakes` parameters of `Hub` (`hub/hub.py:388`),
    `Notices` (`hub/notices.py:105`) and `Mail` (`hub/mail.py:142-150`), `hub/hub.py:588` (no call
    yet), `hub/members.py` (`:206`, `:636`, `:705`, `:827`; `Member`
    has no `wake`; `wake_of`, `wake_boxes`), `hub/member_records.py` (the wake record, its index
    and `_wake_ours`), `hub/mail.py:345`, `hub/notices.py:138`, `hub/work.py` (`WORK = (turn,
    expire_mail, lapse, input_lapse)`), `hub/directory.py` (`wake=`, `open_card`'s `wake`).
  - Domain and config: `domain/__init__.py`, `domain/errors.py` (`NoWake`, `WakeConflict`),
    `domain/cards.py`, `domain/records.py:33` ("box", not "mailbox"), `config.py` (`WakeWebhook`,
    `WakeSettings`, `NamespaceEntry.wake`, `wake_for`; `_no_placeholder` stays for Task 4, its
    docstring reworded: "no agent fills one").
  - Doors: `http/members.py` (the claim and redrive routes), `http/routes.py` (`wake=`, `WAKE`),
    `views.py`, `mcp/library.py` (the description and `_meta`), `a2a/mapping.py:41`,
    `a2a/errors.py:54`, and the comment at `hub/hub.py:1494` (reword: no "wake").
  - Wiring and tests: `components.py` (`Notifications`, `NotificationTimers`), and the tests that
    name a wake: `fakes.py`, `test_members_records.py`, `test_member_e2e.py`, `test_replicas.py`,
    `test_members_config.py`, `test_notices.py`, `test_mail.py`, `test_domain.py` and the rest of
    the first grep.
- Spec: `mail.md`, `members.md`, `mcp-surface.md`, `http.md`, `a2a.md`, `state.md`, `tenants.md`,
  `config.md`, `Specification.md`
- Regenerate: `generated/`, `wiki/Endpoints.md`, `wiki/Resources.md`, `wiki/Configuration.md`; edit
  `wiki/notes/Endpoints.notes.md:15-20`

**Interfaces:**
- Produces: `Notifications(records: MemberRecords, inbox: Inbox, timers: NotificationTimers)` with
  `present(tenant, key, ttl)`, `absent(tenant, key)` and `lapsed(tenant, key)`, each never raising;
  `work.lapse(tenant, member_key, notifications: Inject[Notifications])`.

**Seam:** none new: it removes behaviour. The tests that hold what stays move from
`test_wakes.py` to `tests/test_notifications.py` unchanged in what they assert: the `lapse:` timer
replaced on join and heartbeat and cancelled on leave, and MCP-32's release at a leave and at a
lapse, with its WARNING on a store failure. The member, mail and library tests lose their wake
assertions only.

- [ ] **Step 1: Move** the staying tests to `tests/test_notifications.py`, renamed to the new
  types, and delete the five wake test files.
- [ ] **Step 2: Remove** the wake from the files above, and regenerate.
- [ ] **Step 3: Run the tests:** `pytest`. All pass, and
  `grep -rniE "wake|redrive|stuck_after|max_attempts" kubed tests generated examples` prints
  nothing.
- [ ] **Step 4: Spec:**
  - Delete MAIL-8, MAIL-10, MAIL-17, MAIL-18 and the "Later." paragraph.
  - Cut MAIL-7 to the presence and its `lapse:` timer, still *(to go)*, and MAIL-21 to `lapse:`.
  - MAIL-9's first sentence loses "A wake event is a request to whatever listens"; its
    *(proposed)* notification sentence stays for Task 6.
  - MAIL-19 loses the wake channels, "The wake topics are internal …" and "The wake topics go with
    wakes"; "*(proposed)* no notifier publishes on Hotline's topics" stays for Task 6.
  - MAIL-20's first sentence becomes "A configured agent is always reachable through its backend.";
    "*(proposed)* Nor is it ever notified" stays for Task 6.
  - MAIL-22 loses "waking its box as MAIL-7 does" and "The box is woken under the member's
    address …", and says: "A notice waits on no answer, so it starts no notification (MAIL-36)."
  - Drop the wake from mail.md's opening, its reading guide and its use cases (the waker ones
    become a notifier's receiver).
  - Delete MBR-3's two wake rows, and drop the wake words of MBR-25, MBR-26 and the hooks' last
    paragraph.
  - Drop the wake from MCP-7 and its *(proposed)* "The wake and its `_meta` key go", and from
    MCP-32.
  - Drop the wake from HTTP-2 and its *(proposed)* sentence, from A2A-19 and from `a2a.md:96`
    ("wake-ups").
  - Delete STA-1's `wake:`, `idx:wakes`, `stuck:` and `hook:` keys and the two wake topics.
  - Drop CFG-3's wake sentence, keeping the *(proposed)* `webhook` notifier's `url`, and CFG-13's
    `wake` block.
  - Drop the wake from TNT-4, and from the Mail row of `Specification.md`.
  - In AGENTS.md: the Layout row becomes `hub/notifications.py`. Delete "`Wakes` is the one
    writer of a wake" and "A wake's Docket keys". "A wake never fails what caused it" becomes
    `Notifications`' `present`, `absent` and `lapsed`. Rename the `Wakes` in "The inbox is read
    only through `Mail`", "`Members.renew`" and "A member's task is told" to `Notifications`.
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 4: Notifiers, `webhook` and the `notifiers` config

**Files:**
- Create: `kubed/hotline/notifiers/{__init__,base,discovery,webhook,registry}.py`,
  `kubed/hotline/domain/notifications.py` (`Notification`, `Sender`)
- Modify: `pyproject.toml` (`packages`, and the entry-point table
  `[project.entry-points."notifiers.hotline.kubed.io"]` with `webhook`), `kubed/hotline/config.py`
  (`notifiers`, the root check), `kubed/hotline/components.py` (`BackendsComponent.register`),
  `examples/config.yaml` (one commented `webhook` entry under `example.com`)
- Test: `tests/test_notifiers.py` (new), `tests/test_packaging.py` (the group's entry)
- Spec: `package.md` (PKG-12), `config.md` (CFG-19, CFG-3, CFG-4), `mail.md` (MAIL-39, MAIL-41's
  load rules)
- Regenerate: `generated/`, `wiki/Configuration.md`

**Interfaces:**
- Produces:
  - `Notification(tenant, address, waiting, task_id, from_: Sender (alias "from"),
    notification_id, repeat)`, with `Sender(name, subject: str | None, username: str | None)`.
  - `Notifier`, `NotifierConfig`, `NotifyFailed`, `NOTIFIERS` and `discover_notifiers()`.
  - `WebhookNotifier`, whose `WebhookConfig` holds `url: AgentUrl` with no placeholder,
    `auth: AgentAuth` and `timeout: float = 10`. `_no_placeholder` moves from `config.py` to beside
    `AgentUrl` in `backends/base.py`, so `notifiers/` never imports `config.py`, which imports it.
  - `NotifierRegistry.covering(namespace: str, name: str) -> list[tuple[int, NotifierConfig]]`,
    `.covers(...) -> bool` and `.send(index: int, notification: Notification) -> None`.

**Seams:**
- `create_app({...})` and `load_config`. Their tests catch every load rule. They miss nothing at
  runtime.
- `WebhookNotifier.notify` with an `httpx2.MockTransport` client. Its tests catch the body, the
  auth header, `2xx` against not, the timeout and what is logged. They miss a real network.
- `NOTIFIERS.add` and `discover_notifiers()`. Their tests catch a third party's kind.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_webhook_entry_loads_and_an_unknown_kind_fails`.
  - `test_addresses_with_an_alias_or_a_label_item_fail_naming_the_entry_by_position`.
  - `test_an_exact_address_of_a_configured_agent_fails_and_a_glob_passes`.
  - `test_a_webhook_url_with_userinfo_or_a_placeholder_fails` (CFG-3).
  - `test_the_webhook_posts_the_notification_with_its_auth`: the JSON has `from`, not `from_`, and
    `Authorization: Bearer <token>` from `{env: …}`.
  - `test_any_2xx_delivers_and_the_body_is_not_read` (a 202 with a non-JSON body).
  - `test_a_non_2xx_raises_notify_failed_naming_only_the_status`.
  - `test_a_webhook_that_hangs_past_its_timeout_raises_in_time` (timeout 0.1, the handler sleeps 5
    seconds, the call ends in under 1 second).
  - `test_no_log_holds_the_url_or_the_token` (caplog at DEBUG, with a URL query `?key=secret`).
  - `test_another_distribution_adds_a_notifier` (`with NOTIFIERS.add("test", cls):`; the config
    takes `kind: test`).
  - `test_the_registry_lists_each_entry_whose_addresses_cover_a_name` (two entries, one exact and
    one glob, in config order).
- [ ] **Step 2: Run them:** `pytest tests/test_notifiers.py tests/test_packaging.py -v`. They fail.
- [ ] **Step 3: Implement** Decided 6 and 7, then `pip install -e .` so the entry point exists,
  and regenerate.
- [ ] **Step 4: Spec:**
  - Take *(proposed)* off PKG-12, MAIL-39, CFG-19, and off CFG-3's `webhook` notifier's `url`.
  - CFG-4's list becomes "Hotline's `hub`, `a2a`, `members`, `backends`, `agents` and `notifiers`
    (*(proposed)*: `members` goes, and `auth`, `oidc` and `mail` join, CFG-17, CFG-18 and CFG-20)".
  - Take *(proposed)* off MAIL-41's sentence on aliases, labels and configured agents. Its
    "inbox before first use" stays for Task 7.
  - Under CFG-19, add: "Mismatch: the code has no `listener`: every caller is the listener
    (MAIL-26)."
  - In AGENTS.md's Layout, add a row: "`kubed/hotline/notifiers/`: the `Notifier` interface, its
    entry-point group, `webhook`, the registry", and name `domain/notifications.py` in the
    `domain/` row. Add an invariant: "**A notifier is an entry point** in
    `notifiers.hotline.kubed.io`, found by `NOTIFIERS` (kubed-mcp's `Group`), as a backend is; a
    test adds one with `with NOTIFIERS.add(name, cls):`."
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 5: The notification series record

**Files:**
- Modify: `kubed/hotline/hub/records.py` (`series_key`, `repeat_key`, the series methods, the
  leave in `update` `:357-368`), `kubed/hotline/domain/notifications.py` (`NotificationSeries`)
- Test: `tests/test_series.py` (new)
- Spec: `state.md` (STA-1's two `notify:` rows)

**Interfaces:**
- Produces:
  - `series_key(tenant, member_key) -> str`, built `t:<tenant>:notify:<member_key>`.
  - `repeat_key(tenant, member_key, notification_id, n) -> str`, built
    `t:<tenant>:notify:<member_key>:<notification_id>:<n>`.
  - `TaskRecords.join_series(record: TaskRecord) -> tuple[NotificationSeries, bool]`; the bool says
    whether it started.
  - `TaskRecords.series(tenant, key) -> NotificationSeries | None`.
  - `TaskRecords.waiting(series) -> list[TaskRecord]`: the `submitted` ones, oldest first.
  - `TaskRecords.advance(tenant, key, notification_id, n) -> NotificationSeries | None`.

**Seam:** `TaskRecords`, on the `engine` fixture (memory, and Redis in CI). Its tests catch the
join, the leave, a new id after the series ends, and the compare-and-set. They miss when a series
is sent (Task 6).

- [ ] **Step 1: Write the failing tests:**
  - `test_the_first_waiting_task_starts_a_series_and_the_next_joins_it`.
  - `test_a_task_leaves_when_it_stops_being_submitted`: taken, answered, refused, cancelled and
    expired, each through the writer that does it.
  - `test_an_emptied_series_is_deleted_and_the_next_task_starts_a_new_id`.
  - `test_a_join_drops_ids_no_longer_submitted`, and when none is left it starts a new series.
  - `test_advance_moves_only_the_series_and_repeat_it_names`.
  - `test_ten_tasks_landing_at_once_start_one_series` (`racy`, 6 rounds): one `True`, all ten
    listed.
  - `test_the_series_lives_answer_timeout_plus_60` (its TTL).
- [ ] **Step 2: Run them:** `pytest tests/test_series.py -v`. They fail.
- [ ] **Step 3: Implement** Decided 2.
- [ ] **Step 4: Spec:** take *(proposed)* off STA-1's two `notify:` rows and MAIL-35's last
  sentence. Under STA-1's table, add: "Mismatch: the code keys a series by the member key (MAIL-6),
  not by inbox." In AGENTS.md, add `series_key` and `repeat_key` to "Only `domain.tenant_key`
  formats a `t:` segment".
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 6: Sending, pausing and resuming

**Files:**
- Modify: `kubed/hotline/hub/notifications.py` (`landed`, `repeat`, and the resume in `_ended`),
  `kubed/hotline/hub/hub.py:588`, `kubed/hotline/hub/work.py` (`notify(tenant, member_key,
  notification_id, n, notifications: Inject[Notifications])` in `WORK`)
- Test: `tests/test_notifications.py`
- Spec: `mail.md` (MAIL-36 to MAIL-38, MAIL-9, MAIL-19, MAIL-20), `tenants.md` (TNT-4)

**Interfaces:**
- Consumes: Tasks 3 to 5.
- Produces:
  - `Notifications` also takes `TaskRecords` and `NotifierRegistry`.
  - `Notifications.landed(record: TaskRecord) -> None` and
    `Notifications.repeat(tenant, key, notification_id, n) -> None`, both never raising.
  - `NotificationTimers.queue_repeat(tenant, key, notification_id, n, when)`, which is Docket
    `add` under `repeat_key`, and `resume_repeat(tenant, key, notification_id, n)`, which is Docket
    `replace` to now. Both raise `NoScheduler` where Docket does not resolve.

**Seam:** `Hub.send` to a member, with `FakeDocket` (`fire(repeat_key(...))`) and a webhook
`MockTransport`, plus `Members.leave`, `heartbeat` and `work.lapse`. Their tests catch every rule
of MAIL-36 to MAIL-38 as a sender and a receiver see them. They miss real Docket timing.

- [ ] **Step 1: Write the failing tests:**
  - `test_mail_to_an_absent_covered_member_queues_repeat_0_and_sends_nothing_in_the_request`. The
    webhook is never called before the fire, and with a handler that hangs the send still returns
    at once.
  - `test_repeat_0_carries_mail_37s_payload`: `address` as displayed, `waiting` 1, the oldest
    `task_id`, `from.name`, `from.subject` and `from.username` null, `repeat` 0.
  - `test_repeats_pause_30_60_120_240_then_300` (from `docket.whens`, after each fire).
  - `test_a_failing_webhook_is_called_again_at_the_next_repeat` (503, then 204).
  - `test_each_covering_entry_is_called_once_per_repeat_and_one_failing_spares_the_others`.
  - `test_a_second_message_joins_and_raises_waiting_without_a_new_repeat_0`.
  - `test_ten_sends_at_once_queue_one_repeat_0` (`racy`, 6 rounds).
  - `test_a_taken_refused_or_expired_message_stops_the_series` (each one; the next fire sends
    nothing and arms nothing).
  - `test_a_repeat_while_the_member_is_present_sends_and_arms_nothing`.
  - `test_a_leave_or_a_lapse_with_mail_waiting_resumes_the_same_series_at_once`: same id, the next
    `repeat`, `when` now.
  - `test_a_member_present_at_landing_that_leaves_sends_repeat_0_at_the_leave`.
  - `test_a_stale_timer_of_an_earlier_series_sends_nothing`, and
    `test_a_redelivered_timer_sends_nothing_twice`.
  - `test_a_crash_between_arming_and_advancing_loses_one_repeat_not_the_series`: `advance` raises
    once, and firing `n + 1` sends.
  - `test_an_uncovered_name_and_a_notice_start_no_series`.
  - `test_no_docket_means_no_notification_and_no_error` (`hotline member` on the store).
- [ ] **Step 2: Run them:** `pytest tests/test_notifications.py -v`. They fail.
- [ ] **Step 3: Implement** Decided 3, 4 and 5.
- [ ] **Step 4: Spec:**
  - Take *(proposed)* off MAIL-36, MAIL-37, MAIL-38, MAIL-9's notification sentence, MAIL-19's and
    MAIL-20's notifier sentences, and TNT-4's notifications.
  - Under MAIL-36, add: "Mismatch: the code takes a name as live while its member has a live
    presence (MAIL-7), and a series is its member box's (MAIL-6)."
  - Under MAIL-37, add: "Mismatch: the code sends `from.subject` and `from.username` as null: no
    caller is signed in."
  - In AGENTS.md, add one invariant: "**A series repeats only through `Notifications.repeat`.** A
    repeat's timer is keyed by `repeat_key` with the series' id and number. It arms the next
    before it advances the series by compare-and-set. It sends nothing when the series moved on,
    nothing waits, or the member is present. A notifier failure is one WARNING by type, and it
    never fails a send."
- [ ] **Step 5: Run the checks** in Global Constraints. All pass.

### Task 7: Covered names in place of `open` mailboxes

**Files:**
- Modify: `kubed/hotline/hub/members.py` (`box_for` `:862-889`, `would_box` `:891-904`, the
  registry by injection), `kubed/hotline/hub/directory.py` (its open-name items),
  `kubed/hotline/config.py` (`NamespaceEntry`, `MembersSettings.namespaces` and its validator go),
  `examples/config.yaml:27-28`
- Test: `tests/test_members_directory.py:261,341`, `tests/test_mail_e2e.py:81`,
  `tests/test_members_config.py:121-136` (rewritten to covered names), `tests/test_mail.py`
- Spec: `mail.md` (MAIL-41, MAIL-4, MAIL-6, MAIL-15), `config.md` (CFG-13), `state.md` (STA-1's
  name claim)
- Regenerate: `generated/`, `wiki/Configuration.md`

**Interfaces:**
- Consumes: `NotifierRegistry.covers` (Task 4).

**Seams:**
- `Hub.send` to a covered name nobody has used. Its tests catch the box made at first mail and its
  series.
- `Directory` (a selection's exact item, and a card read that mints no key).
- `load_config` with a leftover `members.namespaces`.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_covered_name_takes_mail_before_anyone_uses_it`: a send succeeds, a later join adopts
    the key, and the take gets the message.
  - `test_an_uncovered_unknown_name_is_an_unknown_agent`.
  - `test_a_glob_over_a_configured_agent_leaves_it_to_its_backend`: no box, no series.
  - `test_a_card_read_of_a_covered_name_mints_no_key`.
  - `test_a_config_with_members_namespaces_fails_to_load` (YAML, and `MEMBERS_NAMESPACES` in the
    environment).
- [ ] **Step 2: Run them:** `pytest tests/test_mail.py tests/test_members_directory.py
  tests/test_members_config.py -v`. They fail.
- [ ] **Step 3: Implement:** `opened` becomes `registry.covers(namespace, name)`, and the
  `namespaces` field and its entry model go.
- [ ] **Step 4: Spec:**
  - Take *(proposed)* off MAIL-41's first use. Under it, add: "Mismatch: the code gives a covered
    name a member box, keyed at its first mail (MAIL-6), not an inbox."
  - Cut MAIL-4's `mailbox` sentence to "a name a notifier covers has one before its first use
    (MAIL-41)".
  - In MAIL-6, MAIL-15's Mismatch and STA-1's name claim, "an `open` name" becomes "a covered
    name".
  - Delete CFG-13's `namespaces` row and the namespace-entry sentences.
- [ ] **Step 5: Run the checks** in Global Constraints, the first done-when grep included. All
  pass.

### Task 8: User docs and the changelog

**Files:**
- Modify: `wiki/Members-and-Mail.md` (a section "When nobody is running": a covered name, the
  notification, its repeats, and refusing with `POST /inbox/refuse`), `wiki/notes/Configuration.notes.md`
  (a `notifiers` paragraph that points to the schema for a kind's fields), `CHANGELOG.md`
  `[Unreleased]`, `AGENTS.md` (anything the greps still find)

**Seam:** none: docs only. `tests/test_wiki.py` holds the generated pages.

- [ ] **Step 1: Write** the two wiki sections, linking the spec's IDs and copying no requirement.
- [ ] **Step 2: Changelog,** in `[Unreleased]`:
  - `### Added`: "A `notifiers` config: a `webhook` is told, again and again, while mail waits
    for a name it covers and nobody is there." and "`POST /inbox/refuse` refuses a message with a
    reason; its task ends `rejected`."
  - `### Removed`: "Wakes: the `wake` topics, `POST /members/{member_key}/wake` and `/wake/claim`,
    `GET /agents?wake=`, and `members.namespaces`; a config that still has it fails to load."
- [ ] **Step 3: Run the checks** in Global Constraints and both done-when greps. All pass, and the
  greps print nothing.

## Log

- 2026-12-26: planned. The epic's agent answered `refuse-who` (any admitted caller) and
  `refused-message` (it leaves the box). The spec's settled details were written into MAIL-35 to
  MAIL-38, MAIL-41, HTTP-6, CFG-19, DOM-4 and STA-1, all *(proposed)*.
