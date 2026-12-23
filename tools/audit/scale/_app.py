"""ASGI entry point for uvicorn workers in the scale experiments.

``uvicorn tools.audit.scale._app:app`` serves the unmodified application with
the instrumentation from :mod:`tools.audit.scale._instrument` installed. Each
worker process writes its counters to ``$SCALE_STATS_DIR/<pid>.json``.

Environment: ``SCALE_LOCK_MODE`` (global | zone | zone_naive | region | none |
loop), ``SCALE_ZONE_KM``, ``SCALE_REGIONS`` (JSON), ``SCALE_LOOP_MS``,
``SCALE_WORKERS``, ``SCALE_CREATE_SPLIT``, ``SCALE_PRE_PING``, ``SCALE_EVENT_LOCK``,
``SCALE_KICK`` (always | precheck | never), ``SCALE_RELEASE`` (1 = return the
connection before the response is serialised), ``SCALE_STATS_DIR``.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import threading
import traceback

from tools.audit.scale._instrument import LockConfig, install, start_stats_writer
from tools.audit.scale._strategies import STRAT, regions_from_env, start_loops

STRAT.regions = regions_from_env(os.environ.get("SCALE_REGIONS"))
STRAT.loop_ms = float(os.environ.get("SCALE_LOOP_MS", "100"))
STRAT.workers = int(os.environ.get("SCALE_WORKERS", "1"))
install(
    LockConfig(
        mode=os.environ.get("SCALE_LOCK_MODE", "global"),
        zone_km=float(os.environ.get("SCALE_ZONE_KM", "20")),
        kick=os.environ.get("SCALE_KICK", "always"),
        release=os.environ.get("SCALE_RELEASE") == "1",
        create_split=os.environ.get("SCALE_CREATE_SPLIT") == "1",
        pre_ping=os.environ.get("SCALE_PRE_PING", "1") == "1",
        event_lock=os.environ.get("SCALE_EVENT_LOCK", "app"),
    )
)
if os.environ.get("SCALE_STATS_DIR"):
    start_stats_writer(os.environ["SCALE_STATS_DIR"])
if os.environ.get("SCALE_LOCK_MODE") == "loop":
    start_loops(os.environ["DISPATCH_DATABASE_URL"])


def _dump_stacks(signum: int, frame: object) -> None:
    """``kill -USR1 <worker pid>``: full stacks of all threads to $SCALE_STATS_DIR."""
    out = os.path.join(os.environ.get("SCALE_STATS_DIR", "/tmp"), f"stacks-{os.getpid()}.txt")
    names = {t.ident: t.name for t in threading.enumerate()}
    with open(out, "w") as f:
        for ident, fr in sys._current_frames().items():
            f.write(f"--- thread {names.get(ident, ident)}\n")
            f.write("".join(traceback.format_stack(fr)))
        try:
            tasks = asyncio.all_tasks()
        except RuntimeError:
            tasks = set()
        for task in tasks:
            f.write(f"--- task {task.get_name()}\n")
            task.print_stack(limit=40, file=f)


signal.signal(signal.SIGUSR1, _dump_stacks)

from app.main import app  # noqa: E402

__all__ = ["app"]
