"""Tests for the event bus and the events dispatch emits."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dispatch import DispatchService
from app.events import EventBus, Subscription, record_event
from app.models import OrderEvent
from app.schemas import OrderCreate
from app.state_machine import OrderStatus
from tests.conftest import add_courier, requires_postgres

NEAR = OrderCreate(pickup_lat=0.0, pickup_lon=0.0, dropoff_lat=0.01, dropoff_lon=0.01)


@pytest.fixture(autouse=True)
def _local_transport(set_env: Callable[..., None]) -> None:
    # These tests check event semantics through an injected bus, which needs
    # in-process delivery. The PostgreSQL NOTIFY/LISTEN path is covered end to
    # end by test_postgres_notify_reaches_listener (and by the WebSocket tests).
    set_env(event_transport="local")


def _drain(sub: Subscription) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    while not sub.queue.empty():
        events.append(sub.queue.get_nowait())
    return events


def test_subscribe_and_publish_inline() -> None:
    bus = EventBus()
    sub = bus.subscribe()
    bus.publish({"type": "test", "n": 1})
    assert sub.queue.get_nowait() == {"type": "test", "n": 1}


def test_unsubscribe_stops_delivery() -> None:
    bus = EventBus()
    sub = bus.subscribe()
    bus.unsubscribe(sub)
    bus.publish({"type": "test"})
    assert sub.queue.empty()
    assert bus.subscriber_count == 0


def test_fanout_to_multiple_subscribers() -> None:
    bus = EventBus()
    s1, s2 = bus.subscribe(), bus.subscribe()
    bus.publish({"type": "x"})
    assert s1.queue.get_nowait() == {"type": "x"}
    assert s2.queue.get_nowait() == {"type": "x"}


def test_slow_subscriber_is_bounded_and_flagged() -> None:
    # An unbounded queue per slow client was a memory-exhaustion risk (D43).
    bus = EventBus()
    sub = bus.subscribe(maxsize=3)
    for n in range(10):
        bus.publish({"type": "x", "n": n})
    events = _drain(sub)
    assert len(events) == 3
    assert sub.overflowed
    assert events[-1] == {"type": "_overflow"}


def test_close_all_sends_shutdown() -> None:
    bus = EventBus()
    sub = bus.subscribe()
    bus.close_all()
    assert sub.queue.get_nowait() == {"type": "_shutdown"}


async def test_publish_from_another_loop_wakes_waiting_consumer() -> None:
    # Subscribers created on one loop and fed from another thread/loop must be
    # woken promptly (consumer already blocked in queue.get()).
    bus = EventBus()
    sub = bus.subscribe()
    waiter = asyncio.ensure_future(sub.queue.get())
    await asyncio.sleep(0)
    await asyncio.to_thread(lambda: asyncio.run(_publish_async(bus)))
    assert await asyncio.wait_for(waiter, timeout=2) == {"type": "other-loop"}


async def _publish_async(bus: EventBus) -> None:
    bus.publish({"type": "other-loop"})


async def test_publish_from_worker_thread_reaches_loop() -> None:
    bus = EventBus()
    sub = bus.subscribe()
    await asyncio.to_thread(bus.publish, {"type": "t"})
    assert await asyncio.wait_for(sub.queue.get(), timeout=2) == {"type": "t"}


def test_create_order_publishes_status_events(
    session: Session, service: DispatchService, bus: EventBus
) -> None:
    sub = bus.subscribe()
    add_courier(session, lat=0.0, lon=0.0)
    order, _ = service.create_order(session, NEAR)

    events = _drain(sub)
    assert [e["status"] for e in events] == ["pending", "assigned"]
    assert [e["previous_status"] for e in events] == [None, "pending"]
    assert all(e["order_id"] == order.id for e in events)
    ids = [e["id"] for e in events]
    assert ids == sorted(ids) and len(set(ids)) == 2
    assert events[1]["courier_id"] == "c1"


def test_events_are_persisted_with_matching_ids(
    session: Session, service: DispatchService, bus: EventBus
) -> None:
    sub = bus.subscribe()
    add_courier(session, lat=0.0, lon=0.0)
    order, _ = service.create_order(session, NEAR)
    service.advance_order(session, order, OrderStatus.PICKED_UP)
    service.advance_order(session, order, OrderStatus.DELIVERED)
    live = _drain(sub)
    rows = session.execute(select(OrderEvent).order_by(OrderEvent.id)).scalars().all()
    assert [(r.id, r.to_status) for r in rows] == [(e["id"], e["status"]) for e in live]
    assert [r.to_status for r in rows] == ["pending", "assigned", "picked_up", "delivered"]


def test_transition_event_includes_previous_status(
    session: Session, service: DispatchService, bus: EventBus
) -> None:
    add_courier(session, lat=0.0, lon=0.0)
    order, _ = service.create_order(session, NEAR)
    sub = bus.subscribe()
    service.advance_order(session, order, OrderStatus.PICKED_UP)
    event = sub.queue.get_nowait()
    assert event["status"] == "picked_up"
    assert event["previous_status"] == "assigned"
    assert sub.queue.empty()


def test_failed_transition_emits_nothing(
    session: Session, service: DispatchService, bus: EventBus
) -> None:
    from app.state_machine import InvalidTransitionError

    add_courier(session, lat=0.0, lon=0.0)
    order, _ = service.create_order(session, NEAR)
    sub = bus.subscribe()
    with pytest.raises(InvalidTransitionError):
        service.advance_order(session, order, OrderStatus.DELIVERED)
    assert sub.queue.empty()


def test_rolled_back_events_are_not_delivered(session: Session, bus: EventBus) -> None:
    # Events used to be published before/independently of commit, so clients
    # could see changes that never happened (D16).
    from app.events import BUS_OVERRIDE_KEY

    sub = bus.subscribe()
    session.info[BUS_OVERRIDE_KEY] = bus
    record_event(session, {"type": "order_status", "id": 1})
    session.rollback()
    assert sub.queue.empty()
    # ... and a later, unrelated commit doesn't flush the discarded event.
    session.info[BUS_OVERRIDE_KEY] = bus
    session.commit()
    assert sub.queue.empty()


@requires_postgres
async def test_postgres_notify_reaches_listener(set_env: Callable[..., None]) -> None:
    """Committed changes reach every process via NOTIFY; rolled-back ones don't."""
    from app.database import SessionLocal, libpq_conninfo
    from app.events import PostgresEventListener

    set_env(event_transport="postgres")
    bus = EventBus()
    sub = bus.subscribe()
    listener = PostgresEventListener(libpq_conninfo(), bus)
    listener.start()
    try:
        await asyncio.wait_for(listener.connected.wait(), timeout=5)

        def work() -> str:
            with SessionLocal() as s:
                add_courier(s, lat=0.0, lon=0.0)
                svc = DispatchService()
                order, _ = svc.create_order(s, NEAR)
                # A rolled-back transaction must not notify.
                record_event(s, {"type": "order_status", "id": -1})
                s.rollback()
                return order.id

        order_id = await asyncio.to_thread(work)
        got = [await asyncio.wait_for(sub.queue.get(), timeout=5) for _ in range(2)]
        assert [(e["order_id"], e["status"]) for e in got] == [
            (order_id, "pending"),
            (order_id, "assigned"),
        ]
        await asyncio.sleep(0.3)
        assert sub.queue.empty()
    finally:
        await listener.stop()


async def test_listener_deduplicates_and_backfills() -> None:
    # After a reconnect the listener re-reads missed events; an event that also
    # arrives as a notification must be delivered once.
    from app.events import PostgresEventListener

    bus = EventBus()
    sub = bus.subscribe()
    asked: list[int] = []

    def backfill(since: int, limit: int) -> list[dict[str, object]]:
        asked.append(since)
        return [{"type": "order_status", "id": i} for i in range(since + 1, since + 4)]

    listener = PostgresEventListener("unused", bus, backfill=backfill)
    listener._publish({"type": "order_status", "id": 10})
    listener._publish({"type": "order_status", "id": 10})  # duplicate notification
    await listener._catch_up()  # as after a reconnect
    listener._publish({"type": "order_status", "id": 12})  # late notification of a backfilled id
    listener._publish({"type": "order_status", "id": 14})
    ids = [e["id"] for e in _drain(sub)]
    assert asked == [10]
    assert ids == [10, 11, 12, 13, 14]
