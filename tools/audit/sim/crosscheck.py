"""Cross-check: the simulator's ``app`` strategies vs the real DispatchService.

Drives the real service (real database, real SQL candidate search, real
transactions) with a simulator's event stream and an injected clock, and
compares every assignment decision with the pure simulator. If they agree, the
simulator's results for ``app:*`` strategies describe what the service does.

    python -m tools.audit.sim.crosscheck                  # SQLite temp file
    AUDIT_DATABASE_URL=... python -m tools.audit.sim.crosscheck --postgres

Exit status 1 if any decision differs.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta


def _configure(use_postgres: bool) -> str:
    if use_postgres:
        from tools.audit._db import bootstrap_app_environment

        return bootstrap_app_environment()
    fd, path = tempfile.mkstemp(prefix="dds-crosscheck-", suffix=".db")
    os.close(fd)
    url = f"sqlite:///{path}"
    os.environ["DISPATCH_DATABASE_URL"] = url
    os.environ["DISPATCH_ENV_FILE"] = ""
    os.environ["DISPATCH_REQUEST_LOGGING"] = "false"
    return url


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--postgres", action="store_true", help="use AUDIT_DATABASE_URL")
    ap.add_argument("--policies", nargs="*", default=["cost", "matching", "greedy_fifo"])
    ap.add_argument("--cases", type=int, default=3, help="how many load cases (1-3)")
    args = ap.parse_args(argv)
    url = _configure(args.postgres)

    import logging

    logging.disable(logging.WARNING)
    from sqlalchemy import select

    from app.config import Settings
    from app.database import SessionLocal, get_engine
    from app.dispatch import DispatchService
    from app.models import Base, Courier, Order
    from app.schemas import OrderCreate
    from app.state_machine import OrderStatus
    from tools.audit.sim.baseline_v1.sim_v1 import Scenario, nominal_rate
    from tools.audit.sim.simulator import Sim, Strategy

    base = datetime(2026, 1, 1, tzinfo=UTC)
    failures = 0
    # Small enough to run in CI; loads span idle -> overloaded (queues build).
    cases = [(0.95, 1), (0.6, 0), (1.15, 2)][: max(1, args.cases)]
    sc = Scenario(n_couriers=25, horizon=90, warmup=10, drain=30)

    for policy in args.policies:
        for rho, seed in cases:
            rate = nominal_rate(sc, rho)
            pure = Sim(sc, rate, seed, Strategy("app", policy))
            pure.run()
            expected = [(o, c) for _, o, c in pure.decisions]

            engine = get_engine()
            Base.metadata.drop_all(engine)
            Base.metadata.create_all(engine)
            now = [0.0]
            settings = Settings(
                database_url=url,
                assignment_radius_km=sc.radius,
                courier_speed_kmh=sc.speed,
                dispatch_policy=policy,  # type: ignore[arg-type]
                dispatch_age_weight=0.25,
            )
            svc = DispatchService(settings=settings, clock=lambda: base + timedelta(minutes=now[0]))
            real = Sim(sc, rate, seed, Strategy("app", policy))
            sim_to_db: dict[int, str] = {}
            db_to_sim: dict[str, int] = {}

            with SessionLocal() as s:
                for c in real.couriers:
                    s.add(
                        Courier(
                            id=f"c{c.id:04d}",
                            name=str(c.id),
                            lat=c.pos[0],
                            lon=c.pos[1],
                            location_updated_at=base,
                        )
                    )
                s.commit()

                def sync(t: float) -> None:
                    """Mirror the real service's new assignments into the simulator."""
                    rows = s.execute(
                        select(Order.id, Order.courier_id).where(
                            Order.status == OrderStatus.ASSIGNED
                        )
                    ).all()
                    by_c = {c.id: c for c in real.couriers}
                    for oid, cid in sorted(rows, key=lambda r: r[0]):
                        so = real.orders[db_to_sim[oid]]
                        if so.assigned is None:
                            real._assign(t, so, by_c[int(cid[1:])])

                def on_arrive(t: float, o: object) -> None:
                    now[0] = t
                    real.waiting[o.id] = o  # type: ignore[attr-defined]
                    order, _ = svc.create_order(
                        s,
                        OrderCreate(
                            pickup_lat=o.p[0],
                            pickup_lon=o.p[1],  # type: ignore[attr-defined]
                            dropoff_lat=o.d[0],
                            dropoff_lon=o.d[1],
                        ),  # type: ignore[attr-defined]
                    )
                    sim_to_db[o.id] = order.id  # type: ignore[attr-defined]
                    db_to_sim[order.id] = o.id  # type: ignore[attr-defined]
                    sync(t)

                def on_free(t: float, c: object, o: object) -> None:
                    now[0] = t
                    c.busy = False  # type: ignore[attr-defined]
                    c.pos = o.d  # type: ignore[attr-defined]
                    oid = sim_to_db[o.id]  # type: ignore[attr-defined]
                    svc.advance_order(s, oid, OrderStatus.PICKED_UP)
                    svc.advance_order(s, oid, OrderStatus.DELIVERED)
                    sync(t)

                real._on_arrive = on_arrive  # type: ignore[method-assign]
                real._on_free = on_free  # type: ignore[method-assign,assignment]
                real.run()
            got = [(o, c) for _, o, c in real.decisions]
            same = sum(1 for a, b in zip(expected, got, strict=False) if a == b)
            first_diff = next(
                (i for i, (a, b) in enumerate(zip(expected, got, strict=False)) if a != b), None
            )
            ok = expected == got
            failures += not ok
            print(
                f"{'OK  ' if ok else 'DIFF'} policy={policy} rho={rho} seed={seed}: "
                f"sim {len(expected)} assignments, service {len(got)}, identical prefix "
                f"{first_diff if first_diff is not None else same}"
            )
    get_engine().dispose()
    if url.startswith("sqlite:///"):
        os.remove(url.removeprefix("sqlite:///"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
