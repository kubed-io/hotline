# `join` and `leave` over MCP Implementation Plan (#102)

> **History.** Proposed; not built. Planned on 2026-12-10 on the branch `issue-102`, cut from the
> family branch `issue-83` (= `main` 9f142b9: Hotline 0.3.0 plus #99). #100 (PR #104, open to
> `main`) is not in this base. The wiki submodule is on its branch `issue-102`, cut from wiki
> master. Nothing is pushed.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://superpowers/subagent-driven-development/SKILL.md (recommended) or skill://superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- Hotline's MCP surface gains `join` and `leave`, which the Claude Code `hotline` plugin
  (kubed-io/talent-show `plugins/hotline`, session cluster-30) calls from its hooks.
  - Both are listed normally, hidden by the plugin, and never named in the instructions or the
    skill.
- After `join`, the chat reads its own inbox and sends as itself with no headers added.
- `leave` puts it offline at once and keeps its record.
- Every proven call renews the presence.
- The record lives `members.record_ttl` (7 days) from its last write.

**Architecture:**
- **There is no connection to bind** (Found 1 to 4). Claude Code 2.1.332, agentgateway 1.8 and
  Hotline all speak MCP 2026-07-28, which has no session: every request stands alone. So the
  member is proven on each request, by what that request carries:
  - **a tool call** by a `member_id` argument;
  - **an inbox read** by a one-use read address, `a2a://inbox/_next/<grant>`. `join` returns the
    first one, and each read returns the next.
- **`member_id` is already the credential.** A registration by `member_id` re-proves a
  self-registered member without a token (MBR-1, MBR-8, `members.py:263-388`). Proving a tool call
  by it adds no new power.
  - Tool arguments are not traced (Found 5).
  - A resource URI is traced, so a read carries a secret that its own read spends.
- **Renewal** happens where the proof is checked: `HotlineVisibility._identify` and the grant's
  redemption. It writes the presence at most once a minute.
- **`record_ttl`** replaces `max(ttl, join_ttl) + message_ttl` as the record's lifetime, and mail
  follows it unless `message_ttl` is set.
- **New code stays out of #100's files** where it can: the tools are a new module,
  `mcp/membership.py`. Nothing changes in `tools.py`, `hub.py` or `views.py`.

**Tech Stack:** Python 3.11 floor; kubed-mcp 0.12 (`QuickMCP.tool`, the `a2a://` library's
`@item`/`@special`); FastMCP 4.2.8 through `kubed.mcp`; pytest. Tests use `fastmcp.Client`, which
negotiates 2026-07-28 by default (so they exercise the sessionless path), and `tests/served.py`'s
`serving`.

**Spec:** #102's body and its five comments (settled with Dr K, 2026-12-10), and this plan's
Decided. Task 1 writes the rows as *(proposed)* in `wiki/superpowers/specs/`:
- `members.md`: MBR-1, MBR-2, MBR-10 (rewritten), MBR-17, MBR-22, and the new MBR-24 (`join`),
  MBR-25 (`leave`) and MBR-26 (proof per request and renewal);
- `mcp-surface.md`: MCP-1, MCP-2, MCP-3, MCP-4, MCP-6, MCP-19, MCP-20, MCP-21, MCP-32, MCP-34,
  and the new MCP-36 (the read address);
- `config.md`: CFG-13;
- `state.md`: the keys table;
- `mail.md`: MAIL-4 and MAIL-5.

---

## Design

### Found (read 2026-12-10 in this worktree and the pod; FastMCP 4.2.8, mcp 2.3.0, kubed-mcp 0.12.0)

1. **The live Hotline answers MCP 2026-07-28 with no session.**
   - `server/discover` sent to `http://hotline.flow:8000/mcp` with a full 2026-07-28 `_meta`
     answered `200`, `supportedVersions: ["2026-07-28"]`, and no `Mcp-Session-Id`.
   - A 2026-07-28 `tools/list` answered `200` with no `Mcp-Session-Id` either.
   - Only a legacy `initialize` (2025-11-25) got one.
2. **Claude Code 2.1.332 opens with 2026-07-28.** It sends `server/discover` first (`mcp-protocol-version:
   2026-07-28`, clientInfo in `_meta`) and falls back to `initialize` only when that is refused.
   This was captured 2026-12-08 in the scratchpad's `clientinfo/caps/claude-http.jsonl`.
   - No request carried a session id, a chat id or anything else per chat: only `user-agent`,
     `mcp-method` and `mcp-protocol-version`.
3. **agentgateway 1.8 passes 2026-07-28 through by default.** Its docs (*MCP spec compatibility*,
   1.8.x) say: "Newer client to newer server: the `server/discover` request is forwarded and
   answered directly". `sessionRouting` applies only to session-based servers.
   - The deployed backend has one target, `hl` (`/projects/cluster/ai/mcp/hotline/gateway.yaml`).
     So `https://mcp.kellyferrone.com/hotline/mcp` is sessionless end to end too.
   - This is not verified live: the route needs OAuth.
4. **FastMCP says so too.** `Context.session_id`: "On 2026-07-28 connections … every request is
   its own connection and gets a new identifier, so it can't be used to share data between tool
   calls" (`fastmcp/server/context.py:729-737`). `fastmcp/server/sessions.py:1-34`'s
   `get_session` needs a minted id passed back by the agent, isolated by an auth principal that
   Hotline has none of.
   - **So "bound per MCP session" can't exist on this path.** There is nothing to survive a
     reconnect, an OAuth refresh or agentgateway's handling.
5. **What is traced.** FastMCP's server spans set `mcp.resource.uri` to the read's full URI
   (`fastmcp/server/telemetry.py:232-233`), and no tool argument.
   - So a secret in a resource address reaches Tempo.
   - A secret in a tool argument doesn't. Hotline's own logs name ids only (AGENTS.md).
6. **What the plugin can send** (talent-show-hotline `plugins/hotline/hooks/`, and kubed-harness
   `references/hooks.md:146-150`):
   - `$.tool.call({tool, ...args})` sends any arguments to a listed MCP tool.
   - `$.tool.call({tool: 'ReadMcpResourceTool', server, uri})` sends a URI and nothing else.
   - `$.mcp.call` reaches the plugin's own servers only.
   - The plugin joins at every prompt (`register.ts:140-150`), serialises its inbox reads
     (`register.ts:191-200`), and on a plain miss joins again and reads once more
     (`register.ts:167-189`).
   - It sends `labels: {session: <session_id>}` (`hotline.ts:50-57`).
7. **`member_id` is a credential today, and labels are public.**
   - A registration by `member_id` reuses the member's key and name and mints a new token, with no
     proof (`members.py:263-388`, MBR-1, MBR-8).
   - Labels show in `GET /agents`, in `a2a://agents` rows and in the card (MBR-18).
   - So the plugin's `session` label publishes a credential: anyone who reads the directory can
     join as that chat and read its mail. `member_id` itself is never shown (no view names it).
8. **Today's proof** (`mcp/visibility.py:211-245`, `:310-359`; `caller.py:59-62`, `:299-319`):
   - `_identify` resolves `Hotline-Member-Key` and `-Token` through `Members.identify`
     (`members.py:468-478`), and `_bind_member` puts the address in `BOUND_MEMBER` and the key in
     `BOUND_KEY` on the ASGI scope.
   - `inbox_key` (`library.py:172-186`) reads `bound_key()`, else proves the headers through
     `Mail.prove`.
   - A tool call is strict: a bad proof is refused. A read misses plainly.
   - No proof renews the presence today.
9. **`Members`** (`hub/members.py`):
   - `register` (`:99-119`) and `_register_once` (`:263-388`) are MBR-1 as built.
   - `leave` (`:547-574`) sets `left`, drops the presence, refreshes the claims and calls
     `Wakes.absent`, which runs #65's ack-on-leave (`_release_next`) and the wake.
   - A record that has left still takes mail: `box_for` (`:608-635`) never reads `left`.
   - A re-registration by the same `member_id` clears `left` (`:351`).
   - `heartbeat` (`:480-545`) is the renewal's model: `set_presence`, then `Wakes.present`.
10. **Lifetimes.**
    - `MemberRecords._record_ttl` (`member_records.py:92-95`) is `max(ttl, join_ttl) + message_ttl`.
      It times the record, its name and id claims (`_renew`, `:203-209`) and the roster index
      (`:226`, `:417`).
    - `message_ttl` times the box (`mail.py:221`), the wake and `idx:wakes`
      (`member_records.py:460`, `:484`) and an open name's claim (`:300`, `:320`).
    - Tests that rely on today's formula: `test_members_records.py:57` (expects 10) and
      `:270`, and `test_members.py:287`, `:318`, `:413`, `:987` and `:1226`.
11. **Listing** (`visibility.py:68-85`, `:259-287`).
    - `directory` lists every registered tool, so `join` and `leave` show with no change.
    - `agents` rebuilds the list (agent tools plus `RESOURCE_TOOLS`), so it needs them added.
    - `off` lists nothing.
    - Claude Code can call only a listed tool, so under `Hotline-Tools: off` the plugin can't
      join (Question 6).
12. **`members.namespaces`** is not read by a registration. It sets a namespace's `mailbox` and
    `wake` only (`config.py:157-232`; `members.py:614-651`). `join` needs no listed namespace.
    - The deployed config (`/projects/cluster/ai/mcp/hotline/config.yaml`) has no `members`
      section and runs `store.engine: memory`, so members end with the pod.
13. **The instructions and the skill name neither tool today**
    (`grep -i 'join\|leave' kubed/hotline/mcp/instructions.py kubed/hotline/plugin/skills/hotline/SKILL.md`
    is empty).
14. **#100's shared files** (PR #104's diff):
    - `visibility.py`: `_directory` and the `agents` branch of `on_list_tools` gain
      `TASK_TOOLS`;
    - `components.py`: `McpComponent.register` adds `TaskCancels`, and `TasksComponent` takes
      `execution_ttl`;
    - `config.py`: `HubSettings.input_timeout`;
    - `tools.py`: `TOOLS` gains `cancel_task`, so `REGISTERED` changes;
    - `generated/`, the wiki's `Tools`/`Configuration` pages, `mcp-surface.md` (MCP-3, MCP-4,
      MCP-6, MCP-20, MCP-21), `CHANGELOG.md`, `AGENTS.md` and `tests/test_visibility.py`.
15. **Baseline** (memory engine, no Redis host, this worktree): `2412 passed, 1418 skipped in
    142s`. Re-run on the shared Redis before Task 1.

### Decided

1. **`join(namespace, member_id, name?, title?, labels?, accepts?)`** (MBR-24).
   - It is `Members.register(tenant, Registration(member_id=, harness=, namespace=, alias=name,
     title=, labels=, accepts=","-joined))`, in the request's tenant.
   - `harness` is `member_id`'s part before the first `:`. A `member_id` with no `:`, an empty id
     part, or a harness that isn't `HARNESS` is refused:
     `member_id is <harness>:<session id>, the harness a lowercase slug`.
   - It is idempotent per `member_id`: the same key and name. Each join mints a new token, which
     ends every read address an earlier join gave (Decided 4).
   - **Refusals,** as tool errors, through `refusals()`:
     - an explicit `name` held by another member: `that name is taken`;
     - a configured agent's name: `that name belongs to a configured agent`;
     - a `member_id` bound to a joined member: `BOUND`;
     - a bad label, title or `accepts`: `Registration`'s fixed texts.
   - **It answers** `MembershipView {namespace, name, address, member_key, presence: "online",
     next}`.
     - `address` is `<namespace>/<name>`.
     - `next` is the first read address, written with the request's prefix (`hints.written`,
       GW-11).
     - No token.
   - **Annotations:** readOnly false, destructive false, idempotent true, openWorld false. No task
     support.
2. **`leave(member_id)`** (MBR-25) ends the presence now and keeps the record.
   - It is `Members.leave` without a token, found by `member_id`.
   - An unknown `member_id` is the tool error `no such member`.
   - A second leave answers the same view and changes nothing.
   - It answers `MembershipView` with `presence: "offline"` and `next: null`.
   - Annotations as `join`'s.
   - What `leave` already does stays: #65's ack-on-leave, the wake rules, and mail still accepted
     (Found 9).
   - A tool call or read from a member that has left is refused or misses until it joins again.
3. **A tool call is proven by `member_id`** (MBR-26).
   - `HotlineVisibility.on_call_tool` takes a `member_id` argument out of a call to any tool other
     than `join` and `leave`, before `_rewrite`. That covers `send_message`, agent tools and
     kubed-mcp's resource tools.
   - When the request carries no member headers, it proves the argument:
     `Members.prove(tenant, member_id=)`.
   - The proven member is bound exactly as a header proof is (`_bind_member(address, key=)`), so
     `caller.bound` is true and a nested `read_resource` of the inbox reads its box.
   - Headers win over the argument.
   - A `member_id` that names no member, or one that has left, is refused as MCP-34 refuses a bad
     header proof: `no such member`, `the member has left`.
   - No tool's schema declares the argument, and no text a model reads names it.
4. **An inbox read is proven by a one-use read address** (MCP-36): `a2a://inbox/_next/<grant>`.
   - `<grant>` is `nxt_` plus `secrets.token_hex(16)`.
   - **The store keeps** `t:<tenant>:grant:<sha256 hex of grant>` →
     `{member_key, token_hash}`, for `members.record_ttl`.
   - **A read takes the entry** with a compare-and-delete, then checks:
     - the record exists;
     - it hasn't left;
     - its `token_hash` is the entry's. So a later join ends every older address.
   - **It then** renews the presence, mints the next grant, and answers `_next`'s JSON with `next`
     set to the new address.
     - It reads as `<key>:next` (MCP-32), so the ack rules are unchanged.
   - **Anything else is the plain miss:** a malformed grant (no store call), a spent, unknown or
     stale one, a left member, another tenant's.
   - **A failure after the take** follows MCP-32. The grant is spent and the next one may be lost,
     so the client's next read misses and it joins again.
   - **The headers' `_next` answer gains `next` too:** `a2a://inbox/_next`, so every reader can
     follow `next`.
5. **Renewal** (MBR-26).
   - It happens on every proof that succeeds: `_identify` (headers on any MCP request, or Decided
     3's argument) and Decided 4's redemption.
   - `Members.renew(record)` writes the presence only when it is absent or its `at` is at least
     `RENEW_EVERY = 60` seconds old and held by the record's token. It calls `Wakes.present` only
     when it wrote.
   - It never raises (cancellation aside): one WARNING naming the type.
   - It never writes the record, so an idle chat's record lives `record_ttl` from its last join.
     The HTTP routes are unchanged (MBR-8: a take renews nothing).
6. **`members.record_ttl`**: `604800`, `gt=0`, `>= max(ttl, join_ttl)`
   (`record_ttl must be at least ttl and join_ttl`).
   - `MemberRecords._record_ttl` returns it.
   - **Mail follows it** (Question 2): `message_ttl` becomes `int | None = None`, `gt=0`, at most
     `record_ttl` (`message_ttl must be at most record_ttl`).
   - `MembersSettings.mail_ttl` (`message_ttl` or `record_ttl`) replaces every reader of
     `message_ttl` (Found 10).
7. **Listing.** `MEMBER_TOOLS = ("join", "leave")` in `membership.py`.
   - The `agents` mode appends them as it appends `RESOURCE_TOOLS`. `directory` lists them already;
     `off` lists nothing.
   - `REGISTERED` includes them.
   - The instructions and the skill never name them; a test holds that.
8. **Where the code goes.**
   - `kubed/hotline/mcp/membership.py`: `join`, `leave`, `MembershipView`, `MEMBER_TOOLS` and
     `register(mcp)`, called from `McpComponent.register`.
   - `Members`: `prove`, `leave_member`, `renew`, `grant` and `redeem`.
   - `MemberRecords`: `grant_key`, `put_grant`, `take_grant` and `renew_presence`.
   - `Mail.redeem` for the library, so `A2ALibrary`'s constructor is unchanged.

### Not in scope

- The plugin itself (talent-show), and the cluster deploy (`ai/mcp/hotline/config.yaml`, below).
- Taking over the name of a member that has left (Question 5).
- A2A for members (#21) and the hooks' MBR-8 rows, which stay as built.

### For the deploy step (kubed-io/cluster, not this plan)

- `members.namespaces` with `- name: cluster` (Found 12: not needed to join; it sets that
  namespace's mailbox and wake, Question 8).
- Hotline 0.4 (or the release carrying #102).
- `store.engine: memory` means a restart loses every member and its mail; the plugin re-joins as a
  new key (Question 9).

## Global Constraints

- Python 3.11 floor; MCP symbols through `kubed.mcp`. Tests may import `fastmcp.Client`.
- Front doors hold no rules:
  - `membership.py` translates;
  - `Members` decides `member_id`'s shape, the proof, the grant and renewal;
  - `HotlineVisibility` only takes the argument out and calls `Members.prove`.
- Every member key is built in `hub/member_records.py`, with its tenant first: the new `grant_key`
  is `t:<tenant>:grant:<sha256>`.
- A grant and a token are stored only as SHA-256. Neither, nor a `member_id`, appears in a log, a
  refusal, a view or `repr`. `MembershipView` holds no token.
- Every address in a tool result goes through `hints.written` (GW-11).
- The instructions (MCP-20) and the `hotline` skill (MCP-21) never name `join`, `leave` or the
  `member_id` argument.
- **Exact texts:**
  - `member_id is <harness>:<session id>, the harness a lowercase slug`;
  - `record_ttl must be at least ttl and join_ttl`;
  - `message_ttl must be at most record_ttl`;
  - the existing `that name is taken`, `no such member` and `the member has left`.
- **Values:** `record_ttl` 604800; `RENEW_EVERY` 60; grant `nxt_` plus 32 hex digits.
- Tests take `engine` and go through `serving` over MCP (`served.mcp()`, 2026-07-28, and
  `mode="legacy"` where a test says so). A race on a record takes `racy`. Never flush Redis; print
  no secrets.
- A config or tool change regenerates `generated/` and the wiki pages in the same task.
- Wiki commits come before their pointer. Every commit is signed (`-S`) and stages exact paths.

## Review Focus

1. **Two chats behind one connection config** (the same headers, the same URL): each reads only its
   own box, and an address or `member_id` of one never reads the other's (Task 6).
2. **A read address used twice** (a retry, or a copy from a trace) is the plain miss the second
   time, and the first read's message is still acked by the next good read (Task 6).
3. **A join while an older address is unread:** the older one misses, and the new chain reads on
   (Task 6).
4. **A `member_id` argument on a call that also carries member headers:** the headers decide, and
   the argument never reaches `send_message`'s validation (Task 5).
5. **Renewal under load:** many calls within a minute write the presence once and arm one lapse
   timer. A renewal whose store write fails never fails the call (Task 5).

---

### Task 1: The spec rows, *(proposed)*, on wiki `issue-102`

**Files:**
- Modify: `wiki/superpowers/specs/members.md`, `mcp-surface.md`, `config.md`, `state.md`,
  `mail.md`

- [ ] **Step 1: `members.md`**, each changed or new row marked *(proposed)*:
  - **MBR-1:** a session joins over MCP too (MBR-24). Its `member_id` must be
    `<harness>:<session id>`. `member_id` is the session's credential, never shown, never a label.
  - **MBR-2:** the record lives `members.record_ttl` (7 days) from its last write; presence as
    before, renewed by every proven MCP call (MBR-26).
  - **MBR-10, rewritten:**
    - The plugin adds one tool, a wrapped `send_message` that passes the chat's `member_id`.
    - It registers through `join` at each prompt, reads its mail by following `next` (MCP-36),
      and calls `leave` from SessionEnd.
    - It hides `join` and `leave` with `tool.offer`, and needs the `directory` or `agents` mode.
    - It never runs beside `hotline hook claude` for the same session: both would register the
      session and split its mail.
  - **MBR-17 and MBR-22:** a member that has left keeps its record for `record_ttl`, mail is still
    accepted, and a join by its `member_id` revives it.
  - **New MBR-24 (`join`):** Decided 1.
  - **New MBR-25 (`leave`):** Decided 2.
  - **New MBR-26 (proof per request):** Decided 3 and 5, and Found 1 to 4 in one sentence: there
    is no MCP session to bind.
- [ ] **Step 2: `mcp-surface.md`:**
  - **MCP-1:** drop the *(proposed)* `member_id` value of `Hotline-Agent`.
  - **MCP-2:** a tool call's `member_id` argument is a proof, as the key and token are, and never a
    claim.
  - **MCP-3:** the tools are `send_message`, `join` and `leave`.
  - **MCP-4:** the `agents` mode lists `join` and `leave`, and `off` lists nothing, so a Claude
    Code plugin uses `directory` or `agents`.
  - **MCP-6:** add `join | false | false | true | false` and `leave | false | false | true | false`.
  - **MCP-19:** a table row for `a2a://inbox/_next/{grant}`.
  - **MCP-20 and MCP-21:** never name `join`, `leave` or `member_id`.
  - **MCP-32:** the answer gains `next`.
  - **MCP-34:** the proofs are the headers, a tool call's `member_id`, or a read address; each
    renews (MBR-26).
  - **New MCP-36:** Decided 4.
- [ ] **Step 3: the others.**
  - **`config.md` CFG-13:** a `record_ttl` row (`int`, seconds, `>= max(ttl, join_ttl)`, `604800`,
    `MEMBERS_RECORD_TTL`, `--members-record-ttl`). `message_ttl` becomes optional, defaulting to
    `record_ttl`, at most `record_ttl`.
  - **`state.md`:**
    - the member, name and index rows live `members.record_ttl`;
    - the box, wake and `idx:wakes` rows live `members.message_ttl`, else `record_ttl`;
    - a new row, `t:<tenant>:grant:<sha256>`: a read address, `{member_key, token_hash}`, living
      `record_ttl` and deleted by its read.
  - **`mail.md`:** MAIL-4 and MAIL-5's "12 hours" becomes "`record_ttl` unless `message_ttl` is
    set".
- [ ] **Step 4: Commit, wiki first.**

```bash
git -C wiki add superpowers/specs/members.md superpowers/specs/mcp-surface.md \
  superpowers/specs/config.md superpowers/specs/state.md superpowers/specs/mail.md
git -C wiki commit -S -m "docs: #102's rows, proposed: join, leave, proof per request, record_ttl (#102)"
git add wiki
git commit -S -m "docs: #102's spec rows, proposed (#102)"
```

### Task 2: `members.record_ttl`, and mail that follows it

**Files:**
- Modify: `kubed/hotline/config.py` (`MembersSettings`), `kubed/hotline/hub/member_records.py`,
  `kubed/hotline/hub/mail.py`, `examples/config.yaml` only if it sets `message_ttl`, `generated/*`,
  wiki `Configuration.md`
- Test: `tests/test_config.py`, `tests/test_members_records.py`; sweep Found 10's tests

**Interfaces:**
- Produces: `MembersSettings.record_ttl: int`; `MembersSettings.message_ttl: int | None`; the
  property `MembersSettings.mail_ttl -> int`.

- [ ] **Step 1: Write the failing tests.**

```python
# tests/test_config.py
def test_record_ttl_defaults_to_a_week() -> None:
    assert MembersSettings().record_ttl == 604800

def test_mail_follows_the_record_unless_set() -> None:
    assert MembersSettings(record_ttl=86400).mail_ttl == 86400
    assert MembersSettings(record_ttl=86400, message_ttl=3600).mail_ttl == 3600

def test_a_record_outlives_its_presence() -> None:
    with pytest.raises(ValidationError, match="record_ttl must be at least ttl and join_ttl"):
        MembersSettings(record_ttl=600, join_ttl=3600)

def test_mail_never_outlives_the_record() -> None:
    with pytest.raises(ValidationError, match="message_ttl must be at most record_ttl"):
        MembersSettings(record_ttl=3600, message_ttl=7200)
```

```python
# tests/test_members_records.py: test_write_get_and_ttl, reworked
app = state(members={"ttl": 5, "join_ttl": 7, "record_ttl": 11})
...
assert seen == [(member_key_of(DEFAULT_TENANT, m.member_key), 11)]
```

- [ ] **Step 2: Run.** Run: `pytest tests/test_config.py -k "record_ttl or mail_ or record_outlives
  or outlives_the_record" tests/test_members_records.py::test_write_get_and_ttl -v`. Expected:
  FAIL (no field; the TTL is 10).
- [ ] **Step 3: Implement.**
  - **The fields:**
    - `record_ttl = Item(604800, gt=0, doc="Seconds a member's record lives after its last write:
      an idle open chat stays addressable this long.", env="MEMBERS_RECORD_TTL",
      arg="--members-record-ttl")`;
    - `message_ttl = Item(None, gt=0, doc="Seconds a member's box lives after its latest message;
      unset, record_ttl.", …)`.
  - **One after-validator per rule**, quoting no value.
  - **The readers:** `_record_ttl` returns `record_ttl`, and every `message_ttl` reader in Found 10
    reads `mail_ttl`.
  - **The sweep:** Found 10's tests that expect a record to expire set `record_ttl` (for example
    `{"ttl": 1, "join_ttl": 1, "record_ttl": 2, "message_ttl": 1}`), so each still tests what it
    did.
  - **Regenerate:** `python -m kubed.mcp.generate kubed.hotline.main:create_app --write`, then
    `python scripts/generate_wiki.py`.
- [ ] **Step 4: Run.** Run: `pytest tests/test_config.py tests/test_members_records.py
  tests/test_members.py tests/test_mail.py tests/test_mail_e2e.py tests/test_tenants_e2e.py -q`,
  and both generators' `--check`. Expected: PASS, exit 0.
- [ ] **Step 5: Commit**

```bash
git -C wiki add Configuration.md && git -C wiki commit -S -m "docs: members.record_ttl (#102)"
git add kubed/hotline/config.py kubed/hotline/hub/member_records.py kubed/hotline/hub/mail.py \
  generated tests/test_config.py tests/test_members_records.py tests/test_members.py \
  tests/test_mail.py tests/test_mail_e2e.py tests/test_tenants_e2e.py wiki
git commit -S -m "feat: members.record_ttl, and mail that follows it (#102)"
```

### Task 3: `join`

**Files:**
- Create: `kubed/hotline/mcp/membership.py`
- Modify: `kubed/hotline/components.py` (`McpComponent.register`: `membership.register(mcp)` after
  `tools.register(mcp)`), `kubed/hotline/mcp/visibility.py` (`REGISTERED`; the `agents` branch
  appends `MEMBER_TOOLS`), `kubed/hotline/hub/members.py` (`harness_of`), `generated/*`, wiki
  `Tools.md`
- Test: `tests/test_join_e2e.py` (new; the module header as `test_mail_e2e.py`'s, with a `build`
  like it)

**Interfaces:**
- Produces:
  - `MEMBER_TOOLS = ("join", "leave")`;
  - `MembershipView(BaseModel)` `{namespace: str, name: str, address: str, member_key: str,
    presence: Literal["online", "offline"], next: str | None}`;
  - `async def join(namespace: str, member_id: str, name: str | None = None, title: str = "",
    labels: dict[str, str] | None = None, accepts: list[str] | None = None,
    members: Inject[Members], caller: Inject[Caller]) -> MembershipView`;
  - `Members.harness_of(member_id: str) -> str` (raises `InvalidRequest` with Decided 1's text).
- Consumes: `Members.register`, `refusals()`, `hints.written`.

- [ ] **Step 1: Write the failing tests** (each `async def …(engine)`, through
  `serving(build(engine), OpenAIMock())` and `served.mcp()`):

```python
async def test_join_registers_the_session_and_says_who_it_is(engine) -> None:
    got = await join(client, namespace="cluster", member_id="claude:s-1", name="cluster-30")
    assert got | {"member_key": "k", "next": "n"} == {
        "namespace": "cluster", "name": "cluster-30", "address": "cluster/cluster-30",
        "member_key": "k", "presence": "online", "next": "n"}
    assert re.fullmatch(r"mbr_[0-9a-f]{32}", got["member_key"])
    assert re.fullmatch(r"a2a://inbox/_next/nxt_[0-9a-f]{32}", got["next"])
    assert "member_token" not in got

async def test_join_is_idempotent_per_member_id(engine) -> None:
    a = await join(client, namespace="cluster", member_id="claude:s-1", title="Fix the docs")
    b = await join(client, namespace="cluster", member_id="claude:s-1", title="Fix the docs")
    assert (a["member_key"], a["address"]) == (b["member_key"], b["address"])

async def test_a_held_name_is_refused_and_a_derived_one_is_suffixed(engine) -> None:
    await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
    with pytest.raises(ToolError, match="that name is taken"):
        await join(client, namespace="cluster", member_id="claude:s-2", name="docs")
    other = await join(client, namespace="cluster", member_id="claude:s-3", title="Docs")
    assert other["name"].startswith("docs-") and len(other["name"]) == len("docs-") + 4

@pytest.mark.parametrize("bad", ["s-1", ":s-1", "claude:", "Claude:s-1"])
async def test_a_member_id_without_a_harness_is_refused(engine, bad) -> None:
    with pytest.raises(ToolError, match=r"^member_id is <harness>:<session id>, "):
        await join(client, namespace="cluster", member_id=bad)

async def test_join_and_leave_are_listed_and_the_instructions_name_neither(engine) -> None:
    for mode in ("directory", "agents"):
        names = {t.name for t in await served_client(mode).list_tools()}
        assert {"join", "leave"} <= names
    text = (await client.initialize_result()).instructions + skill_text
    assert not re.search(r"\b(join|leave|member_id)\b", text)
```

`join(client, **arguments)` is a test helper: `(await client.call_tool("join", arguments,
raise_on_error=True)).structured_content`. Match the instructions as the client receives them,
and the skill's `SKILL.md` text as `test_resources_e2e.py` reads it.

- [ ] **Step 2: Run.** Run: `pytest tests/test_join_e2e.py -v`. Expected: FAIL (`Unknown tool:
  'join'`).
- [ ] **Step 3: Implement** Decided 1, 7 and 8.
  - `join` builds the `Registration` with `harness=Members.harness_of(member_id)`, inside
    `with refusals():`.
  - `next` is `hints.written(f"a2a://inbox/_next/{grant}")`. Until Task 6 the grant comes from a
    stub `Members.grant(record)` that raises `NotImplementedError("MCP-36: kubed-io/hotline#102")`;
    the first test's `next` assertion is marked `xfail(strict=True)` until Task 6.
  - Annotations as Decided 1. Regenerate `generated/` and the wiki.
- [ ] **Step 4: Run.** Run: `pytest tests/test_join_e2e.py tests/test_visibility.py tests/test_wiki.py -q`. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git -C wiki add Tools.md && git -C wiki commit -S -m "docs: the join tool (#102)"
git add kubed/hotline/mcp/membership.py kubed/hotline/components.py \
  kubed/hotline/mcp/visibility.py kubed/hotline/hub/members.py generated \
  tests/test_join_e2e.py wiki
git commit -S -m "feat: join over MCP (#102)"
```

### Task 4: `leave`

**Files:**
- Modify: `kubed/hotline/mcp/membership.py`, `kubed/hotline/hub/members.py`, `generated/*`, wiki
  `Tools.md`
- Test: `tests/test_join_e2e.py`

**Interfaces:**
- Produces: `async def leave(member_id: str, members: Inject[Members], caller: Inject[Caller]) ->
  MembershipView`; `Members.leave_member(tenant: str, member_id: str) -> MemberRecord`, which
  raises `MemberNotFound("no such member")`.
- Consumes: Task 3's `MembershipView`; `Members.leave`'s body, factored into
  `_leave(record: MemberRecord) -> MemberRecord | None`, which `leave` and `leave_member` share.

- [ ] **Step 1: Write the failing tests.**

```python
async def test_leave_is_offline_now_and_keeps_the_record(engine) -> None:
    got = await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
    left = await call(client, "leave", member_id="claude:s-1")
    assert left == {**got, "presence": "offline", "next": None}
    row = agents_row(await read(client, "a2a://agents/_index.json"), "cluster/docs")
    assert row["status"] == "offline"
    sent = await call(client, "send_message", to="cluster/docs", message="hi", wait_seconds=0)
    assert sent["state"] == "submitted"               # mail still accepted

async def test_leave_acks_what_next_gave_and_wakes_for_the_rest(engine) -> None:
    # two messages, one read through got["next"], then leave: the read one is acked,
    # the other stays and the box's wake is pending (MAIL-7, #65)

async def test_leaving_twice_changes_nothing(engine) -> None:
    ...
    assert await call(client, "leave", member_id="claude:s-1") == left

async def test_leave_of_no_member_is_refused(engine) -> None:
    with pytest.raises(ToolError, match="^no such member$"):
        await call(client, "leave", member_id="claude:never")

async def test_a_join_after_leave_revives_the_same_member(engine) -> None:
    a = await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
    await call(client, "leave", member_id="claude:s-1")
    b = await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
    assert (b["member_key"], b["presence"]) == (a["member_key"], "online")
```

- [ ] **Step 2: Run.** Run: `pytest tests/test_join_e2e.py -k leave -v`. Expected: FAIL
  (`Unknown tool: 'leave'`).
- [ ] **Step 3: Implement** Decided 2.
  - `leave_member` resolves the key with `MemberRecords.key_of_member_id`. No claim, or no record,
    is `MemberNotFound`.
  - A record that has already left is returned as it is.
  - Regenerate.
- [ ] **Step 4: Run.** Run: `pytest tests/test_join_e2e.py tests/test_members.py -q`. Expected:
  PASS.
- [ ] **Step 5: Commit** (wiki `Tools.md` first, then `membership.py`, `members.py`, `generated`,
  the test, `wiki`): `feat: leave over MCP: offline now, the record kept (#102)`.

### Task 5: A tool call proven by `member_id`, and renewal

**Files:**
- Modify: `kubed/hotline/mcp/visibility.py` (`on_call_tool`, `_identify`),
  `kubed/hotline/hub/members.py`, `kubed/hotline/hub/member_records.py`
- Test: `tests/test_join_e2e.py`, `tests/test_members_records.py`

**Interfaces:**
- Produces:
  - `Members.prove(tenant: str, *, key: str | None = None, token: str | None = None, member_id:
    str | None = None) -> MemberRecord`, which raises as `identify` does and renews;
  - `Members.renew(record: MemberRecord) -> None`;
  - `MemberRecords.renew_presence(tenant: str, key: str, token_hash: str, ttl: int, every: int) ->
    bool`, which writes only when the presence is absent, or is held by `token_hash` and `at` is
    `every` seconds old or more;
  - `members.RENEW_EVERY = 60`.
- Consumes: Task 3's `MEMBER_TOOLS`.

- [ ] **Step 1: Write the failing tests.**

```python
async def test_a_send_with_member_id_goes_out_as_the_member(engine) -> None:
    await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
    await join(client, namespace="cluster", member_id="claude:s-2", name="ops")
    await call(client, "send_message", to="cluster/ops", message="hi", wait_seconds=0,
               member_id="claude:s-1")
    got = await read_chain(client, ops["next"])          # Task 6's helper; Task 5 reads by headers
    assert got["message"]["from"] == "cluster/docs"

async def test_a_send_without_member_id_is_the_connection_caller(engine) -> None:
    # same send with no member_id: "from" is "anonymous"

async def test_an_unknown_or_left_member_id_is_refused(engine) -> None:
    with pytest.raises(ToolError, match="^no such member$"):
        await call(client, "send_message", to="cluster/ops", message="x", member_id="claude:no")
    await call(client, "leave", member_id="claude:s-1")
    with pytest.raises(ToolError, match="^the member has left$"):
        await call(client, "send_message", to="cluster/ops", message="x", member_id="claude:s-1")

async def test_headers_win_over_a_member_id_argument(engine) -> None:
    # headers of member A, argument naming B: "from" is A's address; no validation error

async def test_a_proven_call_revives_a_lapsed_presence(engine) -> None:
    app = build(engine, {"ttl": 1, "join_ttl": 1, "record_ttl": 60})
    # join, wait for "offline" in a2a://agents, call send_message with member_id: "online"

async def test_renewal_writes_once_a_minute(engine) -> None:
    # spy on MemberRecords.renew_presence's store write: 5 calls in a row write once

async def test_a_renewal_that_fails_never_fails_the_call(engine, caplog) -> None:
    # renew_presence raising StoreUnavailable: the send still answers; one WARNING by type
```

For path A, the same `test_a_send_with_member_id_goes_out_as_the_member` runs with
`call_tool_task`: the worker's carried member is the proven one.

- [ ] **Step 2: Run.** Run: `pytest tests/test_join_e2e.py -k "member_id or renew or revives or
  headers_win" -v`. Expected: FAIL (`send_message` refuses the unexpected `member_id`).
- [ ] **Step 3: Implement** Decided 3 and 5.
  - `on_call_tool` pops `member_id` from a copy of the arguments, for a name not in
    `MEMBER_TOOLS`, before `_identify`.
  - It passes the popped value to `_identify(member_id=)`, which uses it only when
    `member_of() == (None, None)`.
  - `_identify` calls `Members.prove` in place of `identify`, and binds `record.member_key`.
- [ ] **Step 4: Run.** Run: `pytest tests/test_join_e2e.py tests/test_visibility.py
  tests/test_member_send.py tests/test_inbox.py tests/test_caller_address.py -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: a call proves its member by member_id, and renews it (#102)`.

### Task 6: The one-use read address

**Files:**
- Modify: `kubed/hotline/hub/members.py` (`grant`, `redeem`), `kubed/hotline/hub/member_records.py`
  (`grant_key`, `put_grant`, `take_grant`), `kubed/hotline/hub/mail.py` (`redeem`),
  `kubed/hotline/mcp/library.py` (the `inbox/_next/{grant}` read; `next` in `_next`'s answer)
- Test: `tests/test_join_e2e.py`, `tests/test_inbox.py` (`next` on the headers' read),
  `tests/test_members_records.py` (the race)

**Interfaces:**
- Produces:
  - `Members.grant(record: MemberRecord) -> str`;
  - `Members.redeem(tenant: str, grant: str) -> MemberRecord`, which raises `MemberNotFound` and
    renews;
  - `Mail.redeem(tenant: str, grant: str) -> tuple[str, str]` (the key, the next grant);
  - `MemberRecords.grant_key(tenant: str, grant: str) -> str`;
  - `GRANT = re.compile(r"nxt_[0-9a-f]{32}")`.
- Consumes: Task 3's `join` (its `next`), and Task 5's `renew`.

- [ ] **Step 1: Write the failing tests.**

```python
async def read_chain(client, uri) -> dict: ...   # ReadMcpResourceTool's read: JSON of uri

async def test_the_chain_reads_the_chats_own_mail(engine) -> None:
    a = await join(client, namespace="cluster", member_id="claude:a", name="a")
    b = await join(client, namespace="cluster", member_id="claude:b", name="b")
    await mail_to("cluster/a", "for a"); await mail_to("cluster/b", "for b")
    first = await read_chain(client, a["next"])
    assert first["message"]["text"] == "for a" and first["remaining"] == 0
    assert re.fullmatch(r"a2a://inbox/_next/nxt_[0-9a-f]{32}", first["next"])
    assert (await read_chain(client, first["next"]))["message"] is None

async def test_a_read_address_is_spent_by_its_read(engine) -> None:
    once = await read_chain(client, a["next"])
    with pytest.raises(McpError, match=r"^Resource not found"):
        await read_chain(client, a["next"])
    assert (await read_chain(client, once["next"]))["message"] is None   # the chain goes on

async def test_a_join_ends_the_older_addresses(engine) -> None:
    old = await join(...); new = await join(...)          # same member_id
    with pytest.raises(McpError, match=r"^Resource not found"):
        await read_chain(client, old["next"])
    assert (await read_chain(client, new["next"]))["message"] is not None

async def test_no_proof_is_never_another_chats_inbox(engine) -> None:
    for uri in ("a2a://inbox/_next", "a2a://inbox/_next/nxt_" + "0" * 32,
                "a2a://inbox/_next/bogus", f"a2a://inbox/_next/{left_member_grant}"):
        with pytest.raises(McpError, match=r"^Resource not found"):
            await read_chain(client, uri)

async def test_a_grant_is_stored_only_as_its_hash(engine) -> None:
    # the store holds t:default:grant:<sha256(grant)>, no key holds the grant itself,
    # and its TTL is record_ttl

async def test_a_read_renews_the_presence(engine) -> None: ...
```

```python
# tests/test_inbox.py
async def test_next_names_itself_as_next(mcp) -> None:
    assert (await read_next(client))["next"] == "a2a://inbox/_next"
```

```python
# tests/test_members_records.py: two redeems of one grant at once, under `racy`: one wins.
async def test_a_grant_is_redeemed_once(state, racy) -> None: ...
```

Each test runs on `engine`. `test_the_chain_reads_the_chats_own_mail` also runs behind a prefixed
request (as `test_prefix.py`'s), asserting that `next` carries the prefix as `uri` does.

- [ ] **Step 2: Run.** Run: `pytest tests/test_join_e2e.py -k "chain or spent or ends_the_older
  or never_another or hash or read_renews" tests/test_inbox.py::test_next_names_itself_as_next
  -v`. Expected: FAIL (`Resource not found`; `KeyError: 'next'`). Remove Task 3's `xfail`.
- [ ] **Step 3: Implement** Decided 4.
  - The item is `@item("inbox/_next/{grant}", name="Next message", mime_type=JSON)`.
    - If kubed-mcp 0.12 can't declare an item under a special's name, use the address
      `a2a://inbox/_grant/{grant}`, and say so in MCP-36.
    - A concrete grant address is never listed.
  - It goes through `answered` like `next_message`.
  - `_next`'s answer and the grant's answer write `next` exactly as `uri` is written.
- [ ] **Step 4: Run.** Run: `pytest tests/test_join_e2e.py tests/test_inbox.py
  tests/test_members_records.py tests/test_library.py tests/test_prefix.py -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: the inbox reads by a one-use address that join gives (#102)`.

### Task 7: The docs; the rows are built

**Files:**
- Modify:
  - wiki `superpowers/specs/*.md`: drop *(proposed)* from the rows Tasks 2 to 6 built;
  - wiki `notes/Tools.notes.md`: one paragraph for `join`/`leave` aimed at plugin authors;
  - `CHANGELOG.md` (`[Unreleased]`);
  - `AGENTS.md`;
  - `README.md`, only if it lists the tools.

- [ ] **Step 1: CHANGELOG `[Unreleased]`:**

```markdown
### Added
- `join` and `leave` MCP tools for client plugins: a session joins by its `member_id`, and leaves offline with its record kept.
- A tool call can prove its member with a `member_id` argument; an inbox read with the one-use address `join` and each read give.
- `members.record_ttl` (7 days): an idle open chat stays addressable that long.

### Changed
- Every proven MCP call renews the member's presence.
- `members.message_ttl` defaults to `members.record_ttl`.
```

- [ ] **Step 2: AGENTS.md:**
  - a Layout row for `kubed/hotline/mcp/membership.py`;
  - Learned invariants:
    - **A member is proven per request, never per connection.** MCP 2026-07-28 has no session.
      `member_id` is a credential: never a label, a view or a log.
    - **A read address is spent by its read,** and a join ends every older one. Only its SHA-256
      is stored.
    - **`Members.renew` never fails its call,** and writes at most once per `RENEW_EVERY`.
- [ ] **Step 3: Run the whole suite** on memory, then on the shared Redis
  (`STORE_TEST_REDIS_URL=…/15`), `ruff check .` and both generators' `--check`. Expected: the
  baseline plus the new tests.
- [ ] **Step 4: Commit,** wiki first: `docs: join, leave and the read address are built (#102)`.

---

## Batches

One implementer at a time, one commit per task:
- **Batch A, the spec and the lifetime:** Tasks 1 and 2. They are mechanical, so Sonnet can do
  them.
- **Batch B, the tools:** Tasks 3 and 4.
- **Batch C, the proof:** Tasks 5 and 6, on Opus. This is where a mistake reads the wrong inbox.
- **Batch D, the docs:** Task 7.

Then an Opus final review of the whole branch, and a fix wave.

**When `issue-83` takes `main` after #104 merges,** expect conflicts in:
- `mcp/visibility.py`: `REGISTERED`, and the `agents` branch's appends (`TASK_TOOLS` beside
  `MEMBER_TOOLS`). Keep both.
- `components.py` `McpComponent.register`: `TaskCancels` beside `membership.register`.
- `config.py`: different classes, so at most an import line.
- `generated/` and the wiki's `Tools.md`/`Configuration.md`: regenerate, never hand-merge.
- `mcp-surface.md` MCP-3, MCP-4, MCP-6, MCP-20 and MCP-21: the tools become `send_message`,
  `cancel_task`, `join` and `leave`.
- `CHANGELOG.md`, `AGENTS.md` and `tests/test_visibility.py`.

`tools.py`, `hub.py` and `views.py` aren't touched. One semantic check after the merge: #100's
`send_message` keeps no `member_id` in its schema, and an `inputs` reply proven by `member_id`
answers as the member.

## Self-review

- **#102's points:**
  1. `join` and `leave`, listed and never named (Tasks 3 and 4).
  2. The connection acts as the member (Tasks 5 and 6; the binding question is Found 1 to 5 and
     Question 1).
  3. Leave is offline now (Task 4).
  4. Every proven call renews (Task 5).
  5. `record_ttl` and `message_ttl` (Task 2; Question 2).
  6. The deploy config (For the deploy step).
  7. The docs (Tasks 1 and 7).
- **Types:** `MembershipView` (Task 3) is used by Task 4. `Members.prove` and `renew` (Task 5)
  are used by Task 6's `redeem`. `grant` (Task 6) replaces Task 3's stub. `mail_ttl` (Task 2) is
  read by `mail.py` and `member_records.py`.
- **Review Focus:** 1 to 3 are in Task 6, and 4 and 5 in Task 5.
- **Baseline:** Found 15.

## Questions for the controller

1. **Where the binding lives** (the open design point).
   - **Recommendation:** nowhere. There is no MCP session on this path (Found 1 to 4). A tool call
     carries `member_id` (Decided 3), and an inbox read follows one-use addresses (Decided 4).
     - This keeps the inbox a resource and puts no reusable secret in a traced URI (Found 5).
     - It survives any reconnect, OAuth refresh, gateway or Hotline restart: a chain that breaks
       is a plain miss, and the plugin's existing miss-then-join path heals it.
   - **The alternatives:**
     - (a) Bind to `Mcp-Session-Id`: impossible on 2026-07-28. Hotline would have to drop
       2026-07-28, losing #100's MCP tasks.
     - (b) `join` returns a token that the read address carries until the next join: simpler, but
       a traced address stays good for up to `record_ttl` on an idle chat.
     - (c) Reads through kubed-mcp's `read_resource` tool with a `member_id` argument: it needs
       `Hotline-Resources: off` on the plugin's connection, so that tool is listed.
     - (d) `join` returns the mail: a tool doing a resource's read, which the house rule forbids.
2. **`message_ttl` against a week-idle chat.**
   - **Recommendation:** it follows `record_ttl` (unset means `record_ttl`; set means at most
     `record_ttl`). Mail to a chat open for a week waits as long as the chat stays addressable.
   - The box, the wake, `idx:wakes` and an open name's box then live 7 days by default, which costs
     more of Redis.
   - Mail sent just before an idle record expires can outlive the record, and is lost with it.
   - **The alternative:** keep 12 h. A week-idle chat then loses its mail after 12 h while it still
     shows as addressable.
3. **`record_ttl`'s floor and the roster.**
   - **Recommendation:** `>= max(ttl, join_ttl)`.
   - Accept that `/clear` and closed-but-not-ended chats show `offline` in `a2a://agents` for up to
     7 days.
4. **Renewal's rate.** **Recommendation:** at most once per 60 s per member, as the hooks'
   heartbeat does (MBR-8), with no record write. It renews on any proof, header proofs included.
5. **A name held by a member that has left.**
   - **Recommendation:** no takeover in #102. An explicit `name` held by another member, left or
     not, is `409`. The plugin's retry without a name takes the suffixed one (`register.ts:131-133`).
   - Taking over a left member's name would rename that member, which is a design of its own.
6. **`join` and `leave` under `Hotline-Tools: off`.**
   - **Recommendation:** `off` still lists nothing. The plugin uses `directory` or `agents` and
     hides the tools.
   - MCP-4's `off` row says it is for a plugin mod, and Found 11 says Claude Code can't call an
     unlisted tool. The row's "For" becomes "a client that calls Hotline's tools without Claude
     Code's listing" (Task 1).
7. **The plugin's `session` label.**
   - **Recommendation:** the plugin drops it (a contract change), and Hotline adds no rule.
   - A Hotline check that refuses a label value equal to `member_id`'s id part would be cheap
     defence in depth: say if wanted.
8. **`members.namespaces: [cluster]` in the deploy.**
   - **Recommendation:** add `- name: cluster` (`mailbox: registered`, the default wake) as the
     brief asks. It is harmless, but not needed to join (Found 12).
9. **The memory store in the deploy.**
   - **Recommendation:** accept it for #102. A restart loses members and mail, and the plugin
     re-joins as a new key.
   - Move to the shared Redis when the plugin goes live for more than Dr K.

## Controller rulings (2026-12-10)

Ruled overnight by the controller under Dr K's approved night plan. Q1 to Q9 are taken as recommended.
- **Q1.** The member is proven on every request:
  - a `member_id` argument on tool calls;
  - one-use inbox read addresses `a2a://inbox/_next/<grant>`, stored hashed, chained through `next`.
  - 2026-07-28 has no MCP session to bind to (Found).
- **Q2.** `message_ttl` follows `record_ttl` (unset means `record_ttl`; if set, at most `record_ttl`).
- **Q3.** `record_ttl` is at least `max(ttl, join_ttl)`. Closed chats show offline for up to 7 days.
- **Q4.** Renewal is at most once per 60 s, on any proof, with no record write.
- **Q5.** No takeover of a left member's name in #102.
- **Q6.** `Hotline-Tools: off` still lists nothing. The plugin uses the `directory` or `agents` mode.
- **Q7.** The plugin drops the `session` label. Hotline refuses a label whose value equals the caller's `member_id` session id, as defence in depth (one small task, in Task 3).
- **Q8.** Add `- name: cluster` to the deployed config at deploy time. It's harmless, and `join` doesn't need it.
- **Q9.** Accept the memory store for now. Switching the deployment to Redis is a follow-up for Dr K.

The provisional contract on #102 is replaced by the plan's "What must change" list. It's posted on #102, and the plugin session (cluster-30) has been told.

**Added during the build (2026-12-10, controller):**
- **`leave` refuses a runner-joined member.** `leave` by `member_id` refuses, with BOUND's text, a member a runner joined and bound to that session, as `join` already does. A SessionEnd never leaves a runner-joined member (AGENTS.md); the runner's job owns it. Batch C adds the one-line check in `leave_member` and a test.
- **`next` is `null` until Task 6.** Batch B left `join` returning `next: null`, with the `next` test marked `xfail(strict=True)`. Task 6 fills `Members.grant`, sets `next` in `membership._view` and `join`, and removes the xfail. `join` holds the `Joined` answer, so `grant` takes what it needs from that.

**Ruled during batch C (2026-12-10, controller):**
- **The read address is `a2a://inbox/nxt_<32 lowercase hex>`**, served by the existing `inbox/{message_id}` item. Its hook sends a `nxt_` grant to redemption before the message-id check (the shapes never collide). kubed-mcp 0.12 refuses `inbox/_next/{grant}` as an item or a special, and `a2a` is the library's scheme. This needs no kubed-mcp change and lists nothing new.
  - MCP-32, MCP-34 and MCP-36 say a `nxt_` grant read spends the grant; "`_next` is the only resource with an effect" gains that one exception.
  - The plugin follows `next` without parsing it, so the contract changes only in the address form.
- **Grants never in a log.** FastMCP's `Error reading resource '<uri>'` on `fastmcp.server.server` is masked only for userinfo. Hotline adds a mask for `nxt_[0-9a-f]{32}` on the loggers that can carry a read's URI, with a test where the store fails before the take. Traces keep the full URI (FastMCP `telemetry.py:232`), which is accepted: the traced read spends the grant, and a newer join cancels older ones.
- **Accepted from batch C:**
  - a runner-joined member is never proven by `member_id` (BOUND's text);
  - renewal uses `join_ttl` for a runner-joined member and `ttl` otherwise;
  - a header-proven read renews, and so clears a wake.
- **For the morning:** a kubed-mcp enhancement (an item under a special's segment, `listed=False` on items) would allow the plan's original `a2a://inbox/_next/<grant>`. It's not needed now.

Execution: batches A to D, one implementer at a time. A may be Sonnet; C must be Opus. Then an Opus final review, a fix wave, a PR into `issue-83`, and a merge when CI is green.
