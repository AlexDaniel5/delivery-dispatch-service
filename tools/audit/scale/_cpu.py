"""Experiment 6: CPU per service call, single-threaded and uncontended.

Seeds 2,000 couriers (as ``load`` does) and times location updates, order
creations and pickups called directly on ``DispatchService`` in one thread:
``time.thread_time`` (CPU of this thread) and wall time. Without lock or GIL
contention this is the intrinsic cost of each command. ``--profile`` prints a
cProfile of location updates.

To compare two versions of ``app/``, run the same command from a checkout of
each (``git archive <rev> | tar -x -C dir``; copy ``tools/audit/scale`` into it;
run with ``PYTHONPATH=.``).
"""

from __future__ import annotations

import cProfile
import io
import pstats
import random
import statistics
import time
from collections.abc import Callable
from typing import Any


def run_cpu(args: Any, url: str) -> None:
    from app.database import SessionLocal
    from app.dispatch import DispatchService
    from app.schemas import OrderCreate
    from app.state_machine import OrderStatus
    from tools.audit.scale._workload import WorkloadConfig, seed_world

    world = seed_world(WorkloadConfig(couriers=2000, history_orders=100_000))
    svc = DispatchService()
    rng = random.Random(3)
    created: list[str] = []
    res: dict[str, tuple[float, float]] = {}

    def measure(name: str, fn: Callable[[], Any], n: int) -> None:
        cpu, wall = [], []
        for _ in range(n):
            c, t = time.thread_time(), time.perf_counter()
            fn()
            cpu.append((time.thread_time() - c) * 1000)
            wall.append((time.perf_counter() - t) * 1000)
        res[name] = (statistics.median(cpu), statistics.median(wall))

    with SessionLocal() as s:

        def ping() -> None:
            i = rng.randrange(len(world.courier_ids))
            lat, lon = world.pos[i]
            svc.update_courier(s, world.courier_ids[i], lat=lat + 0.0001, lon=lon)

        def create() -> None:
            lat, lon = world.pos[rng.randrange(len(world.pos))]
            body = OrderCreate(
                pickup_lat=lat, pickup_lon=lon, dropoff_lat=lat + 0.01, dropoff_lon=lon
            )
            order, _ = svc.create_order(s, body)
            if order.status.value == "assigned":
                created.append(order.id)

        def pickup() -> None:
            if created:
                svc.advance_order(s, created.pop(), OrderStatus.PICKED_UP)

        for _ in range(20):
            ping()
        measure("location update", ping, args.pings)
        measure("create_order", create, args.orders)
        measure("pickup", pickup, min(60, len(created)))
        print("| call | CPU ms (median) | wall ms (median) |\n|---|---|---|")
        for k, (c, w) in res.items():
            print(f"| {k} | {c:.2f} | {w:.2f} |")
        if args.profile:
            prof = cProfile.Profile()
            prof.enable()
            for _ in range(args.pings):
                ping()
            prof.disable()
            out = io.StringIO()
            pstats.Stats(prof, stream=out).sort_stats("cumulative").print_stats(40)
            print(out.getvalue())
