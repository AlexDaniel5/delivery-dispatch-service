"""Application configuration.

Settings come from environment variables with the ``DISPATCH_`` prefix (and, for
local development, a ``.env`` file; set ``DISPATCH_ENV_FILE=""`` to disable it,
as the test suite does).

Invalid values fail at startup instead of at request time: a non-positive
speed used to make every assignment raise *after* the order was committed,
leaving it stranded (audit finding D19/D38).

``environment=production`` turns on fail-closed checks: API keys must be
configured, SQLite and ``create_all`` are refused, and the interactive API docs
are off unless explicitly enabled.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DispatchPolicyName = Literal["greedy_fifo", "cost", "matching", "planned"]


class Settings(BaseSettings):
    """Runtime settings, overridable via environment variables (prefix ``DISPATCH_``)."""

    model_config = SettingsConfigDict(
        env_prefix="DISPATCH_",
        env_file=os.environ.get("DISPATCH_ENV_FILE", ".env") or None,
    )

    environment: Literal["development", "production"] = "development"

    database_url: str = "sqlite:///./dispatch.db"

    # -- dispatch ----------------------------------------------------------
    # Maximum pickup distance (km) a courier may be from an order to be eligible.
    assignment_radius_km: float = Field(default=10.0, gt=0, le=1000)
    # Assumed average courier speed used for travel-time estimates.
    courier_speed_kmh: float = Field(default=30.0, gt=0, le=300)
    # How queued orders are matched to free couriers (see app/dispatch_policy.py).
    dispatch_policy: DispatchPolicyName = "cost"
    # Minutes of courier travel time traded for one minute of order age in the
    # ``cost``/``matching`` policies. 0 = pure proximity (can starve far orders).
    dispatch_age_weight: float = Field(default=0.25, ge=0, le=10)
    # Upper bound on queued orders considered in one dispatch pass.
    dispatch_batch_limit: int = Field(default=500, ge=1, le=10_000)

    # -- order timing and the ``planned`` policy (app/planner.plan_commitments)
    # Promise applied to orders created without deliver_by. None: no promise.
    default_delivery_minutes: float | None = Field(default=None, gt=0, le=14 * 24 * 60)
    # Minutes at the pickup and at the drop-off (parking, handover).
    pickup_service_minutes: float = Field(default=2.0, ge=0, le=120)
    dropoff_service_minutes: float = Field(default=2.0, ge=0, le=120)
    # An idle courier planned for an order that isn't ready is committed once
    # it would arrive no more than this many minutes before the order is
    # ready; until then it stays free. None: commit idle couriers at once.
    planned_commit_slack_minutes: float | None = Field(default=None, ge=0, le=240)
    # Plan an order tentatively onto a busy courier only if that courier is
    # expected to be free within this many minutes.
    planned_lookahead_minutes: float = Field(default=15.0, ge=0, le=240)
    # Moving a tentative order to another courier must gain this many minutes.
    planned_switch_penalty_minutes: float = Field(default=2.0, ge=0, le=60)
    # Starvation guard: once an order has been ready this long, each further
    # minute of waiting earns it this many minutes of selection credit over
    # newer orders (empty: absolute precedence). A trade-off, measured in
    # tools/audit/sim3/results_v4.md: a stronger guard shortens the longest
    # waits under overload but gives back on-time deliveries.
    planned_max_hold_minutes: float = Field(default=20.0, gt=0, le=24 * 60)
    planned_starvation_credit_per_minute: float | None = Field(default=3.0, ge=0, le=1000)
    # Each minute an order is late counts as this many minutes of delivery
    # time (times 3 for high priority).
    planned_lateness_weight: float = Field(default=2.0, ge=0, le=100)
    # Nearest idle and nearest busy couriers considered per order.
    planned_candidates: int = Field(default=8, ge=1, le=100)
    # Couriers whose last location update is older than this are not dispatched.
    # None disables the check (backward compatible with clients that never ping).
    courier_location_max_age_seconds: float | None = Field(default=None, gt=0)

    # -- recovery sweep ----------------------------------------------------
    # Seconds between background integrity sweeps; 0 disables the background task.
    sweep_interval_seconds: float = Field(default=10.0, ge=0)
    # A ``pending`` order older than this is treated as orphaned and re-dispatched.
    stale_pending_seconds: float = Field(default=30.0, gt=0)

    # -- database ----------------------------------------------------------
    # Sized together with the request threadpool (``threadpool_size``) so requests
    # don't time out waiting for a connection while threads are free (D24).
    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=30, ge=0)
    db_pool_timeout_seconds: float = Field(default=10.0, gt=0)
    db_connect_timeout_seconds: int = Field(default=5, ge=1)
    # PostgreSQL server-side limits; 0 disables. Without them a hung database or a
    # runaway query pins request threads forever (D25, D26).
    db_statement_timeout_ms: int = Field(default=10_000, ge=0)
    db_idle_in_transaction_timeout_ms: int = Field(default=30_000, ge=0)
    # Size of the AnyIO threadpool that runs synchronous request handlers.
    threadpool_size: int = Field(default=40, ge=1)

    # -- HTTP / runtime ------------------------------------------------------
    # Emit one JSON log line per HTTP request.
    request_logging: bool = True
    # Create tables on startup. Development convenience only; refused in production.
    auto_create_tables: bool = True
    # Comma-separated bootstrap API keys; each acts as an ``admin`` principal.
    # Scoped keys (courier, merchant, dispatcher) live in the database
    # (``python -m app.keys`` or ``/admin/api-keys``).
    api_keys: str = ""
    # Require a key on every data endpoint even when DISPATCH_API_KEYS is empty
    # (deployments that use database keys only). With neither, the API is open
    # (development only).
    require_auth: bool = False
    # Secret mixed into the stored hash of database keys (HMAC-SHA256), so a
    # leaked api_keys table alone can't be used to check guesses. Changing it
    # invalidates every database key.
    api_key_pepper: str = ""
    # How long a resolved database key is cached per process. A revoked key
    # stops working within this many seconds (immediately on the worker that
    # revoked it), including on open WebSockets.
    api_key_cache_seconds: float = Field(default=30.0, ge=0, le=600)
    # When set, GET /metrics requires "Authorization: Bearer <token>". Unset:
    # open, as before (then serve /metrics on an internal network only).
    metrics_token: str = ""
    # Courier keys may not report a location that implies travelling faster
    # than this since their last fix (anti-spoofing); jumps under
    # location_jump_tolerance_km are always accepted (GPS noise). Staff keys
    # are not limited (manual corrections).
    max_courier_speed_kmh: float = Field(default=150.0, gt=0)
    # A location report from an available courier runs a dispatch pass (under
    # the global dispatch lock) only if it moved the courier at least this far.
    # Measured: 61-82% of lock time went to passes after GPS pings, and 1 of
    # 80,753 assigned anything (tools/audit/scale/FINDINGS.md). Smaller drifts
    # into a waiting order's range are picked up by the sweep. 0 = every report.
    location_dispatch_min_move_km: float = Field(default=1.0, ge=0)
    # Token-bucket limits per merchant/courier key, per worker (app.ratelimit).
    # Staff keys are not limited. 0 disables a limit. Each order creation holds
    # the global dispatch lock for ~40-60 ms under load, so one merchant at 5/s
    # with burst 50 (x4 workers) pushed another merchant's p50 to 730-950 ms;
    # at 1/s burst 10 it stayed at 54-57 ms (tools/audit/events/FINDINGS.md 5.4).
    rate_orders_per_s: float = Field(default=1.0, ge=0)
    rate_orders_burst: float = Field(default=10.0, ge=1)
    rate_courier_updates_per_s: float = Field(default=2.0, ge=0)
    rate_courier_updates_burst: float = Field(default=10.0, ge=1)
    rate_status_per_s: float = Field(default=2.0, ge=0)
    rate_status_burst: float = Field(default=20.0, ge=1)
    rate_reads_per_s: float = Field(default=10.0, ge=0)
    rate_reads_burst: float = Field(default=50.0, ge=1)
    # Open /ws/orders connections per merchant/courier key, per worker. 0 = no cap.
    ws_max_connections_per_key: int = Field(default=5, ge=0)
    # Events sent in one ?since= replay before the server closes with 1013
    # ("resume with ?since=<last id>"); bounds the work of one connection.
    ws_max_replay_events: int = Field(default=10_000, ge=100)
    location_jump_tolerance_km: float = Field(default=1.0, ge=0)
    # Serve /docs, /redoc and /openapi.json. Defaults to on in development only.
    docs_enabled: bool | None = None
    # Comma-separated browser origins allowed to open /ws/orders. Empty = no
    # Origin restriction (non-browser clients send no Origin header).
    ws_allowed_origins: str = ""
    # Events buffered per WebSocket client before it is disconnected as too
    # slow (close code 1013); it can resume with ?since=. Bounds memory.
    ws_max_buffered_events: int = Field(default=1000, ge=10, le=100_000)
    # Order-event delivery to WebSocket clients: "local" (in-process, single
    # worker only), "postgres" (LISTEN/NOTIFY, works across workers/replicas),
    # or "auto" (postgres when the database is PostgreSQL).
    event_transport: Literal["auto", "local", "postgres"] = "auto"

    @model_validator(mode="after")
    def _validate(self) -> Settings:
        if self.api_keys.strip() and not self.api_key_set:
            # e.g. DISPATCH_API_KEYS=" , " -- looks configured but parses to nothing,
            # which used to silently disable auth (D32).
            raise ValueError("DISPATCH_API_KEYS is set but contains no usable key")
        if self.event_transport == "postgres" and not self.is_postgres:
            raise ValueError("DISPATCH_EVENT_TRANSPORT=postgres requires a PostgreSQL database")
        if self.environment == "production":
            problems = []
            if not self.auth_enabled:
                problems.append("DISPATCH_API_KEYS or DISPATCH_REQUIRE_AUTH must be set")
            if self.is_sqlite:
                problems.append("SQLite is not supported; set DISPATCH_DATABASE_URL to PostgreSQL")
            if self.auto_create_tables:
                problems.append(
                    "DISPATCH_AUTO_CREATE_TABLES must be false (run Alembic migrations)"
                )
            if problems:
                raise ValueError("production configuration is unsafe: " + "; ".join(problems))
        return self

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def api_key_set(self) -> frozenset[str]:
        """Parsed, de-duplicated set of configured API keys."""
        return frozenset(key.strip() for key in self.api_keys.split(",") if key.strip())

    @property
    def auth_enabled(self) -> bool:
        """True when every data request must carry a valid key."""
        return bool(self.api_key_set) or self.require_auth

    @property
    def docs_are_enabled(self) -> bool:
        if self.docs_enabled is not None:
            return self.docs_enabled
        return self.environment == "development"

    @property
    def ws_origin_set(self) -> frozenset[str]:
        return frozenset(o.strip() for o in self.ws_allowed_origins.split(",") if o.strip())

    @property
    def resolved_event_transport(self) -> Literal["local", "postgres"]:
        if self.event_transport == "auto":
            return "postgres" if self.is_postgres else "local"
        return self.event_transport


@lru_cache
def get_settings() -> Settings:
    """Return a cached :class:`Settings` instance."""
    return Settings()
