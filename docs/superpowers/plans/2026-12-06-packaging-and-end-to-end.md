# Packaging and End to End Implementation Plan

> **History.** Proved Epic 1 end to end against the mock Responses endpoint and two replicas on
> one Redis, and deleted the empty `upstream/` package. SHIPPED in PR #37 (Epic 1,
> kubed-io/hotline#2). Its requirements are PKG-1 to PKG-11 and STA-1 to STA-15 in the wiki spec. A
> `reply` field of the task view is `message` (MCP-11, DOM-10), and a "peer" is a member. **Do not
> execute: this plan is history.**

**Goal:** Prove Epic 1 end to end. The real composition serves MCP and A2A against the mock Responses endpoint, with nothing inside Hotline faked. Two replicas on one Redis read, wake and cancel each other's tasks. The empty `upstream/` package goes, CI's OpenAPI lint gets its guard test, and the README describes what Hotline is now (#8: PKG-8, PKG-9, HTTP-3's CI clause, STA's use cases).

**Architecture:**
- No production code changes, except deleting `kubed/hotline/upstream/`.
- The tests build the server with `create_app({...})`, run its lifespan (so the real Docket worker runs every turn), and give it exactly one stand-in: the container's `httpx2.AsyncClient`, overridden with `client_for(mock.app)`, so the real `openai_responses` backend talks to `OpenAIMock`.
- Two replicas are two such apps in one process and one event loop, on one Redis prefix.

**Tech Stack:**
- Python ≥ 3.11 and `kubed-mcp[tasks,store]>=0.10.0,<0.11` (Docket, `Store`, `Bus`).
- Tests: pytest with pytest-asyncio, the `engine` fixture (memory, plus Redis in CI), `fastmcp.Client` with `StreamableHttpTransport`, `fastmcp_tasks.client.call_tool_task`, `a2a-sdk>=1.4,<2` and `tests/streaming_asgi.py`.
- For the subscriber count, `redis.asyncio.Redis`. It comes with Docket, and only a test imports it.

**Spec:** this plan's Design section, plus the wiki rows pinned by this branch's `wiki` submodule: `wiki/superpowers/specs/package.md` (PKG-8 to PKG-11 and its use cases), `state.md` (STA-5 to STA-15 and its use cases) and `http.md` (HTTP-1, HTTP-3).

#8's notes are the approved brief. They are in notes mode, with no draft spec on the branch. #2 split HTTP-4 out into #43, and Dr K approved the brief (`spec approved`, 2026-12-06). This plan is the record, and it writes no separate spec file, following the earlier plans on this repository. What it adds to the brief is marked **Found** (read in the code) or **Decided** (a choice the brief left open). Two points correct the brief; see "Corrections to the brief".

---

## Design

### Scope

- **In:**
  1. Delete `kubed/hotline/upstream/` and tidy what refers to it.
  2. The `Lint OpenAPI` guard test (HTTP-3's CI clause).
  3. End-to-end tests of the real composition through every front door.
  4. Two replicas on one Redis.
  5. The Redis subscriber count per path A turn (#2's open question).
  6. The README, CONTRIBUTING and `wiki/Architecture.md` rewritten for Epic 1.
  7. Spec rows on the wiki's `issue-8` branch.
- **Out:**
  - HTTP-4 (`kubed.mcp.docs`, `Configuration.md`, `Endpoints.md`), which is #43.
  - #42's items: the A2A wording, the path B hang-up, and the stream gaps.
  - Pinning `@redocly/cli` past `@2`.
  - Any workflow edit. The tests run in the existing `Test` job, whose `redis:8` service the Redis legs already use.
- **Already built, so no work (Found):**
  - **PKG-8:** `package.yml`'s "Verify the Wheel Carries No Profiler" step, which `pr.yml` calls.
  - **PKG-9:** the Dockerfile's runtime + `telemetry` install, `USER 65534`, and its import check on -slim.
  - **PKG-10:** `test_the_image_serves_http_on_every_address`.
  - **PKG-5 to PKG-7:** `tests/test_packaging.py`.
  - **The Redis leg:** `test_ci_runs_the_record_tests_on_redis`.
  - `grep -rn NotImplementedError kubed/` already prints nothing.
- **CHANGELOG:** the PR takes `no changelog`. Removing an empty internal package, adding tests and fixing docs change nothing a user installs.

### Corrections to the brief

- **A path A cancel "with the mock's cancel seen" needs a background agent. Found:** in `openai_responses._exchange`, a cancelled turn posts `/v1/responses/{id}/cancel` only when `agent.body["background"]` is true and a response id is known. A plain `hang` turn is cancelled by closing its request, which `OpenAIMock` records as `closed`, and posts nothing.
  - **Decided:**
    - Every cancel test uses the `worker` agent (`body: {background: true}`) against `OpenAIMock(stuck=True)`, with `POLL_INTERVAL` patched to `0.01`. It asserts `mock.cancelled == [<the response id>]`.
    - One test also cancels a plain `hang` turn, and asserts `mock.closed` and no cancel POST.
- **A cross-replica cancel must know which worker ran the turn.** Path B's Docket work, and path A's MCP task execution (fastmcp-tasks runs it on Docket too), may run on either replica's worker. Neither can be forced from outside.
  - **Decided:** a pass-through spy on `Hub.run_turn` records the `Hub` that ran each turn. The test then cancels from the other app.
  - The spy calls the real method, so nothing in Hotline is faked.

### Found in the code

- **The lifespan and a real Docket are already used** by `tests/test_agent_tools.py::over_http`. It calls `asgi = app.server.http_app()`, enters `asgi.router.lifespan_context(asgi)`, and uses `fastmcp.Client(StreamableHttpTransport(url, headers=…, httpx_client_factory=…))` over `httpx2.ASGITransport(app=asgi)`. Its tests still override the backend with `Scripted`. Nothing yet runs the real backend under the real Docket.
- **The backend's HTTP client is one container singleton.** `BackendsComponent` registers `httpx2.AsyncClient`. `app.override(httpx2.AsyncClient, client)` reaches the backend, as `test_backend_configured.py` does.
- **`StreamingASGITransport` opens its task group in the task that enters it.** So a helper that enters it is an `async with` inside the test, never a fixture.
  - Its requests may come from Docket's worker tasks, which is fine while it is entered.
  - The order is: the backend's client first (outermost), then the lifespan, then the caller's client.
- **The agent fields:** an agent may set only `model` and `body`. `stream` is the backend entry's field. So a streaming agent needs a backend entry of its own.
- **`OpenAIMock`'s turns:**
  - `deploy` with `tools` in the body asks for approval `mcpr_<n>`. An `mcp_approval_response` answering it gives `deployed`.
  - `hang` hangs.
  - A background request answers `queued`, and its poll then answers `in_progress` once, or forever when `stuck`.
  - Anything else answers `turn <n>`.
- **The bus channel is `<store prefix>:bus:<topic>`** (MAIL-19, #4's finding). Path A's runner listens on `cancel:task:<id>` (`hub.cancel_topic`).
- **`Hub.stop()` (STA-14) fails every turn running on that replica at once** with `the server stopped; send again`, through `TasksComponent(before_drain=(stop_hub,))`.
- **HTTP-1:** the health body and the agents' and A2A's reports are built and tested (`test_health_reports_what_each_component_reports`). "Backend reachability through `ready()`" isn't: no component has a `ready()`.

### The shared harness (`tests/served.py`)

One module that every end-to-end and replica test uses. It is imported as `tests.served`.

- **The config:**
  - `BACKENDS`:
    - `openai`: `openai_responses` at `http://openai.example.com/v1/responses`, `auth: {type: bearer, token: sk-test}`;
    - `openai-stream`: the same with `stream: true`.
  - `AGENTS`, each with `model: gpt-5`:
    - `assistant` on `openai`;
    - `deployer` on `openai`, `body: {tools: [TOOL]}`, with `TOOL` copied from `test_backend_answer.py`;
    - `worker` on `openai`, `body: {background: true}`;
    - `streamer` on `openai-stream`.
  - `def config(store: dict[str, Any], **hub: Any) -> dict[str, Any]` returns `{**store, "hub": {"default_wait": ENDS, "max_wait": ENDS, **hub}, "backends": BACKENDS, "agents": AGENTS}`, with `ENDS = 10.0`.
- **`@dataclass class Served`:** `app: QuickMCP`, `asgi: Any`, and `http: httpx2.AsyncClient` (a `StreamingASGITransport` over `asgi`, `base_url="http://test"`; a2a-sdk takes it too). It has one method:
  - `def mcp(self, headers: dict[str, str] | None = None, **options: Any) -> fastmcp.Client` builds a client at `http://test/mcp` over `httpx2.ASGITransport(app=self.asgi)`, as `over_http` does.
- **`@asynccontextmanager async def serving(app: QuickMCP, mock: OpenAIMock, *, streaming: bool = False) -> AsyncIterator[Served]`:**
  1. enters `client_for(mock.app, streaming)` and overrides `httpx2.AsyncClient` with it;
  2. enters the lifespan;
  3. enters `Served.http`;
  4. yields.
  - Its docstring says to use it with `async with` inside the test, never in a fixture.
- **`def posts(mock: OpenAIMock) -> list[Seen]`** lists the mock's `POST /v1/responses` requests: one per turn.
- **`@pytest.fixture def fast_polls(monkeypatch)`** sets `openai_responses.POLL_INTERVAL` to `0.01`.
- **`OpenAIMock` gains a gate,** in `tests/mock_backends.py`:
  - `self.gate = anyio.Event()` and `self.waiting = 0`.
  - An input of `"gated"` adds 1 to `waiting`, awaits `gate`, takes the 1 off again, then answers as any other turn does (`turn <n>`).
  - That is how a test holds a turn running for as long as it needs, and then lets it finish.

### End to end (`tests/test_e2e.py`, STA use case 3)

Each test takes the `engine` fixture, so it runs on the memory engine and, in CI, on Redis too. **Decided:** that is STA's third use case, "every behaviour is the same" on one process with either engine. It costs nothing more in CI.

Every test asserts three things: the reply, the stored task (read through `Hub.get` or `TaskRecords`), and `len(posts(mock))` equal to the number of turns.

- **MCP path B:** `send_message` from a legacy-mode client. The turn is queued on Docket, and a pass-through spy on `Turns.enqueue` saw it, as `test_agent_tools.py`'s `queued` does. Then `get_task` and `task://{task_id}` give the same task.
- **MCP path A:** `call_tool_task(client, "send_message", …)` returns the result, and `Turns.enqueue` was never called.
  - `task.cancel()` on a `worker` turn (stuck) ends it `cancelled` with `cancelled by the caller`, and `mock.cancelled` names its response.
  - The same on a plain `hang` turn: `mock.closed` is true and `mock.cancelled == []`.
- **The `agents` mode:** with `Hotline-Tools: agents` and `Hotline-Agents: assistant`, the tool `assistant` answers `turn 1`, and its task's agent is `default/assistant`.
- **A2A JSON-RPC with a2a-sdk:** the card → `SendMessage` (blocking) → `GetTask` → `ListTasks` (the one task) → `CancelTask` of a stuck `worker` task (`TASK_STATE_CANCELED`, and the mock's cancel seen).
- **A2A SSE:** `SendStreamingMessage` to `streamer`. The first event is the task. Then come status updates (and an artifact update, if the record has one) in version order, ending `TASK_STATE_COMPLETED` with the reply `Hello`.
- **An approval round trip through MCP path B:**
  - `deploy` to `deployer` is `input_required`, with one pending input `mcpr_<n>`;
  - `send_message(task_id=…, input_id=…, decision="approve")` then completes with `deployed`;
  - the mock saw two POSTs, the second with an `mcp_approval_response`.

### Two replicas on one Redis (`tests/test_replicas.py`, STA use case 1, package use case 2)

- **Redis only.** A module fixture `shared()` skips unless `HOTLINE_TEST_REDIS_HOST` is set. It returns `{"store": {"engine": "redis", "prefix": f"hotline-test-{uuid4().hex}"}, "redis": {host, port}}`.
  - Two apps on the memory engine in one loop share their queue, store and bus under one `store.prefix`, and nothing under two (Task 1's finding 2). Replicas are a Redis deployment, so the tests are Redis's.
- **Setup:**
  - `a = create_app(config(shared))` and `b = create_app(config(shared))`, both against one `OpenAIMock`.
  - Each is under its own `serving(...)`, held in its own `AsyncExitStack`, so a test can stop one replica and keep the other.
- **The caller is `Hotline-Agent: alice` on every request, MCP and A2A alike.** MCP's anonymous caller is `anonymous` and A2A's is `a2a`, and either would make the other replica's reads not found.
- **The `ran_on` spy:** a pass-through wrapper on `Hub.run_turn` appends `self` to a list. A test compares it with `await a.resolve(Hub)` and `await b.resolve(Hub)`.
- **The scenarios** are listed in Task 5, with their tests.
- **The dead-replica use case (STA-11, end to end)** goes in only if Task 1 finds a public setting for Docket's redelivery timeout. Otherwise this plan records why, and STA-11 stays covered by `test_hub_turns.py`.

### Redis subscribers per path A turn (#2's open question)

- `test_one_subscriber_per_running_path_a_turn`, on one app on Redis:
  1. a warm-up turn, then a baseline of `INFO clients` → `connected_clients`;
  2. `N = 5` path A turns, all `gated`, started at once;
  3. once `mock.waiting == N`: `PUBSUB NUMSUB` on each `<prefix>:bus:cancel:task:<id>` is exactly 1, and the client count is read;
  4. then `mock.gate.set()`, every result is read, and `NUMSUB` is 0 on every channel.
- **Decided:** the hard assertions are on `NUMSUB`, which is exact. Connection pools grow under load and keep their connections, so the client count is only recorded:
  - `record_testsuite_property("redis_clients_per_turn", (during - before) / N)` puts it in the JUnit XML that `Test results` publishes (`record_property` is incompatible with pytest's default `xunit2` family, which CI's `--junit-xml` uses);
  - the PR body quotes it;
  - the README states it ("one Redis subscriber per running MCP-task turn", plus the measured connection count).

### Docs

- **README:** "Project status" and "Try the bootstrap server" become "Project status" and "Run it":
  - **What it serves:**
    - MCP: `list_agents`, `send_message`, `get_task`, the `directory`/`agents`/`off` tool modes, `task://` and `card://`;
    - A2A 1.0, one Agent Card and JSON-RPC endpoint per agent;
    - `GET /agents`, `/health`, and `/openapi.yaml`.
  - **A config:** point at `examples/config.yaml` and `hotline --config-file`.
  - **One replica:** the memory engine, the default.
  - **Several replicas:** `STORE_ENGINE=redis` and `REDIS_HOST`. More than one replica on the memory engine is a misconfiguration (STA-15), and `/health`'s `store` report shows the engine.
  - **Deployment notes:**
    - set `a2a.public_url` behind a proxy or cache, or the card URLs follow the Host header;
    - callers are self-declared (`Hotline-Agent`), not authenticated, so deploy behind auth. Anonymous callers share `anonymous` (MCP) and `a2a` (A2A);
    - set `server.graceful_timeout` short, because open A2A SSE streams end only then (#42);
    - put credentials in `auth` and `params` through `{env: NAME}`;
    - the `enableServiceLinks: false` note stays;
    - the measured subscriber line.
- **CONTRIBUTING.md's "Where things live" is stale. Found:** it names `app.py` and `test_hello.py`. It points at AGENTS.md's Layout table instead of repeating it.
- **`wiki/Architecture.md`:** line 25's "bootstrap milestone" becomes the same status line as the README's. Line 21's history list stays.

### Spec rows (wiki, `issue-8` branch)

- **HTTP-3:** drop *(proposed)* from "CI runs that lint".
- **HTTP-1. Decided:** drop *(proposed)* from the health route and its body, which are built and tested. "Backend reachability through `ready()`" becomes its own sentence and keeps *(proposed)*.
- **PKG-11:** drop *(proposed)*. The entry point is in `pyproject.toml`, and `tests/test_backends.py` discovers it.
- **STA's use cases** link `tests/test_replicas.py` (the first) and `tests/test_e2e.py` (the third). The second links `test_replicas.py` or `test_hub_turns.py`, per Task 1. **Package's use cases** link the same.
- **STA-13** gets the measured sentence: "a running path A turn holds one Redis subscription."

---

## Global Constraints

- Python 3.11 floor, with no 3.12+ syntax.
- Production code changes only by deleting `kubed/hotline/upstream/` and its `packages` entry.
- FastMCP names come through `kubed.mcp` in production code. Tests may import `fastmcp.Client`, `fastmcp.client.transports`, `fastmcp_tasks.client`, `a2a`, `httpx` and `redis.asyncio`, as in-process clients only.
- No private kubed-mcp, FastMCP or Docket import in a test. A pin that would need one records the finding instead.
- **Nothing inside Hotline is faked in `test_e2e.py` or `test_replicas.py`.** The only override is `httpx2.AsyncClient`. A spy calls the real method.
- A test never serves: no `cli([...])` without `check` or `schema`. The servers are ASGI apps under their own lifespan.
- Hosts are `example.com`. No credential beyond the mock's `sk-test`.
- Every bounded wait is `asyncio.timeout(ENDS)` or `until(..., timeout=ENDS)`. None is an assertion on timing, except Task 5's wake test, which says so.
- Every task ends with these passing: `ruff check .`, `pytest`, `python scripts/generate_wiki.py --check` and `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`. `generated/` must not change. Redis legs run with `HOTLINE_TEST_REDIS_HOST=127.0.0.1 HOTLINE_TEST_REDIS_PORT=6379` when a Redis is at hand, and in CI's `Test` job always.

## Review Focus

1. **A rolling restart stops the replica running a turn.** The task ends `failed` with `the server stopped; send again`, the other replica reads it, and the mock saw one POST (Task 5: `test_a_stopped_replica_fails_its_turn_and_the_other_reads_it`).
2. **An approval asked on one replica is answered on the other.** The answer turn runs once, from whichever worker, and completes (Task 5: `test_an_approval_asked_on_a_is_answered_on_b`).
3. **A conversation started on A continues on B.** The follow-up carries A's response id as `previous_response_id`, so the agent keeps its thread (Task 5: `test_a_conversation_continues_across_replicas`).
4. **A replica wrongly run on the memory engine.** `/health` shows `{"engine": "memory", "prefix": "hotline"}`, which is what the README tells an operator to check (Task 7: `test_health_reports_the_store_engine`).
5. **A plain (non-background) turn is cancelled.** The request is closed, and no cancel POST is invented (Task 3: `test_path_a_cancel_closes_a_plain_turn`).

---

### Task 1: Pin what two replicas in one process need from kubed-mcp 0.10

**Files:**
- Modify: `tests/test_upstream_pins.py` (a new section, "What two replicas need (#8's Task 1 findings)"), and this plan's "Task 1 findings"

**Interfaces:**
- Produces: the findings, one pin each. Task 5 takes its setup from them, and Task 6 its channel name.

- [ ] **Step 1: Install and read.** Run `pip install -e ".[test,build]"`. Read kubed-mcp's `tasks.py` (how `TasksComponent` names and builds its `Docket` and `Worker`, and whether any public argument or setting reaches `redelivery_timeout`), `bus.py` (the channel name, and whether a listen opens its own connection), and `store.py` (the memory engine's scope). Answer:
  1. Do two apps on one Redis, with the same `store.prefix`, share one Docket queue? Does each lifespan start its own worker? Can a turn queued on A be run by B's worker? Can both lifespans be held at once in one loop?
  2. Do two apps on the memory engine share nothing?
  3. Is a bus topic `T` the Redis channel `<prefix>:bus:T`?
  4. Can a test set the worker's redelivery timeout through a public kubed-mcp API?
- [ ] **Step 2: Write one pin per answer.** Each builds its apps as `_app` does: `components()` with the `TasksComponent` replaced, here by `TasksComponent(concurrency=1, work=(probe,))`. `probe(n: int, hub: Inject[Hub])` appends `(n, hub)` to a module list and awaits a module `anyio.Event` when `n == 1`.
  - `test_two_apps_on_one_redis_share_one_docket_queue` (Redis only):
    - both lifespans are entered in one `AsyncExitStack`;
    - `probe(1)` is added on A's Docket, and the test waits until it runs, on hub X;
    - `probe(2)` is added on A's Docket, and it runs on the other hub, because X's only slot is busy;
    - then the event is set.
  - `test_two_apps_on_the_memory_engine_share_nothing`: the same setup, with no `store` section.
    - `probe(1)` holds A's only slot, and `probe(2)` is added on A's Docket.
    - After 0.5 s it hasn't run: B's worker never sees A's queue.
    - Once the event is set, both ran on A's hub.
  - `test_a_bus_topic_is_a_redis_channel_under_the_prefix` (Redis only): a `redis.asyncio` subscriber on `<prefix>:bus:cancel:task:x` receives `Bus.publish("cancel:task:x", …)`.
  - `test_the_worker_redelivery_timeout_is_not_public`: pins that `TasksComponent`'s signature has no redelivery argument, if that is what Step 1 found. If an argument exists, it pins instead that a test can set it.
- [ ] **Step 3: Run them.** Run `pytest tests/test_upstream_pins.py -v`, with Redis for the Redis pins. Expected: PASS. A pin that can't pass is a finding: record what is true instead.
- [ ] **Step 4: Fill in "Task 1 findings", then decide:**
  - **If 1 fails** (no shared queue in one process), the second replica runs in a subprocess. Record why. A PR on a sub-issue can't report back, so this is decided here:
    - `python -m kubed.hotline --config-file <tmp>/config.yaml` with `TRANSPORT=http`, `PORT=<a free port>`, and `STORE_ENGINE=redis`, `REDIS_HOST` and `STORE_PREFIX` as A's;
    - waited for on `/ready`, and terminated at the end;
    - the mock is served by `uvicorn.Server` on 127.0.0.1 in the test's loop. Both replicas reach it over a real socket: A with no client override, B through its config.
    - Every Task 5 scenario keeps its name. The `ran_on` spy can't see B, so a cancel goes to the replica that holds no runner, read from the record's `runner_key` and the spy on A.
  - **If 3 fails,** Task 6 subscribes to the channel kubed-mcp does use, and names it in the README.
  - **If 4 finds no public setting,** the dead-replica test is out. The finding says why, and Task 7's wiki row links `test_hub_turns.py` for STA's second use case.
- [ ] **Step 5: Checks.** Run `ruff check .` and `pytest`.
- [ ] **Step 6: Commit.** `test: pin what two replicas on one Redis need from kubed-mcp 0.10`

### Task 1 findings

Read on kubed-mcp 0.10.2, fastmcp-tasks 4.2.7 and pydocket 0.33.2. The pins are the section "What two replicas need (#8's Task 1 findings)" of `tests/test_upstream_pins.py`. The probe pins use `TasksComponent(concurrency=1, work=(probe,))`: those are the real argument names.

1. **Two apps on one Redis and prefix share one Docket queue. Yes, to all four parts.**
   - kubed-mcp names the queue `<store_prefix>-tasks`, on the `redis` section's URL (`kubed/mcp/tasks.py:384-391`). Docket shares a queue by name and URL (`fastmcp_tasks/settings.py:34-44`).
   - Each lifespan starts its own Docket and Worker (`fastmcp_tasks/lifespan.py:74-111`). Each worker resolves from its own app's container: kubed-mcp sets `WORKER` around that lifespan only (`kubed/mcp/tasks.py:115-132`).
   - Both lifespans are held at once in one loop, in one `AsyncExitStack`.
   - Pin: `test_two_apps_on_one_redis_share_one_docket_queue`. `probe(1)` added on A's Docket holds one worker's only slot, and `probe(2)`, also added on A's, runs on the other app's hub.
   - In one process both workers are named `<hostname>#<pid>` (`docket/worker.py:230`): kubed-mcp passes no `worker_name`. Neither the shared queue nor redelivery minds.
2. **Two apps on the memory engine share nothing only under two prefixes.**
   - Docket keeps one burner-redis per `memory://` URL and loop (`docket/_redis_memory.py:17-26`, `53-68`), and kubed-mcp passes `memory://` to every app (`kubed/mcp/tasks.py:381-382`). So the queue name alone tells two apps apart.
   - Two apps with no `store` section both get the prefix `hotline`, the server's name (`kubed/mcp/app.py:673-678`), and share the queue. The store and the bus do too: `MemoryEngine` is one burner-redis per loop (`kubed/mcp/store.py:41-43`, `136-157`).
   - Pins: `test_two_apps_on_the_memory_engine_and_one_prefix_share_one_queue` (the default prefix: `probe(2)` runs on B), and `test_two_apps_on_the_memory_engine_under_two_prefixes_share_nothing` (B's worker never sees A's `probe(2)`; both run on A's hub).
   - The Design's "Two apps on the memory engine share nothing" holds only with a prefix each.
3. **A bus topic `T` is the Redis channel `<prefix>:bus:T`. Yes.**
   - `Bus.publish` sends JSON on `_channel(prefix, topic)`, which is `f"{prefix}:bus:{topic}"` (`kubed/mcp/bus.py:99-109`, `kubed/mcp/store.py:277-279`).
   - A listen opens a pubsub of its own on the engine's `subscriber()` (`kubed/mcp/bus.py:122`): on Redis a second client with its own pool (`kubed/mcp/redis.py:155-158`).
   - Pin: `test_a_bus_topic_is_a_redis_channel_under_the_prefix`. A `redis.asyncio` subscriber on `<prefix>:bus:cancel:task:x` hears `{"reason": "pin"}`, and `publish` counts one listener.
4. **No kubed-mcp argument sets the redelivery timeout. FastMCP's env does.**
   - `TasksComponent` takes none (`kubed/mcp/tasks.py:357-367`), and `register` passes none to the extension (`399-410`).
   - So FastMCP's `DocketSettings` keeps its own, read from `FASTMCP_DOCKET_REDELIVERY_TIMEOUT` when the extension is built, at `build` (`fastmcp_tasks/settings.py:25-31`, `88-99`; `fastmcp_tasks/extension.py:106`, `128-133`). Its value is an ISO 8601 duration (`PT1S`): a bare `1` is a validation error. The worker gets it (`fastmcp_tasks/lifespan.py:88`).
   - Pins: `test_the_worker_redelivery_timeout_is_not_public` (no `redeliver*` parameter), and `test_fastmcp_s_env_sets_the_redelivery_timeout_a_dead_replica_needs` (Redis only: with `PT1S`, B's worker runs `probe(1)` again once A's lifespan is cancelled under it).
   - One cancel never kills a replica. Leaving the lifespan runs `before_drain` first (`kubed/mcp/tasks.py:149-154`), and Docket's worker waits for its running work (`docket/worker.py:874-889`). The pin cancels A's lifespan task until it ends.
   - Hotline's `before_drain` is `stop_hub`. On the first cancel it fails the running turn with "the server stopped; send again" (`Hub.stop`, STA-14). So an in-process replica can't die without `stop()` running.

**Decisions:**
- 1 holds: both replicas run in the test's process, each under its own lifespan. No subprocess.
- 3 holds: Task 6 subscribes to `f"{prefix}:bus:cancel:task:{task_id}"`, as planned.
- 2: Task 5 is Redis only, so it is unchanged. A test that serves two memory apps in one loop gives each its own `store.prefix`, or expects them to share.
- 4: `test_a_replica_dies_mid_turn` is out. kubed-mcp has no setting. FastMCP's env does set the timeout, but in one process the teardown always runs `stop()`, which is Task 5's `test_a_stopped_replica_fails_its_turn_and_the_other_reads_it`. STA-11 stays covered by `test_hub_turns.py`, and Task 7's wiki row links it.
  - Not taken: the dying replica as a subprocess, killed with `SIGKILL`, and B in process with `FASTMCP_DOCKET_REDELIVERY_TIMEOUT=PT1S`.

### Task 2: Delete `upstream/`, and guard the OpenAPI lint (HTTP-3)

**Files:**
- Delete: `kubed/hotline/upstream/__init__.py` (and the directory)
- Modify:
  - `pyproject.toml`: drop `"kubed.hotline.upstream"` from `packages`;
  - `tests/test_skeleton.py:238`: drop the `"upstream" not in path.parts` filter;
  - `tests/test_routes.py:167-169` and `tests/test_turns.py:69-70`: drop both "stand-in is gone" tests;
  - `AGENTS.md`: the Layout row and the "`upstream/` only shrinks" invariant.
- Test: `tests/test_packaging.py` (`test_the_stand_in_package_is_gone`, `test_ci_lints_the_openapi_document`)

- [ ] **Step 1: Write the failing tests** in `tests/test_packaging.py`:
  - `test_the_stand_in_package_is_gone`: `REPO / "kubed" / "hotline" / "upstream"` doesn't exist. It replaces the two removed tests.
  - `test_ci_lints_the_openapi_document`, reading `test.yml` with `yaml.safe_load`:
    - `jobs.openapi` has a step whose `run` contains `@redocly/cli@2 lint --config redocly.yaml generated/openapi.yaml`;
    - `"openapi" in jobs.results.needs`;
    - the push `paths` hold `redocly.yaml` and `generated/**`. Read the triggers as `spec.get("on", spec.get(True))`, as `test_dockerfile_copies_are_watched_by_image_workflow` does.
- [ ] **Step 2: Run them.** Run `pytest tests/test_packaging.py -v`. Expected: `test_the_stand_in_package_is_gone` fails, and `test_ci_lints_the_openapi_document` passes (`a4f0ccc` built the job). It is a guard: break the `run` line locally once to see it fail, then restore it.
- [ ] **Step 3: Delete and tidy.** Delete the package and its `packages` entry, and drop the filter and the two tests. In AGENTS.md, remove the Layout row. Replace the invariant with: "**`upstream/` is gone (#8).** A kubed-mcp feature Hotline needs before its release is asked for upstream, never stood in for here."
- [ ] **Step 4: Run them.** Run `pytest tests/test_packaging.py tests/test_skeleton.py tests/test_routes.py tests/test_turns.py -v`. Expected: PASS. `test_every_subpackage_is_declared` passes with the entry gone. `grep -rn upstream kubed/ pyproject.toml` prints nothing.
- [ ] **Step 5: Checks.** Run `ruff check .`, `pytest`, and both `--check`s. Also run `python -m build --wheel` and confirm the wheel lists no `kubed/hotline/upstream/`, as `package.yml` would build it.
- [ ] **Step 6: Commit.** `chore: delete the empty upstream package; guard CI's OpenAPI lint (HTTP-3)`

### Task 3: The harness, and MCP end to end

**Files:**
- Create: `tests/served.py`, `tests/test_e2e.py`
- Modify: `tests/mock_backends.py` (`OpenAIMock.gate`, `waiting`, the `gated` input)

**Interfaces:**
- Produces, used by Tasks 4 to 6:
  - `tests.served`: `BACKENDS`, `AGENTS`, `TOOL`, `ENDS`, `config(store, **hub) -> dict`, `Served` (`app`, `asgi`, `http`, `mcp(headers=None, **options) -> Client`), `serving(app, mock, *, streaming=False)`, `posts(mock) -> list[Seen]`, and the `fast_polls` fixture.
  - `OpenAIMock.gate: anyio.Event` and `OpenAIMock.waiting: int`.

- [ ] **Step 1: Write the failing tests** in `tests/test_e2e.py`. Each builds `app = create_app(config(engine))` and a fresh `OpenAIMock()`, and runs inside `async with serving(app, mock) as served`:
  - `test_mcp_path_b_end_to_end`: a legacy-mode client (`served.mcp(mode="legacy")`) calls `send_message({"to": "assistant", "message": "hi"})`.
    - `structured_content` has `state == "completed"` and `reply == "turn 1"`.
    - The `Turns.enqueue` spy saw `(task_id, 1)`.
    - `get_task(task_id)` gives the same state and reply, and reading `task://<task_id>` gives the same JSON as `get_task`.
    - The stored task's agent is `default/assistant`, and `len(posts(mock)) == 1`, with `body["input"] == "hi"` and `model == "gpt-5"`.
  - `test_mcp_path_a_end_to_end`: a tasks client's `call_tool_task(..., "send_message", {"to": "assistant", "message": "hi"})`. Its `result()` is completed with `turn 1`, the enqueue spy saw nothing, and there is one POST.
  - `test_path_a_cancel_tells_the_backend` (uses `fast_polls`): `OpenAIMock(stuck=True)`, then `call_tool_task` to `worker`.
    - Wait until a poll is seen (`until(lambda: any(r.method == "GET" for r in mock.requests))`), then `task.cancel()`.
    - The stored task becomes `cancelled` with `status_message == "cancelled by the caller"`.
    - `mock.cancelled == ["resp_1"]`, and `len(posts(mock)) == 1`.
  - `test_path_a_cancel_closes_a_plain_turn` (Review Focus 5): `call_tool_task` to `assistant` with `"hang"`, then `await mock.arrived.wait()` and `task.cancel()`. The task becomes `cancelled`, `mock.closed` is true, and `mock.cancelled == []`.
  - `test_the_agents_mode_reaches_the_backend`: headers `{"Hotline-Tools": "agents", "Hotline-Agents": "assistant"}` in legacy mode.
    - `list_tools()` names `["assistant", "get_task"]`.
    - `call_tool("assistant", {"message": "hi"})` replies `turn 1`.
    - The stored task's agent is `default/assistant`, with one POST.
  - `test_an_approval_round_trip_over_mcp`:
    - `send_message` `deploy` to `deployer` gives `state == "input_required"` and one pending input whose `input_id` starts `mcpr_`;
    - `send_message({"to": "deployer", "task_id": …, "input_id": …, "decision": "approve"})` gives `completed` with reply `deployed`;
    - `len(posts(mock)) == 2`, and the second's `input` holds one `{"type": "mcp_approval_response", "approve": True, …}`.
- [ ] **Step 2: Run them.** Run `pytest tests/test_e2e.py -v`. Expected: FAIL (`tests.served` doesn't exist).
- [ ] **Step 3: Implement** `tests/served.py` per Design ("The shared harness"), and `OpenAIMock`'s gate. Import the mock as `from tests.mock_backends import OpenAIMock, Seen, client_for`.
- [ ] **Step 4: Run them.** Run `pytest tests/test_e2e.py -v`, then the same with the Redis env set if one is at hand. Expected: PASS. These run already-built behaviour, so a failure is a finding: fix Hotline, not the test, and say so in the commit.
- [ ] **Step 5: Checks.** Run `ruff check .`, `pytest`, and both `--check`s.
- [ ] **Step 6: Commit.** `test: MCP end to end on the real composition, against the mock Responses endpoint`

### Task 4: A2A end to end

**Files:**
- Modify: `tests/test_e2e.py`

**Interfaces:**
- Consumes: Task 3's harness, and `tests/test_a2a_conformance.py`'s call shape (`A2ACardResolver`, `ClientConfig(httpx_client=served.http, streaming=…)`, `ClientFactory(...).create(card)`).

- [ ] **Step 1: Write the tests:**
  - `test_a2a_json_rpc_end_to_end`, with the a2a-sdk client over `served.http`, non-streaming:
    - the card at `http://test/agents/default/assistant` has its JSON-RPC interface at `http://test/agents/default/assistant/a2a`;
    - `send_message` `hi` gives one `task` event, `TASK_STATE_COMPLETED`, whose `status.message` text is `["turn 1"]`;
    - `get_task(GetTaskRequest(id=…))` is the same task;
    - `list_tasks(ListTasksRequest())` lists exactly that task id;
    - one POST.
  - `test_a2a_cancel_end_to_end` (uses `fast_polls`): `OpenAIMock(stuck=True)`, and the client of the `worker` card with `ClientConfig(polling=True)`, which sends `returnImmediately`. Wait until a poll is seen. Then `cancel_task` gives `TASK_STATE_CANCELED`, `mock.cancelled == ["resp_1"]`, and there is one POST.
  - `test_a2a_sse_end_to_end`: `serving(app, mock, streaming=True)`, and the a2a-sdk client with `streaming=True` to `streamer`:
    - the first event is a `task`;
    - every later one is a `status_update` or `artifact_update` for that task id;
    - the states seen are never earlier than the one before (`submitted` ≤ `working` ≤ `completed`);
    - the last event is `TASK_STATE_COMPLETED`, with the agent's message text `["Hello"]`;
    - one POST, with `stream: true` in its body.
  - `test_a2a_blocking_send_returns_at_max_wait`: `config(engine, max_wait=0.5)` and a `gated` send. The task comes back `TASK_STATE_WORKING`. Then `mock.gate.set()`, and `GetTask` reaches `TASK_STATE_COMPLETED` within `ENDS`.
- [ ] **Step 2: Run them.** Run `pytest tests/test_e2e.py -v`. Expected: PASS. A failure is a finding, as in Task 3.
- [ ] **Step 3: Checks.** Run `ruff check .`, `pytest`, and both `--check`s.
- [ ] **Step 4: Commit.** `test: A2A end to end, JSON-RPC and SSE, through the A2A SDK`

### Task 5: Two replicas on one Redis (STA use case 1, STA-13, STA-14)

**Files:**
- Create: `tests/test_replicas.py`

**Interfaces:**
- Consumes: Task 1's findings (in-process or subprocess), and Task 3's harness and gate.
- Produces: the `shared` fixture, `replicas(shared, mock) -> AsyncIterator[tuple[Replica, Replica]]` (an `@asynccontextmanager`), where `Replica` is `Served` plus `stop: Callable[[], Awaitable[None]]` (closing its own `AsyncExitStack`) and `hub: Hub`, and the `ran_on: list[Hub]` spy fixture. Task 6 uses `shared`.

- [ ] **Step 1: Write the tests.** Every request carries `Hotline-Agent: alice`.
  - `test_a_task_started_on_a_is_read_on_b`:
    - MCP path B `send_message` on A completes, then `get_task` on B gives the same task;
    - A2A `SendMessage` with `returnImmediately` on A gives a task id, and `GetTask` on B reaches `TASK_STATE_COMPLETED`;
    - `ListTasks` on B lists both ids.
  - `test_b_wakes_when_a_finishes`:
    - a `gated` path B send on A with `wait_seconds=0` gives a task id;
    - B's `get_task(task_id, wait_seconds=ENDS)` is started, and so is a2a-sdk `subscribe` on B;
    - once both are waiting, `mock.gate.set()`;
    - B's `get_task` returns `completed` in under `ENDS / 2` seconds. This is the one timing assertion: without the bus it would return at `ENDS`, from its own re-read;
    - B's subscription ends `TASK_STATE_COMPLETED`.
  - `test_a_path_b_turn_is_cancelled_from_the_other_replica` (uses `fast_polls`): `OpenAIMock(stuck=True)`, then A2A `SendMessage` with `returnImmediately` to `worker` on A.
    - Wait until `ran_on` has one hub and a poll is seen.
    - `CancelTask` on the replica whose hub isn't `ran_on[0]` gives `TASK_STATE_CANCELED`.
    - The stored task is `cancelled`, and `mock.cancelled == ["resp_1"]`.
  - `test_a_path_a_turn_is_cancelled_from_the_other_replica` (uses `fast_polls`): `call_tool_task` to `worker` on A.
    - Wait for `ran_on` and a poll.
    - `CancelTask` over A2A on the other replica gives `TASK_STATE_CANCELED`, its runner hears `cancel:task:<id>`, and `mock.cancelled == ["resp_1"]`.
    - `task.result()` on A's client ends, or the task reads `cancelled`, within `ENDS`.
  - `test_each_turn_reaches_the_agent_once`: 10 path B sends to `assistant`, 5 on each replica, gathered.
    - All complete.
    - `len(posts(mock)) == 10`, and the 10 POSTs' inputs are the 10 distinct messages sent.
    - Both hubs ran turns, or the test records that one worker took all 10, which is not a failure.
  - `test_a_stopped_replica_fails_its_turn_and_the_other_reads_it` (Review Focus 1):
    - a `gated` path B send; wait for `ran_on` and `mock.waiting == 1`;
    - `stop()` the replica that runs it;
    - the other's `get_task` reads `failed` with `status_message == "the server stopped; send again"`;
    - then `mock.gate.set()`, and `len(posts(mock)) == 1`.
  - `test_an_approval_asked_on_a_is_answered_on_b` (Review Focus 2): `deploy` to `deployer` on A is `input_required`. The decision `approve` sent on B completes with `deployed`, and there are two POSTs.
  - `test_a_conversation_continues_across_replicas` (Review Focus 3): `hi` to `assistant` on A gives `context_id`. `again` on B with that `context_id` replies `turn 2`, and the second POST's `previous_response_id` is the first response's id.
  - `test_a_replica_dies_mid_turn`: **only if Task 1 found a public redelivery setting.**
    - A's worker claims and marks sent; A is torn down without `stop()` running;
    - B's worker gets the redelivery;
    - the task ends `failed` with `interrupted by a restart; send again`, and there is one POST.
    - Otherwise no test. The finding is recorded in Task 1's section, and the module docstring says where STA-11 is covered.
- [ ] **Step 2: Run them** against a local Redis: `HOTLINE_TEST_REDIS_HOST=127.0.0.1 pytest tests/test_replicas.py -v`. Expected: PASS. Without Redis, every test skips. A failure is a finding: fix Hotline, then say so in the commit and the PR.
- [ ] **Step 3: Checks.** Run `ruff check .`, `pytest` (Redis legs too, if available), and both `--check`s.
- [ ] **Step 4: Commit.** `test: two replicas on one Redis read, wake and cancel each other's tasks`

### Task 6: Measure Redis subscribers per path A turn

**Files:**
- Modify: `tests/test_replicas.py`

**Interfaces:**
- Consumes: Task 5's `shared`, Task 3's `serving` and gate, and Task 1's channel name.

- [ ] **Step 1: Write `test_one_subscriber_per_running_path_a_turn(shared, record_testsuite_property)`** per Design ("Redis subscribers"):
  - the client is `redis.asyncio.Redis(host=…, port=…)`, closed in a `finally`;
  - the channels are `f"{prefix}:bus:cancel:task:{task_id}"`, read from the stored tasks;
  - wait for `NUMSUB` to read 0 with `until(..., timeout=ENDS)`, because an unsubscribe lands after the result.
- [ ] **Step 2: Run it** against a local Redis. Expected: PASS. Write down `redis_clients_per_turn` for Task 7 and the PR.
- [ ] **Step 3: Checks.** Run `ruff check .` and `pytest`.
- [ ] **Step 4: Commit.** `test: one Redis subscriber per running MCP-task turn, all released`

### Task 7: Docs, invariants and spec rows

**Files:**
- Modify: `README.md`, `CONTRIBUTING.md`, `AGENTS.md`, and `tests/test_skeleton.py` (`test_health_reports_the_store_engine`)
- On the wiki's `issue-8` branch, committed by the job, with the pointer moved:
  - `wiki/Architecture.md`;
  - `wiki/superpowers/specs/http.md`, `package.md` and `state.md`.

- [ ] **Step 1: The health test** (Review Focus 4). `test_health_reports_the_store_engine`: on `create_app({...})` with no `store` section, `/health`'s `components["store"] == {"engine": "memory", "prefix": "hotline"}`. It passes on today's code. If it doesn't, the HTTP-1 row is wrong: record what kubed-mcp reports, and make the row and the README say that.
- [ ] **Step 2: README** per Design ("Docs"), with Task 6's number. Every host is `example.com` or `127.0.0.1`.
- [ ] **Step 3: CONTRIBUTING.md.** "Where things live" says the layout is AGENTS.md's table, and keeps only the `wiki/notes/` row. The "Getting set up" install line is `pip install -e ".[test]"`, unchanged.
- [ ] **Step 4: AGENTS.md**, under Learned invariants:
  - "**An end-to-end test fakes nothing inside Hotline.** `tests/served.py`'s `serving` overrides only `httpx2.AsyncClient` (with `client_for(mock.app)`) and runs the app's lifespan, so the real backend runs under the real Docket. Use it with `async with` in the test, never in a fixture: `StreamingASGITransport` opens its task group in the task that enters it."
  - "**Replica tests run on Redis only** (`tests/test_replicas.py`): replicas are a Redis deployment, and two memory apps in one loop share everything under one `store.prefix` (Docket keeps one burner-redis per `memory://` URL and loop), which no deployment can do. Every request in one names the same `Hotline-Agent`, because MCP's anonymous caller isn't A2A's."
- [ ] **Step 5: Wiki** per Design ("Spec rows"), and `Architecture.md`'s status line.
- [ ] **Step 6: Checks.** Run `ruff check .`, `pytest`, `python scripts/generate_wiki.py --check` (the generated `Tools.md` is untouched), and `python -m kubed.mcp.generate kubed.hotline.main:create_app --check`. All pass, and `git status generated/` is clean.
- [ ] **Step 7: Commit.** `docs: README and CONTRIBUTING for Epic 1; invariants and spec rows for the end-to-end tests`
