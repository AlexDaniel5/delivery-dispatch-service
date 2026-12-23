"""Order timing (R2): readiness, promises, priority, actual and estimated times."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.dispatch import DispatchService, InvalidTimingError
from app.metrics import deliveries_total
from app.schemas import OrderCreate
from app.state_machine import CourierStatus, OrderStatus
from tests.conftest import _settings, add_courier

NEAR = {"pickup_lat": 0.0, "pickup_lon": 0.0, "dropoff_lat": 0.01, "dropoff_lon": 0.01}
NOWHERE = {"pickup_lat": 60.0, "pickup_lon": 60.0, "dropoff_lat": 60.01, "dropoff_lon": 60.01}
T0 = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


def service(clock: Clock, **overrides: object) -> DispatchService:
    return DispatchService(settings=_settings(**overrides), clock=clock)


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# -- API ---------------------------------------------------------------------------


def test_orders_without_timing_behave_as_before(client: TestClient) -> None:
    body = client.post("/orders", json=NOWHERE).json()
    assert body["ready_at"] is None and body["deliver_by"] is None
    assert body["priority"] == "normal" and body["estimated_delivery_at"] is None


def test_relative_timing_is_resolved_at_creation(client: TestClient) -> None:
    before = datetime.now(UTC)
    body = client.post(
        "/orders",
        json={**NOWHERE, "prep_minutes": 12, "deliver_within_minutes": 40, "priority": "high"},
    ).json()
    after = datetime.now(UTC)
    created = parse(body["created_at"])
    assert before - timedelta(seconds=1) <= created <= after
    assert parse(body["ready_at"]) - created == timedelta(minutes=12)
    assert parse(body["deliver_by"]) - created == timedelta(minutes=40)
    assert body["priority"] == "high"


@pytest.mark.parametrize(
    "extra",
    [
        {"prep_minutes": 5, "ready_at": "2030-01-01T00:00:00Z"},
        {"deliver_within_minutes": 5, "deliver_by": "2030-01-01T00:00:00Z"},
        {"ready_at": "2030-01-01T01:00:00Z", "deliver_by": "2030-01-01T00:30:00Z"},
        {"prep_minutes": 30, "deliver_within_minutes": 20},
        {"ready_at": "2030-01-01T00:00:00"},  # no timezone
        {"deliver_by": "2001-01-01T00:00:00Z"},  # already past
        {"priority": "urgent"},
        {"prep_minutes": -1},
    ],
)
def test_inconsistent_timing_is_rejected(client: TestClient, extra: dict[str, object]) -> None:
    assert client.post("/orders", json={**NOWHERE, **extra}).status_code == 422


def test_timing_update_marks_ready_and_is_validated(client: TestClient) -> None:
    order = client.post("/orders", json={**NOWHERE, "prep_minutes": 30}).json()
    url = f"/orders/{order['id']}/timing"
    ready = client.patch(url, json={"ready": True}).json()
    assert parse(ready["ready_at"]) < parse(order["ready_at"])
    later = client.patch(url, json={"deliver_by": "2099-01-01T00:00:00Z", "priority": "high"})
    assert later.status_code == 200 and later.json()["priority"] == "high"
    assert client.patch(url, json={}).status_code == 422
    assert client.patch(url, json={"ready": False}).status_code == 422
    assert client.patch(url, json={"deliver_by": "2001-01-01T00:00:00Z"}).status_code == 422
    client.post(f"/orders/{order['id']}/status", json={"status": "cancelled"})
    assert client.patch(url, json={"ready": True}).status_code == 409


def test_courier_shift_end_can_be_set_and_cleared(client: TestClient) -> None:
    c = client.post(
        "/couriers",
        json={"name": "A", "lat": 50.0, "lon": 50.0, "available_until": "2099-01-01T18:00:00Z"},
    ).json()
    assert parse(c["available_until"]) == datetime(2099, 1, 1, 18, tzinfo=UTC)
    url = f"/couriers/{c['id']}"
    kept = client.patch(url, json={"status": "available"}).json()
    assert kept["available_until"] is not None  # omitted: unchanged
    cleared = client.patch(url, json={"available_until": None}).json()
    assert cleared["available_until"] is None


# -- service -------------------------------------------------------------------------


def test_actual_times_and_estimate_are_recorded(session: Session) -> None:
    clock = Clock()
    svc = service(clock)
    add_courier(session, lat=0.0, lon=0.0)
    order, _ = svc.create_order(session, OrderCreate(**NEAR, prep_minutes=10))
    assert order.status == OrderStatus.ASSIGNED and order.assigned_at == T0
    # Courier at the pickup: waits for readiness, 2 min service, ride
    # (1.57 km at 30 km/h = 3.1 min), 2 min service.
    assert order.estimated_delivery_at is not None
    minutes = (order.estimated_delivery_at - T0).total_seconds() / 60
    assert 10 + 2 + 3.0 < minutes < 10 + 2 + 3.3 + 2
    clock.advance(11)
    svc.advance_order(session, order, OrderStatus.PICKED_UP)
    clock.advance(6)
    svc.advance_order(session, order, OrderStatus.DELIVERED)
    session.refresh(order)
    assert order.picked_up_at == T0 + timedelta(minutes=11)
    assert order.delivered_at == T0 + timedelta(minutes=17)


def test_requeue_clears_assignment_time_and_estimate(session: Session) -> None:
    clock = Clock()
    svc = service(clock)
    courier = add_courier(session)
    order, _ = svc.create_order(session, OrderCreate(**NEAR))
    svc.update_courier(session, courier, status=CourierStatus.OFFLINE)
    session.refresh(order)
    assert order.status == OrderStatus.QUEUED
    assert order.assigned_at is None and order.estimated_delivery_at is None


def test_default_promise_counts_from_readiness(session: Session) -> None:
    clock = Clock()
    svc = service(clock, default_delivery_minutes=45)
    order, _ = svc.create_order(session, OrderCreate(**NOWHERE, prep_minutes=20))
    assert order.deliver_by == T0 + timedelta(minutes=65)
    explicit, _ = svc.create_order(session, OrderCreate(**NOWHERE, deliver_within_minutes=30))
    assert explicit.deliver_by == T0 + timedelta(minutes=30)


def test_deliveries_are_counted_by_punctuality(session: Session) -> None:
    def count(outcome: str) -> float:
        return deliveries_total.labels(outcome=outcome)._value.get()

    before = {k: count(k) for k in ("on_time", "late", "no_promise")}
    clock = Clock()
    svc = service(clock)
    for i, (promise, took) in enumerate([(30, 20), (30, 40), (None, 5)]):
        add_courier(session, courier_id=f"c{i}")
        order, _ = svc.create_order(session, OrderCreate(**NEAR, deliver_within_minutes=promise))
        svc.advance_order(session, order, OrderStatus.PICKED_UP)
        clock.advance(took)
        svc.advance_order(session, order, OrderStatus.DELIVERED)
        clock.advance(-took)
    assert count("on_time") - before["on_time"] == 1
    assert count("late") - before["late"] == 1
    assert count("no_promise") - before["no_promise"] == 1


def test_timing_update_rules(session: Session) -> None:
    clock = Clock()
    svc = service(clock)
    order, _ = svc.create_order(session, OrderCreate(**NOWHERE, prep_minutes=30))
    with pytest.raises(InvalidTimingError):
        svc.update_timing(session, order, deliver_by=T0 + timedelta(minutes=10))  # before ready
    updated = svc.update_timing(session, order, ready_now=True)
    assert updated.ready_at == T0
    add_courier(session, lat=60.0, lon=60.0)
    svc.sweep(session)
    svc.advance_order(session, order, OrderStatus.PICKED_UP)
    with pytest.raises(InvalidTimingError):
        svc.update_timing(session, order, ready_now=True)
    later = svc.update_timing(session, order, deliver_by=T0 + timedelta(minutes=90))
    assert later.deliver_by == T0 + timedelta(minutes=90)


def test_merchants_revise_only_their_orders_and_couriers_not_at_all(
    client: TestClient, set_env: Callable[..., None]
) -> None:
    set_env(api_keys="boot")
    boot = {"X-API-Key": "boot"}

    def key(role: str, subject: str) -> dict[str, str]:
        body = {"name": subject, "role": role, "subject_id": subject}
        return {
            "X-API-Key": client.post("/admin/api-keys", json=body, headers=boot).json()["token"]
        }

    m1, m2 = key("merchant", "m1"), key("merchant", "m2")
    courier = client.post("/couriers", json={"name": "c", "lat": 0, "lon": 0}, headers=boot).json()
    ck = key("courier", courier["id"])
    order = client.post("/orders", json={**NOWHERE, "prep_minutes": 5}, headers=m1).json()
    url = f"/orders/{order['id']}/timing"
    assert client.patch(url, json={"ready": True}, headers=m2).status_code == 404
    assert client.patch(url, json={"ready": True}, headers=ck).status_code == 404
    mine = client.post("/orders", json=NEAR, headers=m1).json()
    assert mine["courier_id"] == courier["id"]
    resp = client.patch(f"/orders/{mine['id']}/timing", json={"ready": True}, headers=ck)
    assert resp.status_code == 403  # the courier sees its order but can't change timing
    assert client.patch(url, json={"ready": True}, headers=m1).status_code == 200
