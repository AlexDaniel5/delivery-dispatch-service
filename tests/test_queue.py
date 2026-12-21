"""Tests for queueing orders and draining the queue when couriers free up."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from app.dispatch import DispatchService
from app.models import Courier, utcnow
from app.schemas import OrderCreate
from app.state_machine import CourierStatus, OrderStatus
from tests.conftest import ServiceFactory, add_courier, add_order

NEAR = OrderCreate(pickup_lat=0.0, pickup_lon=0.0, dropoff_lat=0.01, dropoff_lon=0.01)


def test_order_queued_when_no_courier(session: Session, service: DispatchService) -> None:
    order, _ = service.create_order(session, NEAR)
    assert order.status == OrderStatus.QUEUED
    assert order.courier_id is None


def test_queued_order_assigned_when_courier_registered(
    session: Session, service: DispatchService
) -> None:
    order, _ = service.create_order(session, NEAR)
    assert order.status == OrderStatus.QUEUED

    add_courier(session, lat=0.0, lon=0.0)
    assigned = service.process_queue(session)
    assert assigned == 1

    session.refresh(order)
    assert order.status == OrderStatus.ASSIGNED
    assert order.courier_id == "c1"


def test_older_order_wins_when_equally_close(session: Session, service: DispatchService) -> None:
    now = utcnow()
    # Explicit timestamps; the older order has the *larger* id so an id
    # tiebreak can't produce the expected answer by accident.
    old = add_order(
        session, order_id="o-z", status=OrderStatus.QUEUED, created_at=now - timedelta(minutes=5)
    )
    new = add_order(session, order_id="o-a", status=OrderStatus.QUEUED, created_at=now)
    add_courier(session, lat=0.0, lon=0.0)
    assert service.process_queue(session) == 1
    session.refresh(old)
    session.refresh(new)
    assert (old.status, new.status) == (OrderStatus.ASSIGNED, OrderStatus.QUEUED)


@pytest.mark.parametrize(
    ("extra_km", "older_wins"),
    # cost = travel_min - 0.25 * age_min; 30 km/h -> 2 min per km. A 10 minute
    # head start is worth 2.5 min = 1.25 km of extra travel.
    [(0.5, True), (1.0, True), (2.0, False), (4.0, False)],
)
def test_cost_policy_trades_age_against_distance(
    session: Session, service: DispatchService, extra_km: float, older_wins: bool
) -> None:
    now = utcnow()
    km_per_deg = 111.195
    old = add_order(
        session,
        order_id="old",
        status=OrderStatus.QUEUED,
        pickup=(extra_km / km_per_deg, 0.0),
        created_at=now - timedelta(minutes=10),
    )
    new = add_order(session, order_id="new", status=OrderStatus.QUEUED, created_at=now)
    add_courier(session, lat=0.0, lon=0.0)
    service.process_queue(session)
    session.refresh(old)
    session.refresh(new)
    winner = old if older_wins else new
    assert winner.status == OrderStatus.ASSIGNED


def test_greedy_fifo_policy_is_strictly_oldest_first(
    session: Session, make_service: ServiceFactory
) -> None:
    svc = make_service(dispatch_policy="greedy_fifo")
    now = utcnow()
    old = add_order(
        session,
        order_id="old",
        status=OrderStatus.QUEUED,
        pickup=(4.0 / 111.195, 0.0),
        created_at=now - timedelta(seconds=1),
    )
    add_order(session, order_id="new", status=OrderStatus.QUEUED, created_at=now)
    add_courier(session, lat=0.0, lon=0.0)
    svc.process_queue(session)
    session.refresh(old)
    assert old.status == OrderStatus.ASSIGNED


def test_process_queue_assigns_multiple(session: Session, service: DispatchService) -> None:
    o1, _ = service.create_order(session, NEAR)
    o2, _ = service.create_order(session, NEAR)
    add_courier(session, courier_id="c1", lat=0.0, lon=0.0)
    add_courier(session, courier_id="c2", lat=0.0, lon=0.0)

    assigned = service.process_queue(session)
    assert assigned == 2
    session.refresh(o1)
    session.refresh(o2)
    assert o1.status == OrderStatus.ASSIGNED
    assert o2.status == OrderStatus.ASSIGNED
    assert {o1.courier_id, o2.courier_id} == {"c1", "c2"}


def test_process_queue_stops_when_no_couriers(session: Session, service: DispatchService) -> None:
    service.create_order(session, NEAR)
    service.create_order(session, NEAR)
    add_courier(session, lat=0.0, lon=0.0)
    assigned = service.process_queue(session)
    assert assigned == 1  # only one courier available


def test_delivery_frees_courier_and_assigns_queued(
    session: Session, service: DispatchService
) -> None:
    add_courier(session, lat=0.0, lon=0.0)
    first, _ = service.create_order(session, NEAR)
    assert first.status == OrderStatus.ASSIGNED

    second, _ = service.create_order(session, NEAR)
    assert second.status == OrderStatus.QUEUED

    # Deliver the first order; the freed courier should pick up the queued one.
    service.advance_order(session, first, OrderStatus.PICKED_UP)
    service.advance_order(session, first, OrderStatus.DELIVERED)

    session.refresh(second)
    assert second.status == OrderStatus.ASSIGNED
    assert second.courier_id == "c1"


def test_cancel_assigned_order_frees_courier(session: Session, service: DispatchService) -> None:
    add_courier(session, lat=0.0, lon=0.0)
    first, _ = service.create_order(session, NEAR)
    second, _ = service.create_order(session, NEAR)
    assert second.status == OrderStatus.QUEUED

    service.advance_order(session, first, OrderStatus.CANCELLED)

    session.refresh(second)
    assert second.status == OrderStatus.ASSIGNED


def test_released_courier_becomes_available(session: Session, service: DispatchService) -> None:
    courier = add_courier(session, lat=0.0, lon=0.0)
    order, _ = service.create_order(session, NEAR)
    service.advance_order(session, order, OrderStatus.CANCELLED)
    freed = session.get(Courier, courier.id)
    assert freed is not None
    assert freed.status == CourierStatus.AVAILABLE
    assert freed.current_order_id is None


def test_process_queue_no_op_when_empty(session: Session, service: DispatchService) -> None:
    add_courier(session, lat=0.0, lon=0.0)
    assert service.process_queue(session) == 0


def test_delivery_far_away_assigns_order_near_the_dropoff(
    session: Session, service: DispatchService
) -> None:
    # The courier ends up at the drop-off, 20 km from where it started. The
    # queued order is only in range of the drop-off, so the post-delivery
    # dispatch pass must search around the courier's *new* position.
    add_courier(session, lat=0.0, lon=0.0)
    far = OrderCreate(pickup_lat=0.0, pickup_lon=0.0, dropoff_lat=0.18, dropoff_lon=0.0)
    first, _ = service.create_order(session, far)
    there = OrderCreate(pickup_lat=0.18, pickup_lon=0.0, dropoff_lat=0.19, dropoff_lon=0.0)
    second, _ = service.create_order(session, there)
    assert second.status == OrderStatus.QUEUED

    service.advance_order(session, first, OrderStatus.PICKED_UP)
    service.advance_order(session, first, OrderStatus.DELIVERED)

    session.refresh(second)
    assert (second.status, second.courier_id) == (OrderStatus.ASSIGNED, "c1")


def test_local_pass_leaves_orders_out_of_range_queued(
    session: Session, service: DispatchService
) -> None:
    # A courier registering at one end of the map must not be offered (or
    # disturb) a queued order 50 km away; a later courier near it gets it.
    there = OrderCreate(pickup_lat=0.45, pickup_lon=0.0, dropoff_lat=0.46, dropoff_lon=0.0)
    order, _ = service.create_order(session, there)
    add_courier(session, lat=0.0, lon=0.0)
    service.process_queue(session, near=(0.0, 0.0))
    session.refresh(order)
    assert order.status == OrderStatus.QUEUED
    service.process_queue(session, near=(0.45, 0.0))  # nobody there yet
    session.refresh(order)
    assert order.status == OrderStatus.QUEUED
    add_courier(session, courier_id="c2", lat=0.44, lon=0.0)
    service.process_queue(session, near=(0.44, 0.0))
    session.refresh(order)
    assert (order.status, order.courier_id) == (OrderStatus.ASSIGNED, "c2")
