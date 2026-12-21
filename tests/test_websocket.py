"""Tests for WebSocket order-status streaming."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

ORDER = {"pickup_lat": 0.0, "pickup_lon": 0.0, "dropoff_lat": 0.01, "dropoff_lon": 0.01}
COURIER = {"name": "Alice", "lat": 0.0, "lon": 0.0}


def test_websocket_receives_order_created_event(client: TestClient) -> None:
    with client.websocket_connect("/ws/orders") as ws:
        order = client.post("/orders", json=ORDER).json()
        event = ws.receive_json()
        assert event["type"] == "order_status"
        assert event["order_id"] == order["id"]
        assert event["status"] == "pending"


def test_websocket_streams_transition_events(client: TestClient) -> None:
    client.post("/couriers", json=COURIER)
    with client.websocket_connect("/ws/orders") as ws:
        order = client.post("/orders", json=ORDER).json()
        # Expect pending then assigned.
        statuses = {ws.receive_json()["status"], ws.receive_json()["status"]}
        assert statuses == {"pending", "assigned"}

        client.post(f"/orders/{order['id']}/status", json={"status": "picked_up"})
        event = ws.receive_json()
        assert event["status"] == "picked_up"
        assert event["previous_status"] == "assigned"


def test_websocket_multiple_clients_receive_broadcast(client: TestClient) -> None:
    with (
        client.websocket_connect("/ws/orders") as ws1,
        client.websocket_connect("/ws/orders") as ws2,
    ):
        client.post("/orders", json=ORDER)
        assert ws1.receive_json()["status"] == "pending"
        assert ws2.receive_json()["status"] == "pending"


def _statuses(events: list[dict[str, object]]) -> list[tuple[object, object]]:
    return [(e["order_id"], e["status"]) for e in events]


def test_replay_since_returns_missed_events_in_order(client: TestClient) -> None:
    a = client.post("/orders", json=ORDER).json()  # pending -> queued
    b = client.post("/orders", json=ORDER).json()
    with client.websocket_connect("/ws/orders?since=0") as ws:
        events = [ws.receive_json() for _ in range(4)]
    assert _statuses(events) == [
        (a["id"], "pending"),
        (a["id"], "queued"),
        (b["id"], "pending"),
        (b["id"], "queued"),
    ]
    ids = [e["id"] for e in events]
    assert ids == sorted(ids)

    # Resuming after the 2nd event skips exactly what was already seen.
    with client.websocket_connect(f"/ws/orders?since={ids[1]}") as ws:
        again = [ws.receive_json() for _ in range(2)]
    assert [e["id"] for e in again] == ids[2:]


def test_replay_then_live_without_gaps_or_duplicates(client: TestClient) -> None:
    first = client.post("/orders", json=ORDER).json()
    with client.websocket_connect("/ws/orders?since=0") as ws:
        replayed = [ws.receive_json() for _ in range(2)]
        client.post("/couriers", json=COURIER)  # assigns the queued order
        live = ws.receive_json()
    assert _statuses(replayed) == [(first["id"], "pending"), (first["id"], "queued")]
    assert (live["order_id"], live["status"], live["previous_status"]) == (
        first["id"],
        "assigned",
        "queued",
    )
    assert live["id"] > replayed[-1]["id"]


def test_websocket_requires_key_when_auth_enabled(
    client: TestClient, set_env: Callable[..., None]
) -> None:
    set_env(api_keys="k1")
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/ws/orders") as ws:
        ws.receive_json()
    assert exc.value.code == 1008
    with client.websocket_connect("/ws/orders", headers={"X-API-Key": "k1"}) as ws:
        client.post("/orders", json=ORDER, headers={"X-API-Key": "k1"})
        assert ws.receive_json()["status"] == "pending"
    with client.websocket_connect("/ws/orders?api_key=k1") as ws:
        client.post("/orders", json=ORDER, headers={"X-API-Key": "k1"})
        assert ws.receive_json()["status"] == "pending"


def test_websocket_rejects_foreign_origin(client: TestClient, set_env: Callable[..., None]) -> None:
    set_env(ws_allowed_origins="https://ops.example")
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        client.websocket_connect("/ws/orders", headers={"Origin": "https://evil.example"}) as ws,
    ):
        ws.receive_json()
    assert exc.value.code == 1008
    with client.websocket_connect("/ws/orders", headers={"Origin": "https://ops.example"}) as ws:
        client.post("/orders", json=ORDER)
        assert ws.receive_json()["status"] == "pending"


async def test_lifespan_shutdown_wakes_subscribers() -> None:
    # An idle WebSocket used to block shutdown indefinitely (D30): its handler
    # waited on a queue nothing would ever fill. Shutdown now wakes every
    # subscriber. (Verified against real uvicorn by tools/audit/faults.)
    from app.events import event_bus
    from app.main import app, lifespan

    async with lifespan(app):
        sub = event_bus.subscribe()
    try:
        assert sub.queue.get_nowait() == {"type": "_shutdown"}
    finally:
        event_bus.unsubscribe(sub)


def test_websocket_closed_with_1001_on_shutdown(client: TestClient) -> None:
    from app.events import event_bus

    with client.websocket_connect("/ws/orders") as ws:
        event_bus.close_all()
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert exc.value.code == 1001


def test_slow_client_is_disconnected_with_1013(
    client: TestClient, set_env: Callable[..., None]
) -> None:
    # The per-client buffer is bounded (D43). Publish a burst on the server's
    # own event loop, so the handler can't drain in between: the buffer fills,
    # and the client is told to reconnect with ?since=.
    from app.events import event_bus

    set_env(ws_max_buffered_events="10")
    with client.websocket_connect("/ws/orders") as ws:
        burst = [{"type": "order_status", "id": i, "status": "x"} for i in range(1, 31)]
        assert client.portal is not None
        client.portal.call(_publish_all, event_bus, burst)
        received = []
        with pytest.raises(WebSocketDisconnect) as exc:
            while True:
                received.append(ws.receive_json())
    assert exc.value.code == 1013
    assert 0 < len(received) <= 10


async def _publish_all(bus: object, events: list[dict[str, object]]) -> None:
    for e in events:
        bus.publish(e)  # type: ignore[attr-defined]


def test_event_both_replayed_and_live_is_sent_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An event committed after the client subscribed but before the replay
    # query ran arrives twice internally (live queue + replay); the client
    # must see it once.
    import app.main as main

    original = main._events_after
    calls: list[int] = []

    def commit_during_replay(since: int, limit: int) -> list[dict[str, object]]:
        if not calls:
            calls.append(since)
            client.post("/orders", json=ORDER)  # published live AND visible to replay
        return original(since, limit)

    monkeypatch.setattr(main, "_events_after", commit_during_replay)
    with client.websocket_connect("/ws/orders?since=0") as ws:
        first = [ws.receive_json() for _ in range(2)]
        client.post("/orders", json=ORDER)
        later = [ws.receive_json() for _ in range(2)]
    ids = [e["id"] for e in first + later]
    assert ids == [1, 2, 3, 4]
