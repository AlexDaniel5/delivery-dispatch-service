"""Database benchmarks at realistic scale (PostgreSQL).

Seeds a large dataset, times the service's operations, and EXPLAINs every SQL
statement they issue (captured from the engine, so the list can't drift from
the code).

    export AUDIT_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_scratch
    python -m tools.audit.bench                         # 100k couriers, 300k orders
    python -m tools.audit.bench --couriers 300000 --orders 1000000 --explain
    python -m tools.audit.bench --strict                # exit 1 if a budget is exceeded

Dataset: couriers spread over a ~45x45 km city (30% available, 20% busy with
an active order, 50% offline); historic delivered orders with events over 30
days. Budgets (on the median) are deliberately loose -- they catch order-of-magnitude
regressions (a lost index, a full scan), not noise.
"""

from __future__ import annotations

import argparse
import random
import statistics
import sys
import time
from collections.abc import Callable
from typing import Any

from tools.audit._db import bootstrap_app_environment, reset_schema

bootstrap_app_environment()

from sqlalchemy import event, text  # noqa: E402

from app.database import SessionLocal, get_engine  # noqa: E402
from app.dispatch import DispatchService  # noqa: E402
from app.invariants import check_invariants  # noqa: E402
from app.schemas import OrderCreate  # noqa: E402
from app.state_machine import OrderStatus  # noqa: E402

# Operation -> budget for the *median* in milliseconds (the median is stable
# across runs; p95 of a few dozen samples is mostly scheduler noise). Set at
# ~2x the 100k-courier measurement, below the pre-optimisation numbers they
# guard: before the local dispatch passes, "delivered" took 40 ms and a
# location update 38 ms at this scale (whole-queue re-plan on every event).
BUDGETS = {
    "create_order (assigned)": 25,
    "create_order (no courier in range, queued)": 25,
    "advance_order picked_up": 15,
    "advance_order delivered (+ queue drain)": 25,
    "update_courier location": 20,
    "sweep (consistent state)": 300,
    "metrics: orders_by_status": 25,
    "list orders page 1": 25,
    "list orders by courier": 10,
    "replay events since recent id": 25,
}


def seed(n_couriers: int, n_orders: int) -> None:
    reset_schema()
    busy = n_couriers // 5
    sql = [
        # Couriers: c<i>; i%10 in 0..2 available, 3..4 busy, else offline.
        f"""INSERT INTO couriers (id, name, lat, lon, status, current_order_id,
               location_updated_at, created_at, updated_at)
            SELECT 'c' || i, 'courier ' || i, 52.30 + random() * 0.40, 13.10 + random() * 0.66,
                   CASE WHEN i % 10 < 3 THEN 'available' WHEN i % 10 < 5 THEN 'busy' ELSE 'offline' END,
                   CASE WHEN i % 10 IN (3, 4) THEN 'a' || i END,
                   now(), now() - interval '60 days', now()
            FROM generate_series(1, {n_couriers}) AS i""",
        # One active order per busy courier.
        """INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon,
               courier_id, created_at, updated_at)
            SELECT current_order_id, CASE WHEN random() < 0.5 THEN 'assigned' ELSE 'picked_up' END,
                   lat, lon, lat + 0.01, lon + 0.01, id, now() - random() * interval '20 minutes', now()
            FROM couriers WHERE status = 'busy'""",
        # History.
        f"""INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon,
               courier_id, created_at, updated_at)
            SELECT 'h' || i, CASE WHEN i % 20 = 0 THEN 'cancelled' ELSE 'delivered' END,
                   52.30 + random() * 0.40, 13.10 + random() * 0.66,
                   52.30 + random() * 0.40, 13.10 + random() * 0.66,
                   'c' || (1 + (i % {n_couriers})),
                   now() - random() * interval '30 days', now()
            FROM generate_series(1, {max(0, n_orders - busy)}) AS i""",
        """INSERT INTO order_events (order_id, type, from_status, to_status, courier_id, actor,
               occurred_at)
            SELECT id, 'order_status', 'picked_up', status, courier_id, 'api', created_at
            FROM orders ORDER BY created_at""",
        "ANALYZE",
    ]
    engine = get_engine()
    with engine.connect() as conn:
        conn = conn.execution_options(isolation_level="AUTOCOMMIT")
        for stmt in sql:
            conn.execute(text(stmt))


class Capture:
    """Records SQL statements issued while active."""

    def __init__(self) -> None:
        self.active = False
        self.statements: list[tuple[str, Any]] = []
        event.listen(get_engine(), "before_cursor_execute", self._hook)

    def _hook(self, conn: Any, cursor: Any, statement: str, params: Any, *a: Any) -> None:
        if self.active and statement.lstrip().upper().startswith(("SELECT", "UPDATE", "INSERT")):
            self.statements.append((statement, params))


def timed(fn: Callable[[], Any], runs: int) -> list[float]:
    out = []
    for _ in range(runs):
        start = time.perf_counter()
        fn()
        out.append((time.perf_counter() - start) * 1000)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Database benchmarks")
    ap.add_argument("--couriers", type=int, default=100_000)
    ap.add_argument("--orders", type=int, default=300_000)
    ap.add_argument("--runs", type=int, default=30)
    ap.add_argument("--explain", action="store_true", help="EXPLAIN ANALYZE captured SQL")
    ap.add_argument("--strict", action="store_true", help="exit 1 when a budget is exceeded")
    args = ap.parse_args(argv)

    t0 = time.monotonic()
    seed(args.couriers, args.orders)
    print(f"seeded {args.couriers} couriers / {args.orders} orders in {time.monotonic() - t0:.1f}s")

    rng = random.Random(1)
    svc = DispatchService()
    cap = Capture()
    results: dict[str, list[float]] = {}
    plans: dict[str, list[tuple[str, Any]]] = {}

    def point() -> tuple[float, float]:
        return 52.30 + rng.random() * 0.40, 13.10 + rng.random() * 0.66

    with SessionLocal() as s:
        created: list[str] = []

        def create_near() -> None:
            lat, lon = point()
            order, _ = svc.create_order(
                s, OrderCreate(pickup_lat=lat, pickup_lon=lon, dropoff_lat=lat, dropoff_lon=lon)
            )
            created.append(order.id)

        def create_far() -> None:
            # Far outside the city: no courier in range, order is queued.
            svc.create_order(
                s,
                OrderCreate(
                    pickup_lat=-40.0, pickup_lon=-70.0, dropoff_lat=-40.0, dropoff_lon=-70.0
                ),
            )

        def advance(target: OrderStatus) -> Callable[[], None]:
            def go() -> None:
                svc.advance_order(
                    s, created.pop(0) if target == OrderStatus.PICKED_UP else picked.pop(0), target
                )

            return go

        picked: list[str] = []

        def pick() -> None:
            oid = created.pop(0)
            svc.advance_order(s, oid, OrderStatus.PICKED_UP)
            picked.append(oid)

        def deliver() -> None:
            svc.advance_order(s, picked.pop(0), OrderStatus.DELIVERED)

        def move() -> None:
            lat, lon = point()
            cid = f"c{1 + rng.randrange(args.couriers // 10) * 10}"  # i%10 == 0: available
            svc.update_courier(s, cid, lat=lat, lon=lon)

        def metrics() -> None:
            from app.main import _count_active_orders

            _count_active_orders()

        def list_page() -> None:
            s.execute(text("SELECT * FROM orders ORDER BY created_at DESC, id DESC LIMIT 50")).all()
            s.execute(text("SELECT count(*) FROM orders")).scalar()

        def list_by_courier() -> None:
            s.execute(
                text(
                    "SELECT * FROM orders WHERE courier_id = :c "
                    "ORDER BY created_at DESC, id DESC LIMIT 50"
                ),
                {"c": f"c{rng.randrange(1, args.couriers)}"},
            ).all()

        max_id = s.execute(text("SELECT max(id) FROM order_events")).scalar() or 0

        def replay() -> None:
            from app.main import _events_after

            _events_after(max_id - 100, 500)

        ops: list[tuple[str, Callable[[], None]]] = [
            ("create_order (assigned)", create_near),
            ("create_order (no courier in range, queued)", create_far),
            ("advance_order picked_up", pick),
            ("advance_order delivered (+ queue drain)", deliver),
            ("update_courier location", move),
            ("sweep (consistent state)", lambda: svc.sweep(s)),
            ("metrics: orders_by_status", metrics),
            ("list orders page 1", list_page),
            ("list orders by courier", list_by_courier),
            ("replay events since recent id", replay),
        ]
        for name, fn in ops:
            fn()  # warm-up (caches, plans)
            cap.statements, cap.active = [], True
            fn()
            cap.active = False
            plans[name] = list(cap.statements)
            runs = args.runs if "sweep" not in name else max(3, args.runs // 10)
            results[name] = timed(fn, runs)
        problems = check_invariants(s) if args.couriers <= 20_000 else []

    over = 0
    print(
        "\n| operation | median ms | p95 ms | budget (median) ms | statements |\n|---|---|---|---|---|"
    )
    for name, ms in results.items():
        ms.sort()
        p95 = ms[min(len(ms) - 1, int(0.95 * len(ms)))]
        budget = BUDGETS[name]
        med = statistics.median(ms)
        flag = "" if med <= budget else "  OVER BUDGET"
        over += med > budget
        print(f"| {name} | {med:.2f} | {p95:.2f} | {budget} | {len(plans[name])} |{flag}")
    if problems:
        print("invariant violations:", problems[:5])

    if args.explain:
        engine = get_engine()
        seen: set[str] = set()
        with engine.connect() as conn:
            for name, stmts in plans.items():
                for sql, params in stmts:
                    if sql in seen or not sql.lstrip().upper().startswith("SELECT"):
                        continue
                    seen.add(sql)
                    try:
                        rows = conn.exec_driver_sql(
                            "EXPLAIN (ANALYZE, BUFFERS) " + sql, params
                        ).all()
                    except Exception as exc:
                        conn.rollback()
                        print(f"\n-- {name}: EXPLAIN failed: {type(exc).__name__}")
                        continue
                    conn.rollback()
                    plan = [r[0] for r in rows]
                    seq = any("Seq Scan" in p for p in plan)
                    print(
                        f"\n-- {name}{'  [SEQ SCAN]' if seq else ''}\n   "
                        + " ".join(sql.split())[:200]
                    )
                    for line in plan[:6] + [p for p in plan if "Execution Time" in p]:
                        print("   " + line)
    return 1 if (args.strict and (over or problems)) else 0


if __name__ == "__main__":
    sys.exit(main())
