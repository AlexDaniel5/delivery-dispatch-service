"""Dispatch strategies for the v3 simulator.

Each strategy calls the application's own planning code (``app.dispatch_policy``
for the current production policy, ``app.planner`` / ``app.routing`` for
multi-order planning), so simulated results describe real code.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from app.dispatch_policy import FreeCourier, WaitingOrder, plan
from app.planner import PlannerConfig, plan_routes
from app.routing import PICKUP, Limits, OrderSpec, RouteState, best_insertion, evaluate, objective
from tools.audit.sim3.engine import SCourier, SOrder, World

LAT0, LON0 = 52.50, 13.40
KM_LAT = 111.195
KM_LON = KM_LAT * math.cos(math.radians(LAT0))


def to_ll(p: tuple[float, float]) -> tuple[float, float]:
    return LAT0 + p[1] / KM_LAT, LON0 + p[0] / KM_LON


class Production:
    """The service today: one order per courier, event-driven, ``cost`` policy."""

    def __init__(self, alpha: float = 0.25, policy: str = "cost", sweep_min: float = 0.5) -> None:
        self.alpha = alpha
        self.policy = policy
        self.tick_min = sweep_min  # stands in for the periodic sweep

    def _pass(self, w: World) -> None:
        if not w.waiting:
            return
        free = [c for c in w.couriers.values() if c.dispatchable and not c.busy]
        if not free:
            return
        pending = list(w.waiting.values())
        orders = [
            WaitingOrder(o.spec.id, *to_ll(o.spec.pickup), w.now - o.spec.created_at)
            for o in pending
        ]
        couriers = [FreeCourier(c.id, *to_ll(c.pos)) for c in free]
        decided = w.timed_plan(
            lambda: plan(
                orders,
                couriers,
                radius_km=w.sc.assignment_radius_km,
                speed_kmh=w.sc.speed_kmh,
                age_weight=self.alpha,
                policy=self.policy,
            )
        )
        for a in decided:
            o = w.orders[a.order_id]
            from app.routing import DROPOFF, Stop

            w.assign(
                a.courier_id,
                [
                    Stop(o.spec.id, PICKUP, o.spec.pickup, w.sc.pickup_service_min),
                    Stop(o.spec.id, DROPOFF, o.spec.dropoff, w.sc.dropoff_service_min),
                ],
            )

    def on_order(self, w: World, o: SOrder) -> None:
        self._pass(w)

    def on_courier_free(self, w: World, c: SCourier) -> None:
        self._pass(w)

    def on_tick(self, w: World) -> None:
        self._pass(w)


@dataclass
class Grid:
    """Uniform grid over courier anchors for candidate search."""

    cell_km: float
    cells: dict[tuple[int, int], list[tuple[str, tuple[float, float]]]] = field(
        default_factory=lambda: defaultdict(list)
    )

    def key(self, p: tuple[float, float]) -> tuple[int, int]:
        return (math.floor(p[0] / self.cell_km), math.floor(p[1] / self.cell_km))

    def add(self, cid: str, p: tuple[float, float]) -> None:
        self.cells[self.key(p)].append((cid, p))

    def nearest(self, p: tuple[float, float], k: int, radius: float) -> list[str]:
        kx, ky = self.key(p)
        reach = math.ceil(radius / self.cell_km)
        found: list[tuple[float, str]] = []
        for dx in range(-reach, reach + 1):
            for dy in range(-reach, reach + 1):
                for cid, q in self.cells.get((kx + dx, ky + dy), ()):
                    d = math.hypot(p[0] - q[0], p[1] - q[1])
                    if d <= radius:
                        found.append((d, cid))
        found.sort()
        return [cid for _, cid in found[:k]]


class RoutePlanner:
    """Multi-order planning with ``app.planner`` (rolling horizon + event triggers).

    Options:
      capacity      max orders a courier holds at once (1 = no batching)
      tick_min      re-plan interval (rolling horizon)
      immediate     also plan as soon as an order arrives / a courier frees up
      k             candidate couriers per order (nearest anchors in radius)
      reassign_margin_min   move an un-picked order to another courier when that
                    improves total delivery time by at least this much (None: off)
      zone_km       partition dispatch into square zones of this size (None: global)
      fairness_weight  minutes of cost per delivery a courier is ahead of its
                    fair share (0: off)
    """

    def __init__(
        self,
        cfg: PlannerConfig,
        *,
        capacity: int = 2,
        tick_min: float = 1.0,
        immediate: bool = True,
        k: int = 8,
        reassign_margin_min: float | None = None,
        zone_km: float | None = None,
        zone_border_km: float = 0.0,
        reassign_max_per_tick: int = 20,
        commit_ahead_min: float | None = None,
        replan_tentative: bool = False,
    ) -> None:
        self.cfg = cfg
        self.capacity = capacity
        self.tick_min = tick_min
        self.immediate = immediate
        self.k = k
        self.reassign_margin = reassign_margin_min
        self.zone_km = zone_km
        self.zone_border = zone_border_km
        self.reassign_max = reassign_max_per_tick
        # Only plan onto couriers that will be free to act within this many
        # minutes (their anchor time). None: no limit. 0: idle couriers only.
        self.commit_ahead = commit_ahead_min
        # Two-stage commitment: every tick, un-started pickups go back to the
        # pool and are re-planned with the switching penalty.
        self.replan = replan_tentative
        self.moves = 0

    def _zone(self, p: tuple[float, float]) -> tuple[int, int] | None:
        if self.zone_km is None:
            return None
        return (math.floor(p[0] / self.zone_km), math.floor(p[1] / self.zone_km))

    def _in_zone(self, p: tuple[float, float], z: tuple[int, int]) -> bool:
        """Within the zone square or ``zone_border`` km of it."""
        size = self.zone_km or 0.0
        x0, y0 = z[0] * size, z[1] * size
        dx = max(x0 - p[0], 0.0, p[0] - (x0 + size))
        dy = max(y0 - p[1], 0.0, p[1] - (y0 + size))
        return math.hypot(dx, dy) <= self.zone_border

    def _views(self, w: World) -> tuple[dict[str, tuple[RouteState, dict[str, float]]], Grid, Grid]:
        """Planner views of couriers with spare capacity, indexed separately
        for idle and busy couriers.

        Separate indexes matter: busy couriers' anchors cluster at restaurants,
        so "the k nearest anchors" can be all busy couriers and hide an idle
        one slightly further away (measured: p95 delivery +9 min, late orders
        x5 with a single index and k=8).
        """
        views: dict[str, tuple[RouteState, dict[str, float]]] = {}
        idle, busy = Grid(cell_km=2.0), Grid(cell_km=2.0)
        for c in w.couriers.values():
            if not c.dispatchable:
                continue
            rs, onboard = w.route_state(c, self.capacity)
            load = len(rs.order_ids() | set(onboard))
            if load >= self.capacity:
                continue
            if self.commit_ahead is not None and (
                rs.anchor_time - w.now > self.commit_ahead or (self.commit_ahead == 0 and c.busy)
            ):
                continue
            views[c.id] = (rs, onboard)
            (busy if c.busy else idle).add(c.id, rs.anchor_loc)
        return views, idle, busy

    def _near(
        self, idle: Grid, busy: Grid, p: tuple[float, float], k: int, radius: float
    ) -> list[str]:
        return idle.nearest(p, k, radius) + busy.nearest(p, k, radius)

    def _penalties(self, w: World) -> dict[str, float]:
        if not self.cfg.fairness_weight:
            return {}
        active = {
            c.id: c.active_min + ((w.now - c._active_since) if c._active_since is not None else 0.0)
            for c in w.couriers.values()
        }
        tot_d = sum(c.deliveries for c in w.couriers.values())
        tot_h = sum(active.values()) / 60
        if tot_h <= 0:
            return {}
        rate = tot_d / tot_h
        return {
            c.id: c.deliveries - rate * active[c.id] / 60
            for c in w.couriers.values()
            if active[c.id] > 0
        }

    def _plan(
        self, w: World, only: list[SOrder] | None = None, incumbent: dict[str, str] | None = None
    ) -> None:
        pending = only if only is not None else list(w.waiting.values())
        pending = [o for o in pending if o.spec.id in w.waiting]
        if not pending:
            return
        views, idle, busy = self._views(w)
        if not views:
            return
        radius = w.sc.assignment_radius_km

        def candidates(o: OrderSpec) -> list[str]:
            if self.zone_km is None:
                return self._near(idle, busy, o.pickup, self.k, radius)
            z = self._zone(o.pickup)
            assert z is not None
            near = self._near(idle, busy, o.pickup, self.k * 4, radius)
            return [c for c in near if self._in_zone(views[c][0].anchor_loc, z)][: 2 * self.k]

        routes = {cid: v[0] for cid, v in views.items()}
        onboard = {cid: v[1] for cid, v in views.items()}
        specs = {oid: w.orders[oid].spec for rs in routes.values() for oid in rs.order_ids()}
        specs.update({oid: w.orders[oid].spec for ob in onboard.values() for oid in ob})
        before = {cid: list(rs.stops) for cid, rs in routes.items()}
        travel = w.planner_travel()
        w.timed_plan(
            lambda: plan_routes(
                routes,
                [o.spec for o in pending],
                specs,
                candidates,
                travel,
                self.cfg,
                now=w.now,
                onboard=onboard,
                courier_penalty=self._penalties(w),
                incumbent=incumbent,
            )
        )
        if incumbent:
            for oid, cid in incumbent.items():
                now_on = w.orders[oid].courier
                if now_on is not None and now_on != cid:
                    self.moves += 1
                    w.counters["reassigned"] += 1
        for cid, rs in routes.items():
            if rs.stops != before[cid]:
                w.assign(cid, rs.stops)

    def _reassign(self, w: World) -> None:
        """Move un-picked orders whose courier now looks slow to a better courier."""
        margin = self.reassign_margin
        if margin is None:
            return
        travel = w.planner_travel()
        views, idle, busy = self._views(w)
        limits: Limits = self.cfg.limits
        # Collect un-picked orders predicted late, most late first, and
        # consider at most `reassign_max` per tick (bounded planning time).
        late: list[tuple[float, SCourier, RouteState, dict[str, float], str]] = []
        for c in w.couriers.values():
            if c.state != "on" or not c.route:
                continue
            rs, onboard = w.route_state(c, self.capacity + 1)
            specs = {oid: w.orders[oid].spec for oid in rs.order_ids() | set(onboard)}
            base = evaluate(rs, rs.stops, specs, travel, onboard)
            if not base.feasible:
                continue
            for st in rs.stops:
                dl = specs[st.order_id].deadline
                if st.kind != PICKUP or dl is None:
                    continue
                lateness = base.delivered_at.get(st.order_id, math.inf) - dl
                if lateness > 0:
                    late.append((lateness, c, rs, onboard, st.order_id))
        late.sort(key=lambda x: -x[0])
        moved: set[str] = set()
        for _, c, rs, onboard, oid in late[: self.reassign_max]:
            if c.id in moved:
                continue  # its route changed; re-evaluate next tick
            specs = {x: w.orders[x].spec for x in rs.order_ids() | set(onboard)}
            spec = specs[oid]
            base = evaluate(rs, rs.stops, specs, travel, onboard)
            without = [st for st in rs.stops if st.order_id != oid]
            sched_wo = evaluate(rs, without, specs, travel, onboard)
            saving = objective(base, specs, limits, w.now) - objective(
                sched_wo, specs, limits, w.now
            )
            best: tuple[float, str, Any] | None = None
            for cid in self._near(idle, busy, spec.pickup, self.k, w.sc.assignment_radius_km):
                if cid == c.id or cid in moved:
                    continue
                ors, ob = views[cid]
                ospecs = {x: w.orders[x].spec for x in ors.order_ids() | set(ob)}
                ins = best_insertion(
                    ors,
                    spec,
                    ospecs,
                    travel,
                    limits,
                    pickup_service=self.cfg.pickup_service_min,
                    dropoff_service=self.cfg.dropoff_service_min,
                    onboard_picked_at=ob,
                )
                if ins is None:
                    continue
                # Compare like with like: insertion cost counts from creation.
                added = ins.cost - (ors.anchor_time - spec.created_at)
                if best is None or added < best[0]:
                    best = (added, cid, ins)
            if best is None or saving - best[0] < margin:
                continue
            w.unassign(oid)
            w.assign(best[1], list(best[2].stops))
            moved.update((c.id, best[1]))

    def on_order(self, w: World, o: SOrder) -> None:
        if self.immediate:
            self._plan(w, [o])

    def on_courier_free(self, w: World, c: SCourier) -> None:
        if self.immediate and w.waiting:
            self._plan(w)

    def on_tick(self, w: World) -> None:
        if self.replan:
            incumbent: dict[str, str] = {}
            for c in w.couriers.values():
                if c.state == "on":
                    incumbent.update(w.release_tentative(c))
            self._plan(w, incumbent=incumbent)
            return
        self._reassign(w)
        self._plan(w)


def build(name: str, **overrides: Any) -> Any:
    """Named strategies used by the CLI and the results tables."""
    lim = Limits()
    if name == "production":
        return Production(alpha=overrides.get("alpha", 0.25))
    if name.startswith("service_planned"):
        # The service's planned policy (service_strategy.py); variants differ
        # from the service defaults only in the named parameter.
        from tools.audit.sim3.service_strategy import ServicePlanned

        variants: dict[str, dict[str, Any]] = {
            "service_planned": {},
            "service_planned_slack3": {"commit_slack_min": 3.0},
            "service_planned_nohold": {"max_hold_min": 1e9},
            "service_planned_absolute": {"starvation_credit_per_min": None},
            "service_planned_hold10": {"max_hold_min": 10.0},
            "service_planned_look5": {"lookahead_min": 5.0},
            "service_planned_tick1": {"sweep_min": 1.0},
            "service_planned_idleonly": {"starvation_guard": "idle_only"},
            "service_planned_h30": {"max_hold_min": 30.0},
            "service_planned_h45": {"max_hold_min": 45.0},
            "service_planned_h20b1": {"max_hold_min": 20.0, "starvation_credit_per_min": 1.0},
            "service_planned_h20b3": {"max_hold_min": 20.0, "starvation_credit_per_min": 3.0},
            "service_planned_h30b2": {"max_hold_min": 30.0, "starvation_credit_per_min": 2.0},
            "service_planned_h10b1": {"max_hold_min": 10.0, "starvation_credit_per_min": 1.0},
        }
        if name not in variants:
            raise KeyError(name)
        return ServicePlanned(**{**variants[name], **overrides})
    if name == "production_a0":
        return Production(alpha=0.0)
    methods = {
        "single_regret": {"capacity": 1, "cfg": PlannerConfig(method="regret", limits=lim)},
        "batch2_greedy": {"capacity": 2, "cfg": PlannerConfig(method="greedy", limits=lim)},
        "batch2_regret": {"capacity": 2, "cfg": PlannerConfig(method="regret", limits=lim)},
        "single_cost": {"capacity": 1, "cfg": PlannerConfig(method="cost", limits=lim)},
        "batch2_cost": {"capacity": 2, "cfg": PlannerConfig(method="cost", limits=lim)},
        "single_cost_late": {
            "capacity": 1,
            "cfg": PlannerConfig(method="cost", limits=lim),
            "commit_ahead_min": 0.0,
        },
        "single_cost_2stage": {
            "capacity": 1,
            "cfg": PlannerConfig(method="cost", limits=lim),
            "replan_tentative": True,
        },
        "batch2_cost_2stage": {
            "capacity": 2,
            "cfg": PlannerConfig(method="cost", limits=lim),
            "replan_tentative": True,
        },
        # Fairness weight 3 (min per delivery above the fleet's per-hour rate):
        # chosen by tools/audit/sim3/fairness_sweep.py (results_v3.md).
        "batch2_cost_2stage_fair": {
            "capacity": 2,
            "cfg": PlannerConfig(method="cost", limits=lim, fairness_weight=3.0),
            "replan_tentative": True,
        },
        "batch3_cost_2stage": {
            "capacity": 3,
            "cfg": PlannerConfig(method="cost", limits=lim),
            "replan_tentative": True,
        },
        "batch2_regret_2stage": {
            "capacity": 2,
            "cfg": PlannerConfig(method="regret", limits=lim),
            "replan_tentative": True,
        },
        "batch3_cost": {"capacity": 3, "cfg": PlannerConfig(method="cost", limits=lim)},
        "batch2_cost_reassign": {
            "capacity": 2,
            "cfg": PlannerConfig(method="cost", limits=lim),
            "reassign_margin_min": 5.0,
        },
        "batch3_cost_reassign": {
            "capacity": 3,
            "cfg": PlannerConfig(method="cost", limits=lim),
            "reassign_margin_min": 5.0,
        },
        "batch2_matching": {"capacity": 2, "cfg": PlannerConfig(method="matching", limits=lim)},
        "batch3_regret": {"capacity": 3, "cfg": PlannerConfig(method="regret", limits=lim)},
        "batch2_regret_postpone": {
            "capacity": 2,
            "cfg": PlannerConfig(method="regret", limits=lim, postpone_slack_min=5.0),
        },
        "batch2_regret_reassign": {
            "capacity": 2,
            "cfg": PlannerConfig(method="regret", limits=lim),
            "reassign_margin_min": 5.0,
        },
        "batch2_regret_fair": {
            "capacity": 2,
            "cfg": PlannerConfig(method="regret", limits=lim, fairness_weight=3.0),
        },
        "batch2_regret_zones5": {
            "capacity": 2,
            "cfg": PlannerConfig(method="regret", limits=lim),
            "zone_km": 5.0,
        },
        "batch2_regret_zones5_b2": {
            "capacity": 2,
            "cfg": PlannerConfig(method="regret", limits=lim),
            "zone_km": 5.0,
            "zone_border_km": 2.0,
        },
        "batch2_regret_zones10_b2": {
            "capacity": 2,
            "cfg": PlannerConfig(method="regret", limits=lim),
            "zone_km": 10.0,
            "zone_border_km": 2.0,
        },
        "batch3_regret_postpone": {
            "capacity": 3,
            "cfg": PlannerConfig(method="regret", limits=lim, postpone_slack_min=5.0),
        },
    }
    if name not in methods:
        raise KeyError(name)
    kw: dict[str, Any] = dict(methods[name])
    kw.update(overrides)
    cfg = kw.pop("cfg")
    return RoutePlanner(cfg, **kw)


STRATEGY_NAMES = (
    "production",
    "production_a0",
    "single_regret",
    "batch2_greedy",
    "batch2_regret",
    "single_cost",
    "single_cost_late",
    "single_cost_2stage",
    "batch2_cost_2stage",
    "batch3_cost_2stage",
    "batch2_cost_2stage_fair",
    "batch2_regret_2stage",
    "batch2_cost",
    "batch3_cost",
    "batch2_cost_reassign",
    "batch3_cost_reassign",
    "batch2_matching",
    "batch3_regret",
    "batch2_regret_postpone",
    "batch2_regret_reassign",
    "batch2_regret_fair",
    "batch2_regret_zones5",
    "batch2_regret_zones5_b2",
    "batch2_regret_zones10_b2",
    "batch3_regret_postpone",
    "service_planned",
    "service_planned_slack3",
    "service_planned_nohold",
    "service_planned_hold10",
    "service_planned_look5",
    "service_planned_tick1",
    "service_planned_idleonly",
)
