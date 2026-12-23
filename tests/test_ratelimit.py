"""Abuse controls: per-key rate limits, WebSocket connection caps, bounded replay.

Before these, one merchant key's flood got no 429 and raised another key's
p50 from 17 ms to 506 ms, and one key held 1000 WebSockets
(tools/audit/events/FINDINGS.md section 5).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import app.main as main_module
from app.auth import invalidate_key
from app.config import get_settings
from app.events import Subscription

BOOT = {"X-API-Key": "bootstrap-admin"}
ORDER = {"pickup_lat": 60.0, "pickup_lon": 60.0, "dropoff_lat": 60.01, "dropoff_lon": 60.01}


@pytest.fixture(autouse=True)
def _keys(set_env: Callable[..., None]) -> Iterator[None]:
    set_env(api_keys="bootstrap-admin", sweep_interval_seconds="0")
    invalidate_key()
    yield
    invalidate_key()


def issue(client: TestClient, role: str, subject: str) -> dict[str, str]:
    body = {"name": subject, "role": role, "subject_id": subject}
    resp = client.post("/admin/api-keys", json=body, headers=BOOT)
    assert resp.status_code == 201, resp.text
    return {"X-API-Key": resp.json()["token"]}


def test_scoped_key_is_limited_with_retry_after_and_others_are_not(
    client: TestClient, set_env: Callable[..., None]
) -> None:
    set_env(rate_orders_per_s="0.01", rate_orders_burst="3")
    m1, m2 = issue(client, "merchant", "m1"), issue(client, "merchant", "m2")
    codes = [client.post("/orders", json=ORDER, headers=m1).status_code for _ in range(4)]
    assert codes == [201, 201, 201, 429]
    limited = client.post("/orders", json=ORDER, headers=m1)
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) >= 1
    # Another merchant has its own bucket; staff keys are never limited.
    assert client.post("/orders", json=ORDER, headers=m2).status_code == 201
    assert all(
        client.post("/orders", json=ORDER, headers=BOOT).status_code == 201 for _ in range(5)
    )


def test_a_rate_of_zero_disables_the_limit(
    client: TestClient, set_env: Callable[..., None]
) -> None:
    set_env(rate_orders_per_s="0", rate_orders_burst="1")
    m1 = issue(client, "merchant", "m1")
    assert all(client.post("/orders", json=ORDER, headers=m1).status_code == 201 for _ in range(5))


def test_reads_are_limited_separately_from_writes(
    client: TestClient, set_env: Callable[..., None]
) -> None:
    set_env(rate_reads_per_s="0.01", rate_reads_burst="2")
    m1 = issue(client, "merchant", "m1")
    order = client.post("/orders", json=ORDER, headers=m1).json()
    codes = [client.get(f"/orders/{order['id']}", headers=m1).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert client.post("/orders", json=ORDER, headers=m1).status_code == 201


def test_websocket_connections_per_key_are_capped_and_released(
    client: TestClient, set_env: Callable[..., None]
) -> None:
    set_env(ws_max_connections_per_key="1")
    m1 = issue(client, "merchant", "m1")
    with client.websocket_connect("/ws/orders", headers=m1):
        with (
            pytest.raises(WebSocketDisconnect) as closed,
            client.websocket_connect("/ws/orders", headers=m1) as second,
        ):
            second.receive_json()
        assert closed.value.code == 1008
        # Staff connections are not counted against anyone.
        with client.websocket_connect("/ws/orders", headers=BOOT):
            pass
    # The slot is given back when the first connection ends.
    with client.websocket_connect("/ws/orders", headers=m1) as again:
        mine = client.post("/orders", json=ORDER, headers=m1).json()
        assert again.receive_json()["order_id"] == mine["id"]


def test_replay_stops_at_the_limit_with_1013_and_resumes_exactly(
    client: TestClient, set_env: Callable[..., None]
) -> None:
    set_env(ws_max_replay_events="100")
    ids = [client.post("/orders", json=ORDER, headers=BOOT).json()["id"] for _ in range(120)]
    total = 120 * len(client.get(f"/orders/{ids[0]}/events", headers=BOOT).json())
    assert 200 < total < 300
    got: list[dict[str, Any]] = []
    closes = 0
    while len(got) < total:  # a client resumes from its last id after each 1013
        since = got[-1]["id"] if got else 0
        with client.websocket_connect(f"/ws/orders?since={since}", headers=BOOT) as ws:
            try:
                while len(got) < total:
                    got.append(ws.receive_json())
            except WebSocketDisconnect as closed:
                assert closed.code == 1013 and len(got) % 100 == 0
                closes += 1
    assert closes == 2
    assert [e["id"] for e in got] == sorted({e["id"] for e in got})  # nothing twice
    assert list(dict.fromkeys(e["order_id"] for e in got)) == ids  # nothing missing


def _create_orders(n: int) -> list[str]:
    from app.database import SessionLocal
    from app.dispatch import DispatchService
    from app.schemas import OrderCreate

    with SessionLocal() as session:
        svc = DispatchService(get_settings())
        return [svc.create_order(session, OrderCreate(**ORDER))[0].id for _ in range(n)]


def test_events_committed_during_replay_are_delivered_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concurrent writer commits right after the first replay read (missed by
    it, live copy dropped while paused) and right before the final read (seen
    by it *and* queued live): each must arrive exactly once, in order."""
    first = client.post("/orders", json=ORDER, headers=BOOT).json()["id"]
    real = main_module._events_after
    calls: list[list[str]] = []

    def events_after(since: int, limit: int) -> list[dict[str, Any]]:
        if len(calls) == 1:
            calls.append(_create_orders(1))  # before the final pass reads
            return real(since, limit)
        rows = real(since, limit)
        if not calls:
            calls.append(_create_orders(1))  # after the first pass read
        return rows

    monkeypatch.setattr(main_module, "_events_after", events_after)
    per_order = len(client.get(f"/orders/{first}/events", headers=BOOT).json())
    with client.websocket_connect("/ws/orders?since=0", headers=BOOT) as ws:
        seen = [ws.receive_json() for _ in range(3 * per_order)]
        marker = client.post("/orders", json=ORDER, headers=BOOT).json()["id"]
        seen += [ws.receive_json() for _ in range(per_order)]
    event_ids = [e["id"] for e in seen]
    assert event_ids == sorted(set(event_ids))  # in order, nothing twice
    expected = [first, calls[0][0], calls[1][0], marker]
    assert list(dict.fromkeys(e["order_id"] for e in seen)) == expected


def test_a_burst_during_a_long_replay_does_not_overflow_the_live_buffer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, set_env: Callable[..., None]
) -> None:
    """Before, live events were buffered during replay: a burst larger than the
    buffer closed a client that would have received the events anyway."""
    set_env(ws_max_buffered_events="10")
    first = client.post("/orders", json=ORDER, headers=BOOT).json()["id"]
    real = main_module._events_after
    burst: list[str] = []

    def events_after(since: int, limit: int) -> list[dict[str, Any]]:
        rows = real(since, limit)
        if not burst:
            burst.extend(_create_orders(15))  # 30 events > 10-event buffer
        return rows

    monkeypatch.setattr(main_module, "_events_after", events_after)
    per_order = len(client.get(f"/orders/{first}/events", headers=BOOT).json())
    with client.websocket_connect("/ws/orders?since=0", headers=BOOT) as ws:
        seen = [ws.receive_json() for _ in range(16 * per_order)]
        # ...and the connection is still live afterwards (not closed as overflowed).
        marker = client.post("/orders", json=ORDER, headers=BOOT).json()["id"]
        seen += [ws.receive_json() for _ in range(per_order)]
    assert list(dict.fromkeys(e["order_id"] for e in seen)) == [first, *burst, marker]


def test_paused_subscription_drops_events_but_not_control_messages() -> None:
    sub = Subscription(maxsize=1)
    sub.paused = True
    for i in range(5):
        sub._put({"type": "order_event", "id": i})
    assert sub.queue.empty() and not sub.overflowed  # no overflow from a burst
    sub.paused = False
    sub._put({"type": "order_event", "id": 9})
    assert sub.queue.get_nowait()["id"] == 9
