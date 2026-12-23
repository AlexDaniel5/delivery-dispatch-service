# Phase 2 roadmap: delivery-dispatch-service

This document follows `PROJECT_IMPROVEMENT_ROADMAP.md` (phase 1, implemented
in `156332e`). It covers:

* what was investigated in this phase (architecture, dispatch algorithms,
  product, simulation, security, reliability);
* what was implemented and measured;
* a ranked roadmap of what to build next;
* the long-term architecture.

**Evidence levels**, used as in the investigation reports:

| level | meaning |
|---|---|
| **[M]** | measured here, with the command in the cited file |
| **[C]** | confirmed by reading code |
| **[S]** | simulation result; evidence about the model, not a forecast for a real fleet |
| **[E]** | estimate or engineering judgement |
| **[R]** | from published research (`tools/audit/research/DISPATCH_RESEARCH.md`) |

Investigation reports this document draws on:

* `tools/audit/events/FINDINGS.md`: event ordering, authorization, abuse.
* `tools/audit/scale/FINDINGS.md`: throughput, locks, database at volume,
  WebSocket fan-out.
* `tools/audit/sim3/results_v3.md`: dispatch algorithms. Full tables are in
  `results_v3_full.md` and `results_v3_scale.md`; the model is in `README.md`.
* `tools/audit/research/DISPATCH_RESEARCH.md`: literature review of dispatch
  formulations, algorithms, forecasting, fairness and partitioning.

All measurements were taken on one shared 16-core development machine, with
PostgreSQL 16 in Docker. Absolute numbers are noisy; comparisons were run
interleaved or paired.

---

## Phase 3 status (deadline-aware dispatch and lock scalability)

This phase covers R2, R1 and the investigation of R3. Everything is
uncommitted on top of `156332e`.

| item | status | evidence |
|---|---|---|
| **R2 order timing** | **done.** Optional `ready_at`/`prep_minutes`, `deliver_by`/`deliver_within_minutes` and `priority` on creation; `PATCH /orders/{id}/timing`; courier `available_until`; actual timestamps (`assigned_at`, `picked_up_at`, `delivered_at`) and `estimated_delivery_at`; punctuality metrics; migration `0004`. Deliberately left out: pickup-window end, per-order maximum wait, client-supplied durations, a `ready` event type, the preparation-time ladder. | [M] `tests/test_timing.py`; migration tests on both databases; mutants T1–T3 |
| **R1 `planned` policy** | **done, opt-in** (`DISPATCH_DISPATCH_POLICY=planned`). Plans every waiting order onto idle couriers and couriers about to be free, commits only idle ones, and keeps tentative plans in `orders.planned_courier_id`. Has a switch penalty, honours shift ends, weights priority, and has a graded starvation guard. Runs in the existing triggers (create, courier freed, sweep), not in a new loop. | [C]/[M] `tests/test_commitments.py`, `tests/test_planned_dispatch.py`; 40 random states where the service equals the model on SQLite and PostgreSQL (`tests/test_planned_crosscheck.py`); races under `--policy planned`; mutants P1–P11, P13 |
| R1 outcome | **On-time +3 to +20 points vs `cost`; worst waits 13–77 min longer.** Breakdown: +5 to +11 at normal load, +14 to +20 under overload, −1.8 on same-day parcels. The −10 to −27 estimate holds only without the starvation guard, which makes P95 delivery up to 1 h longer under overload. | **[S] only:** `tools/audit/sim3/results_v4_service.md` (30 scenarios × 10 seeds, paired 95% CI). Not measured on a real fleet. |
| R1 cost on the real service | create 15.4 → 20.5 ms; sweep 99 → 190 ms (100k couriers); within budgets after adding `ix_couriers_busy_lat_lon` (586 ms before) | [M] `tools.audit.bench --strict` |
| **R3 investigation** | **done; recommendations 1–4 deferred.** Details in the rows below. | [M] `tools/audit/scale/FINDINGS.md`, Finding 6 |
| R3: what the dispatch lock protects | Not double assignment: the compare-and-set claims and the unique index already prevent it. It prevents lost wake-ups. | [M] Finding 6 |
| R3: next ceiling | Removing the dispatch lock alone moves the queue to the event-ordering lock. Region advisory locks bring no gain and are unsafe at borders. Target: commit-first create, an event log ordered without a lock, then a dispatch loop per region. | [M] Finding 6 |
| R3: hazards fixed | the offline/cancel deadlock (was 74/100 rounds, now 0/100 slow rounds); false positives from the live invariant check | [M] `tests/test_concurrency.py`; mutant L2 |

**Revised sequence.** R3 is now the critical path. The order follows Finding 6.7:

1. **Commit-first create**, with each claim committed on its own. API
   unchanged.
2. **Event ids without the global lock:**
   * store `pg_current_xact_id()` on each event;
   * readers stop below `pg_snapshot_xmin`.

   This changes how WebSocket resume stays gap-free, so it needs its own race
   tests.
3. **Drop the dispatch lock from request paths.**
4. **Per-region dispatch loop.** `planned` then runs on the loop's clock
   instead of request triggers. `POST /orders` returns `pending`: a breaking
   API change, or a `?wait_ms=` long-poll. This needs a product decision.

Step 1 alone measured no throughput gain, and steps 2–4 are too large to
leave half-built, so this phase stopped at the measured plan.

**Next after R3:**

* R9 (routes with capacity > 1): `batch2_cost_2stage` beats capacity 1 on
  tail waits in simulation.
* R14 (calibration): replay real timestamps, now recorded by R2, through the
  simulator.

---

## 0. Summary

1. **The service had two correctness gaps and one stability gap. All three
   are fixed and regression-tested.**
   * Event ids were not commit-ordered: 19–22% of events were missed by
     `?since=` resumption under load. Now 0 of 6,236 [M].
   * Every API key had full access: 14 of 14 abuse probes succeeded; now 0 of
     14 [M].
   * Under load the connection pool and the threadpool deadlocked, which
     collapsed the service. At 547 offered events/s it completed 16 events/s
     before the fix. Now it stays live with 0 errors, but beyond the knee of
     about 175 events/s it is saturated (p50 27–44 s at 547 offered) [M].
2. **The throughput ceiling is the global dispatch lock plus Python CPU, not
   the database.** It saturates at about 175–275 events/s with 4 workers,
   roughly 2,000 couriers pinging every 7.5 s. The database uses ≤ 1.2
   cores [M]. Taking GPS pings off the lock halved lock use at low load [M].
   The next steps are a smaller critical section, then one dispatcher loop per
   region, not a distributed system.
3. **The biggest dispatch-quality gain is *when* to commit, not *which*
   algorithm.**
   * Re-planning un-started pickups every minute, with tentative assignments,
     cut late deliveries by 10–27 points in all six food scenarios. The paired
     95% intervals exclude zero [S].
   * Immediate batching was no better than today's policy, and uncapped regret
     was harmful under scarcity [S].
   * Zones gave no quality gain [S].
4. **Machine learning is not justified yet.** There is no production data. The
   simulator shows the gains come from the decision structure (commitment
   timing, deadlines, shift ends), which needs no learned model.

---

## 1. Implemented in this phase (measured)

| # | change | files | evidence |
|---|---|---|---|
| 1 | **Commit-ordered event ids.** Events are inserted at commit under a transaction advisory lock (`EVENT_ORDER_LOCK_KEY`), so `?since=n` is exact. Savepoint rollbacks discard only their own events. | `app/events.py`, `app/dispatch.py` | Missed by an `id >` reader: 19–22% → 0 of 6,236; out of order: 22–26% → 0 [M] (events FINDINGS 1.6). Event lock waiters 0.01–0.07 on average [M]. Mutants M21–M21d killed. |
| 2 | **Roles and database API keys.** Roles: `admin`, `dispatcher`, `merchant`, `courier`. Keys are hashed with a pepper; they can be revoked and can expire. Out-of-scope reads return 404. Idempotency keys are scoped per merchant. WebSocket streams are filtered by role, and keys are re-checked while connected. Courier location reports get a plausibility check. `/metrics` can require a token. `audit_log` records key operations. Bootstrap env keys stay `admin`, so existing clients are unchanged. | `app/auth.py`, `app/authz.py`, `app/keys.py`, migration `0003` | `authz_surface` probe: 0/14 → 14/14 PASS [M]. 23 tests; mutants A1–A7 killed. |
| 3 | **Connection released before response serialization.** This fixes the pool/threadpool deadlock. | `app/main.py::_release_connection` | Before: wedged at 16 events/s. Now: 0 errors at 275 and 547 offered events/s, 4 workers, 2,000 couriers. The service is saturated above about 175 events/s (p50 in seconds), which R3 addresses [M] (scale FINDINGS, header note). Test: `tests/test_connection_release.py`; mutant R1. |
| 4 | **GPS pings off the dispatch lock.** A dispatch pass runs only after a move of ≥ 1 km or on becoming available; the sweep covers smaller drifts. | `app/dispatch.py::update_courier` | Lock busy 88% → 43% at 140 events/s; ping p50 233 → 61 ms; 1,566 → 4 location-triggered passes [M]. Before the change, 1 of 80,753 such passes had assigned anything [M]. Mutant L1. |
| 5 | **One transaction per ping.** `UPDATE … RETURNING` replaces the reload. | same | CPU per update −30 to −33% in each of 3 interleaved rounds [M]. |
| 6 | **Keyset pagination and optional `total`.** Additive. | `app/main.py`, `app/schemas.py` | `count(*)` costs 117–193 ms and `offset=1e6` 192 ms at 3M orders; keyset 0.04 ms [M]. |
| 7 | **Abuse controls.** Per-key token buckets for merchant and courier keys (429 + `Retry-After`); WebSocket connections capped per key; bounded replay (1013, then resume); live events dropped during replay and re-read afterwards. | `app/ratelimit.py`, `app/main.py`, `app/events.py` | WebSockets per key: 1,000 → 5 [M]. A flooding merchant's victim: p50 506 ms (no limits) → 54–57 ms [M] (events FINDINGS 5.4). Mutants Q1–Q9 killed. |
| 8 | **Route insertion and planning library**, used by the simulator. Pure functions: multi-stop insertion with precedence, capacity, deadline protection and shift-end awareness; planner methods `greedy`, `cost`, `regret` (capped) and `matching`; switch penalty. | `app/routing.py`, `app/planner.py` | 38 tests, including a brute-force oracle. Not yet wired into the service: see R1. |
| 9 | **Simulator v3.** Non-homogeneous demand, hotspots, preparation time, shifts, disconnects, failed deliveries, traffic and noise. 14 strategies, 7 scenarios, paired confidence intervals. | `tools/audit/sim3/` | 17 mutation-checked tests; 490 runs in 55 s [M]. |

Defects found and fixed along the way:

* a savepoint rollback discarded the outer transaction's events;
* a lost assignment claim dropped the order's `created` event;
* batch strategies stranded orders past their deadlines;
* the planner handed orders back at shift end;
* the simulator's `reassigned` counter always read 0.

Each has a regression test.

**Breaking changes** are listed in `README.md`, "Breaking changes and
migration". Every one is either additive or opt-out by configuration, except
two:

* scoped keys (new) are limited by design;
* long replays now close with 1013, which clients already had to handle.

---

## 2. Phase 1 findings: architecture

| question | finding | level | source |
|---|---|---|---|
| Is the global dispatch lock the ceiling? | **Yes, together with CPU.** Lock busy 96–101% at saturation. Before item 4, 61–82% of lock time went to GPS-ping passes; `create_order` holds 40–60 ms under load and 17–41 ms without. Holds inflate 3–6× because the holder waits for the Python GIL while other request threads run. | [M] | scale F1 |
| Is the database the bottleneck? | No. It uses ≤ 1.2 cores at saturation; the app uses 4–6 cores for 4 workers. | [M] | scale F1, F3 |
| Can workers scale out? | Only 2 workers fit within `max_connections=100` at the default pool (10 + 30 per worker). A third needs a connection budget or PgBouncer. | [C/M] | scale F4 |
| Are WebSocket events missed or out of order? | They were, before item 1 (19–22% missed by resumption). Now replay is exact, and live delivery survives listener reconnects. | [M] | events F1 |
| Location privacy? | Before item 2, any key could read every courier's live position. Now couriers see only themselves, merchants see no couriers, and staff see all. Positions are not stored as history. | [M] | events F3 |
| Dispatch algorithm limits? | One order per courier, assigned immediately and permanently, with no deadlines, preparation times or shift ends. Section 3 has the simulated cost of each. | [C/S] | sim3 |
| Database at volume? | Fine to 3M orders with keyset pagination. Indexes are 1.5× the heap. Courier location updates are 0% HOT. | [M] | scale F4 |
| WebSocket capacity? | One worker delivers 5–9k messages/s, then lags by seconds. Cost grows with client count, not only message volume. | [M] | scale F5 |
| Event-driven / independent workers? | The existing `order_events` table is already a transactional outbox with commit-ordered ids. A broker (Kafka etc.) adds nothing at the measured 150–275 events/s; reconsider above about 10k events/s or when consumers outside this service appear. | [M/E] | events F1, scale |

---

## 3. Phase 2 findings: dispatch algorithms (simulation)

From `tools/audit/sim3/results_v3.md`: 5 seeds, paired 95% confidence
intervals against the production policy, and 7 scenarios. The scenarios are
normal, high, spike, undersupply, sprawl and messy (food), plus parcel.

| idea | result | level |
|---|---|---|
| **Two-stage commitment** (tentative assignment of un-started pickups, re-planned each minute, switch penalty 2 min) | Late deliveries −10 to −27 points in all 6 food scenarios. Median delivery time −3 to −11 min. km per delivery −9 to −19%. | [S] |
| Batching (capacity 2–3) with immediate commitment | No better than production on late deliveries; +2 to +7 points more undelivered under load | [S] |
| Batching combined with two-stage commitment | Most of the gain is already there at capacity 1. Capacity 2–3 adds shorter routes (parcel 5.18 vs 6.27 km per delivery) and better tails under load. | [S] |
| Regret insertion, uncapped | 15–24% undelivered under scarcity: it serves the hardest orders first. Fixed with a cap and the `cost` method. | [S] |
| Deadline protection for insertions | Required. Without it, repeated insertions stranded orders. | [S/C] |
| Shift-end awareness | Orders handed back at logout fell to under half (self-calibrating test) | [S] |
| Reassignment of delayed orders | `batch2_cost_reassign`: −9.7 points late in `normal`, but less robust than two-stage | [S] |
| Fairness | Two-stage raises the Gini of deliveries per hour from 0.16 to 0.23; a fairness weight of 3 brings it to 0.19 with no quality loss | [S] |
| Zones (10 km cells, 2 km border) | No quality gain; slightly worse in most scenarios | [S] |
| Planning cost | Two-stage plan p99: 13–113 ms at 50 couriers, about 95 ms at 600 couriers in 3 cities (pure Python, one core) | [M] |
| Demand forecasting, availability prediction, idle-courier rebalancing | Not simulated; the research says they need data this project doesn't have | [R] |

**Throughput was not optimized at the expense of quality.** Every strategy is
reported with undelivered%, late%, p50/p95 and fairness together. Strategies
that improved one metric by harming another were rejected: immediate
batching, uncapped regret and zones.

---

## 4. Phase 3: product capabilities

How each requested capability fits. "Depends on" refers to roadmap items in
section 6.

| capability | fit with the current system | depends on | priority |
|---|---|---|---|
| **Courier:** offers with accept/decline and timeout | New `offers` table. The order stays `pending` until accepted. This conflicts with permanent immediate assignment and fits two-stage commitment. | R1, R6 | high, after R1 |
| **Courier:** multi-stop routes in the app | `app/routing.py` already models them. Needs `courier_routes`/`stops` tables replacing `current_order_id`. | R1, R9 | medium |
| **Courier:** earnings and fair work distribution visible to the courier | Needs decision records (R8). Gini is already measured. | R8 | medium |
| **Courier:** shift scheduling | `available_until` exists in the planner; the API lacks shifts | R2 | medium |
| **Customer:** tracking link (no account) | Signed, expiring token scoped to one order. Shows courier position only between pickup and delivery. | R6 | high |
| **Customer:** promised time window, live ETA | Needs `deadline` and preparation time on orders, plus an ETA ladder (research section 4.1) | R2 | high |
| **Customer:** notifications | Webhooks fed by the outbox (`order_events`); deliveries tracked per endpoint | R12 | medium |
| **Customer:** proof of delivery, failed attempts | `delivery_attempts` and proof tables; new states `failed_delivery`, `returning` behind an event schema v2 | R13 | medium |
| **Operations:** live map and queue dashboard | Staff WebSocket plus keyset lists exist; needs per-zone topics (R7) at scale | R7 | medium |
| **Operations:** manual assign, reassign, cancel, with a reason | Dispatcher role exists; needs endpoints with reason codes, recorded in `order_events` and `audit_log` | R8 | high (human oversight) |
| **Operations:** alerts (orders waiting too long, courier offline with goods) | Metrics exist; alert rules and an `unassignable` state do not | R10 | high |
| **Platform:** multi-tenancy (organisations) | Roles exist. Needs `org_id` on all rows and keys, and org-scoped queries. | R5 | high for SaaS, low for one operator |
| **Platform:** quotes and serviceability | Needs zones and an ETA model | R2 | low |
| **Platform:** pricing, payments, ratings | Out of scope for a dispatch service. Ratings would trigger the human-review obligations in section 5.3. | – | not planned |

---

## 5. Phase 4 and 5: simulator, security, reliability

### 5.1 Simulator

**Already in sim3:**

* non-homogeneous Poisson demand with hotspots and lunch/dinner peaks;
* preparation time with noise;
* shifts and disconnects;
* failed deliveries;
* traffic multipliers;
* GPS noise;
* paired-seed comparisons with confidence intervals;
* a scale scenario with 600 couriers in 3 cities.

**Research consulted (research brief, sections 1–2 and 7):**

* the Meal Delivery Routing Problem (Reyes et al. 2018);
* the Restaurant Meal Delivery Problem (Ulmer et al. 2021);
* VRP with time windows and pickup-and-delivery;
* rolling-horizon postponement;
* LNS/ALNS.

**Conclusions:**

* Rolling-horizon insertion with cheap local repair fits real-time
  constraints.
* Full VRP solvers such as OR-Tools are worth trying offline as an upper
  bound, not in the request path (research section 3).

**Next for the simulator (R14):**

1. Replay recorded production event logs. The commit-ordered `order_events`
   make this possible.
2. Calibrate preparation time, speed and service times against real data once
   it exists.
3. Add an OR-Tools offline bound to size the remaining optimality gap.
4. Test with ≥ 10 seeds where today's intervals include zero (undelivered%).

**Machine learning: not now.** There is no production data. The measured gains
come from decision structure. Revisit for preparation-time and ETA
prediction once several weeks of `order_events` with preparation and pickup
timestamps exist. Start with per-merchant medians (research section 4.1
ladder) and move to a model only if it beats them on held-out data.

### 5.2 Security and reliability status

| area | status | remaining |
|---|---|---|
| Role-based access, location privacy | **Done** (item 2) | Organisations (R5); field-level privacy for customer addresses (R5) |
| Key scoping, rotation, revocation | **Done.** Database keys are hashed, can expire and be revoked; CLI and admin API; audit log. | Short-lived courier tokens, OIDC for staff (R6) |
| Reliable events and replay | **Done.** Commit-ordered, exact `?since=`, bounded replay, listener backfill. | Webhooks with delivery tracking (R12); event schema v2 |
| WebSocket authentication | **Done.** Key at connect, re-checked every cache period, closed with 1008 on revocation; origin allow-list | Per-topic subscriptions (R7) |
| Audit trail | **Partial.** `order_events.actor_principal` and `audit_log` for key operations | Manual dispatch actions with reasons (R8); retention policy |
| Rate limiting | **Done per worker** (item 7) | Shared limiter, admission control per merchant (R4) |
| Migrations | Alembic `0001`–`0003`. `0003` builds its index `CONCURRENTLY` and checks for INVALID indexes; downgrade refuses to truncate data. | A migration CI job against a production-sized copy |
| Backups and recovery | **Not in this repository.** PostgreSQL is the only state; events, keys and audit live in it. | R10: base backups plus WAL archiving (PITR), a restore drill with `python -m app.invariants` after restore, a documented RPO/RTO |
| Monitoring and alerting | Prometheus metrics, JSON logs, probes | R10: alert rules in-repo (`promtool test rules`), SLOs, multiprocess metrics, dispatch-lock and event-lag metrics |

### 5.3 EU Platform Work Directive (2024/2831): technical implications only

> **This is an engineering analysis, not legal advice or a compliance
> assessment. No claim of compliance with the directive, the GDPR or any
> national transposition is made.** Obligations depend on the deployment, the
> jurisdiction's transposition (due 2 December 2026) and the workers' status.
> Legal review is required. Phase 1's analysis is in
> `PROJECT_IMPROVEMENT_ROADMAP.md` section I.5. This section records only what
> changed.

| topic | changed in this phase | technical implication still open |
|---|---|---|
| Limits on processing personal data (location) | Location reads are role-scoped: a courier sees only itself; merchants see none. Reports while offline are refused, and implausible jumps are rejected. No location history is stored. | If history is added (R11), it needs a retention job and a purpose limit from the start |
| Transparency about automated decisions | Policy and parameters are explicit configuration. The planner is a pure, tested library. | Per-assignment decision records with policy version, candidates and costs (R8); a courier-facing explanation endpoint |
| Human oversight and review | No automated account-level decisions exist (no ratings or deactivation). `audit_log` and `actor_principal` record who did what. | Manual override endpoints with reason codes (R8). Any future penalising feature must ship with a review workflow. |
| Working conditions, workload distribution | Fairness is measured (Gini, p10/p90) and a fairness weight exists in the planner | Expose distribution metrics to operations; include them in any impact assessment |

---

## 6. Roadmap: top 15, ranked

Ranking: expected value (measured where possible) divided by effort, adjusted
for dependencies. Items R1–R5 are the recommended next release.

### R1. Rolling-horizon ("planned") dispatch policy in the service

> **Phase 3: implemented (opt-in).** See "Phase 3 status" above. This entry
> is kept as written for comparison.

* **Current:** policies `cost`, `matching` and `greedy_fifo` assign
  immediately and permanently, one order per courier, ignoring preparation
  times and deadlines.
* **Limitation:** committing too early. In the simulator this costs 10–27
  points of late deliveries [S].
* **Proposal:** a new opt-in policy `planned`. Each sweep tick:
  * plan all waiting and tentative orders with `app.planner` (method `cost`,
    capacity 1 first, switch penalty 2 min);
  * anchor busy couriers at their current drop-off plus ETA;
  * commit an order only when its courier is idle, or becomes free and the
    pickup is due;
  * keep tentative assignments in `orders.planned_courier_id`, which is not
    visible to couriers as an assignment.
* **Alternatives:**
  * delayed-order reassignment only: simpler, but weaker in simulation;
  * an external VRP solver: slower, and needs a service boundary.
* **Implications:**
  * migration: `ready_at`, `deadline` and `planned_courier_id` on orders;
  * dispatch moves from the request path to the tick for this policy, so it
    depends on R3's single-loop design for lock behaviour;
  * the WebSocket gains `planned` events for staff only.
* **Expected improvement:** late deliveries −10 to −27 points; median −3 to
  −11 min; km −9 to −19% [S]. Real gains depend on preparation-time data
  quality.
* **Complexity:** high (2–3 weeks) [E].
* **Risks and dependencies:**
  * plan time grows with orders × couriers (95 ms p99 at 600 couriers [M]);
  * churn in tentative assignments; mitigated by the switch penalty and by
    hiding tentative plans from couriers;
  * depends on R2.
* **Testing:**
  * the simulator cross-check must reproduce sim3's two-stage numbers within
    the confidence intervals when the service's planner drives it;
  * race and fault harnesses;
  * mutants on commit timing.
* **Success:** on a shadow run, `planned` recommends commitments whose
  replayed late% beats production's, with no increase in undelivered%;
  fairness Gini ≤ 0.20 with the fairness weight.

### R2. Order timing data: preparation time, deadlines, promised windows

> **Phase 3: implemented**, except the preparation-time ladder and the `ready`
> event. Readiness is set through `PATCH /orders/{id}/timing` instead.

* **Current:** orders have only coordinates and status.
* **Limitation:** no basis for deadlines, ETAs or preparation-aware commitment.
  R1 and customer ETAs need it.
* **Proposal:**
  * optional `ready_at`, `deadline` and `promised_window` on order creation
    (additive);
  * a `ready` event from merchants;
  * a preparation-time ladder: merchant-supplied, then per-merchant median,
    then global median (research section 4.1);
  * record pickup wait.
* **Alternatives:** infer from history only, which can't work before history
  exists.
* **Implications:** migration; schema additions; merchant integration
  changes are optional.
* **Expected improvement:** enables R1 and customer ETAs; makes "late"
  measurable in production.
* **Complexity:** medium.
* **Risks and dependencies:** merchants supplying bad `ready_at`; mitigated by
  the ladder falling back to medians.
* **Testing:** schema tests; ETA error measured in the simulator with noise.
* **Success:** ≥ 80% of orders carry a deadline; ETA error p50 known and
  tracked.

### R3. Shrink the dispatch critical section, then one dispatcher loop per region

> **Phase 3: investigated, not implemented.** Measured in scale Finding 6.
> Step 1 as written below did not raise throughput, because the event-ordering
> lock becomes the bottleneck. The revised sequence is under "Phase 3 status".

* **Current:** every order creation and courier event takes the global
  advisory lock in its request thread; holds inflate 3–6× under GIL
  contention [M].
* **Limitation:** about 175–275 events/s ceiling with 4 workers [M]. Lock
  convoys raise p99 to seconds near the knee.
* **Proposal:**
  1. Drop `pool_pre_ping` per checkout (use `pool_recycle` and retry), remove
     reloads under the lock, and plan outside the lock, claiming with the
     existing CAS plus unique index. Scale finding 3 estimates 2–3× capacity
     [E].
  2. Requests only enqueue. A dispatcher loop per region holds that region's
     lock, chosen by advisory-lock leader election, and assigns in batches
     every few hundred ms. This is also R1's execution model.
* **Alternatives:**
  * zone-partitioned locks: measured no throughput gain while CPU-bound, and
    within a metro a pass locks the whole city [M];
  * a separate dispatch microservice: not justified at this scale.
* **Implications:**
  * assignment becomes asynchronous: `POST /orders` returns `pending` more
    often;
  * clients already handle `pending` → `assigned` events.
* **Expected improvement:** removes lock convoys; capacity bounded by one
  core per region instead of the lock [E].
* **Complexity:**
  * step 1: medium;
  * step 2: high.
* **Risks and dependencies:**
  * a dispatcher stall is a regional outage; mitigate with a standby, lock
    timeout and a tick-lag alert;
  * cross-region couriers.
* **Testing:**
  * `tools.audit.scale load` before and after;
  * race and fault harnesses (leader loss mid-tick);
  * invariants checker.
* **Success:** ≥ 2× sustained events/s at ping p99 < 500 ms on the same
  hardware.

### R4. Shared rate limiter and per-merchant admission control

* **Current:** token buckets per worker process (item 7).
* **Limitation:**
  * effective limits multiply by the worker count;
  * admitted orders still contend for the global lock: one merchant at its
    limit still moves another merchant's p99 to 609–692 ms [M].
* **Proposal:**
  * a limiter in PostgreSQL (`UPDATE … RETURNING` on a buckets table) or at
    the gateway;
  * a per-merchant cap on simultaneously queued orders, returning 429 with a
    clear error;
  * per-key overrides for bulk integrations.
* **Alternatives:** Redis, which adds a dependency; worth it only if a gateway
  isn't available.
* **Implications:** one more round trip per scoped request, unless done at
  the gateway.
* **Expected improvement:** limits independent of the worker count; one
  merchant can't fill the queue.
* **Complexity:** low–medium.
* **Risks and dependencies:** a limiter outage must fail open for staff and
  fail closed for scoped keys; document which.
* **Testing:** `tools.audit.events --only create_flood` with 1 and 4 workers.
* **Success:** the same admitted count at any worker count; victim p99 within
  2× of baseline.

### R5. Organisations (multi-tenancy) and customer-data scoping

* **Current:** roles scope by merchant or courier id; there is no
  organisation.
* **Limitation:** one operator per deployment. Merchants can't share staff
  across stores. Customer drop-off coordinates have no retention.
* **Proposal:**
  * `organizations`, plus `org_id` on keys, merchants, couriers and orders;
  * every query scoped by the principal's org, enforced in `app.authz`;
  * an org filter in the WebSocket `EventFilter`;
  * a retention job for drop-off coordinates after delivery plus N days.
* **Alternatives:** a database per tenant: strong isolation, but heavy
  operations.
* **Implications:** migration with backfill into a default org; every query
  path changes, so the test matrix doubles.
* **Expected improvement:** a SaaS-capable platform; data minimisation.
* **Complexity:** medium–high.
* **Risks and dependencies:** cross-tenant leaks; mitigate with
  property-based tests generating two orgs and asserting no cross reads, plus
  the `authz_surface` probe extended per org.
* **Testing:** as above, plus mutants on every org filter.
* **Success:** zero cross-org reads in probes and tests; the retention job is
  verified.

### R6. Courier and customer tokens (short-lived), OIDC for staff

* **Current:** long-lived API keys for everyone.
* **Limitation:**
  * a key leaked from a courier phone is valid until revoked;
  * customers have no access path at all.
* **Proposal:**
  * courier devices exchange a key for 15-minute signed tokens bound to the
    courier id;
  * customer tracking tokens are signed, scoped to one order, expire at
    delivery plus 1 h, and show position only between pickup and delivery;
  * staff log in through OIDC.
* **Alternatives:** keep keys and rotate them often; weaker for courier
  phones.
* **Implications:** token signing-key management and rotation.
* **Expected improvement:** a smaller blast radius; enables the customer
  tracking feature.
* **Complexity:** medium.
* **Risks and dependencies:** clock skew; token revocation needs a deny-list
  or short TTL.
* **Testing:** expiry, scope and replay tests; probe a tracking token against
  other orders.
* **Success:** no long-lived secret on courier devices; tracking links leak
  no other order.

### R7. Per-topic WebSocket subscriptions

* **Current:** every subscriber's filter sees every event. One worker
  delivers 5–9k messages/s; 500 clients at 10 events/s already lag by
  seconds [M].
* **Limitation:** cost is O(all clients × events), not O(interested clients).
* **Proposal:**
  * index subscribers by topic (order, merchant, courier, zone) and enqueue
    only matching events;
  * re-check keys per principal, not per client;
  * optionally run a dedicated WebSocket worker pool.
* **Alternatives:** a managed pub/sub. Not needed while one worker per few
  thousand clients suffices.
* **Implications:** internal only; the API is unchanged.
* **Expected improvement:** O(interested) fan-out; ≥ 5× clients per worker
  [E].
* **Complexity:** medium.
* **Risks and dependencies:** filter bugs leaking events; the existing
  WebSocket authorization tests cover this.
* **Testing:** `tools.audit.scale ws` before and after; authz WebSocket tests.
* **Success:** 1,000 clients × 10 events/s at p99 < 500 ms on one worker.

### R8. Assignment decision records and manual overrides

* **Current:** `order_events` records outcomes and actors, but not why.
* **Limitation:**
  * debugging and replay can't reconstruct decisions;
  * there are no transparency or human-oversight mechanics (section 5.3);
  * dispatchers can't reassign with a reason.
* **Proposal:**
  * an `assignment_decisions` table (order, chosen courier, top-k candidates
    with costs, policy and version, tick id), with retention;
  * `POST /orders/{id}/reassign` and `/unassign` for dispatchers, with
    reason codes;
  * the policy version in every assignment event.
* **Alternatives:** logs only. Not queryable and not durable.
* **Implications:** write amplification (one row per assignment);
  partitioned by month.
* **Expected improvement:** explainability, auditability and simulator replay.
* **Complexity:** medium.
* **Risks and dependencies:** storage growth; mitigate with retention and
  top-k only.
* **Testing:** the record matches the planner's input in unit tests; replay
  reproduces the decision.
* **Success:** any assignment can be explained from stored data alone.

### R9. Routes and stops in the data model (capacity > 1)

* **Current:** `couriers.current_order_id` plus a unique index: one order per
  courier.
* **Limitation:** batching (capacity 2–3) improves km per delivery and load
  tails [S] but can't be represented.
* **Proposal:**
  * `courier_routes` and `stops` tables matching `app/routing.Stop`;
  * the invariant becomes "each order is on at most one active route";
  * `current_order_id` is derived for v1 clients.
* **Alternatives:** keep capacity 1. The simulator says that keeps most of
  R1's gain.
* **Implications:** large migration; every status transition changes; the
  courier app must show multiple stops.
* **Expected improvement:** parcel scenario 6.27 → 5.18 km per delivery;
  better p95 under load [S].
* **Complexity:** high.
* **Risks and dependencies:** depends on R1. Concurrency invariants must be
  re-proven: the race harness needs new scenarios.
* **Testing:** races, faults and invariants; the brute-force routing oracle.
* **Success:** capacity-2 production run with no invariant violations; km per
  delivery down.

### R10. Operations: SLOs, alerts, backups and restore drills

* **Current:** metrics and probes; no alert rules, no backup tooling in the
  repository.
* **Limitation:**
  * outages and silent degradation go unnoticed;
  * recovery is untested.
* **Proposal:**
  * `ops/alerts.yml` with `promtool` tests: orders waiting > N min, dispatch
    tick lag, event-listener reconnect loops, 5xx rate, pool saturation,
    rate-limit rejections by key;
  * metrics for dispatch-lock wait and hold, and event lag;
  * Prometheus multiprocess mode;
  * a backup runbook (base backup plus WAL archiving) with a scripted restore
    drill into a scratch instance, followed by `python -m app.invariants`.
* **Alternatives:** a managed database with PITR, which still needs a restore
  drill.
* **Implications:** operational ownership.
* **Expected improvement:** time to detect and time to recover become
  measurable.
* **Complexity:** low–medium.
* **Risks and dependencies:** alert fatigue; start with 6–8 alerts tied to
  runbooks.
* **Testing:** `promtool test rules`; a quarterly restore drill with the
  invariants check.
* **Success:** documented RPO and RTO achieved in a drill; each alert has a
  runbook.

### R11. Location ingestion separated from the courier row

* **Current:** each ping updates `couriers`; 0% HOT updates because `lat` and
  `lon` are in a partial index [M].
* **Limitation:** index churn and vacuum load on the hottest table. No
  history, which is a privacy plus but rules out analytics and ETA learning.
* **Proposal:**
  1. Measure candidate-search cost without the `(lat, lon)` index at 10k
     couriers. This was not measured yet: the scale probe showed only that
     removing the index gives 100% HOT [M].
  2. Either drop the index and set fillfactor 90, or move positions to a
     separate table with a spatial grid column.
  3. Make any history opt-in, with retention (section 5.3).
* **Alternatives:** an in-memory position store, which loses durability.
* **Implications:** migration; possibly slower candidate search.
* **Expected improvement:** less WAL and bloat [E].
* **Complexity:** low–medium.
* **Risks and dependencies:** the candidate-search regression is unknown until
  step 1 is measured.
* **Testing:** `tools.audit.scale db` and `cpu`.
* **Success:** ≥ 90% HOT, with candidate search p99 unchanged.

### R12. Webhooks from the outbox

* **Current:** consumers must hold a WebSocket.
* **Limitation:** merchants' servers want push without a persistent
  connection.
* **Proposal:**
  * `webhook_endpoints` and `webhook_deliveries`;
  * a delivery worker reads `order_events` by id cursor (commit-ordered, so
    exact);
  * HMAC-signed payloads with retries and backoff.
* **Alternatives:** a broker. Not needed at the measured rates.
* **Implications:** a new background worker.
* **Expected improvement:** an integration path for merchants.
* **Complexity:** medium.
* **Risks and dependencies:** a slow endpoint blocking others; needs a
  per-endpoint queue.
* **Testing:** fault injection (timeouts, 5xx); an at-least-once test.
* **Success:** p99 delivery < 5 s; no lost deliveries across a worker restart.

### R13. Delivery attempts, failures and proof of delivery

* **Current:** delivered or cancelled only.
* **Limitation:** failed deliveries (customer absent) are invisible. The
  simulator models them; the service doesn't.
* **Proposal:**
  * `delivery_attempts` and `proofs_of_delivery`;
  * states `failed_delivery` and `returning`, behind event schema v2 so v1
    clients don't see unknown statuses.
* **Alternatives:** use `cancelled` with a reason; it loses information.
* **Implications:** state-machine change; event schema versioning.
* **Expected improvement:** operational visibility; customer disputes.
* **Complexity:** medium.
* **Risks and dependencies:** depends on schema v2 negotiation.
* **Testing:** state-machine property tests; v1 clients unchanged.
* **Success:** v1 contract tests unchanged; attempts recorded.

### R14. Simulator calibration and production replay

* **Current:** a synthetic workload with literature-derived parameters.
* **Limitation:** results are evidence about the model only.
* **Proposal:**
  * replay `order_events` exports (anonymised) through sim3;
  * calibrate speeds, preparation and service times;
  * add an OR-Tools offline bound;
  * run ≥ 10 seeds for metrics whose intervals include zero.
* **Alternatives:** A/B testing in production; riskier, and still needs the
  simulator for design.
* **Implications:** an anonymisation pipeline, since privacy applies.
* **Expected improvement:** trustworthy predictions for R1 and R9.
* **Complexity:** medium.
* **Risks and dependencies:** depends on R2 and R8 data.
* **Testing:** replayed production policy reproduces observed metrics within
  tolerance.
* **Success:** simulated production late% within ±3 points of observed.

### R15. API v1 namespace and concurrency headers

* **Current:** unversioned paths; last-writer-wins PATCH.
* **Limitation:** no safe evolution path for breaking changes (R9, R13).
* **Proposal:**
  * `/v1` aliases, with deprecation headers on unversioned paths;
  * `ETag`/`If-Match` on mutable resources;
  * RFC 9457 errors, keeping `detail`.
* **Alternatives:** header-based versioning.
* **Implications:** client migration window.
* **Expected improvement:** breaking changes become manageable.
* **Complexity:** low–medium.
* **Risks and dependencies:** none significant.
* **Testing:** contract tests for both paths.
* **Success:** all existing tests pass against `/v1` and the old paths.

### Considered and deferred

| idea | why deferred |
|---|---|
| Zone-partitioned dispatch locks | No throughput gain while CPU-bound; within a metro a pass locks every cell [M]. R3's per-region loop is simpler. |
| Message broker (Kafka, NATS) | Measured rates are 150–275 events/s; the commit-ordered outbox already gives exact replay. Revisit above about 10k events/s or with external consumers. |
| Microservices split | One team and one database; the bottleneck is a lock, not deployment coupling [E]. |
| ML ETA, demand forecasting, availability prediction | No data. Medians first (section 5.1). |
| Idle-courier rebalancing | Needs a demand forecast and raises workload-fairness questions; simulate first (R14). |
| Uncapped regret, immediate batching | Harmful or neutral in simulation [S]. |

---

## 7. Long-term architecture

A **modular monolith on PostgreSQL**, scaled by region, not by service count.

```
                      ┌──────────────── API workers (stateless, N per region) ─────────────┐
 merchants, couriers, │ FastAPI: auth (keys/tokens/OIDC) → authz (org, role) → rate limit │
 staff, customers ───►│ commands write rows + order_events in ONE transaction             │
                      │ (no dispatch in the request path)                                  │
                      └───────────────┬───────────────────────────────┬────────────────────┘
                                      │ PostgreSQL (system of record)  │
            ┌─────────────────────────▼───────────┐       ┌────────────▼──────────────────┐
            │ orders, routes/stops, couriers,     │       │ order_events: commit-ordered  │
            │ shifts, offers, decisions, keys,    │       │ outbox (exact ?since= replay) │
            │ audit_log, org-scoped               │       └───┬─────────────┬─────────────┘
            └───────────▲─────────────────────────┘           │ LISTEN/NOTIFY│ id cursor
                        │ claims (CAS + unique index)          │              │
        ┌───────────────┴───────────────┐       ┌──────────────▼───┐  ┌──────▼─────────────┐
        │ Dispatcher, one per region    │       │ WebSocket gateway │  │ Webhook / export   │
        │ (advisory-lock leader + hot   │       │ topic-indexed     │  │ workers            │
        │ standby): rolling-horizon     │       │ fan-out, replay   │  │ (at-least-once)    │
        │ planner every tick, commits   │       └───────────────────┘  └────────────────────┘
        │ only due pickups, records     │
        │ decisions                     │       Location ingest: separate table or store,
        └───────────────────────────────┘       HOT or append-only, retention-limited
```

Principles:

1. **One database transaction per command, with its events in the same
   transaction.** This is the property that made replay exact. Keep it.
2. **Dispatch is a loop, not a side effect of requests.** Per region, one
   planner owns decisions; requests only change state. This removes the
   global lock from the request path (R3) and is R1's execution model.
3. **Scale by region:** separate dispatcher leaders; API and WebSocket
   workers scale horizontally behind PgBouncer. A broker or a second database
   is added only when a measured limit requires it.
4. **Least privilege everywhere:** org, role and subject scoping, short-lived
   device tokens, filtered event streams, and privacy-limited location data.
5. **Every claim measured:** the audit tools in `tools/audit` (simulator,
   scale, events, races, faults, mutation) run in CI or on demand and gate
   changes to dispatch, events and authorization.
