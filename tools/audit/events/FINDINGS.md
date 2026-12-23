# Events, authorization, API and abuse: findings

Scope: event delivery correctness (roadmap I.4 item 1), authorization, API and
data-model limits, flood and replay behaviour. Investigated at commit `156332e`
(branch `audit-v2-implementation`). The code is in `tools/audit/events/`. No
application file was changed. The fixes are prototypes: a monkeypatch
(`commit_order.py`, `patched_app.py`) and database-only DDL (`outbox.py`).

```bash
export AUDIT_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_events
python -m tools.audit.events                         # regression set; exits 1 today
python -m tools.audit.events --patch commit-order --only resume_gap listener_backfill_gap \
    savepoint_drops_event fix_correctness            # same checks against the fix prototype; exits 0
python -m tools.audit.events --only workload --workers 4 --seconds 30 [--variant commitseq] [--patch commit-order]
python -m tools.audit.events --only fix_cost --seconds 5
python -m tools.audit.events --only replay ws_flood create_flood --workers 4 --seconds 10
python -m tools.audit.events --only sqlite_order
```

**Environment caveat.** PostgreSQL 16 in Docker on WSL2, 16 cores, shared
with other agents' benchmarks running in other databases of the same cluster.
Absolute throughput varies by up to about 2x between runs. Compare variants
only within one run. Every table below gives each run separately.

Labels: **[M]** measured here; **[C]** verified by reading code (file:line);
**[P]** proposal.

---

## 1. Event ordering and missed events

### 1.1 Root cause [C]

`DispatchService._record` (`app/dispatch.py:190-216`) INSERTs the `order_events`
row and calls `flush()`. That draws the id from the sequence in the middle of
the transaction. The NOTIFY is sent in `before_commit` (`app/events.py:157`).
Commands that don't take the dispatch lock can commit in a different order
from their ids:

- `advance_order` (`dispatch.py:612`): pickup, delivery, cancel.
- `update_courier` with an offline re-queue (`dispatch.py:685`, `724`).

Dispatch-lock transactions are not safe either: they race the lock-free ones.
Every consumer uses `id > cursor`:

- WebSocket `?since=` replay (`main.py:_events_after`);
- the listener's back-fill after a reconnect (`events.py:_catch_up`, from `_last_id = max published`);
- any client that resumes from the highest id it has seen.

### 1.2 Deterministic reproductions [M]

`PausedCommand` (`_common.py`) runs a real application command and freezes it
in `before_commit`, after its event id has been drawn and before COMMIT.

| experiment | what happens | result today | with `--patch commit-order` |
|---|---|---|---|
| `resume_gap`, pickup vs pickup | A holds id 5; B commits id 6. The client sees 6, disconnects, A commits, and the client resumes with `since=6` | **id 5 permanently missed**. Live order `[6, 5]` | PASS: B waits for A; live `[5, 6]`; resume gets everything |
| `resume_gap`, offline re-queue vs `POST /orders` (dispatch lock) | re-queue holds id 11; create commits 12 and 13 | **id 11 missed**. Live `[12, 13, 11]` | PASS |
| `listener_backfill_gap` | client never disconnects; server LISTEN connection killed (`pg_terminate_backend`) after id 6 was published; id 5 commits while LISTEN is down; back-fill reads `id > 6` | **client connected throughout misses id 5** | PASS |
| `savepoint_drops_event` (new bug, §1.3) | the planned courier goes offline between planning and claim | **creation event (id 1) committed but never published live**; replay has it | PASS |
| `sqlite_order` | second SQLite writer while the first is uncommitted | `database is locked`: SQLite cannot reorder ids | n/a |

So: a resuming client can lose events for good. The listener's back-fill has
the same gap, so a client that never disconnects can lose events too. The live
path also delivers ids out of order across processes: NOTIFY is delivered in
commit order, which is not id order.

### 1.3 New defect: a lost assignment claim drops pending events [M][C]

`_apply_assignment` (`dispatch.py:433`) claims the order and the courier
inside `session.begin_nested()`. When the claim loses, the savepoint is rolled
back.

SQLAlchemy 2.1 fires `after_rollback` for savepoint rollbacks too:
`orm/session.py:1456`, `if transaction._parent is None or transaction.nested`.
The app's `_discard_after_rollback` (`events.py:178`) then pops *every*
pending event of the outer transaction. In `create_order` that includes the
`->pending` creation event, which was recorded before the dispatch pass.

The row still commits, so replay and `GET /orders/{id}/events` show it. But no
NOTIFY or local publish is ever sent. The same happens on the `local`
transport.

In the workload, a persistent WebSocket client missed 1 event (run 1) and 4
events, all `->pending api` (run 2), without ever reconnecting. This is the
cause.

**Fix [P]:** on a savepoint rollback, drop only the events recorded *after*
that savepoint began. Mark the length of the pending list in
`after_transaction_create` (when `transaction.nested`) and truncate to that
mark in `after_rollback` when `session.get_nested_transaction()` is set. The
prototype in `commit_order.py` does this and passes. This bug is independent
of the ordering fix and needs fixing either way.

### 1.4 How often it happens under realistic load [M]

`workload`: real uvicorn, 4 workers, 40 couriers, 30 s. Load: 16 order
lifecycles at a time (create → pickup → deliver, 10% cancelled), a janitor,
two "shift" threads toggling couriers offline/online, and the sweep every 1 s.

Observers:

- a database poller using today's `id > cursor` (every ~2 ms);
- a poller using the prototype cursor;
- 8 WebSocket clients that reconnect every 20–300 ms with `?since=<max seen>`;
- 1 persistent WebSocket client.

| run | events | naive poller missed | 8 reconnecting WS clients, missed each (distinct) | persistent client missed | arrived after a higher id (max id distance) | prototype cursor missed |
|---|---|---|---|---|---|---|
| today, xid column installed | 3245 | 729 (22.5%) | 21–37 (190) | 1 | 26.4% (129) | horizon: 0 |
| today, xid column installed | 4943 | 952 (19.3%) | 19–32 (164) | 4 (`->pending`, §1.3) | 22.7% (4) | horizon: 0 |
| today, commitseq trigger installed | 2777 | 609 (21.9%) | 22–35 (176) | 0 | 26.0% (5) | commitseq: 0 |
| **B2 patch** (ids drawn at commit) | 4141 | **0** | **0 / 1602 connections** | **0** | **0%** | horizon: 0 |

What gets missed, by kind (run 2): 814 `->pending` (`create_order` draws the
creation id, then runs a whole dispatch pass before committing), 109
deliveries, 18 pickups, 6 cancels.

**Interpretation.** At about 100–160 events/s, roughly one event in five
commits after a higher id. A client that reconnects every few hundred
milliseconds loses about 0.5–1% of all events. This is not a rare edge case.

The client-side "look back a little" mitigation documented in the roadmap is
not a fix:

- the id distance reached 129 in one run;
- the gap is unbounded in principle, because a transaction can hold its id
  until `idle_in_transaction_session_timeout` (30 s) or a stalled commit;
- it requires every client to de-duplicate.

### 1.5 Fix options, evaluated

Write cost is from `fix_cost`. Each event-producing transaction is UPDATE
order, INSERT event, NOTIFY, with a LISTENer draining the channel; 64 order
rows, one row per thread. Figures are tx/s at 32 concurrent writers, three
runs [M]:

| variant | run 1 | run 2 | run 3 | relative to today |
|---|---|---|---|---|
| insert, no NOTIFY | 703 | 775 | 687 | — |
| **today** (insert + NOTIFY) | 709 | 586 | 332 | 1.00 |
| A: xid column | 587 | 565 | 338 | 0.83–1.02 |
| B: commit_seq trigger | 584 | 583 | 334 | 0.82–1.01 |
| B2: lock + insert in `before_commit` (3 round trips under the lock) | 450 | 449 | 249 | **0.63–0.77** |
| B2': lock + insert + NOTIFY in one statement | – | – | 297 | **0.89** |

At 1 writer every variant is within noise (300–470 tx/s). Reader cost: an
empty poll at the tail of 200k rows takes 0.24–0.29 ms for all three cursors,
all using index scans [M].

An important fact behind these numbers [C, PostgreSQL source]: NOTIFY already
serialises the commits of notifying transactions. `PreCommit_Notify` holds a
database-wide lock until after commit so that the notification queue is in
commit order. The app already pays most of the serialisation cost; the bug is
only that the id is drawn *before* that serialised section.

| option | correctness | cost (measured) | complexity | SQLite | API impact |
|---|---|---|---|---|---|
| **A. xid horizon.** Column `xid8 DEFAULT pg_current_xact_id()`; cursor `(xid, id)`; expose only `xid < pg_snapshot_xmin(pg_current_snapshot())` | Correct [M]: 0 misses in the deterministic case and in 3 workloads | Writes ≈ today. **Delivery latency is coupled to the oldest open *write* transaction in the whole cluster**: an unrelated open transaction holding an xid for 2 s delayed delivery by 2019–2025 ms [M]. Workload p99 was 757–769 ms vs 37–61 ms for the other cursors [M]. One check run was also held back by another database's workload on the shared cluster [M] | Medium. Composite opaque cursor; NOTIFY only wakes readers, which must also poll; pitfalls (my prototype first sorted `xid::text` because `ORDER BY xid` bound to the output alias: lexicographic order and 11 ms polls [M], fixed) | No (use `id` on SQLite) | New cursor format: `?cursor=`, with `since` kept as a legacy alias |
| **B. commit-sequence trigger.** Deferred constraint trigger: advisory lock + `commit_seq = nextval()` at COMMIT | Correct [M]. Lock release happens after the transaction becomes visible (`ProcArrayEndTransaction` precedes lock release in `CommitTransaction`) | ≈ today [M]. The UPDATE adds one dead tuple per event (index on `commit_seq` ⇒ not HOT) | Medium. Logic in a database trigger/migration; NOTIFY must move into the trigger (it is sent in `before_commit` today, before the seq exists) | Needs an app-side fallback (SQLite ids are already commit-ordered) | New field `seq` and `?after_seq=`; `id` stays |
| **B2/B2'. Draw `id` at commit** under an event-order advisory lock (`commit_order.py`) | Correct [M]: all 4 deterministic cases and the workload, 0 misses, 0 out of order. `?since=`, the listener's `id >` back-fill and live order all become exact with **no other code change** | 0.63–0.77 (B2), 0.89 (B2', one run) at 32 writers. Throughput ceiling ~250–450 event commits/s on this shared box. Lock-free commands now wait for each other's commit (seen as "second command blocked") | Low. About 40 lines in `_record` plus a `before_commit` hook; no schema change | Lock skipped; already correct | **None**: same `id`, same `?since=` |
| C. Single relay. One leader reads the outbox with A or B and republishes a dense sequence | Correct if built on A/B | Extra hop and latency; leader election | High | – | New sequence |
| D. Client look-back window | **Not correct**: the gap is unbounded (§1.4) | – | Pushes complexity to every client | – | – |
| E. Logical decoding (CDC: pgoutput, Debezium) | Correct; commit-LSN order; no write serialisation | Replication slot retention risk if the consumer stops | High; `wal_level=logical` | No | New |

### 1.6 Recommendation

> **Implemented (2026-12-21).**
> * B2 is in `app/events.py`: `stage_order_event`, `_insert_staged` (one
>   lock statement plus one multi-row INSERT ... RETURNING).
> * The savepoint fix: `after_soft_rollback` discards only events recorded in
>   the rolled-back savepoint; `after_transaction_end` clears the outermost
>   transaction.
> * Without `--patch`: `resume_gap`, `listener_backfill_gap`,
>   `savepoint_drops_event` and `sqlite_order` pass. `workload` (4 workers,
>   20 s, 2 runs) missed 0 of 6,236 events with 0 out of order, at 145-163
>   events/s. The race, fault and benchmark harnesses pass.
> * Regression tests, each killed by its mutant (`tools/audit/mutation`
>   M21-M21d):
>   `test_savepoint_rollback_keeps_the_outer_transactions_events`,
>   `test_lost_assignment_claim_still_publishes_the_created_event`,
>   `test_event_ids_are_drawn_in_commit_order` (PostgreSQL).

**Now: B2', plus the savepoint fix (§1.3) [P].**

- Draw event ids at commit under an event-order advisory lock: one statement
  that takes the lock, INSERTs the staged events and NOTIFYs them.
- Make the rollback hook savepoint-aware.

Evidence for B2':

- It is the only option that fixes resume, back-fill *and* live order without
  changing the API or the listener (measured: 0/4141 missed, 0 out of order,
  1602 reconnects).
- Its extra cost is small because NOTIFY already serialises these commits.
  The measured cost is 11% at 32 writers for the single-statement form.
- The measured ceiling (~250–450 event commits/s on a contended laptop)
  compares with an estimated demand of ~15–150 event-producing commits/s for
  10k–100k orders/hour (about 5 commits per order) [P, estimate].

Keep `fix_cost` as the guard. Re-measure on production-like hardware: commit
latency, i.e. fsync, is what bounds a serialised section.

**When the platform is partitioned by zone [P]:**

- Use one event-order lock and one sequence *per zone*. Streams are ordered
  per zone; a client's cursor becomes `{zone: seq}`. This removes the global
  serialisation alongside the sharded dispatch lock.
- When external consumers (webhooks, analytics, other services) appear, add a
  relay or CDC (option C or E) fed from the same ordered outbox. Clients then
  don't depend on one PostgreSQL NOTIFY channel (8 kB payload limit, one
  database).

**Not recommended:** A as the client-facing cursor, because cluster-wide
transactions hold its latency hostage (measured above). D, because it is not
a fix.

Regression check: `python -m tools.audit.events` exits 1 today and exits 0 for
the ordering checks with `--patch commit-order`. A real fix should make the
default run pass those checks without the patch. `authz_surface` will keep
failing until authorization exists.

---

## 2. WebSocket replay and fan-out [M]

| measurement | result |
|---|---|
| `?since=0` over 100k events, 1 client | 3.7 s (≈27k events/s), server RSS 93 → 103 MB |
| 10 concurrent `?since=0` clients | 1,000,000 events in 36.6 s, which is linear: one worker's event loop is the limit. RSS peak 182 MB. While a replay runs, that worker's event loop is busy serialising JSON [inferred] |
| replay plus a 1500-event burst | the client received all 101,500 events, **then was closed with 1013**. The live queue (1000) overflowed while the replay already covered the burst: a needless disconnect and reconnect |
| 1000 idle connections, one key | all accepted in 1.1 s; ~76 KB per connection; one event reached all 1000 in p50 274 ms (≈0.27 ms per subscriber per event). `send_json` re-encodes JSON per subscriber (Starlette `websockets.py:180`) |
| No cap on connections or replay size [C] | `orders_ws` accepts any `since`. The `replayed` id set grows with the replay (100k ints per client) |

Proposals [P]:

- bound one replay (e.g. 10k events, or a maximum age), then close with a
  resume cursor;
- serve long catch-up through a paginated `GET /v1/events?after=`;
- while replaying, drop live events whose id the replay will cover anyway
  (they are ≤ the max id at query time), instead of counting them against the
  buffer;
- serialise each event once per process;
- filter per subscriber before encoding (§3.4);
- send heartbeats.

---

## 3. Authorization

### 3.1 What a key issued to one courier's app can do today [M] (`authz_surface`)

The server was started with `DISPATCH_API_KEYS=courier-7-app-key,ops-console-key`.
Using only the courier key:

| action | result |
|---|---|
| `GET /couriers` | 200: every other courier's live lat/lon |
| `GET /couriers/{other}` | 200 |
| `GET /orders` | 200: pickup and drop-off coordinates (customer addresses) of orders it doesn't carry |
| `GET /orders/{other}/events` | 200: full history |
| `POST /orders` replaying a merchant's `Idempotency-Key` with the same body | **200, the merchant's order** (keys are global, not per principal) |
| same key, different body | 422: an oracle for "this key exists" |
| `/ws/orders?api_key=…` | every event of every order |
| `PATCH /couriers/{other} {"status":"offline"}` | 200. The other courier's assigned order was **re-dispatched to the attacker** (order stealing) |
| `PATCH /couriers/{self}` to (45, 7) | 200: no plausibility check (spoofing) |
| `POST /orders/{other}/status cancelled` | 200 |
| `POST /couriers`, `POST /orders` | 201: sybil couriers, fake demand |
| event log of that cancel | `actor: "api"`: the principal is not recorded |
| `GET /metrics` without a key | 200 |

Also from code [C]:

- keys sit in plain text in the environment (`config.py:api_keys`);
- they cannot be changed without a restart (`get_settings` is cached with
  `lru_cache`);
- there is no expiry, revocation, last-used tracking or per-key identity in
  logs.

### 3.2 Target model [P]

- **Tenancy:** `organizations`. Every business row carries `org_id`, and every
  query is scoped by the principal's org. Optionally PostgreSQL row-level
  security as defence in depth.
- **Principals and roles:**

  | role | scope | typical permissions |
  |---|---|---|
  | `platform_admin` | all orgs | everything, cross-org support (audited) |
  | `org_admin` | one org | manage keys, users, merchants, couriers, settings |
  | `dispatcher` (ops) | one org (optionally zones) | read all orders and couriers in the org; reassign, cancel, set couriers offline |
  | `merchant_integration` | one merchant | create, cancel and read *its* orders; tracking links; webhooks. No courier locations except through tracking |
  | `courier` | one courier | own profile, own location and status, own offers and assignments, pickup/deliver *own* orders. No other couriers or orders |
  | `tracking_token` | one order | status, ETA, coarse courier position while en route |

- **Authorization as code.** Write `authorize(principal, action, resource)`
  once and call it from every route. Apply list scoping in the query (`WHERE
  org_id = … AND courier_id = …`), not after it. A route × role matrix test
  becomes the regression check, extending `authz_surface`.
- **API keys for machines:**
  - Format `dds_<env>_<key_id>_<secret>`. Store `key_id` plus
    `sha256(pepper || secret)`. Look up by `key_id`, compare in constant time.
  - Fields: `principal_id`, `role`, `org_id`, `merchant_id` / `courier_id`,
    `scopes`, `created_at`, `expires_at`, `revoked_at`, `last_used_at`
    (written at most once a minute, off the request path), `created_by`.
  - **Rotation with overlap:** several active keys per principal; create the
    new key, deploy it, revoke the old one.
  - Revocation takes effect within the cache TTL (≤ 30 s), including for open
    WebSockets: re-check periodically and close with 4401/1008.
  - The `DISPATCH_API_KEYS` environment keys stay as bootstrap
    `platform_admin` keys (backward compatible) and log a deprecation warning.
- **Humans (ops console):** OIDC through an identity provider, with
  short-lived JWTs mapped to `dispatcher` or `org_admin`.
- **Courier app:** use login → short-lived access JWT plus a refresh token,
  not a long-lived API key on a phone. Then a lost device means revoking a
  refresh token.
- **Tracking links:**
  - Signed, expiring token (HMAC or JWS, claims `order_id`, `scope=track`,
    `exp` = delivered + 1 h), revocable through a per-order `tracking_version`.
  - `GET /v1/track/{token}` returns status and ETA. It exposes the courier
    position only in `assigned`/`picked_up`, and only once the courier is
    within N km of the drop-off or on the last leg.
  - Round the position to about 100 m and add delay. Never return the courier
    id, name or route.
- **Attribution:** `order_events.actor_principal_id` and `request_id`, plus an
  `audit_log` for administrative actions such as key creation and cross-org
  reads.
- **Idempotency:** make keys unique per `(principal_id, key)`, with expiry.

### 3.3 Order of implementation [P]

1. `api_keys` table (hashed), principal resolution, the courier and merchant
   roles, and a route policy. This closes every finding in §3.1 except
   tracking. Record the actor principal; scope idempotency keys per
   principal.
2. Organizations and `org_id` scoping (needs the data model from §4).
3. Tracking tokens.
4. OIDC for humans and JWTs for courier apps.

API keys first because every current client already uses one header.

### 3.4 WebSocket authorization [P]

- Authenticate at the handshake. Prefer a header or a short-lived
  `?ticket=` obtained over REST to a long-lived `api_key` in the URL.
- Give each subscription a predicate derived from the principal:
  - courier: `courier_id = me`, plus offers addressed to them;
  - merchant: `merchant_id = mine`;
  - ops: `org_id = mine`;
  - tracking token: `order_id = x`, with fields redacted.
- Events must carry `org_id`, `merchant_id` and `courier_id`, so the bus can
  filter before encoding.
- Replay uses the same predicate in SQL, with an index on `(org_id, id)`.
- Filtering also fixes the fan-out cost measured in §2: subscribers only pay
  for their own events.
- When a courier is unassigned, they stop receiving that order's events.

---

## 4. API and data-model limitations

### 4.1 Verified against code [C]

| limitation | evidence |
|---|---|
| No tenants, merchants, customers, addresses | `models.py` has 3 tables: `couriers`, `orders`, `order_events` |
| An order is two coordinate pairs; no external reference, items, size, notes, contact | `models.py:Order`, `schemas.py:OrderCreate` (4 floats) |
| No `ready_at`, pickup or drop-off windows, deadline, priority | as above. `app/routing.py` supports deadlines, but nothing stores them and nothing in the API or dispatch imports `routing`/`planner` |
| One active order per courier, enforced in the database | `uq_orders_active_courier`; `Courier.current_order_id` is a single value |
| No stops or route entity | none; `eta_minutes` = courier to pickup only (D37) |
| No failed delivery, return or proof of delivery; no partial cancel reasons | `state_machine.py`: 6 states; `cancelled` carries no reason from the client |
| No pricing, quotes or courier pay | none |
| No courier shifts, vehicle or capacity, location history | `Courier` has only the current lat/lon (no `location_updated_at` in `CourierRead`) |
| Offset pagination plus `count(*)` on every list; offset up to 1,000,000 | `main.py:list_couriers`, `list_orders` (`MAX_OFFSET`) |
| No ETag/If-Match, no `version` column; concurrency conflicts come back as 409 "retry" | `main.py`, `models.py` |
| Unversioned paths; flat `{"detail": str}` errors with differing shapes | `main.py` |
| Event messages have no schema version, no org, no event type beyond `order_status`; `OrderEventRead` omits `payload` | `dispatch.py:event_message`, `schemas.py:OrderEventRead` |
| No courier-facing offer and accept flow; assignment is imposed | `dispatch.py:_apply_assignment` |
| No webhooks | none |

### 4.2 Target data model [P]

- `organizations` (id, name, settings) → `merchants` (org_id, name,
  default_pickup_location_id).
- `locations` (org_id, lat, lon, address fields, geocode_precision,
  instructions, zone_id). Customer drop-off locations carry `retention_until`.
- `customers` (org_id, minimal contact, hashed phone for OTP). PII is
  separated so it can be purged.
- `orders` (org_id, merchant_id, external_ref (unique per merchant),
  pickup_location_id, dropoff_location_id, customer_id, ready_at,
  pickup_window, dropoff_window/deadline, priority, size/weight/requirements,
  quote_id, price, status, status_reason, version, created_by_principal).
- `courier_routes` (courier_id, version, anchor) → `stops` (route_id, order_id,
  kind pickup/dropoff, seq, planned_eta, arrived_at, completed_at, status).
  This replaces `current_order_id` and the single-order unique index with
  "each order is on at most one active route". It matches `app/routing.Stop`.
- `offers` (order_id(s), courier_id, expires_at, pay, response) for
  accept/decline dispatch.
- `couriers` (org_id, vehicle, capacity, home_zone, status) + `shifts` +
  `courier_locations` (time-series; retention policy; coarse rollups).
- `delivery_attempts` (order_id, outcome, failure_reason) +
  `proofs_of_delivery` (photo_uri, signature, otp_verified, lat/lon,
  captured_at).
- `quotes` (pickup, drop-off, window, price, expires_at, serviceable).
- `zones` (polygon/H3 set, org_id, settings). Use these as the dispatch
  partition key and the event-stream key.
- `order_events`:
  - add `org_id`, `zone_id`, `schema_version`, `actor_principal_id`,
    `request_id`;
  - make `id` commit-ordered (§1.6), or add a per-zone `seq`;
  - make it a generic `events` outbox with `aggregate_type` /
    `aggregate_id` / `type`.
- `api_keys`, `principals`, `audit_log`, `webhook_endpoints`,
  `webhook_deliveries`.

### 4.3 Backward-compatible API evolution [P]

1. Mount every current route under `/v1` as well. The unversioned paths stay
   as aliases that send `Deprecation` and `Sunset` headers for at least two
   releases.
2. Change v1 schemas additively only. New fields are optional with
   server-side defaults: a missing `org_id` means the key's org, and a missing
   `deadline` means none. `POST /orders` with four floats keeps working and
   creates anonymous locations.
3. New resources: `/v1/merchants`, `/v1/locations`, `/v1/quotes`,
   `/v1/orders/{id}/attempts`, `/v1/orders/{id}/proof`, `/v1/couriers/me/*`,
   `/v1/offers`, `/v1/track/{token}`, `/v1/events?after=`, `/v1/webhooks`.
4. Pagination: an opaque `?cursor=` on `(created_at, id)`. Keep `offset` for
   v1. Make `total` opt-in (`?include_total=true`) to avoid `count(*)`.
5. `version` column → `ETag`. Accept `If-Match` on PATCH and status changes;
   return 412 on mismatch.
6. Errors: RFC 9457 `application/problem+json` with stable `type` URIs. Keep
   `detail` for old clients.
7. Events:
   - keep today's flat message as the default;
   - offer an envelope `{"schema": "dds.order.status/2", "id", "seq",
     "occurred_at", "org_id", "data": {...}}` through `?schema=2` or the
     WebSocket subprotocol `dds.v2`;
   - document that clients must ignore unknown fields and unknown statuses;
   - emit new states such as `failed_delivery` and `returning` only to
     clients that negotiated `schema=2`.
8. Single-order couriers stay as the special case `capacity = 1` of routes.
   `current_order_id` is derived from the first active stop during the
   transition.

---

## 5. Rate limiting and abuse [M], with controls [P]

| scenario | measured |
|---|---|
| 48 threads `POST /orders`, one key, 4 workers, 10 s | 991 orders (93/s), all 201; **no 429**. 1004 orders left queued: no admission control. Another key's `POST /orders` p50/p99 went from **17/22 ms to 506/587 ms** (≈30x). `create_order` holds the global dispatch lock, so one tenant's flood stalls every tenant |
| 1000 WebSocket connections, one key | all accepted (≈76 KB each, 0.27 ms of fan-out per subscriber per event) |
| `?since=0` replay, 100k events | unbounded; 10 concurrent replays are serialised on one worker (36.6 s) |

Controls [P], roughly in order:

1. **Per-principal and per-org token buckets.** For example, order creation
   per merchant, `PATCH` location ≤ 1/s per courier, status changes, reads.
   Return 429 with `Retry-After`. Start in process; move to Redis or the
   gateway with several replicas.
2. **Admission control per zone.** When the queue depth or the oldest waiting
   order passes a threshold, reject or quote as "not serviceable" (503 or 422
   with a reason). Don't enqueue unboundedly.
3. **Fairness on the dispatch lock.** Rate limits per tenant; with zone locks
   (§1.6) a flood only affects its own zone.
4. **WebSocket limits:** connections per principal (courier 2, merchant 20,
   ops 50); a global cap per process; heartbeat or idle timeout; filtered
   subscriptions; serialise once.
5. **Bounded replay:** a maximum number of events or maximum age per `since`;
   beyond it, 4410 "resync via REST"; paginated `/v1/events`.
6. **Request size limits.** Cap body size at the proxy (e.g. 64 KB), keep the
   field bounds that already exist, and cap the Idempotency-Key length (done:
   255).
7. **Location plausibility:** reject implausible speeds (teleport to (45, 7)
   was accepted) and flag them for ops.
8. **Telemetry and attribution:** `/metrics` on an internal listener only;
   per-principal request metrics; the actor principal on every event.


### 5.4 Implemented controls, measured (2026-12-21)

`app/ratelimit.py` plus the WebSocket endpoint. Probes `ws_flood` and
`create_flood` now flood with a **database merchant key**; bootstrap env keys
are admin and deliberately unlimited, for backward compatibility. All runs
used 4 workers and a 10 s flood with 48 threads, 2 runs per row, on a 16-core
shared machine.

* **WebSocket cap:** 5 of 1,000 connections accepted (default
  `DISPATCH_WS_MAX_CONNECTIONS_PER_KEY=5`). Before, 1,000 of 1,000.
* **Replay:** capped at `DISPATCH_WS_MAX_REPLAY_EVENTS` (10,000), then the
  server closes with 1013 and the client resumes with `?since=`. Live events
  are dropped during replay, and a final replay pass re-reads them. The tests
  show that a burst during replay no longer overflows the buffer, and that
  events committed during replay arrive exactly once.
* **Order flood:** the victim is a second merchant key creating one order
  every 50 ms.

| flooder | admitted | victim p50 / p99 during (before: 3-24 / 20-49 ms) |
|---|---|---|
| merchant key, 1/s, burst 10 **(default)** | 80 | 54-57 / 609-692 ms |
| merchant key, 2/s, burst 20 | 160 | 83-96 / 1,104-1,291 ms |
| merchant key, 5/s, burst 50 | ~400 | 728-951 / 1,294-1,436 ms |
| merchant key, ~0 admitted (0.001/s, burst 1) | 4 | 53-61 / 119-122 ms |
| invalid key (403 control) | 0 | 81-99 / 151-173 ms |
| no limits (section 5.2, before) | all | 506 ms p50 |

**Reading.** Rejecting is cheap: with nothing admitted, victim latency is no
worse than the 403 control. The damage comes from the orders that *are*
admitted, because each `create_order` holds the **global dispatch lock** for
about 40-60 ms under load. The residual p99 comes from all workers' bursts
arriving at once.

Per-worker buckets multiply the effective rate by the worker count. A shared
limiter, and taking more work out of the dispatch lock, are roadmap items
(PHASE2_ROADMAP.md).

---

## 6. Side observations

- **Test-infrastructure pitfall [M].** `TRUNCATE … RESTART IDENTITY` under a
  running server makes the listener silently drop reused ids. Its
  `_recent` de-duplication set remembers 10k ids. The same would happen if the
  sequence were ever reset in production, for example a restore with a reset
  sequence. Harmless today, but worth a log line when an id ≤ `_last_id`
  arrives through NOTIFY.
- **Workload throughput is not comparable across variants.** The load
  generator, the shared machine and other agents dominate it (91–164
  events/s). Use `fix_cost` for write cost.

## Files

- `__main__.py`: CLI and experiment registry. The default run is the
  regression set: `resume_gap`, `listener_backfill_gap`,
  `savepoint_drops_event`, `fix_correctness`, `authz_surface`.
- `_common.py`: `PausedCommand` (freezes a real command before COMMIT),
  server launcher for a selectable ASGI app, WebSocket and RSS helpers.
- `ordering.py`: the deterministic reproductions (§1.2, §1.3).
- `outbox.py`: prototype cursors A and B (DDL + readers), `fix_correctness`,
  `fix_cost`, `workload`, `sqlite_order`.
- `_load.py`: concurrent lifecycle traffic for `workload`.
- `commit_order.py`, `patched_app.py`: prototype B2 (monkeypatch) with the
  savepoint-aware discard; `--patch commit-order`.
- `authz.py`: `authz_surface` (§3.1).
- `abuse.py`: `replay`, `ws_flood`, `create_flood` (§2, §5).
