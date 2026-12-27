# Listening on request: Implementation Plan (#155)

> **History.** Planned on 2026-12-27 on the branch `issue-155`, against `issue-142` at 5f6d6ec
> (#150 to #154 and #160 merged), from #155's spec, which the epic's agent approved for Dr K. It is
> row 13 of the epic's plan (`2026-12-25-one-inbox-per-name.md`). The epic's agent settled two
> questions: a listen address is a random 256-bit grant whose SHA-256 the store keeps for a minute
> and the socket takes once (`listen-proof`: `store-grant`, so no HMAC and no key), and a socket
> that opens with mail waiting sends one frame counting it (`waiting-on-open`:
> `summary-on-open`), outcomes included. It added one test: a closed socket stops its renewals and
> its subscription, so the name lapses and nothing runs on.
>
> The spec is in the wiki's `superpowers/specs/`. This plan replaced MCP-43 in
> `mcp-surface.md` with the approved text. Beyond the approved rows it adds:
> - HTTP-8 (`http.md`, the route);
> - a clause of AUTH-2 (`auth.md`: the socket is outside sign-in);
> - STA-1's `listen:` row and its socket renewal of `live:` (`state.md`);
> - MCP-21's Listening sentence;
> - MCP-43's word on a failure's close, on a prefix in a close reason, on a landing counted twice
>   or gone, and on several sockets.
>
> Dr K then added the hour, through the epic's agent: Hotline closes a socket an hour after it
> opened, with `4002`, since the grant is its only check (MCP-43's "The hour", AUTH-2's clause).
> It is Task 3's, with one test.
>
> The epic's agent then settled how a stop closes a socket (`stop-close`: `uvicorn-1012`): under
> uvicorn a stop closes it with `1012` and no reason, and Hotline's `1001` comes only when the bus
> closes under a listen first. It added one test: after a stop, whichever close the client saw,
> the handler has ended and its renewals and subscription have stopped (Decided 11, Task 2). All
> of it stays *(proposed)* until the task that builds it.
> The approved sketch had seven tasks. This plan has five: each spec row, its docs and its checks go
> with the task that builds it. Line numbers were checked against the branch at planning time.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A chat reads `a2a://inbox/_listen`, hands the WebSocket address it gets to its harness's
monitor, and is woken by one line for each message or outcome that lands in its inbox.

**Architecture:** A new hub service, `Listening` (`hub/listening.py`), makes and takes grants
(through `InboxRecords`), counts what waits, and runs one listen. It holds one `Bus.listen` on
`landed_topic` and renews liveness beside it. `A2ALibrary` serves `_listen` as an unlisted special
of the `inbox` folder. A public kubed-mcp WebSocket route (`http/listen.py`) takes the grant,
accepts, and hands the socket's sends to `Listening.listen`. The route holds no rules.

**Tech Stack:** Python 3.11+, kubed-mcp 0.17 (`mcp.websocket_route`, `Store.update`,
`Bus.listen`, `kubed.mcp.gateway.prefix`), Starlette's `WebSocket`, anyio, pytest.

**Spec:** the wiki's `superpowers/specs/mcp-surface.md` (MCP-43, MCP-19's table, MCP-21),
`mail.md` (MAIL-30), `http.md` (HTTP-8) and `auth.md` (AUTH-2).

Each task is one build turn. The plan is small enough to build without subagents.

---

## Design

### Decided

1. **A grant is `lsn_` and 64 lowercase hex digits** (`secrets.token_hex(32)`), `GRANT =
   re.compile(r"lsn_[0-9a-f]{64}")`. The store keeps `ListenGrant` at `listen_key(tenant,
   sha256(grant).hexdigest())` with a TTL of `GRANT_FOR = 60` seconds. A grant that doesn't
   `fullmatch`, or a tenant that isn't a slug, is unknown before the store is asked.
2. **The record is `ListenGrant(tenant: str, identity: str, prefix: str | None, expires_at:
   datetime)`**, a pydantic model in `domain/records.py` beside `InboxRecord`.
3. **Records** (`hub/records.py`): `listen_key(tenant: str, digest: str) -> str`, which is
   `tenant_key(tenant, f"listen:{digest}")`. `InboxRecords.grant_listen(digest: str, grant:
   ListenGrant) -> None` makes the key with `Store.update(..., create=True, ttl=GRANT_FOR)`, and
   writes nothing over a key that is there. `InboxRecords.take_listen(tenant: str, digest: str) ->
   ListenGrant | None` is a compare-and-delete: an `update` whose function keeps the value it read
   (cleared on each call, since a conflict calls it again) and returns `Store.DELETE`. A missing
   key, or one a racing take deleted first, is None. Both go through `Store.update` (the AGENTS.md
   rule), and nothing else reads the key.
4. **`Listening`** (`hub/listening.py`, registered in `HubComponent` as a singleton and exported
   from `hub/__init__.py`), built by the container from `InboxRecords`, `TaskRecords`, `Mail`,
   `Inboxes`, `Bus` and `A2ASettings`:
   - `grant(tenant: str, identity: str, *, prefix: str | None, base: str) -> ListenAddress`. It
     mints the grant, stores it, and answers `ListenAddress(url: str, expires_at: datetime)`, a
     model in `views.py`. `url` is `public_base(settings, base)` with `http` as `ws` and `https`
     as `wss`, then `/inbox/listen/<tenant>/<grant>`. `expires_at` is `records.clock()` plus
     `GRANT_FOR`.
   - `take(tenant: str, grant: str) -> ListenGrant | None`. It is None for a bad shape or tenant
     (Decided 1), an unknown or used grant, or one whose `expires_at` has passed by
     `records.clock()`. A store failure is raised.
   - `listen(grant: ListenGrant, send: Callable[[str], Awaitable[None]]) -> Ended`. It runs a
     listen until it ends, and says how: `Ended` is an `enum.Enum` in the same module, with
     `STOPPED` (the bus closed; Task 2) and `TIME_UP` (the hour, `LISTEN_FOR`; Task 3). It
     first enters `Bus.listen(landed_topic(...))`,
     so nothing lands unheard. Then it sends the open frame, if there is one. Then it sends one frame
     per landing. A task group beside it calls `Inboxes.read` at once and every `RENEW_LIVE`
     (`hub/mail.py:59`), as `Mail._arriving` does (`hub/mail.py:395`). A failure is raised bare
     after the group, never as an `ExceptionGroup`. Cancellation ends both, and leaving the block
     ends the subscription.
   - The frames come from pure functions in the same module, the one home of their words:
     `open_frame(messages: int, outcomes: int, prefix: str | None) -> str | None`,
     `mail_frame(sender: str, task_id: str, prefix: str | None) -> str` and
     `outcome_frame(agent: str, state: str, task_id: str, prefix: str | None) -> str`. An address is
     `f"{prefix or ''}a2a://inbox/..."`, the form kubed-mcp's GW-13 gives a non-skill scheme
     (`kubed.mcp.gateway._write`). kubed-mcp's `gateway.prefixed` can't be used on a socket: off a
     request it writes only the plugins' schemes, never `a2a`.
   - A landing's frame comes from `Mail.message(tenant, identity, task_id)`
     (`hub/mail.py:245`). It gives a `MessageView` (a mail frame from its `from`), an
     `OutcomeView` (an outcome frame from its `from` and `state`), or None (no frame). It already
     checks that the task is this inbox's and shows names as MAIL-24 says. It also calls
     `Inboxes.read`, which only renews the liveness that is already held. None is MCP-43's landing
     that is gone. A landing whose frame fails is one WARNING naming its type, and the listen goes
     on.
   - The open frame counts `Mail.waiting` and `len(TaskRecords.outcomes(...))`: listed outcomes
     whose task still exists, never the raw ids.
5. **`public_base(settings: A2ASettings, own: str) -> str`** goes in `config.py`: `public_url`
   without a trailing slash, else `own` without one. `a2a/routes.base_url` (`a2a/routes.py:71`)
   calls it, so A2A's cards and the listen address have one rule.
6. **`_listen` is `@special("inbox/_listen", listed=False)` on `A2ALibrary`.** Its body goes
   through `answered`. `who = await own_inbox(hub)` gives the plain miss for a caller with no name
   or one that isn't the listener of a covered name. `kubed.mcp.request.get_http_request()` raising
   `RuntimeError` means it was read off HTTP, which is `NotFound()`. Then it calls
   `Inboxes.read(who.tenant, who.agent)` (MAIL-30), and answers `Listening.grant(who.tenant,
   who.agent, prefix=gateway.prefix(), base=str(request.base_url))` dumped as JSON.
   `A2ALibrary.__init__` takes a fourth resolver, `listening`, which `McpComponent` passes as
   `lambda: mcp.resolve(Listening)`. A test checks that `inbox/_listen` reaches the special, not
   `inbox/{message_id}`'s miss.
7. **The route** (`http/listen.py`, `register(mcp)` called from `http/routes.register`):
   `mcp.websocket_route("/inbox/listen/{tenant}/{grant}", listen_socket, public=True)`. The
   handler does the following, in order:
   - `take`. A store failure there means accept, then close `1011` with `FAILED`.
   - accept.
   - None means close `4001` with `EXPIRED`.
   - Otherwise one task group runs `Listening.listen(grant, websocket.send_text)` and a reader that
     awaits `websocket.receive()` until `websocket.disconnect`.
   - Once Hotline has sent a close, the handler returns at once: the reader is cancelled, and no
     `websocket.disconnect` is awaited.
   - The client leaving cancels the listen. `STOPPED` means close `1001` with `STOPPING`, and
     `TIME_UP` close `4002` with `time_up` (Task 3). A failure in `listen` means close `1011` with
     `FAILED`, logged as one WARNING naming its type.
   - A send to a client that has gone ends the handler quietly.

   The texts live in `hub/listening.py`: the constant `EXPIRED`, and `stopping(prefix: str | None)
   -> str`, `failed(prefix: str | None) -> str` and, in Task 3, `time_up(prefix: str | None) ->
   str`. A close after the take passes the grant's
   prefix. The take's own `1011` passes None, as MCP-43 says. Each is under the 123-byte limit on a
   close reason.
   `A2ALibrary` and the route call `Listening` directly, as the library already calls `Mail`: a
   listen is no hub command, and `Hub` gains nothing.
8. **No grant in a log.** No Hotline log line formats a path, a grant or a digest. The route logs
   only types. uvicorn's access log is out of scope (MCP-43).
9. **WebSockets are served.** `fastmcp-slim[server]`, under kubed-mcp, requires `websockets>=15`,
   which uvicorn picks. No dependency is added. Task 2's Step 0 confirms it with `pip show
   websockets` in the venv.
10. **Tests drive the socket in the test's own loop.** `tests/sockets.py` is a small ASGI WebSocket
    client over `Served.asgi`. It has no new dependency and serves nothing (AGENTS.md). `async with
    socket(asgi, path) as ws` sends `websocket.connect` and runs the app in a task. The client has:
    - `await ws.accepted()`;
    - `await ws.text(timeout=ENDS) -> str`;
    - `await ws.closed(timeout=ENDS) -> tuple[int, str]`;
    - `await ws.silent(seconds)`, which fails on any frame.

    Leaving the block sends `websocket.disconnect` and waits, up to `ENDS`, for the app call to
    return. It fails if the call doesn't return, which is the test that nothing runs on.
    `await ws.disconnect(code)` sends `websocket.disconnect` with `code` before the block ends,
    as uvicorn does at a stop. Leaving the block then sends no second one, and only waits for the
    app call.
11. **A stop is uvicorn's `1012`, or Hotline's `1001` when the bus closes first** (MCP-43). In
    uvicorn 0.58, installed with kubed-mcp 0.17, `Server.shutdown` calls each connection's
    `shutdown()`. That queues `websocket.disconnect` with `1012` and sends the close
    (`protocols/websockets/*_impl.py`), before `lifespan.shutdown()`, where Hotline's bus and hub
    stop. So under uvicorn the handler meets the client's leaving, which cancels the listen as any
    disconnect does, and sends nothing more. Hotline adds no handling of uvicorn's `1012`, and
    nothing upstream is asked for. Its `STOPPED` and `1001` (Decided 4, 7) are for a bus that
    closes under a listen first, as in the tests' `serving` and under a server that leaves its
    sockets open until the app's shutdown.

### Global Constraints

- Python 3.11 floor: no 3.12+ syntax.
- FastMCP and MCP names come through `kubed.mcp`. Starlette's `WebSocket` is imported from
  `starlette.websockets`, as routes import `starlette.requests`.
- Every key goes through a `hub/records.py` builder, starts `t:<tenant>:`, and is written with
  `Store.update`.
- Names are shown only through `Mail`'s and `Hub.shown`'s reads (MAIL-24). Records hold identities.
- No task changes a file under `.github/`.
- Each task builds its own rows, takes their *(proposed)* off, and keeps true the `AGENTS.md` lines
  and wiki pages about what it changes.
- The checks every task passes:
  - `ruff check .`
  - `ruff format --check .`
  - `pytest`
  - `python scripts/generate_wiki.py --check`
  - `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`
  - model-docs' check (`python3 <model-docs>/scripts/check.py wiki/superpowers/specs`, the script
    of the ultrapowers plugin's `skills/model-docs`): `ok`, or only the four `Specification.md`
    link problems the base has.

### Review Focus

1. **Mail that lands between the `_listen` read and the socket's open** is counted in the open
   frame (Task 2's `test_mail_waiting_at_open_is_counted`). Mail that lands during the open
   itself, between the subscription and the count, has no test: it can't be timed without
   reaching inside, and MCP-43 accepts either outcome, since neither misses it.
2. **Mail to the same name under another client or another tenant** sends this socket nothing
   (Task 2's `test_only_this_inbox_wakes_the_socket`).
3. **A grant in another tenant's path** is `4001`, and the grant still opens in its own tenant
   (Task 1's `test_a_grant_is_only_its_tenants`).
4. **A landing that is no message of this inbox** (an unknown id, or a task already gone) sends no
   frame, and the socket stays open (Task 2's `test_a_landing_with_no_message_sends_nothing`).
5. **A client that vanishes** (a disconnect with no close frame) ends the handler and the renewals
   (Task 2's `test_a_closed_socket_leaves_nothing_running`).

---

### Task 1: The grant and `a2a://inbox/_listen`

**Files:**
- Create: `kubed/hotline/hub/listening.py` (`Listening.grant`, `Listening.take`, `GRANT`,
  `GRANT_FOR`); `tests/test_listen.py`
- Modify: `kubed/hotline/domain/records.py` (`ListenGrant`), `kubed/hotline/hub/records.py`
  (`listen_key`, `InboxRecords.grant_listen`, `take_listen`), `kubed/hotline/hub/__init__.py`,
  `kubed/hotline/components.py` (`Listening` in `HubComponent`, the resolver in `McpComponent`),
  `kubed/hotline/config.py` (`public_base`), `kubed/hotline/a2a/routes.py:71` (`base_url` calls it),
  `kubed/hotline/views.py` (`ListenAddress`), `kubed/hotline/mcp/library.py` (the special, its
  description, the module docstring)
- Test: `tests/test_records.py`, `tests/test_listen.py`
- Regenerate: `python scripts/generate_wiki.py` (`Resources.md` if the special shows there)

**Interfaces:**
- Produces: `ListenGrant`, `ListenAddress`, `listen_key`, `InboxRecords.grant_listen` and
  `take_listen`, `Listening.grant` and `Listening.take` (Decided 1 to 6). `GRANT_FOR = 60`.

**Seams:**
- **`InboxRecords.grant_listen` / `take_listen`** on the `engine` fixture (memory, and Redis in CI),
  with `racy` for the race. Catches a second take that succeeds, a lost record, or a key that isn't
  per tenant.
- **A read of `a2a://inbox/_listen` over HTTP** (`tests/served.py`'s `serving`,
  `served.mcp(headers)`), then `Listening.take` on the grant in its `url`. Catches a wrong URL, a
  grant that isn't the caller's identity, a missing prefix, and a read that isn't an inbox read.
- **The same read through the in-process client** (`tests/test_inbox.py`'s `connections`), which is
  off HTTP. Catches a `_listen` that answers over stdio.

- [ ] **Step 0: Merge the base if it moved.** `git fetch origin issue-142`. If `HEAD` lacks it
  (#177 may have landed), merge it with `git merge --no-ff`, keeping both sides' rows. If the wiki
  pointer moved, merge `origin/issue-142`'s wiki commit inside `wiki/` (a real merge, both
  parents), and push that wiki commit before the pointer is committed. If the push can't be made,
  stop and say so: Dr K makes it.
- [ ] **Step 1: Write the failing tests.**
  - `tests/test_records.py`:
    - `test_a_listen_grant_is_taken_once`: grant, then take gives the record with its `identity`,
      `prefix` and `expires_at`, and a second take gives None.
    - `test_two_takes_of_one_grant_race_to_one` (`racy`): two takes gathered, exactly one not None.
    - `test_a_listen_key_is_per_tenant`: `listen_key("acme", d)` starts `t:acme:` and differs from
      `listen_key("default", d)`; a take in `acme` of a `default` grant is None.
  - `tests/test_listen.py` (on `serving`; `docs` is `{"Hotline-Agent": "docs"}`):
    - `test_listen_answers_a_one_use_address`: the read gives exactly the keys `{url, expires_at}`.
      `url` matches `^ws://test/inbox/listen/default/lsn_[0-9a-f]{64}$`, and `expires_at` is 60 s
      after `records.clock()` (patched to a fixed time). `Listening.take` of its tenant and grant
      gives `identity == <docs's identity>`, and a second take None.
    - `test_listen_uses_the_public_url`: with `a2a.public_url: https://hotline.example.com/x/`,
      `url` starts `wss://hotline.example.com/x/inbox/listen/default/`.
    - `test_listen_keeps_the_prefix`: with `Hotline-Resource-Prefix` (`tests/test_prefix.py`'s
      `P`), the taken grant's `prefix` is `PREFIX`, and the `url` holds no prefix.
    - `test_each_read_is_a_new_grant`: two reads give two different URLs.
    - `test_listen_is_an_inbox_read`: after a read, `docs`'s row in `a2a://agents/_index.json`
      is `online`.
    - `test_listen_is_never_listed`: no row of `a2a://inbox/_index.json` ends in `_listen`.
    - `test_listen_with_no_name_misses`: `{"Hotline-Agent": None}` gets exactly `Resource not
      found: 'a2a://inbox/_listen'`. Reading a covered name from a subject that isn't its listener
      gets the same, on `tests/test_listener_e2e.py`'s set-up.
    - `test_listen_off_http_misses`: through `connections` (in-process), the plain miss.
    - `test_a_grant_is_only_its_tenants`: a grant read in `acme` is None when taken in `default`,
      and is still taken in `acme` afterwards.
    - `test_a_bad_grant_is_unknown_before_the_store`: `take` with `"lsn_zz"`, with a 64-hex
      grant without `lsn_`, and with tenant `"Bad Tenant"` is None, and the store (`mcp.override`
      with a store whose `update` fails the test) is never asked.
- [ ] **Step 2: Run them:** `pytest tests/test_records.py tests/test_listen.py -k "listen or
  grant"`. They fail: no `listen_key`, and the read misses.
- [ ] **Step 3: Implement Decided 1 to 6.** `_listen`'s description: `A one-use WebSocket
  address for your inbox, {url, expires_at}: good for one minute; give url to your monitor.` It
  names no absolute address.
- [ ] **Step 4: The checks** (Global Constraints). `tests/test_routes.py`'s `test_base_url` passes
  unchanged. No spec mark comes off yet: MCP-43 is built only once its socket is (Task 2).

### Task 2: The listen socket

**Files:**
- Create: `kubed/hotline/http/listen.py`; `tests/sockets.py` (Decided 10)
- Modify: `kubed/hotline/hub/listening.py` (`listen`, the frames, `EXPIRED`, `STOPPING`,
  `FAILED`), `kubed/hotline/http/routes.py` (`listen.register(mcp)`)
- Test: `tests/test_listen.py`

**Interfaces:**
- Consumes: Task 1's `Listening.grant` and `take`, and `_listen`'s `url`.
- Produces: `Listening.listen(grant, send)`, `open_frame`, `mail_frame`, `outcome_frame`, the
  close texts, and the route (Decided 4, 7).

**Seams:**
- **The socket at `/inbox/listen/{tenant}/{grant}`**, opened by `tests/sockets.py` on a
  `serving` app at the path of a `_listen` read's `url`, with mail sent over MCP by `alice`. This is
  the seam a harness sees: frames, closes and the handler's end. It catches a missed or doubled
  landing, a frame with text in it, the wrong inbox's mail, a wrong close, and a listen that runs on.
- **`open_frame`**, a pure function. It catches the count's grammar, which is cheaper to pin here
  than through sockets.

- [ ] **Step 0:** `pip show websockets` in the venv names a version of at least 15 (Decided 9).
- [ ] **Step 1: Write the failing tests.** Each reads `_listen` as `docs`, opens its path, and
  sends with `send_message(to="docs", ...)` from `alice`. `SECRET = "the launch code is 7"` is the
  text of every message.
  - `test_open_frame_words`: `open_frame` of `(2, 1)` is `2 messages and 1 outcome wait: read
    a2a://inbox/next`. Of `(0, 1)` it is `1 outcome waits: read a2a://inbox/next`; of `(1, 0)`,
    `1 message waits: ...`; of `(3, 2)`, `3 messages and 2 outcomes wait: ...`. Of `(0, 0)` it is
    None. With `prefix="kb+"`, the address is `kb+a2a://inbox/next`.
  - `test_a_message_wakes_the_socket`: open, `silent(0.2)`, then one send. The one frame is
    exactly `Mail from alice: read a2a://inbox/<task_id>`, with the send's task id.
  - `test_an_outcome_wakes_the_socket`: `docs` mails `ops` with no call waiting on it, as
    `tests/test_inbox.py`'s `mailed` does, and `ops` answers it by `task_id` (its `answer`). The one
    frame is exactly `Your message to ops ended (completed): read a2a://inbox/<task_id>`.
  - `test_mail_waiting_at_open_is_counted`: two sends before the open. The first frame is `2
    messages wait: read a2a://inbox/next`. Then a third send is one mail frame.
  - `test_nothing_waiting_sends_nothing_at_open`: open on an empty inbox, `silent(0.3)`.
  - `test_no_frame_holds_the_text`: across the open frame and three sends, no frame contains
    `SECRET` or `launch`.
  - `test_frames_carry_the_prefix`: `_listen` read with `P`. The mail frame ends `read
    <PREFIX>a2a://inbox/<task_id>`.
  - `test_a_shared_name_is_shown_in_full`: on `tests/test_shown_e2e.py`'s set-up of two inboxes of
    one name, the mail frame names the sender's full address, as `a2a://inbox` shows it.
  - `test_only_this_inbox_wakes_the_socket`: mail to `ops`, to `docs` in tenant `acme`, and to
    `docs` under another client (`tests.fakes.naming` with another client name) all leave the
    socket `silent(0.3)`.
  - `test_a_landing_with_no_message_sends_nothing`: publish an unknown id on
    `landed_topic(default, docs's identity)` through the app's `Bus`, then a real send. The only
    frame is the real send's.
  - `test_a_used_grant_closes_4001`: open and close one socket. Its path opened again is accepted
    and then closed `(4001, "expired or used: read a2a://inbox/_listen again")`.
  - `test_a_changed_grant_closes_4001`: one hex digit changed gives the same close. So does
    `lsn_x`.
  - `test_an_expired_grant_closes_4001`: `records.clock()` is moved 61 s on after the read, and the
    open closes the same way.
  - `test_a_store_failure_at_open_closes_1011`: `take` raises `StoreUnavailable`. The close is
    `(1011, "listening failed: read a2a://inbox/_listen again")`.
  - `test_a_failed_listen_closes_1011_in_the_prefix`: the grant is read under `P`, and
    `Mail.waiting` raises `StoreUnavailable` once the socket has taken it. The close is `(1011,
    "listening failed: read <PREFIX>a2a://inbox/_listen again")`, and one WARNING names
    `StoreUnavailable`.
  - `test_two_sockets_on_one_inbox_both_hear`: two `_listen` reads, two sockets open, one send.
    Each socket gets the same one mail frame.
  - `test_the_name_is_live_while_the_socket_is_open`: `RENEW_LIVE` is patched to 0.05. After the
    open, `records.clock()` is moved 80 s on, then `silent(0.2)`. `docs`'s row reads `online`,
    since a renewal came after the move.
  - `test_a_closed_socket_leaves_nothing_running` (the epic's test): `RENEW_LIVE` is patched to
    0.05. Leaving the block returns within `ENDS` (the harness's check). Then the clock is moved
    91 s on and `docs`'s row reads `offline`. After `sleep(0.2)` it still reads `offline`, since
    no renewal ran on. A send after the close is taken by `a2a://inbox/next` as usual.
  - `test_a_closing_bus_closes_1001`: an open socket, then the `serving` block is left: the socket's
    close is `(1001, "server stopping: read a2a://inbox/_listen again")`. With the grant read
    under `P`, the reason reads `<PREFIX>a2a://inbox/_listen`.
  - `test_a_stop_leaves_nothing_running` (the epic's), for both stops of Decided 11, with
    `RENEW_LIVE` patched to 0.05. The renewals, the subscription and the frames all run inside the
    handler's task group, so the app call returning shows that all of them ended.
    - uvicorn's: `ws.disconnect(1012)` while still serving. The app call returns within `ENDS`.
      Then `records.clock()` is moved 91 s on: `docs`'s row reads `offline`, and after
      `sleep(0.2)` it still does, since no renewal ran on.
    - the bus's: the `serving` block is left with the socket open. The app call returns within
      `ENDS`, after its `1001` (`test_a_closing_bus_closes_1001`).
- [ ] **Step 2: Run them:** `pytest tests/test_listen.py`. They fail: no route.
- [ ] **Step 3: Implement Decided 4 (`listen`, frames) and 7, and `tests/sockets.py`.**
- [ ] **Step 4: Spec and docs.**
  - Take the *(proposed)* off MCP-43's first mark (its hour's stays, for Task 3), MAIL-30's
    listen clause, MCP-19's table row and STA-1's
    `listen:` row and `live:` renewal.
  - AGENTS.md:
    - the Layout gains `kubed/hotline/http/listen.py` (the listen socket, HTTP-8, public) and
      `kubed/hotline/hub/listening.py` (`Listening`: grants, frames, one listen);
    - "**A route is `mcp.route`, one handler per path**" gains: a WebSocket is
      `mcp.websocket_route`, in no OpenAPI document, so `tests/test_routes.py` doesn't see it;
      and "`tests/test_routes.py` requires a 4xx on every route Hotline declares" says "every
      route in the OpenAPI document";
    - the Layout's `hub/` row ("`Hub` (the one service every front door calls)") and "**Front
      doors hold no rules.**" name the two services a door calls beside `Hub`: `Mail`, from the
      library, and `Listening`, from the library and the listen socket;
    - a learned invariant: "**A listen grant is taken once, by compare-and-delete**
      (`InboxRecords.take_listen`), and the store keeps only its SHA-256. No Hotline log, frame
      or close reason quotes a grant. A frame's words live only in `hub/listening.py`; a frame is
      a whole event to a harness, so none is a keep-alive. A listen's address is written as
      `<prefix>a2a://`, because `gateway.prefixed` off a request skips `a2a`."
  - `wiki/notes/Endpoints.notes.md`: one paragraph naming the socket, which the OpenAPI document
    doesn't list, and linking MCP-43. Run `python scripts/generate_wiki.py`.
  - CHANGELOG `[Unreleased]` `### Added`: "A chat can listen for its mail: `a2a://inbox/_listen`
    gives a one-use WebSocket address that sends one line for each message or outcome that lands,
    never its text."
- [ ] **Step 5: The checks** (Global Constraints).

### Task 3: Outside sign-in, an hour at most, across replicas, and out of the logs

**Files:**
- Test: `tests/test_signin.py`, `tests/test_replicas.py`, `tests/test_listen.py`
- Modify: `hub/listening.py` and `http/listen.py` (the hour); otherwise only what the tests find
- Spec: `auth.md` (AUTH-2's socket clause loses its *(proposed)*), `http.md` (HTTP-8 likewise),
  `mcp-surface.md` (MCP-43's hour likewise)
- Docs: AGENTS.md's sign-in invariant names the socket beside the events route

**Seams:**
- **The socket under each sign-in** (`tests/test_signin.py`'s `SIGN_INS` and `issuer`), opened
  with no bearer. Catches a socket that kubed-mcp's sign-in refuses at the upgrade, and one that
  opens without a live grant.
- **Two replicas on Redis** (`tests/test_replicas.py`'s `replicas`). Catches a take that succeeds
  twice across replicas, and a landing on one replica that the other's socket doesn't hear.
- **Hotline's logs** (`caplog` at DEBUG, every logger). Catches a grant quoted in a log.
- **The socket past its hour**, opened as in Task 2, with `records.clock` moved. Catches a socket
  that never ends, a wrong close, and renewals that outlive it.

**Interfaces:**
- Adds: `Ended.TIME_UP`, `LISTEN_FOR = 3600` seconds with no setting, and `time_up` (Decided 4
  and 7). The route closes `TIME_UP` with `4002` and the grant's prefix.
- The hour is read on `records.clock()`, the clock the renewals already use, so a test moves it.
  `listen` notes `opened = clock()` and, at each renewal, before `Inboxes.read`, ends with
  `TIME_UP` once `clock() >= opened + LISTEN_FOR`. So the close comes within `RENEW_LIVE` of the
  hour, and the last renewal is the one before it.

- [ ] **Step 1: Write the tests.**
  - `test_listen.py`, `test_a_socket_ends_after_an_hour` (the epic's): `RENEW_LIVE` is patched
    to 0.05.
    - Open a socket and move `records.clock` 3590 s on. The socket stays open (`silent(0.2)`, so
      renewals run at the new time).
    - Move it 11 s more, past the hour. The close is `(4002, "time is up: read
      a2a://inbox/_listen again")` within `ENDS`, and the app call has returned (the harness's
      check).
    - `docs`'s row still reads `online`: its last renewal was under 90 s ago. Move the clock 91 s
      on: it reads `offline`, and after `sleep(0.2)` still does, since no renewal ran on.
    - A send after the close is taken by `a2a://inbox/next` as usual.
  - `test_signin.py`, `test_the_listen_socket_needs_no_bearer`, parametrized over `SIGN_INS`:
    - `/inbox/listen/default/lsn_` plus 64 zeros, with no bearer, is accepted and then closed with
      `4001`;
    - a `_listen` read with a good bearer gives a path that opens with no bearer, and a send wakes
      it.

    The route stays out of `DOORS`, which holds the doors behind the bearer. A comment there says
    so.
  - `test_replicas.py`, `test_a_listen_grant_is_taken_once_across_replicas`:
    - `docs` reads `_listen` on A;
    - the path opens on B, and a send through A wakes it;
    - the same path on A then closes with `4001`.
  - `test_listen.py`, `test_no_log_quotes_a_grant`: under `caplog.set_level(DEBUG)`, a read, an
    open, a frame, a used grant's `4001`, a changed grant's `4001` and a store failure's `1011` are
    run. No record's `getMessage()` or formatted `exc_text` contains the grant, its 64 hex digits,
    or their SHA-256.
- [ ] **Step 2: Run them:** `pytest tests/test_signin.py tests/test_listen.py -k "listen or grant
  or hour"` (and `tests/test_replicas.py` with Redis up, as CI runs it). The hour's test fails.
  The others should pass; a failure among them is a gap: fix it at its source and keep the test.
- [ ] **Step 3: Implement the hour** (Interfaces above).
- [ ] **Step 4: Spec and docs.** Take the mark off AUTH-2's socket clause, HTTP-8 and MCP-43's
  hour. The skill says nothing of the hour: a `Monitor` ends after 30 minutes. The learned
  invariant Task 2 wrote gains: 'A socket lasts at most `LISTEN_FOR`, an hour on
  `records.clock()`, because its grant is its only check.' AGENTS.md's
  "**Every route is behind sign-in unless it says `public=True`**" names the listen socket beside
  `POST /backends/{name}/events`: its grant is its proof, for an hour at most.
- [ ] **Step 5: The checks** (Global Constraints).

### Task 4: The skill and the user's page

**Files:**
- Modify: `kubed/hotline/plugin/skills/hotline/SKILL.md` (a `## Listen for mail` section after
  `## Mail`), `wiki/Inboxes-and-Mail.md` (a `## Listen for mail` section after `## Read your
  mail`), `CHANGELOG.md` only if Task 2's line needs a word on the skill
- Test: `tests/test_visibility.py`
- Spec: `mcp-surface.md` (MCP-21's Listening sentence loses its *(proposed)*)

**Seams:**
- **The skill's text**, read from the package as `tests/test_visibility.py`'s
  `test_no_text_names_check_inbox` reads it, and over MCP with a prefix as
  `tests/test_prefix.py` reads it. Catches a section that drops a fact MCP-21 lists, and an
  address that the prefix doesn't reach.

- [ ] **Step 1: Write the test.** In `test_visibility.py`,
  `test_the_skill_teaches_listening`: the skill's flattened text contains
  `` `a2a://inbox/_listen` ``, `Monitor`, `one minute`, `one use`, `30 minutes`, `again` and
  `claude -p`. In `test_prefix.py`'s skill read, `a2a://inbox/_listen` appears in the prefix.
- [ ] **Step 2: Run it:** `pytest tests/test_visibility.py tests/test_prefix.py -k skill`. It
  fails.
- [ ] **Step 3: Write the section** in four short sentences, with MCP-21's facts and nothing else.
  Read `a2a://inbox/_listen` and give its `url` to the harness's monitor, such as Claude Code's
  `Monitor`. Each line names a message or an outcome to read; read it at
  the address the line gives. The address is good for one minute and one use, and a monitor lives
  at most 30 minutes, so read `_listen` again whenever the socket closes. Listen only in a chat
  that waits for mail, because an open monitor keeps `claude -p` running. The wiki section says
  the same to a person, with an example frame, and links MCP-43.
- [ ] **Step 4: The checks** (Global Constraints).

### Task 5: The whole-branch review and the merge into the epic

**Files:** whatever the review finds; `wiki` (the pointer)

- [ ] **Step 1:** `grep -n "proposed" wiki/superpowers/specs/*.md | grep -E "MCP-43|HTTP-8|_listen|listen socket|Listening|The hour"` prints nothing.
- [ ] **Step 2: Merge the base if it moved,** as in Task 1's Step 0. If #177 merged first,
  this branch merges `issue-142` now, and the wiki's `issue-142` as a real merge pushed here.
- [ ] **Step 3: The checks** (Global Constraints), and `pytest tests/test_replicas.py` with Redis.
- [ ] **Step 4: Deploy checks for Dr K, no code:** a listen through agentgateway, and over `wss`.
  Note them in the pull request, not here.
