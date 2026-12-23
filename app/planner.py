"""Multi-order dispatch planning over courier routes.

Pure module (see ``app.routing``). Given the couriers' current routes and the
orders waiting for a courier, decide which orders to insert into which routes.

Algorithms (``PlannerConfig.method``)
-------------------------------------
``greedy``
    Orders in age order; each goes to the cheapest insertion among its
    candidate couriers. Fast and simple; early orders can grab couriers that a
    later order needed more.
``cost``
    Sequential cheapest insertion: repeatedly commit the (order, courier) pair
    that costs the fleet least -- the time until the courier delivers it, minus
    the order's own pickup-to-dropoff ride, plus delay imposed on other orders
    -- with the same age credit as the production ``cost`` policy, which it
    generalises to multi-stop routes. Throughput-efficient under scarcity.
``regret``
    Regret-2 insertion (Potvin & Rousseau; Ropke & Pisinger): repeatedly insert
    the order whose second-best option is worst relative to its best, i.e. the
    order that loses most by waiting. Standard construction heuristic for
    routing with time windows.
``matching``
    Rounds of minimum-cost bipartite matching (each courier takes at most one
    new order per round, Hungarian algorithm), repeated with updated routes
    until no feasible insertion remains. With capacity 1 this is the existing
    ``matching`` policy generalised to busy couriers.

All methods share the same insertion cost (``app.routing``), candidate
generation and limits, so differences in simulation come from the algorithm.

Postponement
------------
With ``postpone_slack_min`` set, an order whose food won't be ready for a while
is not assigned yet if the best courier would arrive well before it is ready:
committing a courier early wastes them and forfeits batching with orders that
arrive meanwhile ("rolling horizon"; Ulmer et al. 2021). The order is planned
again on the next round.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from app.dispatch_policy import hungarian
from app.routing import (
    DROPOFF,
    PICKUP,
    Insertion,
    Limits,
    Location,
    OrderSpec,
    RouteState,
    Stop,
    Travel,
    best_insertion,
)

METHODS = ("greedy", "cost", "regret", "matching")

Candidates = Callable[[OrderSpec], Sequence[str]]


@dataclass(frozen=True)
class PlannerConfig:
    method: str = "regret"
    limits: Limits = field(default_factory=Limits)
    pickup_service_min: float = 2.0
    dropoff_service_min: float = 2.0
    # Hold an order while (ready_at - best pickup arrival) exceeds this many minutes.
    postpone_slack_min: float | None = None
    # Minutes of cost added per unit of a courier's penalty (fairness term).
    fairness_weight: float = 0.0
    # Never assign an order whose best insertion costs more than this (minutes);
    # it stays waiting. None: no cap.
    max_cost_min: float | None = None
    # Priority for orders that have waited: minutes of cost credited per minute
    # of age when choosing *which* order is served next (the production
    # policy's alpha). Without it, far-away orders can starve under load.
    age_weight: float = 0.25
    # Regret is capped at this many minutes. Uncapped, an order with a single
    # feasible courier has infinite regret and always goes first, so under
    # scarcity remote orders are served first and throughput collapses
    # (measured: 15-21% undelivered vs 1.4-1.7% for the production policy).
    regret_cap_min: float = 15.0
    # Two-stage commitment: when re-planning tentative orders, moving an order
    # away from its current (tentative) courier costs this many minutes, so
    # plans don't churn for negligible gains.
    switch_penalty_min: float = 2.0
    # Selection credit (minutes) per unit of priority weight above 1. Sequential
    # insertion serves the cheapest order first, and a high-priority order's
    # weighted lateness makes it *more* expensive, so without a credit priority
    # orders would be served later, not sooner.
    priority_credit_min: float = 10.0

    def __post_init__(self) -> None:
        if self.method not in METHODS:
            raise ValueError(f"unknown planner method {self.method!r}")


@dataclass
class PlanResult:
    insertions: list[Insertion]
    postponed: list[str]
    unassignable: list[str]


def plan_routes(
    routes: dict[str, RouteState],
    waiting: Sequence[OrderSpec],
    orders: dict[str, OrderSpec],
    candidates: Candidates,
    travel: Travel,
    cfg: PlannerConfig,
    *,
    now: float,
    onboard: dict[str, dict[str, float]] | None = None,
    courier_penalty: dict[str, float] | None = None,
    incumbent: dict[str, str] | None = None,
    precedence: Mapping[str, float] | None = None,
) -> PlanResult:
    """Insert waiting orders into routes. Mutates ``routes`` (stops) in place.

    ``orders`` must describe every order present on a route; ``onboard`` maps
    courier id -> {order id: picked-up time} for orders already on board;
    ``incumbent`` maps order id -> the courier it was tentatively planned on
    before this round (two-stage commitment); other couriers pay
    ``switch_penalty_min``. ``courier_penalty`` is a per-courier fairness penalty (e.g. how far a
    courier's earnings run ahead of the fleet), scaled by ``fairness_weight``.
    """
    onboard = onboard or {}
    penalty = courier_penalty or {}
    first = precedence or {}
    current = incumbent or {}
    known = {**orders, **{o.id: o for o in waiting}}
    pending = sorted(waiting, key=lambda o: (o.created_at, o.id))
    cand_cache = {o.id: [c for c in candidates(o) if c in routes] for o in pending}
    result = PlanResult([], [], [])

    def options(o: OrderSpec) -> list[Insertion]:
        found = []
        for cid in cand_cache[o.id]:
            ins = best_insertion(
                routes[cid],
                o,
                known,
                travel,
                cfg.limits,
                pickup_service=cfg.pickup_service_min,
                dropoff_service=cfg.dropoff_service_min,
                onboard_picked_at=onboard.get(cid),
            )
            if ins is None:
                continue
            if cfg.fairness_weight:
                ins = replace(ins, cost=ins.cost + cfg.fairness_weight * penalty.get(cid, 0.0))
            if current.get(o.id) not in (None, cid):
                ins = replace(ins, cost=ins.cost + cfg.switch_penalty_min)
            if cfg.max_cost_min is not None and ins.cost > cfg.max_cost_min:
                continue
            found.append(ins)
        found.sort(key=lambda i: (i.cost, i.courier_id))
        return found

    def postpone(o: OrderSpec, best: Insertion) -> bool:
        if cfg.postpone_slack_min is None:
            return False
        return o.ready_at > now and best.arrival_at < o.ready_at - cfg.postpone_slack_min

    def apply(ins: Insertion) -> None:
        routes[ins.courier_id].stops = list(ins.stops)
        result.insertions.append(ins)

    if cfg.method == "greedy":
        for o in pending:
            opts = options(o)
            if not opts:
                result.unassignable.append(o.id)
            elif postpone(o, opts[0]):
                result.postponed.append(o.id)
            else:
                apply(opts[0])
        return result

    def selection_key(o: OrderSpec, opts: list[Insertion]) -> float:
        """Lower is served first."""
        age = now - o.created_at
        credit = cfg.priority_credit_min * max(o.weight - 1.0, 0.0) + first.get(o.id, 0.0)
        if cfg.method == "regret":
            regret = (opts[1].cost if len(opts) > 1 else math.inf) - opts[0].cost
            return -(min(regret, cfg.regret_cap_min) + cfg.age_weight * age + credit)
        # cost: marginal commitment = delivery time from now - own ride + delays
        # (ins.cost counts from creation, hence "- age").
        own_ride = travel(o.pickup, o.dropoff)
        return opts[0].cost - age - own_ride - cfg.age_weight * age - credit

    if cfg.method in ("regret", "cost"):
        remaining = {o.id: o for o in pending}
        opts_by = {oid: options(o) for oid, o in remaining.items()}
        dirty: str | None = None
        while remaining:
            if dirty is not None:
                # Only the changed route's costs moved. A route only grows, so
                # an order with no option can't gain one from it.
                for oid in remaining:
                    if opts_by[oid] and dirty in cand_cache[oid]:
                        opts_by[oid] = options(remaining[oid])
            dirty = None
            best_oid: str | None = None
            best_key: tuple[float, float, str] | None = None
            for oid, o in remaining.items():
                opts = opts_by[oid]
                if not opts:
                    continue
                # Ties: older order, then id.
                key = (selection_key(o, opts), o.created_at, oid)
                if best_key is None or key < best_key:
                    best_key, best_oid = key, oid
            if best_oid is None:
                break
            o = remaining.pop(best_oid)
            chosen = opts_by.pop(best_oid)[0]
            if postpone(o, chosen):
                result.postponed.append(o.id)
                continue
            apply(chosen)
            dirty = chosen.courier_id
        for oid in remaining:
            result.unassignable.append(oid)
        return result

    # matching rounds
    remaining = {o.id: o for o in pending}
    while remaining:
        rows: list[str] = []
        table: list[list[Insertion | None]] = []
        cols: list[str] = []
        col_index: dict[str, int] = {}
        for oid, o in remaining.items():
            opts = options(o)
            if not opts:
                continue
            if postpone(o, opts[0]):
                result.postponed.append(oid)
                continue
            row: dict[str, Insertion] = {}
            for ins in opts:
                if ins.courier_id not in col_index:
                    col_index[ins.courier_id] = len(cols)
                    cols.append(ins.courier_id)
                row[ins.courier_id] = ins
            rows.append(oid)
            table.append([row.get(c) for c in cols])
        for oid in result.postponed:
            remaining.pop(oid, None)
        if not rows:
            break
        width = len(cols)
        big = 1e6
        # Insertion costs count the order's time since creation, a constant
        # per row; with couriers scarce that constant would make *older* orders
        # lose. Count from now instead, then credit age: equal within a row,
        # but it decides which orders win when couriers are scarce.
        matrix = [
            [
                (cell.cost - (1.0 + cfg.age_weight) * (now - remaining[oid].created_at))
                if cell is not None
                else big
                for cell in (r + [None] * (width - len(r)))
            ]
            for oid, r in zip(rows, table, strict=True)
        ]
        n = max(len(rows), width)
        square = [row + [big] * (n - width) for row in matrix] + [
            [big] * n for _ in range(n - len(rows))
        ]
        match = hungarian(square)
        progressed = False
        for i, oid in enumerate(rows):
            j = match[i]
            if j >= width:
                continue
            cell = table[i][j] if j < len(table[i]) else None
            if cell is None:
                continue
            apply(cell)
            remaining.pop(oid)
            progressed = True
        if not progressed:
            break
    result.unassignable.extend(remaining)
    return result


# -- two-stage commitment ("plan, then commit late") --------------------------------


@dataclass(frozen=True)
class CourierPlanState:
    """A courier as the commitment planner sees it.

    ``free_at``/``free_loc``: when and where the courier can start a new pickup
    -- now and its position if idle, otherwise the predicted end of its current
    delivery. Times are minutes on the caller's clock.
    """

    id: str
    free_loc: Location
    free_at: float
    idle: bool
    available_until: float = math.inf


def estimate_free(
    now: float,
    position: Location,
    pickup: Location,
    dropoff: Location,
    picked_up: bool,
    ready_at: float,
    travel: Travel,
    pickup_service: float,
    dropoff_service: float,
) -> float:
    """When a busy courier finishes its current order (it is then at ``dropoff``).

    Not yet picked up: travel to the pickup, wait for readiness, service,
    ride, service. Picked up: ride from the current position, service.
    """
    t = now
    if not picked_up:
        t = max(t + travel(position, pickup), ready_at) + pickup_service
        t += travel(pickup, dropoff)
    else:
        t += travel(position, dropoff)
    return t + dropoff_service


_URGENT_PRECEDENCE_MIN = 1e6  # selection credit: always chosen before non-urgent orders


@dataclass(frozen=True)
class CommitConfig:
    """Parameters of :func:`plan_commitments` (see ``app.config`` for meanings)."""

    planner: PlannerConfig = field(default_factory=lambda: PlannerConfig(method="cost"))
    # None: an idle courier is committed as soon as it is planned.
    commit_slack_min: float | None = None
    lookahead_min: float = 15.0
    max_hold_min: float = 20.0
    capacity: int = 1
    # How orders ready for max_hold_min are protected: "precedence" (selection
    # credit over newer orders; they still take their best courier, idle or
    # busy) or "idle_only" (planned onto idle couriers only; measured to have
    # no effect, kept for the simulation study).
    starvation_guard: str = "precedence"
    # Credit per minute an order has been ready beyond max_hold_min. None:
    # absolute precedence (every such order before any other).
    starvation_credit_per_min: float | None = 3.0


@dataclass(frozen=True)
class Commitment:
    order_id: str
    courier_id: str
    commit: bool  # True: assign now; False: tentative, re-planned next pass
    arrival_at: float
    pickup_at: float
    delivered_at: float
    cost: float


def plan_commitments(
    couriers: Sequence[CourierPlanState],
    waiting: Sequence[OrderSpec],
    fixed: Mapping[str, Sequence[OrderSpec]],
    candidates: Candidates,
    travel: Travel,
    cfg: CommitConfig,
    *,
    now: float,
    incumbent: dict[str, str] | None = None,
) -> tuple[list[Commitment], list[str]]:
    """Decide which waiting orders to assign now and which to plan tentatively.

    Every waiting order is planned (method ``cfg.planner.method``) onto the
    route of an idle courier, or onto the *next* slot of a busy courier that
    is free within ``lookahead_min``. Only plans on idle couriers whose
    pickup is due are committed. Tentative plans keep the courier free and
    are re-planned on the next pass, so a courier that frees up nearby, or a
    better order, can still change them. ``incumbent`` (order -> courier of
    its current tentative plan) adds a switch penalty, so plans don't churn.

    ``fixed``: courier -> tentative orders that stay on its route during this
    pass (planned earlier, not being re-planned now).

    Starvation guard: once an order has been *ready* for ``max_hold_min``,
    every further minute earns it ``starvation_credit_per_min`` minutes of
    precedence over newer orders when couriers are contested.

    Returns (commitments and tentative plans, ids of orders with no feasible
    courier).
    """
    pcfg = cfg.planner
    routes: dict[str, RouteState] = {}
    by_id = {c.id: c for c in couriers}
    specs: dict[str, OrderSpec] = {}
    for c in couriers:
        if not c.idle and c.free_at - now > cfg.lookahead_min:
            continue
        stops: list[Stop] = []
        for o in fixed.get(c.id, ()):
            specs[o.id] = o
            stops += [
                Stop(o.id, PICKUP, o.pickup, pcfg.pickup_service_min),
                Stop(o.id, DROPOFF, o.dropoff, pcfg.dropoff_service_min),
            ]
        routes[c.id] = RouteState(
            c.id,
            c.free_loc,
            max(c.free_at, now),
            stops,
            capacity=cfg.capacity,
            available_until=c.available_until,
        )
    # Waiting counts from readiness: an order whose food isn't ready yet isn't
    # starving, however long ago it was created.
    urgent = {o.id for o in waiting if now - max(o.created_at, o.ready_at) >= cfg.max_hold_min}

    def allowed(o: OrderSpec) -> list[str]:
        found = [cid for cid in candidates(o) if cid in routes]
        if o.id in urgent and cfg.starvation_guard == "idle_only":
            found = [cid for cid in found if by_id[cid].idle]
        return found

    result = plan_routes(
        routes,
        waiting,
        specs,
        allowed,
        travel,
        replace(pcfg, postpone_slack_min=None),
        now=now,
        incumbent=incumbent,
        precedence=(
            {
                o.id: (
                    _URGENT_PRECEDENCE_MIN
                    if cfg.starvation_credit_per_min is None
                    else cfg.starvation_credit_per_min
                    * (now - max(o.created_at, o.ready_at) - cfg.max_hold_min)
                )
                for o in waiting
                if o.id in urgent
            }
            if cfg.starvation_guard == "precedence"
            else None
        ),
    )
    decisions: list[Commitment] = []
    for ins in result.insertions:
        c = by_id[ins.courier_id]
        order = next(o for o in waiting if o.id == ins.order_id)
        first = routes[c.id].stops[0].order_id == ins.order_id if routes[c.id].stops else False
        due = (
            cfg.commit_slack_min is None
            or ins.order_id in urgent
            or ins.arrival_at + cfg.commit_slack_min >= order.ready_at
        )
        decisions.append(
            Commitment(
                ins.order_id,
                ins.courier_id,
                c.idle and first and due,
                ins.arrival_at,
                ins.pickup_at,
                ins.delivered_at,
                ins.cost,
            )
        )
    return decisions, list(result.unassignable) + list(result.postponed)
