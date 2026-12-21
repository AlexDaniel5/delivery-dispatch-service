"""Tests for the no-double-assignment guarantee (conditional UPDATE)."""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.dispatch import DispatchService
from app.models import Courier, Order
from app.schemas import OrderCreate
from app.state_machine import CourierStatus, OrderStatus
from tests.conftest import ServiceFactory, add_courier, add_order

NEAR = OrderCreate(pickup_lat=0.0, pickup_lon=0.0, dropoff_lat=0.01, dropoff_lon=0.01)


def test_single_courier_two_orders_one_assigned(session: Session, service: DispatchService) -> None:
    add_courier(session, lat=0.0, lon=0.0)
    first, _ = service.create_order(session, NEAR)
    second, _ = service.create_order(session, NEAR)

    statuses = {first.status, second.status}
    assert statuses == {OrderStatus.ASSIGNED, OrderStatus.QUEUED}


def test_try_assign_twice_second_is_noop(session: Session, service: DispatchService) -> None:
    add_courier(session, lat=0.0, lon=0.0)
    o1 = add_order(session, order_id="o1")
    o2 = add_order(session, order_id="o2")

    assert service.try_assign(session, o1) is True
    # Courier now busy; the second order cannot claim it.
    assert service.try_assign(session, o2) is False

    session.refresh(o2)
    assert o2.status == OrderStatus.PENDING
    assert o2.courier_id is None


def test_courier_never_holds_two_orders(session: Session, service: DispatchService) -> None:
    add_courier(session, lat=0.0, lon=0.0)
    service.create_order(session, NEAR)
    service.create_order(session, NEAR)

    # Exactly one order references the courier.
    holders = session.query(Order).filter(Order.courier_id == "c1").count()
    assert holders == 1


def test_conditional_update_guard_is_status_based(
    session: Session, service: DispatchService
) -> None:
    # Pre-mark the courier busy; assignment must not override it.
    add_courier(session, lat=0.0, lon=0.0, status=CourierStatus.BUSY)
    order = add_order(session)
    assert service.try_assign(session, order) is False


def test_concurrent_assignment_single_courier() -> None:
    """Two threads dispatching two orders against one courier.

    The conditional UPDATE must ensure exactly one order is assigned and the
    courier is never double-booked.
    """
    setup = SessionLocal()
    try:
        add_courier(setup, courier_id="solo", lat=0.0, lon=0.0)
        add_order(setup, order_id="oa")
        add_order(setup, order_id="ob")
    finally:
        setup.close()

    barrier = threading.Barrier(2)
    outcomes: dict[str, bool] = {}
    errors: list[Exception] = []
    lock = threading.Lock()

    def worker(order_id: str) -> None:
        svc = DispatchService()
        db = SessionLocal()
        try:
            order = db.get(Order, order_id)
            assert order is not None
            barrier.wait()
            assigned = svc.try_assign(db, order)
            with lock:
                outcomes[order_id] = assigned
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            db.close()

    threads = [
        threading.Thread(target=worker, args=("oa",)),
        threading.Thread(target=worker, args=("ob",)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    # Exactly one assignment succeeded.
    assert sum(outcomes.values()) == 1

    verify = SessionLocal()
    try:
        courier = verify.get(Courier, "solo")
        assert courier is not None
        assert courier.status == CourierStatus.BUSY
        assigned_orders = verify.query(Order).filter(Order.courier_id == "solo").count()
        assert assigned_orders == 1
    finally:
        verify.close()


def test_many_orders_one_courier_only_one_assigned(
    session: Session, service: DispatchService
) -> None:
    add_courier(session, lat=0.0, lon=0.0)
    for _ in range(10):
        service.create_order(session, NEAR)
    assigned = session.query(Order).filter(Order.status == OrderStatus.ASSIGNED).count()
    queued = session.query(Order).filter(Order.status == OrderStatus.QUEUED).count()
    assert assigned == 1
    assert queued == 9


def _flip_courier_after_planning(
    monkeypatch: pytest.MonkeyPatch, service: DispatchService, courier_id: str, **values: object
) -> None:
    """Make ``courier_id`` change between planning and claiming, exactly once.

    Deterministically reproduces a concurrent PATCH landing between the
    dispatcher's snapshot and its guarded UPDATE.
    """
    original = DispatchService._free_couriers
    fired = []

    def wrapped(self: DispatchService, session: Session, orders: list[Order]) -> object:
        found = original(self, session, orders)
        if not fired:
            fired.append(True)
            session.execute(update(Courier).where(Courier.id == courier_id).values(**values))
        return found

    monkeypatch.setattr(DispatchService, "_free_couriers", wrapped)


def test_lost_claim_replans_with_other_courier(
    session: Session, service: DispatchService, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_courier(session, courier_id="near", lat=0.0, lon=0.0)
    add_courier(session, courier_id="far", lat=0.0, lon=0.05)
    _flip_courier_after_planning(monkeypatch, service, "near", status=CourierStatus.OFFLINE)
    order, _ = service.create_order(session, NEAR)
    # The claim on "near" fails its guard; the order must not be queued while
    # "far" is idle in range.
    assert (order.status, order.courier_id) == (OrderStatus.ASSIGNED, "far")
    near = session.get(Courier, "near")
    assert near is not None and near.status == CourierStatus.OFFLINE


def test_lost_claim_without_alternative_queues(
    session: Session, service: DispatchService, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_courier(session, courier_id="only", lat=0.0, lon=0.0)
    _flip_courier_after_planning(monkeypatch, service, "only", status=CourierStatus.OFFLINE)
    order, _ = service.create_order(session, NEAR)
    assert (order.status, order.courier_id) == (OrderStatus.QUEUED, None)


def test_try_assign_on_assigned_order_is_noop(session: Session, service: DispatchService) -> None:
    add_courier(session, courier_id="c1", lat=0.0, lon=0.0)
    add_courier(session, courier_id="c2", lat=0.0, lon=0.0)
    order, _ = service.create_order(session, NEAR)
    first = order.courier_id
    assert service.try_assign(session, order) is False
    session.refresh(order)
    assert order.courier_id == first
    other = session.get(Courier, "c2" if first == "c1" else "c1")
    assert other is not None and other.status == CourierStatus.AVAILABLE


@pytest.mark.parametrize("policy", ["cost", "matching", "greedy_fifo"])
def test_dense_backlog_is_fully_drained(
    session: Session, make_service: ServiceFactory, policy: str
) -> None:
    # 40 orders at one spot and 40 idle couriers around it: each order's
    # nearest-25 candidate list overlaps, so a single capped planning round
    # can't serve everyone. Nobody may be left waiting next to an idle courier.
    svc = make_service(dispatch_policy=policy)
    for i in range(40):
        add_order(session, order_id=f"o{i:02}", status=OrderStatus.QUEUED)
        add_courier(session, courier_id=f"c{i:02}", lat=0.0, lon=0.0002 * i)
    assert svc.process_queue(session) == 40
    from app.invariants import check_invariants

    session.expire_all()
    assert check_invariants(session, quiescent=True, settings=svc.settings) == []


def test_large_fleet_uses_spatial_candidates(session: Session, service: DispatchService) -> None:
    # Many couriers spread far and wide, one nearby: the per-order spatial
    # query must find the nearby one (and only consider couriers in range).
    for i in range(300):
        add_courier(session, courier_id=f"far{i:03}", lat=1.0 + 0.01 * i, lon=1.0)
    add_courier(session, courier_id="near", lat=0.0, lon=0.001)
    order, _ = service.create_order(session, NEAR)
    assert order.courier_id == "near"


def test_assignment_across_antimeridian(session: Session, service: DispatchService) -> None:
    add_courier(session, courier_id="east", lat=0.0, lon=-179.995)
    order, _ = service.create_order(
        session, OrderCreate(pickup_lat=0.0, pickup_lon=179.995, dropoff_lat=0.0, dropoff_lon=179.9)
    )
    assert order.courier_id == "east"
    assert order.distance_km is not None and order.distance_km < 2


def test_high_latitude_assignment(session: Session, service: DispatchService) -> None:
    add_courier(session, courier_id="arctic", lat=78.22, lon=15.70)
    order, _ = service.create_order(
        session, OrderCreate(pickup_lat=78.22, pickup_lon=15.60, dropoff_lat=78.2, dropoff_lon=15.6)
    )
    assert order.courier_id == "arctic"  # ~2.3 km away at 78 degrees N


def test_order_cancelled_between_plan_and_claim(
    session: Session, service: DispatchService, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A concurrent cancel lands after the dispatcher's snapshot: the guarded
    # order UPDATE must not resurrect it as "assigned" (D2).
    add_courier(session, courier_id="c1", lat=0.0, lon=0.0)
    add_order(session, order_id="o1", status=OrderStatus.QUEUED)
    original = DispatchService._free_couriers

    def cancel_then_plan(self: DispatchService, s: Session, orders: list[Order]) -> object:
        found = original(self, s, orders)
        s.execute(update(Order).where(Order.id == "o1").values(status=OrderStatus.CANCELLED))
        return found

    monkeypatch.setattr(DispatchService, "_free_couriers", cancel_then_plan)
    assert service.process_queue(session) == 0
    session.expire_all()
    order = session.get(Order, "o1")
    courier = session.get(Courier, "c1")
    assert order is not None and (order.status, order.courier_id) == (OrderStatus.CANCELLED, None)
    assert courier is not None and courier.status == CourierStatus.AVAILABLE


@pytest.mark.parametrize("spread_deg", [0.005, 0.03, 0.12])  # dense / medium / sparse
def test_ring_search_matches_brute_force(session: Session, spread_deg: float) -> None:
    # The expanding search must return exactly the k nearest within the radius
    # that a single full-radius query would.
    import math
    import random

    from app.dispatch import _PER_ORDER_CANDIDATES, DispatchService

    rng = random.Random(int(spread_deg * 1000))
    lat0, lon0 = 52.5, 13.4
    for i in range(400):
        add_courier(
            session,
            courier_id=f"c{i:03}",
            lat=lat0 + rng.uniform(-spread_deg, spread_deg),
            lon=lon0 + rng.uniform(-spread_deg, spread_deg) * 1.6,
        )
    svc = DispatchService()
    filters = svc._courier_filters()
    radius = 10.0
    for _ in range(10):
        lat, lon = lat0 + rng.uniform(-0.02, 0.02), lon0 + rng.uniform(-0.03, 0.03)
        got = [r.id for r in svc._nearest_couriers(session, filters, lat, lon, radius)]
        cos_lat = math.cos(math.radians(lat))
        dlat = radius / 111.195
        dlon = radius / (111.195 * cos_lat)
        inbox = [
            c
            for c in session.query(Courier).all()
            if abs(c.lat - lat) <= dlat and abs(c.lon - lon) <= dlon
        ]
        inbox.sort(key=lambda c: ((c.lat - lat) ** 2 + ((c.lon - lon) * cos_lat) ** 2, c.id))
        assert got == [c.id for c in inbox[:_PER_ORDER_CANDIDATES]]
