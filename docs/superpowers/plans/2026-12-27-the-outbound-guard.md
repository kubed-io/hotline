# The outbound guard: Implementation Plan (#183)

> **History.** Planned on 2026-12-27 on the branch `issue-183`, against `issue-169`, from #183's
> spec, which Dr K approved. It is wave 1 of epic #169's plan
> (`2026-12-27-agents-on-other-servers.md`, decision 4 and the waves table), built beside #168.
> The spec rows are BCK-36 and BCK-37 in the wiki's `superpowers/specs/backends.md` ("Where a
> request may go"), already on this branch at wiki commit `540f000`. Task 3 takes their
> *(proposed)* off and adds one Mismatch note to each for the parts #24 and #159 build
> (decision 10). It changes no other words.
>
> The epic's agent answered both questions: allowed networks belong to a client, one per network
> set and cached (`client-per-set`), and `StrangerRefused` is a plain `Exception` kept out of
> `domain` (`plain-exception`). It confirmed my calls: the client fails a 3xx itself, every
> resolved address must pass, the lookup runs under the connect timeout, there are five fixed
> reasons, and a WARNING names the host and the address. With its approval it added three
> things. The 3xx hook closes the response before it raises. An IP written in the URL is judged
> as a resolved one is. A resolved address with a zone index parses and is refused. httpx2 and
> httpcore2 2.18.2 were read at planning time. The sketch had six tasks. This plan has three,
> because the docs and the wiring go with the task that needs them.

> **For agentic workers:** REQUIRED SUB-SKILL: Use skill://ultrapowers/superpowers/subagent-driven-development/SKILL.md (recommended) or skill://ultrapowers/superpowers/executing-plans/SKILL.md to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One module, `kubed/hotline/backends/outbound.py`, is the only way #24 and #159 reach an
address Hotline didn't take from its config. It tells a caller when a credential may go (BCK-36)
and reaches only a public address, checked on the IP it dials (BCK-37).

**Architecture:** Three pure verdicts: `origin_of`, `carries_credentials` and `refusal_of`.
`StrangerClient` hands out one `httpx2.AsyncClient` per set of allowed networks. Each client's
transport is httpx2's own `AsyncHTTPTransport`, with its private `_pool` swapped for an
`httpcore2.AsyncConnectionPool` whose network backend is the guard. The guard resolves the name
once, judges every address, and dials a checked IP. httpcore2 still starts TLS with the URL's host
as server name, so the certificate and SNI are checked against the name, and the `Host` header
stays the name.

**Tech Stack:** Python 3.11+, httpx2 and httpcore2 2.18.2, anyio, `ipaddress`, pytest.

**Spec:** the wiki's `superpowers/specs/backends.md`: BCK-36 and BCK-37.

The plan is small enough to build without subagents.

---

## Design

### Decided

1. **The verdicts are pure** (BCK-36, BCK-37).
   - `Origin(NamedTuple)` holds `scheme: str`, `host: str` and `port: int | None`.
   - `origin_of(url: str) -> Origin` parses with `httpx2.URL`, so it judges the host a request
     to that URL would go to: in `https://example.com@evil.example/` that is `evil.example`. The
     scheme and the host are lowercased. A missing port becomes 443 for `https` and 80 for
     `http`, and stays `None` for any other scheme. A trailing dot is kept, so
     `example.com.` is another origin. That fails closed: no credential goes.
   - `carries_credentials(url: str, origins: Iterable[Origin]) -> bool` is
     `origin_of(url) in set(origins)`. A caller builds its `origins` with `origin_of` from its
     entry's URL fields.
2. **`refusal_of(ip, allowed=())` is the check the epic settled, made version-proof.** It goes
   in this order, and every refusal is `NOT_PUBLIC`:
   1. An `ip` inside any network in `allowed` returns `None`. `ipaddress` answers `False`, not an
      error, for a network of the other family. Only the address as dialled is matched against
      `allowed`, never the IPv4 address it carries, which fails closed.
   2. An IPv6 address in `::/96` or `64:ff9b::/96` is judged by the IPv4 address in its last 32
      bits alone, through step 4 with no `allowed`. It must not reach step 4 itself:
      `ipaddress` puts `::/8` in its reserved table, so `64:ff9b::808:808` and `::8.8.8.8` are
      `is_reserved` (checked on 3.14). The reserved test would refuse every NAT64 address before
      its IPv4 address is read. The epic's wording of the check ("and not … reserved") has this
      fault. Its stated results (`64:ff9b::808:808` passes, `64:ff9b::a9fe:a9fe` doesn't) are
      what this order gives. `::1` and `::` carry `0.0.0.1` and `0.0.0.0`, and are refused.
   3. An address in `_CARRIERS_REFUSED` is refused. That table is `::ffff:0:0/96`, `2002::/16`,
      `2001::/32` and `64:ff9b:1::/48`. `ipaddress` already calls them not global on 3.14. They
      are listed because CI also runs 3.11, and an older 3.11 patch release's `is_global` table
      may call one of them global. The epic refuses them outright, whatever Python says.
   4. An address that is not `is_global`, or is multicast, unspecified or reserved, is refused.
   5. An IPv6 address that is site-local is refused. Every other address returns `None`.
3. **`StrangerRefused(Exception)`** lives in `outbound.py`. `str(e)` and `e.reason` are the fixed
   reason alone. The reasons are module constants, and no other text is raised as one:
   - `NOT_HTTPS = "not https"`
   - `USERINFO = "the address carries userinfo"`
   - `NO_ADDRESS = "the name resolved to no address"`
   - `NOT_PUBLIC = "not a public address"`
   - `REDIRECT = "redirects are not followed"`

   httpx2 re-raises an exception it doesn't know (`map_httpcore_exceptions`), so the refusal
   reaches the caller unchanged.
4. **The guard's connect** (`_GuardBackend(httpcore2.AsyncNetworkBackend)`) does this:
   - It parses the host with `ipaddress.ip_address` first. An IP written in the URL
     (`https://10.0.0.1/`, `https://[::1]/`) is the only address, and the resolver is never
     asked.
   - Otherwise it resolves the host once, under `anyio.fail_after(timeout)` when `timeout` isn't
     `None`.
     - A lookup past the timeout raises `httpcore2.ConnectTimeout("the lookup timed out")`, and
       a lookup error (`OSError`) raises `httpcore2.ConnectError("the lookup failed")`. httpx2
       maps them to `httpx2.ConnectTimeout` and `httpx2.ConnectError`. Neither text names the
       host.
     - An empty answer is `StrangerRefused(NO_ADDRESS)`.
   - It parses every answer with `ipaddress.ip_address`, deduplicated in order. `fe80::1%eth0`
     parses, scope and all, and is link-local. An answer that doesn't parse is
     `StrangerRefused(NOT_PUBLIC)`.
   - It judges every address with `refusal_of(ip, allowed)`. At the first refusal it logs one
     WARNING on `logging.getLogger(__name__)` that names the host, the address and the reason,
     connects nothing, and raises `StrangerRefused` with the reason.
   - It dials `str(ip)` of each checked address in order through the inner backend, with
     httpcore2's `port`, `timeout`, `local_address` and `socket_options`. On
     `httpcore2.ConnectError`, `httpcore2.ConnectTimeout` or `OSError` it tries the next one.
     There is never a second lookup. After the last, it raises
     `httpcore2.ConnectTimeout("the connect timed out")` when the last error was a timeout, and
     `httpcore2.ConnectError("the connect failed")` otherwise, `from` that error. The dial error's
     own text names the address (`Connect call failed ('10.0.0.1', 443)`).
   - `connect_unix_socket` raises `StrangerRefused(NOT_PUBLIC)`. The transport never sets `uds`,
     so no test reaches it.
   - `sleep` is the inner backend's.
5. **The resolver and the inner backend are `StrangerClient`'s keyword-only test hooks.**
   - `Resolve = Callable[[str, int], Awaitable[Sequence[str]]]`.
   - The default resolver is `_lookup`: `anyio.getaddrinfo(host, port,
     type=socket.SOCK_STREAM)`, the `sockaddr[0]` of each answer.
   - The default network is `httpcore2.AutoBackend()`, which httpcore2's pool would itself have
     picked.
   - The container calls `StrangerClient()` with neither hook.
6. **`_GuardTransport(httpx2.AsyncHTTPTransport)`.**
   - `__init__(self, network: _GuardBackend)` calls `super().__init__(trust_env=False)`.
   - It then replaces `self._pool` with `httpcore2.AsyncConnectionPool(ssl_context=
     httpx2.create_ssl_context(trust_env=False), network_backend=network, max_connections=100,
     max_keepalive_connections=20, keepalive_expiry=5.0)`. Those are httpx2's own defaults.
   - The replaced pool has opened nothing, and is simply dropped.
   - The swap fails closed. If the attribute `_pool` isn't an `httpcore2.AsyncConnectionPool`
     after `super().__init__`, `__init__` raises `RuntimeError`, so a moved seam can never send a
     request through an unguarded pool.
   - A comment at the swap names `test_httpx2_still_sends_through_the_transports_pool`.
   - `handle_async_request` refuses a scheme other than `https` with `NOT_HTTPS`, and a URL with
     userinfo with `USERINFO`. Both come before anything resolves, and the rest is httpx2's.
7. **`StrangerClient`.**
   - `client(allowed: Iterable[str | IPv4Network | IPv6Network] = ()) -> httpx2.AsyncClient` is
     synchronous, so two callers can't race to build one client.
   - Its cache key is each network as `ipaddress.ip_network(n, strict=False)`, deduplicated and
     sorted by `(version, network_address, prefixlen)`, as a tuple. `()` is the default client.
     That tuple is the `allowed` the client's `_GuardBackend` holds and hands to `refusal_of`.
   - A client is `httpx2.AsyncClient(transport=_GuardTransport(_GuardBackend(allowed, resolve,
     network)), trust_env=False, follow_redirects=False, event_hooks={"response": [_no_redirect]})`.
   - `_no_redirect` awaits `response.aclose()` for any status from 300 to 399, then raises
     `StrangerRefused(REDIRECT)`.
   - `aclose()` closes every client it made, and `StrangerClient` is an async context manager.
     There is no eviction (decision 4 of the epic).
8. **Wiring.** `BackendsComponent.register` adds three lines beside the shared client. They
   import `StrangerClient` from `.backends.outbound` inside `register`, and call
   `mcp.singleton(StrangerClient, lambda: StrangerClient())`. The container enters the async
   context manager and closes it with the server. Nothing else in `components.py` changes, so the
   edit merges cleanly with #168's.
9. **BCK-36 for what exists needs no new test.** The redirect tests are already there:
   - `openai_responses`: `tests/test_backend_send.py:372`, `:385` and `:403`, and
     `tests/test_backend_background.py:233`;
   - the `webhook` notifier: `tests/test_notifiers.py:246`.
10. **Each row loses *(proposed)* and gains one Mismatch note** for the parts that other issues
    build through this interface: #24 and #159 each take off the part they build. Each note is a
    line under its row. It states what the code does, with no issue number, as `Specification.md`
    asks. Under BCK-36:

    > Mismatch: the code has no `a2a` backend and no catalog, so it reaches no card's interface,
    > no catalog's entry and no address in an answer, and builds no entry's origins from its URL
    > fields.

    Under BCK-37:

    > Mismatch: the code has no `a2a` backend and no catalog, so nothing reaches an address on an
    > origin no config entry names, and no catalog lists networks. The check itself is built, and
    > nothing calls it yet.

    The issue's Done list asks for such a note "for anything this issue leaves untrue". Without
    one, both rows would read as wholly shipped.

### Global Constraints

- Python 3.11 floor: no 3.12+ syntax.
- `outbound.py` imports only httpx2, httpcore2, anyio and the standard library, and is imported
  only inside `register`, so `hotline schema` loads nothing new (`test_schema_loads_no_fastmcp`).
- No test resolves a real name or opens a socket. Every request goes through a fake resolver and a
  fake network.
- No refusal's text, nor `str()` of any exception the guard raises, names a host or an address.
  The dial and lookup errors are rewritten to fixed texts for this (decision 4). Only the WARNING
  names them.
- `backends/base.py` (`AgentAuth`, `auth_headers`) and the config are #168's: leave them alone.
- No route or config changes: `generated/` and the wiki's generated pages stay as they are.
- No task changes a file under `.github/`. The PR takes the `no changelog` label: Dr K sets it, and
  `CHANGELOG.md` is not touched.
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

1. **A trailing dot or a mixed-case host:** `https://Example.com./` is not `example.com`'s
   origin, and `HTTPS://EXAMPLE.COM/` is (Task 1).
2. **An allowance of one family never admits the other:** with `allowed=[10.0.0.0/8]`,
   `::ffff:10.0.0.1` and `64:ff9b::a00:1` are still refused (Task 1).
3. **Equal lists written differently share a client:** `["10.0.0.1/8", "fd00::/8"]` and
   `["fd00::/8", "10.0.0.0/8", "10.0.0.0/8"]` give the same client, and mixing the two families
   doesn't make the sort raise (Task 2).
4. **A dial that fails moves on, and nothing resolves again.** A name with two public addresses
   whose first refuses the connection is served by the second, and the resolver is asked once
   (Task 2).
5. **A redirect through `client.stream()`** is refused as `client.get()`'s is (Task 3).

---

## The fakes (Tasks 2 and 3)

In `tests/test_outbound.py`, built on httpcore2's own `AsyncMockBackend` and `AsyncMockStream`,
so the fake behaves as httpcore2's own test double does:

- `FakeNetwork(httpcore2.AsyncMockBackend)` takes the response bytes, and `refuse: set[str]`, the
  IPs whose connect raises `httpcore2.ConnectError(f"Connect call failed ('{host}', {port})")`,
  the text a real failed connect carries. It records `dialled: list[tuple[str, int]]`, a refused
  dial included, and every stream it hands out.
- Its stream, an `AsyncMockStream`, records `server_names`, `ssl_contexts`, the bytes written, and
  whether `aclose` ran.
- `FakeResolver(answers: dict[str, list[list[str]]])` gives a name's next answer on each call and
  counts the calls by name. A test that proves one lookup gives a second answer that would pass
  where the first is refused, or the reverse.
- `OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"`.
- `guard(answers, response=OK, refuse=()) -> tuple[StrangerClient, FakeResolver, FakeNetwork]`
  builds the three.

---

### Task 1: The verdicts

**Files:**
- Create: `kubed/hotline/backends/outbound.py` (`Origin`, `origin_of`, `carries_credentials`,
  `refusal_of`, `StrangerRefused`, the five reason constants, `_CARRIERS_REFUSED`)
- Test: `tests/test_outbound.py`

**Interfaces:**
- Produces:
  - `Origin(scheme: str, host: str, port: int | None)`;
  - `origin_of(url: str) -> Origin`;
  - `carries_credentials(url: str, origins: Iterable[Origin]) -> bool`;
  - `refusal_of(ip: IPv4Address | IPv6Address, allowed: Sequence[IPv4Network | IPv6Network] = ()) -> str | None`;
  - `StrangerRefused(reason: str)`, with `.reason`;
  - `NOT_HTTPS`, `USERINFO`, `NO_ADDRESS`, `NOT_PUBLIC`, `REDIRECT`.

**Seams:**
- `carries_credentials`, with `origin_of` beside it. It catches a credential sent to a look-alike
  origin, through case, the default port, the scheme, another port, a suffix host or userinfo. It
  misses nothing of BCK-36 that the code holds today.
- `refusal_of`. It catches every address form BCK-37 names, on whichever Python CI runs. It misses
  the lookup and the dial, which are Task 2's.

- [ ] **Step 1: Write the tests**, one parametrised test per verdict:
  - `test_the_same_origin_carries_credentials`: `HTTPS://Example.com:443/x` and
    `HTTPS://EXAMPLE.COM/` against `[origin_of("https://example.com/")]` are `True`.
  - `test_another_origin_carries_none`: each of these against `https://example.com/` is
    `False`:
    - `http://example.com/`
    - `https://example.com:8443/`
    - `https://example.com.example.net/`
    - `https://example.com@evil.example/`
    - `https://Example.com./`

    `origin_of("https://example.com@evil.example/").host == "evil.example"`, and
    `origin_of("ftp://example.com/").port is None`.
  - `test_refusal_of_refuses_what_is_not_public`: each of these gives `NOT_PUBLIC`, and no
    reason contains the address's text:
    - `127.0.0.1`, `10.0.0.1`, `169.254.169.254`, `100.64.0.1`, `224.0.0.1`, `0.0.0.0`;
    - `::1`, `fe80::1`, `fe80::1%eth0`, `fc00::1`, `fec0::1`;
    - `::ffff:10.0.0.1`, `::10.0.0.1`, `64:ff9b::a9fe:a9fe`, `64:ff9b:1::a00:1`,
      `2002:a00:1::1`, `2001::1`.
  - `test_refusal_of_passes_a_public_address`: `8.8.8.8`, `2606:4700::1111`,
    `64:ff9b::808:808` and `::8.8.8.8` give `None`. The last two are `is_reserved` in
    `ipaddress`, which is what decision 2's order is for.
  - `test_an_allowed_network_passes_only_itself`:
    - with `allowed=[ip_network("10.0.0.0/8")]`, `10.0.0.1` gives `None`;
    - `::ffff:10.0.0.1` and `64:ff9b::a00:1` still give `NOT_PUBLIC`;
    - `10.0.0.1` with `allowed=[ip_network("fd00::/8")]` gives `NOT_PUBLIC`.
  - `test_a_refusal_is_its_reason`: `str(StrangerRefused(NOT_HTTPS)) == "not https"` and
    `.reason == "not https"`, and each constant is the exact text of decision 3.
- [ ] **Step 2: Run them:** `pytest tests/test_outbound.py -v`. They fail: there is no module.
- [ ] **Step 3: Write** the module's docstring (the guard, BCK-36 and BCK-37, and why it is the
  one way to a stranger's address), then the names above, by decisions 1 to 3.
- [ ] **Step 4: Run** `pytest tests/test_outbound.py -v`, which passes, then the global checks.

---

### Task 2: The guarded connect

**Files:**
- Modify: `kubed/hotline/backends/outbound.py` (`Resolve`, `_lookup`, `_GuardBackend`,
  `_GuardTransport`, `StrangerClient` with `client` and `aclose`)
- Test: `tests/test_outbound.py` (the fakes, and the tests below)

**Interfaces:**
- Consumes: Task 1's `refusal_of`, `StrangerRefused` and the reasons.
- Produces:
  - `StrangerClient(*, resolve: Resolve | None = None, network: httpcore2.AsyncNetworkBackend | None = None)`;
  - `StrangerClient.client(allowed: Iterable[str | IPv4Network | IPv6Network] = ()) -> httpx2.AsyncClient`;
  - `await StrangerClient.aclose()`, and `async with StrangerClient()`.

**Seams:**
- `StrangerClient(resolve=..., network=...).client(allowed)` and a request on it (`get`), with
  the fakes at the two edges. It catches the guard checking an address other than the one it
  dials, a second lookup, an unchecked address in a mixed answer, a lost TLS name, and a reason
  that leaks the address. It misses a real resolver's and a real socket's behaviour, by the rule
  that no test reaches the network.
- `test_httpx2_still_sends_through_the_transports_pool`. It catches an httpx2 release that moves
  the private `_pool` seam.

- [ ] **Step 1: Write the fakes** as "The fakes" above says.
- [ ] **Step 2: Write the tests.** Each request is `await client.get(url)` with
  `url = "https://agents.example.com/x"` unless the test says otherwise.
  - `test_a_mixed_answer_is_refused_and_nothing_connects`:
    - the name answers `["8.8.8.8", "10.0.0.1"]`;
    - the request raises `StrangerRefused` with reason `NOT_PUBLIC`;
    - `network.dialled == []`;
    - neither the address nor the host is in `str(exc)`.
  - `test_the_dialled_address_is_the_checked_one`, in two cases. A second lookup would answer
    differently in each, so a guard that looked up again to dial would fail it:
    - with answers `[["8.8.8.8"], ["10.0.0.1"]]`, the request answers `200`,
      `network.dialled == [("8.8.8.8", 443)]`, and the resolver was called once;
    - with answers `[["10.0.0.1"], ["8.8.8.8"]]`, the request raises
      `StrangerRefused(NOT_PUBLIC)`, nothing was dialled, and the resolver was called once.
  - `test_tls_is_checked_against_the_name`:
    - the stream's `server_names == ["agents.example.com"]`;
    - its `ssl_contexts[0].check_hostname` is true, and its `verify_mode` is `ssl.CERT_REQUIRED`;
    - the written request holds `b"Host: agents.example.com"`, while `dialled` holds `8.8.8.8`.
  - `test_an_ip_in_the_url_is_judged_as_a_resolved_one`:
    - `https://10.0.0.1/` and `https://[::1]/` raise `StrangerRefused(NOT_PUBLIC)`;
    - the resolver was never called, and nothing was dialled;
    - `https://8.8.8.8/` is dialled at `8.8.8.8` without a lookup.
  - `test_a_resolved_zone_index_is_refused`: an answer of `["fe80::1%eth0"]` raises
    `StrangerRefused(NOT_PUBLIC)`, and nothing is dialled.
  - `test_an_empty_answer_is_refused`: `[]` gives `NO_ADDRESS`.
  - `test_http_and_userinfo_are_refused_before_any_lookup`:
    - `http://agents.example.com/` gives `NOT_HTTPS`;
    - `https://user:pw@agents.example.com/` gives `USERINFO`;
    - the resolver was never called.
  - `test_a_hanging_lookup_is_cut_at_the_connect_timeout`:
    - the resolver sleeps forever;
    - with `timeout=httpx2.Timeout(5, connect=0.05)`, the request raises `httpx2.ConnectTimeout`
      within a second;
    - the host is not in its text.
  - `test_a_failed_lookup_is_a_connect_error`: a resolver that raises `socket.gaierror` gives
    `httpx2.ConnectError`, and the host is not in its text.
  - `test_a_failed_dial_moves_to_the_next_checked_address`:
    - the name answers `["8.8.8.8", "1.1.1.1"]`, with `refuse={"8.8.8.8"}`;
    - the request answers `200`;
    - `dialled` is `[("8.8.8.8", 443), ("1.1.1.1", 443)]`;
    - the resolver was called once.
  - `test_a_failed_dial_names_no_address`:
    - the name answers `["8.8.8.8"]`, with `refuse={"8.8.8.8"}`;
    - the request raises `httpx2.ConnectError`;
    - neither `8.8.8.8` nor the host is in its text.
  - `test_the_warning_names_the_host_and_the_address`: with `caplog` at WARNING on
    `kubed.hotline.backends.outbound`, the mixed answer's record holds `agents.example.com` and
    `10.0.0.1`.
  - `test_an_allowed_network_is_reached`:
    - `client(["10.0.0.0/8"])` reaches a name that answers `["10.0.0.1"]`;
    - `client()` on the same `StrangerClient` refuses it.
  - `test_equal_network_lists_share_a_client`:
    - `client(["10.0.0.1/8", "fd00::/8"])` is `client(["fd00::/8", "10.0.0.0/8", "10.0.0.0/8"])`;
    - `client()` is `client([])`;
    - `client(["10.0.0.0/8"])` is neither of them.
  - `test_aclose_closes_every_client`: after `async with StrangerClient(...) as s:` makes two
    clients, both are `is_closed`.
  - `test_httpx2_still_sends_through_the_transports_pool`:
    - `isinstance(httpx2.AsyncHTTPTransport()._pool, httpcore2.AsyncConnectionPool)`;
    - `"self._pool" in inspect.getsource(httpx2.AsyncHTTPTransport.handle_async_request)`;
    - a transport whose `super().__init__` sets no `_pool` (monkeypatched) makes `_GuardTransport`
      raise `RuntimeError`.
- [ ] **Step 3: Run them:** `pytest tests/test_outbound.py -v`. They fail: there is no
  `StrangerClient`.
- [ ] **Step 4: Write** `_lookup`, `_GuardBackend`, `_GuardTransport` and `StrangerClient`, by
  decisions 4 to 7. Leave `_no_redirect` to Task 3: build the clients here without the hook.
- [ ] **Step 5: Run** `pytest tests/test_outbound.py -v`, which passes, then the global checks.

---

### Task 3: No redirect, no env proxy, the wiring and the docs

**Files:**
- Modify:
  - `kubed/hotline/backends/outbound.py` (`_no_redirect`, and the clients' `event_hooks`);
  - `kubed/hotline/components.py` (three lines in `BackendsComponent.register`, decision 8);
  - `AGENTS.md` (a layout row and an invariant);
  - `wiki/superpowers/specs/backends.md` (BCK-36's and BCK-37's *(proposed)* off).
- Test: `tests/test_outbound.py`

**Interfaces:**
- Consumes: Task 2's `StrangerClient` and the fakes.
- Produces: `StrangerClient` in the container, the singleton #24 and #159 resolve.

**Seams:**
- A request on `StrangerClient.client()`, as in Task 2. It catches a followed redirect, a stream
  that a refused redirect leaves open, and an env proxy.
- The container: `await app.resolve(StrangerClient)` inside the app's lifespan. It catches a
  missing registration and a client the server never closes.
- `test_schema_loads_no_fastmcp` (`tests/test_main.py`) already covers the import inside
  `register`. It needs no change.

- [ ] **Step 1: Write the tests:**
  - `test_a_redirect_fails_and_is_closed`:
    - the response is `b"HTTP/1.1 302 Found\r\nLocation: https://other.example/\r\nContent-Length: 5\r\n\r\n"`,
      with its body never sent;
    - `get` raises `StrangerRefused(REDIRECT)`;
    - the resolver was never asked for `other.example`;
    - the one stream's `aclose` ran.
  - `test_a_redirect_through_stream_fails_too`: the same response through
    `async with client.stream("GET", url)` raises `StrangerRefused(REDIRECT)`.
  - `test_an_env_proxy_is_ignored`:
    - with `HTTPS_PROXY`, `HTTP_PROXY` and `ALL_PROXY` set to `http://proxy.example:3128`
      (`monkeypatch.setenv`), the request answers `200`;
    - `dialled == [("8.8.8.8", 443)]`;
    - the resolver was never asked for `proxy.example`.
  - `test_the_server_owns_one_stranger_client`:
    - `asgi = create_app().server.http_app()`, and inside `asgi.router.lifespan_context(asgi)`
      two `await app.resolve(StrangerClient)` calls give the same object;
    - its `client()` is held across the exit;
    - after the exit that client `is_closed`.
- [ ] **Step 2: Run them:** `pytest tests/test_outbound.py -v`. They fail: no hook, and no
  registration.
- [ ] **Step 3: Write** `_no_redirect` and add it to every client (decision 7). Add the
  registration (decision 8).
- [ ] **Step 4: Run** `pytest tests/test_outbound.py tests/test_main.py -v`, which passes.
- [ ] **Step 5: The docs.**
  - In `wiki/superpowers/specs/backends.md`, take *(proposed)* off BCK-36 and BCK-37, and add
    decision 10's Mismatch note under each row. Change nothing else.
  - In `AGENTS.md`'s layout, after the `backends/webhooks.py` row, add:
    `| kubed/hotline/backends/outbound.py | The outbound guard (BCK-36, BCK-37): origin_of, carries_credentials, refusal_of, StrangerRefused and StrangerClient |`
    with the names in backticks.
  - Under **Learned invariants**, after the `openai_responses` `_join` bullet, add:

    > - **An address Hotline didn't take from its config is reached only through
    >   `StrangerClient`** (`backends/outbound.py`, BCK-37). There is one client per set of
    >   allowed networks, normalised, because a pooled connection would carry one caller's
    >   allowance to another. It resolves once, judges every address with `refusal_of`, and dials
    >   a checked IP. TLS still checks the name. It takes no env proxy and fails any 3xx. A
    >   credential goes with a request only when `carries_credentials` says so (BCK-36).
    >   `StrangerRefused` is a plain exception whose text is a fixed reason, raised from the
    >   transport or the response hook, so a caller catches it beside `httpx2.HTTPError`. Only the
    >   guard's WARNING names the host and the address. `ipaddress.is_global` alone is never the check. The transport
    >   swaps httpx2's private `_pool`, and
    >   `tests/test_outbound.py::test_httpx2_still_sends_through_the_transports_pool` fails if
    >   httpx2 moves it.
- [ ] **Step 6: Run** the global checks, model-docs' among them.
