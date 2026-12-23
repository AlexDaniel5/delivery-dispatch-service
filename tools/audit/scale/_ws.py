"""Experiment 5: WebSocket fan-out from one uvicorn worker.

One worker (``postgres`` event transport, as in production) serves C clients
on ``/ws/orders``. A producer in this process inserts ``order_events`` rows and
``pg_notify``s them at R events/s, as the service does on commit; the worker's
LISTEN connection receives each event once and fans it out to every client.

Clients run in ``--client-procs`` separate processes so the measuring side is
not the bottleneck; their CPU is reported so a client-bound result is visible.
Latency = client receive time - the event's ``occurred_at`` (same host clock).
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing as mp
import os
import time
from datetime import UTC, datetime
from typing import Any

from tools.audit.scale._stats import Hist, fmt, tree_cpu_seconds


def _client_proc(url: str, n: int, ready: Any, start: Any, stop: Any, results: Any) -> None:
    import websockets

    hist = Hist()
    received = 0
    closes: dict[str, int] = {}

    async def one(i: int) -> None:
        nonlocal received
        try:
            async with websockets.connect(url, max_queue=None, open_timeout=60) as ws:
                ready.put(1)
                while True:
                    msg = await ws.recv()
                    now = time.time()
                    ev = json.loads(msg)
                    sent = datetime.fromisoformat(ev["occurred_at"]).timestamp()
                    hist.add((now - sent) * 1000)
                    received += 1
        except websockets.ConnectionClosed as exc:
            code = str(exc.rcvd.code if exc.rcvd else "none")
            closes[code] = closes.get(code, 0) + 1
        except Exception as exc:
            closes[type(exc).__name__] = closes.get(type(exc).__name__, 0) + 1
            ready.put(1)

    async def main() -> None:
        tasks = []
        for i in range(n):
            tasks.append(asyncio.create_task(one(i)))
            if i % 50 == 49:
                await asyncio.sleep(0.05)
        while not stop.is_set():
            await asyncio.sleep(0.1)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    c0 = sum(os.times()[:2])
    asyncio.run(main())
    results.put(
        {
            "hist": hist.to_json(),
            "received": received,
            "closes": closes,
            "cpu_s": sum(os.times()[:2]) - c0,
        }
    )


def _producer(url: str, rate: float, seconds: float) -> int:
    import psycopg

    from app.events import NOTIFY_CHANNEL

    sent = 0
    with psycopg.connect(url.replace("postgresql+psycopg://", "postgresql://")) as conn:
        t0 = time.perf_counter()
        while True:
            el = time.perf_counter() - t0
            if el >= seconds:
                break
            due = int(el * rate) - sent
            if due > 0:
                with conn.transaction():
                    for _ in range(due):
                        now = datetime.now(UTC)
                        row = conn.execute(
                            "INSERT INTO order_events (order_id, type, from_status, to_status,"
                            " actor, occurred_at) VALUES ('ws-o', 'order_status', 'queued',"
                            " 'assigned', 'dispatcher', %s) RETURNING id",
                            (now,),
                        ).fetchone()
                        assert row is not None
                        ev = {
                            "id": row[0],
                            "type": "order_status",
                            "order_id": "ws-o",
                            "status": "assigned",
                            "previous_status": "queued",
                            "courier_id": "c1",
                            "eta_minutes": 4.2,
                            "actor": "dispatcher",
                            "reason": None,
                            "occurred_at": now.isoformat(),
                        }
                        conn.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, json.dumps(ev)))
                sent += due
            time.sleep(0.005)
    return sent


def run_ws(args: Any, url: str) -> None:
    from sqlalchemy import text

    from app.database import get_engine
    from tools.audit._db import child_env, reset_schema
    from tools.audit._server import running_server
    from tools.audit.scale._workload import terminate_stale_backends

    terminate_stale_backends()
    reset_schema()
    with get_engine().begin() as conn:
        conn.execute(
            text(
                "INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon,"
                " created_at, updated_at) VALUES ('ws-o', 'queued', 0, 0, 0, 0, now(), now())"
            )
        )
    env = child_env(
        url, DISPATCH_EVENT_TRANSPORT="postgres", DISPATCH_WS_MAX_BUFFERED_EVENTS="1000"
    )
    rows: list[dict[str, Any]] = []
    ctx = mp.get_context("spawn")
    print(
        "| clients | events/s | msgs/s expected | delivered | p50 ms | p95 ms | p99 ms | max ms |"
        " server CPU | client CPU (procs) | closes |\n|" + "---|" * 11,
        flush=True,
    )
    for clients in [int(x) for x in args.clients.split(",")]:
        for rate in [float(x) for x in args.rates.split(",")]:
            with running_server(env, workers=1) as server:
                procs = min(args.client_procs, clients)
                ready, results = ctx.Queue(), ctx.Queue()
                start, stop = ctx.Event(), ctx.Event()
                ws_url = server.ws_url + "/ws/orders"
                per = [clients // procs + (1 if i < clients % procs else 0) for i in range(procs)]
                ps = [
                    ctx.Process(target=_client_proc, args=(ws_url, n, ready, start, stop, results))
                    for n in per
                ]
                for p in ps:
                    p.start()
                for _ in range(clients):
                    ready.get(timeout=120)
                time.sleep(1.0)
                cpu0, t0 = tree_cpu_seconds(server.proc.pid), time.monotonic()
                sent_box = [_producer(url, rate, args.seconds)]
                time.sleep(3.0)  # drain
                cpu1, t1 = tree_cpu_seconds(server.proc.pid), time.monotonic()
                stop.set()
                outs = [results.get(timeout=120) for _ in ps]
                for p in ps:
                    p.join(timeout=30)
                    if p.is_alive():
                        p.kill()
            hist = Hist()
            closes: dict[str, int] = {}
            received = 0
            client_cpu = 0.0
            for o in outs:
                hist.merge(Hist.from_json(o["hist"]))
                received += o["received"]
                client_cpu += o["cpu_s"]
                for k, v in o["closes"].items():
                    closes[k] = closes.get(k, 0) + v
            sent = sent_box[0] if sent_box else 0
            expected = sent * clients
            row = {
                "clients": clients,
                "rate": rate,
                "events_sent": sent,
                "expected_msgs": expected,
                "received": received,
                "delivered_fraction": received / expected if expected else None,
                "p50": hist.pct(50),
                "p95": hist.pct(95),
                "p99": hist.pct(99),
                "max": hist.max,
                "server_cpu_cores": (cpu1 - cpu0) / (t1 - t0),
                "client_cpu_cores": client_cpu / (t1 - t0),
                "closes": closes,
            }
            rows.append(row)
            print(
                f"| {clients} | {rate:g} | {expected / args.seconds:,.0f} | "
                f"{row['delivered_fraction']:.1%} | {fmt(row['p50'])} | {fmt(row['p95'])} | "
                f"{fmt(row['p99'])} | {fmt(row['max'])} | {row['server_cpu_cores']:.2f} | "
                f"{row['client_cpu_cores']:.2f} ({procs}) | {closes} |",
                flush=True,
            )
    if args.json:
        with open(args.json, "w") as f:
            json.dump(rows, f, indent=1)
