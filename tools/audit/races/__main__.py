"""Race-condition harness for PostgreSQL.

Recreates each concurrency defect found by the audit, many times, and checks
the full invariant set (``app.invariants``) after every round.

    export AUDIT_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_scratch
    python -m tools.audit.races                       # all service-level scenarios
    python -m tools.audit.races --iterations 500 --only d1_orders_one_courier
    python -m tools.audit.races --http --workers 4    # real uvicorn workers (processes)

Service mode runs N threads with separate sessions, released by a barrier.
HTTP mode starts uvicorn with several worker *processes* and fires concurrent
requests, so cross-process locking is exercised, as in production.

Exit status is 1 if any round violated an invariant or raised an unexpected
error. Results on the original code (commit a554fef) are in
PROJECT_IMPROVEMENT_ROADMAP.md (D1: 200/200, D2: 200/200, D3: 200/200, D17:
30/30 runs with stranded couriers).
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from tools.audit._db import bootstrap_app_environment, child_env, reset_schema, wipe

URL = bootstrap_app_environment()

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.dispatch import DispatchError, DispatchService  # noqa: E402
from app.invariants import check_invariants  # noqa: E402
from app.models import Courier, Order  # noqa: E402
from app.schemas import CourierCreate, OrderCreate  # noqa: E402
from app.state_machine import CourierStatus, InvalidTransitionError, OrderStatus  # noqa: E402

ORDER = OrderCreate(pickup_lat=0.0, pickup_lon=0.0, dropoff_lat=0.01, dropoff_lon=0.01)
ORDER_JSON = ORDER.model_dump()
EXPECTED = (DispatchError, InvalidTransitionError)


@dataclass
class Result:
    name: str
    rounds: int = 0
    violating_rounds: int = 0
    unexpected_errors: Counter[str] = field(default_factory=Counter)
    outcomes: Counter[str] = field(default_factory=Counter)
    examples: list[str] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return self.violating_rounds == 0 and not self.unexpected_errors


def race(n: int, fn: Callable[[int], Any]) -> list[Any]:
    barrier = threading.Barrier(n)

    def run(i: int) -> Any:
        barrier.wait()
        try:
            return fn(i)
        except EXPECTED as exc:
            return f"conflict:{type(exc).__name__}"
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(run, range(n)))


def svc_call(fn: Callable[[Any, DispatchService], Any]) -> Any:
    with SessionLocal() as s:
        return fn(s, DispatchService())


def seed(couriers: int = 0, queued: int = 0, spread: float = 0.001) -> None:
    with SessionLocal() as s:
        for i in range(couriers):
            s.add(Courier(id=f"c{i}", name=f"c{i}", lat=0.0, lon=spread * i))
        for i in range(queued):
            s.add(
                Order(
                    id=f"o{i}",
                    status=OrderStatus.QUEUED,
                    pickup_lat=0.0,
                    pickup_lon=0.0,
                    dropoff_lat=0.01,
                    dropoff_lon=0.01,
                )
            )
        s.commit()


def counts() -> str:
    with SessionLocal() as s:
        rows = s.execute(select(Order.status)).scalars().all()
    c = Counter(r.value for r in rows)
    return ",".join(f"{k}={c[k]}" for k in sorted(c))


# -- service-level scenarios -----------------------------------------------------
# Each returns (results of the racing calls, outcome label).


def d1_orders_one_courier() -> tuple[list[Any], str]:
    """8 orders created at once, 1 courier: exactly one assignment (D1)."""
    seed(couriers=1)
    res = race(8, lambda i: svc_call(lambda s, d: d.create_order(s, ORDER)[0].status.value))
    return res, counts()


def d1_try_assign_same_order() -> tuple[list[Any], str]:
    """Two dispatchers, one queued order, two couriers: one assignment (D1)."""
    seed(couriers=2, queued=1)
    res = race(
        2,
        lambda i: svc_call(lambda s, d: d.try_assign(s, s.get(Order, "o0"))),
    )
    return res, counts()


def d2_dispatch_vs_cancel() -> tuple[list[Any], str]:
    """Queue drain races a cancel: never an assigned-but-cancelled mix (D2)."""
    seed(couriers=1, queued=1)
    ops = [
        lambda: svc_call(lambda s, d: d.process_queue(s)),
        lambda: svc_call(lambda s, d: d.advance_order(s, "o0", OrderStatus.CANCELLED).status.value),
    ]
    res = race(2, lambda i: ops[i]())
    return res, counts()


def d3_deliver_vs_cancel() -> tuple[list[Any], str]:
    """Delivered vs cancelled on a picked-up order: one winner (D3)."""
    seed(couriers=1)
    svc_call(lambda s, d: d.create_order(s, ORDER))
    with SessionLocal() as s:
        oid = s.execute(select(Order.id)).scalar_one()
    svc_call(lambda s, d: d.advance_order(s, oid, OrderStatus.PICKED_UP))
    targets = [OrderStatus.DELIVERED, OrderStatus.CANCELLED]
    res = race(2, lambda i: svc_call(lambda s, d: d.advance_order(s, oid, targets[i]).status.value))
    return res, counts()


def d17_registrations_drain_queue() -> tuple[list[Any], str]:
    """5 queued orders, 5 couriers register at once: all 5 assigned (D17)."""
    seed(queued=5)
    res = race(
        5,
        lambda i: svc_call(
            lambda s, d: d.register_courier(s, CourierCreate(name=f"n{i}", lat=0.0, lon=0.0)).id
        ),
    )
    return res, counts()


def d18_offline_vs_assignment() -> tuple[list[Any], str]:
    """A courier goes offline while an order is being assigned (D18)."""
    seed(couriers=2, spread=0.03)
    ops = [
        lambda: svc_call(lambda s, d: d.update_courier(s, "c0", status=CourierStatus.OFFLINE).id),
        lambda: svc_call(lambda s, d: d.create_order(s, ORDER)[0].courier_id),
    ]
    res = race(2, lambda i: ops[i]())
    return res, counts()


def idempotency_same_key() -> tuple[list[Any], str]:
    """8 retries with one Idempotency-Key: one order."""
    seed(couriers=1)
    key = str(uuid.uuid4())
    res = race(8, lambda i: svc_call(lambda s, d: d.create_order(s, ORDER, key)[0].id))
    return res, f"distinct_orders={len({r for r in res if isinstance(r, str)})}"


def _busy_courier_with_tentative_orders(n: int) -> None:
    """'busy' carries 'held' and is about to free up beside n waiting orders,
    which the planned policy plans tentatively onto it (one) or leaves waiting;
    'far' is idle 7.7 km away."""
    with SessionLocal() as s:
        s.add(Courier(id="busy", name="b", lat=0.0, lon=0.0, status=CourierStatus.BUSY))
        s.add(Courier(id="far", name="f", lat=0.09, lon=0.0))
        s.flush()
        s.add(
            Order(
                id="held", status=OrderStatus.PICKED_UP, courier_id="busy",
                pickup_lat=0.0, pickup_lon=0.0, dropoff_lat=0.02, dropoff_lon=0.0,
            )
        )  # fmt: skip
        s.flush()
        courier = s.get(Courier, "busy")
        assert courier is not None
        courier.current_order_id = "held"
        s.commit()
    for _ in range(n):
        svc_call(lambda s, svc: svc.create_order(s, NEAR_BUSY))


NEAR_BUSY = OrderCreate(pickup_lat=0.021, pickup_lon=0.0, dropoff_lat=0.03, dropoff_lon=0.0)


def p1_deliver_vs_sweep_vs_registration() -> tuple[list[Any], str]:
    """The planned courier frees up (commits its tentative order) while sweeps
    re-plan and a new courier appears at the pickup."""
    _busy_courier_with_tentative_orders(3)

    def act(i: int) -> Any:
        if i == 0:
            return svc_call(lambda s, svc: svc.advance_order(s, "held", OrderStatus.DELIVERED))
        if i == 1:
            return svc_call(
                lambda s, svc: svc.register_courier(
                    s, CourierCreate(name="here", lat=0.021, lon=0.0)
                )
            )
        return svc_call(lambda s, svc: svc.sweep(s))

    res = race(5, act)
    svc_call(lambda s, svc: svc.sweep(s))
    return res, counts()


def p2_cancel_vs_commit_of_tentative() -> tuple[list[Any], str]:
    """A tentatively planned order is cancelled while its courier frees up."""
    _busy_courier_with_tentative_orders(1)
    with SessionLocal() as s:
        oid = s.execute(select(Order.id).where(Order.id != "held")).scalar_one()

    def act(i: int) -> Any:
        if i == 0:
            return svc_call(lambda s, svc: svc.advance_order(s, oid, OrderStatus.CANCELLED))
        if i == 1:
            return svc_call(lambda s, svc: svc.advance_order(s, "held", OrderStatus.DELIVERED))
        return svc_call(lambda s, svc: svc.sweep(s))

    res = race(4, act)
    svc_call(lambda s, svc: svc.sweep(s))
    return res, counts()


def p3_concurrent_orders_near_one_busy_courier() -> tuple[list[Any], str]:
    """Many orders race to be planned near one busy courier, then it frees up."""
    _busy_courier_with_tentative_orders(0)
    res = race(8, lambda i: svc_call(lambda s, svc: svc.create_order(s, NEAR_BUSY)))
    svc_call(lambda s, svc: svc.advance_order(s, "held", OrderStatus.DELIVERED))
    svc_call(lambda s, svc: svc.sweep(s))
    return res, counts()


PLANNED_SCENARIOS = (
    p1_deliver_vs_sweep_vs_registration,
    p2_cancel_vs_commit_of_tentative,
    p3_concurrent_orders_near_one_busy_courier,
)

SERVICE_SCENARIOS: dict[str, Callable[[], tuple[list[Any], str]]] = {
    f.__name__: f
    for f in (
        *PLANNED_SCENARIOS,
        d1_orders_one_courier,
        d1_try_assign_same_order,
        d2_dispatch_vs_cancel,
        d3_deliver_vs_cancel,
        d17_registrations_drain_queue,
        d18_offline_vs_assignment,
        idempotency_same_key,
    )
}


# -- HTTP scenarios (multi-process) ---------------------------------------------


def http_scenarios(base: str) -> dict[str, Callable[[], tuple[list[Any], str]]]:
    def post(path: str, body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
        with httpx.Client(base_url=base, timeout=30) as c:
            r = c.post(path, json=body, headers=headers or {})
        if r.status_code >= 500:
            raise RuntimeError(f"{path} -> {r.status_code} {r.text[:120]}")
        return r.status_code

    def h_d1() -> tuple[list[Any], str]:
        post("/couriers", {"name": "a", "lat": 0, "lon": 0})
        return race(8, lambda i: post("/orders", ORDER_JSON)), counts()

    def h_d17() -> tuple[list[Any], str]:
        for _ in range(5):
            post("/orders", ORDER_JSON)
        res = race(5, lambda i: post("/couriers", {"name": f"n{i}", "lat": 0, "lon": 0}))
        return res, counts()

    def h_idem() -> tuple[list[Any], str]:
        post("/couriers", {"name": "a", "lat": 0, "lon": 0})
        key = {"Idempotency-Key": str(uuid.uuid4())}
        res = race(8, lambda i: post("/orders", ORDER_JSON, key))
        return res, counts()

    return {
        "http_d1_orders_one_courier": h_d1,
        "http_d17_registrations": h_d17,
        "http_idempotency": h_idem,
    }


# -- runner ------------------------------------------------------------------------


def run(name: str, scenario: Callable[[], tuple[list[Any], str]], iterations: int) -> Result:
    result = Result(name)
    start = time.monotonic()
    for _ in range(iterations):
        wipe()
        results, outcome = scenario()
        result.rounds += 1
        result.outcomes[outcome] += 1
        for r in results:
            if isinstance(r, Exception):
                result.unexpected_errors[f"{type(r).__name__}: {str(r)[:100]}"] += 1
        with SessionLocal() as s:
            problems = check_invariants(s, quiescent=True)
        if problems:
            result.violating_rounds += 1
            if len(result.examples) < 3:
                result.examples.append("; ".join(problems[:3]))
    result.seconds = time.monotonic() - start
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--iterations", type=int, default=100)
    parser.add_argument("--only", nargs="*", help="scenario names to run")
    parser.add_argument("--http", action="store_true", help="race real uvicorn workers")
    parser.add_argument("--workers", type=int, default=4, help="uvicorn workers (--http)")
    parser.add_argument("--json", help="write results to this file")
    parser.add_argument(
        "--policy",
        help="dispatch policy for every scenario (DISPATCH_DISPATCH_POLICY), e.g. planned",
    )
    args = parser.parse_args(argv)
    if args.policy:
        import os

        from app.config import get_settings

        os.environ["DISPATCH_DISPATCH_POLICY"] = args.policy
        get_settings.cache_clear()

    reset_schema()
    results: list[Result] = []
    if args.http:
        from tools.audit._server import running_server

        extra = {"DISPATCH_DISPATCH_POLICY": args.policy} if args.policy else {}
        with running_server(child_env(URL, **extra), workers=args.workers) as server:
            scenarios = http_scenarios(server.url)
            for name, fn in scenarios.items():
                if args.only and name not in args.only:
                    continue
                results.append(run(name, fn, args.iterations))
    else:
        for name, fn in SERVICE_SCENARIOS.items():
            if args.only and name not in args.only:
                continue
            results.append(run(name, fn, args.iterations))

    failed = False
    for r in results:
        status = "OK  " if r.ok else "FAIL"
        failed |= not r.ok
        print(
            f"{status} {r.name}: {r.violating_rounds}/{r.rounds} rounds violated invariants, "
            f"{sum(r.unexpected_errors.values())} unexpected errors, {r.seconds:.1f}s"
        )
        for outcome, n in r.outcomes.most_common(4):
            print(f"       {n:>5} x {outcome}")
        for err, n in r.unexpected_errors.most_common(3):
            print(f"       ERROR {n} x {err}")
        for ex in r.examples:
            print(f"       e.g. {ex}")
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(
                [
                    {
                        "name": r.name,
                        "rounds": r.rounds,
                        "violating_rounds": r.violating_rounds,
                        "unexpected_errors": dict(r.unexpected_errors),
                        "outcomes": dict(r.outcomes),
                        "seconds": round(r.seconds, 2),
                    }
                    for r in results
                ],
                fh,
                indent=2,
            )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
