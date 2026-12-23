"""Instrumentation and lock-partitioning prototypes, installed by monkeypatching.

Nothing here changes files in ``app/``. :func:`install` replaces
``app.dispatch.transaction`` (the name ``DispatchService`` uses) with a copy
that times every transaction, and wraps a few ``DispatchService`` methods to
label what each transaction was doing.

Recorded per label (e.g. ``create_order``, ``advance:delivered/kick``,
``location/kick``, ``sweep``):

* ``wait``: time spent in ``pg_advisory_xact_lock`` (queueing for the lock);
* ``hold``: time from acquiring the lock to the end of COMMIT (the lock is
  released at commit), i.e. the critical section the whole deployment shares;
* ``txn``: duration of transactions that don't take the lock;
* ``commit``: duration of COMMIT alone (includes the before-commit hook that
  writes staged events under the event-ordering lock, where the app has one).

Lock modes (``LockConfig.mode``):

``global``
    What the service does today: one key for everything.
``zone``
    Prototype of geographic partitioning that keeps today's guarantee. Space is
    cut into square cells of ``zone_km``. A pass at point p locks, in sorted
    order, every cell that intersects the square of half-width
    ``assignment_radius_km`` around p. Two passes whose search areas overlap
    therefore always share a cell and are serialised, exactly as under the
    global lock; passes far apart run in parallel. Cell locks are taken
    together with a *shared* lock on the global key, and passes without a
    location (the sweep, the full pass after a courier goes offline) take the
    global key *exclusively*, so they still see a quiescent world.
``zone_naive``
    Only the cell containing p. Cheaper, but two passes whose radii overlap
    across a cell border are no longer serialised. That reintroduces the lost
    wake-up the lock exists to prevent: an order created near a border is
    queued while a courier that became free just across the border looks for
    work and can't yet see the uncommitted order. The sweep repairs it later.

Location-kick variants (``LockConfig.kick``):

``always``  today: every location update of an available courier runs a
            local dispatch pass under the lock.
``precheck`` first ask, without the lock, whether any order is waiting within
            the radius; skip the pass if not. Same race as ``zone_naive``
            (an order still being created is invisible), bounded by the sweep.
``never``   location updates don't dispatch at all (upper bound for fully
            decoupled location ingestion; only the sweep and the other
            events dispatch).
"""

from __future__ import annotations

import contextvars
import functools
import json
import math
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import exists, select, text
from sqlalchemy.orm import Session

from tools.audit.scale._stats import Hist

OP: contextvars.ContextVar[str] = contextvars.ContextVar("scale_op", default="other")
# Point whose neighbourhood the current dispatch pass works on; None = everywhere.
POINT: contextvars.ContextVar[tuple[float, float] | None] = contextvars.ContextVar(
    "scale_point", default=None
)

_KM_PER_DEG_LAT = 111.195
_ZONE_KEY_BASE = 710_000_000


@dataclass
class LockConfig:
    mode: str = "global"  # global | zone | zone_naive
    zone_km: float = 20.0
    kick: str = "always"  # always | precheck | never
    # End the read transaction a command leaves open (its final reload) before
    # returning, so the connection goes back to the pool before FastAPI
    # validates the response in the threadpool (see FINDINGS.md, finding 0).
    release: bool = False
    # Phase-3 prototypes (see _strategies.py): mode may also be region | none | loop.
    create_split: bool = False
    pre_ping: bool = True
    event_lock: str = "app"  # app | none (upper bound, breaks event ordering)


CONFIG = LockConfig()


class Stats:
    """Thread-safe cumulative counters, dumped as JSON for cross-process merging."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.hists: dict[str, Hist] = {}
        self.counters: dict[str, int] = {}

    def add(self, name: str, ms: float) -> None:
        with self._lock:
            h = self.hists.get(name)
            if h is None:
                h = self.hists[name] = Hist()
            h.add(ms)

    def inc(self, name: str, n: int = 1) -> None:
        with self._lock:
            self.counters[name] = self.counters.get(name, 0) + n

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "hists": {k: v.to_json() for k, v in self.hists.items()},
                "counters": dict(self.counters),
            }


STATS = Stats()


def merge_snapshots(snaps: list[dict[str, Any]]) -> tuple[dict[str, Hist], dict[str, int]]:
    hists: dict[str, Hist] = {}
    counters: dict[str, int] = {}
    for s in snaps:
        for k, v in s["hists"].items():
            hists.setdefault(k, Hist()).merge(Hist.from_json(v))
        for k, v in s["counters"].items():
            counters[k] = counters.get(k, 0) + v
    return hists, counters


def diff_snapshots(
    after: tuple[dict[str, Hist], dict[str, int]], before: tuple[dict[str, Hist], dict[str, int]]
) -> tuple[dict[str, Hist], dict[str, int]]:
    hists = {k: (h.minus(before[0][k]) if k in before[0] else h) for k, h in after[0].items()}
    counters = {k: v - before[1].get(k, 0) for k, v in after[1].items()}
    return hists, counters


# -- lock keys -------------------------------------------------------------------


def _cell(lat: float, lon: float, zone_km: float) -> tuple[int, int]:
    # Equirectangular cells at a fixed reference latitude: cells are only lock
    # names, so they need to be consistent, not exactly square.
    dlat = zone_km / _KM_PER_DEG_LAT
    dlon = zone_km / (_KM_PER_DEG_LAT * math.cos(math.radians(50.0)))
    return math.floor(lat / dlat), math.floor(lon / dlon)


def _cell_key(cell: tuple[int, int]) -> int:
    # Stable 31-bit key per cell (Python's hash() is salted per process).
    a, b = cell
    return _ZONE_KEY_BASE + ((a * 73_856_093) ^ (b * 19_349_663)) % 400_000_000


def zone_keys(point: tuple[float, float], radius_km: float, cfg: LockConfig) -> list[int]:
    lat, lon = point
    if cfg.mode == "zone_naive":
        return [_cell_key(_cell(lat, lon, cfg.zone_km))]
    dlat = radius_km / _KM_PER_DEG_LAT
    dlon = radius_km / (_KM_PER_DEG_LAT * max(math.cos(math.radians(lat)), 1e-6))
    lo = _cell(lat - dlat, lon - dlon, cfg.zone_km)
    hi = _cell(lat + dlat, lon + dlon, cfg.zone_km)
    cells = {(a, b) for a in range(lo[0], hi[0] + 1) for b in range(lo[1], hi[1] + 1)}
    return sorted({_cell_key(c) for c in cells})  # sorted: no lock-order deadlocks


# -- instrumented transaction ------------------------------------------------------


def make_transaction(global_key: int, radius_km: float) -> Any:
    from app import database

    @contextmanager
    def transaction(session: Session, *, dispatch_lock: bool = False) -> Iterator[Session]:
        if session.in_transaction():
            session.commit()
        label = OP.get()
        start = time.perf_counter()
        acquired: float | None = None
        local = None
        from tools.audit.scale._strategies import SKIP_PASS

        if SKIP_PASS.get():
            # create_split: the insert transaction makes no assignment decision,
            # so it needs no dispatch lock (its pass runs after commit).
            dispatch_lock = False
        try:
            if dispatch_lock:
                if session.get_bind().dialect.name != "postgresql":
                    local = database._local_dispatch_lock
                    local.acquire()
                else:
                    point = POINT.get()
                    rkeys = None
                    if CONFIG.mode in ("region", "region_naive") and point is not None:
                        from tools.audit.scale._strategies import region_keys

                        naive = CONFIG.mode == "region_naive"
                        rkeys = region_keys(point, 0.0 if naive else radius_km)
                    if CONFIG.mode in ("none", "none_unsafe", "loop") and label != "sweep":
                        # Optimistic: no lock (CAS + unique index only).
                        dispatch_lock = False
                    elif CONFIG.mode == "global":
                        session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": global_key})
                    elif rkeys is not None:
                        STATS.inc("zone:cells_locked", len(rkeys))
                        STATS.inc("zone:passes")
                        session.execute(
                            text("SELECT pg_advisory_xact_lock_shared(:k)"), {"k": global_key}
                        )
                        for k in rkeys:
                            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": k})
                    elif point is None or CONFIG.mode != "zone" and CONFIG.mode != "zone_naive":
                        STATS.inc("zone:global_exclusive")
                        session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": global_key})
                    else:
                        keys = zone_keys(point, radius_km, CONFIG)
                        STATS.inc("zone:cells_locked", len(keys))
                        STATS.inc("zone:passes")
                        session.execute(
                            text("SELECT pg_advisory_xact_lock_shared(:k)"), {"k": global_key}
                        )
                        for k in keys:
                            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": k})
                if dispatch_lock:
                    acquired = time.perf_counter()
                    STATS.add(f"wait:{label}", (acquired - start) * 1000)
            yield session
            c0 = time.perf_counter()
            session.commit()
            STATS.add(f"commit:{label}", (time.perf_counter() - c0) * 1000)
        except BaseException:
            session.rollback()
            raise
        finally:
            if local is not None:
                local.release()
            end = time.perf_counter()
            if acquired is not None:
                STATS.add(f"hold:{label}", (end - acquired) * 1000)
            else:
                STATS.add(f"txn:{label}", (end - start) * 1000)

    return transaction


def _labelled(name: str, label: Any) -> None:
    from app.dispatch import DispatchService

    orig = getattr(DispatchService, name)

    @functools.wraps(orig)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        lab, point = label(self, *args, **kwargs)
        t1 = OP.set(lab)
        t2 = POINT.set(point) if point is not False else None
        start = time.perf_counter()
        try:
            result = orig(self, *args, **kwargs)
            if CONFIG.release and args and args[0].in_transaction():
                args[0].commit()  # read-only: just returns the connection
            return result
        finally:
            STATS.add(f"call:{lab}", (time.perf_counter() - start) * 1000)
            if t2 is not None:
                POINT.reset(t2)
            OP.reset(t1)

    setattr(DispatchService, name, wrapper)


def install(cfg: LockConfig | None = None) -> None:
    """Patch ``app.dispatch`` in this process. Idempotent per process."""
    import app.dispatch as dispatch
    from app.database import DISPATCH_LOCK_KEY
    from app.models import Order
    from app.state_machine import DISPATCHABLE_STATES

    if getattr(dispatch, "_scale_installed", False):
        return
    if cfg is not None:
        CONFIG.mode, CONFIG.zone_km, CONFIG.kick = cfg.mode, cfg.zone_km, cfg.kick
        CONFIG.release = cfg.release
        CONFIG.create_split, CONFIG.pre_ping = cfg.create_split, cfg.pre_ping
        CONFIG.event_lock = cfg.event_lock
    settings = dispatch.get_settings()
    radius = settings.assignment_radius_km
    dispatch.transaction = make_transaction(DISPATCH_LOCK_KEY, radius)  # type: ignore[attr-defined]
    svc = dispatch.DispatchService

    def create_label(self: Any, session: Any, data: Any, *a: Any, **k: Any) -> Any:
        return "create_order", (data.pickup_lat, data.pickup_lon)

    def advance_label(self: Any, session: Any, order: Any, target: Any, **k: Any) -> Any:
        return f"advance:{target.value}", False

    def courier_label(self: Any, session: Any, courier: Any, **k: Any) -> Any:
        if k.get("lat") is not None and k.get("status") is None:
            return "location", False
        return "courier_status", False

    def sweep_label(self: Any, session: Any) -> Any:
        return "sweep", None

    _labelled("create_order", create_label)
    _labelled("advance_order", advance_label)
    _labelled("update_courier", courier_label)
    _labelled("sweep", sweep_label)

    orig_kick = svc._kick_dispatch

    def kick(self: Any, session: Session, near: tuple[float, float] | None = None) -> None:
        parent = OP.get()
        t1 = OP.set(f"{parent}/kick")
        t2 = POINT.set(near)
        try:
            if near is not None and parent == "location":
                if CONFIG.kick == "never":
                    STATS.inc("kick:location:skipped")
                    return
                if CONFIG.kick == "precheck":
                    box, _ = dispatch._bbox(
                        near[0], near[1], radius, Order.pickup_lat, Order.pickup_lon
                    )
                    start = time.perf_counter()
                    waiting = session.scalar(
                        select(exists().where(Order.status.in_(list(DISPATCHABLE_STATES)), *box))
                    )
                    session.rollback()
                    STATS.add("txn:location/precheck", (time.perf_counter() - start) * 1000)
                    if not waiting:
                        STATS.inc("kick:location:skipped")
                        return
            orig_kick(self, session, near)
        finally:
            POINT.reset(t2)
            OP.reset(t1)

    svc._kick_dispatch = kick  # type: ignore[method-assign]

    orig_pq = svc.process_queue

    def process_queue(self: Any, session: Session, *, near: Any = None) -> int:
        n = int(orig_pq(self, session, near=near))
        STATS.inc(f"passes:{OP.get()}")
        if n:
            STATS.inc(f"passes_assigning:{OP.get()}")
            STATS.inc(f"assigned:{OP.get()}", n)
        return n

    svc.process_queue = process_queue  # type: ignore[method-assign]

    orig_apply = svc._apply_assignment

    def apply(self: Any, *args: Any, **kwargs: Any) -> bool:
        ok = bool(orig_apply(self, *args, **kwargs))
        if not ok:
            STATS.inc("lost_claims")
        return ok

    svc._apply_assignment = apply  # type: ignore[method-assign]

    from tools.audit.scale import _strategies

    _strategies.install(CONFIG)
    dispatch._scale_installed = True  # type: ignore[attr-defined]


def start_stats_writer(directory: str, interval: float = 0.5) -> None:
    """Dump this process's stats to ``directory/<pid>.json`` periodically."""
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{os.getpid()}.json")

    def loop() -> None:
        while True:
            tmp = path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(STATS.snapshot(), f)
            os.replace(tmp, path)
            time.sleep(interval)

    threading.Thread(target=loop, name="scale-stats", daemon=True).start()


def read_stats_dir(directory: str) -> tuple[dict[str, Hist], dict[str, int]]:
    snaps = []
    for name in os.listdir(directory):
        if name.endswith(".json"):
            try:
                with open(os.path.join(directory, name)) as f:
                    snaps.append(json.load(f))
            except (OSError, ValueError):
                continue
    return merge_snapshots(snaps)
