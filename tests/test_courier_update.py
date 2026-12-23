"""Tests for courier location and availability updates."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.dispatch import CourierBusyError, DispatchService
from app.schemas import OrderCreate
from app.state_machine import CourierStatus, OrderStatus
from tests.conftest import ServiceFactory, add_courier

NEAR = OrderCreate(pickup_lat=0.0, pickup_lon=0.0, dropoff_lat=0.01, dropoff_lon=0.01)
COURIER = {"name": "Alice", "lat": 0.0, "lon": 0.0}
ORDER = {"pickup_lat": 0.0, "pickup_lon": 0.0, "dropoff_lat": 0.01, "dropoff_lon": 0.01}


# -- service level ---------------------------------------------------------


def test_going_offline_then_online_drains_queue(session: Session, service: DispatchService) -> None:
    courier = add_courier(session, lat=0.0, lon=0.0, status=CourierStatus.OFFLINE)
    order, _ = service.create_order(session, NEAR)
    assert order.status == OrderStatus.QUEUED

    service.update_courier(session, courier, status=CourierStatus.AVAILABLE)
    session.refresh(order)
    assert order.status == OrderStatus.ASSIGNED


def test_moving_into_range_drains_queue(session: Session, make_service: ServiceFactory) -> None:
    svc = make_service(radius_km=2.0)
    courier = add_courier(session, lat=0.2, lon=0.2)  # ~31 km away, out of range
    order, _ = svc.create_order(session, NEAR)
    assert order.status == OrderStatus.QUEUED

    svc.update_courier(session, courier, lat=0.0, lon=0.0)  # now at pickup
    session.refresh(order)
    assert order.status == OrderStatus.ASSIGNED


def test_set_offline(session: Session, service: DispatchService) -> None:
    courier = add_courier(session, lat=0.0, lon=0.0)
    service.update_courier(session, courier, status=CourierStatus.OFFLINE)
    assert courier.status == CourierStatus.OFFLINE


def test_offline_after_pickup_raises(session: Session, service: DispatchService) -> None:
    courier = add_courier(session, lat=0.0, lon=0.0)
    order, _ = service.create_order(session, NEAR)
    service.advance_order(session, order, OrderStatus.PICKED_UP)
    with pytest.raises(CourierBusyError):
        service.update_courier(session, courier, status=CourierStatus.OFFLINE)
    session.refresh(courier)
    assert courier.status == CourierStatus.BUSY
    assert courier.current_order_id == order.id


def test_busy_courier_cannot_set_available(session: Session, service: DispatchService) -> None:
    courier = add_courier(session, lat=0.0, lon=0.0)
    service.create_order(session, NEAR)
    with pytest.raises(CourierBusyError):
        service.update_courier(session, courier, status=CourierStatus.AVAILABLE)


def test_offline_before_pickup_requeues_order(session: Session, service: DispatchService) -> None:
    # Previously a courier who couldn't go offline before pickup was stuck
    # (audit D18); now the order returns to the queue and is re-dispatched.
    c1 = add_courier(session, courier_id="c1", lat=0.0, lon=0.0)
    order, _ = service.create_order(session, NEAR)
    assert order.courier_id == "c1"
    service.update_courier(session, c1, status=CourierStatus.OFFLINE)
    session.refresh(order)
    assert order.status == OrderStatus.QUEUED
    assert order.courier_id is None
    session.refresh(c1)
    assert (c1.status, c1.current_order_id) == (CourierStatus.OFFLINE, None)

    add_courier(session, courier_id="c2", lat=0.0, lon=0.01)
    service.process_queue(session)
    session.refresh(order)
    assert (order.status, order.courier_id) == (OrderStatus.ASSIGNED, "c2")


def test_offline_requeue_reassigns_immediately(session: Session, service: DispatchService) -> None:
    c1 = add_courier(session, courier_id="c1", lat=0.0, lon=0.0)
    order, _ = service.create_order(session, NEAR)
    add_courier(session, courier_id="c2", lat=0.0, lon=0.01)
    service.update_courier(session, c1, status=CourierStatus.OFFLINE)
    session.refresh(order)
    assert (order.status, order.courier_id) == (OrderStatus.ASSIGNED, "c2")


def test_location_update_while_offline_rejected(session: Session, service: DispatchService) -> None:
    from app.dispatch import LocationWhileOfflineError

    courier = add_courier(session, lat=0.0, lon=0.0, status=CourierStatus.OFFLINE)
    with pytest.raises(LocationWhileOfflineError):
        service.update_courier(session, courier, lat=1.0, lon=1.0)
    session.refresh(courier)
    assert (courier.lat, courier.lon) == (0.0, 0.0)


def test_location_with_going_online_accepted(session: Session, service: DispatchService) -> None:
    courier = add_courier(session, lat=0.0, lon=0.0, status=CourierStatus.OFFLINE)
    updated = service.update_courier(
        session, courier, lat=1.0, lon=1.0, status=CourierStatus.AVAILABLE
    )
    assert (updated.lat, updated.lon, updated.status) == (1.0, 1.0, CourierStatus.AVAILABLE)


def test_lat_without_lon_rejected(session: Session, service: DispatchService) -> None:
    courier = add_courier(session, lat=0.0, lon=0.0)
    with pytest.raises(ValueError):
        service.update_courier(session, courier, lat=1.0)


def test_move_busy_courier_location_allowed(session: Session, service: DispatchService) -> None:
    courier = add_courier(session, lat=0.0, lon=0.0)
    service.create_order(session, NEAR)
    session.refresh(courier)
    updated = service.update_courier(session, courier, lat=1.0, lon=1.0)
    assert updated.lat == 1.0
    assert updated.status == CourierStatus.BUSY


def test_invalid_status_value_rejected(session: Session, service: DispatchService) -> None:
    courier = add_courier(session, lat=0.0, lon=0.0)
    with pytest.raises(ValueError):
        service.update_courier(session, courier, status=CourierStatus.BUSY)


# -- API level -------------------------------------------------------------


def test_patch_courier_location(client: TestClient) -> None:
    courier = client.post("/couriers", json=COURIER).json()
    resp = client.patch(f"/couriers/{courier['id']}", json={"lat": 5.0, "lon": 6.0})
    assert resp.status_code == 200
    body = resp.json()
    assert body["lat"] == 5.0
    assert body["lon"] == 6.0


def test_patch_courier_offline(client: TestClient) -> None:
    courier = client.post("/couriers", json=COURIER).json()
    resp = client.patch(f"/couriers/{courier['id']}", json={"status": "offline"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "offline"


def test_patch_coming_online_assigns_queued_order(client: TestClient) -> None:
    courier = client.post("/couriers", json=COURIER).json()
    client.patch(f"/couriers/{courier['id']}", json={"status": "offline"})
    order = client.post("/orders", json=ORDER).json()
    assert order["status"] == "queued"

    client.patch(f"/couriers/{courier['id']}", json={"status": "available"})
    refreshed = client.get(f"/orders/{order['id']}").json()
    assert refreshed["status"] == "assigned"


def test_patch_courier_with_picked_up_order_offline_409(client: TestClient) -> None:
    courier = client.post("/couriers", json=COURIER).json()
    order = client.post("/orders", json=ORDER).json()
    client.post(f"/orders/{order['id']}/status", json={"status": "picked_up"})
    resp = client.patch(f"/couriers/{courier['id']}", json={"status": "offline"})
    assert resp.status_code == 409
    assert client.get(f"/couriers/{courier['id']}").json()["status"] == "busy"


def test_patch_offline_location_409(client: TestClient) -> None:
    courier = client.post("/couriers", json=COURIER).json()
    client.patch(f"/couriers/{courier['id']}", json={"status": "offline"})
    resp = client.patch(f"/couriers/{courier['id']}", json={"lat": 1.0, "lon": 1.0})
    assert resp.status_code == 409


@pytest.mark.parametrize("body", [{"lat": 1.0}, {"lon": 1.0}])
def test_patch_partial_location_422(client: TestClient, body: dict[str, float]) -> None:
    courier = client.post("/couriers", json=COURIER).json()
    assert client.patch(f"/couriers/{courier['id']}", json=body).status_code == 422


def test_patch_status_busy_is_422(client: TestClient) -> None:
    courier = client.post("/couriers", json=COURIER).json()
    resp = client.patch(f"/couriers/{courier['id']}", json={"status": "busy"})
    assert resp.status_code == 422


def test_patch_unknown_courier_404(client: TestClient) -> None:
    resp = client.patch("/couriers/nope", json={"lat": 1.0, "lon": 1.0})
    assert resp.status_code == 404


def test_gps_ping_does_not_run_a_dispatch_pass(
    session: Session, make_service: ServiceFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 61-82% of dispatch-lock time went to passes after GPS pings, and 1 of
    # 80,753 assigned anything (tools/audit/scale/FINDINGS.md). Small moves no
    # longer take the lock; becoming available and real moves still do.
    svc = make_service()
    courier = add_courier(session, lat=0.0, lon=0.0)
    passes: list[object] = []
    monkeypatch.setattr(svc, "_kick_dispatch", lambda *a, **k: passes.append(k))
    svc.update_courier(session, courier, lat=0.0005, lon=0.0)  # ~55 m
    assert passes == []
    svc.update_courier(session, courier, lat=0.02, lon=0.0)  # ~2.2 km
    assert len(passes) == 1
    svc.update_courier(session, courier, status=CourierStatus.OFFLINE)
    svc.update_courier(session, courier, status=CourierStatus.AVAILABLE)
    assert len(passes) == 2


def test_drift_into_range_is_picked_up_by_the_sweep(
    session: Session, make_service: ServiceFactory
) -> None:
    svc = make_service(radius_km=2.0)
    courier = add_courier(session, lat=0.0, lon=0.0185)  # ~2.06 km: just out of range
    order, _ = svc.create_order(session, NEAR)
    assert order.status == OrderStatus.QUEUED
    svc.update_courier(session, courier, lat=0.0, lon=0.0175)  # a 110 m step into range
    session.refresh(order)
    assert order.status == OrderStatus.QUEUED  # no pass on a ping...
    svc.sweep(session)
    session.refresh(order)
    assert order.status == OrderStatus.ASSIGNED  # ...the sweep assigns it
