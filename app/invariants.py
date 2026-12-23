"""Consistency checks over couriers, orders and the event log.

Used by the concurrency tests, the audit race harness (``tools/audit/races``)
and available to operators (``python -m app.invariants``). Read-only.

``quiescent=True`` adds checks that only hold when no command is in flight:
no order is left ``pending``, and no waiting order could be served by an idle
courier within the assignment radius (the "fleet deadlock" of audit D17).
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.geo import haversine_km
from app.models import Courier, Order, OrderEvent
from app.state_machine import ACTIVE_STATES, DISPATCHABLE_STATES, CourierStatus, OrderStatus


def check_invariants(
    session: Session, *, quiescent: bool = False, settings: Settings | None = None
) -> list[str]:
    """Return human-readable violations (empty list = consistent)."""
    settings = settings or get_settings()
    problems: list[str] = []
    couriers = {c.id: c for c in session.execute(select(Courier)).scalars()}
    orders = {o.id: o for o in session.execute(select(Order)).scalars()}

    active_by_courier: Counter[str] = Counter()
    for o in orders.values():
        if o.status in ACTIVE_STATES:
            if o.courier_id is None:
                problems.append(f"order {o.id} is {o.status.value} without a courier")
                continue
            active_by_courier[o.courier_id] += 1
            c = couriers.get(o.courier_id)
            if c is None or c.status != CourierStatus.BUSY or c.current_order_id != o.id:
                state = None if c is None else (c.status.value, c.current_order_id)
                problems.append(
                    f"order {o.id} is {o.status.value} with courier {o.courier_id}, "
                    f"but that courier is {state}"
                )
        elif o.status in DISPATCHABLE_STATES and o.courier_id is not None:
            problems.append(f"order {o.id} is {o.status.value} but has courier {o.courier_id}")
        if o.planned_courier_id is not None and o.status not in DISPATCHABLE_STATES:
            problems.append(
                f"order {o.id} is {o.status.value} but still has a tentative plan "
                f"({o.planned_courier_id})"
            )

    for cid, n in active_by_courier.items():
        if n > 1:
            problems.append(f"courier {cid} has {n} active orders")

    for c in couriers.values():
        if c.status == CourierStatus.BUSY:
            held = orders.get(c.current_order_id) if c.current_order_id else None
            if held is None or held.status not in ACTIVE_STATES or held.courier_id != c.id:
                state = None if held is None else (held.status.value, held.courier_id)
                problems.append(
                    f"courier {c.id} is busy with {c.current_order_id}, but that order is {state}"
                )
        elif c.current_order_id is not None:
            problems.append(
                f"courier {c.id} is {c.status.value} but holds order {c.current_order_id}"
            )

    last_event = dict(
        session.execute(
            select(OrderEvent.order_id, OrderEvent.to_status).where(
                OrderEvent.id.in_(select(func.max(OrderEvent.id)).group_by(OrderEvent.order_id))
            )
        ).all()
    )
    for o in orders.values():
        logged = last_event.get(o.id)
        if logged is not None and logged != o.status.value:
            problems.append(f"order {o.id} is {o.status.value} but its last event says {logged}")

    if quiescent:
        for o in orders.values():
            if o.status == OrderStatus.PENDING:
                problems.append(f"order {o.id} left pending")
        idle = [c for c in couriers.values() if c.status == CourierStatus.AVAILABLE]
        for o in orders.values():
            if o.status not in DISPATCHABLE_STATES:
                continue
            # The planned policy may deliberately hold an order for a better
            # courier (a busy one finishing nearby, or until the food is
            # nearly ready). That is a decision, recorded as a tentative
            # plan, and bounded by planned_max_hold_minutes. An order with no
            # plan waiting beside an idle courier is still a deadlock.
            if settings.dispatch_policy == "planned" and o.planned_courier_id is not None:
                continue
            for c in idle:
                d = haversine_km(c.lat, c.lon, o.pickup_lat, o.pickup_lon)
                if d <= settings.assignment_radius_km:
                    problems.append(
                        f"order {o.id} waits while courier {c.id} is idle {d:.2f} km away"
                    )
                    break
    return problems


def check_invariants_snapshot(session: Session, **kwargs: Any) -> list[str]:
    """``check_invariants`` over one consistent snapshot.

    The checks read several tables in separate statements. Under READ
    COMMITTED a commit between two of them (an assignment, a delivery) looks
    like a violation on a live system, e.g. "pending but the last event says
    assigned" (tools/audit/scale FINDINGS 6). REPEATABLE READ on PostgreSQL
    makes every statement see the same snapshot; SQLite transactions are
    already serializable.
    """
    session.rollback()
    if session.get_bind().dialect.name == "postgresql":
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    try:
        return check_invariants(session, **kwargs)
    finally:
        session.rollback()


def main() -> int:
    from app.database import SessionLocal

    with SessionLocal() as session:
        problems = check_invariants_snapshot(session)
    for p in problems:
        print(p)
    print(f"{len(problems)} violation(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
