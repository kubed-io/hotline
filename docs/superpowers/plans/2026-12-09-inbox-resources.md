# The inbox as resources Implementation Plan (#65)

> **History.** Proposed; not built. #65 (kubed-io/hotline#65) is part 2 of Epic 7 (#63, resources
> first), into its family branch `issue-63`. Planned on 2026-12-09 on the branch `issue-65`, cut
> from `origin/issue-63` at `5e0ff12` (#64, the `a2a://` library, merged; kubed-mcp 0.12.0). The
> wiki submodule is on its branch `issue-65` at `38dca48` (wiki `issue-63`). Not here: the
> `send_message` hint "2 more in your inbox" and every `resource_link` (#66, MCP-33), and the
> end-to-end proof behind a gateway prefix (#67).

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://superpowers/subagent-driven-development/SKILL.md (recommended) or skill://superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A member reads its mail as `a2a://inbox` (a folder), `a2a://inbox/{message_id}` (one
message) and `a2a://inbox/_next` (the cursor), and `check_inbox` goes.

**Architecture:** `A2ALibrary` (`kubed/hotline/mcp/library.py`) gains three nodes: a collection,
an item and an unlisted special. Their hooks prove the member (a key `HotlineVisibility` bound
on this request, else the key and token headers), then call three new `Mail` methods (`peek`,
`message`, `next`) that take a proven key. `Mail` stays the only owner of kubed-mcp's `Inbox`.
`check_inbox`, its listing rule and its texts go.

**Tech Stack:** Python 3.11 floor; kubed-mcp 0.12 (`kubed.mcp.resources`: `collection`, `item`,
`special(listed=False)`, `Entry`, `NotFound`; `kubed.mcp.queue.Inbox`: `peek`, `pending`, `size`,
`retake`, `take`, `ack`); FastMCP 4.2.7 through `kubed.mcp`; pytest.

**Spec:** `wiki/superpowers/plans/2026-12-08-resources-first-design.md` (§2.2, §2.3), and the
*(proposed)* rows on wiki branch `issue-65`: MCP-2, MCP-3, MCP-4, MCP-19, MCP-20, MCP-29, MCP-32
and MCP-34 in `mcp-surface.md`; MBR-7 in `members.md`. Upstream: quick-mcp's wiki
`superpowers/specs/resources.md` (RES-2, RES-8, RES-10, RES-16, RES-24, RES-25) and `queue.md`
(QUE-13, QUE-14). #64's plan, `docs/superpowers/plans/2026-12-09-a2a-library.md`, whose rules
this keeps.

---

## Design

### Found (probed 2026-12-09 in this worktree, kubed-mcp `0.12.0`)

1. **The baseline:** `3661 passed, 22 skipped in 273.57s` on the shared Redis
   (`HOTLINE_TEST_REDIS_HOST=<host>`). `ruff check .`, `ruff format --check .`,
   `scripts/generate_wiki.py --check` and `python -m kubed.mcp.generate … --check` exit 0.
2. **`_next` is a special, and a special cannot wait.** An item's path may not start with `_`
   (RES-2), so `inbox/_next` is `special(..., listed=False)`. `special()` takes no `waits`
   (`TypeError: special() got an unexpected keyword argument 'waits'`, RES-16), and
   `a2a://inbox/_next?wait=5` reads as `Resource not found: 'a2a://inbox/_next?wait=5': a library
   address takes no query` (RES-25). quick-mcp's wait design lists "a wait on a special" as having
   no caller, and says a read with an effect does not opt in. So `?wait=` on `_next` needs
   kubed-mcp first (Question 4).
3. **A special beats the item template.** With `inbox/{message_id}` declared, `a2a://inbox/_next`
   runs the special. Any other `_x` (`a2a://inbox/_other`) reaches the item hook as `message_id`,
   which must miss. The unlisted special is in no `resources/list` row, template, or `_index.md`
   line. The generated Resources page lists it, marked unlisted (RES-15).
4. **`resources/read` of `_index.md` and of a special runs `on_read_resource`.** A spy middleware
   saw every read. `resources/directory/read` and completion do not (quick-mcp#202, #64's Found
   3). The collection hook also runs for completion of `{message_id}` (RES-12). So the hooks prove
   the member themselves.
5. **A nested read has no member headers.** The `read_resource` tool's call is `on_call_tool`.
   `_identify` binds the member's *address* and strips the key and the token, and the nested read
   keeps that binding. The inbox needs the member's *key* (`box_name(tenant, key)`), so the key is
   bound beside the address (Decided 2).
6. **The MCP spec does not forbid a read with an effect.** `resources/read` (2025-11-25) defines no
   idempotency, caching or retry. A resource's only hints are `audience`, `priority` and
   `lastModified`. A client reads on demand, and one that reads what it lists consumes nothing,
   because `_next` is never listed (RES-10).
7. **"Acknowledge what it last gave" cannot survive a retry.** A read that the server answers but
   the client never receives leaves message M pending. The next `_next` read, whether a retry or
   the next poll, acknowledges M first. A plain `GET`-like cursor has no way to tell a retry from
   a new read. So as designed, `_next` is at least once only against a reader that never reads
   `_next` again. Then a hook's or a route's take retakes M once it has been idle 30 s. For a
   client with no hooks, `_next`'s audience, a lost answer loses the message, as `check_inbox`'s
   did. Two concurrent `_next` reads by one member race the same way (Question 1).
8. **Hotline's other readers share the reader name `key`.** `Mail.take` (the hooks,
   `hotline member take`, `POST /members/{key}/inbox/take`) retakes and takes as `reader=key`.
   `Inbox.pending(box, key)` therefore lists a hook's take that has not been acked yet, including
   a take whose hook died before it printed. If `_next` acked that, the hook's message would be
   lost (Decided 4).
9. **A message cannot be read by id.** `Inbox` has `peek(box, count)` from the oldest and no
   lookup. `Mail.post` sends with kubed-mcp's default `max_len` of 10 000, so a peek of 10 000
   covers any box (Question 6).
10. **A dict a hook returns is written as JSON, and kubed-mcp prefixes the `a2a://` addresses in it
    behind a gateway (RES-13).** So the `uri` and `inbox` fields of `_next` need no prefixing here.
    #67 proves it.

### Decided

1. **Nodes**, in `A2ALibrary` after the task item:
   - `collection("inbox", name="Inbox", description=INBOX_DESCRIPTION)`: rows from `Mail.peek`,
     oldest first, at most `INBOX_ROWS = 100`.
   - `item("inbox/{message_id}", name="Message", mime_type=JSON, description=MESSAGE_DESCRIPTION)`:
     one message, from `Mail.message`. Never takes, acks or starts a task.
   - `special("inbox/_next", name="Next message", mime_type=JSON, listed=False,
     description=NEXT_DESCRIPTION)`, from `Mail.next`.
2. **Who reads (MCP-34): `inbox_key(hub, mail) -> tuple[Caller, str]`.** It calls `who = await
   scoped(hub)` (tenant and selection, as #64's hooks do), then takes the key from one of two places:
   - `bound_key()`, the key `HotlineVisibility` proved on this request. `_bind_member` now sets
     `BOUND_KEY = "hotline.member_key"` on the scope beside `BOUND_MEMBER`, and clears it with it.
   - Else `member_of()`'s key and token, both present, and `await mail.prove(who.tenant, key,
     token)` (`Members.identify`).
   No key, a lone header, a wrong token, an unknown key, a member that left, or a key of another
   tenant is the plain `NotFound()`. `answered` adds `MemberNotFound` and `MemberForbidden` to its
   plain-miss tuple. `on_read_resource` resolves the member, without refusing, for an `inbox/`
   path (`strict=False, resolve=True`), so a direct read uses the bound key and a bad token is
   the hook's plain miss. The selection is validated whole, but it does not hide mail: a sender
   outside it still reaches the inbox (#64's ruling for tasks, Question 3).
3. **Rows hold no text (Question 2).** One `Entry` per message: path `inbox/<id>`, `name` the
   sender (`from`, else `unknown`), `description` `"From <from> (task <task_id>)."`, `mime_type`
   JSON, `meta` `{io.kubed.hotline/from, io.kubed.hotline/task_id, io.kubed.hotline/context_id}`.
   The text is only in the message read and `_next`. Reading a message never acknowledges it.
4. **`_next` reads as its own reader, `next_reader(key) = f"{key}:next"`.** `Mail.next(tenant,
   key)` runs these steps:
   1. `held = Inbox.pending(box, next_reader(key))`, and when there are any, `_ack(tenant, key,
      held)`. That is the design's ack of "what it last gave", and only what `_next` gave (Found 8).
      `_ack` is `Mail.ack`'s body less the token check, so `Wakes.emptied` still runs.
   2. `retake(box, reader=next_reader(key), idle=RETAKE_IDLE, count=1)`, else
      `take(..., count=1, wait=0)`. The retake may claim a hook's idle message. That is
      at-least-once working as MBR-4 says.
   3. `_start` the given message's task (`submitted` → `working`), as a take does.
   4. `remaining = Inbox.size(box) - (1 if given else 0)`.
   It returns `(message | None, remaining)`. The hook answers
   `{"message": {id, from, task_id, context_id, text} | null, "uri": "a2a://inbox/<id>" | null,
   "remaining": n, "inbox": "a2a://inbox/_index.md"}`. An empty read still names the folder by its
   `_index.md`, because the folder's own address is a miss (RES-9, #64's rule).
5. **No `?wait=` on `_next` in #65 (Question 4).** It answers at once. `NEXT_DESCRIPTION` says so.
   A test pins RES-25's miss for `?wait=`, so a kubed-mcp release that adds waits to a special
   shows up.
6. **Ids.** A `message_id` that is not `\d{1,20}-\d{1,20}` (`MESSAGE_ID`) is the plain miss before
   the store is asked, as #64 checks a card's slugs. `Mail.message` peeks `BOX_MAX = 10_000`
   (`Mail.post` passes `max_len=BOX_MAX`, the value it already had) and returns the match, or None.
   A message of another member's box is never found: the box is the prover's.
7. **`check_inbox` goes, with no alias:** `tools.py` (`check_inbox`, `NEEDS_MEMBER`, its
   annotation and `output_schema`), `visibility.py` (`INBOX`, the key-header listing rule, the
   `own` case in `on_call_tool`, which now always strips and resolves). `Taken` stays: the take
   route answers with it.
8. **Texts name `a2a://inbox/_next` where they named `check_inbox` (Question 5):**
   `send_message`'s `to` and the SKILL's Mail section. The instructions' Mail line names
   `a2a://inbox/_next` on a connection with the key header, in both sending modes. Without the
   header the directory mode keeps today's line and the agents mode has none. A member connection
   is never named (MCP-20), so it has the room.
9. **Unchanged (Question 7):** A2A's mail (a send to a member through `SendMessage`), the member
   routes (`inbox/take`, `inbox/ack`), `hotline member take|ack`, the hooks, `Mail.take` and
   `Mail.ack`, and A2A-19's `waiting` (`Inbox.size`).

### Not in scope

`resource_link`s and the "2 more in your inbox" hint (#66). The gateway-prefix proof (#67).
Subscribing to `a2a://inbox` (#63's Later). `?wait=` on `_next` (Question 4).

## Global Constraints

- **Worktree and branch.** `/projects/kubed-io/.worktrees/hotline-65`, branch `issue-65`; the PR
  goes into `issue-63`. The `wiki/` submodule commits on its branch `issue-65`. A task that
  changes the wiki commits there first (`git -C wiki add <paths> && git -C wiki commit -S`), then
  stages the gitlink with `git add wiki`. Stage exact paths: never `git add -A`, `git add .`,
  `commit -a` or `git stash`. Commits are signed. Never push from a task.
- **Imports:** FastMCP and MCP names through `kubed.mcp` (AGENTS.md rule 2). The library imports
  only `kubed.mcp.resources` from kubed-mcp. Only `hub/mail.py` touches `Inbox`.
- **#64's library rules hold for every new hook:** it reads `caller_of()` through `scoped`. Its
  body goes through `answered`. Out of scope misses with the same bytes as absent (`NotFound()`).
  A store error is a fixed miss. Texts name `a2a://inbox/_index.md`, never `a2a://inbox`.
  `_identify` keeps a bound member, and now its key too.
- **The token** is read only from `member_of()` and handed straight to `Mail.prove`. It is in no
  argument, `Caller`, scope entry, log or text. The key is bound on the server's own scope only.
- **No backward compatibility** (#63): `check_inbox` goes, with no alias.
- **Every wiki-generating change regenerates** `python scripts/generate_wiki.py` (Tools,
  Resources) in the same commit.
- **The shared test Redis.** Tests use their own `hotline-test-<hex>` prefix; never `FLUSHALL`,
  `FLUSHDB`, or a delete of a key a test did not create. Never print an environment value.
- **CHANGELOG:** `[Unreleased]` only, in Task 7.
- **Every commit message names** `(#65)`.

**Setup and checks.** Every task ends with all of them green:

```bash
cd /projects/kubed-io/.worktrees/hotline-65
uv venv && uv pip install -e '.[test,build]' pip     # test_packaging runs pip
HOTLINE_TEST_REDIS_HOST=<host> .venv/bin/python -m pytest -q -p no:cacheprovider
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python scripts/generate_wiki.py --check
.venv/bin/python -m kubed.mcp.generate kubed.hotline.main:create_app --check
```

Baseline before Task 1: `3661 passed, 22 skipped`; every other check exits 0. Each task's pytest
line moves only by the tests it adds and deletes, and its report lists both.

## Review Focus

1. **A member with resources off reads `_next` through the `read_resource` tool**
   (`?client=vscode` plus the key and token). The tool call stripped both headers. Expected: the
   message, through the key bound beside the address (Found 5). Task 3 adds the binding, Task 4
   the test.
2. **A directory read and a completion of `a2a://inbox`, which run no middleware.** Expected: with
   valid headers, the rows and the ids. With no headers, a wrong token or another tenant:
   `Directory not found` with no reason, and completion `[]`. Task 3.
3. **A hook's take in flight when `_next` is read.** `Mail.take` gave M to `reader=key`, and its
   ack has not run. Expected: `_next` neither acks nor returns M, and the hook's ack still removes
   1 (Decided 4). Task 2.
4. **An address that names no message of this member:** `a2a://inbox/_other`, `abc`, `1-0-0`,
   `1-x`, `1` followed by 25 digits then `-0`, an id in another member's box, and any inbox
   address read by a non-member. Expected: each is the plain `Resource not found: '<uri>'`, equal
   but for the uri, never `-32603`, and no store call for a bad shape. Task 3.
5. **A store that fails under `_next`** (`StoreUnavailable("redis://user:pass@db:6379")` from
   `Inbox.pending`). Expected: `...: Hotline's store can't be reached; try again.`, no log
   record holding `user:pass` or `db`, and nothing acked or taken. Task 4.

---

### Task 1: Correct the spec rows on wiki `issue-65`

**Files:**
- Modify: `wiki/superpowers/specs/mcp-surface.md`, `wiki/superpowers/specs/members.md`

**Interfaces:**
- Consumes: Decided 1 to 9 and the controller's rulings.
- Produces: the rows Tasks 2 to 6 build. They stay *(proposed)* until Task 7.

- [ ] **Step 1: Rewrite the proposed text of these rows** (only the *(proposed)* sentences, and a
  built sentence that names `check_inbox`):
  - **MCP-2:** "never takes the member's mail (`check_inbox` reads the key and token only)"
    becomes "never reads the member's mail (`a2a://inbox` reads the key and token only, MCP-34)".
  - **MCP-3:** `send_message` is the one tool Hotline registers. The inbox is the `a2a://inbox`
    resources.
  - **MCP-4:** drop "and `check_inbox` with the member key header" from both rows, and drop
    "`check_inbox` among them" from the no-request sentence.
  - **MCP-19:** the three inbox rows of Decided 1. `_next` is "the cursor (MCP-32), never listed".
    Add the miss rule: an inbox address read by a non-member, or naming a message that is not in
    the caller's box, is the plain `Resource not found: '<uri>'`.
  - **MCP-20:** on a connection with the member key header, the instructions' Mail line names
    `a2a://inbox/_next` (Decided 8). `resource_link`s and the prefix stay #66's.
  - **MCP-29:** `a2a://inbox` in place of `check_inbox`, in the list.
  - **MCP-32:** rewrite as Decided 4 and 5. The ack covers only what `_next` gave (its own reader,
    `<key>:next`). The answer is `{message, uri, remaining, inbox}`, and an empty one names
    `a2a://inbox/_index.md`. It takes no `?wait=` (RES-25). Replace the at-least-once sentence
    with what holds (Found 7): "A lost answer leaves its message unacknowledged until the next
    `_next` read, which acknowledges it; a take by a hook or `POST …/inbox/take` retakes it once it
    has been idle `RETAKE_IDLE`. So a client that reads `_next` again after a lost answer loses that
    message, as two concurrent reads by one member can." Use the ruling's text if Question 1 is
    ruled otherwise.
  - **MCP-34:** the member is proven by its key and token headers, or by the key a tool call
    already proved (the `read_resource` tool). A missing, partial or wrong proof, a member that
    left, or another tenant's key is not found, with no reason. The selection is validated, not
    applied.
  - **MBR-7:** the tool goes. "A client with no hooks reads `a2a://inbox` (its `_index.md`),
    `a2a://inbox/{message_id}` and `a2a://inbox/_next` with the same member headers (MCP-32,
    MCP-34). A message reads as `{id, from, task_id, context_id, text}`. To answer it, call
    `send_message(to=<its from>, message=…)` with no `task_id` (MBR-5)."

- [ ] **Step 2: Check nothing else names it.** Run
  `grep -n "check_inbox" wiki/superpowers/specs/*.md`. Expected: only text inside *(proposed)*
  that says the tool goes.

- [ ] **Step 3: Commit on the wiki branch, then the gitlink**

```bash
git -C wiki add superpowers/specs/mcp-surface.md superpowers/specs/members.md
git -C wiki commit -S -m "docs: the a2a://inbox rows as #65 builds them (#65)"
git add wiki && git commit -S -m "docs: wiki at #65's spec rows (#65)"
```

### Task 2: `Mail` reads a proven member's box: `peek`, `message`, `next`

**Files:**
- Modify: `kubed/hotline/hub/mail.py`
- Test: `tests/test_mail.py` (a new section after the take tests; `engine` runs memory and
  Redis)

**Interfaces:**
- Consumes: `Inbox.peek`, `pending`, `size`, `retake`, `take`, `ack`; `Members.identify`;
  `Wakes.emptied`; the existing `_start`, `box_name`, `RETAKE_IDLE`.
- Produces, in `kubed/hotline/hub/mail.py`:
  - `INBOX_ROWS = 100`, `BOX_MAX = 10_000`, `MESSAGE_ID = re.compile(r"\d{1,20}-\d{1,20}")`.
  - `def next_reader(key: str) -> str` returns `f"{key}:next"`.
  - `async def Mail.prove(self, tenant: str, key: str, token: str) -> None`: `_active`.
  - `async def Mail.peek(self, tenant: str, key: str, *, count: int = INBOX_ROWS) ->
    list[dict[str, Any]]`: the wire messages `{id, from, task_id, context_id, text}`, oldest
    first. Nothing is taken or started.
  - `async def Mail.message(self, tenant: str, key: str, message_id: str) -> dict[str, Any] |
    None`.
  - `async def Mail.next(self, tenant: str, key: str) -> tuple[dict[str, Any] | None, int]`.
  - `async def Mail._ack(self, tenant: str, key: str, ids: list[str]) -> int`: `ack`'s body after
    `_active`. `ack` calls it.
  - A pure `_wire(message_id: str, body: Any) -> dict[str, Any]`, split from `_start`, which now
    returns `_wire(...)` after its update.
  The key of `peek`, `message`, `next` and `_ack` is one the caller proved. They check no token.

- [ ] **Step 1: Write the failing tests** (reuse `enrol`, `mailed`, `mail`, `inbox`, `records`,
  `service`):

```python
async def test_peek_lists_without_taking_or_starting(hub, mail, inbox, records, service):
    # two mails; peek -> 2 wire messages oldest first, texts "a","b"; tasks still SUBMITTED;
    # a take afterwards still gives both (nothing was taken)

async def test_peek_honours_count(hub, mail, service):          # 3 mails, count=2 -> 2

async def test_message_finds_one_by_id_and_misses_others(hub, mail, service):
    # id from peek -> that message; "9-9" -> None; the id read in another member's box -> None

async def test_next_gives_the_oldest_and_starts_its_task(hub, mail, records, service):
    # two mails; next -> (message "a", remaining 1); its task WORKING

async def test_next_acks_what_it_gave_before(hub, mail, inbox, service):
    # next -> a; next -> b (a acked: inbox.size == 1); next -> (None, 0); size == 0

async def test_an_unread_next_comes_back_only_once_idle(hub, mail, service, monkeypatch):
    # RETAKE_IDLE 0: a hook take (mail.take) of "a", never acked; next -> "a" (retaken)

async def test_next_never_acks_a_hooks_take(hub, mail, inbox, service):   # Review Focus 3
    # mail.take gives "a" (reader key); next -> (None, 1) (a is held, not idle);
    # next again -> still not acked; mail.ack(..., [a.id]) == 1

async def test_next_on_an_empty_box_makes_nothing(mail, inbox, service):
    # fresh member: next -> (None, 0); no inbox key in the store (box never sent to)

async def test_next_counts_what_remains_held_elsewhere(hub, mail, service):
    # 2 mails, hook take of 1 (not idle); next -> (b, 1)

async def test_an_ack_by_next_clears_the_wake(hub, mail, service, monkeypatch):
    # spy Wakes.emptied: called once with (tenant, key) when next acks
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_mail.py -k "peek or message or next"`
Expected: FAIL, `AttributeError: 'Mail' object has no attribute 'peek'`.

- [ ] **Step 3: Implement** as Interfaces and Decided 4 and 6 say. `post` passes
  `max_len=BOX_MAX`. `message` returns None for an id that fails `MESSAGE_ID` before any store
  call.

- [ ] **Step 4: Run every check.** Expected: all green, `+10` tests.

- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/hub/mail.py tests/test_mail.py
git commit -S -m "feat: Mail peeks, reads one message and moves a _next cursor (#65)"
```

### Task 3: The member's key is bound; `a2a://inbox` and `a2a://inbox/{message_id}`

**Files:**
- Modify: `kubed/hotline/caller.py` (`BOUND_KEY`, `bound_key()`; `member_of`'s docstring names
  the inbox, not `check_inbox`)
- Modify: `kubed/hotline/mcp/visibility.py` (`_bind_member(address, *, key=None, strip=True)`;
  `_identify` binds the key it proved; `on_read_resource` resolves for `inbox/`, `INBOX_PATH =
  "inbox"`)
- Modify: `kubed/hotline/mcp/library.py` (the collection, the item, `inbox_key`, `inbox_entry`,
  `answered`'s plain tuple; the class docstring adds "and your mail")
- Modify: `kubed/hotline/components.py` (`A2ALibrary(..., lambda: mcp.resolve(Mail))`)
- Create: `tests/test_inbox.py`
- Modify: `tests/test_skeleton.py` (templates gain `a2a://inbox/{message_id}`), `wiki/Resources.md`
  (regenerated)

**Interfaces:**
- Consumes: Task 2's `Mail.prove`, `peek`, `message`, `MESSAGE_ID`; #64's `answered`, `scoped`,
  `JSON`, `META`.
- Produces:
  - `caller.BOUND_KEY = "hotline.member_key"`, `caller.bound_key() -> str | None`.
  - `library.A2ALibrary.__init__(self, hub, a2a, mail: Callable[[], Awaitable[Mail]])`.
  - `async def inbox_key(hub: Hub, mail: Mail) -> tuple[Caller, str]` (Decided 2).
  - `def inbox_entry(message: dict[str, Any]) -> Entry` (Decided 3).
  - `A2ALibrary.inbox(self, caller) -> list[Entry]` and `A2ALibrary.message(self, caller,
    message_id: str) -> dict[str, Any]`.
  - `INBOX_DESCRIPTION = "Your mail as a member, oldest first, at most 100 rows: each row is a
    message's sender and task, never its text. Read a2a://inbox/{message_id} for one message, or
    a2a://inbox/_next to take them in order."` and `MESSAGE_DESCRIPTION = "One message in your
    inbox, {id, from, task_id, context_id, text}. Reading it acknowledges nothing; answer with
    send_message(to=<its from>, message=...)."`
- Tests import `tests.test_visibility.over_http`, `KEY_HEADER`, `TOKEN_HEADER` and
  `joined_member`, which stay there.

- [ ] **Step 1: Write the failing tests** in `tests/test_inbox.py` (over `over_http` with the
  member's headers; a mail is a `send_message` to `ops/x` from an anonymous client, as
  `test_check_inbox_takes_and_acks_in_one_call` sends):

```python
async def test_the_folder_lists_the_mail_without_its_text(mcp):
    # _index.md has "a2a://inbox/<id>: From anonymous (task tsk_…)." and the template line
    # "a2a://inbox/{message_id}"; "hi" (the text) is in neither index; no "_next" line;
    # _index.json row _meta has io.kubed.hotline/from, /task_id, /context_id

async def test_reading_a_message_acks_and_starts_nothing(mcp):
    # read a2a://inbox/<id> twice: same JSON {id, from, task_id, context_id, text};
    # the task is still "submitted"; the folder still lists it

async def test_the_inbox_is_not_found_to_a_non_member(mcp):
    # no headers, key only, wrong token: a2a://inbox/_index.md and a2a://inbox/<real id>
    # are each MCPError with message == f"Resource not found: '{uri}'" (no reason)

@pytest.mark.parametrize("tail", ["_other", "abc", "1-0-0", "1-x", "1" + "0" * 25 + "-0"])
async def test_an_address_naming_no_message_is_the_plain_miss(mcp, tail):   # Review Focus 4

async def test_another_members_message_is_the_plain_miss(mcp):
    # a mail to ops/y; ops/x reads a2a://inbox/<y's id>: the plain miss

async def test_a_directory_read_and_a_completion_prove_the_member(mcp):   # Review Focus 2
    # resources/directory/read a2a://inbox with headers lists the row; without, with a wrong
    # token, and with Hotline-Tenant: other -> "Directory not found" with no reason;
    # completion/complete of {message_id} -> [<id>] with headers, [] without

async def test_a_bad_selection_is_refused_in_the_inbox_too(mcp):
    # Hotline-Agents: 'a,,=' -> the miss carries the selection's refusal text (as #64's)

async def test_a_store_failure_under_the_folder_is_a_fixed_miss(mcp, monkeypatch, caplog):
    # Mail.peek raises StoreUnavailable("redis://user:pass@db:6379"): STORE_DOWN's miss,
    # no record holds "user:pass" or "db"
```

In `tests/test_skeleton.py` the templates add `"a2a://inbox/{message_id}"`, and the resources
add `"a2a://inbox"`.

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_inbox.py tests/test_skeleton.py`
Expected: FAIL, `Resource not found: 'a2a://inbox/_index.md'`.

- [ ] **Step 3: Implement.** `_bind_member` pops `BOUND_KEY` with `BOUND_MEMBER` and sets both.
  `_identify` passes the key it resolved. `on_read_resource` calls
  `_identify(strict=task, strip=False, resolve=task or inbox)`, where
  `inbox = path == "inbox" or path.startswith("inbox/")`. In the item, a `message_id` that fails
  `MESSAGE_ID` is `NotFound()` before `inbox_key`. A None from `Mail.message` is `NotFound()`.
  The message is dumped by alias (`MailMessage(**m).model_dump(mode="json", by_alias=True)`).

- [ ] **Step 4: Regenerate and run every check.** `python scripts/generate_wiki.py` rewrites
  `wiki/Resources.md`. Expected: all green, and the page lists `a2a://inbox` and
  `a2a://inbox/{message_id}`.

- [ ] **Step 5: Commit**

```bash
git -C wiki add Resources.md
git -C wiki commit -S -m "docs: a2a://inbox on the Resources page (#65)"
git add kubed/hotline/caller.py kubed/hotline/mcp/visibility.py kubed/hotline/mcp/library.py \
  kubed/hotline/components.py tests/test_inbox.py tests/test_skeleton.py wiki
git commit -S -m "feat: a2a://inbox and a2a://inbox/{message_id}, for a proven member (#65)"
```

### Task 4: `a2a://inbox/_next`

**Files:**
- Modify: `kubed/hotline/mcp/library.py` (the special)
- Modify: `tests/test_inbox.py`, `tests/test_upstream_pins.py` (one pin), `wiki/Resources.md`
  (regenerated)

**Interfaces:**
- Consumes: Task 2's `Mail.next`; Task 3's `inbox_key`, `answered`.
- Produces: `A2ALibrary.next_message(self, caller) -> dict[str, Any]` at
  `special("inbox/_next", name="Next message", mime_type=JSON, listed=False,
  description=NEXT_DESCRIPTION)`, where `NEXT_DESCRIPTION = "Takes your next message: each read
  acknowledges the one it gave you before, then answers {message, uri, remaining, inbox}. Never
  listed; it answers at once and takes no ?wait=."`

- [ ] **Step 1: Write the failing tests** in `tests/test_inbox.py`:

```python
async def test_next_moves_along_the_box(mcp):
    # two mails "a","b": reads give message.text "a" (remaining 1, uri a2a://inbox/<id a>),
    # then "b" (remaining 0), then message None, uri None, remaining 0,
    # inbox "a2a://inbox/_index.md"; the folder is then empty

async def test_next_is_never_listed(mcp):
    # not in list_resources, list_resource_templates, _index.md or _index.json

async def test_next_takes_no_wait(mcp):
    # a2a://inbox/_next?wait=5 -> "...: a library address takes no query"; nothing taken
    # (the folder still lists the mail)

async def test_next_is_not_found_to_a_non_member(mcp):   # no headers, wrong token: plain miss

async def test_a_member_reads_next_through_read_resource(mcp):   # Review Focus 1
    # over_http(url=...?client=vscode, member headers):
    # call_tool("read_resource", {"uri": "a2a://inbox/_next"}) -> the message's text

async def test_a_store_failure_under_next_is_a_fixed_miss(mcp, monkeypatch, caplog):  # RF 5
    # Inbox.pending raises StoreUnavailable("redis://user:pass@db:6379"): STORE_DOWN's miss;
    # no record holds "user:pass" or "db"; the mail is still in the folder, untaken
```

In `tests/test_upstream_pins.py`, pin what Decided 5 relies on: `special()` takes no `waits`
(`TypeError`), and an unlisted special with `?wait=` is RES-25's miss. Delete the pin when
kubed-mcp adds waits to a special.

- [ ] **Step 2: Run them to see them fail.** Run: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_inbox.py -k next`
  Expected: FAIL, `Resource not found: 'a2a://inbox/_next'`.

- [ ] **Step 3: Implement** the special through `inbox_key` and `answered`. The answer is
  Decided 4's JSON, with `uri` `f"a2a://inbox/{id}"`.

- [ ] **Step 4: Regenerate and run every check.** Expected: all green; `wiki/Resources.md`
  lists `a2a://inbox/_next` marked unlisted.

- [ ] **Step 5: Commit**

```bash
git -C wiki add Resources.md
git -C wiki commit -S -m "docs: a2a://inbox/_next on the Resources page (#65)"
git add kubed/hotline/mcp/library.py tests/test_inbox.py tests/test_upstream_pins.py wiki
git commit -S -m "feat: a2a://inbox/_next, the cursor (#65)"
```

### Task 5: `check_inbox` goes; texts name `a2a://inbox/_next`

**Files:**
- Modify: `kubed/hotline/mcp/tools.py` (delete `check_inbox`, `NEEDS_MEMBER`, its annotation,
  the `output_schema` branch and the `Mail`/`Taken`/`member_of` imports it alone used; module
  docstring; `to`'s description)
- Modify: `kubed/hotline/mcp/visibility.py` (delete `INBOX` and its listing filter; `agents` lists
  `RESOURCE_TOOLS` only; `on_call_tool` always `_identify(strict=True, strip=True,
  resolve=True)`; module docstring)
- Modify: `kubed/hotline/mcp/instructions.py` (the Mail line, Decided 8)
- Modify: `kubed/hotline/plugin/skills/hotline/SKILL.md` (Mail section)
- Modify: `kubed/hotline/caller.py:49` (comment)
- Modify: `tests/test_visibility.py` (the `check_inbox` section, ~513-735), `tests/test_tools.py`
  (~400, ~1043), `tests/test_skeleton.py` (~38, ~89), `tests/test_tenant_isolation.py` (~326-365,
  ~578), `tests/test_caller_address.py` (~239), `tests/test_mesh_e2e.py` (~455)
- Modify: `wiki/Tools.md` (regenerated)

**Interfaces:**
- Consumes: Tasks 3 and 4.
- Produces: `TOOLS = (send_message,)`; `instructions._mail(member: bool) -> str`.

- [ ] **Step 1: Write the failing tests, and port the old ones.** Port each `check_inbox` test
  that holds a rule still true to the inbox: a member's mail in its tenant
  (`test_tenant_isolation`) reads `a2a://inbox/_next` with the member's headers. The
  listed-with-the-key and schema tests go. New, in `tests/test_visibility.py`:

```python
async def test_check_inbox_is_gone(mcp):
    # with the key header: listed == ["send_message"]; agents mode: no "check_inbox";
    # call_tool("check_inbox", {}) raises FastMCP's unknown-tool error

def test_no_text_names_check_inbox():
    # every mode's instructions (member and not), SKILL.md, send_message's description and
    # its parameters' descriptions: no "check_inbox"; the member instructions of both sending
    # modes contain "a2a://inbox/_next"; each is under 800 characters with the longest caller
```

- [ ] **Step 2: Run them to see them fail.** Run: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_visibility.py tests/test_tools.py`
  Expected: FAIL, `check_inbox` is still listed.

- [ ] **Step 3: Implement.** Texts, verbatim:
  - `to`: `"The agent's address, <namespace>/<name> from a2a://agents/_index.md (a bare name means
    default/<name>), or the `from` of a message in a2a://inbox."`
  - The instructions' member Mail line: `"- Mail: read a2a://inbox/_next for your next message;
    each read acknowledges the one before. Answer with send_message(to=<its from>, message=...),
    no task_id."`, the same in both sending modes (`send_message` is callable by name in the
    agents mode). Without the key header, the directory mode keeps today's line and the agents
    mode has none.
  - SKILL.md's Mail section: a member reads `a2a://inbox/_index.md` to see its mail and
    `a2a://inbox/_next` to take it in order (each read acknowledges the one before; `read_resource`
    when resources are tools). A message is `{id, from, task_id, context_id, text}`. The rest of
    the section stays.

- [ ] **Step 4: Regenerate and run every check.** Expected: all green, and `wiki/Tools.md` lists
  `send_message` alone.

- [ ] **Step 5: Commit**

```bash
git -C wiki add Tools.md
git -C wiki commit -S -m "docs: check_inbox goes (#65)"
git add kubed/hotline/mcp/tools.py kubed/hotline/mcp/visibility.py \
  kubed/hotline/mcp/instructions.py kubed/hotline/plugin/skills/hotline/SKILL.md \
  kubed/hotline/caller.py tests/test_visibility.py tests/test_tools.py tests/test_skeleton.py \
  tests/test_tenant_isolation.py tests/test_caller_address.py tests/test_mesh_e2e.py wiki
git commit -S -m "feat: check_inbox goes; texts name a2a://inbox/_next (#65)"
```

### Task 6: The hand-written docs

**Files:**
- Modify: `README.md` (the Tools table loses `check_inbox`; the Resources table gains
  `a2a://inbox`, `a2a://inbox/{message_id}` and `a2a://inbox/_next`; the **Next** bullet about the
  inbox goes)
- Modify: `AGENTS.md`: the Layout's `mcp/` row reads "the `a2a://` library (`library.py`):
  agents, tasks and the inbox". Add one invariant: **The inbox is read only through `Mail`, for a
  proven key: `peek` and `message` take nothing, and `next` acks only what `_next` gave under
  `next_reader(key)`, never a hook's take. A hook proves the member from `bound_key()` (set beside
  `BOUND_MEMBER` by `_bind_member` alone), else the key and token headers; anything less is the
  plain miss.**
- Modify (wiki branch `issue-65`): `wiki/Clients.md` (8, 17, 47), `wiki/Claude-Code.md` (42, 55),
  `wiki/Antigravity.md:35`, `wiki/Codex.md:28`, `wiki/VS-Code-Copilot.md:32`, `wiki/Cursor.md:30`:
  `check_inbox` → reading `a2a://inbox/_next` with the member headers.

**Interfaces:** Consumes Tasks 2 to 5. Produces nothing code reads.

- [ ] **Step 1: Edit them.** Then run
  `grep -rn "check_inbox" README.md AGENTS.md wiki/*.md kubed tests`. Expected: nothing, except
  the test that proves the tool is gone.
- [ ] **Step 2: Run every check.** Expected: all green.
- [ ] **Step 3: Commit**

```bash
git -C wiki add Clients.md Claude-Code.md Antigravity.md Codex.md VS-Code-Copilot.md Cursor.md
git -C wiki commit -S -m "docs: clients read a2a://inbox (#65)"
git add README.md AGENTS.md wiki
git commit -S -m "docs: the inbox resources in the README and AGENTS.md (#65)"
```

### Task 7: Built: drop *(proposed)*, the changelog, the design's History

**Files:**
- Modify (wiki branch `issue-65`): `superpowers/specs/mcp-surface.md`, `superpowers/specs/members.md`,
  `superpowers/plans/2026-12-08-resources-first-design.md`
- Modify: `CHANGELOG.md` (`[Unreleased]`)

- [ ] **Step 1: The rows.** Each row #65 built states its new text as built, with no
  *(proposed)*: MCP-2's inbox clause, MCP-3, MCP-4, MCP-19's three inbox rows, MCP-29, MCP-32,
  MCP-34 and MBR-7. MCP-20 gains the built sentence of its Mail line and keeps *(proposed)* only
  for #66's prefix and `resource_link`s. The old built text each one replaced goes. MCP-33 stays
  *(proposed)* (#66).
- [ ] **Step 2: The design's History.** In its **Built** paragraph, "`send_message` is the one tool
  besides `check_inbox` (#65)" becomes "`send_message` is the one tool", and "the inbox (#65)"
  leaves the still-proposed list. A new line follows it:

```markdown
> **Built:** the inbox (#65, 2026-12-XX): `a2a://inbox`, whose rows show a message's sender and
> task but never its text, `a2a://inbox/{message_id}`, and the unlisted `a2a://inbox/_next`, which
> acks only what it gave (its own reader) and takes no `?wait=` (a special cannot wait in kubed-mcp
> 0.12). A lost answer is acked by the next `_next` read (MCP-32). `check_inbox` goes.
```

  (Adjust the last two sentences to the controller's rulings on Questions 1 and 4.)
- [ ] **Step 3: The changelog**, under `[Unreleased]`, each in its existing section:

```markdown
### Added
- A member reads its mail as `a2a://inbox` (with its `_index.md`) and `a2a://inbox/{message_id}`, and takes it in order with `a2a://inbox/_next`, where each read acknowledges the message before.

### Removed
- **BREAKING:** the `check_inbox` tool; read `a2a://inbox/_next` with the same member headers.
```

- [ ] **Step 4: Run every check.** Expected: all green.
- [ ] **Step 5: Commit**

```bash
git -C wiki add superpowers/specs/mcp-surface.md superpowers/specs/members.md \
  superpowers/plans/2026-12-08-resources-first-design.md
git -C wiki commit -S -m "docs: #65's rows are built (#65)"
git add CHANGELOG.md wiki
git commit -S -m "docs: the inbox resources are built; changelog (#65)"
```

---

## Self-review

- **#65's asks.** The folder (Task 3), the message (Task 3), the cursor (Tasks 2 and 4),
  `check_inbox` gone (Task 5). Member proof on every path: a direct read, a folder read,
  completion and the nested `read_resource` tool (Tasks 3 and 4; Review Focus 1 and 2). Tenant
  (Task 3's directory test), selection (Task 3), store failures (Tasks 3 and 4).
- **The brief's five questions:** 1 is Found 6 and 7 with Question 1. 2 is Decided 2. 3 is Decided
  3. 4 is Found 2 and Decided 5. 5 is Decided 9.
- **Types.** `Mail.prove`, `peek`, `message`, `next`, `_ack`, `_wire`, `next_reader`,
  `INBOX_ROWS`, `BOX_MAX` and `MESSAGE_ID` (Task 2) are what Tasks 3 and 4 consume. `bound_key`,
  `BOUND_KEY`, `inbox_key` and `inbox_entry` are Task 3's. `next_message` is Task 4's.
  `TOOLS = (send_message,)` and `_mail` are Task 5's.
- **Review Focus.** 1: Task 4. 2: Task 3. 3: Task 2. 4: Task 3. 5: Task 4.

## Questions for the controller

1. **`_next` is not at least once against a retry (Found 7).** A read that the server answered but
   the client lost is acknowledged by the next `_next` read, a retry included. Two concurrent
   reads by one member do the same. The design and #63 call it at least once. Options:
   - **A.** Build it as designed, and correct MCP-32's sentence to say what holds.
   - **B.** Make the ack explicit, with `a2a://inbox/{message_id}/_next` (acknowledge that id,
     then take the next; a special with a variable reads, probed). A plain `_next` then
     acknowledges nothing, and an unacknowledged message comes back once idle. That is true at
     least once, but a model that keeps reading plain `_next`, as #66's hint says, gets every
     message twice, and an answered message sent again becomes a new message (MBR-5).
   - **C.** Both: plain `_next` as A, and the `{id}/_next` form for a careful client.

   Recommendation: **A.** `_next` answers at once, so a lost answer is a transport fault and is
   rare. Duplicates under B would be common, and an agent that answers twice spams its sender.
   A is still no worse than `check_inbox`. C can be added later without breaking A.
2. **What a row shows.** Recommendation: sender and task only, never text (Decided 3): the index
   stays small, and a sender's text reaches the model only when it reads that message. The
   alternative is a 60-character preview in the description.
3. **Does the selection hide mail?** Recommendation: no. It is validated whole and not applied, as
   #64 ruled for tasks. Mail from a sender outside the selection is still the member's to answer.
4. **`?wait=` on `_next`.** kubed-mcp 0.12 can't do it (Found 2), and quick-mcp's wait design
   lists a wait on a special as having no caller. Recommendation: none in #65; `_next` answers at
   once and says so. A member that wants to be woken has the hooks and the wakes. Hotline would be
   the only caller, so asking quick-mcp for `waits=` on a special fails its two-user rule today.
   If the controller wants it, it is an upstream issue for Dr K, and #65 does not wait for it.
5. **Which texts #65 rewrites.** Recommendation: every text that names `check_inbox`, and the
   member Mail line in the instructions (Decided 8), following #64's ruling (its Q4). Otherwise a
   hookless member has no way to learn its inbox exists, because its tool was the only pointer.
   #66 keeps the `resource_link`s, the "2 more" count and the prefix proofs.
6. **Reading one message peeks the whole box (Found 9).** `Inbox` has no lookup by id, so
   `Mail.message` peeks up to `BOX_MAX` (10 000), the box's own cap. Recommendation: build it so.
   Boxes are small, and the cost is one `XRANGE`. Ask quick-mcp for `Inbox.peek(start=)` only if
   a box ever grows large. Never reach into `Inbox`'s keys from Hotline.
7. **A2A, the member routes and the hooks do not change (Decided 9).** Recommendation: confirm. A
   send to a member is still mail through `Hub`, and `take`, `ack` and the hooks keep
   `reader=key`. Only `_next` reads as `<key>:next`.
8. **A wrong token on an inbox read is the plain miss**, where a task read with a wrong token is
   refused with the token text (MCP-2's strict member). Recommendation: the plain miss, as MCP-34
   says. It also never tells a prober that a key exists.

## Controller rulings (2026-12-09, overnight)

Every recommendation above is taken.

- **Q1: A.** `_next` is built as Dr K's design has it: each read acknowledges the message the last `_next` read gave. The spec text is corrected to say a retry or a concurrent read by the same member acknowledges a message whose answer was lost. An explicit ack address (C) can be added later without breaking this. Dr K can revisit in the morning.
- **Q2:** rows show the sender and the task, never the text.
- **Q3:** the selection is validated and doesn't hide mail, as #64 ruled for tasks.
- **Q4:** no `?wait=` on `_next` in #65. A wait on a special would be a quick-mcp ask with one caller.
- **Q5:** #65 rewrites every text that names `check_inbox`, plus the member's Mail line. #66 keeps the `resource_link`s, the count and the prefix proofs.
- **Q6:** `Mail.message` peeks up to the box cap.
- **Q7:** A2A, the member routes and the hooks stay as they are.
- **Q8:** a wrong token on an inbox read is the plain miss.

**Execution:** one Opus implementer per batch, one commit per task: Tasks 1–3, then 4–5, then 6–7. A final review follows, then a PR into `issue-63`.
