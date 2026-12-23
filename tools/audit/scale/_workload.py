"""Open-loop mixed workload against the real service (in-process or over HTTP).

World
-----
``cities`` synthetic cities, >= 200 km apart, each a ``city_km`` square.
Couriers start uniformly spread; a fraction ``utilization`` of them already
carry an active order (assigned or picked up), so the run starts in steady
state instead of with an idle fleet. 60% of order pickups come from 40
"restaurant" hotspots per city (sigma 0.8 km), 40% are uniform; drop-offs are
1-4 km from the pickup.

Load (per step, scaled by the step multiplier ``m``)
---------------------------------------------------
* orders: Poisson arrivals at ``orders_per_s * m``;
* location pings: every courier pings every ``ping_interval_s / m`` seconds
  (round robin, so pings are evenly spread), moving up to 80 m;
* lifecycle: an assigned order is picked up after U(0.3, 0.7) x S and delivered
  U(0.3, 0.7) x S later, where S = ``utilization * couriers / orders_per_s / m``.
  Scaling S with ``m`` keeps fleet utilisation constant, so a step measures the
  service at a higher event rate, not a fleet that has run out of couriers.

Latency is measured from the *scheduled* time of an operation, so queueing in
the client (thread pool / connection pool) counts: no coordinated omission.
"""

from __future__ import annotations

import asyncio
import heapq
import json
import math
import random
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from tools.audit.scale._stats import Hist

KM_PER_DEG = 111.195


@dataclass
class WorkloadConfig:
    couriers: int = 2000
    cities: int = 4
    city_km: float = 30.0
    orders_per_s: float = 5.0
    ping_interval_s: float = 7.5
    utilization: float = 0.6
    steps: list[float] = field(default_factory=lambda: [1.0])
    step_s: float = 30.0
    seed: int = 1
    history_orders: int = 100_000
    max_outstanding: int = 20_000

    def service_s(self, m: float) -> float:
        return self.utilization * self.couriers / (self.orders_per_s * m)


def city_center(k: int) -> tuple[float, float]:
    return 46.0 + 2.0 * (k % 4), 6.0 + 3.0 * (k // 4)


class Geo:
    def __init__(self, cfg: WorkloadConfig, rng: random.Random) -> None:
        self.cfg = cfg
        self.rng = rng
        self.hotspots = [
            [self._uniform(k) for _ in range(40)] for k in range(cfg.cities)
        ]  # per city

    def _half(self, k: int) -> tuple[float, float]:
        lat, _ = city_center(k)
        h = self.cfg.city_km / 2
        return h / KM_PER_DEG, h / (KM_PER_DEG * math.cos(math.radians(lat)))

    def clamp(self, k: int, lat: float, lon: float) -> tuple[float, float]:
        clat, clon = city_center(k)
        hl, hn = self._half(k)
        return min(max(lat, clat - hl), clat + hl), min(max(lon, clon - hn), clon + hn)

    def _uniform(self, k: int) -> tuple[float, float]:
        clat, clon = city_center(k)
        hl, hn = self._half(k)
        return clat + self.rng.uniform(-hl, hl), clon + self.rng.uniform(-hn, hn)

    def offset(self, k: int, lat: float, lon: float, km: float) -> tuple[float, float]:
        ang = self.rng.uniform(0, 2 * math.pi)
        dlat = km * math.sin(ang) / KM_PER_DEG
        dlon = km * math.cos(ang) / (KM_PER_DEG * math.cos(math.radians(lat)))
        return self.clamp(k, lat + dlat, lon + dlon)

    def courier_start(self, k: int) -> tuple[float, float]:
        return self._uniform(k)

    def order(self) -> tuple[int, float, float, float, float]:
        k = self.rng.randrange(self.cfg.cities)
        if self.rng.random() < 0.6:
            hlat, hlon = self.rng.choice(self.hotspots[k])
            plat, plon = self.offset(k, hlat, hlon, abs(self.rng.gauss(0, 0.8)))
        else:
            plat, plon = self._uniform(k)
        dlat, dlon = self.offset(k, plat, plon, self.rng.uniform(1, 4))
        return k, plat, plon, dlat, dlon


@dataclass
class World:
    courier_ids: list[str]
    city: list[int]
    pos: list[tuple[float, float]]
    # (order_id, courier_id, status, dropoff)
    active: list[tuple[str, str, str, tuple[float, float]]]


def seed_world(cfg: WorkloadConfig) -> World:
    """Recreate the schema and insert the fleet, active orders and history (SQL)."""
    from sqlalchemy import text

    from app.database import get_engine
    from tools.audit._db import reset_schema

    terminate_stale_backends()
    reset_schema()
    rng = random.Random(cfg.seed)
    geo = Geo(cfg, rng)
    n = cfg.couriers
    ids = [f"s{i}" for i in range(n)]
    city = [i % cfg.cities for i in range(n)]
    pos = [geo.courier_start(k) for k in city]
    busy = set(rng.sample(range(n), int(cfg.utilization * n)))
    statuses = ["busy" if i in busy else "available" for i in range(n)]
    cur = [f"a{i}" if i in busy else None for i in range(n)]
    active: list[tuple[str, str, str, tuple[float, float]]] = []
    o_ids, o_status, o_c, o_plat, o_plon, o_dlat, o_dlon = [], [], [], [], [], [], []
    for i in sorted(busy):
        st = "assigned" if rng.random() < 0.5 else "picked_up"
        dl = geo.offset(city[i], pos[i][0], pos[i][1], rng.uniform(1, 4))
        active.append((f"a{i}", ids[i], st, dl))
        o_ids.append(f"a{i}")
        o_status.append(st)
        o_c.append(ids[i])
        o_plat.append(pos[i][0])
        o_plon.append(pos[i][1])
        o_dlat.append(dl[0])
        o_dlon.append(dl[1])
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO couriers (id, name, lat, lon, status, current_order_id,"
                " location_updated_at, created_at, updated_at)"
                " SELECT id, 'courier ' || id, lat, lon, st, cur, now(), now(), now()"
                " FROM unnest(CAST(:ids AS text[]), CAST(:lats AS float8[]),"
                " CAST(:lons AS float8[]), CAST(:st AS text[]), CAST(:cur AS text[]))"
                " AS t(id, lat, lon, st, cur)"
            ),
            {
                "ids": ids,
                "lats": [p[0] for p in pos],
                "lons": [p[1] for p in pos],
                "st": statuses,
                "cur": cur,
            },
        )
        conn.execute(
            text(
                "INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat,"
                " dropoff_lon, courier_id, created_at, updated_at)"
                " SELECT id, st, plat, plon, dlat, dlon, c, now(), now()"
                " FROM unnest(CAST(:ids AS text[]), CAST(:st AS text[]), CAST(:c AS text[]),"
                " CAST(:plat AS float8[]), CAST(:plon AS float8[]), CAST(:dlat AS float8[]),"
                " CAST(:dlon AS float8[])) AS t(id, st, c, plat, plon, dlat, dlon)"
            ),
            {
                "ids": o_ids,
                "st": o_status,
                "c": o_c,
                "plat": o_plat,
                "plon": o_plon,
                "dlat": o_dlat,
                "dlon": o_dlon,
            },
        )
        if cfg.history_orders:
            conn.execute(
                text(
                    "INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat,"
                    " dropoff_lon, courier_id, created_at, updated_at)"
                    " SELECT 'h' || i, 'delivered', 46 + random(), 6 + random(), 46 + random(),"
                    " 6 + random(), 's' || (i % :n), now() - random() * interval '30 days', now()"
                    " FROM generate_series(1, :h) AS i"
                ),
                {"n": n, "h": cfg.history_orders},
            )
            conn.execute(
                text(
                    "INSERT INTO order_events (order_id, type, from_status, to_status,"
                    " courier_id, actor, occurred_at)"
                    " SELECT id, 'order_status', 'picked_up', status, courier_id, 'api',"
                    " created_at FROM orders WHERE id LIKE 'h%' ORDER BY created_at"
                )
            )
    with engine.connect() as conn:
        conn.execution_options(isolation_level="AUTOCOMMIT").execute(text("ANALYZE"))
    return World(ids, city, pos, active)


# -- executors ---------------------------------------------------------------------

Outcome = tuple[str, dict[str, Any] | None]  # (code, data); code "ok", "409", "503", ...


class InProcExecutor:
    """Calls DispatchService from a thread pool (one Session per thread)."""

    def __init__(self, threads: int) -> None:
        from app.dispatch import DispatchService

        self.pool = ThreadPoolExecutor(threads, thread_name_prefix="scale")
        self.local = threading.local()
        self.svc = DispatchService()
        self.cpu: dict[str, Hist] = {}
        self._cpu_lock = threading.Lock()

    def _session(self) -> Any:
        from app.database import SessionLocal

        s = getattr(self.local, "s", None)
        if s is None:
            s = self.local.s = SessionLocal()
        return s

    def _run(self, kind: str, args: dict[str, Any]) -> tuple[float, Outcome]:
        from sqlalchemy.exc import OperationalError
        from sqlalchemy.exc import TimeoutError as SATimeout

        from app.dispatch import DispatchError
        from app.schemas import OrderCreate
        from app.state_machine import InvalidTransitionError, OrderStatus

        started = time.perf_counter()
        c0 = time.thread_time()
        s = self._session()
        try:
            if kind == "create":
                o, _ = self.svc.create_order(s, OrderCreate(**args["body"]))
                out: Outcome = (
                    "ok",
                    {"id": o.id, "status": o.status.value, "courier_id": o.courier_id},
                )
            elif kind in ("pickup", "deliver"):
                target = OrderStatus.PICKED_UP if kind == "pickup" else OrderStatus.DELIVERED
                self.svc.advance_order(s, args["order_id"], target)
                out = ("ok", None)
            elif kind == "ping":
                self.svc.update_courier(s, args["courier_id"], lat=args["lat"], lon=args["lon"])
                out = ("ok", None)
            else:
                raise ValueError(kind)
        except (DispatchError, InvalidTransitionError):
            s.rollback()
            out = ("409", None)
        except (OperationalError, SATimeout) as exc:
            s.rollback()
            out = ("503", {"error": str(exc)[:200]})
        except Exception as exc:
            s.rollback()
            out = (f"err:{type(exc).__name__}", {"error": str(exc)[:200]})
        cpu_ms = (time.thread_time() - c0) * 1000
        with self._cpu_lock:
            self.cpu.setdefault(kind, Hist()).add(cpu_ms)
        return started, out

    async def call(self, kind: str, args: dict[str, Any]) -> tuple[float, Outcome]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.pool, self._run, kind, args)

    def close(self) -> None:
        self.pool.shutdown(wait=True)


class RawHTTP:
    """Minimal keep-alive HTTP/1.1 client (much cheaper per request than httpx)."""

    def __init__(self, host: str, port: int, max_conns: int) -> None:
        self.host, self.port = host, port
        self.sem = asyncio.Semaphore(max_conns)
        self.free: list[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = []

    async def request(self, method: str, path: str, body: Any = None) -> tuple[int, bytes, float]:
        payload = json.dumps(body).encode() if body is not None else b""
        head = (
            f"{method} {path} HTTP/1.1\r\nHost: {self.host}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n\r\n"
        ).encode()
        async with self.sem:
            started = time.perf_counter()
            for attempt in range(2):
                # The retry always opens a fresh connection: after uvicorn's
                # keep-alive timeout, several pooled connections are stale at
                # once, and retrying on another pooled one failed again.
                conn = self.free.pop() if self.free and attempt == 0 else None
                reused = conn is not None
                if conn is None:
                    conn = await asyncio.open_connection(self.host, self.port)
                reader, writer = conn
                try:
                    writer.write(head + payload)
                    await writer.drain()
                    status_line = await reader.readline()
                    if not status_line:
                        raise ConnectionError("connection closed")
                except (OSError, ConnectionError):
                    writer.close()
                    # A pooled keep-alive connection the server closed: retry once.
                    if reused and attempt == 0:
                        continue
                    raise
                try:
                    status = int(status_line.split()[1])
                    length = 0
                    while True:
                        line = await reader.readline()
                        if line in (b"\r\n", b"\n", b""):
                            break
                        k, _, v = line.decode("latin-1").partition(":")
                        if k.lower() == "content-length":
                            length = int(v.strip())
                    data = await reader.readexactly(length) if length else b""
                except BaseException:
                    writer.close()
                    raise
                self.free.append(conn)
                return status, data, started
            raise AssertionError("unreachable")

    async def close(self) -> None:
        for _, w in self.free:
            w.close()
        self.free.clear()


class HttpExecutor:
    def __init__(self, base_port: int, max_conns: int) -> None:
        self.client = RawHTTP("127.0.0.1", base_port, max_conns)
        self.cpu: dict[str, Hist] = {}

    async def call(self, kind: str, args: dict[str, Any]) -> tuple[float, Outcome]:
        if kind == "create":
            req = ("POST", "/orders", args["body"])
        elif kind == "pickup":
            req = ("POST", f"/orders/{args['order_id']}/status", {"status": "picked_up"})
        elif kind == "deliver":
            req = ("POST", f"/orders/{args['order_id']}/status", {"status": "delivered"})
        else:
            point = {"lat": args["lat"], "lon": args["lon"]}
            req = ("PATCH", f"/couriers/{args['courier_id']}", point)
        try:
            status, data, started = await self.client.request(*req)
        except (OSError, asyncio.IncompleteReadError, ConnectionError) as exc:
            return time.perf_counter(), (f"err:{type(exc).__name__}", None)
        if status in (200, 201):
            return started, ("ok", json.loads(data) if kind == "create" else None)
        return started, (str(status), None)

    def close(self) -> None:
        pass


# -- PostgreSQL activity sampler --------------------------------------------------------


class PgSampler:
    """Samples pg_stat_activity of the audit database every ``interval`` seconds."""

    def __init__(self, url: str, database: str, interval: float = 0.1) -> None:
        self.url = url.replace("postgresql+psycopg://", "postgresql://")
        self.database = database
        self.interval = interval
        self.samples: list[tuple[float, Counter[str], int]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="pg-sampler", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        import psycopg

        with psycopg.connect(self.url, autocommit=True) as conn:
            while not self._stop.is_set():
                waiting = conn.execute(
                    "SELECT l.objid FROM pg_locks l JOIN pg_database d ON d.oid = l.database"
                    " WHERE l.locktype = 'advisory' AND NOT l.granted AND d.datname = %s",
                    (self.database,),
                ).fetchall()
                rows = conn.execute(
                    "SELECT coalesce(wait_event_type, '') || ':' || coalesce(wait_event, ''),"
                    " state FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                    (self.database,),
                ).fetchall()
                c: Counter[str] = Counter()
                for wait, state in rows:
                    if state == "active":
                        c["active"] += 1
                        c[f"wait={wait}"] += 1
                    elif state == "idle in transaction":
                        c["idle_in_txn"] += 1
                for (objid,) in waiting:
                    c[f"advisory_waiters_key={objid}"] += 1
                self.samples.append((time.monotonic(), c, len(rows)))
                self._stop.wait(self.interval)

    def window(self, t0: float, t1: float) -> dict[str, float]:
        sel = [s for s in self.samples if t0 <= s[0] < t1]
        if not sel:
            return {}
        out: dict[str, float] = {}
        for _, c, _ in sel:
            for k, v in c.items():
                out[k] = out.get(k, 0.0) + v
        res = {k: v / len(sel) for k, v in out.items()}
        res["connections_max"] = float(max(s[2] for s in sel))
        return res


# -- the runner ------------------------------------------------------------------------


@dataclass
class StepResult:
    multiplier: float
    seconds: float
    offered: Counter[str]
    completed: Counter[str]
    codes: Counter[str]
    lat: dict[str, Hist]
    svc: dict[str, Hist]
    queued_wait: Hist
    backlog_max: int
    marks: dict[str, Any] = field(default_factory=dict)


class Runner:
    def __init__(
        self,
        cfg: WorkloadConfig,
        world: World,
        call: Callable[[str, dict[str, Any]], Awaitable[tuple[float, Outcome]]],
        poll_statuses: Callable[[list[str]], dict[str, tuple[str, str | None]]],
        on_step: Callable[[int, str], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self.cfg = cfg
        self.world = world
        self.call = call
        self.poll_statuses = poll_statuses
        self.on_step = on_step
        self.rng = random.Random(cfg.seed + 1)
        self.geo = Geo(cfg, random.Random(cfg.seed + 2))
        order = list(range(len(world.courier_ids)))
        self.rng.shuffle(order)
        self.ping_order = order
        self.heap: list[tuple[float, int, str, dict[str, Any]]] = []
        self.seq = 0
        self.outstanding = 0
        self.queued: dict[str, float] = {}  # order id -> scheduled creation time
        self.dropoff: dict[str, tuple[float, float]] = {}
        self.order_courier: dict[str, str] = {}
        self.courier_idx = {cid: i for i, cid in enumerate(world.courier_ids)}
        self.steps: list[StepResult] = []
        self.cur: StepResult | None = None
        self.t0 = 0.0
        self.m = 1.0

    def _push(self, t: float, kind: str, args: dict[str, Any]) -> None:
        self.seq += 1
        heapq.heappush(self.heap, (t, self.seq, kind, args))

    def _schedule_lifecycle(self, now: float, order_id: str, picked: bool = False) -> None:
        s = self.cfg.service_s(self.m)
        if not picked:
            self._push(now + self.rng.uniform(0.3, 0.7) * s, "pickup", {"order_id": order_id})
        else:
            self._push(now + self.rng.uniform(0.3, 0.7) * s, "deliver", {"order_id": order_id})

    async def _do(self, step: StepResult, sched: float, kind: str, args: dict[str, Any]) -> None:
        self.outstanding += 1
        step.backlog_max = max(step.backlog_max, self.outstanding)
        try:
            started, (code, data) = await self.call(kind, args)
        finally:
            self.outstanding -= 1
        done = time.perf_counter()
        now = done - self.t0
        step.lat.setdefault(kind, Hist()).add((done - (self.t0 + sched)) * 1000)
        step.svc.setdefault(kind, Hist()).add((done - started) * 1000)
        step.codes[f"{kind}:{code}"] += 1
        cur = self.cur or step
        cur.completed[kind] += 1
        if code != "ok":
            return
        if kind == "create" and data is not None:
            oid = data["id"]
            self.dropoff[oid] = args["dropoff"]
            if data["status"] == "assigned":
                self.order_courier[oid] = data["courier_id"]
                self._schedule_lifecycle(now, oid)
            else:
                self.queued[oid] = sched
        elif kind == "pickup":
            self._schedule_lifecycle(now, args["order_id"], picked=True)
        elif kind == "deliver":
            oid = args["order_id"]
            cid = self.order_courier.pop(oid, None)
            dl = self.dropoff.pop(oid, None)
            if cid is not None and dl is not None and cid in self.courier_idx:
                self.world.pos[self.courier_idx[cid]] = dl

    async def _poller(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            if not self.queued:
                continue
            ids = list(self.queued)[:5000]
            res = await asyncio.to_thread(self.poll_statuses, ids)
            now = time.perf_counter() - self.t0
            for oid, (status, cid) in res.items():
                if status in ("assigned", "picked_up"):
                    created = self.queued.pop(oid)
                    if self.cur is not None:
                        self.cur.queued_wait.add((now - created) * 1000)
                    if cid is not None:
                        self.order_courier[oid] = cid
                    self._schedule_lifecycle(now, oid, picked=status == "picked_up")

    async def run(self) -> list[StepResult]:
        cfg = self.cfg
        self.t0 = time.perf_counter()
        # Seeded active orders complete over the first service period.
        for oid, cid, st, dl in self.world.active:
            self.order_courier[oid] = cid
            self.dropoff[oid] = dl
            s = cfg.service_s(cfg.steps[0])
            kind = "pickup" if st == "assigned" else "deliver"
            self._push(self.rng.uniform(0, 0.7 * s), kind, {"order_id": oid})
        poller = asyncio.create_task(self._poller())
        tasks: set[asyncio.Task[None]] = set()
        next_order = 0.0
        pings_sent = 0.0
        ping_cursor = 0
        n = len(self.world.courier_ids)
        t_step = 0.0
        try:
            for i, m in enumerate(cfg.steps):
                self.m = m
                step = StepResult(m, cfg.step_s, Counter(), Counter(), Counter(), {}, {}, Hist(), 0)
                self.cur = step
                self.steps.append(step)
                if self.on_step:
                    step.marks["start"] = await self.on_step(i, "start")
                end = t_step + cfg.step_s
                order_rate = cfg.orders_per_s * m
                ping_rate = n / cfg.ping_interval_s * m
                ping_base = t_step
                pings_sent = 0.0
                if next_order < t_step:
                    next_order = t_step
                while True:
                    now = time.perf_counter() - self.t0
                    if now >= end:
                        break
                    if self.outstanding > cfg.max_outstanding:
                        step.codes["generator:backlog_overflow"] += 1
                        await asyncio.sleep(0.01)
                        continue
                    while next_order <= now:
                        k, plat, plon, dlat, dlon = self.geo.order()
                        body = {
                            "pickup_lat": plat,
                            "pickup_lon": plon,
                            "dropoff_lat": dlat,
                            "dropoff_lon": dlon,
                        }
                        args = {"body": body, "dropoff": (dlat, dlon)}
                        self._spawn(tasks, step, next_order, "create", args)
                        step.offered["create"] += 1
                        next_order += self.rng.expovariate(order_rate)
                    due = int((now - ping_base) * ping_rate) - pings_sent
                    for _ in range(max(0, int(due))):
                        idx = self.ping_order[ping_cursor % n]
                        ping_cursor += 1
                        k = self.world.city[idx]
                        lat, lon = self.world.pos[idx]
                        lat, lon = self.geo.offset(k, lat, lon, self.rng.uniform(0, 0.08))
                        self.world.pos[idx] = (lat, lon)
                        args = {"courier_id": self.world.courier_ids[idx], "lat": lat, "lon": lon}
                        self._spawn(tasks, step, now, "ping", args)
                        step.offered["ping"] += 1
                        pings_sent += 1
                    while self.heap and self.heap[0][0] <= now:
                        t, _, kind, args = heapq.heappop(self.heap)
                        self._spawn(tasks, step, t, kind, args)
                        step.offered[kind] += 1
                    await asyncio.sleep(0.002)
                if self.on_step:
                    step.marks["end"] = await self.on_step(i, "end")
                t_step = end
        finally:
            self.cur = None
            if tasks:
                await asyncio.wait(tasks, timeout=60)
            poller.cancel()
        return self.steps

    def _spawn(
        self,
        tasks: set[asyncio.Task[None]],
        step: StepResult,
        sched: float,
        kind: str,
        args: dict[str, Any],
    ) -> None:
        task = asyncio.create_task(self._do(step, sched, kind, args))
        tasks.add(task)
        task.add_done_callback(tasks.discard)


def poll_statuses_db(ids: list[str]) -> dict[str, tuple[str, str | None]]:
    from sqlalchemy import text

    from app.database import get_engine

    with get_engine().connect() as conn:
        rows = conn.execute(
            text("SELECT id, status, courier_id FROM orders WHERE id = ANY(:ids)"), {"ids": ids}
        ).all()
    return {r[0]: (r[1], r[2]) for r in rows}


def terminate_stale_backends() -> int:
    """Terminate leftover sessions on the audit database (e.g. a previous run's
    idle-in-transaction connections), which would block DROP TABLE."""
    from sqlalchemy import text

    from app.database import get_engine

    with get_engine().connect() as conn:
        n = conn.execute(
            text(
                "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )
        ).scalar()
        conn.commit()
    return int(n or 0)
