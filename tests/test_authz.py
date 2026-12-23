"""Role-based authorization (app.auth, app.authz, app.keys).

Each test pins one of the attacks measured in tools/audit/events/FINDINGS.md
section 3.1, done with a key issued to one courier or merchant, plus key
lifecycle (rotation, revocation, expiry), attribution and WebSocket filtering.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import invalidate_key
from app.config import get_settings
from app.database import SessionLocal
from app.models import ApiKey, AuditLog, OrderEvent

BOOT = {"X-API-Key": "bootstrap-admin"}
NEAR_A = {"pickup_lat": 0.0, "pickup_lon": 0.0, "dropoff_lat": 0.01, "dropoff_lon": 0.01}
NOWHERE = {"pickup_lat": 60.0, "pickup_lon": 60.0, "dropoff_lat": 60.01, "dropoff_lon": 60.01}


@pytest.fixture(autouse=True)
def _keys(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DISPATCH_API_KEYS", "bootstrap-admin")
    get_settings.cache_clear()
    invalidate_key()
    yield
    invalidate_key()
    get_settings.cache_clear()


def issue(client: TestClient, role: str, subject: str | None = None, **extra: Any) -> str:
    body = {"name": f"{role} {subject}", "role": role, "subject_id": subject, **extra}
    resp = client.post("/admin/api-keys", json=body, headers=BOOT)
    assert resp.status_code == 201, resp.text
    return str(resp.json()["token"])


def h(token: str) -> dict[str, str]:
    return {"X-API-Key": token}


@pytest.fixture
def world(client: TestClient) -> dict[str, Any]:
    """Courier A at (0, 0), courier B far away; keys for A, merchants m1/m2, a dispatcher."""
    a = client.post("/couriers", json={"name": "A", "lat": 0.0, "lon": 0.0}, headers=BOOT).json()
    b = client.post("/couriers", json={"name": "B", "lat": 50.0, "lon": 50.0}, headers=BOOT)
    return {
        "a": a["id"],
        "b": b.json()["id"],
        "courier_a": issue(client, "courier", a["id"]),
        "m1": issue(client, "merchant", "m1"),
        "m2": issue(client, "merchant", "m2"),
        "dispatcher": issue(client, "dispatcher"),
    }


# -- keys ------------------------------------------------------------------------------


def test_issued_key_is_stored_hashed_and_shown_once(client: TestClient) -> None:
    token = issue(client, "dispatcher")
    assert token.startswith("dds_")
    key_id = token.split("_")[1]
    with SessionLocal() as s:
        row = s.get(ApiKey, key_id)
        assert row is not None
        secret = token.split("_", 2)[2]
        assert secret not in row.secret_hash and len(row.secret_hash) == 64
    listed = client.get("/admin/api-keys", headers=BOOT).json()
    assert [k["key_id"] for k in listed] == [key_id]
    assert "token" not in listed[0] and "secret_hash" not in listed[0]
    assert client.get("/couriers", headers=h(token)).status_code == 200


@pytest.mark.parametrize("role", ["dispatcher", "merchant", "courier"])
def test_only_admins_manage_keys(client: TestClient, world: dict[str, Any], role: str) -> None:
    tokens = {"dispatcher": "dispatcher", "merchant": "m1", "courier": "courier_a"}
    token = world[tokens[role]]
    body = {"name": "x", "role": "admin"}
    assert client.post("/admin/api-keys", json=body, headers=h(token)).status_code == 403
    assert client.get("/admin/api-keys", headers=h(token)).status_code == 403


def test_key_requests_are_validated(client: TestClient) -> None:
    for body in (
        {"name": "x", "role": "courier"},  # scoped role without a subject
        {"name": "x", "role": "dispatcher", "subject_id": "m1"},  # staff with a subject
        {"name": "x", "role": "courier", "subject_id": "no-such-courier"},
    ):
        assert client.post("/admin/api-keys", json=body, headers=BOOT).status_code == 422, body


def test_rotation_then_revocation(client: TestClient, world: dict[str, Any]) -> None:
    old, new = world["m1"], issue(client, "merchant", "m1")
    assert client.get("/orders", headers=h(old)).status_code == 200
    assert client.get("/orders", headers=h(new)).status_code == 200  # both valid meanwhile
    old_id = old.split("_")[1]
    resp = client.post(f"/admin/api-keys/{old_id}/revoke", headers=BOOT)
    assert resp.status_code == 200 and resp.json()["revoked_at"]
    assert client.get("/orders", headers=h(old)).status_code == 403
    assert client.get("/orders", headers=h(new)).status_code == 200
    with SessionLocal() as s:
        actions = s.scalars(select(AuditLog.action).where(AuditLog.target == old_id)).all()
    assert actions == ["api_key.issue", "api_key.revoke"]


def test_expired_and_forged_keys_are_rejected(client: TestClient, world: dict[str, Any]) -> None:
    from datetime import timedelta

    from app.models import utcnow

    token = world["m1"]
    key_id = token.split("_")[1]
    forged = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    assert client.get("/orders", headers=h(forged)).status_code == 403
    with SessionLocal() as s:
        row = s.get(ApiKey, key_id)
        assert row is not None
        row.expires_at = utcnow() - timedelta(seconds=1)
        s.commit()
    invalidate_key(key_id)
    assert client.get("/orders", headers=h(token)).status_code == 403


def test_bootstrap_keys_keep_full_access(client: TestClient, world: dict[str, Any]) -> None:
    # Backward compatibility: every pre-existing key behaves as before (admin).
    assert client.get("/couriers", headers=BOOT).json()["total"] == 2
    assert client.post("/orders", json=NEAR_A, headers=BOOT).status_code == 201


# -- couriers --------------------------------------------------------------------------


def test_courier_key_sees_only_itself(client: TestClient, world: dict[str, Any]) -> None:
    k = h(world["courier_a"])
    assert client.get("/couriers", headers=k).status_code == 403  # no fleet locations
    assert client.get(f"/couriers/{world['b']}", headers=k).status_code == 404
    assert client.get(f"/couriers/{world['a']}", headers=k).status_code == 200
    moved = client.patch(f"/couriers/{world['a']}", json={"lat": 0.001, "lon": 0.0}, headers=k)
    assert moved.status_code == 200


def test_courier_cannot_take_another_offline_to_steal_its_order(
    client: TestClient, world: dict[str, Any]
) -> None:
    # Measured attack: set the courier holding an order offline; the order was
    # re-dispatched to the attacker.
    b_order = {"pickup_lat": 50.0, "pickup_lon": 50.0, "dropoff_lat": 50.01, "dropoff_lon": 50.01}
    order = client.post("/orders", json=b_order, headers=BOOT).json()
    assert order["courier_id"] == world["b"]
    resp = client.patch(
        f"/couriers/{world['b']}", json={"status": "offline"}, headers=h(world["courier_a"])
    )
    assert resp.status_code == 404
    assert client.get(f"/orders/{order['id']}", headers=BOOT).json()["courier_id"] == world["b"]


def test_merchants_and_couriers_cannot_register_couriers(
    client: TestClient, world: dict[str, Any]
) -> None:
    for key in (world["m1"], world["courier_a"]):
        body = {"name": "sybil", "lat": 0.0, "lon": 0.0}
        assert client.post("/couriers", json=body, headers=h(key)).status_code == 403


# -- orders ----------------------------------------------------------------------------


def test_merchant_sees_and_cancels_only_its_own_orders(
    client: TestClient, world: dict[str, Any]
) -> None:
    mine = client.post("/orders", json=NOWHERE, headers=h(world["m1"])).json()
    theirs = client.post("/orders", json=NOWHERE, headers=h(world["m2"])).json()
    assert mine["merchant_id"] == "m1" and theirs["merchant_id"] == "m2"
    m1 = h(world["m1"])
    assert [o["id"] for o in client.get("/orders", headers=m1).json()["items"]] == [mine["id"]]
    assert client.get(f"/orders/{theirs['id']}", headers=m1).status_code == 404
    assert client.get(f"/orders/{theirs['id']}/events", headers=m1).status_code == 404
    cancel = {"status": "cancelled"}
    assert client.post(f"/orders/{theirs['id']}/status", json=cancel, headers=m1).status_code == 404
    assert client.post(f"/orders/{mine['id']}/status", json=cancel, headers=m1).status_code == 200
    # ... and may not drive deliveries.
    other = client.post("/orders", json=NEAR_A, headers=m1).json()
    pick = {"status": "picked_up"}
    assert client.post(f"/orders/{other['id']}/status", json=pick, headers=m1).status_code == 403


def test_merchant_cannot_create_orders_for_another_merchant(
    client: TestClient, world: dict[str, Any]
) -> None:
    body = {**NOWHERE, "merchant_id": "m2"}
    assert client.post("/orders", json=body, headers=h(world["m1"])).status_code == 403
    staff = client.post("/orders", json=body, headers=h(world["dispatcher"]))
    assert staff.status_code == 201 and staff.json()["merchant_id"] == "m2"


def test_courier_handles_only_the_orders_it_carries(
    client: TestClient, world: dict[str, Any]
) -> None:
    mine = client.post("/orders", json=NEAR_A, headers=BOOT).json()
    assert mine["courier_id"] == world["a"]
    unassigned = client.post("/orders", json=NOWHERE, headers=BOOT).json()
    k = h(world["courier_a"])
    assert client.post("/orders", json=NEAR_A, headers=k).status_code == 403
    assert [o["id"] for o in client.get("/orders", headers=k).json()["items"]] == [mine["id"]]
    assert client.get(f"/orders/{unassigned['id']}", headers=k).status_code == 404
    cancel = {"status": "cancelled"}
    assert client.post(f"/orders/{mine['id']}/status", json=cancel, headers=k).status_code == 403
    for target in ("picked_up", "delivered"):
        resp = client.post(f"/orders/{mine['id']}/status", json={"status": target}, headers=k)
        assert resp.status_code == 200, resp.text
    # Delivered orders stay in the courier's history.
    assert client.get(f"/orders/{mine['id']}", headers=k).status_code == 200


def test_idempotency_keys_are_scoped_per_merchant(
    client: TestClient, world: dict[str, Any]
) -> None:
    # Measured attack: replaying another client's Idempotency-Key returned
    # *their* order (and a different body revealed that the key exists).
    key = {"Idempotency-Key": "checkout-1"}
    first = client.post("/orders", json=NOWHERE, headers={**h(world["m1"]), **key})
    other = client.post("/orders", json=NOWHERE, headers={**h(world["m2"]), **key})
    again = client.post("/orders", json=NOWHERE, headers={**h(world["m1"]), **key})
    assert (first.status_code, other.status_code, again.status_code) == (201, 201, 200)
    assert other.json()["id"] != first.json()["id"] == again.json()["id"]
    # Staff keep the legacy shared namespace.
    s1 = client.post("/orders", json=NOWHERE, headers={**BOOT, **key})
    s2 = client.post("/orders", json=NOWHERE, headers={**h(world["dispatcher"]), **key})
    assert (s1.status_code, s2.status_code) == (201, 200)


def test_events_record_the_principal_that_made_the_change(
    client: TestClient, world: dict[str, Any]
) -> None:
    order = client.post("/orders", json=NEAR_A, headers=h(world["m1"])).json()
    m1_id = "key:" + world["m1"].split("_")[1]
    with SessionLocal() as s:
        rows = s.scalars(
            select(OrderEvent).where(OrderEvent.order_id == order["id"]).order_by(OrderEvent.id)
        ).all()
    # Created by the merchant's key; assigned by the dispatcher (not attributed).
    assert [(r.to_status, r.actor, r.actor_principal) for r in rows] == [
        ("pending", "api", m1_id),
        ("assigned", "dispatcher", None),
    ]
    events = client.get(f"/orders/{order['id']}/events", headers=BOOT).json()
    assert events[0]["actor_principal"] == m1_id


# -- WebSocket -------------------------------------------------------------------------


def _read_until(ws: Any, order_id: str) -> list[dict[str, Any]]:
    seen = []
    while True:
        ev = ws.receive_json()
        seen.append(ev)
        if ev["order_id"] == order_id:
            return seen


def test_websocket_merchant_receives_only_its_orders(
    client: TestClient, world: dict[str, Any]
) -> None:
    client.post("/orders", json=NOWHERE, headers=h(world["m2"]))
    first = client.post("/orders", json=NOWHERE, headers=h(world["m1"])).json()
    with client.websocket_connect("/ws/orders?since=0", headers=h(world["m1"])) as ws:
        replayed = _read_until(ws, first["id"])  # m2's earlier events are skipped
        client.post("/orders", json=NOWHERE, headers=h(world["m2"]))
        later = client.post("/orders", json=NOWHERE, headers=h(world["m1"])).json()
        live = _read_until(ws, later["id"])  # m2's live event is skipped too
    assert {e["merchant_id"] for e in replayed + live} == {"m1"}


def test_websocket_courier_receives_its_orders_and_the_one_taken_away(
    client: TestClient, world: dict[str, Any]
) -> None:
    client.post("/orders", json=NOWHERE, headers=BOOT)  # not A's
    mine = client.post("/orders", json=NEAR_A, headers=BOOT).json()
    assert mine["courier_id"] == world["a"]
    with client.websocket_connect("/ws/orders", headers=h(world["courier_a"])) as ws:
        # Dispatch takes A offline before pickup: the order goes back to the queue.
        resp = client.patch(f"/couriers/{world['a']}", json={"status": "offline"}, headers=BOOT)
        assert resp.status_code == 200
        client.post("/orders", json=NOWHERE, headers=BOOT)  # not A's
        marker = client.post("/orders", json=NOWHERE, headers=BOOT).json()
        client.patch(f"/couriers/{world['a']}", json={"status": "available"}, headers=BOOT)
        ev = ws.receive_json()
    # A learns its order was taken away (courier cleared), and only that.
    assert ev["order_id"] == mine["id"] and ev["courier_id"] is None, ev
    assert marker["id"] != ev["order_id"]


def test_websocket_rejects_revoked_key(client: TestClient, world: dict[str, Any]) -> None:
    from starlette.websockets import WebSocketDisconnect

    token = world["m1"]
    client.post(f"/admin/api-keys/{token.split('_')[1]}/revoke", headers=BOOT)
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/ws/orders", headers=h(token)) as ws,
    ):
        ws.receive_json()


def test_websocket_closes_when_its_key_is_revoked_while_connected(
    client: TestClient, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setenv("DISPATCH_API_KEY_CACHE_SECONDS", "1")
    get_settings.cache_clear()
    token = world["m1"]
    with client.websocket_connect("/ws/orders", headers=h(token)) as ws:
        client.post(f"/admin/api-keys/{token.split('_')[1]}/revoke", headers=BOOT)
        started = time.monotonic()
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1008
    assert time.monotonic() - started < 5


def test_courier_cannot_advance_an_order_taken_away_meanwhile(session: Any, service: Any) -> None:
    # The route checks visibility first; the service re-checks ownership on the
    # locked row, so a re-queue racing the request can't be overridden.
    from app.dispatch import OrderNotFoundError
    from app.schemas import OrderCreate
    from app.state_machine import OrderStatus
    from tests.conftest import add_courier

    add_courier(session, courier_id="ca", lat=0.0, lon=0.0)
    order, _ = service.create_order(session, OrderCreate(**NEAR_A))
    assert order.courier_id == "ca"
    with pytest.raises(OrderNotFoundError):
        service.advance_order(
            session, order.id, OrderStatus.PICKED_UP, expected_courier_id="someone-else"
        )
    done = service.advance_order(session, order.id, OrderStatus.PICKED_UP, expected_courier_id="ca")
    assert done.status == OrderStatus.PICKED_UP


def test_courier_location_reports_must_be_physically_plausible(
    client: TestClient, world: dict[str, Any]
) -> None:
    from datetime import timedelta

    from app.models import Courier, utcnow

    k, path = h(world["courier_a"]), f"/couriers/{world['a']}"
    # Measured spoof: a courier key "teleported" 5000 km in seconds.
    assert client.patch(path, json={"lat": 45.0, "lon": 7.0}, headers=k).status_code == 422
    # GPS noise (< 1 km) is always fine.
    assert client.patch(path, json={"lat": 0.005, "lon": 0.0}, headers=k).status_code == 200
    # 20 km in an hour is a plausible ride.
    with SessionLocal() as s:
        c = s.get(Courier, world["a"])
        assert c is not None
        c.location_updated_at = utcnow() - timedelta(hours=1)
        s.commit()
    assert client.patch(path, json={"lat": 0.18, "lon": 0.0}, headers=k).status_code == 200
    # Staff can correct a position without the check.
    assert client.patch(path, json={"lat": 45.0, "lon": 7.0}, headers=BOOT).status_code == 200


def test_metrics_token_is_optional_and_enforced_when_set(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.get("/metrics").status_code == 200  # unchanged by default
    monkeypatch.setenv("DISPATCH_METRICS_TOKEN", "scrape-me")
    get_settings.cache_clear()
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer nope"}).status_code == 401
    ok = client.get("/metrics", headers={"Authorization": "Bearer scrape-me"})
    assert ok.status_code == 200 and "dispatch" in ok.text
