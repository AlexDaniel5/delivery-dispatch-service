"""Requests must give their pooled connection back before FastAPI serializes
the response.

For sync endpoints FastAPI validates the response in a *second* threadpool hop.
A session still inside a transaction then keeps a pooled connection while that
request waits for a thread, and threads wait for connections: with the
defaults (40 threads, 10+30 connections) the service deadlocked under load
until the 10 s pool timeout (tools/audit/scale/FINDINGS.md, measured p99 68.9 s
-> 375 ms with the connection released).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import fastapi.routing
import pytest
from fastapi.testclient import TestClient

from app.database import get_engine

ORDER = {"pickup_lat": 0.0, "pickup_lon": 0.0, "dropoff_lat": 0.01, "dropoff_lon": 0.01}


@pytest.fixture
def checked_out_at_serialization(
    monkeypatch: pytest.MonkeyPatch, set_env: Callable[..., None]
) -> list[int]:
    set_env(sweep_interval_seconds="0")  # no background sweep holding connections
    seen: list[int] = []
    real = fastapi.routing.serialize_response

    async def spy(**kwargs: Any) -> Any:
        seen.append(get_engine().pool.checkedout())  # type: ignore[attr-defined]
        return await real(**kwargs)

    monkeypatch.setattr(fastapi.routing, "serialize_response", spy)
    return seen


def test_every_data_endpoint_releases_its_connection_before_serializing(
    client: TestClient, checked_out_at_serialization: list[int]
) -> None:
    courier = client.post("/couriers", json={"name": "A", "lat": 0.0, "lon": 0.0}).json()
    order = client.post("/orders", json=ORDER).json()
    client.get("/couriers")
    client.get(f"/couriers/{courier['id']}")
    client.patch(f"/couriers/{courier['id']}", json={"lat": 0.001, "lon": 0.0})
    client.get("/orders")
    client.get(f"/orders/{order['id']}")
    client.get(f"/orders/{order['id']}/events")
    client.post(f"/orders/{order['id']}/status", json={"status": "picked_up"})
    client.get("/admin/api-keys")
    assert len(checked_out_at_serialization) == 10
    assert checked_out_at_serialization == [0] * 10
