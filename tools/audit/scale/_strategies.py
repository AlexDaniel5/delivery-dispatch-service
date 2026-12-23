"""Phase-3 lock-scalability prototypes (FINDINGS.md, finding 6), by monkeypatching.

Nothing in ``app/`` is edited. :func:`install` is called from
:func:`tools.audit.scale._instrument.install` after the instrumentation is in
place; the transaction wrapper there consults :data:`CONFIG.mode` to decide
which advisory lock (if any) a dispatch transaction takes.

Modes (``LockConfig.mode``) added here
--------------------------------------
``region``
    One advisory key per *region* (here: one region per synthetic city). A
    pass at point p locks, in sorted order, every region whose box, expanded by
    the assignment radius (x1.1 for the equirectangular approximation),
    contains p, plus the global key *shared*; passes without a point (sweep,
    full pass) take the global key exclusively. Two passes whose search disks
    can contain a common courier or order always share a key (see FINDINGS).
    Points outside every region fall back to the global key, exclusive.
``none``
    Optimistic: dispatch passes take no lock at all. Safety rests on the
    compare-and-set claims and ``uq_orders_active_courier``. ``create_split``
    is forced on (see below) so that every pass starts after the change that
    triggered it has committed, which is what makes lost wake-ups impossible
    without a lock. The sweep still takes the global key (sweeps serialise
    only with each other).
``loop``
    Requests never dispatch: ``create_order`` inserts and commits an order as
    ``pending``; couriers freeing up or moving don't kick. One dispatcher per
    region, elected with a *session-level* ``pg_try_advisory_lock(region key)``
    on a dedicated connection, runs a batch pass over the region's waiting
    orders every ``loop_ms``. Each process leads at most
    ceil(regions / workers) regions so leaders spread over processes. Passes
    take no transaction lock: one leader per region avoids duplicate planning,
    and the CAS claims keep cross-region (and split-brain) races safe.

Other switches
--------------
``create_split``
    ``create_order`` commits the new order first (no dispatch in that
    transaction), then runs the pass for it in a second transaction, under the
    mode's lock. The lock then no longer covers the insert, its event write or
    the commit of the insert.
``pre_ping``
    False disables ``pool_pre_ping`` on the app engine (one round trip per
    pool checkout saved). Production would rely on ``pool_recycle`` and on
    retrying a disconnect error instead.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import math
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

KM_PER_DEG = 111.195
FULL_PASS_S = 2.0
REGION_KEY_BASE = 720_000_000
SKIP_PASS: contextvars.ContextVar[bool] = contextvars.ContextVar("scale_skip_pass", default=False)
REPAIR_ONLY: contextvars.ContextVar[bool] = contextvars.ContextVar("scale_repair", default=False)
# Held by every loop tick; the race harness holds it while truncating tables.
TICK_LOCK = threading.Lock()


@dataclass(frozen=True)
class Region:
    rid: int
    lat0: float
    lat1: float
    lon0: float
    lon1: float

    @property
    def key(self) -> int:
        return REGION_KEY_BASE + self.rid

    def near(self, lat: float, lon: float, margin_km: float) -> bool:
        """Within ``margin_km`` of the box (approximate, conservative)."""
        dlat = margin_km / KM_PER_DEG
        dlon = margin_km / (KM_PER_DEG * max(math.cos(math.radians(lat)), 1e-6))
        return (
            self.lat0 - dlat <= lat <= self.lat1 + dlat
            and self.lon0 - dlon <= lon <= self.lon1 + dlon
        )


def regions_for_workload(cities: int, city_km: float, margin_km: float = 30.0) -> list[Region]:
    """One region per synthetic city: the city square plus ``margin_km``.

    Cities are >= 200 km apart, so the regions are disjoint and every order of
    the workload falls in exactly one (a partition, as ownership requires).
    """
    from tools.audit.scale._workload import city_center

    out = []
    for k in range(cities):
        lat, lon = city_center(k)
        h = city_km / 2 + margin_km
        dlat = h / KM_PER_DEG
        dlon = h / (KM_PER_DEG * math.cos(math.radians(lat)))
        out.append(Region(k, lat - dlat, lat + dlat, lon - dlon, lon + dlon))
    return out


def regions_to_env(regions: list[Region]) -> str:
    return json.dumps([[r.rid, r.lat0, r.lat1, r.lon0, r.lon1] for r in regions])


def regions_from_env(raw: str | None) -> list[Region]:
    if not raw:
        return []
    return [Region(int(a), b, c, d, e) for a, b, c, d, e in json.loads(raw)]


@dataclass
class StrategyConfig:
    regions: list[Region] = field(default_factory=list)
    loop_ms: float = 100.0
    workers: int = 1
    loop_batch: int = 200
    epoch: int = 0  # bumped by the race harness after truncating tables


STRAT = StrategyConfig()


def region_keys(point: tuple[float, float], radius_km: float) -> list[int] | None:
    """Region lock keys for a pass at ``point``; None = global exclusive."""
    keys = sorted(r.key for r in STRAT.regions if r.near(point[0], point[1], radius_km * 1.1))
    return keys or None


def install(cfg: Any) -> None:
    """Install the mode/switch patches (called once per process)."""
    import app.dispatch as dispatch
    from tools.audit.scale._instrument import OP, STATS

    svc = dispatch.DispatchService

    if not cfg.pre_ping:
        from app.database import get_engine

        get_engine().pool._pre_ping = False

    if cfg.event_lock == "none":
        # Upper bound only: event ids no longer follow commit order, which
        # breaks the resume guarantee of /ws/orders?since= (and the region
        # loop's event cursor). Measures what the ordering lock costs.
        from sqlalchemy import insert

        import app.events as events

        def insert_staged(session: Session) -> None:
            staged = [values for values, _ in session.info.pop(events._STAGED_KEY, ())]
            if not staged:
                return
            ids = session.scalars(
                insert(events.OrderEvent).returning(
                    events.OrderEvent.id, sort_by_parameter_order=True
                ),
                staged,
            ).all()
            for values, new_id in zip(staged, ids, strict=True):
                events.record_event(
                    session, events.event_message(events.OrderEvent(id=new_id, **values))
                )

        events._insert_staged = insert_staged  # type: ignore[assignment]

    # Count deadlocks / serialization failures that _retry absorbs.
    orig_retryable = dispatch._is_retryable

    def is_retryable(exc: Any) -> bool:
        ok = bool(orig_retryable(exc))
        STATS.inc(f"retryable:{getattr(exc.orig, 'sqlstate', '?')}" if ok else "nonretryable")
        return ok

    dispatch._is_retryable = is_retryable  # type: ignore[assignment]

    orig_pass = svc._dispatch_pass

    def dispatch_pass(self: Any, session: Session, **kw: Any) -> Any:
        if SKIP_PASS.get() or REPAIR_ONLY.get():
            return []
        return orig_pass(self, session, **kw)

    svc._dispatch_pass = dispatch_pass  # type: ignore[method-assign]

    if cfg.mode in ("none", "loop"):
        # Lock-free passes that claim several (order, courier) pairs in one
        # transaction deadlock with each other and with the sweep (measured;
        # each PostgreSQL deadlock costs deadlock_timeout, 1 s). Commit each
        # successful claim on its own: a transaction then holds at most one
        # order row and one courier row, always locked order -> courier, so
        # claims can't form a cycle, and the blocking compare-and-set keeps its
        # semantics (wait for the other claim, then re-check). A first version
        # used SKIP LOCKED instead and lost wake-ups (both passes backed off).
        orig_apply = svc._apply_assignment

        def apply(self: Any, session: Session, *a: Any, **k: Any) -> bool:
            ok = bool(orig_apply(self, session, *a, **k))
            if ok:
                session.commit()  # events staged by the claim are written here
                STATS.inc("claim_commits")
            return ok

        svc._apply_assignment = apply  # type: ignore[method-assign]

    if cfg.mode == "loop":
        # The region loops are the only dispatchers; the sweep only repairs
        # (its full pass across regions is what deadlocked with the loops).
        orig_sweep = svc.sweep

        def sweep(self: Any, session: Session) -> Any:
            token = REPAIR_ONLY.set(True)
            try:
                return orig_sweep(self, session)
            finally:
                REPAIR_ONLY.reset(token)

        svc.sweep = sweep  # type: ignore[method-assign]

    split = cfg.create_split or cfg.mode in ("none", "loop")
    if split:
        orig_create = svc.create_order

        def create_order(self: Any, session: Session, data: Any, *a: Any, **k: Any) -> Any:
            token = SKIP_PASS.set(True)
            try:
                order, created = orig_create(self, session, data, *a, **k)
            finally:
                SKIP_PASS.reset(token)
            if not created or cfg.mode == "loop":
                return order, created
            label = OP.set("create_order/pass")
            try:
                # Same lock as any pass under this mode; the order is committed,
                # so every later pass (and this one) can see it.
                with dispatch.transaction(session, dispatch_lock=True):
                    orig_pass(self, session, actor="dispatcher", order_ids={order.id})
            except Exception:
                session.rollback()
                STATS.inc("create_pass_failed")
            finally:
                OP.reset(label)
            session.refresh(order)
            return order, created

        svc.create_order = create_order  # type: ignore[method-assign]

    if cfg.mode == "loop":
        orig_kick = svc._kick_dispatch

        def no_kick(self: Any, session: Session, near: Any = None) -> None:
            STATS.inc("kick:loop:skipped")

        svc._kick_dispatch = no_kick  # type: ignore[method-assign]
        svc._scale_orig_kick = orig_kick  # type: ignore[attr-defined]


# -- per-region dispatcher loops -------------------------------------------------------


class RegionLoops:
    """One thread per region in this process; each competes for leadership."""

    def __init__(self, url: str) -> None:
        import psycopg

        self._psycopg = psycopg
        self.conninfo = url.replace("postgresql+psycopg://", "postgresql://")
        self.max_lead = max(1, math.ceil(len(STRAT.regions) / max(1, STRAT.workers)))
        self.leading: set[int] = set()
        self._mu = threading.Lock()
        self.stop = threading.Event()

    def start(self) -> None:
        for r in STRAT.regions:
            threading.Thread(
                target=self._run, args=(r,), name=f"region-{r.rid}", daemon=True
            ).start()

    def _try_lead(self, region: Region) -> Any:
        with self._mu:
            if len(self.leading) >= self.max_lead:
                return None
        conn = self._psycopg.connect(self.conninfo, autocommit=True)
        got = conn.execute("SELECT pg_try_advisory_lock(%s)", (region.key,)).fetchone()[0]
        if not got:
            conn.close()
            return None
        with self._mu:
            if len(self.leading) >= self.max_lead:
                conn.close()  # closing the session releases the lock
                return None
            self.leading.add(region.rid)
        return conn

    def _run(self, region: Region) -> None:
        from tools.audit.scale._instrument import STATS

        # Stagger the first attempt by pid so leaders spread across processes.
        time.sleep((os.getpid() % 7) * 0.05)
        while not self.stop.is_set():
            conn = None
            try:
                conn = self._try_lead(region)
            except Exception:
                STATS.inc("loop:leader_connect_error")
            if conn is None:
                self.stop.wait(1.0)
                continue
            STATS.inc(f"loop:leader_acquired:{region.rid}")
            try:
                self._lead(region, conn)
            except Exception:
                STATS.inc("loop:leader_lost")
            finally:
                with self._mu:
                    self.leading.discard(region.rid)
                with contextlib.suppress(Exception):
                    conn.close()

    def _lead(self, region: Region, conn: Any) -> None:
        """Leader loop for one region.

        Each tick plans one batch, in one transaction, made of:

        * new orders (``pending``: never planned) whose pickup is in the region;
        * queued orders within the radius of a courier freed since the last
          tick. Freed couriers come from tailing ``order_events`` by id: ids
          are drawn at commit under the event-ordering lock, so once id n is
          visible every smaller id is too, and a cursor never skips an event;
        * every ``FULL_PASS_S``, all waiting orders of the region (covers
          couriers that became available without an order event, e.g. PATCH
          or registration, and anything a skipped claim left behind).

        Re-planning the whole regional backlog every tick (the first version)
        cost O(backlog) per tick and collapsed under overload.
        """
        import app.dispatch as dispatch
        from app.database import SessionLocal
        from app.models import Courier, Order, OrderEvent
        from app.state_machine import DISPATCHABLE_STATES, OrderStatus
        from tools.audit.scale._instrument import OP, STATS

        svc = dispatch.DispatchService()
        radius = svc.settings.assignment_radius_km
        period = STRAT.loop_ms / 1000.0
        last_check = time.monotonic()
        last_full = 0.0
        next_tick = time.monotonic()
        in_region = (
            Order.pickup_lat.between(region.lat0, region.lat1),
            Order.pickup_lon.between(region.lon0, region.lon1),
        )
        with SessionLocal() as session:
            cursor = session.scalar(select(func.max(OrderEvent.id))) or 0
        epoch = STRAT.epoch
        while not self.stop.is_set():
            now = time.monotonic()
            if now < next_tick:
                self.stop.wait(next_tick - now)
            next_tick = max(next_tick + period, time.monotonic())
            if time.monotonic() - last_check > 1.0:
                conn.execute("SELECT 1")  # raises if the leader session is gone
                last_check = time.monotonic()
            t0 = time.perf_counter()
            token = OP.set("loop")
            try:
                with TICK_LOCK, SessionLocal() as session:
                    full = time.monotonic() - last_full >= FULL_PASS_S
                    states = list(DISPATCHABLE_STATES) if full else [OrderStatus.PENDING]
                    ids = set(
                        session.execute(
                            select(Order.id)
                            .where(Order.status.in_(states), *in_region)
                            .order_by(Order.created_at, Order.id)
                            .limit(STRAT.loop_batch)
                        ).scalars()
                    )
                    top = session.scalar(select(func.max(OrderEvent.id))) or 0
                    if top < cursor or epoch != STRAT.epoch:  # race harness truncated
                        cursor, epoch = 0, STRAT.epoch
                    freed = session.execute(
                        select(Courier.lat, Courier.lon)
                        .join(OrderEvent, OrderEvent.courier_id == Courier.id)
                        .where(
                            OrderEvent.id > cursor,
                            OrderEvent.id <= top,
                            OrderEvent.to_status.in_(["delivered", "cancelled"]),
                            Courier.status == "available",
                            Courier.lat.between(region.lat0, region.lat1),
                            Courier.lon.between(region.lon0, region.lon1),
                        )
                    ).all()
                    cursor = top
                    for lat, lon in freed:
                        box, _ = dispatch._bbox(
                            lat, lon, radius, Order.pickup_lat, Order.pickup_lon
                        )
                        ids.update(
                            session.execute(
                                select(Order.id)
                                .where(Order.status == OrderStatus.QUEUED, *box)
                                .limit(STRAT.loop_batch)
                            ).scalars()
                        )
                    session.rollback()
                    if full:
                        last_full = time.monotonic()
                        STATS.inc("loop:full_passes")
                    STATS.add("loop:batch_size", float(len(ids)))
                    STATS.inc("loop:freed_couriers", len(freed))
                    if ids:
                        with dispatch.transaction(session, dispatch_lock=True):
                            won = svc._dispatch_pass(session, actor="dispatcher", order_ids=ids)
                        STATS.inc("loop:assigned", len(won))
                        STATS.inc("passes_assigning:loop" if won else "loop:idle_passes")
                    STATS.inc("loop:ticks")
            except Exception as exc:
                STATS.inc(f"loop:error:{type(exc).__name__}")
            finally:
                OP.reset(token)
                STATS.add("loop:tick_ms", (time.perf_counter() - t0) * 1000)


_LOOPS: RegionLoops | None = None


def start_loops(url: str) -> RegionLoops:
    global _LOOPS
    if _LOOPS is None:
        _LOOPS = RegionLoops(url)
        _LOOPS.start()
    return _LOOPS


def stop_loops() -> None:
    if _LOOPS is not None:
        _LOOPS.stop.set()


def text_lock(session: Session, key: int, shared: bool = False) -> None:
    fn = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    session.execute(text(f"SELECT {fn}(:k)"), {"k": key})
