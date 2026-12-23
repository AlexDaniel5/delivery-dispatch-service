# Scalability findings: dispatch lock, location path, database, WebSocket fan-out

> **Implemented (2026-12-21), measured with this tool on a shared machine
> (load average 7-20 during runs, so treat absolute numbers as noisy).**
>
> 1. **Recommendation 1.** The connection is released before the response is
>    serialized: `app.main._release_connection`. Regression test
>    `tests/test_connection_release.py`, mutant R1.
>    * `load --mode http --workers 4 --couriers 2000 --orders-per-s 5 --steps
>      0.5,1,2`, *without* `--release-conn`: 0 errors at 275 and 547 offered
>      ev/s.
>    * The unfixed run in the table below wedged at 16 ev/s. The fixed service
>      stays live and drains its backlog (650 done ev/s at 547 offered), but
>      above the knee of about 175 ev/s it is saturated: p50 11.6 s at 275
>      offered and 27.3 s at 547. The connection fix removes the collapse,
>      not the ceiling (finding 1).
>    * Raw output: `results/implemented/http4_release_in_app.txt`.
> 2. **Recommendation 2, as a threshold.** A location report dispatches only
>    if it moved the courier at least `DISPATCH_LOCATION_DISPATCH_MIN_MOVE_KM`
>    (default 1 km), or the courier became available. The sweep covers drift.
>    Tests are in `tests/test_courier_update.py`; mutant L1.
>    * Same command: lock busy 88% → **43%** at 140 ev/s and 96% → 77% at 275.
>    * Ping p50 233 → 61 ms at 140 ev/s.
>    * Location-triggered passes 1,566 → 4.
>    * Throughput at the knee did not rise (about 174 ev/s): the 4 workers are
>      now CPU-bound (5.8 cores). Raw output:
>      `results/implemented/http4_release_and_ping_kick.txt`.
> 3. **Fewer round trips per ping.** `UPDATE ... RETURNING` replaces the
>    reload, so a ping is one transaction instead of two.
>    * `cpu --pings 1000`, interleaved A/B, 3 rounds. CPU ms per update:
>      2.49/5.08/3.35 before, 1.75/3.45/2.25 after (**-30 to -33%** in every
>      round).
>    * Wall ms: 5.32/10.62/6.74 before, 3.85/6.68/4.80 after.
> 4. **Recommendation 4, backward compatible.** `?include_total=false` skips
>    `count(*)`, and every page returns `next_cursor` for keyset paging
>    (`?cursor=`). Offset paging and `total` remain the default.
>
> Not yet done: HOT location updates (rec. 5), per-topic WebSocket
> subscriptions (rec. 6; filtering by role is in place), a connection budget
> (rec. 7), regional dispatchers (rec. 8) and zone locks (rec. 9).

> **Phase 3 (2026-12-22): see finding 6** (lock scalability options: what the
> dispatch lock protects, region locks, lock-free dispatch, region loops, and
> the event-ordering lock as the next bottleneck).

Tool: `python -m tools.audit.scale` (see `__main__.py`). Raw measurements:
`results/current/*.json` and `results/pre_commit_ordering/*.json`.

## How to read this

**Code versions.** `app/` changed while these measurements were being taken.
Event ids are now drawn at commit under `pg_advisory_xact_lock(7_142_003)`, and
role-based API keys were added.

* **current**: the working tree after those changes (runs from 20:33 to 21:23
  local time). This is everything in `results/current/` and the `cpu`/`db`/`ws`
  numbers.
* **pre-commit-ordering**: commit `156332e` (runs before 19:23, plus the
  1,000-courier diagnosis runs). This is `results/pre_commit_ordering/`.

**Environment.** 16 cores, 15 GB RAM, WSL2. PostgreSQL 16 in docker (`dds-dev-pg`)
with `shared_buffers` 128 MB, `/dev/shm` 64 MB and `max_connections` 100. The
database is `audit_scale`. **Other agents ran workloads on the same machine and
the same PostgreSQL server at the same time.** Load average ranged from 3 to 26
during the runs. Absolute numbers are therefore pessimistic and noisy. Key runs
were repeated (two `http4` runs with different seeds; four alternating
old/new CPU runs), and their spread is given. When two code versions are
compared in a load run, the comparison is **confounded by machine load**. Only
the single-threaded `cpu` runs compare versions fairly.

**Evidence labels.** **[M]** is measured here. **[E]** is an estimate derived
from measurements. **[C]** is from reading the code.

**Workload** (`_workload.py`, fixed seeds). There are 4 synthetic cities, each
30 × 30 km and at least 200 km apart. The fleet is N couriers, 60% busy at the
start, so the run begins in steady state. 60% of pickups come from hotspots and
drop-offs are 1–4 km away. Every courier pings every 7.5 s. Lifecycle steps are
compressed so that fleet utilisation stays at 0.6 as the load multiplier `m`
grows. Latency is measured from the **scheduled** time, so client-side
queueing counts and there is no coordinated omission. Each step runs for 30 s.
The production-default background sweep runs every 10 s, in each worker.
Instrumentation is monkeypatched into the workers (`_instrument.py`): lock
wait, lock hold (acquire → end of COMMIT), commit time, and productive versus
useless dispatch passes. PostgreSQL `pg_stat_activity` and `pg_locks` are
sampled every 100 ms. CPU is read from `/proc` for the app, the generator and
the backends serving `audit_scale`.

---

## Summary: the current ceiling

**[M]** One deployment saturates at about **200–275 events/s**, roughly 5
orders/s plus 267 pings/s. That is a fleet of **about 2,000 couriers pinging
every 7.5 s**.

* At 2× that rate, latencies reach tens of seconds in every configuration
  tested: in-process, 4 workers, 8 workers, zone locks, and the location-kick
  variants.
* 10,000 couriers pinging every 7.5 s would offer about 1,333 pings/s. The
  measured 10k-courier run saturated at **1/4 of that ping rate**.

**"Thousands of active couriers" is not supportable as built.**

The bottleneck is a combination of three things. The database is not one of
them: its CPU stayed at or below 1.2 cores in every run [M].

1. **The global dispatch lock.** 96–101% busy at saturation (lock-held time ÷
   wall time). **61–82% of the held time is location-update dispatch passes, and
   1 of 80,753 of those passes assigned anything** [M].
2. **Python CPU per request inside and outside the critical section.** About
   5–6 ms CPU for a location update and 15–20 ms for an order creation,
   single-threaded. Under load, the lock holder competes for its process's GIL,
   so hold times inflate 3–6×. This feedback loop is why the lock saturates
   abruptly [M].
3. **A connection-pool/threadpool deadlock (finding 0).** It turns overload into
   a 10-second stall and bursts of 503s, and in one run into a complete stop [M].

---

## Finding 0 (new, severe): connection-pool / threadpool deadlock under load

**Symptom [M].** These runs used `load --mode http --workers 4` without
`--release-conn`.

* Pre-commit-ordering, `B_http4_default`, 2,000 couriers:
  * at 275 events/s, p99 375 ms;
  * at 547 events/s, throughput **collapsed to 16 completed/s**, with 270 errors
    (503) in 30 s and lock busy 1%. Nothing was running.
* Current code: already at 139 events/s, 141 × 503 and ping p99 94 s.
* PostgreSQL showed **every connection of one worker "idle in transaction"** for
  10–30 s (last statement `SELECT couriers…`), with no active queries. The pool
  timed out every 10 s (`pool_timeout`), in batches equal to the pool size.

**Root cause [M, C].** A thread dump of the wedged worker (`kill -USR1`, handler
in `_app.py`) showed every AnyIO worker thread blocked in
`sqlalchemy/pool/impl.py _do_get` (pool checkout), called from
`app/dispatch.py update_courier → _load_courier`. The event loop was idle.

The connections were held by requests whose handler had **already returned**.
A command ends with a reload such as `_load_courier` or `session.refresh` after
its commit, which autobegins a transaction and keeps the pooled connection.
FastAPI 0.168 then validates a sync endpoint's response **in the threadpool**
(`fastapi/routing.py serialize_response → run_in_threadpool`). The
`get_session` close runs only after the response is sent.

So threads wait for connections, while the connections wait for threads. The
deadlock persists until `pool_timeout` turns it into 503s. Sizing the pool
equal to the threadpool (D24) does not prevent it. Any ratio can deadlock once
requests hold a connection past the handler.

**Prototype fix [M].** `--release-conn` commits the read-only transaction at the
end of each service command, which returns the connection before the response
is serialised.

* With 1,000 couriers at 283 events/s (pre-commit-ordering, 4 workers): p99 went from
  68.9 s to 375 ms, and 503s went from 174 to 0.
* With 2,000 couriers (current): the 10-second wedges disappeared. What remains
  is the lock/CPU saturation in finding 1.

All later `current` runs use `--release-conn`, so that they measure the next
bottleneck.

**Fix in the app (recommended).** End the transaction after the final reload in
every command, or close/expunge the session before returning. Alternatively,
return already-validated Pydantic models and release the session before
`return`. Add a regression test with `threadpool_size = pool size = 2` and 10
concurrent PATCH requests.

---

## Finding 1: global dispatch lock ceiling

Commands: `load --mode inproc --threads {8,32}` and
`load --mode http --workers {4,8} [--release-conn]`. Both used `--couriers 2000
--orders-per-s 5 --steps 0.5,1,2[,4]`. The 10k-courier run used `--couriers
10000 --orders-per-s 10 --steps 0.125,0.25,0.5,1`.

| run (code) | offered ev/s (orders + pings) | achieved | ping p50 / p99 ms | create p99 ms | lock busy | app / DB CPU cores |
|---|---|---|---|---|---|---|
| inproc 8 threads (pre) | 139 (2.6+133) | 139 | 7 / 131 | 175 | 15% | 0.59 / 0.13 |
| inproc 8 threads (pre) | 275 | **150** | 8,707 / 16,967 | 16,678 | 58% | 1.37 (GIL) / 0.15 |
| inproc 32 threads (pre) | 139 | 135 | 212 / 972 | 972 | 86% | 1.21 / 0.15 |
| http 4w, no fix (pre) | 275 (5.3+267) | 274 | 18 / 341 | 375 | 51% | 2.27 / 0.29 |
| http 4w, no fix (pre) | 547 | **16** (wedged) | 48,408 / 77,962 | 58,574 | 1% | 0.04 / 0.01 |
| http 4w + fix (current) | 139 | 139 | 15 / 1,566 (rep: 67 / 454) | 1,566 / 487 | 34% / 63% | 1.9–2.2 / 0.2–0.3 |
| http 4w + fix (current) | 275 | **196 / 206** (2 seeds) | 7,915 / 15,424 | 16,853 | 99% / 101% | 4.5–4.7 / 0.6 |
| http 8w + fix (current) | 275 | 273 | 310 / 3,052 | 2,293 | 96% | 5.26 / 0.49 |
| http 8w + fix (current) | 547 | 331 | 11,589 / 18,663 | 18,663 | 97% | 6.09 / 0.90 |
| http 4w + fix, **10k couriers** (current) | 169 (1.2+167) | 169 | 99 / 884 | 884 | 79% | 3.41 / 0.35 |
| same | 337 (2.5+333) | **200** | 10,535 / 24,841 | 24,841 | 98% | 4.62 / 0.61 |

**Where the lock time goes [M].** This is the share of total lock-held time,
with the mean hold in ms at low load. Current code is from `B_http4_release`
at m = 0.5; pre-commit-ordering is from `inproc_t8` at m = 0.5.

| operation | share | mean hold (current) | mean hold (pre) |
|---|---|---|---|
| location update → local dispatch pass (`location/kick`) | **61–82%** | 4.2 ms | 1.9 ms |
| `create_order` (insert + dispatch + commit) | 20–35% | 41 ms | 17.5 ms |
| delivered → local dispatch pass | 1–4% | 5.2 ms | 2.3 ms |
| background sweep (every 10 s per worker) | ≤ 2% | 10 ms | 17 ms |

* **Useless work [M].** Across all runs, **80,753 location-triggered dispatch
  passes ran under the global lock, and 1 assigned an order.** The cause is
  structural [C]. A waiting order already had no idle courier in range
  (process_queue's invariant), and a courier moving 0–80 m almost never brings
  a new order into a 10 km radius.
* **Hold time inflates under load [M].** At saturation, holds grow 3–6×: kick
  4 → 10–13 ms and create 41 → 80–100 ms (current, 4 workers). With 32
  in-process threads, kick holds are 12.6 ms against 1.9 ms with 8 threads. The
  lock holder is one of many Python threads in its process and waits for the
  GIL while it holds the cluster-wide lock. That is why adding threads or
  workers past the knee *lowers* throughput per lock-second.
* **PostgreSQL [M].**
  * Advisory-lock waiters (`pg_locks`, key 7142001): 0.0–0.4 on average below
    the knee; 16–30 at saturation (the queue of requests behind the lock).
  * **Event-ordering lock (key 7142003): 0.01–0.07 waiters on average.** It is
    not a bottleneck at these rates. It does lengthen every commit of an
    event-producing transaction, including the one under the dispatch lock.
    Mean commit time for `create_order` is 10–23 ms, and for `deliver` 16–31 ms
    (current, contended machine).
  * WAL waits (WALSync/WALWrite) average at most 0.7 backends.
  * DB CPU ≤ 1.2 cores. **PostgreSQL is not the bottleneck.**
* **Versions [M].** Single-threaded and uncontended (`cpu`, alternated twice),
  the current code costs about the same for a location update (4.6–6.0 against
  4.8–5.7 ms CPU). It costs 15–20% more for `create_order` (17.7–20.4 against
  15.0–17.3 ms) and for pickup (6.4–7.0 against 5.3–5.5 ms), which is plausibly
  the commit-time event insert. The larger gap between the current and
  pre-commit-ordering HTTP runs (for example, a 41 against 17.5 ms create hold
  at low load) is mostly **not** attributable to the code: those runs overlapped
  heavy load from other agents.

**Ceiling.**

* **[M]** About 2,000 couriers at a 7.5 s ping interval with about 5 orders/s.
  The knee is between 139 and 275 events/s (current) and between 275 and 547
  events/s (pre-commit-ordering, without the deadlock fix).
* **[E]** With uncontended holds (1.9 ms per kick, 17.5 ms per create), the lock
  alone would allow about 4× the 2,000-courier load. Python CPU per request
  (about 7–13 ms in HTTP mode, measured as app CPU ÷ requests) then binds at
  roughly 75–140 requests/s per core.

---

## Finding 2: what would zone-partitioned locks buy?

Prototype (`_instrument.py`, `--lock zone|zone_naive`), with 20 km cells:

* **`zone`** keeps today's guarantee. Each pass locks every cell intersecting
  the radius square around its point, in sorted order, plus a shared global
  key. The sweep and other full passes take the global key exclusively.
* **`zone_naive`** locks only the point's own cell.

| run (current, 2,000 couriers, 4 cities) | cells per pass | lock-held ÷ wall | achieved at offered 275 / 547 ev/s | app CPU |
|---|---|---|---|---|
| global lock, 4 workers | 1 | 99–101% | 196–206 / 397–447 | 4.5–4.7 |
| `zone`, 4 workers | **3.96** | 174% / 166% | 176 / 209 | 5.26 |
| `zone_naive`, 4 workers | 1.00 | 219% / 205% | 176 / 266 | 5.42 |
| global, 8 workers | 1 | 96% / 97% | 273 / 331 | 5.3–6.1 |
| `zone`, 8 workers | 3.96 | 193% / 191% | 249 / 314 | 7.24 |

* **[M]** Partitioning works mechanically. About 2 dispatch passes held locks
  concurrently, and there was no deadlock. Every run ended with 0 couriers
  holding two orders and 0 busy couriers without an order.
* **[M]** Partitioning **did not raise throughput here**, because the app was
  CPU-bound (5–7 cores of Python on a shared machine).
* **[C/M]** Partitioning inside a metro is weak.
  * A correct partition must serialise any two passes whose search areas
    overlap. With R = 10 km, that means locking every cell in a 20 km square.
  * With 20 km cells, a pass locks **4 cells on average (3.96 measured)**. A
    30 km city is only about 2×2 cells, so each pass locks roughly the whole
    city.
  * Real parallelism is about the number of independent metros [E].
  * Smaller cells lock more of them; for example, 5 km cells lock 25 per pass.
* **Correctness hazards [C].**
  1. **Border orders.** `zone_naive` reintroduces the lost wake-up the lock
     exists to prevent. An order being created in cell A is invisible to a
     courier freed just across the border in cell B, so the order is queued
     until the next sweep, up to 10 s. The runs showed 0 sweep-repaired
     assignments, but this workload does not target borders. **Not
     demonstrated; a targeted race test is needed before relying on either
     variant.**
  2. **Couriers moving between zones.** Harmless for safety (CAS on the courier
     row plus the unique index), but they produce lost claims and re-plans.
     There were 0 lost claims in these runs.
  3. **Sweep.** It must take the global key exclusively, which stalls every
     zone for its duration: 10–58 ms per sweep per worker every 10 s.
  4. **Event-ordering lock.** It is global again at commit time, so zone
     partitioning cannot scale event-producing commits past that lock.

---

## Finding 3: location update path

Commands: `load --mode http --workers 4 --release-conn --kick {always,precheck,never}`.

| current, 4 workers | lock busy at 139 / 275 ev/s | ping p99 at 139 ev/s | achieved at 275 / 547 ev/s |
|---|---|---|---|
| `always` (today) | 34–63% / 99–101% | 454–1,566 ms | 196–206 / 397–447 |
| `precheck` (unlocked EXISTS for waiting orders nearby; skip if none) | **9%** / 70% | 192 ms | 213 / 224 |
| `never` (pings never dispatch; upper bound for decoupled ingestion) | **13%** / 74% | 233 ms | **275** / 316 |

* **[M]** Removing the kick cuts lock usage at the same load by 3–5×, with no
  loss of assignments (1 in 80,753 kicks was productive). Without it, the
  service becomes purely CPU-bound: 4.8–5.2 cores for 4 workers.
* **[M]** Cost of one location update, single-threaded and uncontended
  (`cpu --profile`): 4.6–6.0 ms CPU and 9–13 ms wall. This is about 2.75
  transactions per ping, with about 4 statements, 2.75 commits and **2.75 pool
  `pre_ping` round trips** (one per checkout, `pool_pre_ping=True`). The
  `psycopg wait` frame accounts for 41% of profiled time.
* **[M]** Every location update is a **non-HOT** update (see finding 4).
* **Hazard of `precheck` [C].** It shares the `zone_naive` race: an order
  still uncommitted is invisible. It is bounded by the sweep.
* **The better design [E].** Dispatch only on *availability transitions* and
  moves of more than X km. A courier's own pings would then never take the
  dispatch lock: write the position, without a reload, in one statement. Better
  still, ingest positions into a separate high-churn store and batch-flush.

---

## Finding 4: database at volume

Command: `db --orders 3000000 --couriers 10000 --pings 5000`. The dataset is
3.0M orders with one event each, plus 10k couriers. Seeding takes about 2
minutes. Parallel `VACUUM` needs more than 64 MB of `/dev/shm`, which docker
does not provide by default (the run failed until parallel maintenance was
disabled).

| query (EXPLAIN ANALYZE BUFFERS, median of 3) | ms | plan |
|---|---|---|
| list page 1 (rows) | 0.04 | index scan `ix_orders_created_id` |
| **list total `count(*)`, all orders (runs on every `GET /orders`)** | **117** | parallel index-only scan |
| **list total `count(*)`, `status=delivered`** | **193** | **parallel seq scan**, 40k buffers read |
| `count(*)`, `status=assigned` | 0.37 | index |
| offset 10k / 100k / **1M** | 2.2 / 14.7 / **192** | index scan, walks the offset |
| **keyset page after row 1M** | **0.04** | index scan, 4 buffers |
| list by `status=delivered`, offset 100k | 18 | |
| list by courier (page + count) | 0.05 + 0.05 | index |
| WS replay `since` max−100 / max−1M (500 rows) | 0.03 / 0.16 | PK range |
| order history | 0.03 | `ix_order_events_order_id` |
| metrics (active orders by status) | 0.47 | index |
| service: create_order / location update / sweep | 20.7 / 13.4 / 13.8 (wall) | all dispatch-path SELECTs are index scans (0.01–0.06 ms) |
| sweep `_repair` anti-joins | 4.6 + 3.7 | **seq scan** on `couriers` (10k rows): grows with the fleet |

**Sizes at 3M orders [M].**

* `orders` 335 MB; `order_events` 313 MB.
* Order indexes total about 960 MB: `ix_orders_merchant_created` 240 MB (new),
  `ix_orders_courier_created` 199, `ix_orders_created_id` 193,
  `ix_orders_status_created` 166, PK 141.
* About 220 bytes per order across tables and indexes [E]. At 50k orders a day
  that is about 4 GB a year. Indexes are 1.5× the heap.

**HOT updates [M].** 5,000 location updates on `couriers` gave **0 HOT of
5,051 updates**. `ix_couriers_available_lat_lon` grew 160 KB.

* Cause: `lat`/`lon` are indexed in the partial index, and `status` is in its
  predicate. Every ping therefore writes new entries in all three courier
  indexes.
* A probe copy without the (lat, lon) index and with `fillfactor=90` got
  **4,956 HOT of 4,956**, with 0 index growth.
* At 1,333 pings/s that is [E] about 1,333 index-entry writes per second per
  index, plus dead tuples. The small, hot `couriers` table will need aggressive
  autovacuum, or location should move out of it.

**Connections [C/M].**

* Defaults are a pool of 10 + 30 overflow per worker, plus 1 LISTEN connection
  and the sweep (which shares the pool). That is up to 41 per worker against
  `max_connections` = 100, so **only 2 workers fit on default settings**; 3
  would exceed it.
* Measured peaks: 45 connections with 4 workers capped at 10 each, and 57–58
  with 8 workers capped at 6.
* PgBouncer (transaction mode) or capping the per-worker pool is required for
  more than 2 workers. Advisory xact locks and `LISTEN` constrain that choice:
  LISTEN needs a session connection.

---

## Finding 5: WebSocket fan-out (one worker)

Command: `ws --clients 100,500,1000 --rates 10,50,200 --seconds 15`. Clients ran
in 8 processes and used 0.15–1.46 cores, so they were not the bottleneck. The
"delivered" column counts messages received within the window plus 3 s.

| clients × events/s | msgs/s | delivered | p50 / p95 / p99 ms | server CPU |
|---|---|---|---|---|
| 100 × 10 | 1k | 100% | 9 / 15 / 16 | 0.09 |
| 100 × 50 | 5k | 100% | 9 / 15 / 18 | 0.48 |
| 100 × 200 | 20k | 45% | 4,468 / 9,577 / 10,535 | **1.00** |
| 500 × 10 | 5k | 100% | **412 / 1,566** / 1,703 | 0.79 |
| 500 × 50 | 25k | 21% | 7,915 / 14,022 | 1.00 |
| 1000 × 10 | 10k | 60% | 5,406 / 8,707 | 1.00 |
| 1000 × 200 | 200k | 2% | 9,577 / 16,967 | 1.00 |

* **[M]** One worker delivers about **5,000–9,000 client messages/s**, then
  saturates one core and lags by seconds.
* **[M]** Cost depends on the client count, not only on message volume: 500
  clients × 10 events/s is much worse than 100 × 50.
* **[C]** Each client's loop creates a task and an `asyncio.wait` per event, and
  `resolve(key)` re-checks the key in a thread every `api_key_cache_seconds`
  per client.
* **[C]** Every event is still enqueued to every subscriber, and per-caller
  filtering (`EventFilter`) happens after the wake-up. Narrow subscriptions,
  such as a customer following one order, therefore cost as much as
  subscribing to everything.
* **[E]** Example: 5 orders/s × about 4 events per order = 20 events/s. With
  1,000 tracking customers that is 20k messages/s, about 3 workers' worth just
  for fan-out. Capacity scales about linearly with workers, since each worker
  LISTENs and fans out independently; that is not measured here.

---

## Recommendations, ranked by measured benefit ÷ complexity

| # | change | evidence | benefit | complexity |
|---|---|---|---|---|
| 1 | **Release the DB connection before returning from every command** (finding 0) and add a regression test | [M] wedge removed: p99 68.9 s → 375 ms at 283 ev/s | removes collapse-by-overload | low |
| 2 | **Take location pings off the dispatch lock**: dispatch only on becoming available or moving more than X km; a single-statement position write without a reload | [M] lock 34–63% → 9–13% at the same load; 1 of 80,753 kicks productive | lock headroom 3–5×; ping p99 ÷2–7 | low |
| 3 | **Shrink the critical section**: no `pool_pre_ping` per checkout (use `pool_recycle` plus error retry); fewer reloads; plan outside the lock and claim with the existing CAS + unique index | [M] holds are mostly Python and round trips (holds inflate 3–6× under GIL contention; DB ≤ 1.2 cores) | [E] 2–3× lock capacity | medium |
| 4 | **Keyset pagination; drop the exact `total`** (or estimate it, or cap it) | [M] 117–193 ms → 0.04 ms at 3M orders; offset 1M 192 ms | list endpoints O(1) | low (API change: cursor) |
| 5 | **Make courier location updates HOT**: drop `lat, lon` from the indexed columns (or move positions to their own table or store), `fillfactor` 90 | [M] 0% → 100% HOT; no index growth | [E] less WAL, bloat and vacuum on the hottest table | low–medium |
| 6 | **Per-topic WebSocket subscriptions** (by order, merchant or courier), filtered before enqueueing; cheaper per-client loop; key recheck not per client per second | [M] about 5–9k msgs/s per worker; per-client overhead dominates | O(interested clients) instead of O(all clients) | medium |
| 7 | **Connection budget**: cap the per-worker pool, or PgBouncer for request traffic plus a direct connection for LISTEN | [C/M] defaults exceed `max_connections` at 3 workers | allows scaling out workers | low–medium |
| 8 | **Single dispatcher per region (P2-1) instead of request-path locking**: requests enqueue, and one loop per region assigns in batches | [E] removes lock convoys; the lock holder is never GIL-starved by request threads | the real path past about 2k couriers per region | high |
| 9 | **Zone-partitioned locks** (cells ≥ 2R, sorted multi-cell locks, exclusive sweep) | [M] works but gave no throughput gain while CPU-bound; inside a metro a pass locks about 4 cells, which is the whole city | ≈ number of independent metros | medium, with hazards (finding 2) |

**Ideal order.** Items 1, 2 and 4 together are a few days of work. They move the
ceiling from about 2k couriers per deployment to an estimated 5–8k on this
hardware [E], bounded then by Python CPU per request. Beyond that, item 8 (or
item 9 per metro) is needed, plus more workers, which in turn need item 7.

## Reproducing

```bash
export AUDIT_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_scale
python -m tools.audit.scale load --mode http --workers 4 --couriers 2000 --orders-per-s 5 \
    --steps 0.5,1,2,4 --step-s 30 --history 100000 [--release-conn] [--kick never] [--lock zone]
python -m tools.audit.scale load --mode http --workers 4 --couriers 10000 --orders-per-s 10 \
    --steps 0.125,0.25,0.5,1 --step-s 30 --history 100000 --release-conn
python -m tools.audit.scale load --mode inproc --threads 8 --couriers 2000 --steps 0.5,1,2
python -m tools.audit.scale cpu [--profile]
python -m tools.audit.scale db --orders 3000000 --couriers 10000 --pings 5000
python -m tools.audit.scale ws --clients 100,500,1000 --rates 10,50,200
```

To capture stacks of a stalled worker during a load run, set
`SCALE_KEEP_STATS=1`, then run `kill -USR1 <worker pid>`. The dump goes to
`stacks-<pid>.txt` in the run's stats directory.

---

## Finding 6: lock scalability options (phase 3)

Measured 2026-12-22, 00:59-02:08 local time. Raw output is in `results/phase3/`:

* `*.txt`: one file per run. The first line holds the start time, the load
  average and the `git diff app | sha256sum` prefix.
* `*.json`: full measurements.
* `superseded/`: runs of prototype versions later found faulty, kept as
  evidence.
* `race.txt`: the race checks.

Code: `_strategies.py` (lock modes), `_race.py` (race checks), `_summary.py`
(tables), flags in `__main__.py`.

**Read this first.**

* **Noise.** Other projects' processes used up to about 14 cores during these
  runs, and the load average ranged from **5 to 40**. Identical baseline
  configs gave very different absolute results: with the global lock at
  184 offered ev/s, four runs completed 181-185 ev/s and two completed only
  75 and 137. Configs were interleaved.
  * **Cross-mode throughput claims use only the `w3` batch** (one round, load
    8-14, a single app version).
  * The `w1`/`w1b` rounds are used for mechanism metrics (lock-hold shares,
    waiter counts by key) and corroboration.
* **Moving app.** `app/` changed during the study (order timing columns, the
  `planned` policy). The default policy stayed `cost`. App hashes:
  * `w1`: a82a9c6 and a9e93b7;
  * `w1b`: 45873ed, 5208bed and 4159118;
  * **all of `w3`: 4159118**, including the final baseline re-run
    `w3_A_global_end`.
* **Workload W (orders-heavy, so the dispatch lock binds before CPU does).**
  * 2,000 couriers in 4 cities, `--orders-per-s 10 --ping-interval 30`.
  * 8 uvicorn workers, pool 4+2 per worker, `--release-conn`.
  * Steps of 30 s: m = 2 and 3 (also 4 and 6 in `w1*`). m = 2 is 20 orders/s
    + 133 pings/s + 40 lifecycle ev/s = 184 ev/s. m = 3 is 30 orders/s, about
    285 ev/s.
  * Location kicks are rare in the current app (1 km threshold), so
    `create_order` dominates the lock: 88-94% of held time under the global
    lock [M].
* **"assign" latency** runs from `orders.created_at` to the first `assigned`
  event (app clock).
  * Under the global lock, `created_at` is taken *after* the lock is acquired,
    so it excludes lock wait. The client-side `create` latency is the
    end-to-end figure there.
  * For `loop`, end-to-end ≈ create + assign.

### 6.1 What the dispatch lock actually protects (race checks)

Command: `python -m tools.audit.scale race --lock MODE --rounds 100` on
`audit_scale_race`, with the sweep off. The full invariant set
(`app.invariants`, quiescent) runs after every round.

Scenarios:

* **wakeup**: an order is created next to a courier that a concurrent
  delivery is freeing.
* **border**: the same, across a region border, 2.2 km apart.
* **hot**: 8 concurrent orders and 1 free courier.
* **swarm**: 6 concurrent deliveries into a cluster of 6 queued orders.
* **offline_cancel**: see 6.6.

| mode | wakeup: lost wake-ups | border: lost | hot: exactly 1 assigned | swarm: all assigned | deadlocks (40P01) |
|---|---|---|---|---|---|
| `global` (today) | 0/100 | 0/100 | 100/100 | 100/100 | 0 |
| `region` (lock every region within R of the point) | 0/100 | 0/100 | 100/100 | 100/100 | 0 |
| `region_naive` (own region only) | 0/100 | **78/100** | 100/100 | 100/100 | 0 |
| `region_naive` + create split | 0/100 | 0/100 | 100/100 | 100/100 | 0 |
| `none_unsafe` (no lock; dispatch inside the insert transaction) | **94/100** | **88/100** | 100/100 | 100/100 | 34 |
| `none`, v1: blocking CAS, several claims per transaction | 0/100 | 0/100 | 100/100 | 100/100 | **21** |
| `none`, v2: SKIP LOCKED claims (rejected) | **2/100** | 0/100 | 100/100 | **51/100** (49 rounds left 1-3 orders waiting) | 0 |
| **`none`, final: one claim per transaction, blocking CAS** | **0/100** | **0/100** | 100/100 | **100/100** | **0** |
| **`loop`** (50 ms ticks) | 0/100 | 0/100 | 100/100 | 99/100 at a 0.65 s check (see point 5) | 0 |

**Conclusions.**

1. **Double assignment is prevented without the lock [M, C].** The prior claim
   is confirmed.
   * No mode, not even `none_unsafe`, ever produced a courier with two active
     orders or a busy courier without an order. No `hot` round ever assigned
     more than one order. That covers over 1,100 race rounds and every load
     run below.
   * Reason [C]: `_apply_assignment` claims the order with `UPDATE ... WHERE
     status IN (pending, queued)` and the courier with `UPDATE ... WHERE
     status = 'available'`, both inside one savepoint.
   * Under READ COMMITTED, a concurrent claimer blocks on the row lock, then
     re-evaluates the WHERE clause against the committed row. The loser
     matches 0 rows and its savepoint rolls back.
   * `uq_orders_active_courier` backs this up.
2. **The lock's real job is preventing lost wake-ups [M].** It is needed only
   because `create_order` dispatches *inside the transaction that inserts the
   order*.
   * A courier freed at the same moment runs its pass before the new order is
     visible.
   * The order's own pass ran before the courier was free.
   * Without the lock, 94 of 100 wakeup rounds lost the wake-up.
3. **"Commit first, dispatch after" removes the hazard without any lock
   [M, C].**
   * Deliveries, PATCH and registration already dispatch after commit; only
     `create_order` doesn't.
   * If every pass starts after its triggering change has committed, then of
     two concurrent triggers, the one that commits second starts its pass
     after both commits and sees both.
   * Measured: 0/100 lost wake-ups for `none`, and for `region_naive` with
     the create split.
   * The 10 s sweep remains the backstop if a pass fails.
4. **Lock-free passes that claim several pairs in one transaction deadlock
   [M].**
   * Rate: 21 per 100 swarm rounds, and 53-156 per 30 s step in load runs
     where the sweep's full pass also ran. Each deadlock costs
     `deadlock_timeout` (1 s).
   * SKIP LOCKED avoids the deadlocks but **loses wake-ups**: a failed claim
     keeps the courier row locked, so both passes back off.
   * **Committing each successful claim on its own** gave 0 deadlocks and 0
     lost wake-ups. Each transaction then holds one order row, then one
     courier row, locked in that order everywhere.
5. **`loop` [M].**
   * In 1 of 100 swarm rounds, 2 orders were still waiting 0.65 s after the
     deliveries.
   * The loop guarantees bounded latency (event-driven ticks plus a full
     regional pass every 2 s), not immediacy.
   * Not a proven loss: calling it one would need a longer check window.

### 6.2 Throughput and latency (load runs)

Data: the `w3` batch (one round, load 8-14, app 4159118). `noevlock` removes
the event-ordering lock and is **an upper bound only**: event ids then no
longer follow commit order, which breaks `/ws/orders?since=` resume (see 6.3).

| run | m | offered → done ev/s | create p50 / p99 ms | ping p99 ms | assign p50 / p99 ms | dispatch-lock busy | advisory waiters (key 7142001 / 7142003) | app CPU cores |
|---|---|---|---|---|---|---|---|---|
| A global (today), start of batch | 2 | 184 → 181 | 375 / 3,692 | 2,293 | 32 / 90 | 99% | 7.9 / 0.4 | 2.58 |
| | 3 | 283 → 286 | **5,947 / 11,589** | 10,535 | 24 / 74 | 100% | 41.0 / 0.7 | 3.15 |
| A global, **end of batch** (re-run) | 2 | 185 → 185 | 256 / 2,084 | 1,177 | 26 / 90 | 92% | 6.9 (both keys) | 2.43 |
| | 3 | 291 → 291 | **1,294 / 4,468** | 4,062 | 22 / 61 | 100% | 36.8 (both keys) | 3.63 |
| A global + noevlock | 3 | 289 → 289 | 2,084 / 5,406 | 4,915 | 22 / 1,424 | 100% | 40.5 (both keys) | 3.74 |
| D none (commit first, one claim per transaction) | 2 | 186 → 186 | 192 / 454 | 282 | 90 / 175 | 2% (sweeps) | 0.1 / 2.7 | 2.35 |
| | 3 | 286 → 286 | **4,062 / 9,577** | 9,577 | 412 / 804 | 25% | 0.5 / **35.7** | 3.40 |
| D none + noevlock | 2 | 185 → 185 | 131 / 972 | 731 | 67 / 233 | 3% | 0.0 | 2.97 |
| | 3 | 290 → 290 | **256 / 1,566** | 549 | 109 / 233 | 8% | 0.1 | 5.12 |
| E loop, 100 ms | 2 | 184 → 184 | 131 / 412 | 256 | 233 / 1,177 | 2% | 0.0 / 5.2 | 2.98 |
| | 3 | 279 → 279 | 2,084 / 4,468 | 4,062 | **10,535 / 27,325** | 1% | 0 / **39.6** | 3.74 |
| E loop, 100 ms + noevlock | 2 | 184 → 184 | **35 / 375** | 412 | 119 / 341 | 1% | 0.0 | 2.78 |
| | 3 | 288 → 288 | **212 / 499** | 549 | 454 / 2,774 | 2% | 0.0 | 5.74 |

**Post-run checks, every `w3` run [M]:**

* 0 couriers with two active orders and 0 busy couriers without an order.
* 0 invariant violations (checked in one REPEATABLE READ snapshot; see 6.6).
* 0-5 assignments made by the sweep.
* Exception: `loop` without the event-lock fix ended with 638 orders still
  `pending`, an assignment backlog (see 6.4).

**Corroboration from `w1`/`w1b`** (8 runs, load 5-40, noisier):

* **Global lock.** The knee lay between 20 and 30 orders/s at 8 workers in
  every run.
  * The lock was 99-101% busy, with 36-43 waiters on 7142001 at m ≥ 3.
  * Mean create hold was 38-41 ms at load 5-10 and 63-109 ms at load 12-28:
    the GIL/CPU inflation from finding 1 again.
* **B: shrinking the critical section.** The order is committed first and
  then dispatched under the global lock, with no `pool_pre_ping`. Not worth
  doing alone.
  * The create-pass hold was 29-35 ms, against 39-109 ms for the combined
    create transaction in the same rounds. The insert, its event write and
    its commit leave the lock [M].
  * Throughput did not improve. The lock was still 96-100% busy at m = 2 in
    both rounds [M].
  * Delivered-kick passes now see committed but unplanned `pending` orders,
    and their holds grew from 4-5 ms to 14-64 ms [M].
* **C: region locks.** One key per city; a region counts as touched if the
  point is within R of it (boundary safety); the global key is taken shared;
  the sweep and full passes take the global key exclusively.
  * Summed lock-held time reached only **106-120% of wall time** with 4
    disjoint cities [M]: barely more than one pass at a time.
  * Throughput was no better than the global lock in the same rounds.
  * Causes [C/M]:
    1. Each worker's sweep takes the global key *exclusively* every 10 s.
       PostgreSQL queues later shared requests behind a waiting exclusive
       one, so 8 sweepers keep draining every region.
    2. The event-ordering lock is still global (6.3).
    3. CPU/GIL inflation, as in finding 2.
* **`none` and `loop` were the only modes that kept up with m = 2 in the
  noisiest round.** In `w1b` r2 they completed 185 and 180 of 184-186 offered
  ev/s; the global lock completed 137.

### 6.3 The next bottleneck: the event-ordering lock (7_142_003)

**[M]** Once dispatch stops serialising requests, every event-producing commit
(create, assignment, pickup, delivery) queues on the event-ordering lock. At
30 orders/s:

* **35.7-39.6 waiters** on key 7142003, against 0.4-0.7 under the global
  dispatch lock (which let one writer through at a time).
* COMMIT of `create_order` or `picked_up` takes **395-510 ms**, against
  10-26 ms under the global lock.
* Removing the lock (upper bound) cuts create p50 at the same offered load
  from 4,062 to 256 ms for `none`, and from 2,084 to 212 ms for `loop`.

**[C]** What runs under the lock (`app/events.py _insert_staged` and the
`before_commit` hook):

1. the lock statement;
2. `INSERT ... RETURNING`;
3. **one `pg_notify` round trip per event**;
4. COMMIT, with its WAL flush.

That is 4-5 round trips, issued by a Python thread competing for its process's
GIL. **[E]** At about 8 ms per hold, that caps a deployment at about 120
event-producing commits/s (≈ 40 orders/s, counting pickup and delivery),
whatever the dispatch design.

**[M] Both locks must go together.**

* Removing only the global dispatch lock buys about one load step here (from
  20 to somewhat under 30 orders/s).
* Removing only the event lock buys nothing: A + noevlock still saturates the
  dispatch lock at m = 3.

### 6.4 The per-region dispatch loop

**Prototype.** Requests only write: `create_order` commits a `pending` order
and returns, and no request runs a dispatch pass.

* **Leader election.** One leader per region, elected with a session-level
  `pg_try_advisory_lock(region key)` on a dedicated connection. Each process
  leads at most ceil(regions / workers) regions. In every run, leadership
  spread 1-1-1-1 over 4 of the 8 workers [M].
* **Ticks.** Every 100 ms, one pass plans:
  * new (`pending`) orders whose pickup lies in the region;
  * `queued` orders within R of couriers freed since the last tick. These are
    found by **tailing `order_events` by id**: ids are drawn in commit order
    under the event lock, so the cursor never skips an event [C];
  * every 2 s, all waiting orders in the region. This covers couriers freed
    without an order event (PATCH, registration).
* Each claim commits on its own (6.1), and the sweep only repairs.

**Results [M].**

* **Request path: the best of all modes.**
  * With the event-lock fix (upper bound): create p99 375-499 ms and ping p99
    412-549 ms at 184-288 ev/s.
  * Without it: done ≈ offered up to m = 6 in `w1b` r2 (499 ev/s done for 484
    offered), while the global lock collapsed in the same round.
* **Order-to-assignment latency** (with noevlock):
  * p50 119 ms / p99 341 ms at m = 2, and p50 454 ms / p99 2,774 ms at m = 3.
  * Tick p50 was 29-67 ms and p99 212-1,294 ms: the loop shares the GIL with
    request threads.
  * For comparison, the global lock's assign step itself takes 22-32 ms, but
    at m = 3 the client first waits 1.3-5.9 s (p50) for the lock.
* **Lost claims: 0** in every loop run, because each region has one planner.
  `none` had 61-1,189 per 30 s step: concurrent passes pick the same nearest
  courier, and each loss costs a re-plan round.
* **Without the event-lock fix, the loop starves.**
  * Each per-claim commit waits behind about 37 request commits.
  * Ticks stretched to 9-52 s.
  * 638-3,274 orders were left `pending` at the end of the run.
* **Failure modes found while building it** (see `superseded/`):
  1. The sweep's cross-region full pass, under the global lock, held the lock
     for 1.4 s and deadlocked with the loops: up to 156 deadlocks per 30 s
     step.
  2. Re-planning the whole regional backlog on every tick, which is
     O(backlog), made ticks take seconds under overload.
  3. Truncating tables under a running loop deadlocked. This affects the test
     harness only.

### 6.5 Contention summary

| mode (w3, m = 3) | waiters on 7142001 (dispatch) | waiters on 7142003 (events) | mean COMMIT, create_order |
|---|---|---|---|
| global | 36.8-41.0 | 0.7 | 10 ms |
| none | 0.5 | 35.7 | 395 ms |
| loop | 0 | 39.6 | 504 ms |
| none + noevlock | 0.1 | - | 38 ms |

Per-operation hold-time histograms and the per-key waiter samples (taken every
100 ms) are in each run's `.txt` and `.json`.

### 6.6 Correctness hazards in the current app code

> **Status: 1 and 2 are fixed in `app/`.**
>
> * **Hazard 1:** `update_courier` now locks the held order before the
>   courier. On re-running `race --lock global --scenarios offline_cancel`
>   for 100 rounds, there were 0 rounds slower than 500 ms and no violations.
>   The deterministic test is
>   `tests/test_concurrency.py::test_going_offline_locks_the_order_before_the_courier`
>   (mutant L2).
> * **Hazard 2:** `python -m app.invariants` uses
>   `check_invariants_snapshot` (REPEATABLE READ). The test
>   `test_invariant_check_sees_one_snapshot` injects a commit between the
>   checker's statements. With the snapshot the checker reports no
>   violation; under READ COMMITTED it reports one.

1. **Lock-order inversion between "courier goes offline" and "cancel its
   order" [M].**
   * `update_courier` locks the courier row, then `_unassign_for_offline`
     locks its order.
   * `advance_order` with a terminal target locks the order, then updates the
     courier.
   * Measured with `race --lock global --scenarios offline_cancel`: **74 of
     100 rounds deadlocked** (PostgreSQL 40P01). Each stalled for about 1 s
     before `_retry` succeeded. The final state was always consistent.
   * Fix: when going offline with an order, lock the order first, then the
     courier, and re-check.
2. **`python -m app.invariants` reports false violations on a live system
   [M/C].**
   * It reads couriers, orders and events in separate READ COMMITTED
     statements.
   * A command that commits in between shows up as, for example, "order X is
     pending but its last event says assigned". This was seen in a lock-free
     load run, and disappeared once the check ran in a single REPEATABLE READ
     snapshot.
   * Fix: run `check_invariants` in a REPEATABLE READ transaction.
3. **The event-ordering lock is taken inside the dispatch lock [C]**, at
   commit.
   * Any wait on 7142003 lengthens the dispatch-lock hold, which couples the
     two queues.
   * Harmless at today's waiter counts (0.3-1.6).

### 6.7 Recommendation (ranked)

| # | change | evidence | expected effect | risk / cost |
|---|---|---|---|---|
| 1 | **`create_order` commits first and dispatches in a second transaction** (as deliveries already do), and **each assignment claim commits on its own** | [M] 0/100 lost wake-ups and 0 deadlocks without any lock; CAS + unique index carry safety | removes the *correctness* need for the dispatch lock | low; API unchanged (create still returns `assigned` when it can); one more transaction per order |
| 2 | **Shrink, then remove, the event-ordering lock.** Short term: one `pg_notify` per transaction (or a bare wake-up NOTIFY, with listeners reading by id), and take the lock in the same statement as the INSERT, so a hold is 1 round trip + COMMIT. Proper fix: drop the lock, store `pg_current_xact_id()` on each event, and have replay/tail readers read only events whose writer xid is below `pg_snapshot_xmin(pg_current_snapshot())` (the transactional-outbox horizon). Resume stays gap-free and writers are no longer serialised | [M] 36-40 waiters and 0.4-0.5 s commits once dispatch is unlocked; upper bound without the lock: create p50 4.1 s → 0.26 s | removes the ceiling every dispatch design hits next ([E] about 120 commits/s today) | medium; touches the WebSocket resume contract and needs its own race tests |
| 3 | **Then drop the dispatch lock from request paths** (`none`) | [M] with 1 and 2: 290 ev/s at create p99 1.6 s, against create p50 1.3-5.9 s under the global lock; app CPU 5.1 cores (scales with workers) | at least 1.5× before CPU binds (measured up to 30 orders/s; higher untested) | low after 1 and 2; only sweeps keep the lock |
| 4 | **Per-region dispatch loop** (design below), the target architecture, **after** 1 and 2 | [M] best request latency (create p99 0.4-0.5 s), 0 lost claims, assignment p50 0.1-0.5 s. It is also what the `planned` policy needs: held orders are re-planned on a clock rather than on requests | the request path becomes write-only, and planner cost leaves the request threads | medium to high; API change: create returns `pending` |
| 5 | Fix the offline/cancel lock order, and run `check_invariants` in one snapshot | [M] 74/100 deadlocks; false positives | removes 1 s stalls and false alarms | low |
| - | Region-scoped advisory locks | [M] 1.06-1.2× lock concurrency with 4 disjoint cities; no throughput gain | not recommended: change 1 makes them unnecessary for correctness, and they keep convoys (exclusive sweeps) | |
| - | SKIP LOCKED claims | [M] lost wake-ups (2/100) and stranded orders (49/100 swarm rounds) | rejected | |
| - | Microservices or a message broker | not needed: PostgreSQL CPU stayed at or below 1.2 cores. The bottlenecks are two advisory locks plus Python CPU | | |

**Concrete design for item 4 (the region loop).**

* **Regions.**
  * A `regions` table (id, polygon or box).
  * `orders.region_id` is computed at insert from the pickup point. Regions
    partition the map: every order belongs to exactly one region, and points
    outside every region go to a catch-all region.
  * Index `(region_id, created_at) WHERE status IN ('pending', 'queued')`.
* **Leader election.**
  * Per region, `pg_try_advisory_lock(base + region_id)` on a dedicated
    session connection (not through PgBouncer in transaction mode).
  * Retry every 1 s, and lead at most ceil(regions / workers) regions per
    process.
  * The leader checks its session every second and steps down on any error.
  * Split brain is **safe**: an old leader still running after its session
    died only wastes work, because claims are CAS + unique index.
  * An alternative that also works behind PgBouncer: each tick takes
    `pg_try_advisory_xact_lock(region)` in its own transaction.
* **Tick.**
  * Every 100 ms (or on NOTIFY), plan:
    * new `pending` orders in the region;
    * `queued` orders near couriers freed since the event cursor;
    * every 2 s, a full regional pass.
  * Then run the policy: today's `cost`, or `planned` with holds.
  * Each claim commits on its own. Alternatively the whole tick commits once,
    but only if the region has a single writer (no other dispatcher touches
    its orders). That also cuts event-lock acquisitions by the number of
    assignments.
* **Boundaries.**
  * Orders are owned by region, but courier candidates are not restricted: a
    courier near a border can be claimed from either side.
  * If two leaders race for one courier, the courier CAS resolves it: one
    wins, the other re-plans. No boundary lock is needed.
  * The region-lock alternative needs "lock every region within R of the
    point". Locking only the point's own region lost 78/100 border wake-ups
    [M].
* **Sweep.** Repair only (stranded couriers, orphaned assignments). It never
  runs a cross-region dispatch pass while loops run.
* **Failure handling.**
  * If a leader dies, its lock is released with its session, and another
    process takes over within about 1 s.
  * Nothing is lost: all work is derived from table state plus the event
    cursor. A new leader starts the cursor at `max(id)`, and the 2 s full pass
    catches anything in between.
  * Tick errors are counted and the loop continues. Failed claims are
    re-planned on the next tick.
* **API.**
  * `POST /orders` returns `pending` immediately; clients follow the
    WebSocket or the order history for `assigned`.
  * This is a breaking change. Document it, or offer `?wait_ms=` to long-poll
    for the assignment.

**Tests that would prove it:**

1. The `race` scenarios from this study (wakeup, border, hot, swarm,
   offline_cancel) as PostgreSQL integration tests against the app's real
   code, with the sweep off.
2. Leader failover: kill the leader's session (`pg_terminate_backend`)
   mid-run. Assert that another process leads within 2 s and that no order
   waits longer than the bound.
3. Split brain: two leaders for one region. Assert the invariants hold and
   nothing is assigned twice.
4. Event cursor: under concurrent commits, every delivered event is seen
   exactly once.
5. The quiescent invariant "no waiting order with an idle courier in range"
   holds within the tick + full-pass bound after a load burst.
6. This tool's `load` with the new mode, comparing create and assign latency
   with the numbers above.

### Commands

```bash
export AUDIT_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_scale
W="--mode http --workers 8 --pool-size 4 --max-overflow 2 --couriers 2000 --orders-per-s 10 \
   --ping-interval 30 --steps 2,3 --step-s 30 --history 100000 --release-conn"
python -m tools.audit.scale load $W --lock global                                 # A (today)
python -m tools.audit.scale load $W --lock global --create-split --no-pre-ping    # B
python -m tools.audit.scale load $W --lock region --create-split --no-pre-ping    # C
python -m tools.audit.scale load $W --lock none --no-pre-ping [--event-lock none] # D
python -m tools.audit.scale load $W --lock loop --loop-ms 100 --no-pre-ping [--event-lock none]  # E
python -m tools.audit.scale summary tools/audit/scale/results/phase3/w3_*.json

export AUDIT_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_scale_race
python -m tools.audit.scale race --lock {global,region,region_naive,none,none_unsafe,loop} \
    [--create-split] --rounds 100 [--scenarios wakeup,border,hot,swarm,offline_cancel]
```
