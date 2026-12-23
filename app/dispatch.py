"""Dispatch: order intake, assignment, lifecycle transitions and self-repair.

Concurrency model (see PROJECT_IMPROVEMENT_ROADMAP.md, P1-1)
-------------------------------------------------------------
* Every public command is **one transaction** (:func:`app.database.transaction`).
* Every assignment decision runs under the **dispatch lock**: a PostgreSQL
  transaction-scoped advisory lock (an in-process lock on SQLite). Two
  dispatchers can therefore never decide from the same stale snapshot -- the
  cause of double-claimed couriers and the fleet deadlock (D1, D17).
* Every write is **compare-and-set**: order updates are guarded on the status
  that was read, courier updates on the courier's status / current order. This
  covers commands that don't take the dispatch lock (cancel, deliver, courier
  PATCH) and makes lost updates impossible (D2, D3, D18). Rows are read with
  ``FOR UPDATE`` on PostgreSQL so racing commands queue instead of failing.
* The database enforces the core invariant as a last line of defence: a partial
  unique index allows at most one active order per courier.
* State changes and their ``order_events`` rows commit together; events are
  delivered only after commit (``app.events``).
* Work that follows a committed change (draining the queue after a courier
  frees up) is a separate, best-effort step: if it fails the client still gets
  its successful response and the background :meth:`DispatchService.sweep`
  finishes the job (D19, D20).

Which courier serves which order is decided by the pure policies in
``app.dispatch_policy``.
"""

from __future__ import annotations

import logging
import math
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from sqlalchemy import CursorResult, and_, exists, func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import transaction
from app.dispatch_policy import FreeCourier, WaitingOrder, plan
from app.events import (
    BUS_OVERRIDE_KEY,
    PRINCIPAL_KEY,
    EventBus,
    event_bus,
    event_message,
    stage_order_event,
)
from app.geo import eta_minutes, haversine_km
from app.metrics import (
    assignment_wait_seconds,
    assignments_total,
    deliveries_total,
    delivery_duration_seconds,
    dispatch_latency_seconds,
    integrity_repairs_total,
    order_transitions_total,
    orders_created_total,
)
from app.models import Courier, Order, utcnow
from app.planner import (
    CommitConfig,
    CourierPlanState,
    PlannerConfig,
    estimate_free,
    plan_commitments,
)
from app.routing import Limits, OrderSpec
from app.schemas import CourierCreate, OrderCreate
from app.state_machine import (
    ACTIVE_STATES,
    DISPATCHABLE_STATES,
    TERMINAL_STATES,
    CourierStatus,
    InvalidTransitionError,
    OrderStatus,
    assert_transition,
)

logger = logging.getLogger("dispatch")

T = TypeVar("T")

# Candidate search tuning (see DispatchService._free_couriers).
_PER_ORDER_QUERY_MAX_ORDERS = 20
_MAX_PLAN_ROUNDS = 4
_LOAD_ALL_COURIERS_LIMIT = 2000
_PER_ORDER_CANDIDATES = 25
# With at most N orders and more than N candidates per order, every order keeps
# at least one unclaimed candidate after the others are served, so the
# per-order spatial query can't starve an order that has a courier in range.
assert _PER_ORDER_CANDIDATES > _PER_ORDER_QUERY_MAX_ORDERS
_KM_PER_DEG_LAT = 111.195
_HIGH_PRIORITY_WEIGHT = 3.0


def _minutes(dt: datetime) -> float:
    """A datetime on the planner's clock (minutes since the epoch)."""
    return dt.timestamp() / 60.0


class _Keep:
    """Sentinel type: leave the field unchanged (``None`` means clear it)."""


KEEP = _Keep()


class DispatchError(Exception):
    """Base class for dispatch errors."""


class OrderNotFoundError(DispatchError):
    """Raised when an order id does not exist."""


class CourierNotFoundError(DispatchError):
    """Raised when a courier id does not exist."""


class CourierBusyError(DispatchError):
    """The courier is carrying an order, so its availability can't change."""


class ConcurrentUpdateError(DispatchError):
    """The row changed between read and write; the client may retry."""


class LocationWhileOfflineError(DispatchError):
    """Location updates are not accepted for offline couriers (data minimisation)."""


class IdempotencyKeyReuseError(DispatchError):
    """An idempotency key was reused with a different request body."""


class InvalidTimingError(DispatchError, ValueError):
    """Order timing that can't be met or is inconsistent (e.g. a past deadline)."""


@dataclass
class SweepReport:
    """What one integrity sweep repaired and dispatched."""

    released_couriers: list[str] = field(default_factory=list)
    requeued_orders: list[str] = field(default_factory=list)
    needs_attention: list[str] = field(default_factory=list)
    stale_pending: int = 0
    assigned: int = 0

    @property
    def repaired(self) -> int:
        return len(self.released_couriers) + len(self.requeued_orders)


def _rowcount(result: Any) -> int:
    return int(result.rowcount) if isinstance(result, CursorResult) else 0


def _is_retryable(exc: OperationalError) -> bool:
    """Deadlock or serialization failure on PostgreSQL."""
    return getattr(exc.orig, "sqlstate", None) in {"40P01", "40001"}


class DispatchService:
    """Coordinates intake, assignment, lifecycle transitions and repair."""

    def __init__(
        self,
        settings: Settings | None = None,
        bus: EventBus | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.bus = bus or event_bus
        self.clock = clock or utcnow

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _new_id() -> str:
        return str(uuid.uuid4())

    @staticmethod
    def _retry(fn: Callable[[], T], attempts: int = 3) -> T:
        for attempt in range(attempts):
            try:
                return fn()
            except OperationalError as exc:
                if not _is_retryable(exc) or attempt == attempts - 1:
                    raise
                logger.warning("retrying after transient database conflict", exc_info=exc)
                time.sleep(0.01 * (attempt + 1))
        raise AssertionError("unreachable")

    @staticmethod
    def _load_order(session: Session, order_id: str, *, lock: bool = False) -> Order:
        stmt = select(Order).where(Order.id == order_id).execution_options(populate_existing=True)
        if lock:
            stmt = stmt.with_for_update()
        order = session.execute(stmt).scalar_one_or_none()
        if order is None:
            raise OrderNotFoundError(order_id)
        return order

    @staticmethod
    def _load_courier(session: Session, courier_id: str, *, lock: bool = False) -> Courier:
        stmt = (
            select(Courier)
            .where(Courier.id == courier_id)
            .execution_options(populate_existing=True)
        )
        if lock:
            stmt = stmt.with_for_update()
        courier = session.execute(stmt).scalar_one_or_none()
        if courier is None:
            raise CourierNotFoundError(courier_id)
        return courier

    def _record(
        self,
        session: Session,
        order: Order,
        previous: OrderStatus | None,
        *,
        actor: str,
        reason: str | None = None,
    ) -> None:
        """Stage an ``order_events`` row; it is written, with an id drawn in
        commit order, and delivered when the transaction commits."""
        stage_order_event(
            session,
            {
                "order_id": order.id,
                "type": "order_status",
                "from_status": previous.value if previous is not None else None,
                "to_status": order.status.value,
                "courier_id": order.courier_id,
                "actor": actor,
                # Only changes the caller asked for; dispatcher/sweep decisions
                # made in the same transaction aren't attributed to it.
                "actor_principal": session.info.get(PRINCIPAL_KEY) if actor == "api" else None,
                "reason": reason,
                "payload": {
                    "eta_minutes": order.eta_minutes,
                    "distance_km": order.distance_km,
                    "merchant_id": order.merchant_id,
                },
                "occurred_at": self.clock(),
            },
        )
        session.info[BUS_OVERRIDE_KEY] = self.bus
        order_transitions_total.labels(to_status=order.status.value).inc()

    def _set_order(
        self,
        session: Session,
        order_id: str,
        expected: Iterable[OrderStatus],
        **values: Any,
    ) -> bool:
        """Compare-and-set an order row; True if exactly one row changed."""
        result = session.execute(
            update(Order)
            .where(Order.id == order_id, Order.status.in_(list(expected)))
            .values(**values)
        )
        return _rowcount(result) == 1

    def _kick_dispatch(self, session: Session, near: tuple[float, float] | None = None) -> None:
        """Best-effort queue drain after a committed change; never raises."""
        try:
            self._retry(lambda: self.process_queue(session, near=near))
        except Exception:
            session.rollback()
            logger.exception("post-commit dispatch failed; the background sweep will retry")

    # -- assignment -----------------------------------------------------------

    def _waiting_orders(
        self,
        session: Session,
        order_ids: set[str] | None,
        near: tuple[float, float] | None = None,
    ) -> list[Order]:
        stmt = (
            select(Order)
            .where(Order.status.in_(list(DISPATCHABLE_STATES)))
            .order_by(Order.created_at.asc(), Order.id.asc())
            .limit(self.settings.dispatch_batch_limit)
            .execution_options(populate_existing=True)
        )
        if order_ids is not None:
            stmt = stmt.where(Order.id.in_(sorted(order_ids)))
        if near is not None:
            box, _ = _bbox(
                near[0], near[1], self.settings.assignment_radius_km,
                Order.pickup_lat, Order.pickup_lon,
            )  # fmt: skip
            stmt = stmt.where(*box)
        return list(session.execute(stmt).scalars())

    def _courier_filters(self) -> list[Any]:
        filters: list[Any] = [Courier.status == CourierStatus.AVAILABLE]
        max_age = self.settings.courier_location_max_age_seconds
        if max_age is not None:
            cutoff = self.clock() - timedelta(seconds=max_age)
            filters.append(Courier.location_updated_at >= cutoff)
        return filters

    def _free_couriers(self, session: Session, orders: list[Order]) -> list[FreeCourier]:
        """Candidate couriers for ``orders``.

        * Few waiting orders (the normal case: a new order, or a courier freeing
          up with a short queue): per-order spatial query, ranked in SQL, nearest
          ``_PER_ORDER_CANDIDATES`` only. Uses the partial (lat, lon) index on
          available couriers; cost depends on local density, not fleet size.
        * Many waiting orders (a backlog, which implies few free couriers): load
          the free couriers once, if there aren't too many.
        """
        filters = self._courier_filters()
        cols = (Courier.id, Courier.lat, Courier.lon)
        if len(orders) > _PER_ORDER_QUERY_MAX_ORDERS:
            available = (
                session.scalar(select(func.count()).select_from(Courier).where(*filters)) or 0
            )
            if available == 0:
                return []
            if available <= _LOAD_ALL_COURIERS_LIMIT:
                rows = session.execute(select(*cols).where(*filters).order_by(Courier.id)).all()
                return [FreeCourier(r.id, r.lat, r.lon) for r in rows]
        radius = self.settings.assignment_radius_km
        found: dict[str, FreeCourier] = {}
        for o in orders:
            for r in self._nearest_couriers(session, filters, o.pickup_lat, o.pickup_lon, radius):
                found.setdefault(r.id, FreeCourier(r.id, r.lat, r.lon))
        return list(found.values())

    @staticmethod
    def _nearest_couriers(
        session: Session,
        filters: list[Any],
        lat: float,
        lon: float,
        radius: float,
        k: int = _PER_ORDER_CANDIDATES,
    ) -> list[Any]:
        """The ``_PER_ORDER_CANDIDATES`` nearest available couriers within ``radius``.

        Expanding square search: a box of half-width s is searched first and
        only widened when it can't prove its answer. The k nearest inside the
        box are the k nearest overall once the k-th lies within s, because
        anything outside the box is more than s away. In a dense city this
        sorts a few dozen rows instead of every courier within the full
        radius (thousands).
        """
        cols = (Courier.id, Courier.lat, Courier.lon)
        half = radius / 8
        while True:
            half = min(half, radius)
            box, cos_lat = _bbox(lat, lon, half, Courier.lat, Courier.lon)
            if cos_lat is None:
                # Box crosses the antimeridian: planar ranking is wrong across it,
                # so take everyone in the full-radius box (rare).
                box, _ = _bbox(lat, lon, radius, Courier.lat, Courier.lon)
                return list(session.execute(select(*cols).where(*filters, *box)).all())
            dy = Courier.lat - lat
            dx = (Courier.lon - lon) * cos_lat
            rank = dy * dy + dx * dx
            rows = list(
                session.execute(
                    select(*cols, rank.label("rank"))
                    .where(*filters, *box)
                    .order_by(rank, Courier.id)
                    .limit(k)
                ).all()
            )
            if half >= radius:
                return rows
            if len(rows) == k and math.sqrt(rows[-1].rank) * _KM_PER_DEG_LAT <= half:
                return rows
            # Nobody nearby means a sparse area: go straight to the full radius
            # (an unservable order then costs two queries, not four).
            half = radius if not rows else half * 4

    def _dispatch_pass(
        self,
        session: Session,
        *,
        actor: str,
        order_ids: set[str] | None = None,
        near: tuple[float, float] | None = None,
        queue_leftovers: bool = True,
    ) -> list[Order]:
        """Plan and apply assignments. Caller must hold the dispatch lock.

        ``order_ids`` / ``near`` restrict the pass to the orders an event can
        affect (see :meth:`process_queue`).
        """
        start = time.perf_counter()
        try:
            orders = self._waiting_orders(session, order_ids, near)
            if not orders:
                return []
            assigned: list[Order] = []
            remaining = list(orders)
            # A planned claim can lose to a concurrent change that doesn't take
            # the dispatch lock (a courier going offline, an order cancelled).
            # Re-plan the orders still waiting with fresh courier data, so they
            # aren't queued while another courier is idle nearby. Bounded: each
            # round only repeats if a claim was lost.
            for _round in range(_MAX_PLAN_ROUNDS):
                won, lost = self._plan_and_apply(session, remaining, actor)
                assigned.extend(won)
                done = {o.id for o in won}
                remaining = [
                    o for o in remaining if o.id not in done and o.status in DISPATCHABLE_STATES
                ]
                # Re-plan while rounds make progress: a lost claim means the
                # snapshot was stale; a win may free candidate slots for orders
                # whose capped candidate lists were exhausted.
                if not remaining or not (won or lost):
                    break
            if queue_leftovers:
                for o in remaining:
                    if o.status != OrderStatus.PENDING:
                        continue
                    if self._set_order(
                        session, o.id, [OrderStatus.PENDING], status=OrderStatus.QUEUED
                    ):
                        session.refresh(o)
                        self._record(session, o, OrderStatus.PENDING, actor=actor)
            return assigned
        finally:
            dispatch_latency_seconds.observe(time.perf_counter() - start)

    def _plan_and_apply(
        self, session: Session, orders: list[Order], actor: str
    ) -> tuple[list[Order], int]:
        """One planning round; returns (orders assigned, number of lost claims)."""
        if self.settings.dispatch_policy == "planned":
            return self._plan_and_apply_planned(session, orders, actor)
        now = self.clock()
        couriers = self._free_couriers(session, orders)
        waiting = [
            WaitingOrder(
                o.id,
                o.pickup_lat,
                o.pickup_lon,
                max(0.0, (now - o.created_at).total_seconds() / 60.0),
            )
            for o in orders
        ]
        decisions = plan(
            waiting,
            couriers,
            radius_km=self.settings.assignment_radius_km,
            speed_kmh=self.settings.courier_speed_kmh,
            age_weight=self.settings.dispatch_age_weight,
            policy=self.settings.dispatch_policy,
        )
        by_id = {o.id: o for o in orders}
        won: list[Order] = []
        lost = 0
        for d in decisions:
            order = by_id[d.order_id]
            if self._apply_assignment(session, order, d.courier_id, d.distance_km, actor):
                won.append(order)
            else:
                lost += 1
                # Refresh so the next round sees whether it was the order
                # (cancelled) or the courier that changed.
                session.refresh(order)
        return won, lost

    def _estimate_delivery(self, order: Order, distance_km: float, start: datetime) -> datetime:
        """Predicted delivery for a courier ``distance_km`` from the pickup at
        ``start``: travel, wait for readiness, service, ride, service."""
        speed = self.settings.courier_speed_kmh
        t = start + timedelta(minutes=eta_minutes(distance_km, speed))
        if order.ready_at is not None and order.ready_at > t:
            t = order.ready_at
        ride = haversine_km(
            order.pickup_lat, order.pickup_lon, order.dropoff_lat, order.dropoff_lon
        )
        return t + timedelta(
            minutes=self.settings.pickup_service_minutes
            + eta_minutes(ride, speed)
            + self.settings.dropoff_service_minutes
        )

    # -- the "planned" policy (two-stage commitment) -------------------------------

    def _order_spec(self, o: Order) -> OrderSpec:
        created = _minutes(o.created_at)
        ready = _minutes(o.ready_at) if o.ready_at is not None else created
        return OrderSpec(
            o.id,
            (o.pickup_lat, o.pickup_lon),
            (o.dropoff_lat, o.dropoff_lon),
            created_at=created,
            ready_at=max(ready, created),
            deadline=_minutes(o.deliver_by) if o.deliver_by is not None else None,
            weight=_HIGH_PRIORITY_WEIGHT if o.priority else 1.0,
        )

    def _travel_minutes(self, a: tuple[float, float], b: tuple[float, float]) -> float:
        return eta_minutes(haversine_km(a[0], a[1], b[0], b[1]), self.settings.courier_speed_kmh)

    def _plan_and_apply_planned(
        self, session: Session, orders: list[Order], actor: str
    ) -> tuple[list[Order], int]:
        """Plan ``orders`` with :func:`app.planner.plan_commitments` and apply it.

        * Candidates: the nearest idle *and* the nearest busy couriers of each
          order (separately: busy couriers cluster at restaurants and would
          hide an idle one), plus the courier it is tentatively planned on.
        * A busy courier is planned from the predicted end of its current
          delivery.
        * Tentative orders of these couriers that aren't being re-planned now
          stay on their routes (``fixed``).
        * Commitments are claimed exactly like the other policies'
          (compare-and-set in a savepoint); tentative plans only set
          ``planned_courier_id``/``estimated_delivery_at`` on the waiting
          order and never touch the courier.
        """
        st = self.settings
        now_dt = self.clock()
        now = _minutes(now_dt)
        radius = st.assignment_radius_km
        k = st.planned_candidates
        base = self._courier_filters()
        idle_filters = base
        busy_filters = [Courier.status == CourierStatus.BUSY, *base[1:]]
        shift_open = (Courier.available_until.is_(None)) | (Courier.available_until > now_dt)
        cand: dict[str, list[str]] = {}
        positions: dict[str, tuple[float, float]] = {}
        idle_ids: set[str] = set()
        for o in orders:
            ids: list[str] = []
            for filters, idle in ((idle_filters, True), (busy_filters, False)):
                rows = self._nearest_couriers(
                    session, [*filters, shift_open], o.pickup_lat, o.pickup_lon, radius, k
                )
                for r in rows:
                    positions[r.id] = (r.lat, r.lon)
                    if idle:
                        idle_ids.add(r.id)
                    ids.append(r.id)
            cand[o.id] = ids
        incumbent = {o.id: o.planned_courier_id for o in orders if o.planned_courier_id}
        missing = {c for c in incumbent.values() if c not in positions}
        if missing:
            for row in session.execute(
                select(Courier.id, Courier.lat, Courier.lon, Courier.status).where(
                    Courier.id.in_(sorted(missing)),
                    Courier.status.in_([CourierStatus.AVAILABLE, CourierStatus.BUSY]),
                    shift_open,
                )
            ):
                positions[row.id] = (row.lat, row.lon)
                if row.status == CourierStatus.AVAILABLE:
                    idle_ids.add(row.id)
        if not positions:
            return [], 0
        info = {
            row.id: row
            for row in session.execute(
                select(Courier.id, Courier.current_order_id, Courier.available_until).where(
                    Courier.id.in_(sorted(positions))
                )
            )
        }
        current_ids = [r.current_order_id for r in info.values() if r.current_order_id]
        current = (
            {
                o.id: o
                for o in session.execute(select(Order).where(Order.id.in_(current_ids))).scalars()
            }
            if current_ids
            else {}
        )
        states: list[CourierPlanState] = []
        for cid, loc in positions.items():
            facts = info.get(cid)
            if facts is None:
                continue
            until = _minutes(facts.available_until) if facts.available_until else math.inf
            if cid in idle_ids:
                states.append(CourierPlanState(cid, loc, now, True, until))
                continue
            held = current.get(facts.current_order_id) if facts.current_order_id else None
            if held is None or held.status not in ACTIVE_STATES:
                continue  # inconsistent; the sweep repairs it
            spec = self._order_spec(held)
            t = estimate_free(
                now,
                loc,
                spec.pickup,
                spec.dropoff,
                held.status == OrderStatus.PICKED_UP,
                spec.ready_at,
                self._travel_minutes,
                st.pickup_service_minutes,
                st.dropoff_service_minutes,
            )
            states.append(
                CourierPlanState(cid, (held.dropoff_lat, held.dropoff_lon), t, False, until)
            )
        replanned = {o.id for o in orders}
        fixed: dict[str, list[OrderSpec]] = {}
        for o in session.execute(
            select(Order)
            .where(
                Order.planned_courier_id.in_(sorted(positions)),
                Order.status.in_(list(DISPATCHABLE_STATES)),
            )
            .order_by(Order.created_at, Order.id)
        ).scalars():
            if o.id not in replanned and o.planned_courier_id is not None:
                fixed.setdefault(o.planned_courier_id, []).append(self._order_spec(o))
        cfg = CommitConfig(
            planner=PlannerConfig(
                method="cost",
                limits=Limits(lateness_weight=st.planned_lateness_weight),
                pickup_service_min=st.pickup_service_minutes,
                dropoff_service_min=st.dropoff_service_minutes,
                age_weight=st.dispatch_age_weight,
                switch_penalty_min=st.planned_switch_penalty_minutes,
            ),
            commit_slack_min=st.planned_commit_slack_minutes,
            lookahead_min=st.planned_lookahead_minutes,
            max_hold_min=st.planned_max_hold_minutes,
            starvation_credit_per_min=st.planned_starvation_credit_per_minute,
        )

        def candidates(spec: OrderSpec) -> list[str]:
            ids = list(cand.get(spec.id, []))
            inc = incumbent.get(spec.id)
            if inc is not None and inc not in ids:
                ids.append(inc)
            return ids

        decisions, unplanned = plan_commitments(
            states,
            [self._order_spec(o) for o in orders],
            fixed,
            candidates,
            self._travel_minutes,
            cfg,
            now=now,
            incumbent=incumbent,
        )
        by_id = {o.id: o for o in orders}
        won: list[Order] = []
        lost = 0
        for d in decisions:
            order = by_id[d.order_id]
            eta = datetime.fromtimestamp(d.delivered_at * 60.0, tz=UTC)
            if d.commit:
                loc = positions[d.courier_id]
                distance = haversine_km(loc[0], loc[1], order.pickup_lat, order.pickup_lon)
                if self._apply_assignment(session, order, d.courier_id, distance, actor, eta):
                    won.append(order)
                else:
                    lost += 1
                    session.refresh(order)
            else:
                self._set_plan(session, order, d.courier_id, eta)
        for oid in unplanned:
            self._set_plan(session, by_id[oid], None, None)
        return won, lost

    def _set_plan(
        self, session: Session, order: Order, courier_id: str | None, eta: datetime | None
    ) -> None:
        """Write a tentative plan if it changed. ``_set_order`` is an ORM
        update, so the loaded ``order`` is kept in step for later rounds."""
        if order.planned_courier_id == courier_id and order.estimated_delivery_at == eta:
            return
        self._set_order(
            session,
            order.id,
            DISPATCHABLE_STATES,
            planned_courier_id=courier_id,
            estimated_delivery_at=eta,
        )

    def _apply_assignment(
        self,
        session: Session,
        order: Order,
        courier_id: str,
        distance: float,
        actor: str,
        estimated_delivery_at: datetime | None = None,
    ) -> bool:
        """Claim order and courier together, or neither (savepoint)."""
        previous = order.status
        now = self.clock()
        if estimated_delivery_at is None:
            estimated_delivery_at = self._estimate_delivery(order, distance, now)
        try:
            with session.begin_nested():
                ok = self._set_order(
                    session,
                    order.id,
                    DISPATCHABLE_STATES,
                    status=OrderStatus.ASSIGNED,
                    courier_id=courier_id,
                    distance_km=distance,
                    eta_minutes=eta_minutes(distance, self.settings.courier_speed_kmh),
                    assigned_at=now,
                    estimated_delivery_at=estimated_delivery_at,
                    planned_courier_id=None,
                )
                if not ok:
                    raise _Conflict
                claimed = session.execute(
                    update(Courier)
                    .where(Courier.id == courier_id, Courier.status == CourierStatus.AVAILABLE)
                    .values(status=CourierStatus.BUSY, current_order_id=order.id)
                )
                if _rowcount(claimed) != 1:
                    raise _Conflict
        except (_Conflict, IntegrityError):
            # Order cancelled or courier went offline since the snapshot; the
            # partial unique index also lands here. Nothing was written.
            logger.info(
                "assignment skipped after concurrent change",
                extra={"order_id": order.id, "courier_id": courier_id},
            )
            return False
        session.refresh(order)
        self._record(session, order, previous, actor=actor)
        assignments_total.inc()
        assignment_wait_seconds.observe(max(0.0, (now - order.created_at).total_seconds()))
        logger.info(
            "order assigned",
            extra={
                "order_id": order.id,
                "courier_id": courier_id,
                "distance_km": round(distance, 3),
            },
        )
        return True

    # -- public commands --------------------------------------------------------

    def create_order(
        self,
        session: Session,
        data: OrderCreate,
        idempotency_key: str | None = None,
        *,
        idempotency_scope: str | None = None,
    ) -> tuple[Order, bool]:
        """Create an order and dispatch it in one transaction.

        ``idempotency_scope`` namespaces the key per principal (e.g.
        ``merchant:m1``); ``None`` is the shared staff namespace.

        Returns ``(order, created)``; ``created`` is False when an earlier order
        with the same idempotency key is returned instead. Reusing a key with a
        different body raises :class:`IdempotencyKeyReuseError`: replaying the
        old order would silently drop the new request.
        """
        if idempotency_key is not None and idempotency_scope is not None:
            idempotency_key = f"{idempotency_scope}|{idempotency_key}"
        if idempotency_key is not None:
            existing = self._find_by_key(session, idempotency_key)
            if existing is not None:
                return self._replay(existing, data), False

        def attempt() -> Order:
            with transaction(session, dispatch_lock=True):
                now = self.clock()
                ready_at, deliver_by = self._resolve_timing(data, now)
                order = Order(
                    id=self._new_id(),
                    status=OrderStatus.PENDING,
                    pickup_lat=data.pickup_lat,
                    pickup_lon=data.pickup_lon,
                    dropoff_lat=data.dropoff_lat,
                    dropoff_lon=data.dropoff_lon,
                    idempotency_key=idempotency_key,
                    merchant_id=data.merchant_id,
                    created_at=now,
                    ready_at=ready_at,
                    deliver_by=deliver_by,
                    priority=1 if data.priority == "high" else 0,
                )
                session.add(order)
                session.flush()
                self._record(session, order, None, actor="api")
                # Only the new order can be newly assignable: older waiting
                # orders already had no idle courier in range (see
                # process_queue).
                self._dispatch_pass(session, actor="dispatcher", order_ids={order.id})
            return order

        try:
            order = self._retry(attempt)
        except IntegrityError:
            # A concurrent request with the same idempotency key committed first.
            if idempotency_key is None:
                raise
            existing = self._find_by_key(session, idempotency_key)
            if existing is None:
                raise
            return self._replay(existing, data), False
        orders_created_total.inc()
        session.refresh(order)
        return order, True

    def _resolve_timing(
        self, data: OrderCreate, now: datetime
    ) -> tuple[datetime | None, datetime | None]:
        """Absolute ``(ready_at, deliver_by)`` for a new order.

        Relative inputs count from creation. A ``ready_at`` in the past means
        ready now and is stored as given (it is history, not a plan).
        """
        ready_at = data.ready_at
        if data.prep_minutes is not None:
            ready_at = now + timedelta(minutes=data.prep_minutes)
        deliver_by = data.deliver_by
        if data.deliver_within_minutes is not None:
            deliver_by = now + timedelta(minutes=data.deliver_within_minutes)
        if deliver_by is None and self.settings.default_delivery_minutes is not None:
            start = max(now, ready_at) if ready_at is not None else now
            deliver_by = start + timedelta(minutes=self.settings.default_delivery_minutes)
        if deliver_by is not None and deliver_by <= now:
            raise InvalidTimingError("deliver_by must be in the future")
        if ready_at is not None and deliver_by is not None and deliver_by <= ready_at:
            raise InvalidTimingError("deliver_by must be after ready_at")
        return ready_at, deliver_by

    @staticmethod
    def _replay(existing: Order, data: OrderCreate) -> Order:
        stored = (
            existing.pickup_lat,
            existing.pickup_lon,
            existing.dropoff_lat,
            existing.dropoff_lon,
            existing.merchant_id,
        )
        requested = (
            data.pickup_lat,
            data.pickup_lon,
            data.dropoff_lat,
            data.dropoff_lon,
            data.merchant_id,
        )
        if stored != requested:
            raise IdempotencyKeyReuseError(existing.id)
        return existing

    @staticmethod
    def _find_by_key(session: Session, key: str) -> Order | None:
        return session.execute(
            select(Order)
            .where(Order.idempotency_key == key)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()

    def register_courier(self, session: Session, data: CourierCreate) -> Courier:
        """Register an available courier, then drain the queue."""
        with transaction(session):
            now = self.clock()
            courier = Courier(
                id=self._new_id(),
                name=data.name,
                lat=data.lat,
                lon=data.lon,
                status=CourierStatus.AVAILABLE,
                location_updated_at=now,
                available_until=data.available_until,
                created_at=now,
            )
            session.add(courier)
        self._kick_dispatch(session, near=(data.lat, data.lon))
        return self._load_courier(session, courier.id)

    def process_queue(self, session: Session, *, near: tuple[float, float] | None = None) -> int:
        """Assign as many waiting orders as there are suitable free couriers.

        With ``near``, only orders whose pickup is within the assignment
        radius of that point are considered: the pass after a courier becomes
        free (or moves) at ``near``. That gives the same result as a full pass
        whenever no waiting order had an idle courier in range before -- the
        invariant every pass and the sweep maintain -- but costs O(orders
        nearby) instead of O(whole queue). The periodic sweep always runs full
        passes, so a missed opportunity can't persist.
        """
        with transaction(session, dispatch_lock=True):
            assigned = self._dispatch_pass(session, actor="dispatcher", near=near)
        return len(assigned)

    def try_assign(self, session: Session, order: Order) -> bool:
        """Try to assign a courier to this one order; other orders are untouched."""
        with transaction(session, dispatch_lock=True):
            assigned = self._dispatch_pass(
                session, actor="dispatcher", order_ids={order.id}, queue_leftovers=False
            )
        session.refresh(order)
        return bool(assigned)

    def advance_order(
        self,
        session: Session,
        order: Order | str,
        target: OrderStatus,
        *,
        actor: str = "api",
        expected_courier_id: str | None = None,
    ) -> Order:
        """Drive an order to ``target``.

        Terminal transitions free the courier (the order keeps ``courier_id`` as
        history) and then drain the queue. On delivery the courier's position is
        set to the drop-off point, where it physically is (D36).

        ``expected_courier_id``: only if the order is (still) held by this
        courier, checked on the locked row (a courier acting on its own order).

        Raises:
            InvalidTransitionError: the transition is not allowed from the
                current (freshly read) state.
            OrderNotFoundError: ``expected_courier_id`` no longer holds it.
        """
        order_id = order if isinstance(order, str) else order.id
        freed = False

        def attempt() -> Order:
            nonlocal freed
            with transaction(session):
                current = self._load_order(session, order_id, lock=True)
                if expected_courier_id is not None and current.courier_id != expected_courier_id:
                    raise OrderNotFoundError(order_id)
                previous = current.status
                assert_transition(previous, target)
                now = self.clock()
                stamps: dict[str, Any] = {}
                if target == OrderStatus.PICKED_UP:
                    stamps["picked_up_at"] = now
                elif target == OrderStatus.DELIVERED:
                    stamps["delivered_at"] = now
                elif target == OrderStatus.CANCELLED:
                    stamps["planned_courier_id"] = None
                if not self._set_order(session, order_id, [previous], status=target, **stamps):
                    raise ConcurrentUpdateError(order_id)
                session.refresh(current)
                self._record(session, current, previous, actor=actor)
                if target == OrderStatus.DELIVERED:
                    self._observe_delivery(current, now)
                if target in TERMINAL_STATES and current.courier_id is not None:
                    values: dict[str, Any] = {
                        "status": CourierStatus.AVAILABLE,
                        "current_order_id": None,
                    }
                    if target == OrderStatus.DELIVERED:
                        values.update(
                            lat=current.dropoff_lat,
                            lon=current.dropoff_lon,
                            location_updated_at=self.clock(),
                        )
                    released = session.execute(
                        update(Courier)
                        .where(
                            Courier.id == current.courier_id,
                            Courier.current_order_id == order_id,
                        )
                        .values(**values)
                    )
                    freed = _rowcount(released) == 1
            logger.info(
                "order transition",
                extra={
                    "order_id": order_id,
                    "from_status": previous.value,
                    "to_status": target.value,
                },
            )
            return current

        result = self._retry(attempt)
        if freed and result.courier_id is not None:
            courier = self._load_courier(session, result.courier_id)
            self._kick_dispatch(session, near=(courier.lat, courier.lon))
            session.refresh(result)
        return result

    def update_courier(
        self,
        session: Session,
        courier: Courier | str,
        *,
        lat: float | None = None,
        lon: float | None = None,
        status: CourierStatus | None = None,
        available_until: datetime | None | _Keep = KEEP,
    ) -> Courier:
        """Update a courier's location and/or availability.

        * ``status`` may only be ``available`` or ``offline``.
        * Going offline while carrying an order that hasn't been picked up yet
          returns that order to the queue; after pickup it raises
          :class:`CourierBusyError` (someone has to deal with the goods).
        * Location updates for a courier who is (or stays) offline are refused:
          the platform has no business tracking off-shift workers.
        * Becoming available, or a move of at least
          ``location_dispatch_min_move_km`` while available, drains the queue
          nearby. Smaller moves (GPS pings) don't take the dispatch lock; the
          sweep covers a courier drifting into a waiting order's range.
        """
        if status is not None and status not in (CourierStatus.AVAILABLE, CourierStatus.OFFLINE):
            raise ValueError("status may only be set to 'available' or 'offline'")
        if (lat is None) != (lon is None):
            raise ValueError("lat and lon must be updated together")
        courier_id = courier if isinstance(courier, str) else courier.id
        requeued = False
        became_available = False
        moved_km = 0.0

        def attempt() -> Courier:
            nonlocal requeued, became_available, moved_km
            requeued = False
            with transaction(session):
                # Lock order: the held order before the courier, as
                # advance_order does (it locks the order, then updates the
                # courier). The reverse order deadlocked "go offline" against
                # "cancel its order" (tools/audit/scale FINDINGS 6: 74/100).
                held = None
                if status == CourierStatus.OFFLINE:
                    held = session.scalar(
                        select(Courier.current_order_id).where(Courier.id == courier_id)
                    )
                    if held is not None:
                        self._load_order(session, held, lock=True)
                current = self._load_courier(session, courier_id, lock=True)
                seen_status, seen_order = current.status, current.current_order_id
                if status == CourierStatus.OFFLINE and seen_order not in (None, held):
                    raise ConcurrentUpdateError(courier_id)  # took a new order: retry
                if lat is not None and lon is not None:
                    moved_km = haversine_km(current.lat, current.lon, lat, lon)
                final_status = seen_status
                if status is not None and status != seen_status:
                    if seen_status == CourierStatus.BUSY:
                        if status != CourierStatus.OFFLINE:
                            raise CourierBusyError(courier_id)
                        requeued = self._unassign_for_offline(session, current)
                    final_status = status
                if lat is not None and final_status == CourierStatus.OFFLINE:
                    raise LocationWhileOfflineError(courier_id)
                values: dict[str, Any] = {"status": final_status}
                if final_status != CourierStatus.BUSY:
                    values["current_order_id"] = None
                if lat is not None:
                    values.update(lat=lat, lon=lon, location_updated_at=self.clock())
                if not isinstance(available_until, _Keep):
                    values["available_until"] = available_until
                guard = [Courier.id == courier_id, Courier.status == seen_status]
                guard.append(
                    Courier.current_order_id.is_(None)
                    if seen_order is None
                    else Courier.current_order_id == seen_order
                )
                # RETURNING instead of a reload: a location ping is one
                # transaction (the reload cost a second one, plus a pool
                # checkout and its pre-ping).
                updated_row = session.execute(
                    update(Courier)
                    .where(*guard)
                    .values(**values)
                    .returning(Courier)
                    .execution_options(synchronize_session="fetch")
                ).scalar_one_or_none()
                if updated_row is None:
                    raise ConcurrentUpdateError(courier_id)
                became_available = (
                    final_status == CourierStatus.AVAILABLE and seen_status != final_status
                )
            return updated_row

        updated = self._retry(attempt)
        min_move = self.settings.location_dispatch_min_move_km
        if requeued:
            self._kick_dispatch(session)  # rare: full pass for the returned order
        elif updated.status == CourierStatus.AVAILABLE and (
            became_available or moved_km >= min_move
        ):
            self._kick_dispatch(session, near=(updated.lat, updated.lon))
            updated = self._load_courier(session, courier_id)
        return updated

    @staticmethod
    def _observe_delivery(order: Order, at: datetime) -> None:
        if order.deliver_by is None:
            outcome = "no_promise"
        else:
            outcome = "on_time" if at <= order.deliver_by else "late"
        deliveries_total.labels(outcome=outcome).inc()
        delivery_duration_seconds.observe(max(0.0, (at - order.created_at).total_seconds()))

    def update_timing(
        self,
        session: Session,
        order: Order | str,
        *,
        ready_at: datetime | None = None,
        ready_now: bool = False,
        deliver_by: datetime | None = None,
        priority: int | None = None,
    ) -> Order:
        """Revise an order's timing before pickup, then re-plan it.

        The new values take effect at the next dispatch pass (immediately for
        a waiting order). After pickup only ``deliver_by`` may change.

        Raises:
            InvalidTimingError: the result is inconsistent (deadline not after
                readiness, or a deadline in the past).
            InvalidTransitionError: the order is delivered or cancelled.
        """
        order_id = order if isinstance(order, str) else order.id
        now = self.clock()

        def attempt() -> Order:
            with transaction(session):
                current = self._load_order(session, order_id, lock=True)
                if current.status in TERMINAL_STATES:
                    raise InvalidTransitionError(current.status, current.status)
                values: dict[str, Any] = {}
                if ready_now or ready_at is not None:
                    if current.status == OrderStatus.PICKED_UP:
                        raise InvalidTimingError("the order has already been picked up")
                    values["ready_at"] = now if ready_now else ready_at
                if deliver_by is not None:
                    if deliver_by <= now:
                        raise InvalidTimingError("deliver_by must be in the future")
                    values["deliver_by"] = deliver_by
                if priority is not None:
                    values["priority"] = priority
                ready = values.get("ready_at", current.ready_at)
                promise = values.get("deliver_by", current.deliver_by)
                if ready is not None and promise is not None and promise <= ready:
                    raise InvalidTimingError("deliver_by must be after ready_at")
                if values and not self._set_order(session, order_id, [current.status], **values):
                    raise ConcurrentUpdateError(order_id)
                session.refresh(current)
            return current

        result = self._retry(attempt)
        if result.status in DISPATCHABLE_STATES:
            self._kick_dispatch(session, near=(result.pickup_lat, result.pickup_lon))
            session.refresh(result)
        return result

    def _unassign_for_offline(self, session: Session, courier: Courier) -> bool:
        order_id = courier.current_order_id
        if order_id is None:
            return False
        order = self._load_order(session, order_id, lock=True)
        if order.status != OrderStatus.ASSIGNED or order.courier_id != courier.id:
            raise CourierBusyError(courier.id)
        if not self._set_order(
            session,
            order_id,
            [OrderStatus.ASSIGNED],
            status=OrderStatus.QUEUED,
            courier_id=None,
            distance_km=None,
            eta_minutes=None,
            assigned_at=None,
            estimated_delivery_at=None,
        ):
            raise ConcurrentUpdateError(order_id)
        session.refresh(order)
        self._record(
            session, order, OrderStatus.ASSIGNED, actor="api", reason="courier_went_offline"
        )
        return True

    # -- self-repair --------------------------------------------------------------

    def sweep(self, session: Session) -> SweepReport:
        """Repair invariant violations and dispatch anything left waiting.

        Safe to run at any time from any number of processes: it runs under the
        dispatch lock and every repair is a guarded write. Repairs:

        * busy couriers that hold no matching active order are released;
        * ``assigned`` orders whose courier doesn't hold them are re-queued;
        * ``picked_up`` orders in that state are only *reported*, since the goods
          are physically with someone;
        * ``pending`` orders orphaned by a failed request are dispatched.
        """
        report = SweepReport()

        def attempt() -> None:
            # The dispatch lock serialises sweeps with each other and with all
            # assignment, so concurrent sweeps from several processes are safe;
            # the second one simply finds nothing left to do.
            with transaction(session, dispatch_lock=True):
                self._repair(session, report)
                report.assigned = len(self._dispatch_pass(session, actor="sweep"))

        self._retry(attempt)
        if report.repaired or report.needs_attention or report.stale_pending:
            logger.warning(
                "integrity sweep repaired state",
                extra={
                    "released_couriers": report.released_couriers,
                    "requeued_orders": report.requeued_orders,
                    "needs_attention": report.needs_attention,
                    "stale_pending": report.stale_pending,
                    "assigned": report.assigned,
                },
            )
        return report

    def _repair(self, session: Session, report: SweepReport) -> None:
        holds_matching_order = exists().where(
            Order.id == Courier.current_order_id,
            Order.courier_id == Courier.id,
            Order.status.in_(list(ACTIVE_STATES)),
        )
        stranded = session.execute(
            select(Courier.id, Courier.current_order_id).where(
                Courier.status == CourierStatus.BUSY, ~holds_matching_order
            )
        ).all()
        for row in stranded:
            current = (
                Courier.current_order_id.is_(None)
                if row.current_order_id is None
                else Courier.current_order_id == row.current_order_id
            )
            released = session.execute(
                update(Courier)
                .where(Courier.id == row.id, Courier.status == CourierStatus.BUSY, current)
                .values(status=CourierStatus.AVAILABLE, current_order_id=None)
            )
            if _rowcount(released) == 1:
                report.released_couriers.append(row.id)
                integrity_repairs_total.labels(kind="stranded_courier").inc()

        courier_holds_it = exists().where(
            Courier.id == Order.courier_id,
            Courier.status == CourierStatus.BUSY,
            Courier.current_order_id == Order.id,
        )
        orphaned = (
            session.execute(
                select(Order)
                .where(Order.status.in_(list(ACTIVE_STATES)), ~courier_holds_it)
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        for order in orphaned:
            if order.status == OrderStatus.PICKED_UP:
                report.needs_attention.append(order.id)
                integrity_repairs_total.labels(kind="picked_up_without_courier").inc()
                continue
            if self._set_order(
                session,
                order.id,
                [OrderStatus.ASSIGNED],
                status=OrderStatus.QUEUED,
                courier_id=None,
                distance_km=None,
                eta_minutes=None,
                assigned_at=None,
                estimated_delivery_at=None,
            ):
                session.refresh(order)
                self._record(
                    session, order, OrderStatus.ASSIGNED, actor="sweep", reason="integrity_repair"
                )
                report.requeued_orders.append(order.id)
                integrity_repairs_total.labels(kind="orphaned_assignment").inc()

        cutoff = self.clock() - timedelta(seconds=self.settings.stale_pending_seconds)
        report.stale_pending = (
            session.scalar(
                select(func.count())
                .select_from(Order)
                .where(and_(Order.status == OrderStatus.PENDING, Order.created_at < cutoff))
            )
            or 0
        )
        if report.stale_pending:
            integrity_repairs_total.labels(kind="stale_pending").inc(report.stale_pending)


def _bbox(
    lat: float, lon: float, half_km: float, lat_col: Any, lon_col: Any
) -> tuple[list[Any], float | None]:
    """Filters for a square of half-width ``half_km`` around (lat, lon).

    Returns ``(filters, cos_lat)``; ``cos_lat`` is None when the box crosses
    the antimeridian (then the longitude filter is two ranges).
    """
    dlat = half_km / _KM_PER_DEG_LAT
    cos_lat = max(math.cos(math.radians(lat)), 1e-6)
    dlon = min(180.0, half_km / (_KM_PER_DEG_LAT * cos_lat))
    filters: list[Any] = [lat_col.between(lat - dlat, lat + dlat)]
    lo, hi = lon - dlon, lon + dlon
    if lo < -180 or hi > 180:
        filters.append(
            (lon_col >= (lo + 360 if lo < -180 else lo))
            | (lon_col <= (hi - 360 if hi > 180 else hi))
        )
        return filters, None
    filters.append(lon_col.between(lo, hi))
    return filters, cos_lat


class _Conflict(Exception):
    """Internal: a guarded write matched no row."""


def get_order_or_raise(session: Session, order_id: str) -> Order:
    """Fetch an order by id or raise :class:`OrderNotFoundError`."""
    order = session.get(Order, order_id, populate_existing=True)
    if order is None:
        raise OrderNotFoundError(order_id)
    return order


__all__ = [
    "ConcurrentUpdateError",
    "CourierBusyError",
    "CourierNotFoundError",
    "DispatchError",
    "DispatchService",
    "InvalidTimingError",
    "InvalidTransitionError",
    "LocationWhileOfflineError",
    "OrderNotFoundError",
    "SweepReport",
    "event_message",
    "get_order_or_raise",
]
