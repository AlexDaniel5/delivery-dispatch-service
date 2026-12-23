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


def test_savepoint_rollback_keeps_the_outer_transactions_events(
    session: Session, bus: EventBus
) -> None:
    # Regression: SQLAlchemy fires after_rollback for a savepoint rollback too,
    # and the handler discarded every pending event of the transaction. A lost
    # assignment claim (savepoint) silently dropped the order's "created" event
    # from the live stream although it was committed (and visible to replay).
    from app.events import BUS_OVERRIDE_KEY

    sub = bus.subscribe()
    session.info[BUS_OVERRIDE_KEY] = bus
    record_event(session, {"type": "order_status", "id": 1})
    with pytest.raises(RuntimeError), session.begin_nested():
        record_event(session, {"type": "order_status", "id": 2})  # rolled back
        raise RuntimeError
    with session.begin_nested():
        record_event(session, {"type": "order_status", "id": 3})  # released
    with pytest.raises(RuntimeError), session.begin_nested():
        with session.begin_nested():
            # Released into a savepoint that then rolls back: discarded too.
            record_event(session, {"type": "order_status", "id": 4})
        raise RuntimeError
    session.commit()
    assert [e["id"] for e in _drain(sub)] == [1, 3]


def test_lost_assignment_claim_still_publishes_the_created_event(
    session: Session, service: DispatchService, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models import Courier
    from app.state_machine import CourierStatus

    add_courier(session, lat=0.0, lon=0.0)
    session.commit()
    sub = bus.subscribe()
    orig = DispatchService._set_order

    def lose_claim(self: DispatchService, sess: Session, *a: object, **k: object) -> bool:
        # The courier goes offline in a concurrent transaction mid-claim, so the
        # savepoint rolls back.
        sess.execute(
            Courier.__table__.update()
            .where(Courier.id == "c1")
            .values(status=CourierStatus.OFFLINE)
        )
        return orig(self, sess, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(DispatchService, "_set_order", lose_claim)
    order, _ = service.create_order(session, NEAR)
    assert order.courier_id is None  # the claim really was lost
    committed = session.scalars(
        select(OrderEvent.id).where(OrderEvent.order_id == order.id).order_by(OrderEvent.id)
    ).all()
    assert committed  # not vacuous
    assert [e["id"] for e in _drain(sub)] == list(committed)


@requires_postgres
def test_event_ids_are_drawn_in_commit_order() -> None:
    # Regression (tools/audit/events FINDINGS 1): ids drawn mid-transaction let
    # a later-committing transaction publish a *smaller* id after a client had
    # seen a larger one, so ?since= resume and the listener's back-fill skipped
    # it forever. Now: the first transaction draws its id at commit and, until
    # it is visible, a second committer must wait (the event-order lock).
    import threading

    from sqlalchemy import event as sa_event

    from app.database import SessionLocal
    from app.events import stage_order_event
    from app.models import Order, utcnow

    with SessionLocal() as s:
        s.add(Order(id="o-commit-order", pickup_lat=0, pickup_lon=0, dropoff_lat=0, dropoff_lon=0))
        s.commit()

    def values(note: str) -> dict[str, object]:
        return {
            "order_id": "o-commit-order", "type": "order_status", "from_status": None,
            "to_status": "pending", "courier_id": None, "actor": "test", "reason": note,
            "payload": None, "occurred_at": utcnow(),
        }  # fmt: skip

    drawn, release = threading.Event(), threading.Event()
    first = SessionLocal()
    stage_order_event(first, values("first"))

    def pause_after_drawing(_: Session) -> None:  # runs after the app's hook
        drawn.set()
        release.wait(10)

    sa_event.listen(first, "before_commit", pause_after_drawing)
    t1 = threading.Thread(target=first.commit)
    t1.start()
    assert drawn.wait(10)

    second_done = threading.Event()

    def second() -> None:
        with SessionLocal() as s:
            stage_order_event(s, values("second"))
            s.commit()
        second_done.set()

    t2 = threading.Thread(target=second)
    t2.start()
    # While the first id is drawn but not yet visible, nobody may commit a later id.
    assert not second_done.wait(1.0)
    release.set()
    t1.join(10)
    t2.join(10)
    first.close()
    assert second_done.is_set()
    with SessionLocal() as s:
        rows = s.scalars(
            select(OrderEvent)
            .where(OrderEvent.order_id == "o-commit-order")
            .order_by(OrderEvent.id)
        ).all()
    assert [r.reason for r in rows] == ["first", "second"]
