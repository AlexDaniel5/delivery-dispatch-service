"""Flood and replay behaviour: what one key can make the service do.

There is no rate limiting, quota, connection cap or replay bound today; these
experiments measure what that costs. Checks are phrased as the control that
should exist, so they FAIL today where the control is missing.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections import Counter
from typing import Any

import httpx
import psycopg
import websockets

from tools.audit._db import audit_database_url, child_env, wipe
from tools.audit.events._common import Check, near, order_body, pct, rss_mb, serve

_SEED_EVENTS = """
INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon,
                    created_at, updated_at)
VALUES ('replay-order', 'queued', 0, 0, 0.01, 0.01, now(), now())
---
INSERT INTO order_events (order_id, type, from_status, to_status, actor, payload, occurred_at)
SELECT 'replay-order', 'order_status', 'pending', 'queued', 'seed',
       '{"eta_minutes": null, "distance_km": null}', now()
FROM generate_series(1, %(n)s);
"""

# Rows + NOTIFY in one transaction, in the app's message format: a burst.
_BURST = """
WITH ins AS (
  INSERT INTO order_events (order_id, type, from_status, to_status, actor, payload, occurred_at)
  SELECT 'replay-order', 'order_status', 'pending', 'queued', 'burst', '{}', now()
  FROM generate_series(1, %(n)s)
  RETURNING id, type, order_id, to_status, from_status, actor, occurred_at
)
SELECT count(pg_notify('dispatch_order_events', json_build_object(
  'id', id, 'type', type, 'order_id', order_id, 'status', to_status,
  'previous_status', from_status, 'courier_id', NULL, 'eta_minutes', NULL,
  'actor', actor, 'reason', NULL, 'occurred_at', occurred_at)::text)) FROM ins
"""


def _conninfo() -> str:
    from app.database import libpq_conninfo

    return libpq_conninfo()


class Sampler:
    """Peak RSS of a server process tree while a block runs."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.peak = 0.0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.peak = max(self.peak, rss_mb(self.pid))
            time.sleep(0.05)

    def __enter__(self) -> Sampler:
        self._t.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        self._t.join()


async def _replay(url: str, idle: float = 3.0) -> tuple[int, float, Any]:
    t = time.monotonic()
    n, close = 0, None
    try:
        async with websockets.connect(url, max_size=None) as ws:
            with contextlib.suppress(TimeoutError):
                while True:
                    await asyncio.wait_for(ws.recv(), idle)
                    n += 1
    except websockets.ConnectionClosed as exc:
        close = exc.rcvd.code if exc.rcvd else None
    return n, time.monotonic() - t - (idle if close is None else 0), close


def replay(n_events: int) -> list[Check]:
    wipe()
    with psycopg.connect(_conninfo(), autocommit=True) as conn:
        seed_order, seed_events = _SEED_EVENTS.split("---")
        conn.execute(seed_order)
        conn.execute(seed_events, {"n": n_events})
    lines: list[str] = []
    out: dict[str, Any] = {}
    with serve(child_env(audit_database_url())) as server:
        pid = server.proc.pid
        idle = rss_mb(pid)
        url = server.ws_url + "/ws/orders?since=0"
        with Sampler(pid) as s:
            n, secs, _ = asyncio.run(_replay(url))
        lines.append(
            f"1 client ?since=0: {n} events in {secs:.1f} s ({n / secs:.0f}/s); server RSS "
            f"{idle:.0f} -> peak {s.peak:.0f} MB"
        )
        out["one"] = (n, secs)

        async def many(k: int) -> list[tuple[int, float, Any]]:
            return list(await asyncio.gather(*(_replay(url) for _ in range(k))))

        with Sampler(pid) as s:
            t = time.monotonic()
            res = asyncio.run(many(10))
            wall = time.monotonic() - t - 3
        lines.append(
            f"10 concurrent ?since=0 clients: {sum(r[0] for r in res)} events in {wall:.1f} s; "
            f"server RSS peak {s.peak:.0f} MB"
        )
        out["ten"] = wall

        # A burst of 1500 events arrives while a client is replaying.
        async def replay_with_burst() -> tuple[int, float, Any]:
            task = asyncio.ensure_future(_replay(url, idle=3.0))
            await asyncio.sleep(0.3)

            def burst() -> None:
                with psycopg.connect(_conninfo(), autocommit=True) as conn:
                    conn.execute(_BURST, {"n": 1500})

            await asyncio.to_thread(burst)
            return await task

        n_b, secs_b, close = asyncio.run(replay_with_burst())
        lines.append(
            f"replay + 1500-event burst: client got {n_b} events in {secs_b:.1f} s, "
            f"then close code {close}"
        )
        out["burst_close"] = close
    checks: list[Check] = [(f"info: {line}", True, "") for line in lines]
    checks.append(
        (
            "a single ?since= request is bounded (cursor page / max replay window)",
            out["one"][0] < n_events,
            f"one request streamed all {out['one'][0]} events from the start of history",
        )
    )
    checks.append(
        (
            "a replaying client survives a live burst (no 1013 mid-catch-up)",
            out["burst_close"] is None,
            f"close code {out['burst_close']} (1013 = live buffer overflowed during replay)",
        )
    )
    return checks


def merchant_key(url: str, admin: str, subject: str) -> str:
    """Issue a database merchant key: the scoped role that rate limits and
    connection caps apply to (bootstrap env keys are admin and unlimited)."""
    with httpx.Client(base_url=url, headers={"X-API-Key": admin}) as c:
        resp = c.post(
            "/admin/api-keys",
            json={"name": subject, "role": "merchant", "subject_id": subject},
        )
        resp.raise_for_status()
        return str(resp.json()["token"])


def ws_flood(connections: int) -> list[Check]:
    wipe()
    env = child_env(audit_database_url(), DISPATCH_API_KEYS="admin-key")
    with serve(env) as server:
        pid = server.proc.pid
        idle = rss_mb(pid)
        res: dict[str, Any] = {}
        one_key = merchant_key(server.url, "admin-key", "m-ws")

        async def flood() -> None:
            url = server.ws_url + f"/ws/orders?api_key={one_key}"
            socks: list[Any] = []
            t = time.monotonic()
            for _ in range(connections):
                try:
                    socks.append(await websockets.connect(url, max_size=None))
                except Exception as exc:
                    res.setdefault("errors", Counter())[type(exc).__name__] += 1
            res["open_s"] = time.monotonic() - t
            res["open"] = len(socks)
            await asyncio.sleep(1)
            res["rss"] = rss_mb(pid)
            with httpx.Client(base_url=server.url, headers={"X-API-Key": "admin-key"}) as c:
                c.post("/couriers", json={"name": "c", **near(0)})
            with httpx.Client(base_url=server.url, headers={"X-API-Key": one_key}) as c:
                t = time.monotonic()
                await asyncio.to_thread(c.post, "/orders", json=order_body(0))

            async def first(ws: Any) -> float:
                await asyncio.wait_for(ws.recv(), 30)
                return time.monotonic() - t

            lat = await asyncio.gather(*(first(ws) for ws in socks), return_exceptions=True)
            res["lat"] = [x for x in lat if isinstance(x, float)]
            for ws in socks:
                with contextlib.suppress(Exception):
                    await ws.close()

        asyncio.run(flood())
    lat = res["lat"]
    per_conn_kb = (res["rss"] - idle) * 1024 / max(res["open"], 1)
    return [
        (
            f"info: {res['open']}/{connections} WebSocket connections, one merchant key, in "
            f"{res['open_s']:.1f} s; errors {dict(res.get('errors', {}))}; server RSS "
            f"{idle:.0f} -> {res['rss']:.0f} MB (~{per_conn_kb:.0f} KB/connection); one event "
            f"reached all subscribers: p50 {pct(lat, 0.5) * 1000:.0f} ms, max "
            f"{max(lat, default=0) * 1000:.0f} ms ({len(lat)} received)",
            True,
            "",
        ),
        (
            "connections per key are capped",
            res["open"] < connections,
            f"{res['open']} accepted",
        ),
    ]


def create_flood(workers: int, seconds: float, threads: int = 48) -> list[Check]:
    wipe()
    env = child_env(audit_database_url(), DISPATCH_API_KEYS="admin-key")
    with serve(env, workers=workers) as server:
        with httpx.Client(base_url=server.url, headers={"X-API-Key": "admin-key"}) as v:
            for i in range(50):
                v.post("/couriers", json={"name": f"c{i}", **near(i)})
        victim_key = merchant_key(server.url, "admin-key", "m-victim")
        flooder_key = merchant_key(server.url, "admin-key", "m-flooder")

        def victim_latencies(dur: float) -> list[float]:
            lat = []
            with httpx.Client(
                base_url=server.url, headers={"X-API-Key": victim_key}, timeout=60
            ) as v:
                end = time.monotonic() + dur
                while time.monotonic() < end:
                    t = time.monotonic()
                    v.post("/orders", json=order_body(1))
                    lat.append((time.monotonic() - t) * 1000)
                    time.sleep(0.05)
            return lat

        before = victim_latencies(3)
        codes: Counter[int | str] = Counter()
        stop = threading.Event()

        def flooder() -> None:
            with httpx.Client(
                base_url=server.url, headers={"X-API-Key": flooder_key}, timeout=60
            ) as c:
                while not stop.is_set():
                    try:
                        codes[c.post("/orders", json=order_body(2)).status_code] += 1
                    except httpx.HTTPError as exc:
                        codes[type(exc).__name__] += 1

        pool = [threading.Thread(target=flooder) for _ in range(threads)]
        t0 = time.monotonic()
        for t in pool:
            t.start()
        during = victim_latencies(seconds)
        stop.set()
        for t in pool:
            t.join()
        elapsed = time.monotonic() - t0
        with httpx.Client(base_url=server.url, headers={"X-API-Key": "admin-key"}) as v:
            queued = v.get("/orders", params={"status": "queued", "limit": 1}).json()["total"]
    total = sum(n for k, n in codes.items() if isinstance(k, int))
    return [
        (
            f"info: {threads} threads, one merchant key, {workers} workers: {total} orders in "
            f"{elapsed:.0f} s ({total / elapsed:.0f}/s), status codes {dict(codes)}; "
            f"{queued} orders left queued (no admission control)",
            True,
            "",
        ),
        (
            "flooding key is throttled (429)",
            429 in codes,
            f"codes {dict(codes)}",
        ),
        (
            "another key's POST /orders latency is unaffected (p99 within 2x)",
            pct(during, 0.99) <= 2 * max(pct(before, 0.99), 1),
            f"victim p50/p99 before {pct(before, 0.5):.0f}/{pct(before, 0.99):.0f} ms, during "
            f"{pct(during, 0.5):.0f}/{pct(during, 0.99):.0f} ms",
        ),
    ]
