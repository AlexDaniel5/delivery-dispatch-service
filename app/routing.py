"""Multi-stop courier routes: schedule evaluation and order insertion.

Pure functions, no database, clock or framework: the dispatch planner
(``app.planner``) and the simulator (``tools/audit/sim3``) both use them.

Model
-----
A courier works through an ordered list of :class:`Stop` objects. Each order has
a pickup stop and a dropoff stop; the pickup must come first (unless the order
is already on board). A route is planned from an *anchor*: the place and time
at which the courier is next free to change plans. In practice that is the
stop the courier is currently driving to (which is committed and never
reordered), or its current position when idle.

Times are minutes on any consistent clock; locations are opaque to this module
and only passed to the ``travel`` callable, so the same code runs on
latitude/longitude (haversine) in the service and on planar kilometres in the
simulator.

Objective
---------
Insertion cost is the change in *customer-facing* outcome, not distance:

    cost = sum over affected orders of
             (predicted delivery time - reference time)         # click-to-door
           + lateness_weight * (minutes delivered after deadline)

summed over the new order and every order already on the route (whose
delivery a detour delays). Distance enters only through time. This makes
batching pay for itself: a second order is added to a route only when the
combined delivery outcome beats serving it separately.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal

Location = tuple[float, float]
Travel = Callable[[Location, Location], float]  # minutes

PICKUP: Literal["pickup"] = "pickup"
DROPOFF: Literal["dropoff"] = "dropoff"


@dataclass(frozen=True)
class OrderSpec:
    """What the planner needs to know about an order."""

    id: str
    pickup: Location
    dropoff: Location
    created_at: float
    ready_at: float  # estimate; a courier arriving earlier waits
    deadline: float | None = None  # promised delivery time, if any
    # Priority: multiplies this order's lateness in the objective (1 = normal).
    # A high-priority order (weight > 1) is protected first when not every
    # promise can be kept; it never changes feasibility.
    weight: float = 1.0


@dataclass(frozen=True)
class Stop:
    order_id: str
    kind: Literal["pickup", "dropoff"]
    loc: Location
    service_min: float


@dataclass
class RouteState:
    """A courier's remaining plan, as seen by the planner."""

    courier_id: str
    anchor_loc: Location
    anchor_time: float
    stops: list[Stop] = field(default_factory=list)
    capacity: int = 1  # max orders assigned at once (on board + to pick up)
    speed_factor: float = 1.0  # multiplies travel time (slower couriers > 1)
    # End of the courier's declared availability (shift end). No pickup may be
    # planned after it; deliveries already on the route may finish later.
    # Without it, orders queue behind couriers about to log off and are
    # handed back (measured: 3x the requeues and 6x the undelivered orders).
    available_until: float = math.inf

    def order_ids(self) -> set[str]:
        return {s.order_id for s in self.stops}


@dataclass(frozen=True)
class Schedule:
    feasible: bool
    finish_time: float
    delivered_at: dict[str, float]
    picked_at: dict[str, float]
    arrived_at: dict[str, float] = field(default_factory=dict)  # at pickup, before waiting


@dataclass(frozen=True)
class Limits:
    """Hard constraints on what a plan may do to customers."""

    max_added_delay_min: float = 10.0  # extra delay an insertion may impose on an existing order
    max_ride_min: float = 45.0  # pickup -> dropoff (food freshness / parcel dwell)
    lateness_weight: float = 2.0  # each late minute counts as this many delivery minutes


def evaluate(
    route: RouteState,
    stops: Sequence[Stop],
    orders: dict[str, OrderSpec],
    travel: Travel,
    onboard_picked_at: dict[str, float] | None = None,
) -> Schedule:
    """Simulate ``stops`` from the route's anchor; check precedence."""
    t = route.anchor_time
    loc = route.anchor_loc
    picked: dict[str, float] = dict(onboard_picked_at or {})
    delivered: dict[str, float] = {}
    arrived: dict[str, float] = {}
    pending_pickup = {s.order_id for s in stops if s.kind == PICKUP}
    for s in stops:
        t += travel(loc, s.loc) * route.speed_factor
        loc = s.loc
        if s.kind == PICKUP:
            if t > route.available_until:
                return Schedule(False, math.inf, {}, {})
            arrived[s.order_id] = t
            t = max(t, orders[s.order_id].ready_at)
            t += s.service_min
            picked[s.order_id] = t
            pending_pickup.discard(s.order_id)
        else:
            if s.order_id in pending_pickup:
                return Schedule(False, math.inf, {}, {})
            t += s.service_min
            delivered[s.order_id] = t
    return Schedule(True, t, delivered, picked, arrived)


def objective(
    sched: Schedule, orders: dict[str, OrderSpec], limits: Limits, reference: float
) -> float:
    total = 0.0
    for oid, t in sched.delivered_at.items():
        o = orders[oid]
        total += t - reference
        if o.deadline is not None and t > o.deadline:
            total += limits.lateness_weight * o.weight * (t - o.deadline)
    return total


@dataclass(frozen=True)
class Insertion:
    courier_id: str
    order_id: str
    cost: float  # objective increase (minutes)
    stops: tuple[Stop, ...]
    delivered_at: float  # predicted delivery time of the new order
    pickup_at: float  # predicted departure from the pickup (after waiting + service)
    arrival_at: float  # predicted arrival at the pickup


def best_insertion(
    route: RouteState,
    order: OrderSpec,
    orders: dict[str, OrderSpec],
    travel: Travel,
    limits: Limits,
    *,
    pickup_service: float,
    dropoff_service: float,
    onboard_picked_at: dict[str, float] | None = None,
) -> Insertion | None:
    """Cheapest feasible way to add ``order`` to ``route``, or None.

    Tries every (pickup position, dropoff position) pair, so O(n^2) schedule
    evaluations of O(n) each for n existing stops: fine for the small routes
    (2-8 stops) couriers carry.
    """
    if len(route.order_ids() | set(onboard_picked_at or {})) >= route.capacity:
        return None
    all_orders = {**orders, order.id: order}
    base = evaluate(route, route.stops, all_orders, travel, onboard_picked_at)
    if not base.feasible:
        return None
    reference = route.anchor_time
    base_obj = objective(base, all_orders, limits, reference)
    p = Stop(order.id, PICKUP, order.pickup, pickup_service)
    d = Stop(order.id, DROPOFF, order.dropoff, dropoff_service)
    stops = route.stops
    best: Insertion | None = None
    n = len(stops)
    for i in range(n + 1):
        for j in range(i, n + 1):
            cand = [*stops[:i], p, *stops[i:j], d, *stops[j:]]
            sched = evaluate(route, cand, all_orders, travel, onboard_picked_at)
            if not sched.feasible:
                continue
            if not _within_limits(sched, base, order.id, all_orders, limits):
                continue
            cost = objective(sched, all_orders, limits, reference) - base_obj
            # Count the new order from its creation, not from the anchor, so
            # costs are comparable across couriers with different anchors.
            cost += reference - order.created_at
            if best is None or cost < best.cost - 1e-9:
                best = Insertion(
                    route.courier_id,
                    order.id,
                    cost,
                    tuple(cand),
                    sched.delivered_at[order.id],
                    sched.picked_at[order.id],
                    sched.arrived_at[order.id],
                )
    return best


def _within_limits(
    sched: Schedule,
    base: Schedule,
    new_id: str,
    orders: dict[str, OrderSpec],
    limits: Limits,
) -> bool:
    for oid, t in sched.delivered_at.items():
        if oid == new_id:
            continue
        before = base.delivered_at.get(oid)
        if before is None:
            continue
        added = t - before
        if added > limits.max_added_delay_min + 1e-9:
            return False
        # Protect promises, not just per-insertion delay: the delay cap alone
        # lets repeated insertions push an order back without bound (measured:
        # orders stranded on a route for 170 min). An insertion may not make
        # an on-time order late, nor delay an already-late order further.
        deadline = orders[oid].deadline
        if deadline is not None and added > 1e-9 and t > deadline + 1e-9:
            return False
    for oid, t in sched.delivered_at.items():
        picked = sched.picked_at.get(oid)
        if picked is not None and t - picked > limits.max_ride_min + 1e-9:
            return False
    return True


def remove_order(route: RouteState, order_id: str) -> list[Stop]:
    """The route's stops without ``order_id`` (for reassignment)."""
    return [s for s in route.stops if s.order_id != order_id]
