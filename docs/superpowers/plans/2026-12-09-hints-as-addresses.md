# Hints as addresses Implementation Plan (#66)

> **History.** Proposed; not built. #66 (kubed-io/hotline#66) is part 3 of Epic 7 (#63, resources
> first), into its family branch `issue-63`. Planned on 2026-12-09 on the branch `issue-66`, cut
> from `origin/issue-63` at `c6a89c2` (#64 and #65 merged; kubed-mcp 0.12.0 from PyPI). The wiki
> submodule is on its branch `issue-66` at `6c1e3e6`. Not here: the end-to-end proof behind a real
> gateway (#67).

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://superpowers/subagent-driven-development/SKILL.md (recommended) or skill://superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `send_message` result ends with what to read next, as text and as a `resource_link`
(`a2a://tasks/{id}` for a task still working, `a2a://inbox/_next` with a count for a member with
mail), and every address Hotline sends carries the request's gateway prefix.

**Architecture:** A new `kubed/hotline/mcp/hints.py` builds the links with kubed-mcp's
`resource_link` and writes Hotline's own texts with GW-11's `gateway.prefixed`. `send_message`
returns a `ToolResult`: the `TaskView` JSON, then the links. The count is `Hub.unread`, which asks
`Mail`. Where kubed-mcp 0.12 writes no prefix and Hotline can't (a parameter description, a
`resources/list` description), Hotline's text names no absolute address.

**Tech Stack:** Python 3.11 floor; kubed-mcp 0.12 (`kubed.mcp.gateway`: `prefix`, `prefixed`;
`kubed.mcp.resources.resource_link`; `kubed.mcp.ToolResult`; `kubed.mcp.protocol.types`); FastMCP
4.2.7 through `kubed.mcp`; pytest.

**Spec:** `wiki/superpowers/plans/2026-12-08-resources-first-design.md` (§2.4), and the
*(proposed)* rows on wiki branch `issue-66`: MCP-13's `resource_link`, MCP-20's gateway prefix,
MCP-33 in `mcp-surface.md`; MAIL-3's answer hint in `mail.md`. Upstream: quick-mcp's wiki
`gateway.md` (GW-10, GW-11, GW-13), `resources.md` (RES-11, RES-13, RES-14), `delivery.md`
(DLV-11); kubed-io/quick-mcp#179 and #195 (closed, in 0.12) and #204 (open). #64's and #65's
plans, whose rules this keeps.

---

## Design

### Found (probed 2026-12-09 in this worktree, kubed-mcp `0.12.0`)

1. **The baseline:** `3730 passed, 22 skipped in 270.71s` on the shared Redis
   (`HOTLINE_TEST_REDIS_HOST=<host>`). `ruff check .`, `ruff format --check .`,
   `scripts/generate_wiki.py --check` and `python -m kubed.mcp.generate … --check` exit 0.
2. **The prefix header** is `Hotline-Resource-Prefix` (kubed-mcp's `Resource-Prefix` under
   `header_prefix="Hotline"`), or `X-MCP-Resource-Prefix`, or `?prefix=`. A prefix is a letter,
   then letters, digits, `+`, `-` or `.`, ending in `+`, at most 64 characters.
3. **What `send_message` returns today**, in every state: one text block, the `TaskView` JSON,
   and `structuredContent`, the same dict. Nothing else.
   - A settled task (`completed`, `failed`, `cancelled`, `input_required`): `status_message` is
     the record's, or the approval prompt (MCP-11).
   - `submitted` or `working` after the wait (any mail send with `wait_seconds: 0`):
     `status_message` is `Still working; read a2a://tasks/<id>?wait=30 for completion.`
   - A member's send carries no word of its inbox.
4. **FastMCP's own client runs `send_message` as an MCP task by default.** A plain
   `client.call_tool(...)` declares the tasks extension, so the call is path A (`in_task` true)
   unless `Hotline-Tasks: off`. kubed-mcp's `_WriteThePrefix` then sees a `CreateTaskResult` and
   writes nothing, so **no `send_message` result is written on path A** (RES-14 says so). On path
   B (`Hotline-Tasks: off`) it writes every text block and every `ResourceLink.uri`, and never
   `structuredContent`.
5. **What kubed-mcp writes behind `hl+`, and what it doesn't:**

   | Channel | Written |
   |---|---|
   | instructions (DLV-11) | yes |
   | a tool's description on `tools/list` | yes |
   | a tool's input-schema descriptions (`send_message`'s `to`) | **no** |
   | a path B result's text and `ResourceLink.uri` | yes |
   | a path A result, and any `structuredContent` | **no** |
   | a `ToolError`'s text | **no** (quick-mcp#204, open) |
   | a library hook's JSON and both folder indexes (RES-13) | yes |
   | a `NotFound` reason (`NO_A2A`) and kubed-mcp's own folder miss (RES-9) | **no** |
   | `resources/list` and `resources/templates/list` descriptions | **no** |
   | the `list_resources` tool's rows | yes |
   | the `hotline` skill's text | yes |

6. **`_write` is idempotent.** An address already in the prefix's form is left alone, so Hotline
   writing `hl+a2a://…` and kubed-mcp writing it again on path B gives `hl+a2a://…`, never
   `hl+hl+`. A `resource_link` built on path A carries the prefix: `gateway.prefix()` reads the
   carried request on the worker (probed: `'hotline+'`, `in_task=True`).
7. **A plugin named like the gateway target is never written (a kubed-mcp bug).** Hotline's skill
   is `skill://hotline/hotline/SKILL.md`. Behind `hotline+`, GW-13's form is
   `skill://hotline/hotline/hotline/SKILL.md`, but `_write` takes `skill://hotline/…` for an
   address already written and leaves it plain. A `resources/read` of either form misses: the seam
   takes the prefix once (APP-19) and `_TakeThePrefix` takes it again. Only the `read_resource`
   tool reads the GW-13 form. Behind `hl+` both instructions and skill are right
   (`skill://hl/hotline/hotline/SKILL.md`, `hl+a2a://…`). So every test here uses `hl+`
   (Question 5).
8. **The 800 budget, measured** (directory mode, longest caller `<64 a>/<64 b>`, 129 characters):
   797 plain, 813 behind `hotline+` (the skill line is left plain by Found 7), 821 with the skill
   written as GW-13 says (#64's N2), 806 behind `hl+`, and 989 behind a 64-character prefix. Every
   prefix adds its length once per address: three in the directory mode, four for a member. No
   text fits 800 under every valid prefix.
9. **Where the count comes from.** `Inbox.size(box)` counts every message not yet acknowledged,
   taken or not. `_next`'s `remaining` is that size, read after it acks its own holdings, less the
   one it gives, so it counts a hook's take too. A message `_next` gave stays in the box until the
   next `_next` read acknowledges it (MCP-32). So "how many more" is `size − |pending(box,
   <key>:next)|`. A `_next` read now would give at most that many, `message` plus `remaining`. The
   key comes from the caller's address (`MemberRecords.key_of`, as `Mail.waiting` reads it), which
   works on a path A worker too, where `bound_key()` is None.
10. **Output schema.** FastMCP derives `send_message`'s output schema from `-> TaskView`. A union
    with `ToolResult` breaks it. `output_schema=TaskView.model_json_schema(mode="serialization")`
    differs only in its `title` keys, as `check_inbox` registered it (#15). `wiki/Tools.md` prints
    no output schema, and `tests/test_skeleton.py` checks the property set.

### Decided

1. **The result (MCP-11, MCP-33).** `send_message` returns `ToolResult(content=[TextContent(<the
   TaskView JSON>), *links], structured_content=<the TaskView dict>)`. The `TaskView` schema is
   unchanged; the links are content only.
2. **The links, built with kubed-mcp's `resource_link`** (RES-11: a `ResourceLink` and the line
   `<uri>: <description>`, prefix written once):
   - **A task still working** (`submitted` or `working`, where `status_message` is
     `STILL_WORKING`): `a2a://tasks/<task_id>`, `title="Task"`, `description=TASK_HINT`. No
     `?wait=` in the link: the address is the resource, and the text says `?wait=30`
     (Question 7).
   - **A proven member with mail** (`caller.bound` and `Hub.unread(...) > 0`): `a2a://inbox/_next`,
     `title="Next message"`, `description=INBOX_HINT.format(count=n)`.
   - Both: `mime_type="application/json"`, `annotations={"audience": ["assistant"]}`. The task
     link comes first.
   - Every result carries them: a send, an answer, an approval and a cancel, through
     `send_message` or an agent tool, on path A or B.
3. **The count (Found 9): `Hub.unread(tenant, agent) -> int`, which is `Mail.unread`, `size −
   len(pending(box, next_reader(key)))`, at least 0, and 0 for an address with no key.** It is
   read only for `caller.bound`, so a self-asserted `Hotline-Agent` that names a member learns
   nothing of its box. **A hint never fails the send.** A failure reading the count is one WARNING
   naming its type, and the result goes out without the inbox link. Cancellation still
   propagates.
4. **Hotline writes the prefix wherever kubed-mcp 0.12 doesn't and Hotline can (GW-11):**
   `hints.written(text) = gateway.prefixed(text, gateway.prefix())`, applied to:
   - `STILL_WORKING` in the view (structured and text alike, on both paths);
   - every `ToolError` text `refusals()` raises (POLL_*, the unknown-agent refusal), until
     quick-mcp#204 (Question 3);
   - `NO_A2A`, Hotline's one `NotFound` reason that names an address.
   Idempotence (Found 6) makes path B's second write and a later #204 harmless.
5. **Where nothing writes and Hotline can't, Hotline names no absolute address** (Question 4):
   - `send_message`'s `to` description names none. The tool's description, which is written,
     gains `a2a://agents/_index.md`.
   - `INBOX_DESCRIPTION` is relative (`a row`, `_next in this folder`), because `resources/list`
     serves it unwritten. It also stops naming a2a://inbox's folder address (#64's rule).
6. **The 800 budget (MCP-20), settled:** under 800 characters as a client receives them, with the
   longest caller and a prefix of up to 16 characters written into each address. The directory and
   agents texts are trimmed to fit (Task 5's exact lines: 740 plain, 788 behind a 16-character
   prefix). A test reads them through the server behind `abcdefghijklmno+` (Question 1).
7. **The skill** keeps its addresses plain, and kubed-mcp writes them (Found 5). It gains one line
   on each link.

### Not in scope

The A2A and HTTP doors (no gateway prefix there, and no hint). A real gateway (#67). The
`skill://hotline/hotline/…` collision, which is kubed-mcp's (Question 5). kubed-mcp's own RES-9
folder-miss text. Prefixing `resources/list` descriptions or input-schema descriptions in
Hotline's middleware, which would stand in for kubed-mcp (AGENTS.md).

## Global Constraints

- **Worktree and branch.** `/projects/kubed-io/.worktrees/hotline-66`, branch `issue-66`; the PR
  goes into `issue-63`. The `wiki/` submodule commits on its branch `issue-66`. A task that
  changes the wiki commits there first (`git -C wiki add <paths> && git -C wiki commit -S`), then
  stages the gitlink with `git add wiki`. Stage exact paths: never `git add -A`, `git add .`,
  `commit -a` or `git stash`. Commits are signed. Never push from a task.
- **Imports:** FastMCP and MCP names through `kubed.mcp` (AGENTS.md rule 2): `kubed.mcp.gateway`,
  `kubed.mcp.resources.resource_link`, `kubed.mcp.ToolResult`, `kubed.mcp.protocol.types`. Only
  `hub/mail.py` touches `Inbox`.
- **Every text that sends a model to a folder names its `_index.md`**, never the folder's own
  address. A member is never named in the instructions (MCP-20).
- **Prefix tests use `hl+`** (`PREFIX = "hl+"`), never `hotline+` (Found 7), except the upstream
  pin. A path B test sends `Hotline-Tasks: off` (Found 4). A path A test uses `call_tool_task`.
- **Every wiki-generating change regenerates** `python scripts/generate_wiki.py` (Tools,
  Resources) in the same commit.
- **The shared test Redis.** Tests use their own `hotline-test-<hex>` prefix; never `FLUSHALL`,
  `FLUSHDB`, or a delete of a key a test did not create. Never print an environment value.
- **CHANGELOG:** `[Unreleased]` only, in Task 7.
- **Every commit message names** `(#66)`.

**Setup and checks.** Every task ends with all of them green:

```bash
cd /projects/kubed-io/.worktrees/hotline-66
uv venv && uv pip install -e '.[test,build]' pip     # test_packaging runs pip
HOTLINE_TEST_REDIS_HOST=<host> .venv/bin/python -m pytest -q -p no:cacheprovider
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python scripts/generate_wiki.py --check
.venv/bin/python -m kubed.mcp.generate kubed.hotline.main:create_app --check
```

Baseline before Task 1: `3730 passed, 22 skipped`; every other check exits 0. Each task's pytest
line moves only by the tests it adds and deletes, and its report lists both.

## Review Focus

1. **A count that fails** (`Mail.unread` raises `StoreUnavailable("redis://user:pass@db:6379")`).
   Expected: the send's result as without it, no inbox link, one WARNING naming
   `StoreUnavailable`, and no record holding `user:pass` or `db`. Task 3.
2. **A caller that names a member without proving it** (`Hotline-Agent: ops/x`, no key or token),
   while `ops/x` has mail. Expected: no inbox link, and `Hub.unread` is never called. Task 3.
3. **Path A behind a prefix** (`call_tool_task`, `Hotline-Resource-Prefix: hl+`, a mail send that
   stays `submitted`). Expected: the link's uri and its text line read `hl+a2a://tasks/<id>`, and
   `status_message` names `hl+a2a://tasks/<id>?wait=30` in the JSON text and in
   `structuredContent`. The same call on path B has no `hl+hl+` anywhere. Task 3 and Task 4.
4. **A refusal after the hub accepted the send, behind a prefix** (POLL_DOWN: the store fails after
   `accept`). Expected: `…; read hl+a2a://tasks/<id>.`. With no prefix, the text is unchanged.
   Task 4.
5. **A member that took its last message with `_next` and answers it.** Expected: no inbox link
   (the count is 0: what `_next` gave is not "more"), and the answer's task is not linked (it is
   `completed`). Task 3.

---

### Task 1: Correct the spec rows on wiki `issue-66`

**Files:**
- Modify: `wiki/superpowers/specs/mcp-surface.md`, `wiki/superpowers/specs/mail.md`

**Interfaces:**
- Consumes: Decided 1 to 7.
- Produces: the rows Tasks 2 to 6 build. Each new or changed sentence is *(proposed)* until
  Task 7.

- [ ] **Step 1: Rewrite the proposed text of these rows**:
  - **MCP-8:** the `to` row's meaning stays. Add, *(proposed)*: its description names no
    address, because kubed-mcp writes no input-schema description (Decided 5).
  - **MCP-11:** add, *(proposed)*: the result's content is the output's JSON, then MCP-33's
    links. `structuredContent` is the output alone. In `status_message`, the address carries the
    request's prefix (Decided 4).
  - **MCP-13:** the proposed sentence becomes "The same address comes as a `resource_link` too
    (MCP-33), and behind a gateway both carry the request's prefix."
  - **MCP-19:** add, *(proposed)*: the `A2A is not served here` reason carries the request's
    prefix. A folder's description names no absolute address, since `resources/list` serves it
    unwritten; its `_index.md` and the `list_resources` tool are written (RES-13, RES-14).
  - **MCP-20:** "under 800 characters" becomes "under 800 characters as a client receives them:
    with the longest caller (a 129-character address) and a gateway prefix of up to 16 characters,
    which kubed-mcp writes into each address (DLV-11)". The proposed sentence becomes: "Behind a
    gateway each address in the instructions, the tool descriptions and the skill carries the
    request's prefix (DLV-11, RES-14, GW-5)."
  - **MCP-21:** add, *(proposed)*: the skill says what a result's links are.
  - **MCP-22:** add, *(proposed)*: a refusal that names an address writes it in the request's
    prefix (GW-11), and so does POLL_*'s text, because kubed-mcp 0.12 writes no `ToolError`
    (quick-mcp#204).
  - **MCP-33:** rewrite as Decided 1 to 3. "A `send_message` result ends with what to read next,
    each as a `resource_link` (RES-11) and its line of text, `<uri>: <description>`. For a task
    still `submitted` or `working`: `a2a://tasks/<task_id>`, `still working; read it with ?wait=30
    for its next change, and never resend.` For a caller that is a proven member (MCP-34) with
    mail that `_next` has not given yet: `a2a://inbox/_next`, `<n> more in your inbox; read it
    until its message is null.`, where `n` is the box's size less what `<key>:next` holds, so it
    counts a hook's take as `_next`'s `remaining` does. Each link is `application/json`, with
    `audience: ["assistant"]`; the task's comes first. A caller that only names a member gets no
    count. A count that fails is logged by type and leaves its link out; it never fails the send.
    Every result carries them: a send, an answer, an approval, a cancel, on either path. Behind a
    gateway each address carries the request's prefix, path A included, where kubed-mcp writes
    no task result (RES-14)."
  - **MAIL-3:** the proposed sentence becomes "An MCP send's result links `a2a://tasks/{task_id}`
    while the task waits for its answer (MCP-33)."

- [ ] **Step 2: Check nothing names the folder or a prefix wrongly.** Run
  `grep -nE "a2a://inbox[^/_]|a2a://agents[^/_]|hotline\+" wiki/superpowers/specs/mcp-surface.md wiki/superpowers/specs/mail.md`.
  Expected: nothing new. A text that sends a reader to a folder names its `_index.md`.

- [ ] **Step 3: Commit on the wiki branch, then the gitlink**

```bash
git -C wiki add superpowers/specs/mcp-surface.md superpowers/specs/mail.md
git -C wiki commit -S -m "docs: hints as addresses, as #66 builds them (#66)"
git add wiki && git commit -S -m "docs: wiki at #66's spec rows (#66)"
```

### Task 2: The count: `Mail.unread` and `Hub.unread`

**Files:**
- Modify: `kubed/hotline/hub/mail.py`, `kubed/hotline/hub/hub.py`
- Test: `tests/test_mail.py` (a new section after the `_next` tests; `engine` runs memory and
  Redis)

**Interfaces:**
- Consumes: `Inbox.size`, `Inbox.pending`, `next_reader`, `box_name`, `Members.key_of`.
- Produces:
  - `async def Mail.unread(self, tenant: str, namespace: str, name: str) -> int`: Found 9's
    count, `max(size - len(held), 0)`, 0 when `key_of` finds no key. It reads only.
  - `async def Hub.unread(self, tenant: str, agent: str) -> int`: `Mail.unread(tenant,
    *address(agent))`.

- [ ] **Step 1: Write the failing tests** (reuse `enrol`, `mailed`, `mail`, `service`):

```python
async def test_unread_counts_the_whole_box(hub, mail, service):
    # 3 mails to ops/x -> hub.unread(tenant, "ops/x") == 3

async def test_unread_leaves_out_what_next_gave(hub, mail, service):
    # 3 mails; mail.next -> a; unread == 2; mail.next -> b (a acked); unread == 1

async def test_unread_counts_a_hooks_take(hub, mail, service):
    # 2 mails; mail.take (reader key) gives a, never acked; unread == 2

async def test_unread_is_0_for_no_member_and_another_tenant(hub, mail, service):
    # "ops/nobody" -> 0; ops/x's mail read with tenant "other" -> 0; no inbox key made
```

- [ ] **Step 2: Run them to see them fail.** Run:
  `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_mail.py -k unread`
  Expected: FAIL, `AttributeError: 'Hub' object has no attribute 'unread'`.

- [ ] **Step 3: Implement** as Interfaces says.

- [ ] **Step 4: Run every check.** Expected: all green, `+4` tests (each runs on both engines).

- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/hub/mail.py kubed/hotline/hub/hub.py tests/test_mail.py
git commit -S -m "feat: Hub.unread, the mail _next has not given yet (#66)"
```

### Task 3: `send_message` ends with its links

**Files:**
- Create: `kubed/hotline/mcp/hints.py`
- Modify: `kubed/hotline/mcp/tools.py` (`send_message -> ToolResult`; `_answer` writes
  `STILL_WORKING`; `register` passes `output_schema` for `send_message`; the module docstring)
- Create: `tests/test_hints.py`
- Modify: every test that reads `send_message`'s `result.content[0]` alone, if any breaks
  (`grep -rn "content\[0\]" tests` and run them)

**Interfaces:**
- Consumes: Task 2's `Hub.unread`; `TaskView`, `TaskState`, `Caller`.
- Produces, in `kubed/hotline/mcp/hints.py`:
  - `JSON = "application/json"`, `AUDIENCE = {"audience": ["assistant"]}`.
  - `TASK_HINT = "still working; read it with ?wait=30 for its next change, and never resend."`
  - `INBOX_HINT = "{count} more in your inbox; read it until its message is null."`
  - `NEXT = "a2a://inbox/_next"`.
  - `def written(text: str) -> str`: `gateway.prefixed(text, gateway.prefix())` (GW-11).
  - `def task_link(task_id: str) -> list[types.ResourceLink | types.TextContent]`.
  - `def inbox_link(count: int) -> list[types.ResourceLink | types.TextContent]`.
  - `async def links(hub: Hub, caller: Caller, view: TaskView) -> list[types.ResourceLink |
    types.TextContent]`: Decided 2 and 3.
  - `def result(view: TaskView, links: list[...]) -> ToolResult`: Decided 1, the text block
    `view.model_dump_json()`.
- In `tools.py`: `send_message(...) -> ToolResult`; `STILL_WORKING` unchanged as a template.

- [ ] **Step 1: Write the failing tests** in `tests/test_hints.py`, over `over_http` (reuse
  `tests.test_visibility.over_http`, `joined_member`, `KEY_HEADER`, `TOKEN_HEADER`,
  `tests.test_inbox.mailed`, `headers_of`; `served` from `test_visibility` for the scripted
  backend; `OFF = {"Hotline-Tasks": "off"}`):

```python
def links_of(result) -> list[Any]:
    return [b for b in result.content if b.type == "resource_link"]

async def test_a_task_still_working_ends_with_its_link(served) -> None:
    # joined_member; anonymous OFF send to ops/x, wait_seconds 0 -> state "submitted";
    # [link] == links_of(r): uri f"a2a://tasks/{id}", name f"tasks/{id}", title "Task",
    # mimeType JSON, annotations.audience == ["assistant"];
    # r.content[-1].text == f"a2a://tasks/{id}: {TASK_HINT}";
    # json.loads(r.content[0].text) == r.structured_content

async def test_a_settled_task_has_no_link(served, scripted) -> None:
    # scripted [completed("hi")]: OFF send to assistant -> links_of(r) == [],
    # len(r.content) == 1

async def test_path_a_ends_with_the_same_link(served) -> None:
    # call_tool_task to ops/x, wait_seconds 0 -> result's link uri f"a2a://tasks/{id}"

async def test_a_member_with_mail_is_told_how_many_wait(served, scripted) -> None:
    # 2 mails to ops/x; ops/x (headers_of) sends to assistant (completed) ->
    # one link, uri NEXT, last text f"{NEXT}: 2 more in your inbox; read it until its
    # message is null."

async def test_what_next_gave_is_not_more(served, scripted) -> None:   # Review Focus 5
    # 1 mail to ops/x from alice; ops/x reads _next (gets it); answers alice
    # (send_message to alice) -> no inbox link, no task link (completed)

async def test_a_member_with_no_mail_gets_no_inbox_link(served, scripted) -> None:

async def test_a_caller_that_names_a_member_is_not_told_its_mail(served, scripted,
                                                                  monkeypatch) -> None:
    # Review Focus 2: ops/x has mail; Hotline-Agent: ops/x (no key) sends to assistant ->
    # no inbox link; a spy on Hub.unread was never called

async def test_a_count_that_fails_never_fails_the_send(served, scripted, monkeypatch,
                                                        caplog) -> None:
    # Review Focus 1: Mail.unread raises StoreUnavailable(SECRET_URL); the member's send
    # completes with no inbox link; one WARNING record naming "StoreUnavailable";
    # no record holds "user:pass" or "db"

@pytest.mark.parametrize("call", ["cancel", "approve", "agent_tool"])
async def test_every_result_carries_the_inbox_link(served, scripted, call) -> None:
    # ops/x with 1 mail: a cancel of its own working task, an approval, and the agents
    # mode's `assistant` tool each end with the NEXT link

def test_the_output_schema_is_the_view_s(mcp) -> None:
    # tools/list send_message.output_schema["properties"] keys == TaskView.model_fields
```

- [ ] **Step 2: Run them to see them fail.** Run:
  `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_hints.py`
  Expected: FAIL, `ModuleNotFoundError: No module named 'kubed.hotline.mcp.hints'`.

- [ ] **Step 3: Write `hints.py`** with the Interfaces above. `links` reads `Hub.unread` only when
  `caller.bound`, inside `try`. It re-raises `anyio.get_cancelled_exc_class()`. Any other
  `Exception` is `log.warning("a send's inbox count failed (%s)", type(exc).__name__)` and gives
  no inbox link. It names the type only, never the text, and records no `exc_info`.

- [ ] **Step 4: Wire it into `send_message`.** Keep `deliver` and `cancel_task` returning
  `TaskView`. `send_message` keeps the `caller` it read, and after the `refusals()` block it
  returns `hints.result(view, await hints.links(hub, caller, view))`, for the cancel and the send
  alike. `_answer` writes `hints.written(STILL_WORKING.format(task_id=...))`. In `register`, pass
  `send_message` `output_schema=TaskView.model_json_schema(mode="serialization")` (Found 10, as
  #15 registered `check_inbox`).

- [ ] **Step 5: Regenerate and run every check.** Expected: all green, and `wiki/Tools.md`
  unchanged by this task.

- [ ] **Step 6: Commit**

```bash
git add kubed/hotline/mcp/hints.py kubed/hotline/mcp/tools.py tests/test_hints.py \
  <each test file Step 1's grep changed>
git commit -S -m "feat: send_message ends with what to read next, as resource_links (#66)"
```

### Task 4: Every address Hotline sends carries the prefix

**Files:**
- Modify: `kubed/hotline/mcp/tools.py` (`refusals()` writes each `ToolError` text with
  `hints.written`; `to`'s description; the docstring)
- Modify: `kubed/hotline/mcp/library.py` (`NotFound(written(NO_A2A))`; `INBOX_DESCRIPTION`)
- Create: `tests/test_prefix.py`
- Modify: `tests/test_upstream_pins.py` (three pins), `tests/test_visibility.py` (`#65`'s
  `"a2a://inbox" in json.dumps(send.parameters)` assertion moves to the description), and any
  test quoting `INBOX_DESCRIPTION` or `to`'s description
- Modify: `wiki/Tools.md`, `wiki/Resources.md` (regenerated)

**Interfaces:**
- Consumes: Task 3's `hints.written`, `hints.task_link`.
- Produces: the texts below, verbatim.
  - `to`: `"The agent's address, <namespace>/<name> as the directory lists it (a bare name means
    default/<name>), or the `from` of a message in your inbox."`
  - `send_message`'s docstring: `"Send a message to an agent and get its message, or answer an
    approval it asked for. The agents you can reach are in a2a://agents/_index.md. A send that
    takes longer than the wait comes back as a task still working: read
    a2a://tasks/<task_id>?wait=30. A state of input_required lists pending_inputs to answer with
    another send_message carrying task_id and decision; decision='cancel' with task_id cancels a
    task. The result ends with links to what to read next."`
  - `INBOX_DESCRIPTION = "Your mail as a member, oldest first, at most 100 rows: each row is a
    message's sender and task, never its text. Read a row for one message, or _next in this
    folder to take them in order."`

- [ ] **Step 1: Write the failing tests** in `tests/test_prefix.py` (`PREFIX = "hl+"`, `P =
  {"Hotline-Resource-Prefix": PREFIX}`, `PLAIN = re.compile(r"(?<![A-Za-z0-9+.-])a2a://")`):

```python
async def test_a_working_task_s_addresses_carry_the_prefix_on_both_paths(served) -> None:
    # Review Focus 3. Path B (P + OFF) and path A (call_tool_task, P), a mail send to ops/x
    # with wait_seconds 0: link uri and last text start f"{PREFIX}a2a://tasks/{id}";
    # structured status_message == f"Still working; read {PREFIX}a2a://tasks/{id}?wait=30 for
    # completion."; json.loads(content[0].text)["status_message"] the same;
    # no "hl+hl+" in any block

async def test_with_no_prefix_nothing_is_written(served) -> None:
    # the same send without P: uri f"a2a://tasks/{id}", status_message as today

async def test_the_inbox_link_carries_the_prefix(served, scripted) -> None:
    # member with mail, P + OFF: uri f"{PREFIX}a2a://inbox/_next"

async def test_the_unknown_agent_refusal_carries_the_prefix(mcp) -> None:
    # P: send to "nobody" -> ToolError ending "Read hl+a2a://agents/_index.md to inspect.";
    # agents mode (P): calling "nobody" -> the same ending

async def test_a_refusal_after_the_accept_carries_the_prefix(served, monkeypatch) -> None:
    # Review Focus 4: as test_tools' POLL_DOWN test (the store fails after accept), with P ->
    # f"Hotline's store can't be reached; read {PREFIX}a2a://tasks/{id}."

async def test_the_no_a2a_miss_carries_the_prefix() -> None:
    # create_app(..., a2a: {enabled: False}), P: read a2a://agents/default/assistant ->
    # MCPError ending f"{PREFIX}a2a://agents/_index.md lists the agents."

async def test_no_unwritten_text_names_an_address(served) -> None:
    # P, directory and agents modes, with and without member headers:
    # json.dumps(tool.input_schema) for every listed tool, and every resources/list and
    # resources/templates/list description, hold no "a2a://" at all

async def test_every_written_text_carries_the_prefix(served) -> None:
    # P: instructions (directory, agents; member and not), each tools/list description,
    # a2a://agents/_index.md, a2a://inbox/_index.md (member), the hotline skill read at
    # skill://hl/hotline/hotline/SKILL.md: PLAIN.search(text) is None, and "hl+hl+" absent
```

In `tests/test_upstream_pins.py`, pin what Hotline writes around, one fact each. When a pin fails,
read Found 4, 5 or 7 again:
- `test_a_tool_error_s_text_is_not_written` (quick-mcp#204): a `QuickMCP` with a library whose
  tool raises `ToolError("read a2a://x")`, read behind `p+`: the text stays plain.
- `test_a_task_run_result_is_not_written` (RES-14): the same tool, `task` optional, under
  `call_tool_task`: its text stays plain.
- `test_a_plugin_named_as_the_target_is_not_written` (Found 7): Hotline behind `hotline+`: the
  instructions end `skill://hotline/hotline/SKILL.md`, and `resources/read` of it misses. Delete
  this pin when kubed-mcp fixes it.

- [ ] **Step 2: Run them to see them fail.** Run:
  `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_prefix.py`
  Expected: FAIL on the refusal and miss texts, and on `to`'s and the inbox's descriptions. The
  pins pass, because they pin today's behaviour.

- [ ] **Step 3: Implement** the texts above. `refusals()` passes every text it raises through
  `written`. That covers `str(refused)`, `POLL_*`, `STORE_*` and `FAILED`, so one place writes
  them all and none of the others is touched.

- [ ] **Step 4: Regenerate and run every check.** Expected: all green; `wiki/Tools.md` shows the
  new docstring and `to`, and `wiki/Resources.md` shows the new inbox description.

- [ ] **Step 5: Commit**

```bash
git -C wiki add Tools.md Resources.md
git -C wiki commit -S -m "docs: send_message and a2a://inbox name addresses a prefix can reach (#66)"
git add kubed/hotline/mcp/tools.py kubed/hotline/mcp/library.py tests/test_prefix.py \
  tests/test_upstream_pins.py tests/test_visibility.py <each test file changed> wiki
git commit -S -m "feat: every address Hotline sends carries the gateway prefix (#66)"
```

### Task 5: The instructions fit behind a prefix; the skill names the links

**Files:**
- Modify: `kubed/hotline/mcp/instructions.py` (the lines below; the 800 comment)
- Modify: `kubed/hotline/plugin/skills/hotline/SKILL.md`
- Modify: `tests/test_visibility.py` (the budget test; `"- Mail: answer a message you took"`
  becomes `"- Mail: answer a message with"`)

**Interfaces:**
- Consumes: nothing new.
- Produces: the instruction lines, verbatim. Every other line is unchanged.
  - `CALLER_MAIL = "- Mail: answer a message with send_message(to=<its from>, message=...), no
    task_id.\n"`
  - Both sending modes: `"- context_id: pass a message's context_id to continue it; omit it to
    start anew.\n"` and `"- A task still working: read a2a://tasks/<task_id>?wait=30, never
    resend; cancel it with decision='cancel'.\n"`
  - `directory`: `"- Approvals: answer a task in input_required with send_message(to, task_id,
    decision='approve' or 'reject').\n"`
  - `agents`: `"- Approvals: answer a task in input_required with the same tool, passing task_id
    and decision='approve' or 'reject'.\n"`
  - Measured: directory, longest caller, 740 plain, 788 behind `abcdefghijklmno+`; a member's
    directory 683 and 747; agents at most 587 and 635.

- [ ] **Step 1: Write the failing test** in `tests/test_visibility.py`:

```python
SIXTEEN = "abcdefghijklmno+"   # MCP-20's prefix room

@pytest.mark.parametrize("tools", ["directory", "agents", "off"])
@pytest.mark.parametrize("member", [False, True])
async def test_the_instructions_fit_behind_a_prefix(mcp, tools, member) -> None:
    headers = {"Hotline-Tools": tools, "Hotline-Resource-Prefix": SIXTEEN,
               "Hotline-Agent": f"{'a' * 64}/{'b' * 64}"}
    if member:
        headers[KEY_HEADER] = "mbr_" + "0" * 32
    async with over_http(mcp, headers) as client:
        text = client.instructions
    assert len(text) < 800
    if tools != "off":
        assert f"{SIXTEEN}a2a://tasks/<task_id>?wait=30" in text
        assert "skill://abcdefghijklmno/hotline/hotline/SKILL.md" in text
```

  In the skill, add one sentence each. In "A task that takes a while": "The result also ends
  with a link to the task, `a2a://tasks/<task_id>`, while it works." In "Mail": "When you are a
  member with mail waiting, a `send_message` result ends with a link to `a2a://inbox/_next` and
  how many messages wait." Extend `#65`'s skill assertion in `test_visibility.py` to require both
  addresses.

- [ ] **Step 2: Run it to see it fail.** Run:
  `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_visibility.py -k "fit_behind or check_inbox or instructions"`
  Expected: FAIL, the directory mode at 845 characters for the named caller (795 for a member).

- [ ] **Step 3: Implement** the lines and the skill sentences. The comment over `INSTRUCTIONS`
  says "each under 800 characters as a client receives them, behind a prefix of up to 16
  characters (MCP-20)".

- [ ] **Step 4: Regenerate and run every check.** Expected: all green.

- [ ] **Step 5: Commit**

```bash
git add kubed/hotline/mcp/instructions.py kubed/hotline/plugin/skills/hotline/SKILL.md \
  tests/test_visibility.py
git commit -S -m "feat: the instructions fit 800 characters behind a prefix; the skill names the links (#66)"
```

### Task 6: The hand-written docs

**Files:**
- Modify: `README.md` (where `send_message`'s result is described: it ends with links to the
  task still working and, for a member, `a2a://inbox/_next`)
- Modify: `AGENTS.md`: the Layout's `mcp/` row adds `hints.py` (a result's links, and Hotline's
  own prefix writes). Add three invariants under **Learned invariants**:
  - **A hint never fails the send.** `hints.links` reads the count only for `caller.bound`, and a
    failure there is one WARNING by type with no link.
  - **Every address Hotline writes into a tool result, a refusal or a miss's reason goes through
    `hints.written` or `resource_link`** (GW-11). kubed-mcp 0.12 writes no path A result, no
    `ToolError` and no `NotFound` reason. Both writes are idempotent, so path B's second write
    is harmless.
  - **A text that kubed-mcp serves unwritten names no absolute address:** an input-schema
    description and a library node's description (`resources/list`). The address goes in the
    tool's description or the instructions, which are written.
- Modify (wiki branch `issue-66`): `wiki/Deployment.md:39-40` (the gateway bullet: Hotline's
  results, refusals, instructions, descriptions and skill name addresses in the gateway's form;
  a gateway target named `hotline` collides with the skill's address until kubed-mcp fixes it,
  so name it something else), `wiki/Clients.md` (one line: a result's `resource_link`s)

**Interfaces:** Consumes Tasks 2 to 5. Produces nothing code reads.

- [ ] **Step 1: Edit them.**
- [ ] **Step 2: Run every check.** Expected: all green.
- [ ] **Step 3: Commit**

```bash
git -C wiki add Deployment.md Clients.md
git -C wiki commit -S -m "docs: a result's links and the gateway's form (#66)"
git add README.md AGENTS.md wiki
git commit -S -m "docs: hints as addresses in the README and AGENTS.md (#66)"
```

### Task 7: Built: drop *(proposed)*, the changelog, the design's History

**Files:**
- Modify (wiki branch `issue-66`): `superpowers/specs/mcp-surface.md`, `superpowers/specs/mail.md`,
  `superpowers/plans/2026-12-08-resources-first-design.md`
- Modify: `CHANGELOG.md` (`[Unreleased]`)

- [ ] **Step 1: The rows.** Each row #66 built states its text as built, with no *(proposed)*:
  MCP-8's `to` sentence, MCP-11, MCP-13, MCP-19's two sentences, MCP-20, MCP-21, MCP-22, MCP-33
  and MAIL-3. The old built text each replaced goes. Run
  `grep -n "(proposed)" wiki/superpowers/specs/mcp-surface.md wiki/superpowers/specs/mail.md`.
  Expected: none of these rows is listed.
- [ ] **Step 2: The design's History.** In #64's **Built** paragraph, "The `resource_link`s and
  the inbox hint (#66) and the gateway-prefix proof (#67) stay *(proposed)*." becomes "The
  gateway-prefix proof (#67) stays *(proposed)*." A new line follows #65's:

```markdown
> **Built:** hints as addresses (#66, 2026-12-XX): a `send_message` result ends with
> `resource_link`s, `a2a://tasks/{id}` for a task still working and `a2a://inbox/_next` with how
> many messages `_next` has not given yet, for a proven member. Hotline writes the gateway prefix
> where kubed-mcp 0.12 writes none (a task-run result, a refusal, a miss's reason), and names no
> absolute address where nothing writes one. The instructions fit 800 characters behind a prefix
> of up to 16. A gateway target named `hotline` leaves the skill's address unwritten, a kubed-mcp
> bug.
```

  (Adjust it to the controller's rulings on the Questions.)
- [ ] **Step 3: The changelog**, under `[Unreleased]`, each in its existing section:

```markdown
### Added
- A `send_message` result ends with what to read next, as a `resource_link` and a line of text: the task while it is still working, and `a2a://inbox/_next` with how many messages wait, for a member.

### Fixed
- Behind a gateway prefix, the addresses in `send_message`'s results and refusals carry it, a call run as an MCP task included.
```

- [ ] **Step 4: Run every check.** Expected: all green.
- [ ] **Step 5: Commit**

```bash
git -C wiki add superpowers/specs/mcp-surface.md superpowers/specs/mail.md \
  superpowers/plans/2026-12-08-resources-first-design.md
git -C wiki commit -S -m "docs: #66's rows are built (#66)"
git add CHANGELOG.md wiki
git commit -S -m "docs: hints as addresses are built; changelog (#66)"
```

---

## Self-review

- **#66's asks.** The task link (Task 3), the inbox link with its count (Tasks 2 and 3), both
  as text and `resource_link` (Task 3). The prefix in results on both paths (Tasks 3 and 4), in
  refusals and the miss reason (Task 4), and in instructions, descriptions and the skill (kubed-mcp,
  proven in Task 4's sweep; the descriptions it can't write name none, Task 4). N2's 800
  (Task 5).
- **The brief's probes.** What `send_message` returns: Found 3 and 4. What kubed-mcp prefixes:
  Found 5 and 6. Where the count comes from: Found 9 and Decided 3.
- **Types.** `Hub.unread` and `Mail.unread` (Task 2) are what `hints.links` consumes. `written`,
  `task_link`, `inbox_link`, `links`, `result`, `TASK_HINT`, `INBOX_HINT` and `NEXT` are Task 3's,
  and Task 4 uses `written`.
- **Review Focus.** 1, 2 and 5: Task 3. 3: Tasks 3 and 4. 4: Task 4.

## Questions for the controller

1. **The 800 budget (#64's N2).** No text fits 800 under every valid prefix, which can be 64
   characters (Found 8). Recommendation: MCP-20 counts what a client receives, with the longest
   caller and a prefix of up to 16 characters, and the directory and agents lines are trimmed
   (Task 5: 788 at the bound). Agentgateway targets are short words. The alternative counts
   Hotline's text before the prefix, which keeps today's lines but lets a client receive over 800.
2. **Hotline writes the prefix into its own results (Decided 4).** kubed-mcp writes no path A
   result (RES-14), and FastMCP's own client takes path A by default. Recommendation: write every
   address in a result with GW-11 and `resource_link`, `structuredContent`'s `status_message`
   included, so the JSON text and the structured output agree. This is GW-10's own instruction
   for a server's own text, not a stand-in. The alternative asks quick-mcp to write task results.
   Hotline would be its only caller, so it fails the two-user rule.
3. **The prefix in `ToolError` text before quick-mcp#204.** Recommendation: write it in
   `refusals()` with GW-11 now. It is idempotent, so #204 makes it a no-op, and a pin says when
   #204 lands. Also comment on #204 that Hotline is a second caller (with selenium-flow) and that
   a library's `NotFound` reason and kubed-mcp's own RES-9 folder miss go unwritten too.
4. **Descriptions kubed-mcp serves unwritten** (input-schema and `resources/list` descriptions).
   Recommendation: Hotline names no absolute address in them (Decided 5). `to`'s addresses move to
   the tool's description, and the inbox's description goes relative. Rewriting them in
   `HotlineVisibility` would stand in for kubed-mcp. Asking upstream has one caller. If
   selenium-flow or mcp-kb names an address in a parameter description, that would make two
   callers and an issue.
5. **The `hotline+` collision (Found 7) is a kubed-mcp bug.** Behind a target named `hotline`,
   `skill://hotline/hotline/SKILL.md` is never written, and neither form reads with
   `resources/read`. Recommendation: file a quick-mcp issue. kubed-mcp knows its own plugins'
   names, so it can tell a plain `skill://<plugin>/…` from GW-13's form. Until it is fixed, a
   deployment names its target something else. Question for Dr K: what target does the
   cluster's agentgateway give Hotline? If it is `hotline`, #67 needs the fix, or a renamed
   target, first.
6. **The count (Decided 3).** Recommendation: what `_next` has not given yet, including a hook's
   take, as `_next`'s `remaining` counts it. It goes only to a proven member, and only when above
   0. The alternative also links `_next` when its only content is the message `_next` already
   gave, so a model reads once more and acknowledges it. That would address #65's I-2 at the
   cost of one read per answer. But MCP-33 says "mail waiting", and #65 already acknowledges on
   leave.
7. **The link's shape.** Recommendation: kubed-mcp's `resource_link` format, `<uri>:
   <description>`, so the line reads `a2a://inbox/_next: 2 more in your inbox; read it until its
   message is null.`, not the design's "2 more in your inbox: a2a://inbox/_next". The task link
   has no `?wait=`: the link names the resource, and its text says `?wait=30`. Both are
   `audience: ["assistant"]`.
8. **The output schema (Found 10).** Recommendation: `send_message -> ToolResult` with
   `output_schema=TaskView.model_json_schema(mode="serialization")`, as `check_inbox` was
   registered. The listed schema gains `title` keys; no page prints it. The alternative keeps
   `-> TaskView` and returns a `ToolResult` anyway, which FastMCP accepts. The schema then stays
   byte-identical, but the annotation is wrong.

## Controller rulings (2026-12-09)

Q1 to Q8 are taken as recommended.

- **Q1.** The 800-character budget counts what the client receives: the longest caller, behind a prefix of up to 16 characters.
- **Q2.** Hotline writes the prefix into its own path A results, including `status_message`.
- **Q3.** `refusals()` writes the prefix now. Comment on quick-mcp #204 that Hotline is a second caller, and that `NotFound` reasons and kubed-mcp's folder-miss text also go unwritten.
- **Q4.** Input-schema and `resources/list` descriptions name no absolute address, so `to`'s addresses move into the tool description.
- **Q5.** File the `hotline+` skill collision on quick-mcp. Hotline isn't behind the cluster's agentgateway yet: only selenium-flow and kb are routes there. So its target is a future choice. Tests and #67 use `hl+`, and the deployment doc recommends a target other than `hotline` until the fix lands.
- **Q6.** "N more" is what `_next` hasn't given yet, a hook's take included. It's shown only to a proven member, and only when above 0. #65's leave-ack already covers I-2.
- **Q7.** The `<uri>: <description>` link line. Neither link carries `?wait=`. Both are `audience: ["assistant"]`.
- **Q8.** `send_message -> ToolResult` with `output_schema=TaskView.model_json_schema(mode="serialization")`.

Execution: one Opus implementer per batch, one commit per task. Batch A is Tasks 1–3, batch B is Tasks 4–5, batch C is Tasks 6–7. Then a final review, and a PR into `issue-63`.
