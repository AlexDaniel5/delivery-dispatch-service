"""Concurrency regression tests (PostgreSQL only).

Each test recreates a race the audit reproduced against the original code and
checks the outcome *and* the full invariant set (``app.invariants``). Threads
are released together by a barrier and use separate sessions/connections, as
concurrent requests do. The original code failed these at the rates noted
(see PROJECT_IMPROVEMENT_ROADMAP.md, D1-D3, D17, D18); a regression typically
fails within the first few rounds.

Heavier, longer versions live in ``tools/audit/races``.
"""

from __future__ import annotations

import random
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.dispatch import (
    ConcurrentUpdateError,
    CourierBusyError,
    DispatchError,
    DispatchService,
)
from app.invariants import check_invariants
from app.models import Courier, Order, OrderEvent
from app.schemas import CourierCreate, OrderCreate
from app.state_machine import CourierStatus, InvalidTransitionError, OrderStatus
from tests.conftest import add_courier, add_order, requires_postgres

pytestmark = requires_postgres

ROUNDS = 8
ORDER = OrderCreate(pickup_lat=0.0, pickup_lon=0.0, dropoff_lat=0.01, dropoff_lon=0.01)


def _race(n: int, fn: Callable[[Session, int], Any]) -> list[Any]:
    """Run ``fn(session, i)`` in ``n`` threads released at the same moment.

    Returns each call's result, or the exception it raised.
    """
    barrier = threading.Barrier(n)

    def run(i: int) -> Any:
        with SessionLocal() as s:
            barrier.wait()
            try:
                return fn(s, i)
            except Exception as exc:  # collected for assertions
                return exc

    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(run, range(n)))


def _assert_consistent(session: Session, *, quiescent: bool = True) -> None:
    session.expire_all()
    assert check_invariants(session, quiescent=quiescent) == []


def _reset(session: Session) -> None:
    session.rollback()
    for table in (OrderEvent, Order, Courier):
        session.query(table).delete()
    session.commit()


def _service() -> DispatchService:
    return DispatchService()


def test_one_courier_many_orders_assigns_exactly_once(session: Session) -> None:
    # D1: every concurrent create_order picked the same courier; one order
    # each made the courier "busy", leaving 2+ orders assigned to it.
    for _ in range(ROUNDS):
        _reset(session)
        add_courier(session, courier_id="c1")
        results = _race(8, lambda s, i: _service().create_order(s, ORDER)[0].id)
        assert not [r for r in results if isinstance(r, Exception)]
        statuses = session.execute(select(Order.status, func.count()).group_by(Order.status)).all()
        assert dict(statuses) == {OrderStatus.ASSIGNED: 1, OrderStatus.QUEUED: 7}
        _assert_consistent(session)


def test_couriers_registering_together_drain_the_whole_queue(session: Session) -> None:
    # D17: with 5 queued orders and 5 couriers registering at once, ~half the
    # orders stayed queued forever while couriers were stuck "busy".
    for _ in range(ROUNDS):
        _reset(session)
        for i in range(5):
            add_order(session, order_id=f"o{i}", status=OrderStatus.QUEUED)
        results = _race(
            5,
            lambda s, i: _service().register_courier(
                s, CourierCreate(name=f"c{i}", lat=0.0, lon=0.001 * i)
            ),
        )
        assert not [r for r in results if isinstance(r, Exception)]
        assigned = session.scalar(
            select(func.count()).select_from(Order).where(Order.status == OrderStatus.ASSIGNED)
        )
        assert assigned == 5
        _assert_consistent(session)


def test_couriers_freeing_up_together_drain_the_queue(session: Session) -> None:
    # Same deadlock, triggered by deliveries instead of registrations.
    for _ in range(ROUNDS):
        _reset(session)
        svc = _service()
        ids = []
        for i in range(4):
            add_courier(session, courier_id=f"c{i}", lon=0.001 * i)
            order, _ = svc.create_order(session, ORDER)
            svc.advance_order(session, order, OrderStatus.PICKED_UP)
            ids.append(order.id)
        for _ in range(4):
            svc.create_order(session, ORDER)  # queued behind busy couriers
        results = _race(4, lambda s, i: _service().advance_order(s, ids[i], OrderStatus.DELIVERED))
        assert not [r for r in results if isinstance(r, Exception)]
        assigned = session.scalar(
            select(func.count()).select_from(Order).where(Order.status == OrderStatus.ASSIGNED)
        )
        assert assigned == 4
        _assert_consistent(session)


def test_cancel_versus_deliver_has_one_winner(session: Session) -> None:
    # D2: both transitions validated against the same stale status; the later
    # write won, "resurrecting" a delivered order as cancelled (or vice versa)
    # and releasing the courier twice.
    for _ in range(ROUNDS):
        _reset(session)
        svc = _service()
        add_courier(session, courier_id="c1")
        order, _ = svc.create_order(session, ORDER)
        svc.advance_order(session, order, OrderStatus.PICKED_UP)
        targets = [OrderStatus.DELIVERED, OrderStatus.CANCELLED]
        results = _race(2, lambda s, i: _service().advance_order(s, order.id, targets[i]))
        winners = [r for r in results if not isinstance(r, Exception)]
        losers = [r for r in results if isinstance(r, Exception)]
        assert len(winners) == 1
        assert len(losers) == 1 and isinstance(losers[0], InvalidTransitionError)
        session.expire_all()
        final = session.get(Order, order.id)
        assert final is not None and final.status == winners[0].status
        assert final.courier_id == "c1"  # history is kept
        _assert_consistent(session)


def test_duplicate_status_requests_apply_once(session: Session) -> None:
    for _ in range(ROUNDS):
        _reset(session)
        svc = _service()
        add_courier(session, courier_id="c1")
        order, _ = svc.create_order(session, ORDER)
        results = _race(
            4, lambda s, i: _service().advance_order(s, order.id, OrderStatus.PICKED_UP)
        )
        assert sum(not isinstance(r, Exception) for r in results) == 1
        assert all(
            isinstance(r, InvalidTransitionError | ConcurrentUpdateError)
            for r in results
            if isinstance(r, Exception)
        )
        _assert_consistent(session)


def test_courier_offline_versus_assignment(session: Session) -> None:
    # D3/D18: an assignment and the courier going offline interleaved, leaving
    # an assigned order with an offline courier (or a courier "offline" while
    # holding an order).
    outcomes = set()
    for _ in range(ROUNDS * 2):
        _reset(session)
        add_courier(session, courier_id="c1")
        add_courier(session, courier_id="c2", lon=0.05)

        def act(s: Session, i: int) -> Any:
            if i == 0:
                return _service().update_courier(s, "c1", status=CourierStatus.OFFLINE)
            return _service().create_order(s, ORDER)[0]

        results = _race(2, act)
        assert not [r for r in results if isinstance(r, Exception)], results
        session.expire_all()
        order = session.execute(select(Order)).scalar_one()
        # Whatever the interleaving, the order ends with an online courier.
        assert order.status == OrderStatus.ASSIGNED
        outcomes.add(order.courier_id)
        _assert_consistent(session)
    # Both interleavings are possible; we only require each to be consistent.
    assert outcomes <= {"c1", "c2"}


def test_same_idempotency_key_creates_one_order(session: Session) -> None:
    # D9-adjacent: concurrent retries with one key must yield one order.
    for r in range(ROUNDS):
        _reset(session)
        add_courier(session, courier_id="c1")
        results = _race(6, lambda s, i: _service().create_order(s, ORDER, f"key-{r}"))
        assert not [x for x in results if isinstance(x, Exception)], results
        ids = {order.id for order, _ in results}
        created = [c for _, c in results if c]
        assert len(ids) == 1 and len(created) == 1
        assert session.scalar(select(func.count()).select_from(Order)) == 1
        _assert_consistent(session)


def test_random_mixed_workload_stays_consistent(session: Session) -> None:
    """Randomised soak: every API command at once, then a full invariant check."""
    _reset(session)
    rng = random.Random(1234)
    svc = _service()
    for i in range(6):
        add_courier(session, courier_id=f"c{i}", lat=rng.uniform(0, 0.05), lon=rng.uniform(0, 0.05))
    for _ in range(6):
        svc.create_order(session, ORDER)

    def worker(s: Session, i: int) -> int:
        local = random.Random(i)
        errors = 0
        for _ in range(25):
            op = local.random()
            try:
                if op < 0.3:
                    _service().create_order(
                        s,
                        OrderCreate(
                            pickup_lat=local.uniform(0, 0.05),
                            pickup_lon=local.uniform(0, 0.05),
                            dropoff_lat=0.0,
                            dropoff_lon=0.0,
                        ),
                    )
                else:
                    orders = s.execute(
                        select(Order.id, Order.status).where(
                            Order.status.notin_([OrderStatus.DELIVERED, OrderStatus.CANCELLED])
                        )
                    ).all()
                    couriers = s.execute(select(Courier.id)).scalars().all()
                    if op < 0.75 and orders:
                        oid, st = local.choice(orders)
                        target = {
                            OrderStatus.ASSIGNED: OrderStatus.PICKED_UP,
                            OrderStatus.PICKED_UP: OrderStatus.DELIVERED,
                        }.get(st, OrderStatus.CANCELLED)
                        if local.random() < 0.15:
                            target = OrderStatus.CANCELLED
                        _service().advance_order(s, oid, target)
                    elif couriers:
                        cid = local.choice(couriers)
                        status = local.choice(
                            [CourierStatus.AVAILABLE, CourierStatus.OFFLINE, None]
                        )
                        kwargs: dict[str, Any] = {"status": status}
                        if status != CourierStatus.OFFLINE and local.random() < 0.5:
                            kwargs.update(lat=local.uniform(0, 0.05), lon=local.uniform(0, 0.05))
                        _service().update_courier(s, cid, **kwargs)
            except (DispatchError, InvalidTransitionError, CourierBusyError):
                errors += 1  # expected business conflicts (409s)
                s.rollback()
        return errors

    results = _race(8, worker)
    unexpected = [r for r in results if isinstance(r, Exception)]
    assert not unexpected, unexpected
    _assert_consistent(session)


def test_sweep_repairs_injected_corruption(session: Session) -> None:
    """The sweep releases stranded couriers and re-dispatches orphaned orders."""
    _reset(session)
    # A courier stuck busy with nothing (the D17 symptom) ...
    add_courier(session, courier_id="stuck", status=CourierStatus.BUSY)
    # ... and an order "assigned" to a courier who doesn't hold it.
    add_courier(session, courier_id="other", lon=0.02, status=CourierStatus.OFFLINE)
    add_order(session, order_id="orphan", status=OrderStatus.ASSIGNED, courier_id="other")
    # A picked-up order whose courier doesn't hold it can't be fixed
    # automatically. (Two active orders for one courier can't even be created:
    # the partial unique index rejects it.)
    add_courier(session, courier_id="gone", lon=0.03, status=CourierStatus.OFFLINE)
    add_order(session, order_id="lost", status=OrderStatus.PICKED_UP, courier_id="gone")
    assert check_invariants(session)  # corrupted

    reports = _race(3, lambda s, i: _service().sweep(s))  # concurrent sweeps are safe
    assert not [r for r in reports if isinstance(r, Exception)]
    released = sum(len(r.released_couriers) for r in reports)
    requeued = sum(len(r.requeued_orders) for r in reports)
    assert (released, requeued) == (1, 1)
    session.expire_all()
    orphan = session.get(Order, "orphan")
    assert orphan is not None
    assert (orphan.status, orphan.courier_id) == (OrderStatus.ASSIGNED, "stuck")
    assert all(r.needs_attention == ["lost"] for r in reports)
    remaining = check_invariants(session)
    assert remaining and all("lost" in p for p in remaining)


@pytest.mark.parametrize("policy", ["greedy_fifo", "cost", "matching"])
def test_every_policy_is_race_free(
    session: Session, set_env: Callable[..., None], policy: str
) -> None:
    set_env(dispatch_policy=policy)
    for _ in range(3):
        _reset(session)
        for i in range(4):
            add_order(session, order_id=f"o{i}", status=OrderStatus.QUEUED)
        _race(
            4,
            lambda s, i: _service().register_courier(
                s, CourierCreate(name=f"c{i}", lat=0.0, lon=0.001 * i)
            ),
        )
        _race(4, lambda s, i: _service().create_order(s, ORDER))
        _assert_consistent(session)


def test_going_offline_locks_the_order_before_the_courier(session: Session) -> None:
    """Lock order matches advance_order (order, then courier), so "courier goes
    offline" and "cancel its order" cannot deadlock. Deterministic: while the
    order's row lock is held elsewhere, the offline request must wait on it
    *without* holding the courier row."""
    from sqlalchemy import text

    svc = DispatchService()
    add_courier(session, courier_id="c1")
    order, _ = svc.create_order(session, ORDER)
    assert order.courier_id == "c1"
    with SessionLocal() as holder, SessionLocal() as probe:
        holder.execute(text("SELECT 1 FROM orders WHERE id = :i FOR UPDATE"), {"i": order.id})
        done = threading.Event()

        def go_offline() -> None:
            with SessionLocal() as s:
                svc.update_courier(s, "c1", status=CourierStatus.OFFLINE)
            done.set()

        worker = threading.Thread(target=go_offline)
        worker.start()
        try:
            assert not done.wait(0.5)  # blocked on the order lock
            # The courier row is not locked meanwhile (NOWAIT raises if it is).
            probe.execute(text("SELECT 1 FROM couriers WHERE id = 'c1' FOR UPDATE NOWAIT"))
            probe.rollback()
        finally:
            holder.rollback()
            worker.join(10)
    assert done.is_set()
    session.expire_all()
    assert session.get(Order, order.id).status == OrderStatus.QUEUED  # type: ignore[union-attr]
    assert check_invariants(session) == []


def test_offline_and_cancel_race_without_deadlocks(session: Session) -> None:
    """The original lock-order inversion deadlocked here in most rounds (each
    deadlock costs ~1 s before PostgreSQL aborts one side and it retries)."""
    import time

    svc = DispatchService()
    for r in range(ROUNDS):
        cid = f"c{r}"
        add_courier(session, courier_id=cid, lat=10.0 + r, lon=10.0)
        order, _ = svc.create_order(
            session,
            OrderCreate(
                pickup_lat=10.0 + r, pickup_lon=10.0, dropoff_lat=10.01 + r, dropoff_lon=10.0
            ),
        )
        assert order.courier_id == cid
        t0 = time.monotonic()
        _race(
            2,
            lambda s, i, o=order.id, c=cid: (
                svc.update_courier(s, c, status=CourierStatus.OFFLINE)
                if i == 0
                else svc.advance_order(s, o, OrderStatus.CANCELLED)
            ),
        )
        assert time.monotonic() - t0 < 0.8, f"round {r}: stalled (deadlock detection)"
        session.expire_all()
        assert check_invariants(session) == []


@pytest.mark.parametrize("snapshot", [True, False], ids=["snapshot", "read_committed"])
def test_invariant_check_sees_one_snapshot(session: Session, snapshot: bool) -> None:
    """A consistent commit (an order created and assigned) landing between the
    checker's statements is not a violation. Under READ COMMITTED the checker
    sees half of it; ``check_invariants_snapshot`` must not."""
    from sqlalchemy import event

    from app.invariants import check_invariants_snapshot

    svc = DispatchService()
    add_courier(session, courier_id="c1")
    add_courier(session, courier_id="c2", lat=1.0)
    svc.create_order(session, ORDER)  # some state before the check
    committed = {"n": 0}

    with SessionLocal() as checker:
        conn = checker.connection()

        def interleave(*_a: Any) -> None:
            committed["n"] += 1
            if committed["n"] == 2:  # after the checker's first read
                with SessionLocal() as other:
                    svc.create_order(
                        other,
                        OrderCreate(
                            pickup_lat=1.0, pickup_lon=0.0, dropoff_lat=1.01, dropoff_lon=0.0
                        ),
                    )

        checker.rollback()
        event.listen(conn.engine, "before_cursor_execute", interleave)
        try:
            check = check_invariants_snapshot if snapshot else check_invariants
            problems = check(checker)
        finally:
            event.remove(conn.engine, "before_cursor_execute", interleave)
    assert committed["n"] > 2
    # Without the snapshot the same interleaving shows a false violation:
    # the test can tell the two apart.
    assert (problems == []) is snapshot, problems
