# Project Improvement Roadmap — delivery-dispatch-service

*Engineering assessment, 2026-12-20, revised 2026-12-21 after a second, parallel investigation pass. Baseline: commit `a554fef` on `master`. v3 (2026-12-21): implementation status added in §I.*

> **Revision note (v2).** The first pass was one investigator, with every reproduction on SQLite. In the second pass, six independent investigators covered architecture, database, dispatch algorithms, security/reliability, testing/CI/infra and product. They re-ran the key races against **real Postgres 16** with genuine thread and process concurrency, ran a mutation analysis of the test suite, benchmarked the hot queries at 1M orders, and built a dispatch simulator validated against the real code. The lead auditor re-ran the most consequential results independently: the simulator cross-check, the throughput result, the fleet-deadlock race, the missing `LIMIT`, and the nearest-courier test flaw. The second pass **confirmed** the first pass's core findings, **corrected** several of them (marked *Corrected in v2*), and added ~35 new findings (D17–D51, §2.1) and new roadmap items (P1-8, P1-9, P1-10, P2-12, P2-13, P3-9, P3-10).

> **Implementation note (v3, 2026-12-21).** The highest-priority items have been implemented on branch `audit-v2-implementation` (uncommitted at the time of writing). Everything below this note is the assessment of the **original** code (`a554fef`) and is kept unchanged as the record of what was found. Current status, measurements and remaining risks are in **§I** directly below. Defect and item numbers (D*n*, P*n*-*n*) refer to the assessment.

---

## I. Implementation status (v3)

### I.1 What was done, by priority area

| area | done | verified by | residual gaps |
|---|---|---|---|
| **Concurrency correctness** (P1-1, P1-2; D1–D5, D17, D18, D21, D40) | One transaction per command. Dispatch passes serialised by `pg_advisory_xact_lock`. Compare-and-set claims inside savepoints. Partial unique index (one active order per courier). `SELECT … FOR UPDATE` on lifecycle and courier commands. Re-plan after lost claims. Retry on 40P01/40001. Client may only request `picked_up`/`delivered`/`cancelled`. | `tests/test_concurrency.py` (PG-only, real threads). `tools/audit/races`: 7 in-process scenarios × 200 rounds and 3 HTTP scenarios × 100 rounds across 4 uvicorn workers; **0 violations**. Sensitivity: with lock, CAS and unique index all removed, D1 fails 40/40. | One global dispatch lock serialises all dispatch passes (see I.4). |
| **Recovery of stuck couriers/orders** (P1-10, P2-3 partial; D16, D19, D20) | Courier going offline before pickup re-queues the order. Background `sweep()` under the dispatch lock: releases stranded couriers, re-queues orphaned `assigned` orders, re-dispatches stale `pending` orders, reports `picked_up` orphans (no automatic action: the goods are with someone). Post-commit dispatch is best-effort and never turns a committed success into a 500. `app.invariants` checker and CLI. | `tests/test_sweep.py` with deliberately corrupted states. Fault `post_commit_failure`: the sweep assigns the order later. | No courier heartbeat timeout (only `DISPATCH_COURIER_LOCATION_MAX_AGE_SECONDS` excluding stale couriers from dispatch). `picked_up` orphans need an ops workflow (P3-6). |
| **Dispatch quality, the "nearest-order" question** (P1-4, P3-1; D7, D8, D22, D44) | `app/dispatch_policy.py`: `cost` (default; greedy on travel − 0.25·age), `matching` (Hungarian, max cardinality then min cost), `greedy_fifo`. No head-of-line blocking. Deterministic tie-breaks. | Simulator v2 on the frozen v1 workloads. `crosscheck.py`: simulator decisions **identical** to the real service on SQLite and PostgreSQL. Policy tests against brute force. See I.2. | Multi-order batching (P3-2) and `ready_at` (JIT) not implemented; measured gains for JIT were small. |
| **Query optimisation and connections** (P1-9, P2-2 partial; D23, D24, D26, D36) | Bounded batches. Partial indexes for waiting orders (by age and by pickup location) and available couriers. Candidate search: expanding bounding box with SQL ranking, 25 nearest per order. **Local dispatch passes** (a new order dispatches itself; a freed or moved courier dispatches only waiting orders within radius; the sweep runs full passes). Pool sized with the threadpool. Courier moved to the drop-off on delivery. `orders_by_status` computed at scrape time instead of on every write. | `tools/audit/bench` at 100k couriers / 300k orders (I.3). Ring search checked against brute force; mutants M35–M37. | No PostGIS/H3; the bounding box is adequate at the measured scale. |
| **Auth and location privacy** (P1-6 partial, P2-12 partial; D9, D15, D31–D34, D45, D49) | All data endpoints and the WebSocket require a key when keys are configured. 401 vs 403. Constant-time comparison. Production mode refuses to start without keys. Misconfiguration (`" "`, `","`) is an error, not "auth off". WebSocket Origin allowlist. Docs off in production. Location rejected while offline. Idempotency key reused with a different body returns 422. Input hardening (offset cap, NaN, key length, request-ID length). | `tests/test_auth.py`, `tests/test_hardening.py`, `tests/test_idempotency.py`; mutants. | **Single-tier keys**: any key reads every courier's location. Per-client scopes (courier sees only itself) and per-client idempotency namespaces are not implemented. No location-history retention policy is needed yet (only the current position is stored), but one is required if history is added. |
| **Reliable WebSocket delivery** (P1-5; D10, D30, D42) | Durable `order_events` table written in the same transaction as each change. Published only after commit (never for rolled-back work). PostgreSQL `LISTEN/NOTIFY` across workers. Listener reconnects and backfills. `?since=` replay with dedupe. Bounded per-client buffer (1013 on overflow). 1001 on shutdown. `GET /orders/{id}/events`. | `tests/test_events.py`, `tests/test_websocket.py`. Faults `cross_process_events` (10/10 in order), `connection_reset` (missed events backfilled), `slow_consumer` (RSS growth ≤ 6 MB over two runs), `ws_shutdown` (exit in 0.16–0.21 s). | Event ids are allocated at insert, not at commit (I.4). No external outbox or webhooks (P3-4). |
| **Health, timeouts, shutdown** (P1-8; D25, D27–D30, D41, D43) | `/health` is async and DB-free. `/ready` pings with a 3 s timeout. Connect, pool, statement and idle-in-transaction timeouts. DB errors return 503 with `Retry-After`. `init_db` under a schema advisory lock. uvicorn logs in JSON. Session `TimeZone=UTC`. Docker: non-root, writable `/data`, `HEALTHCHECK`, exec-form CMD, separate `migrate` service, DB port not published. | Fault `blackhole_database`: `/health` 0.00 s, `/ready` 503 in 2.0 s, writes 503 in ≤ 2.02 s. `concurrent_init` 10×4 OK (fails with the lock removed). Docker image built and smoke-tested against PostgreSQL 16: `/ready`, 401 without a key, healthy, `docker stop` in 0.5 s. | Per-process Prometheus counters (D35). |
| **Testing infrastructure** (P1-7, P2-9; D13, D14, D48) | Test isolation (no `.env`; `_test`-suffixed PG databases only). pytest-timeout. PG-only concurrency tests. Migration tests. CI on `master`/`main`, plus a PostgreSQL job, a simulator job, a Docker smoke test and a nightly audit workflow. All investigation tooling preserved under `tools/audit/` (see its README). | SQLite **250 passed / 13 skipped**; PostgreSQL **263 passed**. ruff, ruff format and `mypy --strict` clean. Mutation score: see I.3. | CI workflows have been validated as YAML and every step was run locally, but they have **not yet run on GitHub Actions**. |

Also done: migration `0002` (P2-10 partial, D47) with a non-destructive pre-check, `CONCURRENTLY` index builds and a tested downgrade; settings validation (D38); `lat`/`lon` together (D39); dead code removed (D51); deterministic timestamps (D12, D43).

### I.2 Dispatch strategies (simulation; details in `tools/audit/sim/README.md`)

Max sustainable load in scenario A (every seed has 0% unassigned and p95 ≤ 45 min): **original 3.4 → default `cost` α=0.25: 5.8 orders/h per courier (+71%)**. Nearest-only (α=0 or freed→nearest order): 5.2. `matching`: 5.8 (identical to greedy cost). 30 s batching: 5.6.

At A, ρ = 1.05:

| | deliveries/courier-h | p50 | p95 | worst wait for a courier | km/delivery | unassigned |
|---|---|---|---|---|---|---|
| original | 3.60 | 94.7 | ∞ | ∞ | 6.49 | 7.1% |
| nearest-only | 5.72 | 15.7 | 44.0 | 79.9 | 3.37 | 0 |
| **cost α=0.25** | 5.68 | 20.2 | **31.9** | **29.1** | 3.40 | 0 |

The nearest-order optimisation is the main source of the throughput gain, but on its own it starves distant orders: the worst wait was 2.7× (A) to 5× (C) longer. A small age weight keeps ≥ 98% of its throughput and bounds the tail, so it was chosen as the default. Optimal matching gave no measurable improvement when dispatching on every event. Fairness (Gini of deliveries per courier, 0.03–0.18) did not differ between policies. At 600 couriers (scenario F, ρ = 1.05) the default delivers 4.42 orders per courier-hour with 0% unassigned. The original manages 2.93 and never assigns 19.5% of orders.

### I.3 Measurements

**Benchmarks** (`python -m tools.audit.bench`, PostgreSQL 16, 100k couriers, 300k orders; median ms):

| operation | before local passes | after |
|---|---|---|
| create order (assigned) | 13.7 | 11.7 |
| create order (no courier in range) | 23.1 | 10.3 |
| deliver (frees courier, dispatches) | 40.2 | 10.4 |
| courier location update | 38.4 | 8.1 |
| sweep (consistent state) | 58.6 | 81.8 |
| metrics scrape / list page / replay | 5.9 / 9.5 / 3.9 | 5.6 / 8.5 / 3.9 |

Before the change, deliver and location-update cost grew with the size of the waiting queue: every event re-planned the whole queue. The sweep is slower (it runs full passes, every 10 s by default) because the expanding candidate search issues two queries for a waiting order with no courier in range, instead of one. 82 ms every 10 s is acceptable; if a large unservable backlog makes it matter, skip such orders until a courier comes within range. `EXPLAIN` shows index scans for every dispatch-path query. The only sequential scan is `count(*)` for list pagination totals. CI enforces median budgets on a 20k-courier dataset. Those budgets were checked to **fail** when the local passes are disabled.

**Mutation testing** (`python -m tools.audit.mutation --postgres`): **36 of 38 mutants killed.** The two survivors are *layered* defences, each backed by an independent mechanism: the dispatch advisory lock (M05; backed by CAS writes and the unique index) and the idempotency pre-check (M15; backed by the unique constraint). The original suite, measured with the v2 harness, scored 52%. Every new regression test in this work was checked to fail when the behaviour it covers is removed.

### I.4 Remaining risks and open items (highest value first)

1. **Event ordering gap.** Event ids come from a sequence at insert. Two transactions can commit in the opposite order to their ids, and in that window a live client sees id *n+1* before *n*. Live delivery still shows both. A client that disconnects in that window and reconnects with `since=n+1` would miss *n*. Mitigation documented for clients: dedupe by id and resume from slightly behind the last id. A proper fix is a commit-ordered cursor, for example a per-commit sequence assigned under the dispatch lock or `pg_current_xact_id`-based visibility. Not yet implemented.
2. **Global dispatch lock.** Correct, but every dispatch pass in the deployment is serialised. Passes are now local and short (about 10 ms at 100k couriers), but the throughput ceiling under thousands of orders per minute has **not been measured**. The next step is lock sharding by region (P2-1/P4-5). That needs cross-region candidate handling, so it is deferred until a load test shows the lock is the bottleneck.
3. **Authorisation granularity.** Keys are all-or-nothing (see I.1). Courier location is still readable by every key holder.
4. **`eta_minutes` semantics (D37)** are unchanged: courier → pickup only.
5. **Per-process metrics (D35)** and the open `/metrics` endpoint: restrict it at the network level.
6. **Not started:** P2-1, P2-4, P2-5, P2-8, P2-13, P3-2 to P3-6, P3-8 to P3-10, P4-*. Per-client idempotency (P1-6 remainder). Naming conventions and `server_default`s (D46). Client event time and dedupe keys for courier commands (D50).

### I.5 EU Platform Work Directive: technical implications (not legal advice)

> **This section is an engineering analysis, not a compliance assessment.** Nothing in this repository has been reviewed by a lawyer, and **no claim of compliance with Directive (EU) 2024/2831, the GDPR or any national transposition is made.** The member-state transposition deadline was 2 December 2026. National laws may add or differ in detail; obligations depend on how the service is deployed and on the employment status of the people using it. Legal review per jurisdiction is required before relying on any of this. Article numbers are given only where they were checked against the source; consult the [Official Journal text](https://eur-lex.europa.eu/eli/dir/2024/2831/oj) for the authoritative wording.

The directive's chapter on algorithmic management covers several topics. Their technical consequences for this system:

| topic (per the [EUR-Lex summary](https://eur-lex.europa.eu/EN/legal-content/summary/working-conditions-in-platform-work.html) and the directive text) | what the system does now | technical gap |
|---|---|---|
| **Limits on processing personal data** by automated monitoring and decision-making systems, including data collected while a person is not offering or performing platform work (Article 7) | Location is rejected while a courier is `offline` (D45). Only the current position is stored, with no history. Location reads require an API key. | Location access is not role-scoped. No retention policy, which will be needed if location history or decision logs are added. No data-processing inventory exists. |
| **Transparency**: informing workers about automated monitoring and decision-making systems and the main parameters they use | The dispatch policy and its parameters are explicit, versioned code with configuration (`DISPATCH_DISPATCH_POLICY`, `DISPATCH_DISPATCH_AGE_WEIGHT`). Their behaviour is documented and measured (`tools/audit/sim`). | No per-decision record (candidates, costs, policy version) and no courier-facing explanation API (P2-12 items 1–2). |
| **Human oversight and human review** of significant automated decisions, including a right to an explanation and review of decisions that restrict, suspend or terminate an account | The system makes no account-level decisions: it has no ratings, suspensions or deactivations. Automatic actions are limited to offering and assigning orders and to re-queuing an order when its courier goes offline. Every assignment and status change is recorded with an actor in `order_events`. | Any future feature that ranks, penalises or deactivates couriers must include a human-review workflow and reason codes **from the start** (P2-12 items 3, 6). There are no ops tooling or review queues (P3-6). |
| **Impact assessment** (data-protection impact assessment for automated systems) and **health and safety** evaluation | – (organisational) | Inputs a DPIA would need from engineering: the data inventory, the decision logic (documented here), and simulation of workload distribution (the Gini figures in I.2) and of time pressure (delivery-time distributions). |

Recommended engineering work, ready for legal review: (1) an `assignment_decisions` record per assignment; (2) role-scoped access to courier location; (3) a retention job for any personal data with history; (4) a policy-version identifier in every assignment event. These are good engineering on their own: they also support debugging and simulator replay.

---

## 0. How to read this document

### Evidence levels

Every finding is tagged with how it was established:

| Tag | Meaning |
|---|---|
| **[REPRODUCED]** | Demonstrated by running the real code (throwaway probe tests and scripts, not committed). The observed output is quoted. |
| **[CODE]** | Established by reading the implementation; the mechanism is unambiguous but was not executed. |
| **[MEASURED]** | A number obtained from a benchmark against the real code (SQLite, single process, laptop-class WSL2 machine). Treat as relative, not absolute. |
| **[FUTURE]** | Not a defect today; a limitation that will bind as scope or load grows. |

### Methodology

- Read every file in `app/`, `migrations/`, `tests/`, plus `Dockerfile`, `docker-compose.yml`, `.github/workflows/ci.yml`, `pyproject.toml`, `requirements.txt`, `alembic.ini` and the README.
- Installed the project into an isolated virtualenv with current dependency versions, ran ruff, `mypy --strict`, the test suite and coverage.
- Wrote targeted probe tests for each suspected race or edge case, ran them against the real `DispatchService` and FastAPI app, then deleted them (the working tree is unchanged apart from this file).
- Benchmarked the hot paths (`refresh_metrics`, `create_order`) and instrumented the SQLAlchemy engine to count SQL statements and commits per API operation.
- First pass: one investigator read all ~570 statements of application code end to end.
- Second pass: six parallel investigators, each briefed to find what the first pass missed or got wrong, working on a scratch copy against a throwaway Postgres 16 container (one database each). Their scripts were kept outside the repository (see Appendix B). *(v3: they are now preserved verbatim in `tools/audit/archive/v2_investigation/`, and maintained, reproducible versions are in `tools/audit/`.)*

### Scope reality check

The brief describes "a production-grade delivery and dispatch platform" with frontend, integrations and infrastructure. The actual system is narrower, and the roadmap is calibrated to what exists:

| Expected layer | What actually exists |
|---|---|
| Backend | One FastAPI process (`app/main.py`) with synchronous route handlers, one service class (`app/dispatch.py`). |
| Frontend | **None.** No ops console, customer tracking page or courier app. |
| Database | SQLAlchemy 2 ORM, two tables (`couriers`, `orders`), SQLite by default, Postgres via Docker Compose. One Alembic migration. |
| APIs | 11 REST endpoints + 1 WebSocket, unversioned. |
| Integrations | **None.** No maps/routing, geocoding, notifications, payments, or 3rd-party fleets. |
| Async/background processing | **None.** All dispatch happens inside HTTP request handlers. |
| Infrastructure | Single-stage Dockerfile, Compose (app + Postgres), GitHub Actions CI. No deployment manifests, no secrets management. |

This is a well-written, well-documented **prototype**. Code quality is high (strict mypy, ruff clean, 97% line coverage, clear docstrings, an explicit state machine). The problems are not sloppiness; they are **design-level gaps in concurrency, transaction boundaries and domain modelling** that tests on SQLite cannot reveal, plus the absence of most of what a dispatch *platform* needs.

---

## 1. System map

### 1.1 Components and how they communicate

```
            HTTP (sync handlers, FastAPI threadpool)            WebSocket /ws/orders
                          │                                            ▲
                          ▼                                            │
 ┌──────────────── app/main.py ────────────────┐          asyncio.Queue per client
 │ routes, exception→HTTP mapping, middleware  │                       │
 │ (request id + JSON access log)              │          ┌─── app/events.py ───┐
 └───────┬───────────────────────────┬─────────┘          │ in-process EventBus │
         │ Depends(get_session)      │ Depends(get_dispatch)  call_soon_threadsafe
         ▼                           ▼                    └──────────▲──────────┘
 app/database.py           app/dispatch.py  DispatchService          │ publish()
 engine built at import    ├─ transition()      ──────────────────────┤
 SessionLocal              ├─ try_assign()  ── app/geo.py (haversine, ETA)
                           ├─ create_order() / process_queue()
                           ├─ release_courier() / update_courier()
                           └─ advance_order() ── app/metrics.py (Prometheus, own registry)
                                     │
                                     ▼
                          app/models.py  (Courier, Order) ── app/state_machine.py
```

Everything is in one process with no seams: HTTP handlers call `DispatchService`, which commits, recomputes metrics, publishes in-process events and logs, all on the request thread.

### 1.2 The delivery lifecycle, traced through the code

| Step | Entry point | What happens | Commits |
|---|---|---|---|
| Courier registers | `POST /couriers` → `main.create_courier` (`main.py:161`) | Insert courier (`available`), commit, then `process_queue` | 1 + queue drain |
| Order created | `POST /orders` → `DispatchService.create_order` (`dispatch.py:194`) | Idempotency lookup → insert `pending` → commit → metrics + publish → `try_assign` → else `transition(QUEUED)` | 2 [MEASURED] |
| Assignment | `try_assign` (`dispatch.py:133`) | Load **all** available couriers, pick nearest within radius in Python, conditional `UPDATE couriers … WHERE status='available'`, then set order fields in memory and commit | 1 |
| Pickup | `POST /orders/{id}/status {"picked_up"}` → `advance_order` → `transition` | Python-side transition check, write status, commit | 1 |
| Delivery | `… {"delivered"}` → `advance_order` (`dispatch.py:326`) | `transition` commit → set `order.courier_id = None` commit → `release_courier` commit → `process_queue` (commit per assignment) | **4** when one queued order is drained [MEASURED] |
| Courier moves | `PATCH /couriers/{id}` → `update_courier` (`dispatch.py:281`) | Update lat/lon, commit; if courier is `available`, run `process_queue` | 1 + queue drain |

SQL cost per operation [MEASURED]:

| Operation | Statements | Commits |
|---|---|---|
| `POST /orders` (assigned) | 8 (1 INSERT, 5 SELECT, 2 UPDATE) | 2 |
| `POST /orders` (queued) | 7 | 2 |
| status → `picked_up` | 4 | 1 |
| status → `delivered`, drains 1 queued order | 14 (9 SELECT, 5 UPDATE) | 4 |

### 1.3 How dispatch decisions are made today

`_nearest_available_courier` (`dispatch.py:115`):

1. `SELECT * FROM couriers WHERE status = 'available'` (no spatial filter, no index on `status`).
2. In Python, compute the haversine distance from each courier to the **pickup** point; discard any beyond `assignment_radius_km` (global, default 10 km).
3. Pick the minimum.
4. ETA = `distance / courier_speed_kmh` (global, default 30 km/h) — **courier → pickup only**; the pickup → dropoff leg is ignored (`dispatch.py:173`).

This is a *greedy, first-come, one-order-at-a-time, straight-line* policy. It has no concept of deadlines, order age, courier workload, capacity, location freshness, prep time or fairness.

### 1.4 Data model

```
couriers(id PK, name, lat, lon, status VARCHAR(32), current_order_id VARCHAR(36) NULL, created_at)
orders(id PK, status VARCHAR(32) [indexed], pickup_lat/lon, dropoff_lat/lon,
       courier_id FK→couriers NULL, distance_km, eta_minutes,
       idempotency_key UNIQUE NULL, created_at, updated_at)
```

Observations [CODE]:
- `couriers.current_order_id` is **not** a foreign key (`models.py:57`); `orders.courier_id` is. The two point at each other with no constraint keeping them consistent.
- No index on `orders.courier_id` (used by `GET /orders?courier_id=`), `orders.created_at` (queue order and list sort), or `couriers.status` (every assignment).
- Status columns are free `VARCHAR(32)` with no `CHECK` constraint; the database would accept `'bogus'`.
- No customer, merchant, address, time window, item/size, priority, cancellation reason, or history/audit table.
- No `updated_at`/`last_seen_at` on couriers — the system cannot tell whether a courier's location is 5 seconds or 5 days old.

### 1.5 Tests and tooling

- 138 tests, all pass (after the workaround in P1-7); **97% line coverage** [MEASURED].
- Coverage overstates assurance: every test runs on **SQLite**, which serializes all writers. The "concurrent" tests (`test_assignment.py:61`, `test_idempotency.py`) therefore cannot exhibit the interleavings that break the system on Postgres, which is the deployment database.
- Only `couriers` are guarded against concurrent claims in tests; no test races two dispatchers over **one order**, a cancel against an assignment, or two status updates — exactly the cases that fail (P1-1).
- No Postgres tests, no migration round-trip test (only `alembic check`), no load tests, no property-based state-machine tests, no Docker build in CI, no dependency/security scanning.

*Corrected in v2.* The suite **does pass on Postgres** (138/138 in 7.9 s vs 2.3 s on SQLite) with no SQLite-only assumptions, and its threaded tests do reach the race-loss code path on both backends [REPRODUCED]. The bigger weakness is **weak assertions**, not the backend:
- **Mutation score 52%** (23 of 44 non-equivalent injected bugs caught) [MEASURED].
- **The core dispatch policy is untested.** Changing "nearest" to "farthest" passes the whole suite, because `test_nearest_courier_is_chosen` (`tests/test_dispatch.py:39`) puts the "far" courier 12.58 km away, outside the 10 km radius. It never compares two eligible couriers [REPRODUCED].
- **Untested fallback:** dropping the race-loss `rollback()`, or not retrying with the next courier, both survive.
- **Unchecked guards and ordering:**
  - Removing the order-status guard in `try_assign` survives.
  - Removing `ORDER BY` from the queue query survives; FIFO only holds by insertion order.
  - `PATCH /couriers` without auth survives.
  - Validation is never tested for `dropoff_*` or the courier name.
- **A missing event hangs the suite:** if events stop being published, the suite **hangs** (`ws.receive_json()` has no timeout, pytest-timeout isn't installed, and CI has no `timeout-minutes`), so a regression becomes a 6-hour CI hang instead of a failure.
- **Tests depend on the developer's environment:** they read the developer's `.env` (`config.py:13`). `DISPATCH_API_KEYS=devkey` in `.env` causes 28 failures and a hang [REPRODUCED].
- **Tests never run on the migrated schema:** they build it with `create_all`, and each run leaks a temp SQLite file (`conftest.py:13`).

### 1.6 README vs. implementation drift

- README claims the conditional `UPDATE` "makes double-assignment impossible". True for couriers, **false for orders** (P1-1, reproduced).
- README says terminal transitions "free the assigned courier"; it does not mention that they also erase `orders.courier_id` (P1-3).
- README "Running it" says "Schema is created with `create_all` on startup; a production setup would front this with Alembic migrations", while a later section documents the Alembic setup that already exists. Stale text.
- README says CI runs "for every push"; the workflow only triggers on pushes to `main`, and the repository's branch is `master` (P1-7).
- The `dispatch.py:3-5` module docstring says "All mutations go through `DispatchService.transition`". In fact `try_assign` sets `ASSIGNED` directly (`dispatch.py:171`), bypassing `assert_transition`.

---

## 2. Confirmed defects (summary table)

| # | Defect | Evidence | Roadmap item |
|---|---|---|---|
| D1 | Two dispatchers can each claim a different courier for the **same order**; one courier stays `busy` forever | [REPRODUCED] SQLite 30/30; **Postgres, real threads: 200/200**, also via the public `process_queue` path with fresh reads | P1-1 |
| D2 | A **cancelled order is resurrected** to `assigned` (and a courier locked) if a dispatcher read it before the cancel committed | [REPRODUCED] **Postgres 200/200**: the cancel caller got `200 cancelled` but the order ended `assigned`. In 1/200 runs it ended `assigned` with `courier_id=NULL` and a busy courier | P1-1 |
| D3 | **Lost update**: a `delivered` order can be overwritten to `cancelled` by a concurrent request that read it as `picked_up` | [REPRODUCED] **Postgres 200/200**: both callers got 200, last writer wins (198 delivered / 2 cancelled) | P1-1 |
| D4 | Delivery is 4 separate commits; a crash between them leaves a courier `busy` with no active order | [MEASURED] 4 commits; [CODE] `dispatch.py:332-341` | P1-1 |
| D5 | Clients can set status `assigned` on a queued order with no courier | [REPRODUCED] `200 assigned None` | P1-2 |
| D6 | Delivered/cancelled orders lose `courier_id`; courier history is unrecoverable | [REPRODUCED] `courier_id: None`, 0 orders found for courier | P1-3 |
| D7 | Queue head-of-line blocking: one unreachable order blocks all queued orders | [REPRODUCED] `HOL assigned: 0 queued` | P1-4 |
| D8 | Lost wake-up: an order can be queued after the courier that could serve it became free | [CODE] `create_order` `dispatch.py:239-241` vs `process_queue` only scanning `QUEUED` | P1-4 |
| D9 | Idempotency key replays the original order even when the payload differs; keys are global, not per client | [REPRODUCED] different pickup returned `200`, same id | P1-6 |
| D10 | WebSocket events never reach clients connected to a different worker/replica | [REPRODUCED] `uvicorn --workers 2`: 9 clients on one worker received 4 of 80 events. Keep-alive clients (all traffic on one worker) see everything, which hides the bug | P1-5 |
| D11 | Unhandled exceptions produce no access-log line and no `X-Request-ID` header | [REPRODUCED] `BOOM status 500 X-Request-ID in resp: False access log line: False`. *Corrected in v2:* the context var does **not** leak across requests, because each request runs in its own task context | P2-7 |
| D12 | Timestamps are returned **without timezone** on SQLite but tz-aware on Postgres | [REPRODUCED] `created_at: 2026-12-21T02:25:26.465005` | P2-10 |
| D13 | Test suite crashes before running with current `pytest-asyncio` (`filterwarnings = error`) | [REPRODUCED] INTERNALERROR with pytest-asyncio 1.5.0 | P1-7 |
| D14 | CI does not run on pushes to the default branch (`main` vs `master`) | [CODE] `ci.yml:5` | P1-7 |
| D15 | Auth disabled by default, including the Compose "production" profile. *Corrected in v2:* the "not constant-time" concern is **overstated**. `x_api_key not in frozenset` is a hash lookup, so there is no practical timing oracle | [CODE] `auth.py:27`, `docker-compose.yml` | P1-6 |
| D16 | Orders can be stuck `assigned` forever: no unassign/reassign path; a busy courier cannot go offline | [CODE] `ALLOWED_TRANSITIONS`, `update_courier` raises `CourierBusyError` | P2-3 |

### 2.1 Additional defects found in the second pass

| # | Defect | Evidence | Roadmap item |
|---|---|---|---|
| D17 | **Fleet deadlock under concurrent courier registration.** With 5 queued orders and 5 couriers registering at once, every courier ends `busy` but only ~2.5 orders get assigned. The stranded couriers can never go offline (`CourierBusyError`) and are never released, so the remaining orders are never dispatched | [REPRODUCED, Postgres] 99/100 runs over HTTP (mean 2.7/5 assigned). Lead auditor's independent re-run: **30/30 runs stranded, mean 2.4/5 assigned** | P1-1, P1-10 |
| D18 | **Courier-side lost update:** a PATCH to `offline` races with assignment, leaving the courier `offline` while holding an `assigned` order. On delivery, `release_courier` unconditionally sets them `available` again | [REPRODUCED, Postgres] `PATCH offline accepted; final courier/order: [('offline','o1','assigned','c1')]`. Cause: `update_courier` checks a stale copy (`dispatch.py:305-317`); `release_courier` has no guard (`dispatch.py:273-277`) | P1-1 |
| D19 | **Orphaned `pending` orders.** Any exception after the first commit in `create_order` (`dispatch.py:223`) leaves the order `pending` forever, since `process_queue` only scans `queued`. A client retry without an Idempotency-Key then creates a duplicate | [REPRODUCED] `courier_speed_kmh=0`: `SPEED0 status 500 orders in db: [pending]`; fault injected in `refresh_metrics`: `POSTCOMMIT first: 500 retry: 201 orders in db: [pending, queued]` | P1-4, P1-10 |
| D20 | **A success is reported as a failure.** An exception in a post-commit side effect (metrics, refresh, publish) returns 500 even though the order was committed and assigned | [REPRODUCED] fault injected into `refresh_metrics` | P1-1 |
| D21 | **`try_assign`'s race-loss `session.rollback()` discards the caller's uncommitted work.** Harmless today because every caller commits first, but it blocks the "one transaction per command" design in P1-1 until it becomes a SAVEPOINT | [REPRODUCED, Postgres] `try_assign: False … caller's o2 persisted? False` | P1-1 |
| D22 | **Queue drain policy wastes fleet capacity.** A freed courier is sent to the *oldest* queued order, however far away. Under backlog, the extra empty driving shrinks effective capacity, which grows the backlog | [MEASURED, simulation validated decision-for-decision against the real code] max sustainable throughput 3.3 orders/h/courier vs **4.9** with "freed courier takes nearest queued order" (+48%). At 95% load, mean time-to-assign is 55.9 min vs 4.5 min | P1-4 |
| D23 | **`_pop_next_queued` has no `LIMIT`.** `.scalars().first()` in SQLAlchemy 2 does not add one, so every queue pop fetches and sorts the whole queue, on every `process_queue` iteration | [REPRODUCED] emitted SQL has no `LIMIT`. [MEASURED, Postgres] 2,549 queued rows: 32 ms; with index + `LIMIT 1`: 0.025 ms | P1-9 |
| D24 | **Connection pool exhaustion under modest load.** The pool allows 5+10 connections but FastAPI runs 40 threads. Python-side courier scans hold connections for a long time | [REPRODUCED, Postgres] 60 concurrent `POST /orders` with 300k available couriers: **26 × 500** (`QueuePool limit … timeout 30.00`), median latency 39.5 s; a plain `GET /orders/{id}` also returned 500 | P1-8, P1-9 |
| D25 | **A hanging database takes down the whole app, health check included.** There is no connect or statement timeout; blocked requests fill the threadpool, and `/health` is a sync handler, so it times out too. Every pod fails liveness at once | [REPRODUCED] "black-hole" DB proxy: `/health` timed out after >10 s at 60 concurrent reads | P1-8 |
| D26 | **Connections left "idle in transaction".** `session.refresh`/`refresh_metrics` after a commit open a new transaction that stays open until the session closes. No `idle_in_transaction_session_timeout` is set | [MEASURED, Postgres] up to 11 idle-in-transaction connections under load | P1-8 |
| D27 | **Multi-worker startup crashes on a fresh Postgres.** `create_all` in every worker's lifespan races | [REPRODUCED] 4 processes: `UniqueViolation … pg_type` in 10/10 trials | P1-8 |
| D28 | **The bare Docker image crash-loops.** The default CMD uses SQLite at `./dispatch.db`, but `/app` is root-owned and the process runs as `appuser`. *Corrects §3.9:* the database is not silently non-durable; the app cannot start | [REPRODUCED] `sqlite3.OperationalError: unable to open database file` → `Application startup failed` | P1-8 |
| D29 | **No graceful shutdown under Compose.** `sh -c "alembic … && uvicorn …"` runs `sh` as PID 1 and it does not forward SIGTERM | [REPRODUCED] `docker stop` took 10.4 s, exit 137 (SIGKILL) | P1-8 |
| D30 | **One idle WebSocket client blocks graceful shutdown indefinitely.** `orders_ws` waits on `queue.get()` and never notices shutdown | [REPRODUCED] SIGTERM: `Waiting for background tasks to complete` … still running after 15 s | P1-8 |
| D31 | **`GET /couriers` exposes every courier's name, live location, status and current order** without authentication, even with API keys configured. That allows real-time tracking of workers and linking them to customer drop-off points | [REPRODUCED] 200 with no key | P1-6 |
| D32 | **Auth silently disabled by misconfiguration.** `DISPATCH_API_KEYS=" "`, `","` or a misspelled variable name all mean "auth off", with nothing logged | [REPRODUCED] `auth_enabled=False` | P1-6 |
| D33 | **`/ws/orders` has no Origin check**, so any web page an operator visits can subscribe from their browser. `/docs`, `/redoc` and `/openapi.json` are public | [REPRODUCED] | P1-6 |
| D34 | **Unauthenticated requests can trigger 500s.** `offset` larger than int64 → `NumericValueOutOfRange` 500; JSON `NaN`/`Infinity`/`1e309` coordinates → the 422 body echoes the value and fails to serialize → 500; Idempotency-Key over 255 chars → `StringDataRightTruncation` 500 on Postgres | [REPRODUCED, Postgres] | P2-6 |
| D35 | **`/metrics` is per-process behind a load balancer.** Counters appear to drop and recover, which corrupts Prometheus `rate()` | [REPRODUCED] six scrapes of `orders_created_total`: 68, 2, 68, 68, 68, 68 | P2-7 |
| D36 | **Courier location is never updated to the dropoff on delivery.** Unless the courier app pings, the next assignment uses a stale position | [CODE]; [MEASURED, simulation] deadhead 1.59 → 2.82 km per order, delivery time 10.9 → 13.4 min at low load | P2-3 |
| D37 | **`eta_minutes` is not a customer ETA.** It is courier→pickup straight-line time computed once at assignment. It excludes queue wait, prep and the whole delivery leg, yet it is published in every event | [MEASURED, simulation] underestimates actual order-to-delivery time by 7.8 min (mean) at low load and 62 min at 95% load | P2-5 |
| D38 | **No settings validation.** Negative radius silently queues every order; speed 0 fails every assignment at request time (D19) | [REPRODUCED] `Settings(courier_speed_kmh=-5, assignment_radius_km=-1)` accepted | P1-10 |
| D39 | **`PATCH /couriers {"lat": 50}` stores a point the courier never occupied** (new lat, old lon); `PATCH {}` commits and runs a queue drain | [REPRODUCED] | P2-6 |
| D40 | **Identity-map staleness:** with `expire_on_commit=False`, a long-lived session's re-`SELECT` returns old courier positions. This becomes a real bug in any dispatcher loop reusing one session | [REPRODUCED, Postgres] `DB lat=45.0, re-SELECT in long-lived session sees lat=0.0` | P2-1 |
| D41 | **Logs are not uniformly JSON, and every request is logged twice.** uvicorn's loggers keep their plaintext handlers | [REPRODUCED] JSON `"request"` line plus plaintext `INFO: … "POST /couriers" 201`; tracebacks are multi-line plaintext | P2-7 |
| D42 | **WebSocket close after a ping timeout logs a traceback.** `main.py:330` only catches `WebSocketDisconnect`, so the `RuntimeError` from the send after close escapes | [REPRODUCED] 9 tracebacks in one run | P1-5 |
| D43 | **Response timestamps depend on server configuration.** The offset follows the Postgres session `TimeZone` (`Z` vs `-05:00` for the same instant) | [REPRODUCED, Postgres] | P2-10 |
| D44 | **Courier tie-breaks are non-deterministic.** Strict `<` over an unordered `SELECT`, and queue ties broken by random UUID | [CODE] `dispatch.py:120-131, 250` | P3-1 |
| D45 | **Location stored while a courier is offline**, contrary to data-minimisation duties for platform work (P2-12) | [CODE] `update_courier` stores lat/lon regardless of status | P2-12 |
| D46 | **No `naming_convention` on the metadata and no `server_default`s.** Future migrations must hard-code generated constraint names (and SQLite batch mode needs names); raw-SQL inserts get no timestamps | [REPRODUCED, Postgres] | P2-10 |
| D47 | **Any future index migration locks `orders` for writes.** `env.py` wraps migrations in one transaction, so `CREATE INDEX CONCURRENTLY` needs an explicit autocommit block | [MEASURED] 0.6–1.7 s write lock per index at 1M rows | P2-10 |
| D48 | **Test-suite hazards:** a missing event hangs the suite; tests read the developer's `.env`; temp databases leak | [REPRODUCED] see §1.5 | P1-7 |
| D49 | **Concurrent same-key POSTs return an unrepresentative status to the losers.** *Confirms correctness:* the IntegrityError path works on Postgres (8 concurrent POSTs × 100 runs: always one order, no 500s), but the 7 losers receive the transient `pending` state | [REPRODUCED, Postgres] | P1-6 |
| D50 | **Courier status commands have no client event time and no dedupe key.** Courier apps on poor connectivity send late, duplicated and out-of-order events | [CODE] `OrderStatusUpdate` (`schemas.py:81`) | P2-4 |
| D51 | **Dead code and duplicated rules:** `session_scope`, `ErrorResponse`, `Order.courier` relationship and the no-argument `bind_loop()` path are unused (the last calls `get_event_loop()`, which raises on Python 3.14 when there is no loop); `update_courier`'s `ValueError` is unreachable; `advance_order` re-implements `is_terminal` | [CODE] | P2-8 |

**First-pass claims qualified by the second pass:**
- Unbounded WebSocket queues are a lower risk than §3.4 suggested. uvicorn's default ping (20 s interval, 20 s timeout) closes a non-reading client after ~40 s; 50 non-reading clients and ~7,200 events grew RSS only 94 → 101 MB [MEASURED]. Bounded queues remain worthwhile but move to P3.
- `try_assign`'s retry loop cannot spin: 12 threads × 12 orders × 1 courier took at most 2 iterations per thread [MEASURED].
- Alembic and `create_all` produce identical Postgres schemas; `alembic check` and downgrade→upgrade round-trips are clean on Postgres [REPRODUCED].

---

## 3. Critical assessment by subsystem

For each subsystem: is this the right approach, what would an experienced team do, what breaks at scale, and what alternatives were considered.

### 3.1 Transaction and concurrency model

**Today.** Each `DispatchService` method commits as it goes. `transition` checks the status in Python and writes unconditionally (`dispatch.py:94-99`). Only the *courier* claim is a compare-and-set. Metrics, events and logs run between commits.

**Why it is wrong.** Correctness of a dispatch system rests on two invariants: *an order has at most one courier* and *a courier has at most its capacity of active orders*. The code protects one side of the relationship but not the other, and spreads a single business operation over several transactions. D1–D4 are all consequences.

**Alternatives considered.**

| Option | Pros | Cons |
|---|---|---|
| A. Compare-and-set on both rows (`UPDATE orders … WHERE status IN (…)`) inside one transaction, plus a `version` column | Minimal change; works on SQLite and Postgres; no lock waits | Every writer must remember the guard; retries needed |
| B. Pessimistic locking (`SELECT … FOR UPDATE`) of order then courier in a fixed order | Simple mental model | Deadlock risk if lock order slips; not supported by SQLite |
| C. Single-writer dispatcher (one process owns all assignment decisions) | Races vanish by construction; enables global optimization (P3-1) | Needs leader election and a work queue; API can no longer return `assigned` synchronously |
| D. DB-enforced invariants (partial unique index: one active order per courier) | Last line of defence regardless of code bugs | Conflicts with multi-order batching (P3-2); must be replaced with a capacity check later |

**Recommendation.** A + D now (P1-1), C as the architectural target (P2-1). B is unnecessary once A is in place.

### 3.2 Dispatch placement: in the request path

**Today.** Assignment runs synchronously inside `POST /orders`, `POST /couriers`, `PATCH /couriers/{id}` and `POST /orders/{id}/status`. Every courier GPS ping (`PATCH` with new lat/lon) on an available courier runs `process_queue` (`dispatch.py:321-322`).

**Limitations.** [FUTURE] Request latency is coupled to queue length and courier count; GPS pings (the highest-volume write in any real fleet, typically every 3–10 s per courier) trigger dispatch work; concurrency between N API workers is exactly what produces D1–D3; a global optimizer is impossible because each request sees one order at a time.

**What an experienced team would do.** Separate *intake* (validate, persist, ack) from *decisioning* (a dispatcher loop that wakes on events and on a timer). This is the pattern used by large food-delivery and ride-hailing platforms, whose dispatchers run batched matching every few seconds rather than per request.

### 3.3 Dispatch intelligence

**Today.** Greedy nearest-straight-line courier, one order at a time, FIFO queue, global radius and speed, ETA ignores the delivery leg.

**Limitations.**
- Greedy matching is provably sub-optimal when several orders and couriers are open at once: assigning order A to its nearest courier can force order B onto a far courier when swapping would reduce total travel. Batched bipartite matching (Hungarian / min-cost flow) fixes this at trivial compute cost for city-scale problem sizes (hundreds × hundreds).
- No deadlines: a 40-minute-old order and a 10-second-old order are treated identically except for FIFO in the queue (and the queue has head-of-line blocking, D7).
- No location freshness: a courier whose app died hours ago remains `available` at its last coordinates and will be chosen.
- Straight-line distance can be badly wrong (rivers, highways, one-way grids); real road ETA typically differs from haversine/30 km/h by a large factor.
- One courier = one order (`current_order_id` is a scalar). Multi-order batching, the main efficiency lever in on-demand delivery, is structurally impossible.

**Second-pass simulation results (*v2*).** A seeded discrete-event simulator was built. Its "current policy" made the same choice as the real `DispatchService` in **1,181/1,181** assignments across 5 traces. It changes the priorities in this section [MEASURED, synthetic demand, straight-line movement; the ranking of policies held across all three scenarios]:

| Finding | Number |
|---|---|
| The **queue-drain rule** is the dominant lever: a freed courier serving the *nearest* queued order instead of the *oldest* | sustainable throughput 3.3 → **4.9** orders/h/courier |
| Batched optimal matching *below* saturation | worth ~1% km, adds 0.2–0.5 min latency |
| Batched matching *under backlog* | ~95% of its gain is already captured by the drain-rule fix; what it uniquely adds is worst-case wait control through an age term (max wait 47 → 19.5 min) |
| The first pass's P1-4 fix (FIFO that skips unassignable orders) | fixes liveness, **not** capacity; in a 24 km metro it made lateness *worse* (orders over 45 min: 55.8% → 78.7%) |
| Readiness-aware ("just-in-time") dispatch with 5–15 min prep times | merchant wait per order 5.0 → 1.3 min; at 95% load, orders over 45 min: 84% → **0.1%** |
| Fixed batching window | 60 s vs 30 s saves only 2–3% km but roughly doubles worst-case assign time; keep it ≤30 s and always with an age term |

These results reorder the dispatch roadmap. A ~20-line cost-based drain rule (travel time − α·age) moves into P1-4. Readiness-aware dispatch ranks above route optimisation. Global batched matching stays valuable but is no longer the first lever.

### 3.4 Events and real-time

**Today.** In-process `EventBus` (`events.py`) with an unbounded `asyncio.Queue` per WebSocket subscriber; events published after commit but outside any transaction; one global firehose stream of every order.

**Limitations.** [CODE] Multi-worker or multi-replica deployments silently lose events (D10). [CODE] Events can be lost on crash between commit and publish, and published events cannot be replayed (no sequence numbers, no history). [CODE] A slow WebSocket consumer's queue is unbounded (`events.py:27`). *Qualified in v2:* uvicorn's default ping/pong closes non-reading clients after ~40 s, so measured growth was small (§2.1). [CODE] No authorization or filtering on `/ws/orders`: any client receives every order's status, courier id and ETA. [CODE] No heartbeat/ping; disconnect is only noticed on the next send (the `WebSocketDisconnect` branch, `main.py:331`, is the one uncovered line in `main.py`).

**Alternatives.** Postgres `LISTEN/NOTIFY` (no new infrastructure; payload limit 8 kB; at-most-once) / Redis Streams or pub/sub (new dependency; consumer groups) / Kafka or NATS JetStream (durable, replayable; heavy for current scale). **Recommendation:** transactional outbox table + `LISTEN/NOTIFY` wake-up (P1-5); revisit a broker only when external consumers or multi-region appear.

### 3.5 Data model

**Today.** Two tables, minimal attributes, statuses as unconstrained strings, no history.

**Limitations.** Cannot answer basic operational questions: *who delivered order X* (D6), *how long did order X wait in queue*, *how long was courier Y idle*, *why was order Z cancelled*, *where was the courier at pickup*. Every analytics, SLA, ML-ETA and simulation capability in P3/P4 depends on an append-only event history that does not exist.

### 3.6 Security

**Today.** Optional shared API keys on writes; reads, WebSocket and metrics open; one undifferentiated principal (any key can do anything).

**Limitations for software handling customer locations.** Pickup/dropoff coordinates are personal data (a home address is identifiable from a dropoff point). They are served unauthenticated via `GET /orders`, `GET /orders/{id}` and broadcast on `/ws/orders` [CODE]. There is no notion of tenant, merchant, courier or customer identity, so authorization ("a courier may only advance their own order", "a merchant may only see their orders") cannot be expressed. No rate limiting, no request body size limits beyond Pydantic field bounds, no audit trail of who changed what.

### 3.7 Observability

**Good:** JSON logs with request id; Prometheus histogram for dispatch latency; counters.

**Gaps:** `orders_by_status` is recomputed with a `GROUP BY` over the whole `orders` table after **every** state change (2–3 times per order step) [CODE]; at 100k rows this is 4.4 ms per call on SQLite [MEASURED], growing linearly, and on Postgres it is a sequential scan unless covered by the status index. Prometheus counters are per-process with no multiprocess mode. No business SLO metrics (time-to-assign, time-in-queue, on-time rate, assignment distance distribution, courier utilization). No tracing. Error path not logged (D11). `/health` does not check the database (no readiness probe).

### 3.8 Code structure

`DispatchService` mixes domain rules, persistence, transaction control, metrics, event publishing and logging (`dispatch.py`). `main.py` contains persistence logic for couriers (`create_courier` builds and commits ORM objects directly, `main.py:167-177`) while orders go through the service — two styles for the same concern. The engine is created at import time (`database.py:29`), which forced `tests/conftest.py` to set environment variables before importing anything. None of this is urgent in isolation, but the P2-1 dispatcher and P3 features would make the current shape unmaintainable.

### 3.9 Build, CI and supply chain

Dependencies are lower-bound only with no lockfile; `requirements.txt` duplicates `pyproject.toml` and mixes dev dependencies into runtime. A fresh install today breaks the test run (D13). CI never runs on `master` pushes (D14), never tests against Postgres, never builds the Docker image, and has no dependency audit. The Dockerfile is single-stage, has no `HEALTHCHECK`, uses an unpinned `python:3.12-slim` tag, and ships the app twice (site-packages and `/app/app`) plus leftover `build/`/`*.egg-info` (298 MB). *Corrected in v2:* the default `CMD` does not produce a silently non-durable database. It **crash-loops at startup**, because the non-root user cannot create the SQLite file (D28). Under Compose, `sh` as PID 1 swallows SIGTERM (D29).

### 3.10 Cross-cutting tensions (conflicting recommendations, resolved)

1. **DB-enforced "one active order per courier" vs. multi-order batching.** The partial unique index in P1-1 is the right guard *today*. When P3-2 introduces capacity > 1, replace it with a `courier_capacity` check inside the assignment transaction (or a `courier_load` counter row with a `CHECK (load <= capacity)` constraint). Plan for this when writing the P1-1 migration.
2. **Synchronous "assigned" response vs. background dispatcher.** Clients currently receive `status: assigned` from `POST /orders`. Moving decisioning to a worker (P2-1) changes this to `pending`. Resolve by documenting the async contract (status via WebSocket/webhook/poll) and optionally offering a bounded `?wait=2s` long-poll for clients that need it. Do this before external consumers appear.
3. **"Database-agnostic" vs. spatial and concurrency features.** PostGIS/H3 indexing, `SKIP LOCKED`, `LISTEN/NOTIFY`, advisory locks and partial indexes are Postgres features. Keeping SQLite parity would block most of P2–P3. **Recommendation:** declare Postgres the only supported production and integration-test database; keep SQLite only for pure unit tests of domain logic (or drop it).
4. **Smarter dispatch vs. explainability.** Optimizers make assignment harder to explain to couriers and ops. Mitigate by persisting the decision record (candidates considered, costs, chosen) with every assignment (P2-7, P3-1) — which also feeds the simulator. *v2:* in the EU this is a legal requirement, not a nice-to-have (P2-12).
5. **Full dispatcher service vs. a cheap interim single-writer (*v2*).** The first pass made the dispatcher process (P2-1) the fix for races. The second pass showed that a **Postgres advisory lock around dispatch (per zone)** gives the same single-writer guarantee inside today's request path. It cost one statement and **cut double-claims from 20/20 runs to 0/20** [REPRODUCED, Postgres], and it keeps the synchronous `assigned` response. **Resolution:** advisory lock plus guarded writes now (P1-1). Build the separate dispatcher only when batched matching actually needs periodic ticks (P2-1, P3-1).
6. **Outbox table + relay vs. transactional `NOTIFY` (*v2*).** Postgres `NOTIFY` is only delivered if its transaction commits. So `pg_notify` inside the business transaction, plus the `order_events` table (P1-3) for `?since=` replay, already gives "published if and only if committed" without a separate outbox table or poller (P1-5 simplified).
7. **Bounding box vs. KNN index (*v2*).** The bounding-box prefilter proposed in P2-2 does not meet its own target in dense cities, because its cost grows with couriers inside the box (111 ms median at 300k available). A GiST KNN index stays flat (1.3 ms) [MEASURED, Postgres]. **Resolution:** skip straight to KNN; `earthdistance` is available without PostGIS.
8. **Food vs. parcel (*v2*).** P2-4 mixes food concepts (`ready_at`, short SLAs, batching) with parcel concepts (scheduled windows, proof of delivery, returns, multi-stop routing). P3's priorities differ by vertical; **make the product decision before modelling the domain.**

---

## 4. Roadmap

Effort is in engineer-weeks (ew) for one engineer familiar with the codebase. Complexity: Low / Medium / High.

### Item template

> **Current / limitation** · **Proposal** · **Why it matters** · **Benefits** · **Complexity & effort** · **Dependencies & risks** · **Files / components** · **Success metric** · **How to test**

---

## Priority 1 — Critical reliability, correctness, security and build integrity

### P1-1. Atomic, guarded state changes (one transaction per command)

- **Current / limitation.** Fixes D1–D4. `transition` (`dispatch.py:88`) validates in Python and writes unconditionally; `try_assign` (`dispatch.py:133`) guards the courier but not the order and trusts the in-memory `order.status` (`dispatch.py:141`); `advance_order` (`dispatch.py:326`) and `release_courier` (`dispatch.py:271`) commit 3–4 times for one business operation.
- **Proposal.**
  1. Introduce a unit-of-work boundary: each public command (`create_order`, `advance_order`, `assign`, `update_courier`) opens one transaction and commits once; helpers never commit.
  2. Compare-and-set every order write: `UPDATE orders SET status=:to, version=version+1 … WHERE id=:id AND status=:from` (or `AND version=:v`); zero rows ⇒ re-read and raise `ConcurrentModificationError` (HTTP 409) or retry internally.
  3. In assignment, claim order *and* courier in the same transaction; if either guard fails, roll back both.
  4. Add DB-level invariants as a backstop: partial unique index `UNIQUE (courier_id) WHERE status IN ('assigned','picked_up')`; `CHECK` constraints on status values; make `couriers.current_order_id` a FK (or remove it and derive from orders — see P2-10).
  5. Make side effects after the commit (metrics, `refresh`, publish) unable to fail the request: catch and log them, or move them to the scrape-time collector and the transactional `NOTIFY` (P1-5, P2-7). *Corrected in v2:* they already run after the commit; the defect is that they can turn a committed success into a 500 (D20).
  6. *v2:* **Courier writes need compare-and-set too** (D18): `UPDATE couriers SET status=:s WHERE id=:id AND status=:seen`, and in `release_courier` `… WHERE current_order_id=:order_id`.
  7. *v2:* **Prerequisite:** replace the race-loss `session.rollback()` in `try_assign` (`dispatch.py:166`) with a `session.begin_nested()` SAVEPOINT. Otherwise a single command transaction is impossible (D21).
  8. *v2:* **Interim single-writer:** wrap assignment and queue drain in `pg_advisory_xact_lock(zone_key)`. On Postgres this cut double-claims from 20/20 runs to 0/20 with one statement. It also fixes the fleet deadlock (D17) without the P2-1 dispatcher.
- **Why it matters.** These are silent data-corruption bugs: couriers lost from the fleet until manual DB repair, cancelled orders dispatched, delivered orders recorded as cancelled (which, once payments exist, means refunds for delivered food).
- **Benefits.** Correctness under any number of API workers; crash-safe operations; a foundation the dispatcher (P2-1) can rely on.
- **Complexity & effort.** Medium · 2–2.5 ew including migration, courier guards, SAVEPOINT refactor and tests (the advisory lock alone is ~1 day and can ship first).
- **Dependencies & risks.** Pairs with P2-9 (Postgres tests) — without real concurrency tests the fix cannot be proven. The second pass's Postgres race harness (200 iterations per scenario, invariant query after each) is the ready-made acceptance test. Risk: more 409s surfaced to clients under contention; document retry semantics.
- **Files.** `app/dispatch.py`, `app/models.py`, new migration `0002_*`, `app/main.py` (409 mapping), `tests/test_assignment.py`.
- **Success metric.** Invariant checker (below) reports zero violations under a 10-minute randomized concurrent load against Postgres; commits per delivery = 1 (plus queue drain handled by dispatcher).
- **How to test.** (a) Deterministic interleaving tests reproducing D1–D3 using two sessions (the probe tests from this audit can be committed as regression tests); (b) multi-threaded stress against Postgres via testcontainers with an **invariant checker** query: no courier `busy` without exactly one active order; no order active without a busy courier; no terminal order changed after terminal timestamp; (c) fault-injection test that raises between steps of `advance_order` and asserts all-or-nothing.

### P1-2. Separate system-owned from client-requestable transitions

- **Current / limitation.** D5. `POST /orders/{id}/status` accepts any `OrderStatus` (`schemas.py:84`) and `advance_order` applies any allowed transition, including `queued → assigned` with no courier.
- **Proposal.** Replace the generic status endpoint with explicit commands, each with its own authorization and payload:
  `POST /orders/{id}/pickup` (courier), `POST /orders/{id}/deliver` (courier, optional proof), `POST /orders/{id}/cancel` (customer/merchant/ops, with `reason`), and ops-only `POST /orders/{id}/reassign`. `pending`, `queued`, `assigned` become system-only. Keep the generic endpoint temporarily with a restricted enum for backward compatibility.
- **Why.** The state machine encodes *which* transitions exist, not *who* may trigger them; the API must encode the latter.
- **Benefits.** Closes an integrity hole; makes authorization (P1-6) expressible per command; self-documenting API.
- **Complexity & effort.** Low · 0.5 ew.
- **Dependencies & risks.** API change; version it under `/v1` (P2-6).
- **Files.** `app/main.py`, `app/schemas.py`, `app/dispatch.py`, `app/state_machine.py`.
- **Success metric.** No code path can produce `status=assigned AND courier_id IS NULL` (add as a DB `CHECK`).
- **How to test.** API tests asserting 422/403 for system-only targets; DB constraint test.

### P1-3. Preserve attribution and add an append-only order event history

- **Current / limitation.** D6: `advance_order` sets `order.courier_id = None` on terminal transitions (`dispatch.py:337`). No history table; `updated_at` is the only temporal data.
- **Proposal.** Stop clearing `orders.courier_id`. Add `order_events(id, order_id, seq, type, from_status, to_status, courier_id, actor, reason, payload JSONB, occurred_at)`, written in the same transaction as every state change. Add per-state timestamps on `orders` (`queued_at`, `assigned_at`, `picked_up_at`, `delivered_at`, `cancelled_at`) for cheap querying.
- **Why.** Every downstream capability — SLA monitoring, courier analytics, ML ETA training, simulation replay, dispute resolution — needs this history. Data not captured now is lost forever.
- **Benefits.** Auditability; analytics; debuggability ("what happened to order X?"); event-sourcing-ready.
- **Complexity & effort.** Low–Medium · 1 ew.
- **Dependencies & risks.** Naturally implemented together with P1-1 and P1-5 (the outbox can be this table). Storage growth — partition by month later.
- **Files.** `app/models.py`, `app/dispatch.py`, migration, new `GET /orders/{id}/events`.
- **Success metric.** 100% of state changes have a matching event row (checked by a nightly reconciliation query); `GET /orders?courier_id=` returns delivered orders.
- **How to test.** Lifecycle tests asserting the exact event sequence; reconciliation query in the invariant checker.

### P1-4. Queue correctness: no head-of-line blocking, no lost wake-ups, no eternal orders

- **Current / limitation.** D7: `process_queue` stops at the first unassignable order (`dispatch.py:266-267`). D8: between `try_assign` failing and `transition(QUEUED)` committing (`dispatch.py:239-241`), a newly free courier runs `process_queue`, which only scans `QUEUED`, so the order waits for the next unrelated event. Orders outside every courier's radius stay `queued` forever.
- **Proposal (short term, before P2-1). *Revised in v2.*** The first-pass proposal ("oldest queued order within the courier's radius") fixes liveness but **not capacity**, and in simulation it made lateness worse in a large city (§3.3). Instead:
  1. **Cost-based drain.** When a courier becomes free, pick the queued order that minimises `travel_minutes(courier → pickup) − α · age_minutes` among orders within radius. Use α ≈ 0.25 as a starting point; tune it in the simulator. When a new courier registers with several orders queued, apply the same rule. In simulation this raised sustainable throughput from 3.3 to 4.9 orders/h/courier and cut mean time-to-assign at 95% load from 55.9 to 4.5 min. It is ~20 lines and needs no solver.
  2. No head-of-line stop: an unassignable order is skipped, never blocks.
  3. Include `pending` orders older than a few seconds in the scan; this rescues orders orphaned by exceptions (D19) as well as lost wake-ups (D8).
  4. Periodic sweep (every N seconds) that retries queued and stale-pending orders **and releases couriers that are `busy` without an active order** (repairs D17/D18 damage).
  5. Configurable `max_queue_age`, after which orders move to a new `UNASSIGNABLE`/`EXPIRED` state with an event and alert. Combine with admission control at intake (P3-9).
- **Why.** A single far-away order halts dispatch for the whole service, and the FIFO drain wastes about a third of fleet capacity under backlog (D22).
- **Benefits.** Correct liveness, and **~+45% sustainable throughput in simulation**; bounded time-in-queue.
- **Complexity & effort.** Medium · 1 ew (largely subsumed by P2-1 later; do the minimal version now).
- **Dependencies & risks.** New terminal state needs product decision (auto-cancel vs. escalate to ops / 3rd-party fleet, see P3-8).
- **Files.** `app/dispatch.py`, `app/state_machine.py`, `app/config.py`.
- **Success metric.** p99 time-in-queue when an eligible courier exists < sweep interval; zero orders older than `max_queue_age` in `queued`; zero `pending` orders older than the sweep interval; simulator throughput at or above the 4.9 orders/h/courier benchmark.
- **How to test.** The reproduced HOL scenario as a regression test; a lost-wake-up interleaving test; the D19 fault-injection case; a time-travel test using an injectable clock; the simulator's capacity scenario as a non-gating CI benchmark.

### P1-5. Transactional outbox and cross-process event delivery

- **Current / limitation.** D10 plus event loss on crash, unbounded subscriber queues, no replay (§3.4).
- **Proposal.** Write events to an `outbox` (or the `order_events` table from P1-3) inside the business transaction. A relay task in each API process listens on Postgres `LISTEN order_events` (a trigger or the writer issues `NOTIFY` with the event id), reads new rows, and fans out to local WebSocket subscribers. Give each event a monotonically increasing sequence; WebSocket clients can reconnect with `?since=<seq>` to replay missed events. Bound per-subscriber queues (`maxsize`), disconnect slow consumers, add ping/pong heartbeats. *Simplified in v2:* because `NOTIFY` is transactional (delivered only on commit), call `pg_notify` inside the business transaction and use `order_events` (P1-3) for replay; no separate outbox table or relay poller is needed until external consumers require at-least-once delivery to third parties (webhooks, P3-4). Also catch `RuntimeError`/`ConnectionClosed` in the WebSocket handler (D42) and wait on both the event queue and `websocket.receive()` so disconnects and shutdown are noticed (D30).
- **Why.** The moment the service runs with `--workers 2` or two replicas, real-time updates become partially silent — a failure no current test can detect.
- **Benefits.** At-least-once, replayable events; horizontal scaling of the API tier; the same outbox later feeds webhooks (P3-4) and analytics.
- **Complexity & effort.** Medium · 1.5 ew.
- **Dependencies & risks.** Postgres-specific (see §3.10-3); keep an in-process fallback for unit tests. `NOTIFY` is at-most-once — the relay must also poll by sequence on reconnect.
- **Files.** `app/events.py`, `app/dispatch.py`, `app/main.py`, migration.
- **Success metric.** With 4 workers, 100% of events reach a WebSocket client connected to any worker; zero events lost across a killed-process test.
- **How to test.** Integration test running two uvicorn processes against Postgres; chaos test killing a process mid-publish and verifying replay via `since`.

### P1-6. Security baseline appropriate for location data

- **Current / limitation.** D9, D15; unauthenticated reads and WebSocket expose customer coordinates (§3.6); single undifferentiated principal; Compose publishes Postgres on `0.0.0.0:5432` with password `dispatch`.
- **Proposal.**
  1. **Fail closed:** refuse to start when auth is disabled unless `DISPATCH_ENV=development`, and treat a set-but-unparseable `DISPATCH_API_KEYS` (`" "`, `","`) as a startup error (D32). Log the auth mode at startup.
  2. **Principals and roles:** replace raw key list with hashed keys (`api_keys` table: hash, principal, role, tenant, created/revoked) or OAuth2/JWT client-credentials; roles `ops`, `merchant`, `courier`, `service`. Keys must be rotatable without restart (today `get_settings` is `lru_cache`d). *v2:* constant-time comparison is low priority; the current frozenset lookup leaks no practical timing signal.
  3. **Authorize reads and the WebSocket:** merchants see their orders, couriers see their assignments, ops see all. **`GET /couriers` must not expose live courier locations to anyone but ops** (D31). Validate `Origin` on `/ws/orders` (D33). Disable `/docs`/`/openapi.json` in production or put them behind auth. Per-order tracking uses unguessable, expiring tokens (P3-4).
  4. **Idempotency done properly:** scope keys by principal; store a SHA-256 fingerprint of the request body; replay with a different body ⇒ `422`; expire keys after 24–72 h; reject keys > 255 chars at the API (today an oversized key reaches the DB, which Postgres would reject with a 500) [CODE].
  5. Rate limiting per principal; request body size limit; security headers; CORS policy explicitly configured.
  6. Data protection: retention policy for completed orders' coordinates (coarsen or delete after N days); avoid logging coordinates; TLS termination documented.
  7. Compose: don't publish the DB port by default; secrets via env file not committed.
- **Why.** Pickup/dropoff points are personal data; today any network client can enumerate them.
- **Benefits.** Least-privilege access; multi-tenant readiness; compliance posture (GDPR/CCPA-style data minimization).
- **Complexity & effort.** Medium · 2 ew (key/role model + authz on every route + idempotency rework).
- **Dependencies & risks.** Needs tenant/merchant entities (P2-4) for full authz; phase it: roles first, tenancy second.
- **Files.** `app/auth.py`, `app/config.py`, `app/main.py`, `app/dispatch.py` (idempotency), `app/models.py`, `docker-compose.yml`.
- **Success metric.** Authz matrix test passes for every route × role; zero unauthenticated endpoints except `/health`, `/ready`, and (network-restricted) `/metrics`.
- **How to test.** Parametrized authz matrix tests; idempotency mismatch test (the reproduced D9 case); `ruff` `S` (bandit) rules and `pip-audit` in CI; OWASP ZAP baseline scan against the Compose stack.

### P1-7. Restore build and CI integrity

- **Current / limitation.** D13 (fresh install cannot run tests), D14 (CI not triggered on `master` pushes), no lockfile, no Postgres in CI, no image build.
- **Proposal.** Set `asyncio_default_fixture_loop_scope = "function"` (immediate fix). Trigger CI on the actual default branch. Adopt a lockfile (`uv lock` / `pip-compile`) and Dependabot/Renovate; delete or generate `requirements.txt`. Add CI jobs: Postgres service container test run, `docker build` + container smoke test, `pip-audit`, coverage threshold, migration up/down/up round-trip.
  *Added in v2:*
  - Install `pytest-timeout` (e.g. 30 s), pass timeouts to `receive_json`, and set `timeout-minutes` on CI jobs, so a missing event fails fast instead of hanging for 6 hours (D48).
  - Isolate tests from the developer's environment (`env_file=None` and clear `DISPATCH_*` in conftest); use `tmp_path` databases.
  - **Fix the tests that don't test what they claim.** Put both couriers inside the radius in `test_nearest_courier_is_chosen`. Add a race-loss test that forces the fallback to the second-nearest courier, FIFO with explicit out-of-order `created_at`, a full route × auth matrix, `try_assign` on an already-assigned order, and validation of every coordinate field. These close the surviving mutants that matter (52% → target ≥80% on `dispatch.py`/`state_machine.py`).
  - CI hygiene: run lint/mypy once rather than in every matrix leg, add a `concurrency` group, and add a scheduled run against the latest dependencies.
- **Why.** Every other improvement relies on CI telling the truth.
- **Complexity & effort.** Low · 2–3 days.
- **Files.** `pyproject.toml`, `.github/workflows/ci.yml`, `requirements.txt`.
- **Success metric.** CI green on fresh runners weekly (scheduled run catches dependency drift); CI runs on every push to `master`; mutation score on the dispatch core ≥80%; no test can hang.
- **How to test.** The CI run itself; a scheduled workflow with an unlocked "latest dependencies" job; re-run the second-pass mutation harness (44 mutants, baseline table in Appendix B).

### P1-8. Runtime resilience and deployment safety (*new in v2*)

- **Current / limitation.**
  - **No database timeouts** (`database.py:26`): a hanging database takes down every pod, health check included (D25).
  - **Pool smaller than the threadpool:** 15 connections for 40 threads, so requests return 500 under modest load (D24). Idle-in-transaction connections pile up (D26).
  - **Unsafe startup:** `create_all` in every worker races on a fresh database (D27), and the bare image crash-loops (D28).
  - **No graceful shutdown:** Compose's `sh` doesn't forward SIGTERM (D29), and one idle WebSocket blocks shutdown indefinitely (D30).
- **Proposal.**
  1. `connect_timeout`, `statement_timeout` and `idle_in_transaction_session_timeout` set as connection options; pool size, overflow and timeout configurable and sized together with the threadpool (or cap the threadpool); keep pool × processes below `max_connections` or add PgBouncer.
  2. Make `/health` an `async def` liveness check with no database access; add `/ready` that checks the database with a short timeout.
  3. Remove `create_all` from non-test startup; run migrations as a one-shot job with an advisory lock in `env.py`.
  4. Dockerfile: refuse SQLite in the image (or provide a writable data dir), add `HEALTHCHECK`, multi-stage build, pinned base digest.
  5. Compose: `exec uvicorn …` or a separate `migrate` service.
  6. Graceful shutdown: push a sentinel to every WebSocket subscriber on lifespan shutdown.
- **Why it matters.** Each of these turns an ordinary event (a slow database, a deploy, a second worker) into an outage.
- **Benefits.** Bounded failure modes, clean rolling deploys, honest health signals.
- **Complexity & effort.** Low–Medium · 3–5 days.
- **Dependencies & risks.** Timeouts must be tuned so legitimate long queries (reports) use a separate role or session setting.
- **Files.** `app/database.py`, `app/main.py`, `app/config.py`, `migrations/env.py`, `Dockerfile`, `docker-compose.yml`.
- **Success metric.** With the database black-holed, `/health` stays fast and `/ready` fails within its timeout; `docker stop` exits 0 in under 2 s with a WebSocket connected; four workers start cleanly on a fresh database; 60 concurrent `POST /orders` produce no pool timeouts.
- **How to test.** Reuse the second pass's fault scripts (black-hole proxy, multi-worker startup, SIGTERM with an idle WebSocket) as CI or nightly jobs.

### P1-9. Hot-path query fixes and indexes (*new in v2*)

- **Current / limitation.** [MEASURED, Postgres, 1M orders, 50k couriers]
  - **End to end:** `create_order` takes 200–254 ms. About 90 ms is two `GROUP BY` metric refreshes and about 130 ms is building ORM objects for 15k available couriers.
  - **Queue pop:** `_pop_next_queued` has no `LIMIT` (D23).
  - **List endpoints:** 45–100 ms sequential scans, plus a `COUNT(*)` of 36–47 ms on every call. Deep `OFFSET` takes 500–766 ms and spills to disk. The mixed sort direction `created_at DESC, id ASC` (`main.py:279`) defeats keyset pagination.
  - **Courier search:** with 300k available couriers it takes 3.8 s median (5.9 s p99).
- **Proposal.** Migration `0002` builds every index `CONCURRENTLY` in an autocommit block (D47):
  - Partial index on `orders (created_at, id) WHERE status='queued'`, plus `.limit(1)` in the queue pop: 32 ms → 0.025 ms.
  - `orders (courier_id, created_at DESC, id)`: 52 ms → 0.025 ms.
  - `orders (status, created_at DESC, id)`: 102 ms → 0.1 ms.
  - `orders (created_at DESC, id)` with a uniform sort direction and keyset pagination: 0.17 ms at any depth.
  - Partial active-status index, with metrics counting only active statuses (terminal states become counters): 76.8 ms → 1.4 ms.
  - GiST KNN on courier location, partial on `status='available'`: 3,806 ms → **1.33 ms** median at 300k couriers. Use `earthdistance` (available today) as a stepping stone to PostGIS, and do the distance ranking in SQL (`ORDER BY … LIMIT k`), never in Python.
  - Drop the default `COUNT(*)` on lists.
- **Why it matters.** These queries are why the pool exhausts (D24). Fixing them removes most of the per-request cost and roughly 95% of the hot-path time.
- **Benefits.** Estimated hot path ~200–250 ms → under 10 ms per order (summed per-query measurements; end-to-end not yet re-measured).
- **Complexity & effort.** Low–Medium · 3–4 days.
- **Dependencies & risks.** Postgres commitment (§3.10-3); keep the Python haversine as the exactness check in tests. KNN chose the same courier as the current code in 65/65 test queries (distances within 0.11%).
- **Files.** `app/dispatch.py`, `app/main.py`, `app/metrics.py`, `migrations/versions/0002_*`.
- **Success metric.** `EXPLAIN` of every hot query shows an index path; `create_order` p99 under 20 ms at 1M orders and 300k couriers.
- **How to test.** `EXPLAIN`-based tests on Postgres; property test that KNN results match exact haversine ranking; a load test repeating the D24 scenario.

### P1-10. Fail-safe configuration and orphan repair (*new in v2*)

- **Current / limitation.** Settings are unvalidated (D38). A bad value makes every assignment fail after the order is committed, orphaning orders in `pending` (D19). Couriers stranded `busy` by past races (D17/D18) are never repaired.
- **Proposal.** `Field(gt=0)` on radius and speed, with validation forced at lifespan startup. A reconciliation job (part of the P1-4 sweep) that detects and repairs invariant violations: busy couriers without an active order, active orders without a courier, `pending` orders older than N seconds. It logs and counts every repair (`invariant_repairs_total{kind}`).
- **Why it matters.** Even after P1-1, data corrupted by the current code (and any future bug) needs a safety net, and the repair counter is the best early-warning signal for concurrency regressions.
- **Complexity & effort.** Low · 2–3 days.
- **Files.** `app/config.py`, `app/dispatch.py`, `app/metrics.py`.
- **Success metric.** `invariant_repairs_total` stays at zero in steady state; startup fails on invalid settings.
- **How to test.** Seed the database with each kind of violation and assert repair; config validation unit tests.

---

## Priority 2 — Significant engineering and functionality improvements

### P2-1. Dedicated dispatcher service (decouple intake from decisioning)

- **Current / limitation.** Dispatch runs in request handlers (§3.2); GPS pings trigger queue processing; global optimization impossible; races inherent.
- **Proposal.** A `dispatcher` process (same codebase, separate entrypoint) that:
  - holds a Postgres **advisory lock** for leader election per zone (one active dispatcher per zone, hot standbys);
  - wakes on outbox notifications (`order_created`, `courier_available`, `courier_moved` debounced) and on a tick (e.g. every 2 s);
  - each tick, loads open orders and eligible couriers for the zone, runs a pluggable `DispatchPolicy` (`propose(orders, couriers, now) -> assignments`), and commits assignments with the P1-1 guarded writes;
  - persists a decision record per assignment (candidates, costs, policy version).
  The API's `POST /orders` persists and returns `pending` (contract change, §3.10-2).
- **Alternatives.** Celery/RQ task per order (keeps per-order greedy, adds broker, races remain) — rejected. Kafka-based stream processor — overkill at this scale. A single-leader tick loop is the simplest design that enables batching.
- **Benefits.** Races eliminated by construction; API latency independent of fleet size; policy becomes swappable and testable offline (P3-7); GPS ingestion becomes cheap.
- **Complexity & effort.** High · 3–4 ew.
- **Dependencies & risks.** P1-1, P1-5. Risk: dispatcher is a single point of failure per zone — mitigate with standby + lock timeout + alert on tick lag. *v2:*
  - **Timing:** this is no longer needed to fix races. The advisory lock in P1-1 does that. Build it when batched matching (P3-1) or readiness timers need periodic ticks.
  - **Lighter option:** `SELECT … FOR UPDATE SKIP LOCKED` workers draining the queue in parallel need no leader election, but cannot do global matching.
  - **Session hygiene (D40):** use a new session per tick, and `populate_existing` on candidate queries.
- **Files.** New `app/dispatcher/`, refactor of `app/dispatch.py`, `app/main.py`, Compose/K8s manifests.
- **Success metric.** p99 `POST /orders` latency independent of courier count; dispatch tick p99 < 500 ms at 5k open orders × 5k couriers; zero invariant violations.
- **How to test.** Policy unit tests with fixed inputs; integration test with two dispatcher instances verifying only the leader acts; failover test killing the leader.

### P2-2. Spatial indexing and candidate generation

- **Current / limitation.** Full scan of all available couriers per assignment, filtered in Python. [MEASURED] `create_order` with no courier in range: 12 ms @ 100 couriers → 61 ms @ 10k, linear. No index on `couriers.status`.
- **Proposal.** *Revised in v2:* skip the bounding-box phase. Measured on Postgres it degrades to 111 ms median at 300k available couriers, while a GiST KNN index stays at 1.3 ms (P1-9). Phase 1 is now part of P1-9: `earthdistance` GiST KNN, with the distance ranking in SQL. Original phases, kept for reference: Phase 1 bounding-box prefilter in SQL (`lat BETWEEN … AND lon BETWEEN …`, adjusting longitude span by `cos(lat)` and handling the antimeridian) plus a composite index `(status, lat, lon)`. Phase 2: PostGIS `geography(Point)` + GiST index with `ST_DWithin` and KNN `<->` ordering, **or** H3 cell ids (resolution ~8–9) indexed as integers with k-ring lookup — H3 is attractive because the same cells serve demand forecasting (P4-2) and zone partitioning (P4-5).
- **Benefits.** Assignment cost becomes O(log n + k); supports 100k+ couriers.
- **Complexity & effort.** Phase 1 Low (2–3 days); Phase 2 Medium (1–1.5 ew).
- **Dependencies & risks.** Postgres commitment (§3.10-3). Bounding-box edge cases near poles/antimeridian need tests.
- **Files.** `app/dispatch.py` (`_nearest_available_courier`), `app/models.py`, migration, `app/geo.py`.
- **Success metric.** Candidate query < 5 ms p99 at 100k couriers.
- **How to test.** Property-based test: prefilter results ⊇ exact haversine-within-radius results for random points (including antimeridian and high latitudes); benchmark in CI (non-gating trend).

### P2-3. Courier liveness, reassignment and failure handling

- **Current / limitation.** D16. No `last_seen_at`; stale couriers remain eligible. No `assigned → queued` (unassign) transition. A busy courier cannot go offline (`update_courier` raises `CourierBusyError`), so a courier who crashes their scooter has no system path — the order stays `assigned` forever unless cancelled.
- **Proposal.** Add `last_location_at`, `last_seen_at` on couriers; exclude couriers with stale location from candidacy. Add transitions `ASSIGNED → QUEUED` (reassign, system/ops) and courier "accept/decline" with an acceptance timeout (offer → accepted, timeout ⇒ re-offer). Allow a busy courier to go offline, which triggers reassignment of not-yet-picked-up orders and an ops alert for picked-up ones. Heartbeat endpoint for courier apps.
  *v2:*
  - **Delivery position:** on `DELIVERED`, set the courier's position to the dropoff point (or require a fresh fix before the next assignment). Stale positions add ~75% more empty driving per order in simulation (D36).
  - **Multi-order offers from day one:** design `offers` to hold N orders, accepted all-or-nothing, with an expiry and a decision record. Replace the scalar `current_order_id` with a courier ↔ route relationship now, so P3-2 batching does not force a redesign.
- **Benefits.** Removes stuck orders; models how real fleets operate (offers can be declined).
- **Complexity & effort.** Medium · 1.5–2 ew.
- **Dependencies & risks.** P1-1, P1-2; product decisions on decline penalties.
- **Files.** `app/state_machine.py`, `app/dispatch.py`, `app/models.py`, `app/schemas.py`, `app/main.py`.
- **Success metric.** Zero orders in `assigned` longer than acceptance-timeout without acceptance; reassignment latency p95 < 30 s.
- **How to test.** Clock-injected tests for timeouts; state-machine property tests including new transitions.

### P2-4. Richer domain model

- **Current / limitation.** Orders are four floats; couriers are a name and a point (§1.4).
- **Proposal.** Introduce `tenants`/`merchants`, `customers` (minimal, PII-isolated), structured addresses with geocoded points, `ready_at` (food prep), `deliver_by` / time windows, priority, size/weight, special handling; couriers get `vehicle_type`, `capacity`, `zone_id`, shift windows. Cancellation reasons enum. Store external references (`merchant_order_ref`).
  *v2:*
  - **Decide the vertical first:** food or parcel (§3.10-8).
  - **Arrival states and events:** add `ARRIVED_PICKUP` and `ARRIVED_DROPOFF`. Merchant wait time is a major cost, and inferring actual prep time (needed to predict `ready_at`) depends on these.
  - **`scheduled_for`** for future orders.
  - **Service areas** (polygons).
  - **Offline-tolerant courier commands (D50):** a client `occurred_at`, a per-command dedupe key, and tolerance for late or reordered events where the state machine allows it.
- **Why.** Every intelligent dispatch feature (P3) needs deadlines, readiness and capacity as inputs.
- **Complexity & effort.** Medium · 2 ew (schema + API + validation), more if geocoding is integrated (P2-5).
- **Dependencies & risks.** Breaking API changes → `/v1` (P2-6). PII separation needed for P1-6 retention.
- **Files.** `app/models.py`, `app/schemas.py`, migrations, `app/main.py`.
- **Success metric.** Dispatch policies can consume deadlines/readiness/capacity; zero PII fields in logs.
- **How to test.** Schema validation tests; migration tests with backfill.

### P2-5. Routing and ETA provider abstraction

- **Current / limitation.** ETA = straight-line courier→pickup distance ÷ 30 km/h (`geo.py:25`, `dispatch.py:173`); the delivery leg and food readiness are ignored; the field name `eta_minutes` does not say ETA *to what*.
- **Proposal.** `RoutingProvider` interface (`travel_time(matrix of origins × destinations, mode, departure_time)`) with implementations: haversine (current, fallback), self-hosted OSRM or Valhalla (cheap, no per-call cost, good for matrices), and a commercial API adapter if traffic-aware ETAs are needed. Circuit breaker + timeout + fallback to haversine-with-detour-factor when the provider is down. Cache matrices by H3 cell pair and time bucket. Expose `eta_pickup_at`, `eta_dropoff_at`, and confidence.
- **Benefits.** Materially better assignment quality and customer-facing ETAs; resilience to provider outages.
- **Complexity & effort.** Medium · 2 ew (+ ops for OSRM/Valhalla).
- **Dependencies & risks.** Provider costs/latency; must never block dispatch — the fallback is mandatory.
- **Files.** `app/geo.py` → `app/routing/`, `app/dispatch.py`, `app/schemas.py`.
- **Success metric.** Mean absolute ETA error vs. actual delivery time (needs P1-3 data); dispatch tick unaffected by provider outage.
- **How to test.** Contract tests per provider; fault-injection tests (timeout/5xx ⇒ fallback); offline ETA-accuracy evaluation on recorded deliveries.

### P2-6. API design: versioning, errors, pagination, concurrency control

- **Current / limitation.** Unversioned paths; error bodies are `{"detail": str}` with inconsistent semantics (Pydantic 422s have a different shape); offset pagination with `COUNT(*)` on every list call (`main.py:190`, `main.py:274`); `ErrorResponse` schema unused; no optimistic concurrency for clients; status changes via a generic endpoint (P1-2).
- **Proposal.** `/v1` prefix; RFC 9457 `application/problem+json` errors with stable `type` codes; cursor pagination on `(created_at, id)`; `ETag`/`If-Match` using the `version` column from P1-1; document all error responses in OpenAPI; `202 Accepted` + `Location` for async dispatch; webhooks spec (P3-4).
- **Complexity & effort.** Medium · 1–1.5 ew.
- **Files.** `app/main.py` (consider splitting into routers), `app/schemas.py`.
- **Success metric.** Generated OpenAPI passes a linter (Spectral); client SDK generation succeeds; no list endpoint issues `COUNT(*)` by default.
- **How to test.** Schemathesis property-based API fuzzing against the OpenAPI spec (also catches 500s like the oversized idempotency key).

### P2-7. Observability that answers operational questions

- **Current / limitation.** §3.7: per-change `GROUP BY` for a gauge [MEASURED 4.4 ms at 100k orders, linear]; per-process counters; no business SLOs; error path unlogged (D11); no readiness probe; no tracing.
- **Proposal.** Custom Prometheus collector computing `orders_by_status` at scrape time (or from outbox-maintained counters); `prometheus_client` multiprocess mode or OpenTelemetry metrics; new metrics: `time_to_assign_seconds`, `time_in_queue_seconds`, `assignment_distance_km`, `courier_utilization`, `on_time_ratio`, `dispatch_tick_lag_seconds`, `outbox_lag_seconds`; OpenTelemetry tracing (FastAPI + SQLAlchemy instrumentation); fix middleware with `try/finally` and log 500s with exception; `/ready` checks DB and outbox relay; persisted dispatch decision records; SLOs and alert rules shipped in-repo.
- **Complexity & effort.** Medium · 1.5 ew.
- **Files.** `app/metrics.py`, `app/main.py`, `app/logging_config.py`, `app/dispatch.py`, new `ops/alerts.yml`, `ops/dashboards/`.
- **Success metric.** Every alert maps to a runbook; time-to-diagnose an incident from logs+traces < 10 min in a game day.
- **How to test.** Unit tests for collector output; the D11 reproduction as a regression test; alert rule unit tests (`promtool test rules`).

### P2-8. Restructure the codebase around clear boundaries

- **Current / limitation.** §3.8: `DispatchService` mixes domain, persistence, transactions and side effects; courier creation bypasses the service; import-time engine.
- **Proposal.** *Scaled down in v2:* a four-package hexagonal layout is heavy for ~570 statements. Start with:
  1. a pure `assign(orders, couriers, settings, now) -> Decision` policy function (what the simulator and the dispatcher need);
  2. a `UnitOfWork` context manager;
  3. an app factory `create_app(settings)` with the engine created in lifespan, and an injectable `Clock`;
  4. FastAPI routers per resource;
  5. removal of dead code (D51).

  Grow into `domain/` / `application/` / `adapters/` / `api/` (domain: state machine, policies and value objects, with no SQLAlchemy) only as P3 features arrive, and add `import-linter` once a `domain` package exists.
- **Why now (and not earlier).** The dispatcher (P2-1), policies (P3-1) and simulator (P3-7) must run the same domain code without FastAPI or a database. That is the concrete motivation; restructuring for its own sake is not recommended.
- **Complexity & effort.** Medium · 1.5–2 ew, done incrementally alongside P1-1/P2-1.
- **Files.** All of `app/`.
- **Success metric.** Domain and policy packages import nothing from FastAPI/SQLAlchemy (enforced by `import-linter` in CI); simulator runs policies in-memory.
- **How to test.** Existing tests keep passing during migration; architecture tests via `import-linter` contracts.

### P2-9. Test architecture that can catch the real bugs

- **Current / limitation.** §1.5: 97% line coverage but only a 52% mutation score. Missing oracles (assertions) are the bigger gap than the backend; the suite already passes on Postgres. No interleaving tests, no Postgres CI job, no load tests. Tests run on the `create_all` schema, not the migrated one. *v2:* the fix is test oracles plus a Postgres job (~8 s): run `alembic upgrade head` once per session and `TRUNCATE` per test.
- **Proposal.** (1) Postgres via testcontainers for integration tests; SQLite (or in-memory fakes) only for pure domain tests. (2) Hypothesis **stateful** tests driving random sequences of commands (create order, register courier, move, pickup, deliver, cancel, go offline) against the service, checking global invariants after every step. (3) Deterministic interleaving tests for each known race (commit this audit's probes). (4) Concurrency soak test: N threads/processes of random commands + invariant checker. (5) Load tests (Locust/k6) with SLO assertions. (6) Migration round-trip tests. (7) Mutation testing (mutmut) on `state_machine` and dispatch policies, non-gating.
- **Complexity & effort.** Medium · 2 ew, ongoing.
- **Files.** `tests/`, `.github/workflows/ci.yml`, new `loadtest/`.
- **Success metric.** Each defect D1–D16 has a failing-before/passing-after regression test; soak test with 0 invariant violations is a required CI job (short version) and a nightly job (long version).
- **How to test.** Verify the new tests fail on the current `master` (they should, for D1–D9).

### P2-10. Schema hygiene and data integrity

- **Current / limitation.** §1.4 and D12: missing indexes, no `CHECK` constraints, non-FK `current_order_id`, naive timestamps on SQLite, no `updated_at` on couriers, floats for coordinates without constraints.
- **Proposal.** Indexes on `orders(courier_id)`, `orders(status, created_at)` (queue scan), `couriers(status)` (until P2-2). `CHECK` constraints on status values and coordinate ranges. Either FK `current_order_id` or remove it and derive courier load from orders (preferred: one source of truth, required anyway for capacity > 1). Store and return timestamps as UTC with explicit offset on all backends (custom `TypeDecorator` or Postgres-only). `updated_at` + `version` on couriers.
- **Complexity & effort.** Low · 3–4 days.
- **Files.** `app/models.py`, migrations, `app/schemas.py`.
- **Success metric.** `EXPLAIN` of every hot query uses an index; API timestamps always carry `+00:00`.
- **How to test.** Migration tests; an `EXPLAIN`-based test on Postgres for the hot queries; the D12 regression test.

### P2-11. Production packaging and deployment

- **Current / limitation.** Single-stage image, no `HEALTHCHECK`, default `CMD` silently uses SQLite with `create_all` (§3.9); migrations run in the app container command (`docker-compose.yml`) — with multiple replicas, every replica races to migrate.
- **Proposal.** Multi-stage build with locked dependencies; separate one-shot migration job; `HEALTHCHECK`; refuse SQLite when `DISPATCH_ENV=production`; uvicorn/gunicorn worker config; Kubernetes manifests or Helm chart (API, dispatcher, migration job); graceful shutdown draining WebSockets; image scanning (Trivy) in CI.
- **Complexity & effort.** Medium · 1–1.5 ew.
- **Files.** `Dockerfile`, `docker-compose.yml`, new `deploy/`.
- **Success metric.** Zero-downtime rolling deploy verified in staging; image has no critical CVEs.
- **How to test.** CI container smoke test; staging deploy rehearsal.

### P2-12. Algorithmic-management compliance and explainable dispatch (*new in v2; moved up from §6.4 / P4-3*)

- **Current / limitation.** The system automatically decides which worker gets which job, keeps no record of why, stores courier location even while offline (D45), and exposes live courier locations publicly (D31). Nothing supports transparency, human review or data minimisation.
- **Context (requires legal review).** The EU Platform Work Directive (Directive (EU) 2024/2831) had a transposition deadline of 2 December 2026. Its obligations include:
  - informing workers about automated monitoring and decision-making systems;
  - human oversight of those systems, with no solely-automated significant decisions and explanations for decisions such as suspensions;
  - data-protection impact assessments;
  - no processing of personal data while the worker is not offering or performing platform work.

  Spain's "Rider Law" already requires disclosing algorithm parameters to worker representatives. In 2021 an Italian court ruled a delivery platform's rider-ranking algorithm discriminatory because it did not distinguish legally protected absences. Each member state's transposition status was not verified in this audit.
- **Proposal.**
  1. A persisted **decision record** per assignment: candidates, costs and policy version.
  2. A courier-facing "why did I get / not get this offer" API.
  3. A human-review and appeal workflow for any automated action affecting a courier.
  4. Policy parameters versioned in a form that can be disclosed.
  5. Location minimisation: reject or drop location while `offline`; set retention limits on location history; access to live location restricted to ops.
  6. Never penalise acceptance or decline rates without reason codes and human review.
- **Why it matters.** In the EU this is a legal requirement for any deployment that dispatches platform workers. Elsewhere it is still the basis of courier trust and of debugging the dispatcher.
- **Benefits.** Compliance by design; explainability that also feeds the simulator and ops console.
- **Complexity & effort.** Medium · 2 ew for decision records and the explanation API; human-review tooling is part of P3-6.
- **Dependencies & risks.** P1-3, P1-6, P2-3. Requires legal input per jurisdiction.
- **Files.** `app/dispatch.py`, new `assignment_decisions` table, `app/main.py`, `app/schemas.py`.
- **Success metric.** 100% of assignments have a decision record; zero courier location rows written while offline; a review is possible for any automated courier-affecting action.
- **How to test.** Decision-record completeness checks in the invariant checker; API tests asserting location is dropped while offline; authz tests on location endpoints.

### P2-13. Quote, serviceability and admission control (*new in v2*)

- **Current / limitation.** `POST /orders` accepts any coordinates anywhere and queues orders it can never serve. At ~100% load the current policy left 7–11% of orders **never assigned** [MEASURED, simulation]. There is no service area, no quote, and no admission control.
- **Proposal.**
  1. `POST /v1/quotes` returns a fee, a predicted pickup and dropoff time, and an expiry, or a "not serviceable" reason. `POST /v1/orders` consumes a `quote_id`. This is the pattern used by the major delivery-as-a-service APIs.
  2. Service-area polygons per zone.
  3. Admission control: refuse or redirect at intake (to overflow, P3-8) when the predicted delivery time exceeds the SLA.
- **Why it matters.** It prevents the system from accepting orders it will fail, and gives clients an honest ETA before they commit.
- **Complexity & effort.** Medium · 1.5 ew.
- **Dependencies & risks.** P2-4 (service areas), P2-5 (ETA). The quote is only as good as the ETA.
- **Files.** New quotes model and router; `app/dispatch.py`.
- **Success metric.** Zero accepted orders expire unassigned; quoted vs actual delivery time error tracked.
- **How to test.** API tests for out-of-area and over-SLA requests; simulator scenario at overload comparing with and without admission control.

---

## Priority 3 — Advanced capabilities and product enhancements

### P3-1. Batched, cost-based assignment (replace greedy nearest)

- **Current / limitation.** Greedy one-order-at-a-time nearest-courier (§3.3).
- **Proposal.** In each dispatcher tick (P2-1), build a cost matrix over open orders × candidate couriers (from P2-2) and solve a min-cost bipartite matching (`scipy.optimize.linear_sum_assignment` is sufficient up to a few thousand per zone). Cost = routed time to pickup (P2-5) − slack until `ready_at` (don't arrive early) + lateness penalty vs. `deliver_by` + order-age weight (fairness to waiting customers) + workload/fairness term across couriers. Optionally hold assignments for a short "batching window" when the cost improvement from waiting exceeds a threshold. Policy versioned; decision records persisted.
- **Why.** The code path is small once P2-1 and P2-2 exist. *Corrected in v2:* the first pass called this "the single largest quality lever". Simulation shows the cost-based drain rule (P1-4) captures ~95% of the backlog gain. Batched matching's distinctive value is **worst-case wait control** (age term) and **readiness-aware timing** (just-in-time with prep times: at 95% load, orders over 45 min drop from 84% to 0.1%). Build it for those reasons, after P1-4 and P2-4's `ready_at`.
- **Benefits.** Lower total travel time and lateness; better courier utilization; explainable via stored costs.
- **Complexity & effort.** Medium · 2 ew (policy) + tuning.
- **Dependencies & risks.** P2-1, P2-2, P2-4, P2-5; P3-7 required to tune weights safely. Risk: poorly tuned weights worse than greedy → ship in shadow mode first.
- **Files.** `app/dispatcher/policies/`.
- **Success metric.** In simulation and then A/B: ↓ mean courier→pickup time, ↓ p90 lateness, ↑ orders/courier-hour vs. greedy baseline.
- **How to test.** Unit tests on crafted scenarios where greedy is known to be suboptimal; simulation benchmarks (P3-7); shadow-mode comparison in production.

### P3-2. Multi-order batching and route sequencing

- **Current / limitation.** One courier ⇔ one order (scalar `current_order_id`, partial unique index from P1-1).
- **Proposal.** Courier `capacity`; a courier "route" (ordered list of pickup/dropoff stops) as a first-class entity. Insertion heuristic: for each new order, evaluate inserting its pickup and dropoff into each candidate courier's existing route, respecting precedence (pickup before dropoff), capacity, and time windows; pick minimum marginal cost. Periodic re-optimization of unpicked stops with OR-Tools (pickup-and-delivery problem with time windows) under a time budget.
- **Benefits.** Typically the largest efficiency gain in food/parcel delivery (multiple orders from the same restaurant or along a corridor).
- **Complexity & effort.** High · 4–6 ew if built in-house. *v2, build vs buy:* VROOM (open source, BSD-2) solves pickup-and-delivery with time windows in milliseconds on top of an OSRM/Valhalla matrix and has Python bindings. Integrating it cuts this to ~2 ew of integration work. Keep the OR-Tools pickup-and-delivery API for offline re-optimisation if needed.
- **Dependencies & risks.** P3-1, P2-4, P2-5; changes the invariant model (§3.10-1). Risk: customer-perceived delays for the second order in a batch — constrain with max detour per order.
- **Files.** New `routes`/`route_stops` tables, policies, courier API.
- **Success metric.** ↑ orders per courier-hour with on-time rate not worse than baseline (in simulation first).
- **How to test.** Constraint-satisfaction property tests (precedence, capacity, windows never violated); simulation.

### P3-3. Real-time courier tracking pipeline

- **Current / limitation.** Location is a single overwritable lat/lon via `PATCH /couriers/{id}`, which also triggers dispatch work.
- **Proposal.** Dedicated high-throughput ingestion endpoint (batching, WebSocket or HTTP/2 stream from courier apps); write latest position to a hot store (Postgres unlogged table or Redis) and history to a time-series table (TimescaleDB/partitioned Postgres) with retention; debounce dispatch triggers; per-order live tracking stream for authorized viewers; optional map-matching later.
- **Benefits.** Accurate candidate locations; customer tracking; data for ETA ML and analytics.
- **Complexity & effort.** Medium–High · 2–3 ew.
- **Dependencies & risks.** P1-6 (privacy: courier location is also personal data — restrict to on-shift, retention limits).
- **Success metric.** Ingest 10k pings/s with p99 < 50 ms; tracking latency to viewers < 2 s.
- **How to test.** Load tests; retention-job tests.

### P3-4. Customer and merchant notifications, tracking links and webhooks

- **Current / limitation.** The only outbound channel is an unauthenticated global WebSocket.
- **Proposal.** Webhooks for merchants/integrators driven by the outbox: HMAC-signed payloads, retries with exponential backoff and jitter, dead-letter queue, replay UI/API. Customer tracking page via signed, expiring tracking tokens. Notification adapter (SMS/push/email) with provider failover, triggered by policy (assigned, nearby, delayed, delivered).
- **Complexity & effort.** Medium · 2–3 ew.
- **Dependencies & risks.** P1-5, P1-6. Provider outages must not affect dispatch — strictly asynchronous.
- **Success metric.** Webhook delivery success > 99.9% within 5 min; zero dispatch impact during provider outage (chaos test).
- **How to test.** Webhook receiver test harness; signature verification tests; fault injection.

### P3-5. Exception detection and automated recovery

- **Current / limitation.** No timers, no detection of stuck/late orders, no failed-delivery state.
- **Proposal.** A rules engine on the event stream with SLA timers: not accepted within X ⇒ reassign; courier stationary for Y while assigned ⇒ ping then reassign; predicted lateness (ETA vs. `deliver_by`) ⇒ notify customer and ops, consider swap; delivery attempt failed ⇒ new states `DELIVERY_FAILED → RETURNING → RETURNED` or reschedule. Every automated action is an event with the rule id.
- **Benefits.** Fewer manual interventions; faster recovery; measurable exception rates.
- **Complexity & effort.** Medium · 2–3 ew.
- **Dependencies & risks.** P1-3, P2-3, P3-3. Risk: automation thrash (reassigning repeatedly) — add hysteresis and caps.
- **Success metric.** ↓ orders requiring manual ops action; ↓ mean time-to-recovery for stuck orders.
- **How to test.** Clock-injected scenario tests; simulation with injected failures.

### P3-6. Operations console

- **Current / limitation.** No frontend at all; ops can only use curl and Swagger.
- **Proposal.** Web console: live map (couriers, orders, zones), queue with age/SLA risk, order timeline (from `order_events`), manual reassign/cancel with reasons, courier status, exception inbox (P3-5), decision explanations (why this courier). Built on the `/v1` API and the authorized WebSocket.
- **Complexity & effort.** High · 4–6 ew (frontend skill set).
- **Dependencies & risks.** P1-3, P1-5, P1-6, P2-6.
- **Success metric.** Ops task completion time; % of interventions done in-console vs. DB access (target 100%).
- **How to test.** Playwright end-to-end tests against the Compose stack.

### P3-7. Simulation and replay environment

- **Current / limitation.** No way to evaluate a dispatch change except in production.
- **Proposal.** A discrete-event simulator that runs the *real* domain and `DispatchPolicy` code (enabled by P2-8) against synthetic or recorded scenarios: order arrival processes, prep times, courier shifts and movement (straight-line or routed), declines and failures. Outputs KPIs (time-to-assign, lateness distribution, courier utilization, distance per order, fairness). Replay mode re-runs a historical day from `order_events` under a candidate policy. Run as a CI benchmark on a fixed scenario suite to catch dispatch-quality regressions.
- **Why this is the keystone.** It turns dispatch from guesswork into engineering: every P3/P4 intelligence feature is tuned and gated here, and it is a differentiator few small dispatch systems have.
- **Complexity & effort.** *Revised in v2:* Low–Medium. A working v0 already exists from this audit. It is ~330 lines of pure Python with a Hungarian solver, validated decision-for-decision against the real `DispatchService` (1,181/1,181 assignments), and it produced the results in §3.3. Productising it (scenario files, KPIs in CI, a policy interface shared with the app) is ~1–1.5 ew, not 3–4, and does not need P2-8 first. Replay against real history still needs P1-3.
- **Dependencies & risks.** P1-3 (history for replay and calibration). Risk: sim-to-real gap. *v2:* ship a shadow-mode decision log (P2-12 decision records) as soon as possible, so the simulator can be calibrated against real decisions and outcomes.
- **Success metric.** Simulator KPIs predict production A/B direction correctly; CI benchmark catches injected regressions.
- **How to test.** Determinism tests (same seed ⇒ same KPIs); sanity scenarios with known optimal answers.

### P3-8. Overflow to external fleets and integrations

- **Current / limitation.** An unassignable order stays queued forever (D7/P1-4).
- **Proposal.** `FleetProvider` adapter interface for handing orders to third-party delivery networks when internal capacity is exhausted or SLA risk is high, with quote → book → track → cancel lifecycle and reconciliation; merchant/POS integration adapters for order intake.
- **Complexity & effort.** High per provider (2–3 ew each).
- **Dependencies & risks.** P1-4 expiry state, P3-4 webhooks, contracts with providers; payment/settlement implications.
- **Success metric.** ↓ orders expired unassigned; cost per overflow delivery tracked.
- **How to test.** Provider sandbox contract tests; fault-injection for provider downtime.

### P3-9. Delivery completion flows: proof of delivery, failed delivery, returns, scheduled orders (*new in v2*)

- **Current / limitation.** `DELIVERED` is a bare status with no evidence. There is no failure or return path, and no scheduled orders (every order dispatches inside the `POST`).
- **Proposal.**
  - **Proof of delivery:** a `delivery_proofs` table (photo in object storage, PIN verified against a code sent to the customer, signature, barcode scan) chosen per order via `dropoff_options`.
  - **Failure and returns:** `DELIVERY_FAILED → RETURNING → RETURNED`, or redelivery, with reason codes and a return-to-merchant stop.
  - **Scheduled orders:** `scheduled_for`, with the dispatcher releasing the order at `ready_at − travel time`.
- **Why it matters.** These are standard in delivery-as-a-service APIs (table stakes for parcel; proof of delivery also for high-value food), and they resolve disputes.
- **Complexity & effort.** Medium · 2–3 ew.
- **Dependencies & risks.** P1-3, P2-4, P2-1 (timers); storage and PII retention for photos (P2-12).
- **Success metric.** Dispute rate; share of deliveries with proof; failed-delivery recovery time.
- **How to test.** State-machine property tests including the new states; API tests for PIN verification.

### P3-10. Courier offers with up-front pay and settlement touchpoints (*new in v2*)

- **Current / limitation.** Assignment is imposed, with no offer, no pay information and no ledger. Contact between courier and customer is not modelled.
- **Proposal.** Offers (from P2-3) carry up-front estimated pay and the stop list. A per-order ledger records fee, courier pay, tips and cash-on-delivery reconciliation; payouts go through a payments provider (buy, don't build). Customer and courier contact uses masked proxy numbers (buy).
- **Why it matters.** Up-front pay is central to courier trust and to the transparency duties in P2-12.
- **Complexity & effort.** Medium · 2–3 ew plus provider integration.
- **Dependencies & risks.** P2-3, P2-12; financial correctness needs its own reconciliation tests.
- **Success metric.** Offer acceptance rate; zero ledger reconciliation mismatches.
- **How to test.** Ledger property tests (sums balance); provider sandbox contract tests.

---

## Priority 4 — Longer-term and experimental

### P4-1. Learned ETA prediction
Train gradient-boosted models (start simple: LightGBM) on recorded legs from `order_events` + location history: features such as H3 origin/destination, hour-of-week, weather, merchant prep-time history, courier vehicle. Serve behind the `RoutingProvider`/ETA interface with the routed ETA as a feature and fallback. **Prereqs:** P1-3, P3-3, months of data. **Measure:** MAE and p90 error vs. routed baseline; calibration of prediction intervals. **Test:** offline backtests on time-split data; shadow mode. **Effort:** 3–5 ew + data pipeline. **Risk:** drift; monitor error continuously.

### P4-2. Demand forecasting and proactive courier positioning
Forecast orders per H3 cell per 15-minute bucket (seasonal baselines first, then gradient boosting); recommend courier repositioning and shift staffing; feed forecasts into P3-1 cost (avoid pulling the last courier out of a cell about to spike). **Prereqs:** P1-3, P2-2 (H3), P3-7 to validate. **Measure:** forecast WAPE; ↓ time-to-assign in peak periods in simulation, then A/B. **Effort:** 4–6 ew. **Risk:** couriers ignoring recommendations — treat as incentives/product problem.

### P4-3. Courier performance analytics and fairness-aware dispatch
Per-courier metrics (acceptance rate, on-time rate, idle time, earnings per hour) and fairness constraints in the cost function (variance of opportunity across couriers). *v2:* the compliance and transparency parts of this item moved to P2-12; what remains here is the analytics product. **Prereqs:** P1-3, P3-1, P2-12. **Caution:** performance analytics on workers carry legal and ethical implications (labour regulations on algorithmic management vary by jurisdiction); require transparency to couriers, appeal paths and legal review before using metrics to penalize. **Effort:** 2–3 ew.

### P4-4. Policy experimentation platform
Shadow-mode policies (compute but don't apply decisions), zone- or time-sliced A/B tests of dispatch policies with switchback designs (network effects make per-order randomization invalid in dispatch), automated KPI comparison. **Prereqs:** P2-1, P3-1, P3-7. **Effort:** 2–3 ew.

### P4-5. Multi-tenant, multi-region scale-out
Tenant isolation (row-level security in Postgres), zone-partitioned dispatchers (one leader per zone/city, P2-1), regional deployments with data residency. Shard by city when a single Postgres primary becomes the bottleneck. **Prereqs:** P1-6, P2-1. **Effort:** High (6+ ew). **Trigger:** only when a single region/instance limit is actually approached.

### P4-6. Reinforcement-learning dispatch (experimental, likely not worth it)
Listed because it is frequently proposed. Matching + well-tuned cost functions + forecasting (P3-1, P4-2) capture most of the value; RL adds training infrastructure, opacity and safety risk. Consider only as a research track inside the simulator (P3-7), never directly in production, and only after P4-4 exists to evaluate it honestly. *Refined in v2:* the credible form is **learned tuning of a transparent optimizer's objective weights** (e.g. speed vs batching vs age), evaluated by switchback experiments, not end-to-end learned dispatch. Industry write-ups describe this approach; the source found was a preprint and was not verified. It also fits the explainability duties in P2-12.

### P4-7. Geospatial keys for analytics (*clarified in v2*)
PostGIS (or `earthdistance`) KNN for exact candidate search (P1-9) and H3 cell ids as analytics, forecasting and pricing keys are complementary, not alternatives. Don't approximate the dispatch radius with H3 k-rings.

---

## 5. Scaling analysis: what happens at 10× and 100×

Baseline assumptions: a city with ~500 active couriers and ~5k orders/day.

| Resource | Today | 10× (5k couriers, 50k orders/day, ~3 GPS pings/s/courier would be 15k req/s) | 100× |
|---|---|---|---|
| Courier GPS pings via `PATCH /couriers` | Each ping = 3+ statements and a queue drain when available | **First thing to break**: write amplification + dispatch work per ping; SQLite impossible, Postgres row churn on `couriers` | Requires P3-3 ingestion pipeline |
| Candidate search | O(available couriers) rows loaded per assignment [MEASURED 61 ms @ 10k] | Hundreds of ms per assignment under load; holds DB connections | Requires P2-2 |
| `refresh_metrics` | `GROUP BY` over all orders after every change [MEASURED 4.4 ms @ 100k rows, linear] | Millions of rows in months ⇒ tens of ms × 3 per order step, on the hot path | Must move to scrape-time/outbox counters (P2-7) |
| List endpoints | `COUNT(*)` + offset on every call | Slow deep pages; full counts | Cursor pagination (P2-6) |
| Concurrency correctness | Already incorrect with >1 concurrent request (D1–D3) | Frequent invariant violations | P1-1 + P2-1 mandatory |
| Events | Single process only (D10) | Multi-worker needed ⇒ lost events | P1-5 |
| DB connections | Sync handlers hold a connection for the whole request including dispatch | Pool exhaustion (FastAPI threadpool default 40 threads) | Shorter transactions, dispatcher, PgBouncer |
| Orders table growth | Unbounded, no partitioning, no retention | Fine to ~10⁷ rows with indexes | Partition by month; archive; retention (P1-6) |

**Postgres measurements from the second pass (*v2*)** replace the SQLite estimates above:
- **Already at moderate scale** (1M orders, 50k couriers), `create_order` takes 200–254 ms end to end.
- **Concurrency is the first wall:** 60 concurrent order creations against 300k available couriers already exhaust the connection pool, giving 26 × 500 and a median latency of 39.5 s (D24). Building ORM objects for thousands of couriers holds the GIL and a connection at the same time.
- **Larger fleets:** courier search at 300k available couriers takes 3.8 s median without a KNN index.

*Corrected in v2:* the first pass said "sync handlers hold a connection for the whole request". In fact the session releases its connection at each commit. The real problem is the pool/threadpool mismatch combined with slow Python-side work while a connection is checked out. P1-8 and P1-9 together move the first wall by roughly two orders of magnitude (estimated, from summed per-query measurements).

---

## 6. Final assessment

### 6.1 The 10 highest-value improvements

*Revised in v2.*

1. **P1-1 Atomic, guarded state changes + advisory-lock single writer.** Fixes five corruption races reproduced at ~100% on Postgres (D1–D3, D17 fleet deadlock, D18), the crash window and the success-reported-as-500 case. The advisory lock is a one-day first step.
2. **P1-4 Cost-based queue drain + sweep.** About 20 lines, and **+48% sustainable fleet throughput** in a simulation validated against the real code. It also fixes head-of-line blocking and orphaned `pending` orders. Best value-to-effort in the document.
3. **P1-9 Hot-path query fixes.** A missing `LIMIT`, missing indexes and Python-side courier scans: ~200 ms per order today, estimated under 10 ms after. Prevents pool exhaustion.
4. **P1-8 Runtime resilience.** Timeouts, pool sizing, real readiness, safe startup and shutdown. Today a hanging database or a deploy is an outage.
5. **P1-3 Preserve attribution + order event history.** Cheap now, impossible to backfill; fuels compliance, analytics, ML, simulation and audit.
6. **P1-6 Security baseline.** Customer drop-off points *and live courier locations* are world-readable; misconfiguration silently disables auth.
7. **P1-7 + P2-9 Truthful tests and CI.** A 52% mutation score: the core "nearest courier" rule is untested, CI doesn't run on `master`, and a missing event hangs CI.
8. **P2-12 Explainable, compliant dispatch.** Decision records, courier explanations, human review and location minimisation. Required in the EU; a differentiator elsewhere.
9. **P3-7 Simulator (v0 exists) + P3-1 readiness-aware batched matching.** Productise the audit's simulator; then readiness-aware matching, which in simulation cut orders over 45 min from 84% to 0.1% under heavy load with prep times.
10. **P1-5 Transactional NOTIFY + event history.** Real-time correctness across workers (D10 reproduced: 4/80 events delivered), simpler than an outbox relay.

Moved out of the top 10 compared with v1: **P2-1 dedicated dispatcher.** It is still the target architecture, but no longer needed to fix races (the advisory lock is), so it is built when batching needs ticks.

### 6.2 The three most significant architectural opportunities

1. **Single-writer dispatcher fed by a transactional outbox.** Turns the system from "every request races to make decisions" into "requests record intent; one leader per zone decides". Correctness, scalability and intelligence all improve together. *v2:* reach it in two steps. First a per-zone advisory lock inside the request path, which gives the single-writer guarantee in a day. Then the separate dispatcher process, when periodic batched matching needs it.
2. **Event history as the system's backbone.** An append-only `order_events` stream (written transactionally, relayed via outbox) simultaneously provides auditability, real-time fan-out, webhooks, analytics, ML training data and simulator replay.
3. **A pure, pluggable dispatch-policy core shared by production and simulation.** Separating policy from persistence lets the same code run in the dispatcher, in a simulator, in shadow mode and in A/B tests — the prerequisite for any credible "intelligent dispatch" claim.

### 6.3 The biggest weaknesses in the current implementation

1. **Concurrency correctness is asserted but not achieved.** The README promises no double-assignment; three reproduced races violate the order-side invariants, and the SQLite-only test suite cannot detect them.
2. **Business operations are split across multiple commits** with side effects interleaved — not crash-safe.
3. **History is destroyed rather than recorded** (`courier_id` cleared, no events).
4. **Customer location data is unauthenticated by default**, on REST and on a global WebSocket firehose.
5. **The dispatch policy is minimal** (greedy, straight-line, no deadlines, freshness or capacity) and is embedded in request handlers, so it cannot evolve independently.
6. **Single-process assumptions** (in-process event bus, per-process metrics) that fail silently when scaled out.
7. *v2:* **A queue-drain rule that wastes about a third of fleet capacity under backlog**: freed couriers are sent to the oldest order wherever it is.
8. *v2:* **No defences against an unhealthy runtime.** No timeouts, a pool smaller than the threadpool, a health check that dies with the database, startup that races across workers, shutdown that hangs.
9. *v2:* **Tests that pass while the logic is wrong.** The headline dispatch rule (nearest courier) can be inverted without a single test failing.

### 6.4 Features that could make this platform stand out

- **Explainable dispatch:** every assignment carries a stored, human-readable decision record ("chosen: 4.2 min to pickup, arrives 1 min after food ready; runner-up 6.8 min"), surfaced in the ops console and optionally to couriers. Builds trust with couriers and ops; rare in conventional software.
- **Built-in simulator with day-replay and CI-gated dispatch-quality benchmarks** — policy changes ship with evidence, like performance regressions in compilers.
- **Readiness-aware dispatch** (arrive when the food/package is ready, not merely soonest) combined with batching — directly reduces courier wait time, a major cost and complaint in food delivery. *v2:* for food delivery this is table stakes rather than a differentiator. The differentiating part is *predicting* prep time well, which needs arrival events (P2-4).
- *v2:* **Compliance-by-design for algorithmic management** (P2-12): explanations, appeal and human review built in, with disclosable policy parameters. Few small dispatch systems have this, and EU deployments will need it.
- *v2:* **Quote-first API with overflow** (P2-13, P3-8): never accept an order the fleet will fail; route it to a partner fleet instead.
- *v2:* **Batching for small fleets** via an off-the-shelf solver (VROOM): capability usually only large platforms have, at integration cost.
- **Self-healing operations:** SLA timers and automated reassignment/overflow with hysteresis, every automated action auditable.
- **Fairness-aware assignment with transparency to couriers** — increasingly relevant under algorithmic-management regulation.

### 6.5 The ideal future architecture

```
               Merchants / integrators            Courier apps             Customers
                     │  REST /v1, webhooks          │ location stream, offers    │ tracking link
                     ▼                              ▼                            ▼
             ┌─────────────────────────── API tier (stateless, N replicas) ───────────────────────────┐
             │ authn/authz (roles, tenants) · command handlers (unit of work, CAS writes)             │
             │ problem+json · cursor pagination · ETag/If-Match · WebSocket fan-out (auth, replay)    │
             └───────────────┬───────────────────────────────┬───────────────────────────────────────┘
                             │ same transaction              │ latest-position writes
                             ▼                               ▼
   ┌──────────────── PostgreSQL (+PostGIS or H3) ───────────────────┐   ┌── Location store ──┐
   │ orders · couriers · routes/stops · tenants · order_events/outbox│   │ hot: latest pos    │
   │ partial-unique & CHECK invariants · RLS per tenant              │   │ cold: time series  │
   └───────┬──────────────────────────────┬─────────────────────────┘   └─────────┬──────────┘
           │ LISTEN/NOTIFY + seq polling  │                                        │
           ▼                              ▼                                        ▼
  Outbox relay ──► WebSocket fan-out  Dispatcher (leader per zone, advisory lock)  ◄┘
           │       Webhooks (signed,     tick: candidates (spatial) → cost matrix (routing/ETA
           │       retried, DLQ)          provider + fallback) → policy (matching / insertion)
           │       Notifications          → guarded commit → decision record
           ▼                             SLA/exception engine (timers, auto-recovery)
  Analytics store / feature pipeline ──► ETA models · demand forecasts ──► policy inputs
           │
           └──► Simulator & replay (same domain + policy packages) ──► CI dispatch benchmarks, A/B / shadow
   Cross-cutting: OpenTelemetry traces/metrics/logs · SLO alerts · locked deps · container scanning
```

Deliberately **not** in the target: microservices per entity, Kafka, or Kubernetes operators before load justifies them. One codebase with three entrypoints (API, dispatcher, relay/workers) on Postgres covers well beyond the 100× scenario in §5.

### 6.6 Recommended implementation sequence

| Phase | Weeks (1–2 engineers) | Items | Exit criteria |
|---|---|---|---|
*Revised in v2.*

| Phase | Weeks (1–2 engineers) | Items | Exit criteria |
|---|---|---|---|
| **0. Truthful CI** | 1 | P1-7 including the test-oracle fixes; commit the audit's Postgres race harness and probes as `xfail` regression tests; Postgres CI job | CI green on `master` pushes against Postgres; D1–D3, D17–D19 tests present as `xfail`; no test can hang |
| **1. Stop the bleeding** | 1–1.5 | P1-1 step 8 (advisory lock), P1-10 (config validation + reconciliation sweep), P1-8 (timeouts, pool, `/ready`, startup and shutdown), P1-9 (`LIMIT` + 0002 indexes + KNN) | Race tests pass on Postgres; D24/D25/D27–D30 scenarios pass; `create_order` p99 < 20 ms at 1M orders |
| **2. Correctness core** | 3 | Rest of P1-1 (guarded writes on both sides, SAVEPOINT, single transaction), P1-2, P1-3, **P1-4 with the cost-based drain**, P2-10 | Invariant checker clean under a 10-minute soak; simulator throughput ≥ 4.9 orders/h/courier |
| **3. Safe to expose** | 2–3 | P1-6, P1-5 (transactional NOTIFY), P2-7, P2-12 (decision records, location minimisation) | Authz matrix complete; multi-worker event test passes; 100% of assignments have decision records |
| **4. Product decisions + domain** | 3–4 | Food vs parcel decision; P2-4, P2-3 (offers with N orders, liveness, delivery position), P2-13 quotes, P2-6 `/v1` | Domain supports `ready_at`, arrival events, service areas; offers live |
| **5. Measure, then optimise** | 4–6 | Productise the P3-7 simulator (v0 exists); P2-5 routing (OSRM/Valhalla); P2-1 dispatcher; P3-1 readiness-aware matching in shadow mode, then switchback test | Measured KPI improvement vs the P1-4 baseline (not vs greedy FIFO, which P1-4 already beats) |
| **6. Platform** | ongoing | P3-2 via VROOM, P3-9, P3-4, P3-5, P3-3, P3-6, P3-10, P3-8; P4 items as data and demand justify | — |

The ordering principle still holds: **make it correct, make it safe and observable, build the measuring instrument, and only then make it smart.** The second pass changed two things. Correctness can start in week 1 with an advisory lock and a sweep, without waiting for an architecture pivot. And the single largest dispatch-quality gain (the drain rule) is cheap enough to ship in the correctness phase rather than waiting for the optimiser.

---

## Appendix A — Reproduction notes

All probes were run with the project installed into an isolated virtualenv (Python 3.14, FastAPI 0.168.3, SQLAlchemy 2.1.10, pytest-asyncio 1.5.0) against SQLite, using the existing `tests/conftest.py` fixtures. They were deleted afterwards. Key outputs:

```
FORCE ASSIGNED: 200 assigned None                         # D5
DELIVERED courier_id: None orders for courier: 0          # D6
HOL assigned: 0 queued                                    # D7
RUNS with 2 busy couriers for 1 order: 30 / 30            # D1
LOST UPDATE: second txn accepted final status: cancelled  # D3
RESURRECT: try_assign returned True final: assigned courier: busy   # D2
IDEMP diff payload: 201 200 same id: True pickup returned: 0.0      # D9
TZ create: 2026-12-21T02:25:26.465005                     # D12 (no offset)
BOOM status 500 X-Request-ID in resp: False access log line: False  # D11
```

Benchmarks (single process, SQLite):

```
refresh_metrics @   1000 orders:   0.3 ms
refresh_metrics @  10000 orders:   0.6 ms
refresh_metrics @ 100000 orders:   4.4 ms
create_order (no courier in range) @   100 available couriers: 12.1 ms
create_order (no courier in range) @  1000 available couriers: 15.7 ms
create_order (no courier in range) @ 10000 available couriers: 61.3 ms
```

Test-suite status on a fresh install: crashes with `PytestDeprecationWarning` promoted to error (`asyncio_default_fixture_loop_scope` unset); with `-o asyncio_default_fixture_loop_scope=function`: **138 passed**, line coverage **97%**. `ruff check` and `mypy --strict app`: clean.

## Appendix B — Second-pass evidence (v2)

**Environment.**
- Python 3.14 virtualenv with current dependency versions.
- Throwaway Postgres 16.16 container, one database per investigator.
- Scratch copy of the repository; the real repository was never modified.

**Lead-auditor re-checks of the most consequential second-pass claims:**

```
simulator vs real DispatchService (3 traces):  145/145, 240/240, 314/314 identical decisions
simulator capacity scenario (re-run):          CURRENT 3.3 | FIFO-skip 3.3 | freed->nearest 4.9 | batch T=30s 4.8 orders/h/courier
fleet deadlock (D17), Postgres, 5 threads:     runs=30 mean_orders_assigned=2.4/5 runs_with_stranded_busy_couriers=30
queue pop SQL (D23):                           SELECT ... FROM orders WHERE orders.status = ? ORDER BY orders.created_at ASC, orders.id ASC   (no LIMIT)
nearest-courier test (§1.5):                   "far" courier is 12.58 km from pickup, outside the 10 km radius
```

**Mutation analysis baseline** (44 non-equivalent mutants, 23 killed, score 52%). Surviving mutants that matter most:

| Mutant | Meaning |
|---|---|
| nearest → farthest courier | core dispatch rule untested |
| drop race-loss `rollback()` / no retry on race loss | fallback path untested |
| remove order-status guard in `try_assign` | double-assignment guard untested |
| drop `ORDER BY` in queue pop | FIFO only holds by insertion order |
| `PATCH /couriers` without auth | auth matrix incomplete |
| no publish on assignment | **suite hangs** instead of failing |
| radius `>` → `>=`, validation of `dropoff_*`/name, logging fields, metrics counters, `bind_loop`, WS unsubscribe | untested |

**Where the reusable assets are.**

The second pass produced reusable tooling:
- the dispatch simulator (`sim.py`, `crosscheck.py`, `results.md`);
- the Postgres race harness (`race_core.py`, `http_races.py`);
- fault-injection scripts (black-hole DB proxy, multi-worker WebSocket, slow consumers);
- the mutation harness (`tools/mutate.py`);
- database benchmark scripts.

They currently live in the auditor's temporary scratch directory (`work-dispatch/`, `work-sec/`, `work-test/`, `work-db/`, `work-arch/`), which may be cleared. They are **not** in this repository. They are the natural starting point for P3-7 (simulator), P2-9 (concurrency and invariant tests) and P1-8 (fault tests), and should be imported into the repo deliberately if wanted.

**Sources for product and compliance claims (P2-12, P2-13, P3-2, P3-9, P4-6).** Gathered by the product investigator via web research; items marked unverified in the text were not independently confirmed.
- DoorDash Drive quotes: https://developer.doordash.com/en-US/docs/drive/how_to/quote_deliveries
- DoorDash proof of delivery / high-value items: https://developer.doordash.com/docs/drive/how_to/deliver_high_value_items
- DoorDash redelivery API: https://developer.doordash.com/api/drive_redelivery
- Uber Direct: https://developer.uber.com/docs/deliveries/get-started
- Uber triple batching: https://www.uber.com/au/en/blog/triple-batching-for-restaurants
- Uber Eats time predictions: https://www.infoq.com/articles/uber-eats-time-predictions
- Uber DeepETA: https://www.uber.com/us/en/blog/deepeta-how-uber-predicts-arrival-times/
- VROOM: https://github.com/vroom-project/vroom
- OR-Tools pickup and delivery: https://developers.google.com/optimization/routing/pickup_delivery
- Standard Webhooks: https://github.com/standard-webhooks/standard-webhooks ; OWASP Webhook Security Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Webhook_Security_Cheat_Sheet.html
- EU Platform Work Directive (EU) 2024/2831: https://eur-lex.europa.eu/eli/dir/2024/2831/oj/eng ; EU-OSHA summary: https://osha.europa.eu/hu/legislation/directive/directive-20242831eu-platform-work
- Spain Rider Law (Eurofound): https://apps.eurofound.europa.eu/platformeconomydb/riders-law-105142
- Bologna ruling on a rider-ranking algorithm: https://techcrunch.com/2021/01/04/italian-court-rules-against-discriminatory-deliveroo-rider-ranking-algorithm/
- DoorDash switchback experiments: https://careers.doordash.com/blog/tag/switchback-experiment
