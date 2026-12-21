"""Fault-injection experiments against real uvicorn servers and PostgreSQL.

    export AUDIT_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_scratch
    python -m tools.audit.faults               # all experiments
    python -m tools.audit.faults --only blackhole_database ws_shutdown

Experiments (each prints PASS/FAIL with measurements):

blackhole_database   DB host accepts TCP but never answers (D25). Liveness must
                     stay up, readiness must fail fast, requests must fail
                     within the connect timeout instead of hanging.
post_commit_failure  The best-effort dispatch after a committed change fails
                     (D19/D20). The client still gets its success; the sweep
                     later assigns the waiting order.
connection_reset     Every server connection to PostgreSQL is killed. Requests
                     recover (pool pre-ping); after the LISTEN connection
                     reconnects, events committed meanwhile are back-filled to
                     live clients and are also replayable with ?since=.
cross_process_events Two separate server processes: a change made through one
                     reaches WebSocket clients of the other (D35/D40).
ws_shutdown          SIGTERM with idle WebSocket clients connected: the server
                     exits promptly (D30).
slow_consumer        WebSocket clients that never read: server memory stays
                     bounded and they are disconnected (D43).
concurrent_init      Four processes start against an empty database at once
                     (create_all race, D27).

Exit status is 1 if any experiment fails.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import multiprocessing as mp
import os
import socket
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from tools.audit._db import bootstrap_app_environment, child_env, reset_schema, wipe

URL = bootstrap_app_environment()

import httpx  # noqa: E402
import websockets  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from tools.audit._server import running_server, start_server  # noqa: E402
from tools.audit.faults._init_worker import init_worker  # noqa: E402

ORDER = {"pickup_lat": 0, "pickup_lon": 0, "dropoff_lat": 0.01, "dropoff_lon": 0.01}
Check = tuple[str, bool, str]  # (description, passed, detail)


def _timed(fn: Callable[[], Any]) -> tuple[float, Any]:
    start = time.monotonic()
    try:
        out: Any = fn()
    except Exception as exc:
        out = exc
    return time.monotonic() - start, out


# -- blackhole database -----------------------------------------------------------


class Blackhole:
    """A TCP server that accepts connections and never sends a byte."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(100)
        self.port = self.sock.getsockname()[1]
        self.conns: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                conn, _ = self.sock.accept()
                self.conns.append(conn)

    def close(self) -> None:
        for c in self.conns:
            c.close()
        self.sock.close()


def blackhole_database() -> list[Check]:
    hole = Blackhole()
    url = make_url(URL).set(host="127.0.0.1", port=hole.port)
    env = child_env(
        url.render_as_string(hide_password=False),
        DISPATCH_AUTO_CREATE_TABLES="false",
        DISPATCH_DB_CONNECT_TIMEOUT_SECONDS="2",
        DISPATCH_DB_POOL_TIMEOUT_SECONDS="2",
    )
    server = start_server(env, wait_ready=False)
    checks: list[Check] = []
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(server.url + "/health", timeout=1).status_code == 200:
                    break
            time.sleep(0.2)
        with httpx.Client(base_url=server.url, timeout=30) as c:
            t, r = _timed(lambda: c.get("/health"))
            checks.append(
                (
                    "/health answers while DB is a black hole",
                    not isinstance(r, Exception) and r.status_code == 200 and t < 1,
                    f"{t:.2f}s",
                )
            )
            t, r = _timed(lambda: c.get("/ready"))
            code = getattr(r, "status_code", r)
            checks.append(("/ready reports 503 quickly", code == 503 and t < 5, f"{code} {t:.2f}s"))
            # Several concurrent writes: none may hang past the connect timeout.
            results: list[tuple[float, Any]] = []
            ts = [
                threading.Thread(
                    target=lambda: results.append(_timed(lambda: c.post("/orders", json=ORDER)))
                )
                for _ in range(8)
            ]
            for th in ts:
                th.start()
            for th in ts:
                th.join()
            worst = max(t for t, _ in results)
            codes = sorted(getattr(r, "status_code", type(r).__name__) for _, r in results)
            checks.append(
                (
                    "writes fail fast with 503 (no hang)",
                    worst < 10 and all(x == 503 for x in codes),
                    f"worst {worst:.2f}s, codes {codes}",
                )
            )
            t, r = _timed(lambda: c.get("/health"))
            checks.append(
                (
                    "/health still fine after failed writes",
                    getattr(r, "status_code", None) == 200 and t < 1,
                    f"{t:.2f}s",
                )
            )
    finally:
        server.terminate()
        hole.close()
    return checks


# -- post-commit failure ------------------------------------------------------------


def post_commit_failure() -> list[Check]:
    from app.database import SessionLocal
    from app.dispatch import DispatchService
    from app.invariants import check_invariants
    from app.models import Order
    from app.schemas import CourierCreate, OrderCreate
    from app.state_machine import OrderStatus

    wipe()
    svc = DispatchService()
    checks: list[Check] = []
    with SessionLocal() as s:
        order, _ = svc.create_order(s, OrderCreate(**ORDER))  # queued: no courier yet
        original = DispatchService.process_queue

        def broken(self: DispatchService, session: Any) -> int:
            raise RuntimeError("injected failure after commit")

        DispatchService.process_queue = broken  # type: ignore[method-assign]
        try:
            t, courier = _timed(
                lambda: svc.register_courier(s, CourierCreate(name="x", lat=0, lon=0))
            )
        finally:
            DispatchService.process_queue = original  # type: ignore[method-assign]
        checks.append(
            (
                "registration succeeds although the follow-up dispatch fails",
                not isinstance(courier, Exception),
                repr(courier)[:80],
            )
        )
        s.expire_all()
        waiting = s.get(Order, order.id)
        checks.append(
            (
                "order still waiting (dispatch didn't run)",
                waiting is not None and waiting.status == OrderStatus.QUEUED,
                str(waiting and waiting.status),
            )
        )
        report = svc.sweep(s)
        s.expire_all()
        done = s.get(Order, order.id)
        checks.append(
            (
                "sweep assigns it",
                done is not None and done.status == OrderStatus.ASSIGNED and report.assigned == 1,
                f"report.assigned={report.assigned}",
            )
        )
        problems = check_invariants(s, quiescent=True)
        checks.append(("invariants hold", not problems, "; ".join(problems[:2])))
    return checks


# -- connection reset -----------------------------------------------------------------


async def _collect(ws_url: str, n: int, timeout: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    async with websockets.connect(ws_url) as ws:
        with contextlib.suppress(TimeoutError):
            while len(out) < n:
                out.append(json.loads(await asyncio.wait_for(ws.recv(), timeout)))
    return out


def connection_reset() -> list[Check]:
    from app.database import get_engine

    wipe()
    checks: list[Check] = []

    def kill_backends() -> int:
        with get_engine().begin() as conn:
            return int(
                conn.execute(
                    text(
                        "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                    )
                ).scalar()
                or 0
            )

    with (
        running_server(child_env(URL)) as server,
        httpx.Client(base_url=server.url, timeout=30) as c,
    ):
        c.post("/orders", json=ORDER)
        with get_engine().connect() as conn:
            last_id = conn.execute(text("SELECT coalesce(max(id), 0) FROM order_events")).scalar()
        results: dict[str, Any] = {}

        async def scenario() -> None:
            async with websockets.connect(server.ws_url + "/ws/orders") as ws:
                results["killed"] = await asyncio.to_thread(kill_backends)
                # Written while the LISTEN connection is down: may be missed live.
                t, r = await asyncio.to_thread(_timed, lambda: c.post("/orders", json=ORDER))
                results["post"] = (t, getattr(r, "status_code", r))
                await asyncio.sleep(2)  # reconnect (backoff starts at 0.5 s)
                await asyncio.to_thread(c.post, "/orders", json=ORDER)
                got = []
                with contextlib.suppress(TimeoutError):
                    while True:
                        got.append(json.loads(await asyncio.wait_for(ws.recv(), 3)))
                results["live"] = got

        asyncio.run(scenario())
        with get_engine().connect() as conn:
            expected = list(
                conn.execute(
                    text("SELECT id FROM order_events WHERE id > :i ORDER BY id"), {"i": last_id}
                ).scalars()
            )
        replay = asyncio.run(
            _collect(server.ws_url + f"/ws/orders?since={last_id}", len(expected), 3)
        )
    t, code = results["post"]
    live_ids = [e["id"] for e in results["live"]]
    checks.append(
        ("killed every server connection", results["killed"] > 0, f"{results['killed']} backends")
    )
    checks.append(("first request after the reset succeeds", code == 201, f"{code} in {t:.2f}s"))
    checks.append(
        (
            "live clients get every event, incl. those committed while LISTEN was down",
            live_ids == expected,
            f"live ids {live_ids}, written {expected}",
        )
    )
    checks.append(
        (
            "everything (incl. events missed live) replayable with ?since=",
            [e["id"] for e in replay] == expected,
            f"{len(replay)}/{len(expected)} events; missed live: "
            f"{sorted(set(expected) - set(live_ids))}",
        )
    )
    return checks


# -- cross-process events -----------------------------------------------------------------


def cross_process_events() -> list[Check]:
    wipe()
    env = child_env(URL)
    with running_server(env) as a, running_server(env) as b:

        async def scenario() -> list[dict[str, Any]]:
            async with websockets.connect(a.ws_url + "/ws/orders") as ws:
                async with httpx.AsyncClient(base_url=b.url) as c:
                    for _ in range(5):
                        await c.post("/orders", json=ORDER)
                got = []
                with contextlib.suppress(TimeoutError):
                    while len(got) < 10:
                        got.append(json.loads(await asyncio.wait_for(ws.recv(), 5)))
                return got

        got = asyncio.run(scenario())
    ids = [e["id"] for e in got]
    return [
        (
            "events written via process B reach a client of process A",
            len(got) == 10,
            f"{len(got)}/10 events",
        ),
        ("in commit order without duplicates", ids == sorted(set(ids)), str(ids)),
    ]


# -- websocket shutdown -------------------------------------------------------------------


def ws_shutdown() -> list[Check]:
    server = start_server(child_env(URL))
    exit_after = float("inf")
    try:

        async def scenario() -> float:
            clients = [await websockets.connect(server.ws_url + "/ws/orders") for _ in range(5)]
            took = await asyncio.to_thread(server.terminate, 20)
            for ws in clients:
                with contextlib.suppress(Exception):
                    await ws.close()
            return took

        exit_after = asyncio.run(scenario())
    finally:
        server.terminate()
    return [
        (
            "SIGTERM with 5 idle WebSockets exits promptly",
            exit_after < 5,
            f"exited after {exit_after:.2f}s",
        )
    ]


# -- slow consumer ----------------------------------------------------------------------------


def _rss_mb(pid: int) -> float:
    with open(f"/proc/{pid}/status") as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return float("nan")


def slow_consumer(n_slow: int = 20, seconds: float = 20.0) -> list[Check]:
    wipe()
    # A small per-client buffer so the overflow path is reached within seconds
    # (kernel socket buffers absorb the first few hundred KB per client).
    env = child_env(URL, DISPATCH_WS_MAX_BUFFERED_EVENTS="50")
    with running_server(env) as server:
        socks = []
        for _ in range(n_slow):
            s = socket.create_connection(("127.0.0.1", server.port))
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            key = base64.b64encode(os.urandom(16)).decode()
            s.sendall(
                (
                    "GET /ws/orders HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
                    f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                    "Sec-WebSocket-Version: 13\r\n\r\n"
                ).encode()
            )
            socks.append(s)  # never read again
        time.sleep(1)
        rss_start = _rss_mb(server.proc.pid)
        stop = time.monotonic() + seconds
        sent = [0]

        def gen() -> None:
            with httpx.Client(base_url=server.url, timeout=30) as c:
                while time.monotonic() < stop:
                    c.post("/orders", json=ORDER)
                    sent[0] += 2

        threads = [threading.Thread(target=gen) for _ in range(6)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        time.sleep(2)
        rss_end = _rss_mb(server.proc.pid)
        r = httpx.get(server.url + "/health", timeout=5)
        log = server.log_tail(200)
        closed_1013 = 0
        for s in socks:
            s.settimeout(2)
            data = b""
            with contextlib.suppress(OSError):
                while chunk := s.recv(1 << 20):
                    data += chunk
            # Server close frame: opcode 0x88, then status code 1013 (0x03F5).
            closed_1013 += b"\x03\xf5slow consumer" in data
            s.close()
    grew = rss_end - rss_start
    # Informational: whether a client's buffer actually overflowed depends on
    # how much the kernel's socket buffers absorbed. The overflow path itself
    # is tested deterministically in tests/test_websocket.py.
    print(f"  INFO {closed_1013}/{n_slow} slow clients were closed with 1013 (buffer overflow)")
    return [
        (
            f"~{sent[0]} events to {n_slow} non-reading clients: memory bounded",
            grew < 150,
            f"RSS {rss_start:.0f} -> {rss_end:.0f} MB",
        ),
        ("server healthy afterwards", r.status_code == 200, str(r.status_code)),
        ("no tracebacks in server log", "Traceback" not in log, ""),
    ]


# -- concurrent init ----------------------------------------------------------------------------


def concurrent_init(trials: int = 10, procs: int = 4) -> list[Check]:
    from app.database import get_engine
    from app.models import Base

    failures: list[str] = []
    ctx = mp.get_context("spawn")
    for _ in range(trials):
        Base.metadata.drop_all(get_engine())
        barrier, results = ctx.Barrier(procs), ctx.Queue()
        workers = [
            ctx.Process(target=init_worker, args=(URL, barrier, results)) for _ in range(procs)
        ]
        for w in workers:
            w.start()
        outcomes = [results.get(timeout=120) for _ in workers]
        for w in workers:
            w.join(timeout=30)
        failures += [r for r in outcomes if r != "ok"]
    reset_schema()
    return [
        (
            f"{trials} x {procs} processes create the schema at once",
            not failures,
            failures[0] if failures else "all ok",
        )
    ]


EXPERIMENTS: dict[str, Callable[[], list[Check]]] = {
    "blackhole_database": blackhole_database,
    "post_commit_failure": post_commit_failure,
    "connection_reset": connection_reset,
    "cross_process_events": cross_process_events,
    "ws_shutdown": ws_shutdown,
    "slow_consumer": slow_consumer,
    "concurrent_init": concurrent_init,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fault-injection experiments")
    parser.add_argument("--only", nargs="*", choices=sorted(EXPERIMENTS))
    args = parser.parse_args(argv)
    reset_schema()
    failed = False
    for name, fn in EXPERIMENTS.items():
        if args.only and name not in args.only:
            continue
        start = time.monotonic()
        try:
            checks = fn()
        except Exception as exc:
            checks = [("experiment ran", False, f"{type(exc).__name__}: {exc}")]
        print(f"== {name} ({time.monotonic() - start:.1f}s)")
        for desc, ok, detail in checks:
            failed |= not ok
            print(f"  {'PASS' if ok else 'FAIL'} {desc}" + (f"  [{detail}]" if detail else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
