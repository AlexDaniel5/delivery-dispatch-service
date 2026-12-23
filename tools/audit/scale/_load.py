"""Experiments 1-3: dispatch-lock ceiling, zone partitioning, location path."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from tools.audit._server import REPO, Server, free_port
from tools.audit.scale._instrument import (
    STATS,
    LockConfig,
    diff_snapshots,
    install,
    merge_snapshots,
    read_stats_dir,
)
from tools.audit.scale._stats import (
    Hist,
    db_backend_cpu_seconds,
    db_cpu_delta,
    fmt,
    tree_cpu_seconds,
)
from tools.audit.scale._workload import (
    HttpExecutor,
    InProcExecutor,
    PgSampler,
    Runner,
    StepResult,
    WorkloadConfig,
    poll_statuses_db,
    seed_world,
)

CONTAINER = os.environ.get("SCALE_PG_CONTAINER", "dds-dev-pg")


def start_instrumented_server(
    env: dict[str, str], workers: int, stats_dir: str, lock: LockConfig
) -> Server:
    port = free_port()
    fd, log = tempfile.mkstemp(prefix="dds-scale-uvicorn-", suffix=".log")
    os.close(fd)
    env = dict(env)
    env.update(
        SCALE_STATS_DIR=stats_dir,
        SCALE_LOCK_MODE=lock.mode,
        SCALE_ZONE_KM=str(lock.zone_km),
        SCALE_KICK=lock.kick,
        SCALE_RELEASE="1" if lock.release else "0",
        SCALE_CREATE_SPLIT="1" if lock.create_split else "0",
        SCALE_PRE_PING="1" if lock.pre_ping else "0",
        SCALE_EVENT_LOCK=lock.event_lock,
        SCALE_WORKERS=str(workers),
    )
    cmd = [sys.executable, "-m", "uvicorn", "tools.audit.scale._app:app", "--host", "127.0.0.1"]
    cmd += ["--port", str(port), "--workers", str(workers), "--no-access-log"]
    cmd += ["--log-level", "warning", "--backlog", "4096"]
    with open(log, "wb") as out:
        proc = subprocess.Popen(cmd, cwd=REPO, env=env, stdout=out, stderr=subprocess.STDOUT)
    server = Server(proc, port, Path(log))
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited early:\n{server.log_tail()}")
        with contextlib.suppress(httpx.HTTPError):
            ready = httpx.get(server.url + "/ready", timeout=2).status_code == 200
            # Also wait until every worker has written its stats file.
            stats = [f for f in os.listdir(stats_dir) if f.endswith(".json")]
            if ready and len(stats) >= workers:
                return server
        time.sleep(0.3)
    server.terminate()
    raise RuntimeError(f"server not ready:\n{server.log_tail()}")


def _sweep_thread(interval: float, stop: threading.Event) -> threading.Thread:
    """In-process stand-in for one worker's background sweep loop."""

    def loop() -> None:
        from app.database import SessionLocal
        from app.dispatch import DispatchService

        svc = DispatchService()
        while not stop.wait(interval):
            with SessionLocal() as s:
                try:
                    svc.sweep(s)
                except Exception as exc:  # keep sweeping, like the app does
                    STATS.inc(f"sweep_error:{type(exc).__name__}")

    t = threading.Thread(target=loop, name="scale-sweep", daemon=True)
    t.start()
    return t


def run_load(args: Any, url: str) -> dict[str, Any]:
    from tools.audit.scale._strategies import STRAT, regions_for_workload, regions_to_env

    lock = LockConfig(
        mode=args.lock,
        zone_km=args.zone_km,
        kick=args.kick,
        release=args.release_conn,
        create_split=args.create_split,
        pre_ping=not args.no_pre_ping,
        event_lock=args.event_lock,
    )
    STRAT.regions = regions_for_workload(args.cities, args.city_km)
    STRAT.loop_ms = args.loop_ms
    STRAT.workers = args.workers if args.mode == "http" else 1
    cfg = WorkloadConfig(
        couriers=args.couriers,
        cities=args.cities,
        city_km=args.city_km,
        orders_per_s=args.orders_per_s,
        ping_interval_s=args.ping_interval,
        utilization=args.utilization,
        steps=[float(x) for x in args.steps.split(",")],
        step_s=args.step_s,
        seed=args.seed,
        history_orders=args.history,
    )
    t0 = time.monotonic()
    world = seed_world(cfg)
    print(
        f"seeded {cfg.couriers} couriers ({len(world.active)} busy), "
        f"{cfg.history_orders} historic orders in {time.monotonic() - t0:.1f}s",
        flush=True,
    )
    database = urlparse(url).path.lstrip("/")
    sampler = PgSampler(url, database)
    server: Server | None = None
    stats_dir = tempfile.mkdtemp(prefix="dds-scale-stats-")
    stop_sweep = threading.Event()
    executor: Any = None
    try:
        if args.mode == "http":
            from tools.audit._db import child_env

            pool = args.pool_size + args.max_overflow
            env = child_env(
                url,
                DISPATCH_SWEEP_INTERVAL_SECONDS=str(args.sweep_interval),
                DISPATCH_DB_POOL_SIZE=str(args.pool_size),
                DISPATCH_DB_MAX_OVERFLOW=str(args.max_overflow),
                DISPATCH_THREADPOOL_SIZE=str(args.threadpool or pool),
                DISPATCH_EVENT_TRANSPORT=args.events,
                SCALE_REGIONS=regions_to_env(STRAT.regions),
                SCALE_LOOP_MS=str(args.loop_ms),
            )
            server = start_instrumented_server(env, args.workers, stats_dir, lock)
            executor = HttpExecutor(server.port, args.client_conns)
            app_pid: int | None = server.proc.pid
        else:
            install(lock)
            if args.lock == "loop":
                from tools.audit.scale._strategies import start_loops

                start_loops(url)
            executor = InProcExecutor(args.threads)
            app_pid = None
            if args.sweep_interval > 0:
                _sweep_thread(args.sweep_interval, stop_sweep)

        def lock_snapshot() -> Any:
            if args.mode == "http":
                return read_stats_dir(stats_dir)
            return merge_snapshots([STATS.snapshot()])

        async def on_step(i: int, phase: str) -> dict[str, Any]:
            db = await asyncio.to_thread(db_backend_cpu_seconds, CONTAINER, database)
            return {
                "t": time.monotonic(),
                "lock": lock_snapshot(),
                "db_cpu": db,
                "app_cpu": tree_cpu_seconds(app_pid) if app_pid else None,
                "self_cpu": sum(os.times()[:2]),
            }

        sampler.start()
        wall_start = time.time()
        runner = Runner(cfg, world, executor.call, poll_statuses_db, on_step)
        steps = asyncio.run(runner.run())
        sampler.stop()
        post = _post_run_checks(args)
        post["assignment_latency"] = _assignment_latency(wall_start, cfg)
        post["leaders"] = {
            k: v for k, v in lock_snapshot()[1].items() if k.startswith("loop:leader")
        }
        # Let the service settle (two loop periods / one sweep), then the full
        # invariant set, including the quiescent "no idle courier in range of
        # a waiting order" check, while the service is still running.
        time.sleep(max(1.0, 2 * args.loop_ms / 1000))
        post["invariants"] = _invariants()
    finally:
        stop_sweep.set()
        if server is not None:
            server.terminate()
            with contextlib.suppress(OSError):
                server.log_path.unlink()
        if args.mode != "http" and executor is not None:
            executor.close()
        if not os.environ.get("SCALE_KEEP_STATS"):
            shutil.rmtree(stats_dir, ignore_errors=True)

    report = _report(args, cfg, steps, sampler, post, executor)
    return report


def _post_run_checks(args: Any) -> dict[str, Any]:
    from sqlalchemy import text

    from app.database import get_engine

    with get_engine().connect() as conn:
        sweep_assigned = conn.execute(
            text(
                "SELECT count(*) FROM order_events WHERE actor = 'sweep' AND to_status = 'assigned'"
            )
        ).scalar()
        waiting = conn.execute(
            text(
                "SELECT status, count(*) FROM orders"
                " WHERE status IN ('pending', 'queued') GROUP BY 1"
            )
        ).all()
        double = conn.execute(
            text(
                "SELECT count(*) FROM (SELECT courier_id FROM orders WHERE status IN"
                " ('assigned','picked_up') GROUP BY courier_id HAVING count(*) > 1) x"
            )
        ).scalar()
        mismatched = conn.execute(
            text(
                "SELECT count(*) FROM couriers c WHERE c.status = 'busy' AND NOT EXISTS"
                " (SELECT 1 FROM orders o WHERE o.id = c.current_order_id AND o.courier_id = c.id"
                " AND o.status IN ('assigned','picked_up'))"
            )
        ).scalar()
        tbl = conn.execute(
            text(
                "SELECT relname, n_tup_upd, n_tup_hot_upd, n_dead_tup, n_live_tup"
                " FROM pg_stat_user_tables WHERE relname IN ('couriers','orders','order_events')"
            )
        ).all()
    return {
        "sweep_assignments": int(sweep_assigned or 0),
        "waiting_at_end": {r[0]: int(r[1]) for r in waiting},
        "couriers_with_two_active_orders": int(double or 0),
        "busy_couriers_without_order": int(mismatched or 0),
        "tables": {r[0]: list(r[1:]) for r in tbl},
    }


def _invariants() -> dict[str, Any]:
    from app.database import SessionLocal
    from app.invariants import check_invariants

    # One snapshot for all of check_invariants' reads: under READ COMMITTED each
    # statement has its own snapshot, so a command committing between the
    # orders read and the events read shows up as a false state/log mismatch.
    def check(quiescent: bool) -> list[str]:
        with SessionLocal() as s:
            s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            return check_invariants(s, quiescent=quiescent)

    problems = check(False)
    extra = [p for p in check(True) if p not in problems]
    idle = [p for p in extra if " is idle " in p]
    return {
        "violations": len(problems),
        "examples": problems[:5],
        "quiescent_only": len(extra),
        # "order waits while courier is idle within the radius" -- only
        # meaningful when the run ended without a backlog of in-flight work.
        "quiescent_idle_courier": len(idle),
        "quiescent_examples": extra[:5],
    }


def _assignment_latency(wall_start: float, cfg: WorkloadConfig) -> dict[str, Any]:
    """Order created -> first assigned event, per step, from the event log.

    Uses ``orders.created_at`` and the ``occurred_at`` of the first
    ``to_status = 'assigned'`` event (both from the app clock).
    """
    from sqlalchemy import text

    from app.database import get_engine

    with get_engine().connect() as conn:
        rows = conn.execute(
            text(
                "SELECT extract(epoch FROM o.created_at),"
                " extract(epoch FROM min(e.occurred_at) - o.created_at) * 1000,"
                " bool_or(e.actor = 'sweep')"
                " FROM orders o LEFT JOIN order_events e ON e.order_id = o.id"
                " AND e.to_status = 'assigned'"
                " WHERE o.id NOT LIKE 'h%' AND o.id NOT LIKE 'a%'"
                " AND o.created_at >= to_timestamp(:t0) GROUP BY o.id, o.created_at"
            ),
            {"t0": wall_start - 1},
        ).all()
    per: list[dict[str, Any]] = []
    for i, m in enumerate(cfg.steps):
        lo, hi = wall_start + i * cfg.step_s, wall_start + (i + 1) * cfg.step_s
        sel = [r for r in rows if lo <= float(r[0]) < hi]
        h = Hist()
        never = 0
        sweep = 0
        immediate = 0
        for r in sel:
            if r[1] is None:
                never += 1
                continue
            ms = max(float(r[1]), 0.0)
            h.add(ms)
            sweep += bool(r[2])
            immediate += ms < 1.0
        per.append(
            {
                "m": m,
                "orders": len(sel),
                "never_assigned": never,
                "by_sweep": sweep,
                "p50": h.pct(50),
                "p90": h.pct(90),
                "p99": h.pct(99),
                "max": h.max,
            }
        )
    return {"per_step": per}


def _rate(c: Counter[str], k: str, s: float) -> float:
    return c.get(k, 0) / s if s else 0.0


def _report(
    args: Any,
    cfg: WorkloadConfig,
    steps: list[StepResult],
    sampler: PgSampler,
    post: dict[str, Any],
    executor: Any,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    lines: list[str] = []
    title = (
        f"mode={args.mode} workers={getattr(args, 'workers', 1)} threads={args.threads} "
        f"couriers={cfg.couriers} cities={cfg.cities} lock={args.lock} kick={args.kick} "
        f"events={args.events} release_conn={args.release_conn} "
        f"create_split={args.create_split} pre_ping={not args.no_pre_ping} "
        f"event_lock={args.event_lock} "
        f"loop_ms={args.loop_ms if args.lock == 'loop' else '-'} "
        f"base orders/s={cfg.orders_per_s} ping every {cfg.ping_interval_s}s"
    )
    lines.append(f"### {title}\n")
    lines.append(
        "| m | offered ev/s (orders, pings) | done ev/s | create p50/p95/p99 ms | "
        "ping p50/p95/p99 ms | deliver p50/p99 ms | errors | lock busy | "
        "lock wait p99 ms (create/loc-kick) | PG advisory waiters | conns max | "
        "CPU cores app/gen/db |"
    )
    lines.append("|" + "---|" * 12)
    for st in steps:
        s = st.seconds
        start, end = st.marks.get("start", {}), st.marks.get("end", {})
        lock_d = diff_snapshots(end["lock"], start["lock"]) if start and end else ({}, {})
        hists, counters = lock_d
        hold_total = sum(h.total for k, h in hists.items() if k.startswith("hold:")) / 1000
        holds = {
            k[5:]: {
                "n": h.n,
                "mean_ms": h.mean,
                "p50": h.pct(50),
                "p99": h.pct(99),
                "share": (h.total / 1000) / hold_total if hold_total else 0.0,
            }
            for k, h in hists.items()
            if k.startswith("hold:") and h.n
        }
        waits = {
            k[5:]: {"n": h.n, "mean_ms": h.mean, "p50": h.pct(50), "p99": h.pct(99)}
            for k, h in hists.items()
            if k.startswith("wait:") and h.n
        }
        txns = {
            k[4:]: {"n": h.n, "mean_ms": h.mean, "p50": h.pct(50), "p99": h.pct(99)}
            for k, h in hists.items()
            if k.startswith("txn:") and h.n
        }
        commits = {
            k[7:]: {"n": h.n, "mean_ms": h.mean, "p50": h.pct(50), "p99": h.pct(99)}
            for k, h in hists.items()
            if k.startswith("commit:") and h.n
        }
        calls = {
            k[5:]: {"n": h.n, "mean_ms": h.mean, "p50": h.pct(50), "p99": h.pct(99)}
            for k, h in hists.items()
            if k.startswith("call:") and h.n
        }
        pg = sampler.window(start.get("t", 0), end.get("t", 0)) if start and end else {}
        wall = (end.get("t", 0) - start.get("t", 0)) or s
        app_cpu = (
            (end["app_cpu"] - start["app_cpu"]) / wall if start.get("app_cpu") is not None else None
        )
        self_cpu = (end["self_cpu"] - start["self_cpu"]) / wall if start else None
        db_cpu = db_cpu_delta(start["db_cpu"], end["db_cpu"]) / wall if start else None
        offered = sum(st.offered.values()) / s
        done = sum(st.completed.values()) / s
        errors = {k: v for k, v in st.codes.items() if not k.endswith(":ok")}
        err_n = sum(errors.values())
        row = {
            "multiplier": st.multiplier,
            "seconds": s,
            "offered_per_s": {k: v / s for k, v in st.offered.items()},
            "completed_per_s": {k: v / s for k, v in st.completed.items()},
            "latency_ms": {
                k: {"p50": h.pct(50), "p95": h.pct(95), "p99": h.pct(99), "max": h.max, "n": h.n}
                for k, h in st.lat.items()
            },
            "service_ms": {
                k: {"p50": h.pct(50), "p95": h.pct(95), "p99": h.pct(99)} for k, h in st.svc.items()
            },
            "codes": dict(st.codes),
            "queued_wait_ms": {
                "n": st.queued_wait.n,
                "p50": st.queued_wait.pct(50),
                "max": st.queued_wait.max,
            },  # fmt: skip
            "backlog_max": st.backlog_max,
            "lock_busy_fraction": hold_total / wall,
            "lock_hold": holds,
            "lock_wait": waits,
            "txn": txns,
            "calls": calls,
            "commit": commits,
            "counters": counters,
            "calls_raw": {k: h for k, h in hists.items() if k.startswith("loop:") and h.n},
            "pg": pg,
            "cpu_cores": {"app": app_cpu, "generator_or_inproc": self_cpu, "db": db_cpu},
        }
        rows.append(row)

        def lat(k: str, ps: tuple[int, ...] = (50, 95, 99), st: StepResult = st) -> str:
            h = st.lat.get(k)
            return "/".join(fmt(h.pct(p)) for p in ps) if h else "-"

        def w99(k: str, waits: dict[str, Any] = waits) -> str:
            return fmt(waits[k]["p99"]) if k in waits else "-"

        cpu = "/".join("-" if v is None else f"{v:.2f}" for v in (app_cpu, self_cpu, db_cpu))
        lines.append(
            f"| {st.multiplier:g} | {offered:.0f} ({_rate(st.offered, 'create', s):.1f}, "
            f"{_rate(st.offered, 'ping', s):.0f}) | {done:.0f} | {lat('create')} | {lat('ping')} | "
            f"{lat('deliver', (50, 99))} | {err_n} | {hold_total / wall:.0%} | "
            f"{w99('create_order')}/{w99('location/kick')} | "
            f"{pg.get('wait=Lock:advisory', 0):.1f} | {pg.get('connections_max', 0):.0f} | {cpu} |"
        )
    # Hold-time breakdown for the last step that completed without saturation.
    lines.append("")
    for row in rows:
        lines.append(f"m={row['multiplier']:g}: lock hold by operation (share, mean, p99 ms, n):")
        for k, v in sorted(row["lock_hold"].items(), key=lambda kv: -kv[1]["share"]):
            lines.append(
                f"  {k:28s} {v['share']:6.1%}  mean {fmt(v['mean_ms'])}  p99 {fmt(v['p99'])}"
                f"  n={v['n']}"
            )
        lines.append(
            "  commit (incl. event write) mean/p99 ms: "
            + ", ".join(
                f"{k} {fmt(v['mean_ms'])}/{fmt(v['p99'])}" for k, v in sorted(row["commit"].items())
            )
        )
        c = row["counters"]
        kick_l = c.get("passes:location/kick", 0)
        cells = c.get("zone:cells_locked", 0) / c["zone:passes"] if c.get("zone:passes") else 0
        lines.append(
            f"  location kicks: {kick_l} passes, {c.get('passes_assigning:location/kick', 0)} "
            f"assigned something; skipped {c.get('kick:location:skipped', 0)}; "
            f"lost claims {c.get('lost_claims', 0)}; zone cells/pass "
            f"{cells:.2f}"
        )
        extra = {
            k: v
            for k, v in c.items()
            if v and k.startswith(("loop:", "retryable", "nonretryable", "create_pass", "sweep_"))
        }
        if extra:
            lines.append(f"  counters: {extra}")
        for k in ("loop:tick_ms", "loop:batch_size"):
            if k in row["calls_raw"]:
                h = row["calls_raw"][k]
                lines.append(
                    f"  {k}: n={h.n} mean {fmt(h.mean)} p50 {fmt(h.pct(50))} p99 {fmt(h.pct(99))}"
                )
        if row["codes"]:
            bad = {k: v for k, v in row["codes"].items() if not k.endswith(":ok")}
            if bad:
                lines.append(f"  non-ok: {bad}")
        lines.append(f"  pg: { {k: round(v, 2) for k, v in row['pg'].items()} }")
    lines.append("")
    lines.append(
        "order created -> assigned (event log, ms): m | orders | p50/p90/p99/max | never | by sweep"
    )
    for a in post.get("assignment_latency", {}).get("per_step", []):
        lines.append(
            f"  {a['m']:g} | {a['orders']} | {fmt(a['p50'])}/{fmt(a['p90'])}/{fmt(a['p99'])}/"
            f"{fmt(a['max'])} | {a['never_assigned']} | {a['by_sweep']}"
        )
    shown = {k: v for k, v in post.items() if k != "assignment_latency"}
    lines.append(f"\npost-run: {shown}")
    if getattr(executor, "cpu", None):
        lines.append(
            "in-process CPU per call (thread CPU, ms p50/mean): "
            + ", ".join(f"{k} {fmt(h.pct(50))}/{fmt(h.mean)}" for k, h in executor.cpu.items())
        )
    text = "\n".join(lines)
    print(text, flush=True)
    return {"title": title, "args": vars(args), "steps": rows, "post": post, "text": text}


def dump(report: dict[str, Any], path: str | None) -> None:
    if not path:
        return

    def default(o: Any) -> Any:
        if isinstance(o, Hist):
            return o.to_json()
        return str(o)

    with open(path, "w") as f:
        json.dump(report, f, indent=1, default=default)
