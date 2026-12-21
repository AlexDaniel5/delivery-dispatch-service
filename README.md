# Delivery Dispatch Service

A courier order-dispatch REST API built with **FastAPI**, **SQLAlchemy**, and
**WebSockets**. It assigns incoming delivery orders to nearby available
couriers, queues orders when everyone is busy, streams status changes to
clients in real time (with resume after reconnect), and exposes Prometheus
metrics. PostgreSQL is the production database; SQLite is supported for local
development and tests.

> **Upgrading from the first release?** See [Breaking changes](#breaking-changes-and-migration)
> and run migration `0002` before deploying.

---

## Features

| Capability | Where |
|---|---|
| Assignment by travel time with an order-age term (no starvation), or optimal matching, within a configurable radius | [`app/dispatch_policy.py`](app/dispatch_policy.py), [`app/dispatch.py`](app/dispatch.py) |
| Queue orders when no courier is available; assign automatically when one frees up, registers, or moves into range | [`app/dispatch.py`](app/dispatch.py) |
| Order lifecycle as an explicit state machine that rejects invalid transitions | [`app/state_machine.py`](app/state_machine.py) |
| Idempotency keys so a retried `POST /orders` never creates a duplicate | [`app/dispatch.py`](app/dispatch.py) |
| No double-assignment under concurrency: advisory lock + guarded writes + unique index, verified on PostgreSQL | [`app/dispatch.py`](app/dispatch.py), [`tests/test_concurrency.py`](tests/test_concurrency.py) |
| Self-repair: a background sweep releases stranded couriers and re-dispatches orphaned orders | [`app/dispatch.py`](app/dispatch.py) (`sweep`) |
| Durable order event log; WebSocket stream with replay (`?since=`) across workers (PostgreSQL `LISTEN/NOTIFY`) | [`app/events.py`](app/events.py), [`app/main.py`](app/main.py) |
| API-key auth on all data endpoints; WebSocket Origin allowlist | [`app/auth.py`](app/auth.py) |
| Liveness/readiness probes, DB timeouts (503 instead of hanging), graceful shutdown | [`app/main.py`](app/main.py), [`app/database.py`](app/database.py) |
| Structured JSON logging with a per-request ID; Prometheus metrics | [`app/logging_config.py`](app/logging_config.py), [`app/metrics.py`](app/metrics.py) |
| Audit tooling: race harness, fault injection, mutation testing, strategy simulator, benchmarks | [`tools/audit/`](tools/audit/README.md) |

---

## Design

### Order lifecycle (state machine)

```
            ┌─────────┐   no courier   ┌────────┐
 POST ────▶ │ PENDING │ ──────────────▶│ QUEUED │
            └────┬────┘                └───┬────┘
                 │ courier found           │ courier frees up
                 ▼                         │
            ┌──────────┐ ◀─────────────────┘
            │ ASSIGNED │
            └────┬─────┘
                 ▼
          ┌───────────┐        ┌───────────┐
          │ PICKED_UP │ ─────▶ │ DELIVERED │   (terminal)
          └───────────┘        └───────────┘

 Any non-terminal state ─────▶ CANCELLED            (terminal)
```

Status changes are validated against `ALLOWED_TRANSITIONS`; anything illegal
(e.g. `assigned → delivered`, or leaving a terminal state) raises
`InvalidTransitionError`, surfaced as HTTP `409`. Clients may only request
`picked_up`, `delivered` and `cancelled`; `pending`/`queued`/`assigned` are set
by the dispatcher (anything else is `422`). Terminal transitions free the
courier; delivery also moves the courier to the drop-off point. A courier going
offline before pickup returns its order to the queue (`assigned → queued`,
system only). Every change is recorded in the `order_events` table in the same
transaction as the change itself.

### Assignment

A dispatch pass collects the waiting orders, finds candidate couriers (the 25
nearest available couriers within `assignment_radius_km` of each pickup, found
with an expanding bounding-box search on a partial index), and asks the
configured policy (`DISPATCH_DISPATCH_POLICY`) for a plan:

| policy | rule |
|---|---|
| `cost` (default) | greedy on `travel_minutes − α·waiting_minutes` (`α = DISPATCH_DISPATCH_AGE_WEIGHT`, 0.25) |
| `matching` | Hungarian algorithm: maximum number of assignments, then minimum total cost |
| `greedy_fifo` | oldest order first, nearest courier; an order without a courier doesn't block the rest |

Passes are event-driven: a new order dispatches just that order; a courier that
frees up, registers or moves dispatches just the waiting orders within radius
of it. The periodic sweep runs a full pass. The choice of default is based on
simulation over identical workloads (see
[`tools/audit/sim/README.md`](tools/audit/sim/README.md)). It sustains about 70%
more orders per courier than the original nearest-courier/FIFO algorithm, and
its age term prevents the starvation of distant orders that pure-proximity
rules cause.

### Consistency under concurrency

A courier never holds two active orders, and an order never has two couriers.
Three independent mechanisms enforce this:

1. **Serialised dispatch.** Every dispatch pass runs in one transaction holding
   a PostgreSQL transaction-level advisory lock (`pg_advisory_xact_lock`), so
   passes on different workers or replicas don't plan against each other's
   stale view.
2. **Guarded writes.** Each claim is compare-and-set
   (`UPDATE … WHERE status = 'available'`, `WHERE status IN (…)`) inside a
   savepoint. A lost claim rolls back just that pair, and the pass re-plans the
   remaining orders with fresh data.
3. **Database constraint.** A partial unique index allows at most one active
   order per courier.

Each one is sufficient on its own. Status changes outside dispatch (pickup,
delivery, cancel, courier offline) lock their rows with `SELECT … FOR UPDATE`.
Deadlocks and serialization failures are retried. This was verified under real
concurrency on PostgreSQL, in-process and across uvicorn workers
(`tests/test_concurrency.py`, `tools/audit/races`).

### Recovery

A background sweep (`DISPATCH_SWEEP_INTERVAL_SECONDS`, default 10 s) runs under
the same lock. It releases couriers marked busy without a matching active
order, re-queues `assigned` orders whose courier no longer holds them, retries
dispatch for orders left `pending` (for example after a crash between commit
and dispatch), and reports `picked_up` orders without a courier for manual
attention, because the goods are physically with someone. Repairs are counted
in `integrity_repairs_total{kind}`. `python -m app.invariants` checks a
database for consistency.

### Idempotency

`POST /orders` accepts an optional `Idempotency-Key` header. The key is stored
on the order under a `UNIQUE` constraint. A repeat with the same key returns the
original order (HTTP `200`) instead of creating a new one (HTTP `201`).
Concurrent requests with the same key are made safe by catching the
`IntegrityError` from the unique constraint and returning the winner's order.

### Real-time updates

`/ws/orders` streams order events as JSON:

```json
{"id": 1042, "type": "order_status", "order_id": "…", "status": "assigned",
 "previous_status": "queued", "courier_id": "…", "eta_minutes": 6.2,
 "actor": "dispatcher", "reason": null, "occurred_at": "2026-…"}
```

* Events come from the `order_events` table. They are published only after
  their transaction commits, and never for rolled-back changes.
* `id` increases. Reconnect with `?since=<last id>` to receive the events you
  missed, then live events. `GET /orders/{id}/events` returns one order's
  history.
* With PostgreSQL, events travel via `LISTEN/NOTIFY`, so a client connected to
  any worker or replica sees every event. The listener reconnects and backfills
  after connection loss.
* Each client has a bounded buffer (`DISPATCH_WS_MAX_BUFFERED_EVENTS`). A client
  that falls behind is closed with code **1013** and should resume with
  `?since=`. On server shutdown clients receive **1001**.
* Delivery is at-least-once. Concurrent transactions can commit out of id
  order, so **deduplicate by `id`** rather than assuming a gap-free sequence.

### Observability and operations

- **Probes.** `GET /health` (liveness) is async and never touches the
  database. `GET /ready` (readiness) pings the database with a 3 s timeout and
  returns `503` when it can't.
- **Timeouts.** Connect, pool, statement and idle-in-transaction timeouts are
  all configurable. When the database is unreachable or slow, requests fail
  fast with `503` and `Retry-After` instead of tying up worker threads.
- **Shutdown.** On SIGTERM the server stops accepting connections, closes
  WebSockets with 1001, stops the sweep and the event listener, and exits.
- **Logging.** One JSON line per request (`app/logging_config.py`) with a
  `request_id` taken from `X-Request-ID` (≤128 characters) or generated, and
  echoed back. Uvicorn's own logs are JSON too.
- **Metrics** (`GET /metrics`; serve it on an internal network):
  `dispatch_latency_seconds`, `orders_created_total`, `assignments_total`,
  `order_transitions_total{to_status}`, `integrity_repairs_total{kind}`, and
  `orders_by_status{status}` for non-terminal statuses. The last is computed at
  scrape time, with `orders_by_status_scrape_success`.

---

## Running it

Requires **Python 3.11+**.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"      # or: pip install -r requirements.txt

uvicorn app.main:app --reload
```

The API is then at `http://127.0.0.1:8000`; interactive docs at `/docs` (development mode).

### With Docker + Postgres

```bash
DISPATCH_API_KEYS=change-me docker compose up --build
```

This starts PostgreSQL (not published to the host), runs `alembic upgrade head`
once in a separate `migrate` service, then starts the API on
`http://localhost:8000` in production mode. The image runs as a non-root user,
has a liveness `HEALTHCHECK` on `/health`, and handles SIGTERM directly
(uvicorn is PID 1). Standalone:

```bash
docker build -t delivery-dispatch .
docker run -p 8000:8000 -e DISPATCH_ENVIRONMENT=production \
  -e DISPATCH_DATABASE_URL="postgresql+psycopg://user:pass@host:5432/dbname" \
  -e DISPATCH_API_KEYS=… -e DISPATCH_AUTO_CREATE_TABLES=false delivery-dispatch
```

Without `DISPATCH_DATABASE_URL`, the image uses SQLite in `/data`. That is for
trying it out only: SQLite has no cross-process locking or `LISTEN/NOTIFY`, so
run a single worker.

### Configuration

Configuration is via environment variables (prefix `DISPATCH_`):

| Variable | Default | Meaning |
|---|---|---|
| `DISPATCH_ENVIRONMENT` | `development` | `production` refuses to start without API keys, with SQLite, or with auto-create on; hides `/docs` |
| `DISPATCH_DATABASE_URL` | `sqlite:///./dispatch.db` | SQLAlchemy database URL |
| `DISPATCH_API_KEYS` | `""` | Comma-separated API keys; empty disables auth (development only) |
| `DISPATCH_ASSIGNMENT_RADIUS_KM` | `10.0` | Max courier→pickup distance for eligibility |
| `DISPATCH_COURIER_SPEED_KMH` | `30.0` | Assumed speed for travel-time estimates |
| `DISPATCH_DISPATCH_POLICY` | `cost` | `cost`, `matching` or `greedy_fifo` (see [Assignment](#assignment)) |
| `DISPATCH_DISPATCH_AGE_WEIGHT` | `0.25` | α: travel minutes traded per minute of order age |
| `DISPATCH_DISPATCH_BATCH_LIMIT` | `500` | Max waiting orders considered per pass |
| `DISPATCH_COURIER_LOCATION_MAX_AGE_SECONDS` | unset | Skip couriers whose location is older than this |
| `DISPATCH_SWEEP_INTERVAL_SECONDS` | `10` | Recovery sweep interval; `0` disables |
| `DISPATCH_STALE_PENDING_SECONDS` | `30` | A `pending` order older than this is re-dispatched by the sweep |
| `DISPATCH_DB_POOL_SIZE` / `_MAX_OVERFLOW` / `_POOL_TIMEOUT_SECONDS` | `10` / `30` / `10` | Connection pool (sized with `THREADPOOL_SIZE`) |
| `DISPATCH_DB_CONNECT_TIMEOUT_SECONDS` | `5` | Connect timeout |
| `DISPATCH_DB_STATEMENT_TIMEOUT_MS` / `_IDLE_IN_TRANSACTION_TIMEOUT_MS` | `10000` / `30000` | PostgreSQL server-side limits; `0` disables |
| `DISPATCH_THREADPOOL_SIZE` | `40` | Threads for synchronous request handlers |
| `DISPATCH_EVENT_TRANSPORT` | `auto` | `local` (single process), `postgres` (`LISTEN/NOTIFY`) or `auto` |
| `DISPATCH_WS_MAX_BUFFERED_EVENTS` | `1000` | Per-client buffer before closing with 1013 |
| `DISPATCH_WS_ALLOWED_ORIGINS` | `""` | Comma-separated browser origins allowed on `/ws/orders` |
| `DISPATCH_REQUEST_LOGGING` | `true` | Emit a JSON log line per request |
| `DISPATCH_AUTO_CREATE_TABLES` | `true` | Create tables on startup (development); use Alembic in production |
| `DISPATCH_DOCS_ENABLED` | dev: on, prod: off | Serve `/docs`, `/redoc`, `/openapi.json` |

Settings are also read from `.env`, or from the file named by
`DISPATCH_ENV_FILE`.

### Authentication

When `DISPATCH_API_KEYS` is set, **every data endpoint**, reads included,
requires an `X-API-Key` header. Courier locations and order addresses are
personal data. A missing key returns `401` and a wrong key `403`. Keys are
compared in constant time. `/`, `/health`, `/ready` and `/metrics` stay open;
restrict `/metrics` at the network level.

The WebSocket accepts the key as `X-API-Key` or, because browsers can't set
WebSocket headers, as `?api_key=`. Keep such URLs out of proxy logs. With
`DISPATCH_WS_ALLOWED_ORIGINS` set, browser connections from other origins are
refused (close code 1008).

```bash
curl -X POST localhost:8000/couriers -H 'X-API-Key: key-a' \
  -H 'content-type: application/json' -d '{"name":"Alice","lat":0,"lon":0}'
```

All keys have the same rights. Per-client scopes (for example, a courier app
seeing only its own orders) are not implemented yet; see the roadmap.

### Database migrations (Alembic)

Schema is managed by Alembic (`migrations/`), with the environment reading the
same `DISPATCH_DATABASE_URL` and ORM metadata as the app:

```bash
alembic upgrade head     # apply migrations
alembic downgrade -1     # roll back one
alembic revision --autogenerate -m "describe change"   # after editing models
alembic check            # fail if models and migrations have drifted
```

In Docker Compose a one-shot `migrate` service applies migrations before the
app starts. Locally, the default `create_all` on startup keeps things simple. It
runs under an advisory lock, so several workers starting at once don't collide.

#### Migration `0002` (consistency constraints, event log, indexes)

* It adds `couriers.location_updated_at` and `couriers.updated_at`, the
  `order_events` table, and indexes for dispatch, listing and the
  one-active-order-per-courier rule. It drops the redundant `ix_orders_status`.
* **Pre-check.** If existing data already has a courier with two active
  orders, the migration stops before changing anything and lists the orders.
  The migration's docstring describes how to resolve them.
* On PostgreSQL the indexes are built `CONCURRENTLY` with a 5 s `lock_timeout`,
  so the tables stay writable. A build interrupted earlier is detected and
  redone.
* `alembic downgrade 0001` reverses it, but **the order event history is lost**.

---

## Example requests

Register a courier:

```bash
curl -s -X POST localhost:8000/couriers \
  -H 'content-type: application/json' \
  -d '{"name": "Alice", "lat": 37.7749, "lon": -122.4194}'
```

Create an order (assigned if a courier is in range, otherwise queued):

```bash
curl -s -X POST localhost:8000/orders \
  -H 'content-type: application/json' \
  -H 'Idempotency-Key: order-abc-123' \
  -d '{"pickup_lat": 37.7750, "pickup_lon": -122.4190,
       "dropoff_lat": 37.8044, "dropoff_lon": -122.2712}'
```

```json
{
  "id": "…",
  "status": "assigned",
  "courier_id": "…",
  "distance_km": 0.05,
  "eta_minutes": 0.1,
  "...": "..."
}
```

Advance the lifecycle:

```bash
curl -s -X POST localhost:8000/orders/<order_id>/status \
  -H 'content-type: application/json' -d '{"status": "picked_up"}'
curl -s -X POST localhost:8000/orders/<order_id>/status \
  -H 'content-type: application/json' -d '{"status": "delivered"}'
```

An illegal transition returns `409`:

```bash
# assigned -> delivered is not allowed
curl -s -o /dev/null -w '%{http_code}\n' -X POST \
  localhost:8000/orders/<order_id>/status \
  -H 'content-type: application/json' -d '{"status": "delivered"}'
# 409
```

Stream status changes over WebSocket:

```bash
# e.g. with `websocat`
websocat ws://localhost:8000/ws/orders
# {"type": "order_status", "order_id": "…", "status": "assigned", ...}
```

Scrape metrics:

```bash
curl -s localhost:8000/metrics | grep -E 'dispatch_latency|orders_by_status'
```

### API summary

| Method & path | Description |
|---|---|
| `GET /` | Service index |
| `GET /health` | Liveness probe (no database access) |
| `GET /ready` | Readiness probe (database ping, 503 when down) |
| `POST /couriers` 🔑 | Register a courier (dispatches waiting orders near it) |
| `GET /couriers` 🔑 | List couriers (filter by `status`; `limit`/`offset`) |
| `GET /couriers/{id}` 🔑 | Fetch a courier |
| `PATCH /couriers/{id}` 🔑 | Update location (`lat` and `lon` together) and/or `available`/`offline` |
| `POST /orders` 🔑 | Create & dispatch an order (`Idempotency-Key` optional, ≤255 chars) |
| `GET /orders` 🔑 | List orders (filter by `status`/`courier_id`; `limit`/`offset`) |
| `GET /orders/{id}` 🔑 | Fetch an order |
| `GET /orders/{id}/events` 🔑 | An order's event history |
| `POST /orders/{id}/status` 🔑 | Request `picked_up`, `delivered` or `cancelled` |
| `WS /ws/orders` 🔑 | Stream order events; `?since=<id>` to resume |
| `GET /metrics` | Prometheus metrics |

🔑 = requires `X-API-Key` when `DISPATCH_API_KEYS` is set.

Errors: `404` unknown id, `409` illegal transition or conflicting courier
state, `422` invalid input, `503` + `Retry-After` when the database is
unavailable.

---

## Breaking changes and migration

Changes from the first release (`a554fef`) that clients or operators may
notice:

| change | before | now | action |
|---|---|---|---|
| Reads need an API key when auth is on | reads open | `GET` endpoints and `/ws/orders` require `X-API-Key` (401/403) | give read clients a key |
| Client-settable order statuses | any allowed transition | only `picked_up`, `delivered`, `cancelled`; others `422` | stop sending `assigned`/`queued` |
| `Idempotency-Key` reused with a different body | original order returned (`200`) | `422` | use a new key per distinct order |
| Courier location update | `lat` or `lon` alone accepted | both together, or `422` | send both |
| Location update while offline | accepted | `409` | send `status: available` with the location |
| Courier with an assigned (not yet picked-up) order going offline | `409` | accepted; the order is re-queued and re-dispatched | handle `assigned → queued` events |
| `courier_id` after delivery/cancellation | cleared | kept (who delivered it) | don't use `courier_id != null` to mean "active" |
| Event messages | 6 fields | the same 6 plus `id`, `actor`, `reason`, `occurred_at` | none (additive); dedupe by `id` |
| `orders_by_status` metric | all statuses, updated on writes | non-terminal statuses, computed at scrape | for `delivered`/`cancelled` use `order_transitions_total` |
| WebSocket slow clients | unbounded buffer | closed with 1013 | reconnect with `?since=` |
| Production settings | – | `DISPATCH_ENVIRONMENT=production` refuses unsafe config | set it in production |
| Schema | – | migration `0002` | run `alembic upgrade head` (see above) |
| Python API (`app` package) | `EventBus.bind_loop`, `ErrorResponse` | removed; `subscribe()` returns `Subscription` objects | only affects code importing `app` |

---

## Development

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check .
mypy app                      # strict
pytest -q                     # SQLite: ~250 tests

# Against PostgreSQL (adds the concurrency tests). The database name must end
# in _test: the suite drops and recreates its tables.
TEST_DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/dispatch_test pytest -q
```

[`tools/audit/`](tools/audit/README.md) holds the heavier verification tools:
race harness, fault injection, mutation testing, dispatch simulator and
benchmarks.

## Continuous integration

* [`ci.yml`](.github/workflows/ci.yml), on every push and pull request:
  * lint, format, strict mypy, migration drift check and the tests on Python
    3.11–3.13 (SQLite);
  * the tests, a short race-harness run, the simulator/service cross-check and
    the benchmark budgets, against PostgreSQL 16;
  * the simulator regression tests;
  * a Docker Compose smoke test.
* [`audit.yml`](.github/workflows/audit.yml), nightly and on demand: full race
  runs (including across uvicorn workers), fault injection, mutation testing,
  benchmarks at 100k couriers, and the full simulation, with reports uploaded
  as artifacts.

## Project layout

```
app/
  config.py          # settings (env-driven, production checks)
  auth.py            # API-key checks (HTTP + WebSocket)
  database.py        # engine / session management
  models.py          # SQLAlchemy ORM models
  schemas.py         # Pydantic request/response models
  state_machine.py   # order lifecycle + allowed transitions
  geo.py             # haversine distance + ETA
  dispatch.py        # assignment, queueing, transitions, recovery sweep
  dispatch_policy.py # pure matching policies (cost / matching / greedy_fifo)
  invariants.py      # consistency checks (also a CLI)
  events.py          # event publication after commit; PostgreSQL LISTEN/NOTIFY
  metrics.py         # Prometheus metrics
  logging_config.py  # structured JSON logging + request ID
  main.py            # FastAPI app: routes, middleware, WebSocket
migrations/          # Alembic environment + versioned migrations
tests/               # pytest suite
tools/audit/         # races, faults, mutation, simulator, benchmarks
Dockerfile
docker-compose.yml   # Postgres + one-shot migrate + app
```
