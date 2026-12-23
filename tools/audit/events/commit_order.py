"""Prototype fix B2: draw event ids at commit time, under an event-order lock.

SUPERSEDED: the fix is now in ``app/events.py`` (``stage_order_event``). Kept as
the record of the prototype that was measured; ``--patch commit-order`` is
only meaningful against code from before that change.

Not used by the application; installed by ``--patch commit-order`` (in the
harness process) and by ``tools.audit.events.patched_app`` (in the uvicorn
servers it starts). It changes exactly one thing:

* ``DispatchService._record`` no longer INSERTs the ``order_events`` row (which
  drew the id from the sequence mid-transaction). It stages the values.
* A ``before_commit`` hook, placed ahead of the app's NOTIFY hook, takes a
  transaction-scoped advisory lock (``EVENT_ORDER_LOCK_KEY``), INSERTs the
  staged rows (drawing their ids) and queues the messages for delivery. The
  lock is held until the transaction ends.

Why it is correct: PostgreSQL makes a transaction visible *before* it releases
its locks (``ProcArrayEndTransaction`` precedes lock release in
``CommitTransaction``). So the next transaction to take the lock draws a larger
id and can only become visible after every smaller id is visible. Ids are then
assigned in commit (= visibility) order, which gives:

* ``?since=<id>`` resume and the listener's ``id > last`` back-fill are exact;
* NOTIFY order (commit order) equals id order, so live delivery is in id order.

It also fixes ``savepoint_drops_event``: a SAVEPOINT rollback discards only
the events staged inside that savepoint.

The wire format, the ``id`` field and ``?since=`` keep their meaning: no API
change. SQLite already serialises writers, so the lock is skipped there.

Cost: event-producing commits are serialised (including their WAL flush).
PostgreSQL's NOTIFY already does that -- ``PreCommit_Notify`` holds a
database-wide lock until after commit so the notification queue is in commit
order -- so the extra cost is small; ``fix_cost`` measures it.
"""

from __future__ import annotations

from typing import Any

EVENT_ORDER_LOCK_KEY = 7_142_003
_STAGED = "events_prototype_staged"
_installed = False


def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True

    from sqlalchemy import event as sa_event
    from sqlalchemy import insert, text
    from sqlalchemy.orm import Session

    from app import dispatch
    from app.database import SessionLocal
    from app.events import BUS_OVERRIDE_KEY, record_event
    from app.models import OrderEvent
    from app.state_machine import OrderStatus

    def _record(
        self: Any,
        session: Session,
        order: Any,
        previous: OrderStatus | None,
        *,
        actor: str,
        reason: str | None = None,
    ) -> None:
        if not session.in_transaction():
            session.begin()
        session.info.setdefault(_STAGED, []).append(
            {
                "order_id": order.id,
                "type": "order_status",
                "from_status": previous.value if previous is not None else None,
                "to_status": order.status.value,
                "courier_id": order.courier_id,
                "actor": actor,
                "reason": reason,
                "payload": {"eta_minutes": order.eta_minutes, "distance_km": order.distance_km},
                "occurred_at": self.clock(),
            }
        )
        session.info[BUS_OVERRIDE_KEY] = self.bus
        dispatch.order_transitions_total.labels(to_status=order.status.value).inc()

    dispatch.DispatchService._record = _record  # type: ignore[method-assign]

    @sa_event.listens_for(SessionLocal, "before_commit", insert=True)
    def _insert_at_commit(session: Session) -> None:
        staged = session.info.pop(_STAGED, None)
        if not staged:
            return
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": EVENT_ORDER_LOCK_KEY})
        for values in staged:
            new_id = session.execute(
                insert(OrderEvent).values(**values).returning(OrderEvent.id)
            ).scalar_one()
            record_event(session, dispatch.event_message(OrderEvent(id=new_id, **values)))

    # Savepoint-aware discard. SQLAlchemy fires after_rollback for SAVEPOINT
    # rollbacks too; the app's own hook then drops every pending event of the
    # outer transaction (see ordering.savepoint_drops_event). Here a savepoint
    # rollback only drops what was staged after the savepoint began.
    marks: dict[int, int] = {}

    @sa_event.listens_for(SessionLocal, "after_transaction_create")
    def _mark(session: Session, transaction: Any) -> None:
        if transaction.nested:
            marks[id(transaction)] = len(session.info.get(_STAGED, ()))

    @sa_event.listens_for(SessionLocal, "after_transaction_end")
    def _unmark(session: Session, transaction: Any) -> None:
        marks.pop(id(transaction), None)

    @sa_event.listens_for(SessionLocal, "after_rollback")
    def _discard(session: Session) -> None:
        nested = session.get_nested_transaction()
        if nested is not None and id(nested) in marks:
            del session.info.get(_STAGED, [])[marks[id(nested)] :]
        else:
            session.info.pop(_STAGED, None)
