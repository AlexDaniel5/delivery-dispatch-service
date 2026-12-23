"""``service_planned``: the service's ``planned`` dispatch policy in the simulator.

Mirrors ``app.dispatch.DispatchService`` with ``DISPATCH_DISPATCH_POLICY=planned``
rather than the v3 ``RoutePlanner`` two-stage strategies:

* the same decision function, :func:`app.planner.plan_commitments`, with the
  service's default parameters (``app.config.Settings``);
* the same triggers: a pass for a new order, a local pass when a courier
  frees up, a full pass every sweep interval;
* the same candidates: the ``k`` nearest idle and the ``k`` nearest busy
  couriers (by position) within the assignment radius, plus the order's
  current planned courier;
* the same view of a busy courier: the end of its current order from
  :func:`app.planner.estimate_free` (from the courier's last known position);
* capacity 1, as in the service: tentative plans are kept here (the
  service's ``orders.planned_courier_id``) and never given to the courier.
  Only a commitment reaches the engine.

``tests/test_planned_crosscheck.py`` checks that the service builds the same
planner input from its database as this kind of in-memory view does.
"""

from __future__ import annotations

import math
from typing import Any

from app.config import Settings
from app.planner import (
    CommitConfig,
    CourierPlanState,
    PlannerConfig,
    estimate_free,
    plan_commitments,
)
from app.routing import DROPOFF, PICKUP, Limits, OrderSpec, Stop
from tools.audit.sim3.engine import SCourier, SOrder, World


def _service_defaults() -> dict[str, Any]:
    fields = Settings.model_fields
    return {name: fields[name].default for name in fields}


class ServicePlanned:
    tentative_assignments = True  # orders are committed only when a courier starts

    def __init__(
        self,
        *,
        sweep_min: float | None = None,
        k: int | None = None,
        commit_slack_min: float | None | str = "default",
        lookahead_min: float | None = None,
        max_hold_min: float | None = None,
        switch_penalty_min: float | None = None,
        lateness_weight: float | None = None,
        age_weight: float | None = None,
        rounds: int = 4,
        starvation_guard: str = "precedence",
        starvation_credit_per_min: float | None | str = "default",
    ) -> None:
        d = _service_defaults()
        self.tick_min = sweep_min if sweep_min is not None else d["sweep_interval_seconds"] / 60
        self.k = k or d["planned_candidates"]
        self.rounds = rounds
        slack = (
            d["planned_commit_slack_minutes"] if commit_slack_min == "default" else commit_slack_min
        )
        self.cfg = CommitConfig(
            planner=PlannerConfig(
                method="cost",
                limits=Limits(
                    lateness_weight=lateness_weight
                    if lateness_weight is not None
                    else d["planned_lateness_weight"]
                ),
                pickup_service_min=d["pickup_service_minutes"],
                dropoff_service_min=d["dropoff_service_minutes"],
                age_weight=age_weight if age_weight is not None else d["dispatch_age_weight"],
                switch_penalty_min=switch_penalty_min
                if switch_penalty_min is not None
                else d["planned_switch_penalty_minutes"],
            ),
            commit_slack_min=slack,  # type: ignore[arg-type]
            lookahead_min=lookahead_min
            if lookahead_min is not None
            else d["planned_lookahead_minutes"],
            max_hold_min=max_hold_min
            if max_hold_min is not None
            else d["planned_max_hold_minutes"],
            starvation_guard=starvation_guard,
            starvation_credit_per_min=d["planned_starvation_credit_per_minute"]  # type: ignore[arg-type]
            if starvation_credit_per_min == "default"
            else starvation_credit_per_min,
        )
        self.planned: dict[str, str] = {}  # order -> courier (orders.planned_courier_id)

    # -- engine hooks ------------------------------------------------------------
    def on_order(self, w: World, o: SOrder) -> None:
        self._pass(w, [o])

    def on_courier_free(self, w: World, c: SCourier) -> None:
        r = w.sc.assignment_radius_km
        near = [
            o
            for o in w.waiting.values()
            if math.hypot(o.spec.pickup[0] - c.pos[0], o.spec.pickup[1] - c.pos[1]) <= r
        ]
        self._pass(w, near)

    def on_tick(self, w: World) -> None:
        self._pass(w, list(w.waiting.values()))

    # -- one dispatch pass ----------------------------------------------------------
    def _courier_state(self, w: World, c: SCourier, now: float) -> CourierPlanState | None:
        until = c.shift.end
        if c.target is None and not c.route:
            return CourierPlanState(c.id, c.pos, now, True, until)
        held = [s.order_id for s in ([c.target] if c.target else []) + c.route]
        if len(set(held)) != 1:
            return None  # not a capacity-1 courier (warm start); not plannable
        o = w.orders[held[0]].spec
        free = estimate_free(
            now,
            c.pos,
            o.pickup,
            o.dropoff,
            o.id in c.onboard,
            o.ready_at,
            w.planner_travel(),
            self.cfg.planner.pickup_service_min,
            self.cfg.planner.dropoff_service_min,
        )
        return CourierPlanState(c.id, o.dropoff, free, False, until)

    def _pass(self, w: World, orders: list[SOrder]) -> None:
        for _ in range(self.rounds):
            orders = [o for o in orders if o.spec.id in w.waiting]
            if not orders:
                return
            if not self._round(w, orders):
                return

    def _round(self, w: World, orders: list[SOrder]) -> bool:
        now = w.now
        radius = w.sc.assignment_radius_km
        states: dict[str, CourierPlanState] = {}
        for c in w.couriers.values():
            if not c.dispatchable or c.shift.end <= now:
                continue
            st = self._courier_state(w, c, now)
            if st is not None:
                states[c.id] = st
        if not states:
            return False
        positions = {cid: w.couriers[cid].pos for cid in states}

        def nearest(p: tuple[float, float], idle: bool) -> list[str]:
            found = sorted(
                (math.hypot(p[0] - q[0], p[1] - q[1]), cid)
                for cid, q in positions.items()
                if states[cid].idle == idle
            )
            return [cid for d, cid in found if d <= radius][: self.k]

        replanned = {o.spec.id for o in orders}
        fixed: dict[str, list[OrderSpec]] = {}
        for oid, cid in sorted(self.planned.items()):
            if oid not in replanned and oid in w.waiting and cid in states:
                fixed.setdefault(cid, []).append(w.orders[oid].spec)
        incumbent = {
            o.spec.id: self.planned[o.spec.id] for o in orders if o.spec.id in self.planned
        }

        def candidates(spec: OrderSpec) -> list[str]:
            ids = nearest(spec.pickup, True) + nearest(spec.pickup, False)
            inc = incumbent.get(spec.id)
            if inc is not None and inc in states and inc not in ids:
                ids.append(inc)
            return ids

        specs = sorted((o.spec for o in orders), key=lambda s: (s.created_at, s.id))
        decisions, unplanned = w.timed_plan(
            lambda: plan_commitments(
                list(states.values()),
                specs,
                fixed,
                candidates,
                w.planner_travel(),
                self.cfg,
                now=now,
                incumbent=incumbent,
            )
        )
        committed = False
        for d in decisions:
            so = w.orders[d.order_id]
            if so.last_planned is not None and so.last_planned != d.courier_id:
                so.plan_changes += 1
                w.counters["plan_changes"] += 1
            so.last_planned = d.courier_id
            if so.first_assigned is None:
                so.first_assigned = now  # first plan (metrics only)
            if d.commit:
                self.planned.pop(d.order_id, None)
                c = w.couriers[d.courier_id]
                assert c.target is None and not c.route
                w.assign(
                    d.courier_id,
                    [
                        Stop(
                            d.order_id, PICKUP, so.spec.pickup, self.cfg.planner.pickup_service_min
                        ),
                        Stop(
                            d.order_id,
                            DROPOFF,
                            so.spec.dropoff,
                            self.cfg.planner.dropoff_service_min,
                        ),
                    ],
                )
                committed = True
            else:
                self.planned[d.order_id] = d.courier_id
        for oid in unplanned:
            self.planned.pop(oid, None)
        return committed
