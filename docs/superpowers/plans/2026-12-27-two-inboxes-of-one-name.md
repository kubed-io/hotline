# Two inboxes of one name: Implementation Plan (#154)

> **History.** Planned on 2026-12-27 on the branch `issue-154`, against `issue-142` at af6cb8e
> (with #150, #151, #152, #153 and #160 merged). It is wave 5 of the epic's plan (its row 12)
> (`2026-12-25-one-inbox-per-name.md`). The spec is the wiki's `superpowers/specs/`, which the epic's
> agent approved for Dr K: AUTH-3 to AUTH-5 (`auth.md`), MAIL-24 to MAIL-26 (`mail.md`), CFG-19's
> `listener` (`config.md`), HTTP-6 and MAIL-35's narrowing, MCP-40's `address`, and the
> full-address halves of MCP-7 and HTTP-2.
>
> This round finished those rows rather than replacing them. It added the epic agent's three
> points to AUTH-3: the admin's subject is one no JWT can be; it is the same subject whenever
> sign-in is on; and the `sub` shows nowhere beyond AUTH-7's sender and MAIL-24's user part. It
> wrote the identity's form, the inbox record's new fields and the per-name index into STA-1's
> paragraph (`state.md`). MAIL-24 gained the user part's slug, the collision rule and what happens
> when a name gains a second inbox. MAIL-25 gained full addresses in routes, selections and accept
> lists. MCP-25 gained an agent tool's name for a full address, and MCP-41 the covered name's
> refusal text. Each of those is *(proposed)*.
>
> The epic's agent approved the plan with two fixes, folded in after its approval. A full address
> names its inbox whether or not it is shown (decisions 4 and 5): matching goes through each
> inbox's own full address, never the shown one. A tool name built from a full address clashes
> with others by `Directory.select`'s rule (decision 9). MAIL-24 and MCP-25 say both.
>
> The approved sketch had nine tasks. This plan has seven: the display function goes with the
> records that feed it, and notifications and outcomes go with the tasks that change what they key
> and show. The spec carries no history; this plan holds the order and the decisions. Line numbers
> were checked against the branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Two callers that give one name, but differ in person or client, each get their own inbox,
tasks and conversations. What Hotline shows stays the plain name until the name is shared.

**Architecture:** A caller's address becomes its *identity*,
`<namespace>/<name>@<subject>.<client>` (STA-1's paragraph). Every key builder and record already
takes the caller's address string, so they all split callers with no change of their own. What
Hotline *shows* is computed apart from that, by one function over a per-name index of inboxes. A
plain or full address a sender gives is *resolved* to an identity in `Directory`.

**Tech Stack:** Python 3.11+, pydantic, kubed-mcp 0.17 (`kubed.mcp.auth.principal`,
`kubed.mcp.client.current`, `kubed.mcp.auth.OidcSettings`), pytest.

**Spec:** the wiki's `superpowers/specs/` rows above.

---

## Design

### Decided

1. **The identity is the caller's address** (AUTH-3, STA-1). `Caller.agent` holds it, and
   `Caller.name` is its plain `<namespace>/<name>`. `named` reads the name. Its parts:
   - `<subject>` is the first 16 hex digits of SHA-256 of `token:admin` for the server token's
     admin, or of `oidc:<sub>` for a JWT. It is empty for kubed-mcp's `anonymous` principal (no
     auth, stdio) and when there is no principal. kubed-mcp already refuses a JWT whose `sub` is
     `admin` (`Principal.__post_init__`, `_RESERVED`). The `token:` and `oidc:` prefixes keep the two
     apart even if that changes, and the admin's hash doesn't depend on `oidc` being set (AUTH-3).
   - `<client>` is AUTH-4's: `client_slug(kubed.mcp.client.current().name)`, which is `other` when
     the name is None. kubed-mcp reads `Hotline-Client` itself, since the header prefix is
     `Hotline`. An A2A caller's client is always `a2a`.
   - A no name (`NO_NAMES`) keeps its plain address as its identity, as A2A-8's one `a2a` caller
     does today (AUTH-3). A covered name's identity is plain too (MAIL-26, decision 6).
   - A name a configured agent holds gets an identity like any other name. It has no inbox
     (MAIL-15), so `Inboxes` and `TaskRecords._unmailed` check `plain(identity)`.
2. **The carry holds the identity.** `carried()` writes `caller.agent` to `hotline-carried-agent`.
   A worker's `caller_of()` reads it back and checks it with `identity.is_identity`. A live request
   still reads only `Hotline-Agent`, which stays a plain name (MCP-1): a full address there is
   `BAD_AGENT`. So a worker whose bearer has expired since keeps its identity.
3. **The inbox record says who the inbox is.** `InboxRecord` gains three fields, all None for a
   plain identity:
   - `user`: MAIL-24's user part. It is `user_slug(sender.username)` for a JWT, `admin` for the
     token's admin while `oidc.issuer` is set, and None without OIDC.
   - `sub`: `user_slug(sender.subject)` for any signed-in caller (the admin's is `admin`), so the
     collision rule can show it. This is a record's value, never a key.
   - `client`.

   A touch passes the whole `Caller`. `Inboxes` takes kubed-mcp's `OidcSettings` to tell whether
   OIDC is on.

   `t:<tenant>:names:<namespace>/<name>` (`records.names_key`) lists the identities of a name's
   inboxes. It is kept exactly as `idx:inboxes` is: joined on make and refresh, pruned by
   compare-and-set, with the same TTL and the same cap (`INBOX_INDEX_MAX`).
4. **Two functions over one rule (MAIL-24).**
   - `Inboxes.full(tenant, identities) -> dict[str, str]` gives each identity's own full address,
     always, whether or not its name is shared: the one that names it (MAIL-25).
   - `Inboxes.shown(tenant, identities) -> dict[str, str]` gives what is shown. That is the plain
     `display(*address(name))` for a plain identity, or for one whose name has at most one live
     inbox, and its `full` otherwise.

   `full`'s rules, in order:
   - The full address is `<display>@<user>.<client>`, or `<display>@<client>` when `user` is None.
   - Two identities of one name and one client with equal `user` and different subjects both show
     their `sub`. So does a record whose `user` is None while OIDC is on (a user name with no letter
     or digit). Where `sub` is None too, or two still share one, the user part is the identity's
     16-hex subject part.
   - An identity whose record is gone is `<display>@<client>`.

   Every shown address goes through `shown`, a refusal's included. Every match of a full address
   goes through `full`: `to` (Task 2), selection and accept-list items (Task 4) and the A2A route
   and card (Task 5). `views.py` stays synchronous:
   each view takes the shown text as an argument.
5. **Resolution is `Directory.resolve(tenant, to, *, caller) -> str`** (MAIL-25). It returns the
   identity a `to` names:
   - A configured agent's address, a no name and a covered name resolve to their plain address.
   - A full address (`<name>@<user>.<client>`, `<name>@<client>`) resolves to the one identity
     whose `full` equals it, however many inboxes its name has. None matching is `UnknownAgent`.
   - A plain name with one inbox resolves to it. With several, it resolves to the one whose
     subject is `caller`'s, when that subject has exactly one. Otherwise it is `UnknownAgent`,
     worded by the template `SHARED = "'{agent}' names several inboxes. Send to one of: {listed}."`,
     where `listed` is the shown full addresses.
   - A plain name with none resolves to itself, and `card` then finds it unknown or covered, as
     today.

   `Directory.card` resolves first. An inbox's `AgentCard` gains `inbox:
   SkipJsonSchema[str | None] = Field(None, exclude=True)`, which holds the identity, and its
   `name` is the shown name part. So `display(card.namespace, card.name)` is the shown address
   everywhere a card is shown. `Hub.accept` takes `agent = card.inbox or canonical(request.to)`.
6. **A covered name belongs to its listener** (MAIL-26, CFG-19).
   - `Directory.own(caller) -> Caller` is the one check. Under a covered name it returns the
     caller with `agent` set to the plain name when the caller is a covering entry's `listener`
     (`sender.subject` or `sender.username` equals it), or when OIDC is off. Any other caller
     raises `NotListener`, a `HotlineError` that carries MCP-41's new text.
   - Under any other name, `own` returns the caller as it is.
   - `a2a://agents/_me` answers such a caller as it answers one with no name, with the covered
     name's words as `text` (MCP-40).
   - Every door calls `own` once, on the caller it read:
     - `HotlineVisibility.on_request` skips the touch;
     - `on_call_tool` refuses a send with the text;
     - `mcp/library.py`'s `scoped` turns it into the plain miss;
     - `send_message` and `cancel_task` call it in their body;
     - `instructions.py` treats it as no name;
     - A2A answers `-32602`;
     - `GET /agents` and `POST /inbox/refuse` skip the touch.
   - `components.py:192`'s recipe becomes an async factory that returns
     `await hub.directory.own(caller_of())`.
7. **An answer by `task_id` passes** when its `to` resolves to the task's caller, or when `to` is
   plain and is the task's caller's name. A message's asker may have gained a second inbox since it
   asked, and its `task_id` must still work (MAIL-24). `_answer_mail`, the redelivery check and
   `_complete` compare identities; `_answered` (no `task_id`) resolves `to` first.
8. **Who may refuse** (HTTP-6, MAIL-35, AUTH-5) is:
   - a caller of the box identity's subject, by `identity.parts(...).subject`, from any client,
     since the refusal needs no name;
   - for a covered box (a plain identity), its listener;
   - the admin, for any box. The refusal is no request under the covered name, so MAIL-26 doesn't
     refuse the admin here.

   Anyone else gets `404`, as an unknown task does.
9. **An agent tool's name** for an inbox shown by a full address is that address with `/` written
   `__` and `@` and `.` written `_` (MCP-25). A clash with another agent tool's name goes through
   `Directory.select`'s existing rule, as any name does: a glob clash renames it
   `<namespace>__<name>`, and an exact clash is refused. No special case is written for it. Names
   and aliases are slugs, so `_` comes only from `@` or `.`, and `__` only from `/`. A full
   address's tool name therefore equals no other agent tool's today, and the rule only has to stay
   in its path. "Share a name" in that rule means equal tool names (MCP-25). One that equals a
   Hotline tool's name is left out and logged, as one past 64
   characters is.
10. **Callers with no name stay one caller each** (AUTH-3, AUTH-5), as MCP-37 and A2A-8 say today.
   Their tasks are not split by subject: an `open:` list from such an asker must still be found
   by an answer to the plain `to` it can only give (MAIL-33).

### Global Constraints

- Each task builds its own rows and takes their *(proposed)* off. It deletes a Mismatch it ends
  and rewords one it changes. It adds its user-facing line to `[Unreleased]` in `CHANGELOG.md`.
  It keeps true the `AGENTS.md` lines and the wiki pages that describe what it changes:
  `Inboxes-and-Mail.md`, `Clients.md` and `Configuration` (through
  `wiki/notes/Configuration.notes.md`).
- Every new key goes through a `hub/records.py` builder and `domain.tenant_key`. The `sub`
  itself is never in a key or a log line.
- No task changes a file under `.github/`.
- The wiki: before its first wiki edit, each task checks
  `git -C wiki merge-base --is-ancestor <issue-142's wiki commit> HEAD`. If `issue-142`'s wiki
  moved, it merges that commit inside `wiki/` as a real merge with both parents, and pushes that
  wiki commit before the pointer is committed.
- The checks every task passes:
  - `ruff check .`
  - `ruff format --check .`
  - `pytest`
  - `python scripts/generate_wiki.py --check`
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - model-docs' check: `python3 <model-docs>/scripts/check.py wiki/superpowers/specs`, the script
    of the ultrapowers plugin's `skills/model-docs`. It prints `ok`, or only the four
    `Specification.md` link problems the base has.

  A task that changes the config or a route first runs `python scripts/generate_wiki.py` and
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --write`.

### Review Focus

1. **A user name with no letter or digit** (`李`, `—`): its full address shows its `sub`'s slug,
   never an empty user part (Task 1).
2. **An old task's caller whose inbox was forgotten** while its name has other inboxes: its message
   `from` shows `<name>@<client>`, and the read never fails (Task 1).
3. **A `Hotline-Client` of `my.app_x`** gives the client `my-app-x`. One kubed-mcp refuses
   gives `other`, and in neither case is the request refused (Task 2).
4. **An answer by `task_id` with the plain name** after the asker's name became shared still
   completes the task (Task 2).
5. **A glob notifier `*/*`** never treats a non-plain identity as covered. Coverage is always asked
   of `plain(identity)` (Task 6).

---

### Task 1: The identity, the inbox record, and the full and shown addresses

**Files:**
- Create: `kubed/hotline/domain/identity.py`, `tests/test_identity.py`
- Modify: `kubed/hotline/domain/records.py:85-92` (`InboxRecord`), `kubed/hotline/domain/__init__.py`
- Modify: `kubed/hotline/hub/records.py:178-212` (add `names_key`), `:1338-1477` (`InboxRecords`)
- Modify: `kubed/hotline/hub/inboxes.py` (`named`, `shown`; `OidcSettings` injected)
- Test: `tests/test_identity.py`, `tests/test_inboxes.py`

**Interfaces:**
- Produces, in `domain/identity.py` (pure; it imports `config.canonical`/`address`/`display` the
  way `caller.py` does):
  - `OTHER = "other"`, `A2A_CLIENT = "a2a"`
  - `subject_part(kind: str | None, subject: str | None) -> str`
  - `client_slug(name: str | None) -> str`: lowercased; `.` and `_` become `-`; leading and
    trailing hyphens are stripped; empty gives `OTHER`
  - `user_slug(text: str) -> str | None`: lowercased; each run of anything but `[a-z0-9]` becomes
    `-`; stripped of hyphens; at most 63 characters; None when empty
  - `identity_of(name: str, subject: str, client: str) -> str`
  - `Parts(NamedTuple)`: `name: str`, `subject: str | None`, `client: str | None`
  - `parts(identity: str) -> Parts`, `plain(identity: str) -> str`, `is_identity(value: str) -> bool`
  - `full_address(shown_name: str, user: str | None, client: str) -> str`
- Produces, in records: `InboxRecord.user`, `.sub`, `.client` (`str | None = None`);
  `names_key(tenant, name)`;
  `InboxRecords.touch(tenant, address, *, user=None, sub=None, client=None)` and `refresh(...)` with
  the same keywords, both joining `names:`; `InboxRecords.named(tenant, name) -> list[InboxRecord]`,
  pruned as `listing` is.
- Produces, in `Inboxes`: `named(tenant, name) -> list[str]` (identities),
  `full(tenant, identities: Iterable[str]) -> dict[str, str]` and
  `shown(tenant, identities: Iterable[str]) -> dict[str, str]` (decision 4).

**Seams:**
- `domain.identity`'s functions. The tests catch the hash's length and its `token:`/`oidc:`
  split, slugs of dotted clients and unusual user names, and the round trip of `parts`.
- `InboxRecords` (the `engine` fixture). The tests catch the `names:` join, its pruning of a
  forgotten inbox, and a race of two makes on the `racy` fixture.
- `Inboxes.full` and `Inboxes.shown`. The tests catch a full address while one inbox exists;
  `shown` plain while one inbox exists and full once two exist; the collision rule; the missing
  record; and plain again after the second is forgotten.

- [ ] **Step 1: Pure tests in `tests/test_identity.py`**, with literals from the spec:
  - `test_admin_and_a_jwt_named_admin_are_apart`:
    `subject_part("token", "admin") != subject_part("oidc", "admin")`; both are 16 hex digits.
  - `test_the_admin_hash_is_fixed`: `subject_part("token", "admin")` equals
    `hashlib.sha256(b"token:admin").hexdigest()[:16]`, a literal written into the test.
  - `test_no_auth_has_no_subject_part`: `subject_part("anonymous", "anonymous") == ""` and
    `subject_part(None, None) == ""`.
  - `test_client_slug`: `client_slug("my.app_x") == "my-app-x"`, `client_slug(None) == "other"`,
    `client_slug("claude") == "claude"`.
  - `test_user_slug`: `user_slug("Dana Smith") == "dana-smith"`,
    `user_slug("dana@example.com") == "dana-example-com"`, `user_slug("李") is None`.
  - `test_parts_round_trip`:
    `parts(identity_of("web/docs", "ab12…", "claude")) == ("web/docs", "ab12…", "claude")`;
    `parts("default/docs") == ("default/docs", None, None)`; `is_identity("docs@x")` is False.
- [ ] **Step 2: Records and `shown` tests in `tests/test_inboxes.py`:**
  - `test_names_index_lists_each_inbox_of_a_name`
  - `test_names_index_drops_a_forgotten_inbox`
  - `test_full_is_given_while_one_inbox`: `docs@dana.claude` while `shown` is `docs`
  - `test_shown_is_plain_while_one_inbox`
  - `test_shown_is_full_once_two`: `docs@dana.claude`, and `docs@claude` with no user part
  - `test_shown_uses_the_sub_on_a_shared_user_part`
  - `test_shown_uses_the_subject_part_when_the_sub_has_no_letter_or_digit`
  - `test_shown_of_a_forgotten_identity`
  - `test_shown_is_plain_again_after_the_second_is_forgotten`
- [ ] **Step 3: Implement**, and run `pytest tests/test_identity.py tests/test_inboxes.py`
  (expected: PASS) and then the checks.
- [ ] **Step 4: The spec.** The `names:` row stays *(proposed)* in STA-1's paragraph until Task 2;
  no row loses its mark here.

### Task 2: The caller is its identity (AUTH-3, AUTH-4, AUTH-5, MAIL-25 for `to`)

**Files:**
- Modify: `kubed/hotline/caller.py`:
  - `Caller` (`:64-92`) gains `client: str = OTHER` and `subject: str = ""`, and the properties
    `name` and `named`;
  - `caller_of`, `carried` and `_agent`;
  - `name_of` and `process_name` are replaced by `touching_of(request) -> Caller | None`.
- Modify: `kubed/hotline/hub/hub.py`:
  - `touch` (`:1937`) becomes `touch(tenant, caller: Caller)`;
  - `accept` (`:456`; the lookup is at `:531-575`) resolves `to`;
  - `_answer_mail` (`:631`, its check at `:653`), the redelivery check (`:692-694`), `_complete`
    (`:710`, its check at `:733`) and `_answered` follow decision 7.
- Modify: `kubed/hotline/hub/inboxes.py`: `touch(tenant, caller)`, and `plain()` in the
  `_configured` checks.
- Modify: `kubed/hotline/hub/records.py:351`, `:510` (`_unmailed` by `plain`).
- Modify: `kubed/hotline/hub/directory.py`: `resolve`, `card` (`:322`), `inbox_card` (`:57`),
  `_reaches` (`:81`).
- Modify: `kubed/hotline/domain/cards.py` (`AgentCard.inbox`).
- Modify: the touch sites `mcp/visibility.py:248`, `a2a/routes.py:81`, `a2a/rpc.py:227-234`,
  `http/routes.py:100` and `http/inbox.py:51`.
- Modify: `tests/fakes.py`. `CALLER_ID` is the tester's identity, written as a literal:
  `default/tester@.<client>`, where `<client>` is what kubed-mcp makes of the in-process
  client's `clientInfo`. That is `other` unless kubed-mcp knows its name: check it once, with
  `client.current()` in a served call. The 22 `f"default/{CALLER}"` sites take `CALLER_ID`.
- Modify: `tests/test_names_e2e.py:44-92` (`runner`: one identity per client).
- Test: `tests/test_callers_e2e.py` (new), `tests/test_caller.py`, `tests/test_signin.py`
- Spec: AUTH-4 loses *(proposed)*, as do MCP-37's and MCP-1's table rows, DOM-8's two notes and
  STA-1's paragraph. AUTH-3 keeps its mark until Task 6 (covered names), AUTH-5 until Task 7 (the
  refusal), and MAIL-25 until Task 5 (routes and selections).

**Interfaces:**
- Consumes: Task 1's `identity` functions and `Inboxes.named`, `full` and `shown`.
- Produces:
  - `Caller.name -> str` and `Caller.named -> bool`;
  - `Directory.resolve(tenant: str, to: str, *, caller: Caller | None = None) -> str`;
  - `AgentCard.inbox`;
  - `Hub.touch(tenant: str, caller: Caller) -> None`;
  - `caller.touching_of(request: Request | None) -> Caller | None`: None for a no name or a bad
    header, and never raises.

**Seams:**
- MCP end to end (`tests/served.py`'s `serving`, two clients that differ by `Hotline-Client` and
  two people on the `issuer` fixture). The tests catch shared mail, tasks, conversations, queues
  and outcomes; a full address reaching its own inbox; and a plain name resolving or refusing.
- `caller_of` and `carried` (`tests/test_caller.py`). The tests catch the identity's parts per
  principal, `Hotline-Client`, a full address in `Hotline-Agent` refused, and the worker reading
  the carry.

- [ ] **Step 1: Tests in `tests/test_callers_e2e.py`:**
  - `test_two_clients_of_one_name_share_nothing`: `docs` from `Hotline-Client: claude` and from
    `antigravity`. Mail sent to each full address lands only there; `a2a://inbox` of each lists
    only its own; a `task_id` or `context_id` of one is not found to the other (MCP-18); an
    outcome goes to the sender's own inbox (MAIL-34).
  - `test_two_people_of_one_name_share_nothing`: as above, with two JWTs of one client.
  - `test_a_plain_name_reaches_the_senders_own`: the subject with one inbox of `docs` sends
    `to="docs"` and reaches its own.
  - `test_a_full_address_reaches_the_only_inbox`: while `docs` has one inbox, `to` set to its
    full address reaches it.
  - `test_a_shared_plain_name_is_refused_with_the_full_addresses`: the text is
    `'docs' names several inboxes. Send to one of: docs@claude, docs@antigravity.`
  - `test_an_answer_by_task_id_survives_a_second_inbox` (Review Focus 4).
  - `test_the_admin_keeps_its_inboxes_when_oidc_is_added`: one app with the token alone, and one
    with the token and `oidc`, on one store. The admin's task from the first is read by the
    second.
  - `test_an_expired_bearer_keeps_the_workers_identity`: an MCP task whose JWT expires before its
    worker runs is still found as the sender's.
- [ ] **Step 2: Tests in `tests/test_caller.py`:**
  - `test_a_full_address_in_hotline_agent_is_a_bad_header`
  - `test_a_client_header_with_dots_is_a_slug` (Review Focus 3)
  - `test_a_no_name_is_plain`
- [ ] **Step 3: Implement.** Run the tests above, then the whole suite. Expect every test that
  seeded `default/tester` to pass once it takes `CALLER_ID`.
- [ ] **Step 4: The spec and docs:**
  - the marks above;
  - `Clients.md`: a client's own inbox under one name, and `Hotline-Client`;
  - `AGENTS.md`: the bullet "The caller is an address" becomes "The caller is an identity"
    (decisions 1 and 2); "An address is canonicalised only through `config.address()`" says
    records and keys hold identities; the touch bullet names `touching_of`; the accept-list
    bullet's "a caller is matched by its address alone" names MAIL-25's items;
  - `CHANGELOG.md`.

### Task 3: Every shown address through `shown` (MAIL-24, MCP-7, HTTP-2, MCP-40)

**Files:**
- Modify: `kubed/hotline/views.py`:
  - `:101` (`TaskView.agent`), `:168` (`MessageView.from_`) and `:203` (`OutcomeView.from_`);
  - `:228-244` (`MeView.of` takes `address: str | None` beside `agent`).
- Modify: `kubed/hotline/mcp/library.py:189-231`, `:310-316` (rows, `_me`).
- Modify: `kubed/hotline/hub/mail.py:72` (`no_answer`) and `:164` (the box's `from`).
- Modify: `kubed/hotline/hub/notifications.py:291-295` and its log line at `:250` (which logs the
  index, never the address).
- Modify: `kubed/hotline/hub/directory.py`:
  - `:207`, `:282-287` (`unknown`) and `:377`;
  - `_inbox_cards` (`:74`) builds the shown names through `shown`.
- Modify: `kubed/hotline/hub/hub.py:555` (`shown`) and `:700` (`SEVERAL_OPEN`).
- Modify: `kubed/hotline/mcp/tools.py:209` and `kubed/hotline/mcp/inputs.py:46`.
- Test: `tests/test_shown_e2e.py` (new)
- Spec: MAIL-24, MCP-7's and HTTP-2's full-address paragraphs and MCP-40's `address` lose
  *(proposed)*.

**Interfaces:**
- Consumes: `Inboxes.shown` and `AgentCard.inbox`.
- Produces: every view constructor that shows an address takes the shown text from its caller;
  none calls `display` on an identity.

**Seams:**
- MCP and HTTP end to end. One test catches any place that still shows a raw identity or a stale
  plain name.

- [ ] **Step 1: `test_a_second_inbox_changes_every_shown_address_and_back`.** It reads, for one
  name, before a second inbox exists, while it exists, and after it is forgotten (move the clock
  past `mail.inbox_ttl`, or delete its record through `InboxRecords`):
  - the `a2a://agents/_index.md` row;
  - `GET /agents`;
  - `_me`'s `address` (`name` stays plain);
  - a message's `from` in `a2a://inbox/{id}`;
  - an outcome's `from`;
  - a notification's `address` and `from.name`, through a fake notifier added with
    `NOTIFIERS.add`;
  - an unknown-agent refusal's list.

  Each shows `docs`, then `docs@claude`, then `docs` again. A full address contains no hex
  digest anywhere.
- [ ] **Step 2: `test_mail_waiting_in_the_first_inbox_survives_the_second`.** A message waits in
  `docs` (one inbox). Then a second client of `docs` connects. The first takes the message with
  `next` and answers by `task_id`: nothing is lost or given twice.
- [ ] **Step 3: Implement**, then run the checks and `python scripts/generate_wiki.py`, since the
  folder descriptions may change.
- [ ] **Step 4: Docs.** `Inboxes-and-Mail.md` gets a paragraph on full addresses and what a
  second inbox changes; then `CHANGELOG.md`.

### Task 4: Selections, accept lists and agent tools by full address (MAIL-25, MCP-25)

**Files:**
- Modify: `kubed/hotline/domain/selection.py`:
  - the grammar: an exact item may be a full address (`docs@dana.claude`, `web/docs@claude`); a
    glob with `@` stays a bad item, with the grammar's own text;
  - `SelectionItem.matches` takes the name and, for an inbox or a caller with one, its own full
    address (`Inboxes.full`, never the shown one): a plain exact item matches by name, a full one
    by that full address whether or not the name is shared, and a glob by name only.
- Modify: `kubed/hotline/hub/directory.py` (`_chosen` `:120-158`, `_named` `:192-256`,
  `_accepting` `:259-267`).
- Modify: `kubed/hotline/mcp/visibility.py:203`. An inbox tool's `to` is the inbox's full address
  (`Inboxes.full`), which always reaches it. Its name follows the shown address (MCP-25): an exact
  full item that selects the only inbox of `docs` gives the tool `docs`.
- Test: `tests/test_selection.py`, `tests/test_agent_tools.py`, `tests/test_accepts.py` (or
  wherever TNT-12's tests live today)
- Spec: MCP-25's new paragraph and TNT-12's note lose *(proposed)*.

**Interfaces:**
- Consumes: Task 2's `resolve`, Task 1's `Inboxes.full` and Task 3's shown cards.
- Produces: `Directory.select` lists one tool per inbox of a shared name, named per decision 9.

**Seams:**
- `Directory.select`, `Directory.require` and the agents-mode `tools/list` and `tools/call`.
  The tests catch a plain item that selects every inbox of a name, a full item that selects one,
  a glob that matches names only, and an accept list that refuses one client of a name.

- [ ] **Step 1: Tests:**
  - `test_a_plain_item_selects_every_inbox_of_the_name`
  - `test_a_full_item_selects_one`
  - `test_a_full_item_selects_the_only_inbox`: one inbox of `docs`, item `docs@dana.claude`
  - `test_a_full_accept_entry_takes_that_caller_while_its_name_has_one_inbox`
  - `test_a_full_address_is_an_exact_item`
  - `test_a_glob_never_matches_a_user_or_client_part`: `docs@*` is a bad item
  - `test_an_agent_tool_of_a_shared_name_is_named_by_its_full_address`: `docs_dana_claude`
  - `test_a_tool_name_that_is_hotlines_own_is_left_out`: name `send`, client `message`
  - `test_an_exact_full_item_for_the_only_inbox_names_its_tool_plainly`: the tool is `docs`, and
    a call reaches that inbox
  - `test_full_address_tool_names_keep_their_names_under_the_clash_rule`: `*/*` selects the inboxes
    `docs@claude` and `docs@codex` and the one inbox of `web/docs`, beside a configured `docs`
    in `ops`. The tools are `docs_claude`, `docs_codex`, `web__docs` and `ops__docs`: the two
    plain `docs` are renamed by the glob rule, and the full addresses keep their names.
  - `test_an_accept_list_with_a_full_address_takes_only_that_caller`
- [ ] **Step 2: Implement**, then run the checks.
- [ ] **Step 3: Docs.** `Tenants-and-Selections.md` gets full addresses in selections and accept
  lists; then `CHANGELOG.md`.

### Task 5: A2A by full address (MAIL-25, AUTH-4's `a2a`)

**Files:**
- Modify: `kubed/hotline/a2a/routes.py:98-195`: the path's `{name}` takes a full address. Its
  converter already matches any run of characters without `/`, so this is resolution only.
- Modify: `kubed/hotline/a2a/rpc.py:171` (`_exists`) and `kubed/hotline/a2a/service.py:99`,
  `:236` and `:244-251`.
- Modify: `kubed/hotline/mcp/library.py:322-345`: `a2a://agents/{namespace}/{name}` takes a full
  address, so its `_slug` check accepts one.
- Modify: `tests/test_signin.py:46-56`: `DOORS` gains `("GET", "/agents/default/docs@claude" + CARD,
  None)` and `("POST", "/agents/default/docs@claude/a2a", GET_TASK)`. The `401` comes before any
  Hotline code, so no inbox needs to exist.
- Test: `tests/test_a2a_e2e.py` (or the A2A end-to-end module there is), `tests/test_signin.py`
- Spec: MAIL-25 loses *(proposed)* and its Mismatch.

**Interfaces:**
- Consumes: `Directory.resolve` (which matches a full address through `Inboxes.full`) and
  `AgentCard.inbox`. A route's `{name}` goes to `Directory.card`, which resolves it to the
  identity first and builds the card with its shown name. So a card fetched by a full address
  while the name has one inbox shows the plain name, and its `inbox` is the identity.

**Seams:**
- A2A's HTTP routes end to end. The tests catch a card and a send by full address, a shared
  plain name on a route refused as unknown (`404`), and two A2A callers of one name, each its own.

- [ ] **Step 1: Tests:**
  - `test_a_card_by_full_address`: its `supportedInterfaces[].url` ends
    `/agents/default/docs@claude/a2a`
  - `test_a_send_by_full_address_lands_in_that_inbox`
  - `test_a_card_and_a_send_by_full_address_while_one_inbox`: the route resolves through
    `Inboxes.full`
  - `test_a_shared_plain_name_on_a2a_is_404`
  - `test_two_a2a_callers_of_one_name_share_nothing`: `Hotline-Agent: docs` with two JWTs;
    `GetTask` of the other's task is `-32001`
- [ ] **Step 2: Implement**, then run the checks.
- [ ] **Step 3: Docs.** `CHANGELOG.md`.

### Task 6: Covered names belong to their listener (MAIL-26, CFG-19, MCP-41)

**Files:**
- Modify: `kubed/hotline/notifiers/base.py:28-57` (`NotifierConfig.listener: str | None`).
- Modify: `kubed/hotline/config.py:279-291`. A root check: `listener` is required when
  `oidc.issuer` is set and is left out without it. Its text quotes no value and names the entry by
  position.
- Modify: `kubed/hotline/notifiers/registry.py` (`listeners(namespace, name) -> set[str]`).
- Modify: `kubed/hotline/hub/directory.py` (`own`, and `NotListener` in `domain/errors.py`).
- Modify: `kubed/hotline/components.py:192`: the `Caller` recipe is async through `own`.
- Modify: `mcp/visibility.py`, `mcp/library.py` (`scoped`), `mcp/tools.py:519`, `:553`,
  `mcp/instructions.py:101`, `a2a/rpc.py`, `a2a/errors.py` (`CODES`), `http/routes.py` and
  `http/inbox.py`, as decision 6 says.
- Modify: `kubed/hotline/hub/notifications.py:122`, `:167` and `:244`, and
  `hub/directory.py:91`, so coverage is asked of `address(plain(x))`.
- Modify: `examples/config.yaml` (a `listener`); regenerate `generated/` and
  `wiki/Configuration.md`; update `wiki/notes/Configuration.notes.md`.
- Test: `tests/test_listener_e2e.py` (new), `tests/test_config.py`
- Spec: AUTH-3, MAIL-26, MCP-41's new paragraph and MCP-40's covered-name sentence lose
  *(proposed)*; CFG-19's Mismatch goes.

**Interfaces:**
- Consumes: `Caller.sender`, `identity.plain`.
- Produces: `Directory.own(caller: Caller) -> Caller` and `NotListener(HotlineError)`.

**Seams:**
- The config load (`create_app`). The tests catch `listener` missing with OIDC, and present
  without it.
- MCP and A2A end to end on the `issuer` fixture with a covered name. The tests catch the
  listener reading and sending under it from two clients as one caller, and another subject (the
  admin included) refused: a send with the text, a read with the plain miss, and no inbox touched.

- [ ] **Step 1: Tests:**
  - `test_listener_is_required_with_oidc`
  - `test_listener_is_refused_without_oidc`
  - `test_the_listener_reads_its_covered_name_from_two_clients`: one inbox, plain identity
  - `test_another_subject_cannot_send_under_a_covered_name`: the exact MCP-41 text
  - `test_the_admin_cannot_read_a_covered_name`: the plain miss
  - `test_me_under_a_covered_name_of_another_subject`: `name` and `address` null, `text` the
    covered name's words
  - `test_a_refused_caller_touches_no_inbox`
  - `test_a_glob_notifier_never_covers_an_identity` (Review Focus 5)
  - on A2A, `test_a2a_under_a_covered_name_is_invalid_params`: `-32602` with the same words
- [ ] **Step 2: Implement**, run `python scripts/generate_wiki.py` and
  `python -m kubed.mcp.generate kubed.hotline.main:create_app --write`, then the checks.
- [ ] **Step 3: Docs.** `AGENTS.md` gains a bullet: "A covered name is its listener's:
  `Directory.own` is the one check, called once per door." Then `CHANGELOG.md`.

### Task 7: Who may refuse a message (HTTP-6, MAIL-35)

**Files:**
- Modify: `kubed/hotline/http/inbox.py:40-59`: build the caller with `caller_of(request)` through
  `own`, and pass it on.
- Modify: `kubed/hotline/hub/hub.py:767-809` (`refuse(tenant, request, *, caller: Caller)`, per
  decision 8).
- Test: `tests/test_inbox_refuse.py` (or the module that tests `/inbox/refuse` today)
- Spec: AUTH-5 loses *(proposed)*; HTTP-6's and MAIL-35's Mismatch lines go, and HTTP-6's "whoever
  may read the inbox" follows MAIL-35's new words.

**Interfaces:**
- Consumes: `identity.parts` and `Directory.own`.

**Seams:**
- `POST /inbox/refuse` over HTTP. The tests catch another subject's `404`, a refusal from the
  inbox's own subject through any client, the admin's refusal, and a covered box refused by its
  listener or the admin, and by no other subject.

- [ ] **Step 1: Tests:**
  - `test_another_subject_cannot_refuse`: `404`, and the task is still `submitted`
  - `test_the_inboxs_own_subject_refuses_from_any_client`
  - `test_the_admin_refuses_any_message`
  - `test_a_covered_box_is_refused_by_its_listener_or_the_admin`
  - `test_without_auth_anyone_refuses`: one subject
- [ ] **Step 2: Implement**, then run the checks.
- [ ] **Step 3: Docs.** `Endpoints` notes, if they describe who may refuse; then `CHANGELOG.md`.
  Check that no *(proposed)* mark of this issue's rows is left: AUTH-3 to AUTH-5, MAIL-24 to
  MAIL-26, MCP-1's `Hotline-Client` row, MCP-7, MCP-25, MCP-37, MCP-40, MCP-41, DOM-8, TNT-12,
  HTTP-2 and STA-1's paragraph (`grep -n "proposed" wiki/superpowers/specs/*.md`).

## For Dr K

No step touches `.github/`.
