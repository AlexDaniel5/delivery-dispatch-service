"""Consistency checks over couriers, orders and the event log.

Used by the concurrency tests, the audit race harness (``tools/audit/races``)
and available to operators (``python -m app.invariants``). Read-only.

``quiescent=True`` adds checks that only hold when no command is in flight:
no order is left ``pending``, and no waiting order could be served by an idle
courier within the assignment radius (the "fleet deadlock" of audit D17).
"""

from __future__ import annotations

from collections import Counter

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
            for c in idle:
                d = haversine_km(c.lat, c.lon, o.pickup_lat, o.pickup_lon)
                if d <= settings.assignment_radius_km:
                    problems.append(
                        f"order {o.id} waits while courier {c.id} is idle {d:.2f} km away"
                    )
                    break
    return problems


def main() -> int:
    from app.database import SessionLocal

    with SessionLocal() as session:
        problems = check_invariants(session)
    for p in problems:
        print(p)
    print(f"{len(problems)} violation(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
