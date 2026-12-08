# Boxes and Mail Implementation Plan

> **History.** Built boxes and mail: a message to a member waits in its box, whether it is online
> or not, from every door. SHIPPED in PR #55 (kubed-io/hotline#15), as amended by
> `2026-12-08-messages-not-replies.md`. Its requirements are MAIL-1 to MAIL-6, MAIL-15, MAIL-16's
> `expire:` timer, MBR-3 to MBR-5 and MBR-7 in the wiki spec.
>
> **Overtaken:** its Decided 9 and 10, and every `reply` route, verb and `Mail.reply`, by
> `2026-12-08-messages-not-replies.md` (MAIL-3, MAIL-5, MBR-5): there is no reply, an answer is a
> send, and `undelivered_ttl` is `members.answer_timeout` for the task and `members.message_ttl` for
> the message. **Do not execute: this plan is history.**

**Goal:** Close #15, Part 2 of Epic 2 (#9). A message to a member is mail. It waits in the member's box, whether the member is online or not. Every front door (MCP `send_message`, A2A `SendMessage`) can send it. The member takes it, acknowledges it after printing, and replies. Mail nobody takes fails its task after `members.undelivered_ttl`.

**Architecture:**
- **One new service, `Mail` (`hub/mail.py`).** It owns kubed-mcp's `Inbox` and the `expire:` timer. It posts mail, takes mail (retake, then take), acknowledges it, replies to it, and expires it.
  - `Hub.accept` hands a send to a member to `Mail.post` where `_refuse_member` refused it before. `_refuse_member` is deleted.
  - Task records still change only through `TaskRecords`. Member keys still come only from `MemberRecords`.
- **A box is named by the member's `member_key`** (MAIL-6). `Members.box_for(namespace, name)` is the only place an address becomes a box. It reads the namespace's `mailbox` mode, and an `open` name with no member gets a key here.
- **A mail task records its box.** It is a new `TaskRecord.box: str | None`: the `member_key` it was sent to, and `None` for a backend task.
  - A mail task never runs a turn: `Hub.send` and MCP path A skip `start` and `run_turn` for it, and wait for the task to settle.
  - Its reply (MBR-5) is allowed to the member whose key is `box`, which still holds after a rename.
- **Three doors to the box, one service:**
  - the `/members/{member_key}/inbox/take`, `inbox/ack` and `reply` routes;
  - `hotline member take`, `ack` and `reply`, in HTTP and direct-store mode;
  - the `check_inbox` MCP tool.
  All three call `Mail`.

**Tech Stack:**
- **Python ≥ 3.11.** `kubed-mcp[tasks,store]` with `kubed.mcp.queue.Inbox` (kubed-io/quick-mcp#113, PR #172).
- **Unreleased dependency.** Until kubed-mcp 0.11 is published, develop against the local checkout: `uv pip install -e '/projects/kubed-io/.worktrees/quick-mcp-113[tasks,store]'` in this worktree's venv. Its dev version `0.10.3.devN` satisfies today's pin. Task 9 moves the pin, once Dr K has released it.
- **Docket's timers.** pydocket 0.33.2: `docket.add(fn, when=<aware datetime>, key=...)` and `docket.cancel(key)`.
- **Tests.** pytest, the `engine`, `racy`, `hub`, `docket` and `store` fixtures, `tests/served.py` and `tests/fakes.py`.

**Spec:** #15 and Epic #9.
- **The rows:**
  - `wiki/superpowers/specs/mail.md`: MAIL-3 to MAIL-6, and MAIL-15's open-name half;
  - MAIL-16: the `expire:` timer only (`stuck:` and `lapse:` are #16);
  - `members.md`: MBR-3's `inbox/take`, `inbox/ack` and `reply` rows, MBR-4, MBR-5 and MBR-7;
  - `config.md`: CFG-13's `namespaces[].mailbox`.
- **The design:** `wiki/superpowers/plans/2026-12-04-mail-and-wake-design.md` §3.3, §3.7 and §6.
- **Kubed-mcp's side:** the quick-mcp wiki's `queue.md` QUE-4 and QUE-5.
- **Where the rows change:** Task 10 amends them on the wiki's `issue-15` branch, and each built row loses *(proposed)*. What this plan adds is marked **Found** (read in the code) or **Decided** (a choice the rows left open).

## Global Constraints

- **Python and imports.** Python 3.11 floor, no 3.12+ syntax. FastMCP, MCP, Docket and `Inbox` names come through `kubed.mcp` (`kubed.mcp.queue.Inbox`, `kubed.mcp.tasks.Docket`). No private kubed-mcp import in production code or tests.
- **Packages.** `kubed/` has no `__init__.py`. This plan adds no package.
- **Components are the only wiring.** `Mail` is registered in `HubComponent.register` beside `Hub`. What it needs is injected by constructor annotation, and `Inbox` resolves from kubed-mcp's store built-in. Docket is resolved lazily (a `Callable[[], Awaitable[Docket]]`, as `Turns` takes it), because it exists only while serving.
- **Front doors hold no rules.** A route, the CLI and a tool translate their wire, call `Mail` or `Hub`, and translate the answer. A refusal is a `domain.HotlineError` subclass.
- **Records.** Records live in `hub/records.py` and `hub/member_records.py`. Only they build a store key or read a TTL. Every write is a `Store.update`. The box name is the `member_key` as `MemberRecords` hands it out. No Hotline store key starts with `inbox:`: kubed-mcp reserves `<prefix>:inbox:` (STO-21).
- **Tokens.** `member_token` is never stored, logged, echoed or put in a mail message. Only its SHA-256 is compared, as #14 does.
- **No refusal quotes what the client sent:** a namespace, name, key, token, task id or message id.
- **Public repository hygiene:** `example.com` and invented names only, never a homelab hostname.
- **Generated files.** A change to the config, a route, a tool's output or a docstring regenerates `generated/` (`python -m kubed.mcp.generate kubed.hotline.main:create_app --write`) and the wiki's generated pages (`python scripts/generate_wiki.py`) in the same task.
- **Every task ends with these passing:**
  - `uv run --no-sync ruff check .`
  - `HOTLINE_TEST_REDIS_HOST=redis.data uv run --no-sync pytest -q -p no:cacheprovider`. That Redis is shared and persistent. Tests use their own `hotline-test-<hex>` prefix and never flush.
  - `uv run --no-sync python scripts/generate_wiki.py --check`
  - `uv run --no-sync python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - after Task 6, also `npx --yes @redocly/cli@2 lint --config redocly.yaml generated/openapi.yaml`
- **Tests never serve.** A test loads with `create_app({...})` and calls the ASGI app in process, or uses `tests/served.py` for end-to-end. Every bounded wait is `asyncio.timeout(...)` or `bounded`.

## Design

### Scope

- **In:**
  - MAIL-3, MAIL-4, MAIL-5 and MAIL-6.
  - MAIL-15's open-name half.
  - MAIL-16's `expire:<task_id>`.
  - MBR-3's `inbox/take`, `inbox/ack` and `reply`; MBR-4, MBR-5 and MBR-7.
  - CFG-13's `mailbox`.
  - `hotline member take`, `ack` and `reply`.
- **Out, and the seam each leaves:**

  | Later | Seam in this plan |
  |---|---|
  | #16 wakes (MAIL-7, MAIL-8, MAIL-16's `stuck:` and `lapse:`) | `Mail.post` is where a wake is triggered, and `Inbox.size` (QUE-4) answers "the box is empty". The `expire:` timer shows the Docket pattern `stuck:` will follow |
  | #17 the bus (MAIL-11) | A bus `send` will call `Hub.send`, so it gets mail for free |
  | #18, #20 hooks | `hotline member take` is what a hook command runs. It prints, then acks (MBR-4) |
  | hotline#52 presence races | Untouched: mail doesn't read presence |
  | Replying from MCP | `check_inbox` only reads mail. A reply tool is a question for Dr K (below) |

### Found

- **The refusal.** `Hub.accept` (`hub/hub.py:271`) runs `directory.require`, then `_refuse_member` (`hub.py:308`, `MEMBER_MAIL` at `hub.py:136`). That is the only refusal of member mail, and every door reaches it.
- **Offline members.** `Directory.require` (`directory.py:247`) raises `AgentOffline` for an offline member before `_refuse_member` runs. MAIL-3 wants mail whatever the presence.
- **Tasks today.**
  - `Hub._open` (`hub.py:372`) claims the context and creates a `SUBMITTED` record.
  - `Hub.send` (`hub.py:859`) then calls `start`, which enqueues a Docket turn (`Turns.enqueue`, `turn:<task_id>:<n>`).
  - MCP path A (`mcp/tools.py` `deliver`) calls `hub.accept` and then `hub.run_turn` inline. It waits on a turn another runner holds with no cap.
- **No timers yet.** The only Docket use is `Turns`, and `hub/work.py` `WORK = (turn,)` lists the worker's functions. `tests/fakes.py` `FakeDocket.add(function, *, key)` has no `when` and no fired-timer helper.
- **Members and keys.**
  - `MemberRecords._record_ttl` is `max(ttl, join_ttl) + undelivered_ttl`, which is MAIL-4's `registered` lifetime, already built.
  - Name claims are `name:<ns>/<name>`, and `_claim` takes over a claim whose holder has no record. That is #14's dead-holder takeover, and it mints a new key.
  - `NamespaceEntry` is `{name}` only. The seam comment is at `config.py:132`.
  - `HotlineConfig._undelivered_ttl_is_under_task_ttl` (`config.py:246`) already enforces MAIL-5's `hub.task_ttl > members.undelivered_ttl`.
- **The record.** `TaskRecord` is `extra="forbid"` (`domain/records.py:15`). No backward compatibility is owed: Hotline has no second user.
- **The Inbox.**
  - `send` returns an id, and `take` on a never-sent box creates it.
  - `ack` removes a message whether taken or not, and refuses a malformed id with `ValueError`.
  - `retake` hands over another reader's idle mail. `size` makes no key.
  - A box deleted under a take returns `[]`.

### Decided

1. **The mail message.** It is a JSON object: `{task_id, context_id, from, text}`. `from` is the caller's agent, as `TaskRecord.caller` holds it. `text` is the sent message's text parts joined as `Hub` joins them for a backend. The take wire adds the Inbox's `id`: `{id, from, task_id, text}` (MBR-3), and `context_id` too.
2. **`Members.box_for(namespace, name) -> str | None`** is the member's key, or `None` when the name has no box (MAIL-4):
   - **`registered`** (the default): the key of a member record for the name, online or not, joined, registered or left, while the record lives (`_record_ttl`).
   - **`open`:** the same. A well-formed name with no record and no configured agent (MAIL-15) gets a key: a name claim `name:<ns>/<name>` with a new `mbr_` key and no member record, its TTL `undelivered_ttl`, refreshed by every mail. A configured name is never an open box. Configured cards are resolved first, so a send to one goes to its backend.
3. **A join adopts an open name's key** (MAIL-6). When a join or register finds the name claimed by a key with no member record, it writes the new record under that key instead of minting another, so the waiting mail is in its box.
   - This replaces #14's "take over and mint" for a record-less holder, for both modes. A dead holder in `registered` mode had no box with mail, so adopting its key is harmless.
   - The token is new; only the key carries over.
4. **Directory.**
   - `require` no longer refuses an offline member.
   - It returns an open name's card (a synthesized member card, `status="offline"`, no labels) when `box_for` gives a key and no member exists.
   - A name with no box is `UnknownAgent`, as today (MAIL-4's last sentence).
   - `AgentOffline` stays for configured remote agents.
5. **Posting** (`Mail.post`, from `Hub.accept` for a member card, new task only):
   - It creates the `SUBMITTED` record with `box=<member_key>` through the existing `_open` path (context claim, `CREATE_RETRIES`, redelivery).
   - Then it calls `Inbox.send(box, message)` and schedules `expire_mail` with `when = now + undelivered_ttl` and `key=f"expire:{task_id}"`.
   - **A send that fails after the record is created** fails the task, as `_unqueued` does for a turn, with a fixed text.
   - **A follow-up with `task_id` to a mail task** follows the hub's existing rules: `SUBMITTED` and `WORKING` refuse input, terminal is `TaskTerminal`. Mail is never `INPUT_REQUIRED`.
   - **The context stays latest until the reply or the expiry,** as any task's does, so a second send in that context meets the existing rule.
6. **No turn for mail.** `Accepted` gains `mail: bool` (`record.box is not None`).
   - `Hub.send` skips `start` for mail and waits for the record to settle, with the same `wait` rules.
   - MCP path A, for mail, does not call `run_turn`. It waits as path B does, bounded by `wait_seconds` or `hub.default_wait`, never uncapped, so a Docket worker is never held for an undelivered mail. Then it returns the view with how to poll.
7. **Taking** (`Mail.take(member_key, token, *, count=10, wait=0)`, authorised as `Members._authorised`):
   - It calls `Inbox.retake(box, reader=box, idle=RETAKE_IDLE)` first, then `Inbox.take(box, reader=box, count=count-len(retaken), wait=...)` when room is left. `RETAKE_IDLE = 30` seconds is a module constant, and the reader is the member key. A hook that died before acking gets its mail back on a later take (MBR-4).
   - **For each message taken**, the task moves from `SUBMITTED` to `WORKING`, and only from `SUBMITTED` (MAIL-3), through `TaskRecords.update`. Its `expire:` timer is cancelled (MAIL-16).
   - **A message whose task is gone or already terminal** is acked and skipped.
   - **`wait`** is capped at `hub.max_wait`.
   - **Before reading, a take checks the member's record.** A key whose record is gone takes nothing and recreates no box: it is `MemberNotFound`. An open key with mail but no record yet is the exception: its holder hasn't joined, so nobody can authenticate for it.
8. **Acknowledging** (`Mail.ack(member_key, token, ids)`) is `Inbox.ack` on the member's own box. A malformed id is `InvalidRequest` (400). The answer is how many were removed.
9. **Replying** (`Mail.reply(member_key, token, task_id, text)`, MBR-5):
   - It is allowed when `task.box == member_key` and the task isn't terminal (`TaskTerminal`, 409). A task with another box, or none, is `TaskNotFound` (404), so it doesn't reveal other tasks.
   - It writes `COMPLETED` with an `agent` message holding `text`, through `TaskRecords.update`, which notifies (MBR-3's `Store.update(notify=True)`). It settles the context as a backend completion does: the implementer reuses that path, not a copy.
   - A reply to a task still `SUBMITTED` (never taken) is allowed. Its `expire:` timer is cancelled.
10. **Expiry** (`expire_mail(task_id, box, message_id, mail: Inject[Mail])`, added to `WORK`):
    - It always `Inbox.ack`s the message, so it leaves the box.
    - If the task is still `SUBMITTED`, it fails it with `never picked up: <namespace>/<name>` (the display of `task.agent`).
    - Otherwise, or with no task record, it does nothing more (MAIL-5).
    - *Amended by the final review:* it runs the compare-and-set first and acks the message only when the task was `SUBMITTED` (now failed), is terminal or is missing. It never acks while the task is `WORKING`: a taken message stays until its member acks it. A member that has left can't take, ack or reply (`MemberForbidden`, as `heartbeat`).
11. **`check_inbox` (MBR-7)** reads the member's key and token from the MCP request's `Hotline-Member-Key` and `Hotline-Member-Token` headers, never from tool arguments, so a token never enters a model's context.
    - It returns `{messages: [...]}` as the take route does, and acks them in the same call: the tool's answer is the delivery.
    - It is listed only to a connection carrying `Hotline-Member-Key` (`HotlineVisibility`). Without the headers it is a refusal naming the two headers.
    - Its annotations are `read_only_hint=False`, `destructive_hint=False`, `idempotent_hint=False` and `open_world_hint=False`.
12. **Routes** (MBR-3), each with `Hotline-Member-Token` and #14's `REFUSALS` table:
    - `POST /members/{member_key}/inbox/take` with `{count?, wait?}` answers `200 {messages}`, or `204` when there are none.
    - `POST /members/{member_key}/inbox/ack` with `{ids}` answers `200 {acked}`.
    - `POST /members/{member_key}/reply` with `{task_id, text}` answers `204`.
    - `TaskNotFound` maps to 404, `TaskTerminal` to 409, and `InvalidRequest` to 400.
    - Every answer carries `Cache-Control: no-store`: take and ack hold mail.
13. **CLI** (`hotline member`, HTTP and direct-store, `--env-file` as #14):
    - `take [--count N] [--wait S]` prints each message as one JSON line, then acks them (MBR-4). It prints nothing and exits 0 when there is no mail.
    - `ack ID...` and `reply TASK_ID TEXT` (or `-` to read the text from stdin) answer as the routes do.
    - Refusals print #14's fixed texts.
14. **Config.** `NamespaceEntry.mailbox: Literal["registered", "open"] = "registered"`. `NamespaceEntry` stays `{name, mailbox}`: `wake` is #16's.

## File Structure

| File | Change |
|---|---|
| `kubed/hotline/config.py` | `NamespaceEntry.mailbox` |
| `kubed/hotline/domain/records.py` | `TaskRecord.box: str \| None = None` |
| `kubed/hotline/domain/members.py` | `MailMessage`, `TakeRequest`, `AckRequest`, `ReplyRequest` (pydantic) |
| `kubed/hotline/hub/member_records.py` | open-name key claim (with TTL), adopting a record-less key |
| `kubed/hotline/hub/members.py` | `box_for`, join adoption, a public `authorise` |
| `kubed/hotline/hub/directory.py` | offline members allowed; open-name cards |
| `kubed/hotline/hub/mail.py` | **New.** `Mail`: `post`, `take`, `ack`, `reply`, `expire` |
| `kubed/hotline/hub/hub.py` | `_refuse_member` and `MEMBER_MAIL` go; `accept` posts mail; `Accepted.mail`; `send` skips `start` for mail |
| `kubed/hotline/hub/work.py` | `expire_mail` in `WORK` |
| `kubed/hotline/components.py` | `Mail` registered |
| `kubed/hotline/mcp/tools.py`, `mcp/visibility.py`, `caller.py` | path A for mail; `check_inbox`; member headers |
| `kubed/hotline/http/members.py` | the three routes |
| `kubed/hotline/member_cli.py` | `take`, `ack`, `reply` in both transports |
| `tests/fakes.py` | `FakeDocket.add(..., when=None, key=...)` records `when`; a helper fires a keyed timer |
| `tests/test_mail.py` | **New.** `Mail` on both engines |
| `tests/test_mail_routes.py` | **New.** The routes |
| tests for members, directory, hub, tools, CLI, `e2e` | as each task says |
| `generated/`, wiki generated pages | regenerated |
| `AGENTS.md`, `CHANGELOG.md`, `pyproject.toml` | Task 9 and Task 10 |

## Review Focus

1. **No mail lost.** Every send to a member either lands in the box with a `SUBMITTED` task and an `expire:` timer, or fails its task. Retake gives back what a dead hook held.
2. **State moves.** `SUBMITTED`→`WORKING` happens on a take only. `COMPLETED` happens on a reply only by the box's member. `FAILED` happens on expiry only while `SUBMITTED`. No state goes backwards, and a racing take, reply and expiry each lose cleanly (a compare-and-set through `TaskRecords.update`).
3. **Keys.** An open name's key is adopted by its later join (MAIL-6), and a configured name is never an open box (MAIL-15).
4. **No turn for mail,** and no uncapped wait on a Docket worker.
5. **Secrets.** The member token never appears in a store value, a log, a message, a tool argument or a refusal.

---

### Task 1: `mailbox`, `TaskRecord.box`, and the test Docket (CFG-13)

**Files:** `config.py`, `domain/records.py`, `tests/fakes.py`, `tests/test_members_config.py`, `tests/test_records.py`, generated files.

- [ ] Write failing tests:
  - `namespaces: [{name: "n8n", mailbox: "open"}]` loads, and the mode defaults to `registered`.
  - A mode other than the two fails the load, naming `members.namespaces`.
  - A `TaskRecord` round-trips `box`, and defaults to `None`.
  - `FakeDocket.add(fn, when=dt, key=k)` records `when`.
  - `fire(key)` runs the timer once and forgets it; `cancel(key)` removes a scheduled timer.
- [ ] Implement. Regenerate `generated/` and the wiki's generated pages.
- [ ] Run the task's checks. Commit: `feat(config): a namespace's mailbox mode, and a task's box (#15)`.

### Task 2: Boxes for members and open names (MAIL-4, MAIL-6, MAIL-15)

**Files:** `hub/member_records.py`, `hub/members.py`, `tests/test_members.py`, `tests/test_members_records.py`.

- [ ] Write failing tests, on both engines:
  - **`registered`:**
    - `box_for` gives a joined member's key, online or offline, and after a leave while its record lives.
    - It gives `None` for an unknown name and in an unlisted namespace.
  - **`open`:**
    - The first `box_for` of an unknown well-formed name gives a fresh `mbr_` key, and the same key again until the claim expires.
    - It gives `None` for a configured agent's name.
    - A join of that name adopts the key, with a new token. Its `Joined.member_key` equals the open key.
  - **Races (`racy`):** two concurrent `box_for` calls of one open name agree on one key. A join racing a `box_for` ends with one key.
  - #14's dead-holder takeover tests still pass: adopting the key is the takeover now.
- [ ] Implement Decided 2 and 3. `MemberRecords` alone builds the claim, and its TTL is `undelivered_ttl`.
- [ ] Run the task's checks. Commit: `feat(members): boxes for members and open names (#15)`.

### Task 3: Posting mail from every door (MAIL-3, MAIL-5, MAIL-16's `expire:`)

**Files:** `hub/mail.py` (`Mail.__init__`, `post`, `expire`), `hub/hub.py`, `hub/directory.py`, `hub/work.py`, `components.py`, `tests/test_mail.py`, `tests/test_members_directory.py`, `tests/test_hub_accept.py`.

- [ ] Write failing tests:
  - **Posting:**
    - A send to an online member, an offline member, and an `open` name nobody holds each create a `SUBMITTED` task with `box` set. The box holds exactly one message with `{task_id, context_id, from, text}`.
    - `docket.added` holds `expire:<task_id>`, with `when` at `undelivered_ttl`.
    - No `turn:` is queued.
  - **Refusals:**
    - A send to a name with no box is `UnknownAgent`.
    - A send to a configured agent still goes to its backend.
    - The old refusal test is replaced: `MEMBER_MAIL` is gone.
  - **The doors:** MCP `send_message` (path B, and path A with a `wait_seconds` bound) and A2A `SendMessage` to a member return the task `SUBMITTED` after the wait, with how to poll. Neither runs a turn.
  - **Expiry:**
    - Firing `expire:` fails a `SUBMITTED` task with `never picked up: default/<name>` and empties the box.
    - On a `WORKING` task it only acks.
    - With no task record it does nothing.
  - **Failures:** an `Inbox.send` that raises fails the task, with a fixed text and no second message.
- [ ] Implement Decided 4, 5, 6 and 10. Delete `_refuse_member` and `MEMBER_MAIL`, and fix `AGENTS.md:153`'s line in Task 10.
- [ ] Run the task's checks. Commit: `feat(hub): a send to a member is mail in its box (#15)`.

### Task 4: Taking, acknowledging and replying (MAIL-3, MBR-4, MBR-5)

**Files:** `hub/mail.py` (`take`, `ack`, `reply`), `hub/members.py` (a public `authorise`), `tests/test_mail.py`.

- [ ] Write failing tests, on both engines:
  - **Taking:**
    - A take gives the message, moves its task to `WORKING` and cancels `expire:`.
    - A second take gives nothing.
    - With nothing acked, a take after `RETAKE_IDLE` gives it again (monkeypatch the constant to 0), and the task stays `WORKING`.
    - Ack, then nothing comes back.
    - A take for a message whose task is terminal acks it and skips it.
    - `wait` above `hub.max_wait` is capped.
  - **Authorisation:** a wrong token is `MemberForbidden`, and an unknown key is `MemberNotFound`.
  - **Replying:**
    - The box's member completes the task with the text. `Hub.wait` on the task returns `COMPLETED`, and the sender's MCP and A2A views show the reply.
    - Another member gets `TaskNotFound`. A reply to a terminal task is `TaskTerminal`.
    - A reply to a never-taken task completes it and cancels `expire:`.
  - **Races (`racy`):** a take, a reply and an expiry racing on one task end in exactly one terminal state, never `FAILED` after a reply.
  - **The end-to-end test** (`served.py`): an A2A client sends to a joined member and waits. The member takes over HTTP, replies, and the A2A wait returns `COMPLETED`.
- [ ] Implement Decided 7, 8 and 9.
- [ ] Run the task's checks. Commit: `feat(mail): members take, acknowledge and reply (#15)`.

### Task 5: The routes (MBR-3)

**Files:** `http/members.py`, `domain/members.py`, `tests/test_mail_routes.py`, generated files.

- [ ] Write failing tests:
  - take answers `200` with messages, or `204`, and carries `Cache-Control: no-store`.
  - ack answers `{acked}`, and a malformed id is 400.
  - reply answers 204; another member's task is 404 and a terminal one 409.
  - A missing or wrong token is 403, and a malformed key 404.
  - A store failure is 503 with the fixed text.
  - The OpenAPI document lists the three routes.
- [ ] Implement Decided 12. Regenerate. Run Redocly lint.
- [ ] Run the task's checks. Commit: `feat(http): inbox take and ack, and reply, for members (#15)`.

### Task 6: `check_inbox` (MBR-7)

**Files:** `caller.py` (member headers), `mcp/tools.py`, `mcp/visibility.py`, `tests/test_tools.py`, `tests/test_visibility.py`, generated files.

- [ ] Write failing tests:
  - With `Hotline-Member-Key` and `Hotline-Member-Token` headers, `check_inbox` returns the messages and acks them, so a second call returns none.
  - It is not listed without the key header, and a call without the headers is a refusal naming them.
  - A wrong token is a refusal with #14's text.
  - The token appears in no tool argument schema.
- [ ] Implement Decided 11. Regenerate.
- [ ] Run the task's checks. Commit: `feat(mcp): check_inbox for clients with no hooks (#15)`.

### Task 7: `hotline member take`, `ack`, `reply`

**Files:** `member_cli.py`, `tests/test_member_cli.py`, generated files if the CLI's help is generated.

- [ ] Write failing tests:
  - In HTTP mode (the ASGI app through `HttpTransport`'s client) and in direct-store mode (`STORE_ENGINE=redis`), `take` prints one JSON line per message and then acks. A rerun prints nothing.
  - `ack` and `reply` work. `reply -` reads stdin.
  - Refusals print the fixed texts, with exit codes as #14's.
- [ ] Implement Decided 13 with the `Transport` protocol's three new methods.
- [ ] Run the task's checks. Commit: `feat(cli): hotline member take, ack and reply (#15)`.

### Task 8: The whole mail path end to end

**Files:** `tests/test_e2e.py` (or a new `tests/test_mail_e2e.py`).

- [ ] With `served.py` and nothing faked inside Hotline, on the real Docket worker:
  - **Expiry:** `undelivered_ttl` is 1 second and `task_ttl` 60. A send to a joined member, never taken, ends `FAILED` with `never picked up`, and `Inbox.size` is 0.
  - **The full exchange:** a send, a take over HTTP, a reply, then `COMPLETED`.
  - **Open names:** in an `open` namespace, mail sent before the join is taken after the join.
- [ ] Commit: `test(mail): the mail path end to end (#15)`.

### Task 9: The kubed-mcp pin (after Dr K releases kubed-mcp 0.11)

- [ ] When kubed-mcp 0.11 is on PyPI, move `pyproject.toml`'s pins to `kubed-mcp[tasks,store]>=0.11,<0.12` (and the `telemetry` extra's).
  - Update `tests/test_upstream_pins.py` and `tests/test_packaging.py` where they read the range.
  - Reinstall from PyPI (drop the local editable install) and run the task's checks.
- [ ] Commit: `build: kubed-mcp 0.11 for the Inbox (#15)`. **Blocked until the release. The PR stays open until then.**

### Task 10: AGENTS.md, CHANGELOG and the wiki

- [ ] `AGENTS.md`: replace line 153's refusal note with the mail path, and the rules "`Mail` owns the Inbox" and "no store key starts with `inbox:`".
- [ ] `CHANGELOG.md` `[Unreleased]`, `### Added`: one short line each for mail to members, the inbox routes and CLI verbs, and `check_inbox`.
- [ ] The wiki, on branch `issue-15` from `issue-9`:
  - Drop *(proposed)* from MAIL-3, MAIL-4, MAIL-5, MAIL-6 and MAIL-15's open half.
  - MAIL-16: drop it for `expire:` only.
  - MBR-3: the three rows are built.
  - MBR-4 and MBR-7.
  - MBR-5: reword it to "the task's box is its `member_key`".
  - CFG-13: `mailbox` is built.
  - Add what Decided settled: `RETAKE_IDLE`, the headers `check_inbox` reads, ack-on-answer, and an open name's adopted key.
  - Commit and push the wiki branch first, then the `wiki` pointer.
- [ ] Commit: `docs: mail and boxes are built (#15)`.

## Self-review

- **Rows covered:** MAIL-3 (Tasks 3 and 4), MAIL-4 (Tasks 2 and 3), MAIL-5 (Tasks 3 and 8), MAIL-6 (Task 2), MAIL-15 (Task 2), MAIL-16 `expire:` (Tasks 3 and 4), MBR-3 (Task 5), MBR-4 (Tasks 4 and 7), MBR-5 (Task 4), MBR-7 (Task 6) and CFG-13 (Task 1).
- **Seam notes from #14:**
  - an offline member is now boxed (Decided 4);
  - a record-less claim is adopted, not replaced (Decided 3).
- **Seam notes from quick-mcp #113's final review:**
  - retake before take (Decided 7);
  - check the record before taking (Decided 7);
  - the expiry stores the id `send` returns (Decided 10).

## Questions for Dr K

1. **Replying over MCP.** `check_inbox` only reads. A member with no hooks and no shell can't reply. Should a `reply` MCP tool come with #15, or later?
2. **The pin.** Task 9 waits for kubed-mcp 0.11. The #15 PR can't merge into `issue-9` before then.
