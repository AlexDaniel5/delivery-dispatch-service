"""Differential check: the service's planned pass == the modelled policy.

The simulator evaluates ``app.planner.plan_commitments`` on an in-memory view
of the fleet. The service builds that view from database rows: which couriers
are idle or busy, when busy ones will be free, readiness, promises, priority,
shift ends and existing tentative plans. Here random fleet states are written
to the real database, one full dispatch pass runs through the real service
(SQL, transactions, claims), and its outcome is compared with
``plan_commitments`` called directly on the same state by an independent
reference adapter. Agreement means simulated results for the planned policy
describe what the service decides, given the same inputs.

The fleet fits inside the assignment radius, so candidate search (shared with
the other policies and tested elsewhere) returns every courier.
"""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dispatch import DispatchService
from app.geo import eta_minutes, haversine_km
from app.models import Courier, Order
from app.planner import (
    CommitConfig,
    CourierPlanState,
    PlannerConfig,
    estimate_free,
    plan_commitments,
)
from app.routing import Limits, OrderSpec
from app.state_machine import CourierStatus, OrderStatus
from tests.conftest import _settings

T0 = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
NOW = T0.timestamp() / 60.0
SPEED = 30.0
SETTINGS = {
    "dispatch_policy": "planned",
    "courier_speed_kmh": SPEED,
    "assignment_radius_km": 50.0,
    "planned_candidates": 100,
    "planned_commit_slack_minutes": 3.0,
    "planned_lookahead_minutes": 12.0,
    "planned_max_hold_minutes": 15.0,
}


def travel(a: tuple[float, float], b: tuple[float, float]) -> float:
    return eta_minutes(haversine_km(a[0], a[1], b[0], b[1]), SPEED)


def minutes(dt: datetime | None) -> float | None:
    return None if dt is None else dt.timestamp() / 60.0


def point(rng: random.Random) -> tuple[float, float]:
    return (rng.uniform(0.0, 0.05), rng.uniform(0.0, 0.05))  # ~5.5 km square


def maybe(rng: random.Random, value: datetime) -> datetime | None:
    return value if rng.random() < 0.7 else None


def build(session: Session, rng: random.Random) -> None:
    n_idle, n_busy, n_wait = rng.randint(0, 5), rng.randint(0, 5), rng.randint(1, 10)
    ids = [f"c{i}" for i in range(n_idle + n_busy)]
    for i, cid in enumerate(ids):
        lat, lon = point(rng)
        until = None
        if rng.random() < 0.3:
            until = T0 + timedelta(minutes=rng.uniform(1, 40))
        session.add(
            Courier(
                id=cid, name=cid, lat=lat, lon=lon, location_updated_at=T0,
                available_until=until,
                status=CourierStatus.AVAILABLE if i < n_idle else CourierStatus.BUSY,
            )
        )  # fmt: skip
    session.flush()
    for cid in ids[n_idle:]:
        oid = f"h{cid}"
        session.add(
            Order(
                id=oid, courier_id=cid, created_at=T0 - timedelta(minutes=10),
                status=rng.choice([OrderStatus.ASSIGNED, OrderStatus.PICKED_UP]),
                pickup_lat=point(rng)[0], pickup_lon=point(rng)[1],
                dropoff_lat=point(rng)[0], dropoff_lon=point(rng)[1],
                ready_at=T0 + timedelta(minutes=rng.uniform(-5, 10)),
            )
        )  # fmt: skip
        session.flush()
        courier = session.get(Courier, cid)
        assert courier is not None
        courier.current_order_id = oid
    for i in range(n_wait):
        p, d = point(rng), point(rng)
        created = T0 - timedelta(minutes=rng.uniform(0, 30))
        session.add(
            Order(
                id=f"w{i:02d}", status=OrderStatus.QUEUED, created_at=created,
                pickup_lat=p[0], pickup_lon=p[1], dropoff_lat=d[0], dropoff_lon=d[1],
                ready_at=maybe(rng, created + timedelta(minutes=rng.uniform(0, 30))),
                deliver_by=maybe(rng, created + timedelta(minutes=rng.uniform(20, 60))),
                priority=1 if rng.random() < 0.2 else 0,
                planned_courier_id=rng.choice(ids) if ids and rng.random() < 0.3 else None,
            )
        )  # fmt: skip
    session.commit()


def spec(o: Order) -> OrderSpec:
    created = minutes(o.created_at)
    assert created is not None
    ready = minutes(o.ready_at)
    return OrderSpec(
        o.id, (o.pickup_lat, o.pickup_lon), (o.dropoff_lat, o.dropoff_lon), created,
        max(ready, created) if ready is not None else created,
        minutes(o.deliver_by), 3.0 if o.priority else 1.0,
    )  # fmt: skip


def reference(session: Session) -> dict[str, tuple[str, bool]]:
    """Expected outcome: order -> (courier, committed), from the model alone."""
    couriers = list(session.scalars(select(Courier)))
    orders = {o.id: o for o in session.scalars(select(Order))}
    waiting = sorted(
        (o for o in orders.values() if o.status == OrderStatus.QUEUED),
        key=lambda o: (o.created_at, o.id),
    )
    incumbent = {o.id: o.planned_courier_id for o in waiting if o.planned_courier_id}
    cfg = CommitConfig(
        planner=PlannerConfig(
            method="cost", limits=Limits(lateness_weight=2.0), pickup_service_min=2.0,
            dropoff_service_min=2.0, age_weight=0.25, switch_penalty_min=2.0,
        ),
        commit_slack_min=3.0, lookahead_min=12.0, max_hold_min=15.0,
    )  # fmt: skip
    # Courier state: idle couriers at their position; busy ones at the end
    # of their current order. Updated after each round's commitments, as the
    # service re-plans the rest with the committed couriers now busy.
    holding = {c.id: orders[c.current_order_id] for c in couriers if c.current_order_id}
    idle = {c.id for c in couriers if c.status == CourierStatus.AVAILABLE}
    outcome: dict[str, tuple[str, bool]] = {}
    remaining = list(waiting)
    for _round in range(4):
        states = []
        for c in couriers:
            until = minutes(c.available_until)
            if until is not None and until <= NOW:
                continue
            until = math.inf if until is None else until
            if c.id in idle:
                states.append(CourierPlanState(c.id, (c.lat, c.lon), NOW, True, until))
            else:
                h = spec(holding[c.id])
                picked = holding[c.id].status == OrderStatus.PICKED_UP
                free = estimate_free(
                    NOW, (c.lat, c.lon), h.pickup, h.dropoff, picked, h.ready_at, travel, 2.0, 2.0
                )
                states.append(CourierPlanState(c.id, h.dropoff, free, False, until))
        everyone = [s.id for s in states]
        decisions, _ = plan_commitments(
            states, [spec(o) for o in remaining], {},
            lambda _o, ids=everyone: ids, travel, cfg, now=NOW, incumbent=dict(incumbent),
        )  # fmt: skip
        won = []
        for d in decisions:
            outcome[d.order_id] = (d.courier_id, d.commit)
            if d.commit:
                won.append(d.order_id)
                idle.discard(d.courier_id)
                assigned = orders[d.order_id]
                assigned.status = OrderStatus.ASSIGNED  # in memory only (not committed)
                holding[d.courier_id] = assigned
        planned = {d.order_id for d in decisions}
        for o in remaining:
            if o.id not in planned:
                outcome.pop(o.id, None)
                incumbent.pop(o.id, None)
        # The next round's switch penalty protects this round's plan.
        incumbent.update({d.order_id: d.courier_id for d in decisions if not d.commit})
        remaining = [o for o in remaining if o.id not in won]
        if not remaining or not won:
            break
    session.rollback()
    return outcome


@pytest.mark.parametrize("seed", range(40))
def test_service_pass_matches_the_modelled_policy(session: Session, seed: int) -> None:
    build(session, random.Random(seed))
    expected = reference(session)
    svc = DispatchService(settings=_settings(**SETTINGS), clock=lambda: T0)
    svc.sweep(session)
    session.expire_all()
    got: dict[str, tuple[str, bool]] = {}
    for o in session.scalars(select(Order).where(Order.id.like("w%"))):
        if o.status == OrderStatus.ASSIGNED:
            assert o.courier_id is not None
            got[o.id] = (o.courier_id, True)
        elif o.planned_courier_id is not None:
            got[o.id] = (o.planned_courier_id, False)
    assert got == expected
