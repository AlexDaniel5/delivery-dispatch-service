# Audit tools

Investigation and verification tooling for the dispatch service: concurrency
race harness, fault injection, mutation testing, dispatch-strategy simulator
and database benchmarks. These are the tools the findings in
`PROJECT_IMPROVEMENT_ROADMAP.md` were measured with. They're kept so the
measurements can be repeated, and CI runs them to catch regressions.

None of this is imported by the application, and the normal test suite
(`pytest`, `testpaths = ["tests"]`) does not collect it.

| tool | what it answers | needs | CI |
|---|---|---|---|
| `races` | Do the consistency guarantees hold under real concurrent writers (threads, or several uvicorn workers)? | PostgreSQL | every push (short); nightly (full, HTTP) |
| `faults` | What happens when the database hangs, a connection drops, a post-commit step fails, a WebSocket client is slow, or several replicas start at once? | PostgreSQL | nightly |
| `mutation` | Would the test suite notice if a specific safety mechanism broke? | – (PG optional) | nightly |
| `sim` | Which dispatch strategy gives the best delivery experience, and how does it degrade under load? Does the simulator agree with the real service? | – (PG optional) | every push (regression tests, quick run); nightly (full) |
| `bench` | How fast is each operation at fleet scale, and is every query using an index? | PostgreSQL | every push (small, budgets enforced); nightly (100k couriers) |
| `sim3` | Phase 2: do multi-order routes, two-stage commitment, deadlines, shift ends and fairness weights beat the production policy, and by how much (paired confidence intervals)? See `sim3/README.md`, `sim3/results_v3.md`. | – | every push (`pytest tools/audit/sim3`) |
| `events` | Phase 2: are events missed or out of order on resume; what can a scoped key read or do; what can one key do to others (floods, replay, WebSockets)? See `events/FINDINGS.md`. | PostgreSQL | on demand |
| `scale` | Phase 2: where is the throughput ceiling (dispatch lock, CPU, pool), how do queries behave at 3M orders, how many WebSocket messages can a worker deliver? Phase 3 (Finding 6): what the dispatch lock protects, region locks against a per-region loop, and the event-ordering lock as the next ceiling. See `scale/FINDINGS.md`. | PostgreSQL | on demand |
| `research/` | Literature review behind the dispatch prototypes (`DISPATCH_RESEARCH.md`) | – | – |
| `archive/` | Original scratch scripts from the investigation (reference only, not run) | – | – |

## Setup

```bash
pip install -e ".[dev,postgres,audit]"

# A throwaway PostgreSQL (the one used for all published numbers: postgres:16).
docker run -d --name dds-audit-pg -p 127.0.0.1:55432:5432 \
  -e POSTGRES_USER=dispatch -e POSTGRES_PASSWORD=dispatch -e POSTGRES_DB=audit_scratch \
  postgres:16

export AUDIT_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_scratch
```

### Safety

The tools **truncate tables and recreate the schema** in the target database,
so `tools/audit/_db.py` refuses to run unless all of these hold:

* the URL comes from `AUDIT_DATABASE_URL`, never from `DISPATCH_DATABASE_URL`,
  so an application environment can't be picked up by accident;
* it is PostgreSQL;
* the database name starts with `audit` or ends with `_test`.

The tools start their own uvicorn processes on free local ports and stop them
on exit. They don't touch the working tree: the mutation tool works on a
temporary copy of the repository.

## Running

All tools exit non-zero when they find a problem, so they can gate CI.

```bash
# Concurrency: every scenario N times; invariants checked after each round.
python -m tools.audit.races --iterations 200
python -m tools.audit.races --http --workers 4 --iterations 100   # real uvicorn workers
python -m tools.audit.races --only d1_orders_one_courier --json out.json

# Fault injection (each experiment reports what it measured).
python -m tools.audit.faults
python -m tools.audit.faults --only blackhole_database connection_reset

# Mutation testing (~3 min on SQLite, longer with PostgreSQL).
python -m tools.audit.mutation
TEST_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/dispatch_test \
  python -m tools.audit.mutation --postgres

# Simulator (no database needed). Full run takes ~4 min.
python -m tools.audit.sim --out results.md --json results.json
python -m tools.audit.sim --quick --scenarios A
python -m tools.audit.sim.crosscheck              # simulator vs real service, SQLite
python -m tools.audit.sim.crosscheck --postgres   # ... against PostgreSQL
pytest tools/audit/sim                            # simulator regression tests

# Benchmarks (seeding 100k couriers / 300k orders takes ~12 s).
python -m tools.audit.bench --explain
python -m tools.audit.bench --couriers 300000 --orders 1000000
python -m tools.audit.bench --couriers 20000 --orders 50000 --strict   # CI size
```

## The tools

### `races/`: concurrency harness

Each scenario sets up a state, then releases N threads (or HTTP clients) at a
barrier to perform conflicting operations: many orders competing for one
courier, dispatch racing cancellation, delivery racing cancellation, couriers
registering while a queue drains, a courier going offline mid-assignment,
duplicate idempotency keys. After every round, `app.invariants.check_invariants`
checks the database. A round where an invariant fails is a **violation**.
Errors other than the documented ones (409 conflicts) are **unexpected**.

`--http` runs the same races through real uvicorn worker processes. That
covers the advisory lock across processes and the HTTP error mapping.

To check that the harness is sensitive, remove the dispatch lock, the CAS guard
and the unique index together: D1 then fails in 40 of 40 rounds. With any one
defence left it passes, because each is sufficient on its own; see the
roadmap, §Concurrency.

### `faults/`: fault injection

| experiment | injects | checks |
|---|---|---|
| `blackhole_database` | a TCP proxy that stops forwarding | `/health` stays fast; `/ready` and writes return 503 within the timeouts, without hanging workers |
| `post_commit_failure` | an exception in the post-commit dispatch | the order is committed and the sweep assigns it later |
| `connection_reset` | the NOTIFY listener's connection is killed | the listener reconnects and backfills the events it missed |
| `cross_process_events` | two app processes | events written by one reach WebSocket clients of the other, in order |
| `ws_shutdown` | SIGTERM with open WebSockets | the server exits promptly; clients get close code 1001 |
| `slow_consumer` | a WebSocket client that never reads | memory stays bounded (the queue is capped by `DISPATCH_WS_MAX_BUFFERED_EVENTS`; 1013 is informational) |
| `concurrent_init` | several processes running `init_db` at once | no `pg_type` UniqueViolation (the schema advisory lock) |

### `mutation/`: mutation testing

This is a catalogue of hand-written mutants (`M01`, …). Each one disables a
specific guard, lock or validation. The tool applies each mutant to a temporary
copy of the repository and runs the test suite. A mutant **survives** if the
suite still passes, which means the tests would not notice that breakage.
Mutants marked *layered* disable one of several independent defences, so they
are expected to survive (see the docstring). When a pattern no longer matches
the code, the tool fails, so the catalogue has to be updated together with the
code.

### `sim/`: dispatch strategy simulator

* `baseline_v1/` is the **frozen original simulator** and its results. Don't
  edit it: it is the baseline. Lint is disabled for it so formatters don't
  rewrite it.
* `simulator.py` (v2) reuses v1's workload generator and travel model, so every
  strategy sees exactly the same orders. The `app` strategies call the
  service's real `app.dispatch_policy.plan()`.
* `crosscheck.py` drives the **real** `DispatchService` with the simulator's
  events and a fake clock, and compares every assignment. If they agree, the
  simulator's numbers describe the service.
* `test_sim.py` pins two properties: v2's `legacy` strategy reproduces v1's
  decisions in 27 of 27 cases, and the crosscheck passes.
* `results_v2.md` holds the published results; `README.md` explains how to read
  them.

### `bench/`: database benchmarks

`bench` seeds a city-sized dataset, times each service operation, and, with
`--explain`, runs `EXPLAIN (ANALYZE, BUFFERS)` on every SQL statement those
operations issued. It captures the statements from the engine, so the list
always matches the code, and flags sequential scans. With `--strict`, it fails
when an operation's median exceeds its budget. The budgets are about 2× the
100k-courier measurement. They sit below the numbers from before the
local-dispatch-pass optimisation, and they are checked to fail when that
optimisation is removed.

The policy comes from the environment. To bench the `planned` policy, set
`DISPATCH_DISPATCH_POLICY=planned`.

| 100k couriers, 300k orders; median, December 2026 | `cost` | `planned` |
| --- | --- | --- |
| create (assigned) | 15.4 ms | 20.5 ms |
| sweep, consistent state | 99 ms | 190 ms |

`planned` searches nearby idle *and* busy couriers. Before
`ix_couriers_busy_lat_lon` existed, its sweep took 586 ms, over budget.

### `archive/v2_investigation/`

The original one-off scripts from the investigation, kept verbatim as a record
of how the findings were produced. They target the original code (commit
`a554fef`) and its database layout, and **are not maintained or run**. The
maintained tools above replace them.
