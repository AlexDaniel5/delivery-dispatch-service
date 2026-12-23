"""Commit-ordered event cursors: prototypes, correctness checks, cost and workload.

Three ways to give readers a cursor that never skips an event, prototyped at
the database level (no application change) so they can be measured side by
side with today's ``id`` cursor:

``naive``      today: ``WHERE id > :last ORDER BY id`` (what ``?since=`` and the
               listener back-fill do). Skips ids that commit late.
``horizon``    option A, "xid horizon": a ``xid xid8 DEFAULT pg_current_xact_id()``
               column; readers use the composite cursor ``(xid, id)`` and only
               see rows whose transaction is older than the oldest running
               one: ``xid < pg_snapshot_xmin(pg_current_snapshot())``. Rows
               below the horizon are final, and any transaction still able to
               add rows has ``xid >= horizon``, i.e. sorts after the cursor.
``commitseq``  option B, "commit sequence": a deferred constraint trigger runs
               at COMMIT, takes an advisory lock and stamps
               ``commit_seq = nextval(...)``. The lock is held until the
               transaction is visible, so ``commit_seq`` order = commit order.

Option B2 (draw the ``id`` itself at commit, under the lock; no schema or API
change) is an application change, prototyped as a monkeypatch in
:mod:`tools.audit.events.commit_order` and exercised with ``--patch commit-order``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
import sqlite3
import tempfile
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import websockets
from sqlalchemy import text

from tools.audit._db import audit_database_url, child_env, wipe
from tools.audit.events._common import (
    Check,
    PausedCommand,
    last_allocated_event_id,
    near,
    order_body,
    pct,
    serve,
)
from tools.audit.events._load import Load

COMMIT_SEQ_LOCK_KEY = 7_142_004

XID_DDL = [
    "ALTER TABLE order_events ADD COLUMN IF NOT EXISTS xid xid8 NOT NULL "
    "DEFAULT pg_current_xact_id()",
    "CREATE INDEX IF NOT EXISTS ix_order_events_xid_id ON order_events (xid, id)",
]
COMMITSEQ_DDL = [
    "ALTER TABLE order_events ADD COLUMN IF NOT EXISTS commit_seq bigint",
    "CREATE SEQUENCE IF NOT EXISTS order_events_commit_seq OWNED BY order_events.commit_seq",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_order_events_commit_seq ON order_events (commit_seq)",
    f"""CREATE OR REPLACE FUNCTION order_events_stamp_commit_seq() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          PERFORM pg_advisory_xact_lock({COMMIT_SEQ_LOCK_KEY});
          UPDATE order_events SET commit_seq = nextval('order_events_commit_seq')
           WHERE id = NEW.id;
          RETURN NULL;
        END $$""",
    "DROP TRIGGER IF EXISTS order_events_commit_seq ON order_events",
    "CREATE CONSTRAINT TRIGGER order_events_commit_seq AFTER INSERT ON order_events "
    "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
    "EXECUTE FUNCTION order_events_stamp_commit_seq()",
]
DROP_DDL = [
    "DROP TRIGGER IF EXISTS order_events_commit_seq ON order_events",
    "DROP FUNCTION IF EXISTS order_events_stamp_commit_seq()",
    "ALTER TABLE order_events DROP COLUMN IF EXISTS commit_seq",
    "ALTER TABLE order_events DROP COLUMN IF EXISTS xid",
]


def _exec(statements: list[str]) -> None:
    from app.database import get_engine

    with get_engine().begin() as conn:
        for sql in statements:
            conn.execute(text(sql))


def install_prototype_schema(*variants: str) -> None:
    for v in variants:
        _exec(XID_DDL if v == "xid" else COMMITSEQ_DDL)


def drop_prototype_schema() -> None:
    with contextlib.suppress(Exception):
        _exec(DROP_DDL)


def _conninfo() -> str:
    from app.database import libpq_conninfo

    return libpq_conninfo()


# -- cursors ----------------------------------------------------------------------


class Reader:
    """A polling reader with one cursor flavour; records what it saw and when."""

    name = "naive"
    sql = "SELECT id, occurred_at FROM order_events WHERE id > %s ORDER BY id LIMIT %s"

    def __init__(self) -> None:
        self.pos: Any = 0
        self.seen: list[int] = []
        self.latency_ms: list[float] = []

    def params(self) -> tuple[Any, ...]:
        return (self.pos,)

    def advance(self, row: tuple[Any, ...]) -> None:
        self.pos = row[0]

    def poll(self, conn: psycopg.Connection[Any], limit: int = 1000) -> list[int]:
        new: list[int] = []
        while True:
            rows = conn.execute(self.sql, (*self.params(), limit)).fetchall()
            now = datetime.now(UTC)
            for row in rows:
                new.append(row[0])
                self.latency_ms.append((now - row[1]).total_seconds() * 1000)
                self.advance(row)
            if len(rows) < limit:
                break
        self.seen += new
        return new


class HorizonReader(Reader):
    name = "horizon"
    sql = (
        # Alias the text form: a bare "xid::text" output column would capture
        # ORDER BY xid and sort positions as strings ('99' > '100').
        "SELECT id, occurred_at, xid::text AS xid_text FROM order_events "
        "WHERE (xid, id) > (%s::xid8, %s) AND xid < pg_snapshot_xmin(pg_current_snapshot()) "
        "ORDER BY order_events.xid, order_events.id LIMIT %s"
    )

    def __init__(self) -> None:
        super().__init__()
        self.pos = ("0", 0)

    def params(self) -> tuple[Any, ...]:
        return self.pos  # type: ignore[no-any-return]

    def advance(self, row: tuple[Any, ...]) -> None:
        self.pos = (row[2], row[0])


class CommitSeqReader(Reader):
    name = "commitseq"
    sql = (
        "SELECT id, occurred_at, commit_seq FROM order_events "
        "WHERE commit_seq > %s ORDER BY commit_seq LIMIT %s"
    )

    def advance(self, row: tuple[Any, ...]) -> None:
        self.pos = row[2]


READERS = {"naive": Reader, "horizon": HorizonReader, "commitseq": CommitSeqReader}


# -- deterministic correctness ---------------------------------------------------


def fix_correctness() -> list[Check]:
    """The frozen-transaction interleaving, read through each cursor flavour."""
    from app.database import SessionLocal
    from app.dispatch import DispatchService
    from app.schemas import CourierCreate, OrderCreate
    from app.state_machine import OrderStatus

    wipe()
    install_prototype_schema("xid", "commitseq")
    svc = DispatchService()
    with SessionLocal() as s:
        for i in range(3):
            svc.register_courier(s, CourierCreate(name=f"c{i}", **near(i)))
        a, _ = svc.create_order(s, OrderCreate(**order_body(0)))
        b, _ = svc.create_order(s, OrderCreate(**order_body(1)))
        a_id, b_id = a.id, b.id
    readers = [Reader(), HorizonReader(), CommitSeqReader()]
    checks: list[Check] = []
    with psycopg.connect(_conninfo(), autocommit=True) as conn:
        for r in readers:
            r.poll(conn)
        base = {r.name: list(r.seen) for r in readers}

        def advance(order_id: str) -> Any:
            return lambda s: DispatchService().advance_order(s, order_id, OrderStatus.PICKED_UP)

        held = PausedCommand(advance(a_id)).start()
        n = last_allocated_event_id()
        second = threading.Thread(target=lambda: _run_in_session(advance(b_id)))
        second.start()
        second.join(3)
        mid = {r.name: r.poll(conn) for r in readers}
        held.release()
        second.join(30)
        committed = [
            row[0] for row in conn.execute("SELECT id FROM order_events ORDER BY id").fetchall()
        ]
        # The horizon cursor may lag (any older write transaction in the
        # *cluster* holds it back); wait for it rather than call a delay a loss.
        after = {r.name: r.poll(conn) for r in readers}
        t0 = time.monotonic()
        while time.monotonic() - t0 < 15 and not set(committed) <= set(readers[1].seen):
            time.sleep(0.01)
            after["horizon"] += readers[1].poll(conn)
        horizon_wait = time.monotonic() - t0
        for r in readers:
            missed = sorted(set(committed) - set(r.seen))
            detail = (
                f"held id {n}; before release saw {mid[r.name]}, after release "
                f"{after[r.name]}; missed {missed}"
            )
            if r.name == "naive":
                checks.append(
                    (f"info: control, naive id cursor (today's ?since=): {detail}", True, "")
                )
            else:
                if r.name == "horizon":
                    detail += f"; waited {horizon_wait * 1000:.0f} ms for the horizon"
                checks.append((f"{r.name} cursor never skips an event", not missed, detail))
        del base

        # Horizon stall: an unrelated transaction that has an xid holds back
        # the horizon cursor (cluster-wide in PostgreSQL), not the commit seq.
        hold_s = 2.0
        with psycopg.connect(_conninfo()) as blocker:
            blocker.execute("SELECT pg_current_xact_id()")  # assigns an xid, writes nothing
            with SessionLocal() as s:
                DispatchService().advance_order(s, b_id, OrderStatus.DELIVERED)
            t0 = time.monotonic()
            first_seen: dict[str, float] = {}
            while time.monotonic() - t0 < hold_s + 3:
                for r in readers:
                    if r.name not in first_seen and r.poll(conn):
                        first_seen[r.name] = time.monotonic() - t0
                if time.monotonic() - t0 > hold_s and blocker.info.transaction_status:
                    blocker.rollback()
                if len(first_seen) == len(readers):
                    break
                time.sleep(0.01)
        delays = ", ".join(f"{k} {v * 1000:.0f} ms" for k, v in sorted(first_seen.items()))
        checks.append(
            (
                f"info: delivery delay of a committed event while an unrelated write "
                f"transaction stays open {hold_s:.0f} s: {delays}",
                True,
                "",
            )
        )
        checks.append(
            (
                "commitseq cursor is not delayed by unrelated open transactions",
                first_seen.get("commitseq", 99) < 0.5,
                delays,
            )
        )
    return checks


def _run_in_session(fn: Any) -> Any:
    from app.database import SessionLocal

    with SessionLocal() as s:
        return fn(s)


# -- write cost ------------------------------------------------------------------------


BENCH_VARIANTS = {
    "insert (no notify)": ([], False, False),
    "insert+notify (today)": ([], True, False),
    "xid column+notify (A)": (XID_DDL, True, False),
    "commit_seq trigger+notify (B)": (COMMITSEQ_DDL, True, False),
    "lock+insert at commit+notify (B2)": ([], True, True),
    "B2, one statement at commit (B2')": ([], True, "single"),
}

# B2': lock, INSERT and NOTIFY in one round trip, so the lock is held only for
# server-side work + commit (no client round trips while holding it).
_B2_SINGLE = """
WITH lk AS (SELECT pg_advisory_xact_lock(7142003)),
ins AS (
  INSERT INTO order_events (order_id, type, from_status, to_status, actor, occurred_at, payload)
  SELECT %s::text, 'order_status', 'assigned', 'picked_up', 'bench', now(), '{}' FROM lk
  RETURNING id
)
SELECT pg_notify('dispatch_bench_events',
                 json_build_object('id', id, 'pad', %s::text)::text) FROM ins
"""


def _bench_cell(
    conninfo: str,
    order_ids: list[str],
    threads: int,
    seconds: float,
    notify: bool,
    lock: bool | str,
) -> tuple[int, list[float]]:
    stop = threading.Event()
    lat: list[list[float]] = [[] for _ in range(threads)]

    def worker(i: int) -> None:
        oid = order_ids[i % len(order_ids)]
        with psycopg.connect(conninfo) as conn:
            while not stop.is_set():
                t = time.perf_counter()
                with conn.transaction():
                    conn.execute("UPDATE orders SET updated_at = now() WHERE id = %s", (oid,))
                    if lock == "single":
                        conn.execute(_B2_SINGLE, (oid, "x" * 200)).fetchall()
                    else:
                        if lock:
                            conn.execute("SELECT pg_advisory_xact_lock(7142003)")
                        eid = conn.execute(
                            "INSERT INTO order_events (order_id, type, from_status, to_status,"
                            " actor, occurred_at, payload) VALUES (%s, 'order_status',"
                            " 'assigned', 'picked_up', 'bench', now(), '{}') RETURNING id",
                            (oid,),
                        ).fetchone()
                        if notify:
                            conn.execute(
                                "SELECT pg_notify('dispatch_bench_events', %s)",
                                (json.dumps({"id": eid[0] if eid else None, "pad": "x" * 200}),),
                            )
                lat[i].append((time.perf_counter() - t) * 1000)

    pool = [threading.Thread(target=worker, args=(i,)) for i in range(threads)]
    for t in pool:
        t.start()
    time.sleep(seconds)
    stop.set()
    for t in pool:
        t.join()
    flat = [x for xs in lat for x in xs]
    return len(flat), flat


def fix_cost(seconds: float) -> list[Check]:
    """Throughput of event-producing transactions for each design."""
    conninfo = _conninfo()
    cell = max(2.0, seconds)
    levels = [1, 8, 32]
    lines: list[str] = []
    # A listener drains the notification queue, as the app's workers would.
    stop = threading.Event()

    def listener() -> None:
        with psycopg.connect(conninfo, autocommit=True) as conn:
            conn.execute("LISTEN dispatch_bench_events")
            while not stop.is_set():
                for _ in conn.notifies(timeout=0.2):
                    pass

    lt = threading.Thread(target=listener, daemon=True)
    lt.start()
    results: dict[tuple[str, int], float] = {}
    try:
        for name, (ddl, notify, lock) in BENCH_VARIANTS.items():
            wipe()
            drop_prototype_schema()
            _exec(ddl)
            with psycopg.connect(conninfo, autocommit=True) as conn:
                ids = [f"bench-{i}" for i in range(64)]
                for oid in ids:
                    conn.execute(
                        "INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat,"
                        " dropoff_lon, created_at, updated_at) VALUES"
                        " (%s, 'assigned', 0, 0, 0, 0, now(), now())",
                        (oid,),
                    )
            for level in levels:
                n, lat = _bench_cell(conninfo, ids, level, cell, notify, lock)
                rate = n / cell
                results[(name, level)] = rate
                lines.append(
                    f"{name:36s} threads={level:2d}  {rate:7.0f} tx/s  "
                    f"p50 {pct(lat, 0.5):6.2f} ms  p99 {pct(lat, 0.99):6.2f} ms"
                )
        # Reader cost at the tail of a populated table (last variant's rows +
        # xid/commit_seq columns backfilled for the populated table).
        reader_lines = _reader_cost(conninfo)
    finally:
        stop.set()
        lt.join(2)
        drop_prototype_schema()
        wipe()
    checks: list[Check] = [(f"info: {line}", True, "") for line in lines + reader_lines]
    today = results[("insert+notify (today)", 32)]
    b2 = results[("lock+insert at commit+notify (B2)", 32)]
    checks.append(
        (
            "B2 keeps >= 80% of today's throughput at 32 writers",
            b2 >= 0.8 * today,
            f"{b2:.0f} vs {today:.0f} tx/s ({b2 / today:.0%})",
        )
    )
    return checks


def _reader_cost(conninfo: str, rows: int = 200_000, polls: int = 300) -> list[str]:
    wipe()
    drop_prototype_schema()
    install_prototype_schema("xid", "commitseq")
    with psycopg.connect(conninfo, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat, dropoff_lon,"
            " created_at, updated_at) VALUES ('r', 'queued', 0, 0, 0, 0, now(), now())"
        )
        # Many transactions, so xids differ: 1000 rows per transaction.
        for _ in range(rows // 1000):
            conn.execute(
                "INSERT INTO order_events (order_id, type, to_status, actor, occurred_at)"
                " SELECT 'r', 'order_status', 'queued', 'bench', now() FROM generate_series(1,1000)"
            )
        conn.execute(
            "UPDATE order_events SET commit_seq = nextval('order_events_commit_seq') "
            "WHERE commit_seq IS NULL"
        )
        conn.execute("VACUUM ANALYZE order_events")  # the UPDATE left dead tuples
        out = []
        for cls in (Reader, HorizonReader, CommitSeqReader):
            r = cls()
            r.poll(conn, limit=10_000)  # catch up to the tail
            t = time.perf_counter()
            for _ in range(polls):
                r.poll(conn)
            per = (time.perf_counter() - t) / polls * 1000
            plan = (
                psycopg.ClientCursor(conn)
                .execute("EXPLAIN " + cls.sql, (*r.params(), 1000))
                .fetchall()
            )
            uses_index = any("Index" in p[0] for p in plan)
            out.append(
                f"reader {cls.name:9s}: empty poll at tail of {rows} rows {per:.3f} ms; "
                f"index scan: {uses_index}"
            )
    return out


# -- workload ------------------------------------------------------------------------


def workload(workers: int, seconds: float, variant: str) -> list[Check]:
    """Real server, concurrent lifecycle traffic; count gaps per reader kind."""
    url = audit_database_url()
    wipe()
    install_prototype_schema(variant)
    flavours = ["naive", "horizon" if variant == "xid" else "commitseq"]
    env = child_env(url, DISPATCH_SWEEP_INTERVAL_SECONDS="1")
    stop_readers = threading.Event()
    readers = [READERS[f]() for f in flavours]
    reader_polls = {"n": 0}

    def poll_db() -> None:
        with psycopg.connect(_conninfo(), autocommit=True) as conn:
            while not stop_readers.is_set():
                for r in readers:
                    r.poll(conn)
                reader_polls["n"] += 1
                time.sleep(0.002)
            for r in readers:
                r.poll(conn)

    ws_out: dict[str, Any] = {}
    with serve(env, workers=workers) as server:
        load = Load(server.url)
        load.seed()
        ws_done = threading.Event()
        ws_thread = threading.Thread(
            target=lambda: asyncio.run(_ws_clients(server.ws_url, ws_done, ws_out)), daemon=True
        )
        db_thread = threading.Thread(target=poll_db, daemon=True)
        ws_thread.start()
        db_thread.start()
        time.sleep(0.5)
        t0 = time.monotonic()
        load.start()
        time.sleep(seconds)
        load.finish()
        elapsed = time.monotonic() - t0
        time.sleep(2.0)  # sweeps + in-flight commits settle
        ws_done.set()
        ws_thread.join(60)
        stop_readers.set()
        db_thread.join(30)
    with psycopg.connect(_conninfo(), autocommit=True) as conn:
        rows = conn.execute(
            "SELECT id, coalesce(from_status, '-') || '>' || to_status || ' ' || actor"
            " FROM order_events ORDER BY id"
        ).fetchall()
    committed = [r[0] for r in rows]
    kind = dict(rows)

    def breakdown(ids: Any) -> str:
        return str(dict(Counter(kind[i] for i in ids).most_common(4)))

    total = len(committed)
    all_ids = set(committed)
    checks: list[Check] = [
        (
            f"info: {total} events in {elapsed:.0f} s ({total / elapsed:.0f}/s), "
            f"{workers} uvicorn workers; requests {dict(sorted(load.codes.items()))}",
            True,
            "",
        )
    ]
    for r in readers:
        missed = sorted(all_ids - set(r.seen))
        lat = r.latency_ms
        checks.append(
            (
                f"db reader '{r.name}' (polling every ~2 ms, {reader_polls['n']} polls) "
                "misses no events",
                not missed,
                f"missed {len(missed)}/{total} ({len(missed) / max(total, 1):.2%}); "
                f"latency since record p50 {pct(lat, 0.5):.1f} ms, p99 {pct(lat, 0.99):.1f} ms, "
                f"max {max(lat, default=0):.0f} ms; missed by kind {breakdown(missed)}",
            )
        )
    rc = ws_out["reconnecting"]
    missed_by_client = [sorted(all_ids - got) for got in rc["got"]]
    n_missed = [len(m) for m in missed_by_client]
    checks.append(
        (
            f"{len(rc['got'])} WebSocket clients reconnecting with ?since= "
            f"({rc['connects']} connections) miss no events",
            not any(n_missed),
            f"missed per client {n_missed} of {total}; "
            f"distinct missed {len(set().union(*map(set, missed_by_client)))}; by kind "
            f"{breakdown(set().union(*map(set, missed_by_client)))}",
        )
    )
    live = ws_out["persistent"]
    inv = [m - i for i, m in _inversions(live)]
    checks.append(
        (
            "persistent WebSocket client receives every event",
            not (all_ids - set(live)),
            f"missed {sorted(all_ids - set(live))} {breakdown(all_ids - set(live))}; "
            f"last committed id {committed[-1] if committed else None}",
        )
    )
    checks.append(
        (
            "persistent WebSocket client receives ids in increasing order",
            not inv,
            f"{len(inv)} of {len(live)} events arrived after a higher id "
            f"({len(inv) / max(len(live), 1):.2%}); id distance p50 {pct(inv, 0.5):.0f}, "
            f"max {max(inv, default=0)}; late arrivals by kind "
            f"{breakdown(i for i, _ in _inversions(live))}",
        )
    )
    return checks


def _inversions(ids: list[int]) -> list[tuple[int, int]]:
    """(id, highest id seen before it) for every id that arrived late."""
    out, top = [], 0
    for i in ids:
        if i < top:
            out.append((i, top))
        top = max(top, i)
    return out


async def _ws_clients(ws_url: str, done: threading.Event, out: dict[str, Any]) -> None:
    n_reconnecting = 8
    got: list[set[int]] = [set() for _ in range(n_reconnecting)]
    connects = {"n": 0}
    live: list[int] = []

    async def persistent() -> None:
        async with websockets.connect(ws_url + "/ws/orders?since=0", max_size=None) as ws:
            while not done.is_set():
                with contextlib.suppress(TimeoutError):
                    live.append(json.loads(await asyncio.wait_for(ws.recv(), 0.2))["id"])
            with contextlib.suppress(TimeoutError, websockets.ConnectionClosed):
                while True:
                    live.append(json.loads(await asyncio.wait_for(ws.recv(), 1.0))["id"])

    async def reconnecting(k: int) -> None:
        rnd = random.Random(k)
        cursor = 0
        final = False
        while True:
            final = done.is_set()
            connects["n"] += 1
            with contextlib.suppress(websockets.ConnectionClosed, OSError):
                async with websockets.connect(
                    ws_url + f"/ws/orders?since={cursor}", max_size=None
                ) as ws:
                    end = time.monotonic() + (2.0 if final else rnd.uniform(0.02, 0.3))
                    with contextlib.suppress(TimeoutError):
                        while (left := end - time.monotonic()) > 0:
                            ev = json.loads(await asyncio.wait_for(ws.recv(), left))
                            got[k].add(ev["id"])
                            cursor = max(cursor, ev["id"])
            if final:
                return

    await asyncio.gather(persistent(), *(reconnecting(k) for k in range(n_reconnecting)))
    out["reconnecting"] = {"got": got, "connects": connects["n"]}
    out["persistent"] = live


# -- SQLite -----------------------------------------------------------------------------


def sqlite_order() -> list[Check]:
    """On SQLite the first writer holds the database write lock until COMMIT."""
    from sqlalchemy import create_engine

    from app.models import Base

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "dispatch.db"
        Base.metadata.create_all(create_engine(f"sqlite:///{path}"))
        c1 = sqlite3.connect(path, timeout=0.5)
        c2 = sqlite3.connect(path, timeout=0.5)
        ins = (
            "INSERT INTO order_events (order_id, type, to_status, actor, occurred_at)"
            " VALUES ('o', 'order_status', 'queued', 't', '2026-01-01')"
        )
        c1.execute(ins)  # implicit BEGIN; holds the RESERVED lock
        try:
            c2.execute(ins)
            blocked = "no"
        except sqlite3.OperationalError as exc:
            blocked = str(exc)
        c1.commit()
        c2.execute(ins)
        c2.commit()
        ids = [r[0] for r in c1.execute("SELECT id FROM order_events ORDER BY id")]
        c1.close()
        c2.close()
    return [
        (
            "SQLite: a second writer cannot draw an event id while the first is uncommitted",
            blocked != "no",
            f"second INSERT while first open: {blocked}; ids after both commit {ids}",
        )
    ]
