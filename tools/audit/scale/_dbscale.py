"""Experiment 4: the database at volume.

Seeds ``--orders`` historic orders (each with one event) and ``--couriers``
couriers (30% available, 30% busy with an active order, 40% offline), then:

* ``EXPLAIN (ANALYZE, BUFFERS)`` of the list/pagination, replay and metrics
  queries the API issues, at several offsets, against a keyset alternative;
* every statement issued by ``create_order``, a location update and a sweep,
  captured from the engine (as ``tools.audit.bench`` does) and EXPLAINed;
* table and index sizes;
* HOT-update behaviour of courier location updates (``pg_stat_user_tables``),
  compared with a probe copy of the table without the (lat, lon) index.
"""

from __future__ import annotations

import json
import random
import statistics
import time
from typing import Any

from sqlalchemy import event, text

SEED_SQL = [
    """INSERT INTO couriers (id, name, lat, lon, status, current_order_id,
           location_updated_at, created_at, updated_at)
        SELECT 'c' || i, 'courier ' || i, 52.30 + random() * 0.40, 13.10 + random() * 0.66,
               CASE WHEN i % 10 < 3 THEN 'available' WHEN i % 10 < 6 THEN 'busy'
                    ELSE 'offline' END,
               CASE WHEN i % 10 BETWEEN 3 AND 5 THEN 'a' || i END,
               now(), now() - interval '60 days', now()
        FROM generate_series(1, :couriers) AS i""",
    """INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon,
           courier_id, created_at, updated_at)
        SELECT current_order_id, 'assigned', lat, lon, lat + 0.01, lon + 0.01, id,
               now() - random() * interval '20 minutes', now()
        FROM couriers WHERE status = 'busy'""",
    """INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon,
           courier_id, created_at, updated_at)
        SELECT 'h' || i, CASE WHEN i % 20 = 0 THEN 'cancelled' ELSE 'delivered' END,
               52.30 + random() * 0.40, 13.10 + random() * 0.66,
               52.30 + random() * 0.40, 13.10 + random() * 0.66,
               'c' || (1 + (i % :couriers)),
               now() - interval '180 days' * (1 - i::float8 / :orders), now()
        FROM generate_series(1, :orders) AS i""",
    """INSERT INTO order_events (order_id, type, from_status, to_status, courier_id, actor,
           occurred_at)
        SELECT id, 'order_status', 'picked_up', status, courier_id, 'api', created_at
        FROM orders ORDER BY created_at""",
]


def _explain(conn: Any, sql: str, params: Any = None, runs: int = 3) -> dict[str, Any]:
    times = []
    plan: list[str] = []
    for _ in range(runs):
        rows = conn.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + sql, params or {}).all()
        plan = [r[0] for r in rows]
        for line in plan:
            if "Execution Time" in line:
                times.append(float(line.split(":")[1].split()[0]))
    conn.rollback()
    buffers = next((p.strip() for p in plan if "Buffers:" in p), "")
    return {
        "ms_median": statistics.median(times) if times else None,
        "top": plan[0].strip() if plan else "",
        "seq_scan": any("Seq Scan" in p for p in plan),
        "buffers": buffers,
        "plan": plan[:12],
    }


def run_db(args: Any, url: str) -> None:
    from app.database import SessionLocal, get_engine
    from app.dispatch import DispatchService
    from app.schemas import OrderCreate
    from tools.audit._db import reset_schema

    engine = get_engine()
    out: dict[str, Any] = {"orders": args.orders, "couriers": args.couriers}
    if not args.skip_seed:
        from tools.audit.scale._workload import terminate_stale_backends

        terminate_stale_backends()
        reset_schema()
        t0 = time.monotonic()
        with engine.connect() as conn:
            conn = conn.execution_options(isolation_level="AUTOCOMMIT")
            # The app engine sets statement_timeout=10s; seeding millions of rows takes longer.
            conn.execute(text("SET statement_timeout = 0"))
            for stmt in SEED_SQL:
                conn.execute(text(stmt), {"couriers": args.couriers, "orders": args.orders})
        out["seed_seconds"] = time.monotonic() - t0
        print(f"seeded in {out['seed_seconds']:.0f}s", flush=True)
    with engine.connect() as conn:
        conn = conn.execution_options(isolation_level="AUTOCOMMIT")
        conn.execute(text("SET statement_timeout = 0"))
        # Parallel index vacuum needs more than docker's default 64 MB /dev/shm.
        conn.execute(text("SET max_parallel_maintenance_workers = 0"))
        conn.execute(text("VACUUM ANALYZE"))

    queries: dict[str, tuple[str, dict[str, Any]]] = {}
    page = "SELECT * FROM orders ORDER BY created_at DESC, id DESC LIMIT 50"
    queries["list page 1 (rows)"] = (page, {})
    queries["list total: count(*) all orders"] = ("SELECT count(*) FROM orders", {})
    queries["list total: count(*) status=delivered"] = (
        "SELECT count(*) FROM orders WHERE status = 'delivered'",
        {},
    )
    queries["list total: count(*) status=assigned"] = (
        "SELECT count(*) FROM orders WHERE status = 'assigned'",
        {},
    )
    for off in (10_000, 100_000, 1_000_000):
        queries[f"list offset {off:,}"] = (f"{page} OFFSET {off}", {})
    with engine.connect() as conn:
        deep = conn.execute(
            text(
                "SELECT created_at, id FROM orders"
                " ORDER BY created_at DESC, id DESC OFFSET 1000000 LIMIT 1"
            )
        ).first()
        max_id = conn.execute(text("SELECT max(id) FROM order_events")).scalar() or 0
    if deep is not None:
        queries["keyset page after row 1,000,000"] = (
            "SELECT * FROM orders WHERE (created_at, id) < (%(c)s, %(i)s)"
            " ORDER BY created_at DESC, id DESC LIMIT 50",
            {"c": deep[0], "i": deep[1]},
        )
    queries["list by courier (page 1)"] = (
        "SELECT * FROM orders WHERE courier_id = 'c77' ORDER BY created_at DESC, id DESC LIMIT 50",
        {},
    )
    queries["list by courier: count(*)"] = (
        "SELECT count(*) FROM orders WHERE courier_id = 'c77'",
        {},
    )
    queries["list by status=delivered, offset 100,000"] = (
        "SELECT * FROM orders WHERE status = 'delivered'"
        " ORDER BY created_at DESC, id DESC LIMIT 50 OFFSET 100000",
        {},
    )
    queries["ws replay: since max-100 (500)"] = (
        "SELECT * FROM order_events WHERE id > %(s)s ORDER BY id LIMIT 500",
        {"s": max_id - 100},
    )
    queries["ws replay: since max-1,000,000 (500)"] = (
        "SELECT * FROM order_events WHERE id > %(s)s ORDER BY id LIMIT 500",
        {"s": max(0, max_id - 1_000_000)},
    )
    queries["order history (events of one order)"] = (
        "SELECT * FROM order_events WHERE order_id = 'h12345' ORDER BY id",
        {},
    )
    queries["metrics: active orders by status"] = (
        "SELECT status, count(*) FROM orders"
        " WHERE status IN ('pending','queued','assigned','picked_up') GROUP BY status",
        {},
    )
    res: dict[str, Any] = {}
    with engine.connect() as conn:
        for name, (sql, params) in queries.items():
            res[name] = _explain(conn, sql, params)
            r = res[name]
            print(
                f"{name:45s} {r['ms_median']:10.2f} ms  {'SEQ ' if r['seq_scan'] else ''}"
                f"{r['top'][:70]} | {r['buffers']}",
                flush=True,
            )
    out["queries"] = res

    # Statements issued by the service on the hot paths, captured and EXPLAINed.
    captured: list[tuple[str, str, Any]] = []
    state = {"label": None}

    def hook(conn: Any, cursor: Any, statement: str, params: Any, *a: Any) -> None:
        lab = state["label"]
        if lab and statement.lstrip().upper().startswith("SELECT"):
            captured.append((lab, statement, params))

    event.listen(engine, "before_cursor_execute", hook)
    svc = DispatchService()
    rng = random.Random(4)
    timings: dict[str, list[float]] = {}
    with SessionLocal() as s:

        def timed(label: str, fn: Any, runs: int) -> None:
            fn()  # warm-up
            state["label"] = label
            fn()
            state["label"] = None
            ts = []
            for _ in range(runs):
                t = time.perf_counter()
                fn()
                ts.append((time.perf_counter() - t) * 1000)
            timings[label] = ts

        def create() -> None:
            lat, lon = 52.30 + rng.random() * 0.40, 13.10 + rng.random() * 0.66
            svc.create_order(
                s, OrderCreate(pickup_lat=lat, pickup_lon=lon, dropoff_lat=lat, dropoff_lon=lon)
            )

        def move() -> None:
            cid = f"c{1 + rng.randrange(args.couriers // 10) * 10}"  # i%10 == 0: available
            svc.update_courier(
                s, cid, lat=52.30 + rng.random() * 0.40, lon=13.10 + rng.random() * 0.66
            )

        timed("create_order", create, 30)
        timed("location update (available courier)", move, 30)
        timed("sweep", lambda: svc.sweep(s), 5)
    event.remove(engine, "before_cursor_execute", hook)
    out["service_ms"] = {k: statistics.median(v) for k, v in timings.items()}
    print("\nservice operations (median ms):", flush=True)
    for k, v in out["service_ms"].items():
        print(f"  {k:40s} {v:8.2f}")
    seen: set[str] = set()
    hot: list[dict[str, Any]] = []
    with engine.connect() as conn:
        for label, sql, params in captured:
            if sql in seen:
                continue
            seen.add(sql)
            try:
                r = _explain(conn, sql, params, runs=1)
            except Exception as exc:
                conn.rollback()
                hot.append({"op": label, "sql": " ".join(sql.split())[:160], "error": str(exc)})
                continue
            r.update(op=label, sql=" ".join(sql.split())[:160])
            hot.append(r)
            print(
                f"  [{label}] {r['ms_median']:.2f} ms {'SEQ ' if r['seq_scan'] else ''}"
                f"{r['sql'][:90]}"
            )
    out["hot_path_statements"] = hot

    with engine.connect() as conn:
        sizes = conn.execute(
            text(
                "SELECT c.relname, c.relkind, pg_relation_size(c.oid), c.reltuples::bigint"
                " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relkind IN ('r','i')"
                " ORDER BY pg_relation_size(c.oid) DESC"
            )
        ).all()
    out["sizes_mb"] = {r[0]: round(r[2] / 2**20, 1) for r in sizes}
    print("\nrelation sizes (MB):")
    for r in sizes:
        print(f"  {r[0]:40s} {'index' if r[1] == 'i' else 'table':6s} {r[2] / 2**20:9.1f}")

    out["hot_updates"] = hot_update_probe(args.pings, args.couriers)
    print("\nHOT updates:", json.dumps(out["hot_updates"], indent=1))
    if args.json:
        with open(args.json, "w") as f:
            json.dump(out, f, indent=1, default=str)


def hot_update_probe(pings: int, couriers: int) -> dict[str, Any]:
    """Location updates on ``couriers`` vs a probe copy without the (lat, lon) index."""
    from app.database import SessionLocal, get_engine
    from app.dispatch import DispatchService

    engine = get_engine()
    rng = random.Random(5)
    svc = DispatchService()
    with engine.connect() as conn:
        conn = conn.execution_options(isolation_level="AUTOCOMMIT")
        conn.execute(text("SELECT pg_stat_reset_single_table_counters('couriers'::regclass)"))
        conn.execute(text("DROP TABLE IF EXISTS scale_hot_probe"))
        conn.execute(
            text(
                "CREATE TABLE scale_hot_probe WITH (fillfactor = 90) AS SELECT * FROM couriers;"
                " ALTER TABLE scale_hot_probe ADD PRIMARY KEY (id);"
                " CREATE INDEX ON scale_hot_probe (status, created_at, id)"
            )
        )
        before = _idx_sizes(conn)
    ids = [f"c{1 + rng.randrange(couriers // 10) * 10}" for _ in range(pings)]
    t = time.perf_counter()
    with SessionLocal() as s:
        for cid in ids:
            svc.update_courier(
                s, cid, lat=52.30 + rng.random() * 0.40, lon=13.10 + rng.random() * 0.66
            )
    svc_s = time.perf_counter() - t
    with engine.connect() as conn:
        conn = conn.execution_options(isolation_level="AUTOCOMMIT")
        for cid in ids:
            conn.execute(
                text(
                    "UPDATE scale_hot_probe SET lat = :a, lon = :b, location_updated_at = now(),"
                    " updated_at = now() WHERE id = :id"
                ),
                {"a": 52.3 + rng.random() * 0.4, "b": 13.1 + rng.random() * 0.66, "id": cid},
            )
        time.sleep(1.0)  # let the stats collector catch up
        stats = conn.execute(
            text(
                "SELECT relname, n_tup_upd, n_tup_hot_upd, n_dead_tup FROM pg_stat_user_tables"
                " WHERE relname IN ('couriers', 'scale_hot_probe')"
            )
        ).all()
        after = _idx_sizes(conn)
        conn.execute(text("DROP TABLE scale_hot_probe"))
    return {
        "pings": pings,
        "service_updates_per_s_single_thread": pings / svc_s,
        "tables": {r[0]: {"upd": r[1], "hot_upd": r[2], "dead": r[3]} for r in stats},
        "index_growth_kb": {k: (after.get(k, 0) - v) // 1024 for k, v in before.items()},
    }


def _idx_sizes(conn: Any) -> dict[str, int]:
    rows = conn.execute(
        text(
            "SELECT indexrelid::regclass::text, pg_relation_size(indexrelid) FROM pg_index"
            " WHERE indrelid IN ('couriers'::regclass, 'scale_hot_probe'::regclass)"
        )
    ).all()
    return {r[0]: int(r[1]) for r in rows}
