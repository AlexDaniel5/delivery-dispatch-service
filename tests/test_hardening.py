"""API hardening: validation edge cases, health/readiness, request IDs, metrics."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

ORDER = {"pickup_lat": 0.0, "pickup_lon": 0.0, "dropoff_lat": 0.01, "dropoff_lon": 0.01}
COURIER = {"name": "Alice", "lat": 0.0, "lon": 0.0}


@pytest.mark.parametrize("target", ["pending", "queued", "assigned"])
def test_client_cannot_set_dispatcher_states(client: TestClient, target: str) -> None:
    # D5: a client could force "assigned" with no courier at all.
    order = client.post("/orders", json=ORDER).json()
    resp = client.post(f"/orders/{order['id']}/status", json={"status": target})
    assert resp.status_code == 422
    assert client.get(f"/orders/{order['id']}").json()["status"] == "queued"


@pytest.mark.parametrize("field", ["pickup_lat", "pickup_lon", "dropoff_lat", "dropoff_lon"])
@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_coordinates_are_422_not_500(client: TestClient, field: str, bad: str) -> None:
    # D34: NaN passed range checks' echo and crashed JSON serialisation.
    body = '{"pickup_lat": 0, "pickup_lon": 0, "dropoff_lat": 0, "dropoff_lon": 0}'
    body = body.replace(f'"{field}": 0', f'"{field}": {bad}')
    resp = client.post("/orders", content=body, headers={"Content-Type": "application/json"})
    assert resp.status_code == 422


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("pickup_lat", 90.01),
        ("pickup_lat", -90.01),
        ("pickup_lon", 180.01),
        ("pickup_lon", -180.01),
        ("dropoff_lat", 91),
        ("dropoff_lon", -181),
    ],
)
def test_out_of_range_order_coordinates(client: TestClient, field: str, value: float) -> None:
    assert client.post("/orders", json={**ORDER, field: value}).status_code == 422


def test_huge_offset_is_422_not_500(client: TestClient) -> None:
    # D34: an offset beyond BIGINT overflowed in the database.
    assert client.get("/orders?offset=99999999999999999999").status_code == 422
    assert client.get("/couriers?offset=1000001").status_code == 422
    assert client.get("/orders?offset=1000000").status_code == 200


def test_overlong_idempotency_key_rejected(client: TestClient) -> None:
    resp = client.post("/orders", json=ORDER, headers={"Idempotency-Key": "k" * 256})
    assert resp.status_code == 422


def test_request_id_echoed_and_capped(client: TestClient) -> None:
    assert client.get("/health", headers={"X-Request-ID": "abc"}).headers["X-Request-ID"] == "abc"
    long_id = "x" * 500
    echoed = client.get("/health", headers={"X-Request-ID": long_id}).headers["X-Request-ID"]
    assert echoed != long_id and len(echoed) <= 128


def test_unhandled_error_still_has_request_id(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # D11: a 500 had no X-Request-ID and no access-log line.
    from app.dispatch import DispatchService

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(DispatchService, "create_order", boom)
    with TestClient(client.app, raise_server_exceptions=False) as c:
        resp = c.post("/orders", json=ORDER, headers={"X-Request-ID": "req-500"})
    assert resp.status_code == 500
    assert resp.headers["X-Request-ID"] == "req-500"
    assert resp.json() == {"detail": "internal server error"}


def test_health_is_database_free_and_ready_checks_db(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.get("/ready").json() == {"status": "ready", "database": "ok"}

    import app.main as main

    def down() -> None:
        raise ConnectionError("db down")

    monkeypatch.setattr(main, "ping", down)
    assert client.get("/ready").status_code == 503
    # Liveness must not follow the database (D25): restarting every pod
    # because the database is slow makes an outage worse.
    assert client.get("/health").status_code == 200


def test_order_history_endpoint(client: TestClient) -> None:
    client.post("/couriers", json=COURIER)
    order = client.post("/orders", json=ORDER).json()
    client.post(f"/orders/{order['id']}/status", json={"status": "picked_up"})
    client.post(f"/orders/{order['id']}/status", json={"status": "delivered"})
    history = client.get(f"/orders/{order['id']}/events").json()
    assert [(h["from_status"], h["to_status"]) for h in history] == [
        (None, "pending"),
        ("pending", "assigned"),
        ("assigned", "picked_up"),
        ("picked_up", "delivered"),
    ]
    assert [h["actor"] for h in history] == ["api", "dispatcher", "api", "api"]
    # The courier stays on record after delivery (D6).
    assert client.get(f"/orders/{order['id']}").json()["courier_id"] is not None
    assert client.get("/orders/nope/events").status_code == 404


def test_delivery_moves_courier_to_dropoff(client: TestClient) -> None:
    courier = client.post("/couriers", json=COURIER).json()
    order = client.post("/orders", json={**ORDER, "dropoff_lat": 0.02, "dropoff_lon": 0.03}).json()
    client.post(f"/orders/{order['id']}/status", json={"status": "picked_up"})
    client.post(f"/orders/{order['id']}/status", json={"status": "delivered"})
    after = client.get(f"/couriers/{courier['id']}").json()
    assert (after["lat"], after["lon"], after["status"]) == (0.02, 0.03, "available")


def test_metrics_orders_by_status_reflects_database(client: TestClient) -> None:
    client.post("/orders", json=ORDER)
    client.post("/orders", json=ORDER)
    text = client.get("/metrics").text
    assert 'orders_by_status{status="queued"} 2.0' in text
    assert "orders_by_status_scrape_success 1.0" in text
    assert 'order_transitions_total{to_status="queued"}' in text


def test_docs_can_be_disabled(set_env: Callable[..., None]) -> None:
    import importlib

    import app.main as main

    set_env(docs_enabled="false")
    try:
        reloaded = importlib.reload(main)
        with TestClient(reloaded.app) as c:
            assert c.get("/docs").status_code == 404
            assert c.get("/openapi.json").status_code == 404
    finally:
        set_env(docs_enabled="true")
        importlib.reload(main)


def test_database_errors_are_503_with_retry_after(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.exc import OperationalError

    from app.dispatch import DispatchService

    def unavailable(*args: object, **kwargs: object) -> None:
        raise OperationalError("SELECT 1", {}, ConnectionError("connection refused"))

    monkeypatch.setattr(DispatchService, "create_order", unavailable)
    resp = client.post("/orders", json=ORDER)
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "2"
    assert "X-Request-ID" in resp.headers


def test_naive_datetimes_are_rejected_and_reads_are_utc() -> None:
    from datetime import UTC, datetime

    from sqlalchemy.exc import StatementError

    from app.database import SessionLocal
    from app.models import Courier

    with SessionLocal() as s:
        s.add(Courier(id="n", name="n", lat=0, lon=0, created_at=datetime(2026, 1, 1)))
        with pytest.raises(StatementError, match="naive datetime"):
            s.commit()
        s.rollback()
        s.add(Courier(id="a", name="a", lat=0, lon=0, created_at=datetime(2026, 1, 1, tzinfo=UTC)))
        s.commit()
        s.expire_all()
        got = s.get(Courier, "a")
        assert got is not None and got.created_at.utcoffset() is not None
        assert got.created_at == datetime(2026, 1, 1, tzinfo=UTC)
