# Test diet: a suite that proves the contracts in minutes, not six — design

> **History.** Proposed; not built. Drafted on 2026-12-15 on the branch `test-diet`, cut from
> `main` 0fa14bb (Hotline 0.7.1). Every figure below is from that commit and from CI run
> 49420261116 (the 0.7.1 publish), its `test-results-3.14` JUnit XML. No plan yet: the
> builder writes it from this design.

## Why

One CI leg spends about 6 minutes in `pytest`, and the publish runs four of them. Hotline's
own code is 16,010 lines of Python; its tests are 41,506, so 72% of the Python lines in the
repository are tests (1,768 test functions, 4,208 cases). The suite grew one task at a time, by
agents that add a test with every change, and nothing has ever asked a test to earn its place
or its seconds. A slow suite is run less, read less, and trusted less.

## What the time is spent on

| Measure (3.14 leg) | Value |
|---|---|
| Test step wall time | about 380 s |
| Sum of all case times | 338 s: one process, nothing runs in parallel |
| Cases on the `engine` fixture | 2,714 (1,357 × memory and Redis), 259 s, 77% of the time |
| Cases on neither engine | 1,494, 79 s |
| Cases of 1 s or more | 146 s, mostly real `sleep(1.2)`, `sleep(2.3)`, `sleep(3)` waiting out TTLs, twice each |
| One test | `test_agent_tools::test_a_send_to_a_member_outside_the_selection_is_a_ghost`: 30.5 s, 9% of the run |
| Largest files (lines) | `test_mail` 2,177, `test_members` 1,599, `test_hub_cancel` 1,566, `test_upstream_pins` 1,548 |

The legs run in parallel, so the wall time to fix is one leg's, not four.

## Goals

- **G1, fast.** The Test step of one leg takes 90 s or less on `main` (median of five runs),
  from about 380 s.
- **G2, lean.** A first prune removes at least a quarter of the test declarations, with line and
  branch coverage per production file held within 2 points of the baseline. In the long run tests
  plus test support stay at or under half of the repository's Python lines.
- **G3, stays lean.** The agent flow stops producing the tests the prune removes (see *Keeping it
  pruned*).

## Non-goals and anti-goals

- **Not** a rewrite of production code for testability. Injecting a clock where expiry is
  computed is in scope, and nothing beyond that.
- **Not** dropping Redis from CI, the 3.11 floor, or the replica tests (`test_replicas.py` stays
  Redis-only, as AGENTS.md says).
- **Anti-goal:** a green, fast suite that stopped proving a contract. A test that meets the
  retention bar (below) stays however slow it is, and its slowness gets fixed instead.
- **Anti-goal:** coverage theatre. A deletion that is "free" on line coverage while it removes the
  only assertion on those lines is the failure this design exists to prevent.

## Decisions

Calls marked *(mine)* were made without a conversation; the one that changes an AGENTS.md rule is
marked *(Dr K's)*, and he agreed to it on 2026-12-15.

1. **Speed first, then prune** *(mine)*. Steps 1–4 below delete nothing, so a regression in them is
   a speed change and nothing else. The prune then works on a suite fast enough to re-run after
   every batch.
2. **Parallel by default** *(mine)*. `pytest-xdist` with `-n auto` in CI and locally. Each
   `engine` test already has its own uuid store prefix and sweeps it, and Docket keeps one
   burner-redis per loop, so tests should not share state. The builder proves it: a full run in
   parallel, three times on 3.11 and on 3.14, with no new failure, before anything else
   changes. A test that cannot run beside others is marked and run in its own xdist group, with
   the reason; `test_replicas.py` starts in one group. Workers share CI's one Redis service,
   kept apart by their prefixes as tests are today. CI's runners are GitHub's standard ones (the
   repository is public: 4 vCPUs), so parallelism alone buys about 3×: G1 needs steps 2–4
   together, not any one of them.
3. **The engine matrix stops at the store** *(Dr K's, agreed 2026-12-15: it narrows the AGENTS.md rule "A
   record test takes the `engine` fixture")*. A test runs on both engines when what it proves
   could differ between them: records, indexes, compare-and-set and races, expiry, ordering,
   hang-up and cancellation, and replicas (Redis only). Hang-up and cancellation stay on Redis on
   every leg, 3.11 included: redis-py's pool checkout drains RESP3 pushes through
   `asyncio.wait_for`, which on 3.11 drops a bare `task.cancel()` that lands as the read
   completes. It shows only on Redis and only on 3.11 (the Hotline Orchestrator's finding on #121),
   so at least `test_notices`' hang-up and `test_hub_cancel` keep both engines. Everything above the records layer (the hub, tools, mail flow, A2A, CLI) runs on
   memory only, because the layer below is already proven on both. The shape *(mine)*: `engine`
   (and every fixture built on it, such as `state`) gives memory by default, and a test that must
   run on both opts in by one fixture or marker. That is a fixture change plus a short opt-in
   list, not an edit to every test. The builder classifies each test that takes `engine` and
   lists the opt-ins in the plan. Expected: about 1,000 Redis cases fewer and about 100 s off the
   serial time. The AGENTS.md line changes in the same pull request.
4. **Time is a fake where Hotline owns it** *(mine)*. Hotline's own reads of the time (today
   `datetime.now(UTC)` in `hub`, `mail`, `wakes` and `ids`, and `monotonic()` in `hub` and
   `records`) go through one clock seam, and a test moves it instead of sleeping. Expiry kept by
   the store itself (Redis, or burner-redis behind the memory engine; both outside this
   repository) is real time: it is proven once per kind (a record, its index entry, a mail box)
   at the shortest TTL the store accepts, on both engines, and those few tests run in parallel
   with the rest. If burner-redis offers a time control, the builder may use it; this design
   asks for no change upstream in kubed-mcp or burner-redis. Docket's timers are out of scope.
   A test that sleeps longer than 0.2 s names, in a comment, the real-time contract it proves.
5. **The 30 s test** *(mine)*. Find what it waits for (likely a send that waits out a default
   answer timeout), make it finish in under a second, and say in the plan what the cause was. If
   the wait is the behaviour under test, the timeout is shortened in that test's config.
6. **Coverage is measured, not gated** *(mine)*. `pytest-cov` joins the `test` extra. CI uploads
   line and branch coverage per file and fails on nothing. Coverage runs in its own job (one
   leg, 3.14, under xdist), so its overhead never counts against G1. The baseline is measured on
   `main` before step 6, by that job.
7. **The prune follows `test-audit`** *(mine)*: kb's `skill://testing/test-suite/test-audit/SKILL.md`
   in Campaign mode (with its `references/campaign.md` and `references/coverage.md`), read whole
   by whoever runs it. kb serves it in the `testing` library, which the agent flow can read. Its retention bar and per-candidate evidence
   apply as written: each deletion names what it could detect, the keeper test that still proves
   it, and the coverage delta. Deletions land in batches by owner (one production module at a
   time), each with its owner's and siblings' tests green and coverage re-measured per file. The
   ledger goes beside this design, as `2026-12-15-test-diet-ledger.md`.
8. **Where to look first** *(mine, a starting list, not a verdict)*. Hub and mail tests that replay
   a contract `test_records`/`test_members_records` already prove. End-to-end files that walk the
   same path (`test_join_e2e`, `test_member_e2e`, `test_mcp_tasks_e2e`, `test_wakes_e2e`).
   Parametrized tables that one property states better (`skill://testing/property-testing/property-based-testing/SKILL.md`),
   such as the A2A mapping round trips. `test_upstream_pins` stays a pin file (one upstream fact
   per test, as its docstring says), but its facts are checked against what the code still
   relies on: a pin for a call path that is gone goes with the path.

## Order of work

Each step is one issue for the agent flow, done in this order, with its own before and after
numbers in the PR body.

1. **Baseline.** Coverage per file, `--durations=50`, and the case count per engine, on `main`.
2. **Parallel** (decision 2).
3. **The clock and the 30 s test** (decisions 4 and 5).
4. **The engine split** (decision 3).
5. **Re-measure.** G1 is checked here. If the leg is still over 90 s, the plan names the next
   cost from `--durations` before the prune starts.
6. **Prune** (decisions 7 and 8), in owner batches, until G2's quarter is met or the ledger shows
   why each remaining candidate guards a named contract.
7. **Gates** (below).

## Keeping it pruned

- AGENTS.md gains a short **Tests** section, its lines drawn from the patterns the prune actually
  found (not from this list): tests at the plan's seams, expected values from an independent
  source, no real sleep without a named contract, the engine rule from decision 3. One line is
  settled already: a test that hangs up cancels through an anyio cancel scope, never a bare
  `task.cancel()` under `pytest.raises` (fixed that way in 921b466: 9 of 30 runs failed before,
  none after).
- An advisory budget of 400 net new test lines per pull request: over it, the PR body says why
  or deletes elsewhere. A CI warning, never a failure, so agents don't cram assertions to fit.
  Counted as the diff against the base over `tests/`, added minus removed lines; shown as a
  workflow warning annotation on the test job.
- The agent flow itself reads kb's `testing` library: the plan agent agrees seams per task, the
  code agent writes tests only at them, and the review agent checks new tests against
  `test-audit`'s junk patterns. That change lives in kubed-io/talent-show (`kubed-runner` agents
  and `ultrapowers` turns), not here.

## Acceptance

- The Test step (pytest alone, not install or the Redis service) of every leg, 3.11 to 3.14, is
  90 s or less on `main`, the median of five runs, with the run ids in the ledger.
- Per-file line and branch coverage is within 2 points of the baseline for every production file a
  deleted test touched.
- No test that meets the retention bar is gone without a ledger row naming its keeper.
- The PR that closes the prune reports test lines, test support lines and production lines from
  `git ls-files`, before and after.

## Left to the builder

The plan and its tasks; how the clock is injected; which `engine` tests stay on both engines (the
plan lists them); the xdist grouping for any test that can't run in parallel; which deletions, by
the evidence `test-audit` asks for.
