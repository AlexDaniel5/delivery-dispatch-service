"""Order-status events: recorded transactionally, delivered after commit.

Flow
----
1. Dispatch code writes an ``order_events`` row and calls :func:`record_event`
   inside the business transaction.
2. On commit the event is delivered:

   * ``local`` transport: published straight to this process's :class:`EventBus`.
   * ``postgres`` transport: a ``pg_notify`` is issued just before commit.
     PostgreSQL only delivers notifications of committed transactions, so an
     event is published *if and only if* its state change committed. Every API
     process runs a :class:`PostgresEventListener` that LISTENs and fans events
     out to its own WebSocket subscribers -- so clients see every event no
     matter which worker or replica handled the request (audit finding D10).

3. On rollback, recorded events are discarded.

The event id is the ``order_events`` primary key; WebSocket clients that miss
events (reconnect, overflow) can resume from the last id they saw.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from sqlalchemy import event as sa_event
from sqlalchemy import insert, text
from sqlalchemy.orm import Session, sessionmaker

from app.models import OrderEvent

logger = logging.getLogger("events")

NOTIFY_CHANNEL = "dispatch_order_events"
_PENDING_KEY = "dispatch_pending_events"
_STAGED_KEY = "dispatch_staged_order_events"
# session.info key: the authenticated principal of the request (app.auth); it is
# recorded on the events of the changes that request makes itself.
PRINCIPAL_KEY = "dispatch_principal"
# Serialises the drawing of event ids at commit (see stage_order_event).
EVENT_ORDER_LOCK_KEY = 7_142_003
# Lets a caller (e.g. a DispatchService built with its own bus) receive the
# events of a transaction on that bus instead of the process-wide one.
BUS_OVERRIDE_KEY = "dispatch_bus"
_SHUTDOWN: dict[str, Any] = {"type": "_shutdown"}


class Subscription:
    """One subscriber's bounded queue, bound to the event loop that created it.

    A consumer that falls more than ``maxsize`` events behind is marked
    ``overflowed`` and should be disconnected; it can resume from its last
    event id instead of the server buffering without limit.
    """

    def __init__(self, maxsize: int) -> None:
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        self.overflowed = False
        # While True, events are dropped instead of queued: the subscriber is
        # replaying from the event log and re-reads them from there afterwards
        # (ids are commit-ordered, so nothing published meanwhile is missed).
        self.paused = False
        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None  # created outside a loop (sync code, tests)

    def offer(self, event: dict[str, Any]) -> None:
        """Deliver ``event`` from any thread or loop."""
        loop = self._loop
        if loop is None or loop.is_closed():
            self._put(event)
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._put(event)
        else:
            # asyncio.Queue isn't thread-safe: hand over to the owning loop,
            # which also wakes a consumer blocked in queue.get().
            with contextlib.suppress(RuntimeError):  # loop closed meanwhile
                loop.call_soon_threadsafe(self._put, event)

    def _put(self, event: dict[str, Any]) -> None:
        if self.overflowed or (self.paused and not is_control(event)):
            return
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            self.overflowed = True
            # Make room for a wake-up so the consumer notices promptly.
            with contextlib.suppress(asyncio.QueueEmpty):
                self.queue.get_nowait()
            self.queue.put_nowait({"type": "_overflow"})


class EventBus:
    """In-process fan-out from sync producers (any thread) to async consumers."""

    def __init__(self) -> None:
        self._subscribers: set[Subscription] = set()
        self._lock = threading.Lock()

    def subscribe(self, maxsize: int = 1000) -> Subscription:
        sub = Subscription(maxsize)
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            self._subscribers.discard(sub)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, event: dict[str, Any]) -> None:
        """Publish ``event`` to all local subscribers, from any thread."""
        with self._lock:
            subscribers = list(self._subscribers)
        for sub in subscribers:
            sub.offer(event)

    def close_all(self) -> None:
        """Wake every subscriber with a shutdown marker (graceful shutdown, D30)."""
        self.publish(_SHUTDOWN)


# Process-wide default bus.
event_bus = EventBus()


def is_control(event: dict[str, Any]) -> bool:
    return str(event.get("type", "")).startswith("_")


# -- transactional recording ---------------------------------------------------


def record_event(session: Session, event: dict[str, Any]) -> None:
    """Queue ``event`` for delivery when ``session``'s transaction commits.

    The event belongs to the current transaction; one is started if none is
    open, so a rollback always discards it rather than leaking it into the next
    unrelated commit.
    """
    if not session.in_transaction():
        session.begin()
    # Tagged with the innermost transaction (savepoint) it was recorded in, so
    # a savepoint rollback discards exactly the events written inside it.
    tx = session.get_nested_transaction() or session.get_transaction()
    session.info.setdefault(_PENDING_KEY, []).append((event, tx))


def _pending(session: Session) -> list[dict[str, Any]]:
    return [ev for ev, _ in session.info.get(_PENDING_KEY, ())]


def stage_order_event(session: Session, values: dict[str, Any]) -> None:
    """Queue an ``order_events`` row to be INSERTed when ``session`` commits.

    Its id is drawn at commit, under ``EVENT_ORDER_LOCK_KEY``, so ids are
    assigned in commit (= visibility) order. Drawing them mid-transaction (as
    an ordinary INSERT does) let a later-committing transaction publish a
    *smaller* id after a client had already seen a larger one: ``?since=``
    resume and the listener's back-fill then skipped it permanently, and live
    delivery arrived out of order (tools/audit/events/FINDINGS.md section 1;
    measured: 19-22% of events missed by an ``id >`` reader under load).

    PostgreSQL makes a transaction visible before releasing its locks, so the
    next lock holder draws a larger id and becomes visible after every smaller
    one. The serialisation is cheap because NOTIFY already serialises the
    commits of notifying transactions. SQLite serialises writers by itself.
    """
    if not session.in_transaction():
        session.begin()
    tx = session.get_nested_transaction() or session.get_transaction()
    session.info.setdefault(_STAGED_KEY, []).append((values, tx))


def event_message(row: OrderEvent) -> dict[str, Any]:
    """The JSON message for an ``order_events`` row (live and replayed alike)."""
    payload = row.payload or {}
    return {
        "id": row.id,
        "type": row.type,
        "order_id": row.order_id,
        "status": row.to_status,
        "previous_status": row.from_status,
        "courier_id": row.courier_id,
        "eta_minutes": payload.get("eta_minutes"),
        "actor": row.actor,
        "actor_principal": row.actor_principal,
        "merchant_id": payload.get("merchant_id"),
        "reason": row.reason,
        "occurred_at": row.occurred_at.isoformat(),
    }


def _insert_staged(session: Session) -> None:
    staged = [values for values, _ in session.info.pop(_STAGED_KEY, ())]
    if not staged:
        return
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": EVENT_ORDER_LOCK_KEY})
    ids = session.scalars(
        insert(OrderEvent).returning(OrderEvent.id, sort_by_parameter_order=True), staged
    ).all()
    for values, new_id in zip(staged, ids, strict=True):
        record_event(session, event_message(OrderEvent(id=new_id, **values)))


def install_session_hooks(
    factory: sessionmaker[Session],
    *,
    transport: Callable[[], str],
    bus: Callable[[], EventBus],
) -> None:
    """Wire commit/rollback hooks on ``factory`` to deliver recorded events.

    ``transport`` and ``bus`` are callables so tests and tools can swap them.
    """

    @sa_event.listens_for(factory, "before_commit")
    def _notify_before_commit(session: Session) -> None:
        _insert_staged(session)
        if transport() != "postgres":
            return
        for ev in _pending(session):
            session.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {"channel": NOTIFY_CHANNEL, "payload": json.dumps(ev, default=str)},
            )

    @sa_event.listens_for(factory, "after_commit")
    def _publish_after_commit(session: Session) -> None:
        events = _pending(session)
        session.info.pop(_PENDING_KEY, None)
        override = session.info.pop(BUS_OVERRIDE_KEY, None)
        if transport() == "postgres":
            return  # delivered by the LISTEN side, in every process
        target = override if isinstance(override, EventBus) else bus()
        for ev in events:
            target.publish(ev)

    # Not "after_rollback": SQLAlchemy fires it for savepoint rollbacks too, and
    # discarding everything there dropped committed events from the live stream
    # (e.g. an order's "created" event after a lost assignment claim).
    @sa_event.listens_for(factory, "after_soft_rollback")
    def _discard_after_rollback(session: Session, previous: Any) -> None:
        # Savepoints only; the outermost transaction is cleared at its end.
        if previous.nested:
            for key in (_PENDING_KEY, _STAGED_KEY):
                kept = []
                for ev, tx in session.info.get(key, ()):
                    t = tx
                    while t is not None and t is not previous:
                        t = t.parent
                    if t is None:  # not recorded inside the rolled-back savepoint
                        kept.append((ev, tx))
                session.info[key] = kept

    @sa_event.listens_for(factory, "after_transaction_end")
    def _clear_at_end(session: Session, transaction: Any) -> None:
        # Whatever ended the outermost transaction (commit already delivered
        # its events; rollback or close discards them), nothing may leak into
        # the next one.
        if transaction.parent is None and not transaction.nested:
            session.info.pop(_PENDING_KEY, None)
            session.info.pop(_STAGED_KEY, None)
            session.info.pop(BUS_OVERRIDE_KEY, None)


# -- PostgreSQL LISTEN side ------------------------------------------------------


Backfill = Callable[[int, int], list[dict[str, Any]]]


class PostgresEventListener:
    """Background task: LISTEN on the notify channel and publish to the local bus.

    Reconnects with backoff if the connection drops. Notifications sent while
    it was disconnected are lost by PostgreSQL, so after every *re*connect it
    re-reads the event log from the last id it published (``backfill``) and
    publishes what it missed. Ids are de-duplicated, so an event arriving both
    ways is delivered once.
    """

    _RECENT = 10_000  # ids remembered for de-duplication
    _BACKFILL_LIMIT = 5_000

    def __init__(
        self,
        conninfo: str,
        bus: EventBus,
        *,
        backfill: Backfill | None = None,
        connect_timeout: float = 5.0,
    ) -> None:
        self._conninfo = conninfo
        self._bus = bus
        self._backfill = backfill
        self._connect_timeout = connect_timeout
        self._task: asyncio.Task[None] | None = None
        self._recent: dict[int, None] = {}  # insertion-ordered set
        self._last_id: int | None = None
        self.connected = asyncio.Event()

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="pg-event-listener")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def _publish(self, event: dict[str, Any]) -> None:
        event_id = event.get("id")
        if isinstance(event_id, int):
            if event_id in self._recent:
                return
            self._recent[event_id] = None
            if len(self._recent) > self._RECENT:
                self._recent.pop(next(iter(self._recent)))
            self._last_id = max(self._last_id or 0, event_id)
        self._bus.publish(event)

    async def _catch_up(self) -> None:
        if self._backfill is None or self._last_id is None:
            return  # first connection: nothing was missed by *this* process
        missed = await asyncio.to_thread(self._backfill, self._last_id, self._BACKFILL_LIMIT)
        for event in missed:
            self._publish(event)
        if missed:
            logger.warning("re-published %d events missed while disconnected", len(missed))

    async def _run(self) -> None:
        import psycopg  # imported lazily: only needed with the postgres transport

        backoff = 0.5
        while True:
            try:
                conn = await psycopg.AsyncConnection.connect(
                    self._conninfo,
                    autocommit=True,
                    connect_timeout=max(1, round(self._connect_timeout)),
                )
                async with conn:
                    await conn.execute(f"LISTEN {NOTIFY_CHANNEL}")
                    if self._last_id is None:
                        self._last_id = await self._current_max_id(conn)
                    else:
                        await self._catch_up()
                    self.connected.set()
                    backoff = 0.5
                    logger.info("event listener connected")
                    async for note in conn.notifies():
                        try:
                            self._publish(json.loads(note.payload))
                        except ValueError:
                            logger.warning("dropping malformed event notification")
            except asyncio.CancelledError:
                raise
            except Exception:
                self.connected.clear()
                logger.exception("event listener disconnected; retrying in %.1fs", backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 10.0)

    @staticmethod
    async def _current_max_id(conn: Any) -> int | None:
        try:
            cur = await conn.execute("SELECT max(id) FROM order_events")
            row = await cur.fetchone()
        except Exception:
            return None  # table missing (e.g. before migrations): start fresh
        return int(row[0]) if row and row[0] is not None else 0
