"""The ``planned`` dispatch policy in the service: plan, then commit late (R1).

Geometry: at the equator 0.01 degrees is 1.11 km, 2.2 minutes at 30 km/h.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dispatch import DispatchService
from app.models import Courier, Order
from app.schemas import CourierCreate, OrderCreate
from app.state_machine import CourierStatus, OrderStatus
from tests.conftest import _settings, add_courier, add_order
from tests.test_timing import T0, Clock

PICKUP = (0.021, 0.0)
NEW = OrderCreate(pickup_lat=0.021, pickup_lon=0.0, dropoff_lat=0.03, dropoff_lon=0.0)


def planned(clock: Clock, **overrides: object) -> DispatchService:
    return DispatchService(settings=_settings(dispatch_policy="planned", **overrides), clock=clock)


def busy_near(session: Session) -> None:
    """Courier 'busy' at (0, 0) carrying 'held' to (0.02, 0): free in ~6.5 min,
    0.1 km from PICKUP. Courier 'far' idle 7.7 km from PICKUP (15 min)."""
    add_courier(session, courier_id="busy", lat=0.0, lon=0.0, status=CourierStatus.BUSY)
    add_order(
        session,
        order_id="held",
        status=OrderStatus.PICKED_UP,
        pickup=(0.0, 0.0),
        dropoff=(0.02, 0.0),
        courier_id="busy",
        created_at=T0,
    )
    courier = session.get(Courier, "busy")
    assert courier is not None
    courier.current_order_id = "held"
    session.commit()
    add_courier(session, courier_id="far", lat=0.09, lon=0.0)


def test_waits_for_a_courier_finishing_nearby_instead_of_sending_a_far_one(
    session: Session,
) -> None:
    clock = Clock()
    svc = planned(clock)
    busy_near(session)
    order, _ = svc.create_order(session, NEW)
    assert order.status == OrderStatus.QUEUED and order.courier_id is None
    assert order.planned_courier_id == "busy"
    assert order.estimated_delivery_at is not None
    # Free at ~6.5 min, +0.2 to the pickup, 2 service, 2.0 ride, 2 service.
    assert 11.5 < (order.estimated_delivery_at - T0).total_seconds() / 60 < 13.5
    far = session.get(Courier, "far")
    assert far is not None and far.status == CourierStatus.AVAILABLE  # not committed

    clock.advance(7)
    svc.advance_order(session, "held", OrderStatus.DELIVERED)
    session.refresh(order)
    assert (order.status, order.courier_id) == (OrderStatus.ASSIGNED, "busy")
    assert order.planned_courier_id is None


def test_the_current_policy_sends_the_far_idle_courier(session: Session) -> None:
    """Baseline: the same situation under ``cost`` (the default)."""
    busy_near(session)
    svc = DispatchService(settings=_settings(), clock=Clock())
    order, _ = svc.create_order(session, NEW)
    assert (order.status, order.courier_id) == (OrderStatus.ASSIGNED, "far")


def test_a_better_courier_appearing_takes_over_the_tentative_plan(session: Session) -> None:
    clock = Clock()
    svc = planned(clock)
    busy_near(session)
    order, _ = svc.create_order(session, NEW)
    assert order.planned_courier_id == "busy"
    svc.register_courier(session, CourierCreate(name="here", lat=PICKUP[0], lon=PICKUP[1]))
    session.refresh(order)
    assert order.status == OrderStatus.ASSIGNED
    assert order.courier_id not in ("busy", "far") and order.planned_courier_id is None


@pytest.mark.parametrize(
    ("overrides", "keeps"),
    [({}, True), ({"planned_max_hold_minutes": 1000}, False)],
    ids=["guarded", "unguarded"],
)
def test_an_order_waiting_long_keeps_its_courier_against_newer_orders(
    session: Session, overrides: dict[str, object], keeps: bool
) -> None:
    clock = Clock()
    svc = planned(clock, **overrides)
    busy_near(session)
    far = session.get(Courier, "far")
    assert far is not None
    session.delete(far)  # only the busy courier: the orders compete for it
    session.commit()
    # Its promise passes while it waits: lateness makes it the most expensive
    # order, so cost alone would keep serving newer ones first.
    old, _ = svc.create_order(
        session, OrderCreate(**{**NEW.model_dump(), "deliver_within_minutes": 10})
    )
    assert old.planned_courier_id == "busy"
    clock.advance(60)  # the busy courier is still on its delivery
    svc.create_order(session, NEW)  # newer and cheaper for the same courier
    svc.sweep(session)
    session.refresh(old)
    # Guarded: 40 min past the 20-min hold earns 120 min of credit.
    assert (old.planned_courier_id == "busy") is keeps


def test_couriers_beyond_the_lookahead_are_not_waited_for(session: Session) -> None:
    svc = planned(Clock(), planned_lookahead_minutes=3)
    busy_near(session)
    order, _ = svc.create_order(session, NEW)
    assert (order.status, order.courier_id) == (OrderStatus.ASSIGNED, "far")


def test_no_pickup_is_planned_after_a_couriers_shift_ends(session: Session) -> None:
    clock = Clock()
    svc = planned(clock)
    add_courier(session, courier_id="leaving", lat=0.09, lon=0.0)
    courier = session.get(Courier, "leaving")
    assert courier is not None
    courier.available_until = T0 + timedelta(minutes=5)  # 15 min from the pickup
    session.commit()
    order, _ = svc.create_order(session, NEW)
    assert order.status == OrderStatus.QUEUED and order.planned_courier_id is None
    add_courier(session, courier_id="staying", lat=0.09, lon=0.0)
    svc.sweep(session)
    session.refresh(order)
    assert order.courier_id == "staying"


def test_commit_slack_keeps_an_idle_courier_free_until_the_food_is_nearly_ready(
    session: Session,
) -> None:
    clock = Clock()
    svc = planned(clock, planned_commit_slack_minutes=3)
    add_courier(session, courier_id="near", lat=0.026, lon=0.0)  # 0.55 km, 1.1 min
    order, _ = svc.create_order(session, NEW.model_copy(update={"prep_minutes": 30.0}))
    assert order.status == OrderStatus.QUEUED and order.planned_courier_id == "near"
    near = session.get(Courier, "near")
    assert near is not None and near.status == CourierStatus.AVAILABLE
    clock.advance(20)
    svc.sweep(session)
    session.refresh(order)
    assert order.status == OrderStatus.QUEUED  # would arrive 9 min early
    clock.advance(6)  # arrives at 27.1 >= 30 - 3
    svc.sweep(session)
    session.refresh(order)
    assert (order.status, order.courier_id) == (OrderStatus.ASSIGNED, "near")


def test_cancelling_clears_a_tentative_plan(session: Session) -> None:
    svc = planned(Clock())
    busy_near(session)
    order, _ = svc.create_order(session, NEW)
    assert order.planned_courier_id == "busy"
    svc.advance_order(session, order, OrderStatus.CANCELLED)
    session.refresh(order)
    assert order.planned_courier_id is None


def test_tentative_plans_never_touch_the_courier_row(session: Session) -> None:
    """Invariants: a busy courier's current order is unchanged by plans, and
    no courier holds two active orders."""
    clock = Clock()
    svc = planned(clock)
    busy_near(session)
    for _ in range(3):
        svc.create_order(session, NEW)
    busy = session.get(Courier, "busy")
    assert busy is not None
    session.refresh(busy)
    assert (busy.status, busy.current_order_id) == (CourierStatus.BUSY, "held")
    planned_on_busy = session.scalars(
        select(Order.id).where(Order.planned_courier_id == "busy")
    ).all()
    assert len(planned_on_busy) == 1  # capacity 1: one next order per courier


def test_invariants_accept_deliberate_holds_but_still_catch_deadlocks(session: Session) -> None:
    from app.invariants import check_invariants

    settings = _settings(dispatch_policy="planned")
    svc = DispatchService(settings=settings, clock=Clock())
    busy_near(session)
    order, _ = svc.create_order(session, NEW)
    assert order.planned_courier_id == "busy"
    assert check_invariants(session, quiescent=True, settings=settings) == []
    # Without a plan, waiting beside an idle courier in range is a deadlock.
    order.planned_courier_id = None
    session.commit()
    problems = check_invariants(session, quiescent=True, settings=settings)
    assert any("waits while courier far is idle" in p for p in problems)
    # The exemption is for the planned policy only.
    order.planned_courier_id = "busy"
    session.commit()
    assert check_invariants(session, quiescent=True, settings=_settings()) != []
    # A finished order must not keep a plan.
    order.status = OrderStatus.CANCELLED
    session.commit()
    problems = check_invariants(session, settings=settings)
    assert any("still has a tentative plan" in p for p in problems)
