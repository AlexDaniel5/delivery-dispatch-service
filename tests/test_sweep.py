"""Integrity sweep (runs on every database; the concurrent variant is PG-only)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.dispatch import DispatchService
from app.invariants import check_invariants
from app.models import Courier, Order
from app.state_machine import CourierStatus, OrderStatus
from tests.conftest import add_courier, add_order


def test_sweep_releases_stranded_courier_and_redispatches(
    session: Session, service: DispatchService
) -> None:
    add_courier(session, courier_id="stuck", status=CourierStatus.BUSY)  # holds nothing
    add_order(session, order_id="waiting", status=OrderStatus.QUEUED)
    report = service.sweep(session)
    assert report.released_couriers == ["stuck"]
    assert report.assigned == 1
    session.expire_all()
    order = session.get(Order, "waiting")
    assert order is not None and (order.status, order.courier_id) == (OrderStatus.ASSIGNED, "stuck")
    assert check_invariants(session, quiescent=True, settings=service.settings) == []


def test_sweep_requeues_orphaned_assignment(session: Session, service: DispatchService) -> None:
    add_courier(session, courier_id="gone", status=CourierStatus.OFFLINE)
    add_order(session, order_id="orphan", status=OrderStatus.ASSIGNED, courier_id="gone")
    report = service.sweep(session)
    assert report.requeued_orders == ["orphan"]
    session.expire_all()
    order = session.get(Order, "orphan")
    assert order is not None and (order.status, order.courier_id) == (OrderStatus.QUEUED, None)


def test_sweep_only_reports_picked_up_orphans(session: Session, service: DispatchService) -> None:
    # The goods are with someone: re-dispatching would send a second courier.
    add_courier(session, courier_id="gone", status=CourierStatus.OFFLINE)
    add_courier(session, courier_id="free")
    add_order(session, order_id="lost", status=OrderStatus.PICKED_UP, courier_id="gone")
    report = service.sweep(session)
    assert report.needs_attention == ["lost"]
    assert report.requeued_orders == []
    session.expire_all()
    order = session.get(Order, "lost")
    assert order is not None and (order.status, order.courier_id) == (OrderStatus.PICKED_UP, "gone")
    free = session.get(Courier, "free")
    assert free is not None and free.status == CourierStatus.AVAILABLE


def test_sweep_on_consistent_state_changes_nothing(
    session: Session, service: DispatchService
) -> None:
    add_courier(session, courier_id="c1")
    add_order(session, order_id="o1", status=OrderStatus.ASSIGNED, courier_id="c1")
    session.query(Courier).filter_by(id="c1").update(
        {"status": CourierStatus.BUSY, "current_order_id": "o1"}
    )
    session.commit()
    report = service.sweep(session)
    assert (report.repaired, report.needs_attention, report.assigned) == (0, [], 0)
