"""Targeted race checks for the phase-3 lock modes (FINDINGS.md, finding 6).

One mode per process (the patches are process-wide). Threads with separate
sessions are released by a barrier; the background sweep is off, so anything
the dispatch path misses stays visible. After every round: the full
invariant set (``app.invariants``) plus scenario-specific outcomes.

Scenarios
---------
``wakeup``
    Lost wake-up. Courier X carries order P (picked up). Concurrently: create
    order A next to X, and deliver P (frees X next to A). Correct outcome: A is
    assigned to X. Failure: A waits while X is idle (only the sweep would fix it).
``border``
    Same as ``wakeup`` but A and X are on opposite sides of a region border
    (2 km apart), for the region modes.
``hot``
    Eight concurrent orders next to one free courier: exactly one is assigned,
    nobody holds two orders, the rest wait.
``offline_cancel``
    A courier goes offline while staff cancel its assigned order (opposite
    row-lock order in the app; counts deadlocks and slow rounds).
``swarm``
    Six queued orders in a cluster and six busy couriers delivering into it
    concurrently: every order ends assigned (overlapping multi-order passes;
    exercises lost claims, re-planning and deadlocks).

Modes: those of ``load --lock`` plus ``none_unsafe`` (no lock and no create
split: the design the lock exists to prevent) and ``region_naive`` (region
lock of the point's own region only), both to show the harness detects the
hazard.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from typing import Any

BORDER_LAT = 1.0
KM = 1 / 111.195


def run_race(args: Any, url: str) -> dict[str, Any]:
    from tools.audit._db import reset_schema, wipe
    from tools.audit.scale._instrument import STATS, LockConfig, install
    from tools.audit.scale._strategies import STRAT, TICK_LOCK, Region, start_loops, stop_loops

    # Two regions sharing a border at lat 1.0; everything else is unowned.
    STRAT.regions = [Region(0, 0.0, BORDER_LAT, -1.0, 1.0), Region(1, BORDER_LAT, 2.0, -1.0, 1.0)]
    STRAT.loop_ms = args.loop_ms
    mode = args.lock
    install(
        LockConfig(
            mode=mode,
            create_split=args.create_split,
            pre_ping=True,
        )
    )
    with TICK_LOCK:
        reset_schema()
    if mode == "loop":
        start_loops(url)

    from sqlalchemy import select

    from app.database import SessionLocal
    from app.dispatch import DispatchService
    from app.invariants import check_invariants
    from app.models import Courier, Order
    from app.schemas import CourierCreate, OrderCreate
    from app.state_machine import CourierStatus, OrderStatus

    svc = DispatchService()
    results: dict[str, Any] = {}
    scenarios = args.scenarios.split(",")

    def order_at(lat: float, lon: float) -> OrderCreate:
        return OrderCreate(pickup_lat=lat, pickup_lon=lon, dropoff_lat=lat, dropoff_lon=lon + KM)

    def settle() -> None:
        if mode == "loop":
            time.sleep(3 * args.loop_ms / 1000 + 0.5)

    def run_threads(fns: list[Any]) -> list[BaseException]:
        barrier = threading.Barrier(len(fns))
        errors: list[BaseException] = []

        def wrap(fn: Any) -> None:
            with SessionLocal() as s:
                barrier.wait()
                try:
                    fn(s)
                except Exception as exc:  # recorded, not fatal
                    errors.append(exc)

        ts = [threading.Thread(target=wrap, args=(f,)) for f in fns]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=60)
        return errors

    def setup_carrying(lat: float, lon: float) -> tuple[str, str]:
        """A courier at (lat, lon) carrying a picked-up order delivered at (lat, lon)."""
        with SessionLocal() as s:
            c = svc.register_courier(s, CourierCreate(name="x", lat=lat, lon=lon))
            o, _ = svc.create_order(s, order_at(lat, lon))
            if mode == "loop":
                settle()
                s.expire_all()
            o = s.get(Order, o.id, populate_existing=True)
            assert o is not None and o.courier_id == c.id, "setup: order not assigned"
            svc.advance_order(s, o.id, OrderStatus.PICKED_UP)
            return c.id, o.id

    for scenario in scenarios:
        before = dict(STATS.snapshot()["counters"])
        out: Counter[str] = Counter()
        violations: list[str] = []
        t0 = time.perf_counter()
        for _ in range(args.rounds):
            with TICK_LOCK:
                wipe()
                STRAT.epoch += 1
            if scenario in ("wakeup", "border"):
                if scenario == "wakeup":
                    x_lat, a_lat = 0.5, 0.5 + 1 * KM
                else:
                    x_lat, a_lat = BORDER_LAT + 1 * KM, BORDER_LAT - 1 * KM
                cid, pid = setup_carrying(x_lat, 0.0)
                box: dict[str, str] = {}

                def create(s: Any, a_lat: float = a_lat, box: dict[str, str] = box) -> None:
                    box["a"] = svc.create_order(s, order_at(a_lat, 0.0))[0].id

                def deliver(s: Any, pid: str = pid) -> None:
                    svc.advance_order(s, pid, OrderStatus.DELIVERED)

                errs = run_threads([create, deliver])
                settle()
                for e in errs:
                    out[f"error:{type(e).__name__}"] += 1
                with SessionLocal() as s:
                    a = s.get(Order, box.get("a", ""))
                    x = s.get(Courier, cid)
                    if a is None or x is None:
                        out["missing"] += 1
                    elif a.courier_id == cid and a.status == OrderStatus.ASSIGNED:
                        out["assigned_to_x"] += 1
                    elif a.status in (OrderStatus.PENDING, OrderStatus.QUEUED) and (
                        x.status == CourierStatus.AVAILABLE
                    ):
                        out["LOST_WAKEUP"] += 1
                    else:
                        out[f"other:{a.status.value}/{x.status.value}"] += 1
            elif scenario == "hot":
                with SessionLocal() as s:
                    cid = svc.register_courier(s, CourierCreate(name="y", lat=0.5, lon=0.0)).id
                fns = [
                    (lambda s, i=i: svc.create_order(s, order_at(0.5 + (i + 1) * 0.1 * KM, 0.0)))
                    for i in range(8)
                ]
                errs = run_threads(fns)
                settle()
                for e in errs:
                    out[f"error:{type(e).__name__}"] += 1
                with SessionLocal() as s:
                    held = s.scalars(
                        select(Order).where(
                            Order.courier_id == cid, Order.status == OrderStatus.ASSIGNED
                        )
                    ).all()
                    out[f"assigned={len(held)}"] += 1
            elif scenario == "swarm":
                pids = [setup_carrying(0.5 + i * 0.2 * KM, 0.0)[1] for i in range(6)]
                with SessionLocal() as s:
                    for i in range(6):
                        svc.create_order(s, order_at(0.5 + i * 0.3 * KM, 0.002))
                fns = [
                    (lambda s, p=p: svc.advance_order(s, p, OrderStatus.DELIVERED)) for p in pids
                ]
                errs = run_threads(fns)
                settle()
                for e in errs:
                    out[f"error:{type(e).__name__}"] += 1
                with SessionLocal() as s:
                    waiting = s.scalars(
                        select(Order).where(
                            Order.status.in_([OrderStatus.PENDING, OrderStatus.QUEUED])
                        )
                    ).all()
                    out["all_assigned" if not waiting else f"LEFT_WAITING={len(waiting)}"] += 1
            elif scenario == "offline_cancel":
                # Lock-order inversion in the app: update_courier(offline) locks
                # courier -> order, advance_order(cancelled) locks order -> courier.
                with SessionLocal() as s:
                    cid = svc.register_courier(s, CourierCreate(name="z", lat=0.5, lon=0.0)).id
                    oid = svc.create_order(s, order_at(0.5, 0.0))[0].id
                settle()

                def offline(s: Any, cid: str = cid) -> None:
                    svc.update_courier(s, cid, status=CourierStatus.OFFLINE)

                def cancel(s: Any, oid: str = oid) -> None:
                    svc.advance_order(s, oid, OrderStatus.CANCELLED)

                t1 = time.perf_counter()
                errs = run_threads([offline, cancel])
                out["slow_round_over_500ms"] += (time.perf_counter() - t1) > 0.5
                for e in errs:
                    out[f"error:{type(e).__name__}"] += 1
                with SessionLocal() as s:
                    o = s.get(Order, oid)
                    out[f"order={o.status.value if o else None}"] += 1
            with SessionLocal() as s:
                problems = check_invariants(s, quiescent=True)
            if problems:
                out["rounds_with_violations"] += 1
                violations.extend(problems[:2])
        snap = STATS.snapshot()["counters"]
        results[scenario] = {
            "outcomes": dict(out),
            "violations": violations[:6],
            "seconds": round(time.perf_counter() - t0, 1),
            "counters": {
                k: v - before.get(k, 0)
                for k, v in snap.items()
                if k.startswith(("lost_claims", "retryable", "nonretryable", "create_pass"))
            },
        }
        print(f"{mode} split={args.create_split} {scenario}: {results[scenario]}", flush=True)
    stop_loops()
    return results
