"""Helpers shared by the event experiments.

Import only after :func:`tools.audit._db.bootstrap_app_environment` has run
(``__main__`` does that first), because ``app.database`` binds its engine at
import time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import statistics
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import websockets
from sqlalchemy import event as sa_event
from sqlalchemy import text

Check = tuple[str, bool, str]  # (description, passed, detail)

PENDING_KEY = "dispatch_pending_events"  # app.events._PENDING_KEY


def near(i: int, spread: float = 0.002) -> dict[str, float]:
    """A deterministic point close to (0, 0); every courier is in range of every order."""
    return {"lat": (i % 7) * spread, "lon": (i % 11) * spread}


def order_body(i: int = 0) -> dict[str, float]:
    p = near(i)
    return {
        "pickup_lat": p["lat"],
        "pickup_lon": p["lon"],
        "dropoff_lat": p["lat"] + 0.01,
        "dropoff_lon": p["lon"] + 0.01,
    }


def max_event_id() -> int:
    from app.database import get_engine

    with get_engine().connect() as conn:
        return int(conn.execute(text("SELECT coalesce(max(id), 0) FROM order_events")).scalar())


def event_ids_after(since: int) -> list[int]:
    from app.database import get_engine

    with get_engine().connect() as conn:
        return list(
            conn.execute(
                text("SELECT id FROM order_events WHERE id > :s ORDER BY id"), {"s": since}
            ).scalars()
        )


class PausedCommand:
    """Run a real ``DispatchService`` command in a thread, frozen just before COMMIT.

    The command executes the application's own code path (locks, compare-and-set
    writes, ``order_events`` INSERT, ``pg_notify``); a session-level
    ``before_commit`` hook blocks once the transaction has recorded events --
    i.e. after the event id has been drawn from the sequence, before it is
    visible to anyone. ``release()`` lets it commit.
    """

    def __init__(self, fn: Callable[[Any], Any]) -> None:
        self._fn = fn
        self.paused = threading.Event()
        self._go = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        from app.database import SessionLocal

        session = SessionLocal()

        def hold(s: Any) -> None:
            if s.info.get(PENDING_KEY) and not self.paused.is_set():
                self.paused.set()
                self._go.wait(60)

        sa_event.listen(session, "before_commit", hold)
        try:
            self.result = self._fn(session)
        except BaseException as exc:  # reported by the caller
            self.error = exc
        finally:
            session.close()

    def start(self, timeout: float = 15) -> PausedCommand:
        self._thread.start()
        if not self.paused.wait(timeout):
            raise RuntimeError(f"command never reached its commit point: {self.error!r}")
        return self

    def release(self, timeout: float = 15) -> None:
        self._go.set()
        self._thread.join(timeout)
        if self.error is not None:
            raise self.error


def last_allocated_event_id() -> int:
    """The id most recently drawn from the event sequence by *any* session.

    Sequences are non-transactional, so this sees ids drawn by transactions
    that have not committed yet (whose rows are still invisible).
    """
    from app.database import get_engine

    with get_engine().connect() as conn:
        return int(conn.execute(text("SELECT last_value FROM order_events_id_seq")).scalar())


async def ws_collect(
    url: str, *, until_idle: float = 1.0, limit: int | None = None, headers: Any = None
) -> list[dict[str, Any]]:
    """Connect, collect messages until ``until_idle`` seconds pass without one."""
    got: list[dict[str, Any]] = []
    async with websockets.connect(url, additional_headers=headers, max_size=None) as ws:
        with contextlib.suppress(TimeoutError, websockets.ConnectionClosed):
            while limit is None or len(got) < limit:
                got.append(json.loads(await asyncio.wait_for(ws.recv(), until_idle)))
    return got


def rss_mb(pid: int) -> float:
    """Resident set size of ``pid`` and its children (uvicorn workers), in MB."""
    total = 0
    pids = [pid]
    children = Path(f"/proc/{pid}/task/{pid}/children")
    with contextlib.suppress(OSError):
        pids += [int(p) for p in children.read_text().split()]
    for p in pids:
        with contextlib.suppress(OSError):
            for line in Path(f"/proc/{p}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    total += int(line.split()[1])
    return total / 1024


def pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=1000, method="inclusive")[min(998, int(q * 1000) - 1)]


def http(base: str, key: str | None = None, timeout: float = 30) -> httpx.Client:
    headers = {"X-API-Key": key} if key else {}
    return httpx.Client(base_url=base, timeout=timeout, headers=headers)


# -- servers ---------------------------------------------------------------------

# ASGI app the experiments serve. ``--patch commit-order`` switches it to the
# monkeypatched prototype (tools/audit/events/patched_app.py).
APP = {"module": "app.main:app"}


@contextlib.contextmanager
def serve(env: dict[str, str], *, workers: int = 1) -> Any:
    """Like :func:`tools.audit._server.running_server`, for the selected ASGI app."""
    import os
    import subprocess
    import sys
    import tempfile
    import time

    from tools.audit._server import REPO, Server, free_port

    port = free_port()
    fd, log = tempfile.mkstemp(prefix="dds-audit-events-", suffix=".log")
    os.close(fd)
    cmd = [sys.executable, "-m", "uvicorn", APP["module"], "--host", "127.0.0.1"]
    cmd += ["--port", str(port), "--workers", str(workers), "--no-access-log"]
    with open(log, "wb") as out:
        proc = subprocess.Popen(cmd, cwd=REPO, env=env, stdout=out, stderr=subprocess.STDOUT)
    server = Server(proc, port, Path(log))
    try:
        deadline = time.monotonic() + 30
        while True:
            if proc.poll() is not None:
                raise RuntimeError(f"server exited early:\n{server.log_tail()}")
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(server.url + "/ready", timeout=2).status_code == 200:
                    break
            if time.monotonic() > deadline:
                raise RuntimeError(f"server not ready after 30s:\n{server.log_tail()}")
            time.sleep(0.2)
        # Every worker must have its LISTEN connection up before we measure.
        time.sleep(0.5 + 0.2 * workers)
        yield server
    finally:
        server.terminate()
        with contextlib.suppress(OSError):
            server.log_path.unlink()
