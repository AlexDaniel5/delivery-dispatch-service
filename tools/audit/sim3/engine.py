"""Discrete-event execution of courier routes for the v3 simulator.

The engine owns the "real world": actual travel times (expected time x traffic
x per-courier speed x per-leg noise), actual food-ready times, failed
deliveries, disconnections and shift ends. Strategies (``strategies.py``) only
see what a dispatcher would see: estimated ready times, expected travel times,
courier anchors and routes. They return route changes; the engine executes them.

A courier's *committed* stop is the one it is currently driving to; plans may
change everything after it.
"""

from __future__ import annotations

import heapq
import math
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.routing import DROPOFF, PICKUP, OrderSpec, RouteState, Stop
from tools.audit.sim3.workload import OrderGen, Point, ShiftGen, WarmOrder, Workload


@dataclass
class SOrder:
    gen: OrderGen
    spec: OrderSpec
    courier: str | None = None
    first_assigned: float | None = None
    picked: float | None = None
    delivered: float | None = None
    failed: float | None = None
    reassignments: int = 0
    requeues: int = 0
    # v4 bookkeeping (metrics only; no strategy reads these).
    committed: float | None = None  # first irrevocable assignment (see World.tentative)
    last_planned: str | None = None  # courier of the latest plan containing the order
    plan_changes: int = 0  # times the planned courier changed (tentative moves included)
    pickup_started: float | None = None  # a courier first started driving to the pickup


@dataclass
class SCourier:
    id: str
    shift: ShiftGen
    pos: Point
    state: str = "off"  # off | on | disconnected | leaving
    target: Stop | None = None  # committed stop
    target_eta: float = 0.0  # planner's expected completion of target
    route: list[Stop] = field(default_factory=list)  # after target
    onboard: dict[str, float] = field(default_factory=dict)  # order -> picked time
    leg_seq: int = 0
    target_done: float = 0.0  # actual completion time of the committed stop
    rng: random.Random = field(default_factory=random.Random)
    km: float = 0.0
    km_empty: float = 0.0
    busy_min: float = 0.0
    active_min: float = 0.0
    deliveries: int = 0
    _busy_since: float | None = None
    _active_since: float | None = None
    idle_since: float = 0.0

    @property
    def busy(self) -> bool:
        return self.target is not None or bool(self.route)

    @property
    def dispatchable(self) -> bool:
        return self.state == "on"


class World:
    """State + event loop. ``strategy`` is called on ticks and events."""

    def __init__(self, wl: Workload, strategy: Any, seed: int) -> None:
        self.wl = wl
        self.sc = wl.scenario
        self.strategy = strategy
        self.now = self.sc.start - self.sc.lead_in
        self.orders: dict[str, SOrder] = {}
        self.waiting: dict[str, SOrder] = {}  # need a courier (insertion order = age)
        self.couriers: dict[str, SCourier] = {}
        self._ev: list[tuple[float, int, str, Any]] = []
        self._seq = 0
        self.plan_ms: list[float] = []
        self.counters: dict[str, int] = {
            "reassigned": 0,
            "requeued": 0,
            "plans": 0,
            "plan_changes": 0,
            "incidents": 0,
        }
        # Two-stage strategies hold orders tentatively: an order is committed
        # only when its courier starts driving to the pickup. A strategy says
        # so with ``tentative_assignments = True`` (RoutePlanner: ``replan``).
        self.tentative = bool(
            getattr(strategy, "tentative_assignments", getattr(strategy, "replan", False))
        )
        for s in wl.shifts:
            c = SCourier(f"c{s.courier}", s, s.pos, rng=random.Random(f"travel-{seed}-{s.courier}"))
            self.couriers[c.id] = c
            self._push(s.start, "login", c.id)
            self._push(s.end, "logout", c.id)
            for start, dur in s.disconnects:
                self._push(start, "disconnect", (c.id, dur))
            for at, dur in s.incidents:
                self._push(at, "incident", (c.id, dur))
        for wo in wl.warm:  # after the logins at the same time (heap ties: seq)
            self._push(self.sc.start - self.sc.lead_in, "warm", wo)
        for o in wl.orders:
            self._push(o.created, "arrive", o)
        tick = getattr(strategy, "tick_min", None)
        if tick:
            self._push(self.sc.start, "tick", None)

    # -- travel ----------------------------------------------------------------
    def expected_travel(self, a: Point, b: Point, at: float | None = None) -> float:
        d = math.hypot(a[0] - b[0], a[1] - b[1]) * self.sc.road_factor
        return d / self.sc.speed_kmh * 60 * self.sc.traffic(self.now if at is None else at)

    def planner_travel(self) -> Callable[[Point, Point], float]:
        traffic = self.sc.traffic(self.now)
        k = self.sc.road_factor / self.sc.speed_kmh * 60 * traffic
        return lambda a, b: math.hypot(a[0] - b[0], a[1] - b[1]) * k

    # -- events ------------------------------------------------------------------
    def _push(self, t: float, kind: str, obj: Any) -> None:
        self._seq += 1
        heapq.heappush(self._ev, (t, self._seq, kind, obj))

    def run(self) -> None:
        end = self.sc.end + self.sc.drain
        handlers = {
            "arrive": self._on_arrive,
            "stop": self._on_stop,
            "login": self._on_login,
            "logout": self._on_logout,
            "disconnect": self._on_disconnect,
            "reconnect": self._on_reconnect,
            "tick": self._on_tick,
            "incident": self._on_incident,
            "warm": self._on_warm,
        }
        while self._ev:
            t, _, kind, obj = heapq.heappop(self._ev)
            if t > end:
                break
            self.now = t
            handlers[kind](obj)
        self.now = end
        for c in self.couriers.values():
            self._close_intervals(c)

    def _on_arrive(self, o: OrderGen) -> None:
        so = SOrder(o, self._spec(o))
        spec = so.spec
        self.orders[spec.id] = so
        self.waiting[spec.id] = so
        self.strategy.on_order(self, so)

    def _spec(self, o: OrderGen) -> OrderSpec:
        return OrderSpec(
            id=f"o{o.id}",
            pickup=o.pickup,
            dropoff=o.dropoff,
            created_at=o.created,
            ready_at=o.ready_estimate,
            deadline=o.deadline,
            weight=o.weight,
        )

    def _on_warm(self, wo: WarmOrder) -> None:
        """Warm start: the courier already holds this order (assigned before t0)."""
        c = self.couriers[f"c{wo.courier}"]
        assert c.state == "on" and not c.busy, c.id
        so = SOrder(wo.order, self._spec(wo.order))
        oid = so.spec.id
        self.orders[oid] = so
        so.courier = so.last_planned = c.id
        so.first_assigned = so.committed = wo.order.created
        drop = Stop(oid, DROPOFF, wo.order.dropoff, self.sc.dropoff_service_min)
        if wo.picked:
            so.picked = self.now
            c.pos = wo.order.pickup
            c.onboard[oid] = self.now
            c.route = [drop]
        else:
            c.route = [Stop(oid, PICKUP, wo.order.pickup, self.sc.pickup_service_min), drop]
        self._start_next(c)

    def _on_incident(self, arg: tuple[str, float]) -> None:
        """The courier's current leg stalls; the planner isn't told (it sees
        the anchor time slip as the clock passes the expected completion)."""
        cid, dur = arg
        c = self.couriers[cid]
        if c.state not in ("on", "leaving") or c.target is None:
            return  # idle or offline: nothing to delay
        self.counters["incidents"] += 1
        c.leg_seq += 1
        c.target_done += dur
        self._push(c.target_done, "stop", (c.id, c.leg_seq))

    def _on_tick(self, _: Any) -> None:
        self.strategy.on_tick(self)
        if self.now < self.sc.end + self.sc.drain:
            self._push(self.now + self.strategy.tick_min, "tick", None)

    def _on_login(self, cid: str) -> None:
        c = self.couriers[cid]
        c.state = "on"
        c._active_since = self.now
        c.idle_since = self.now
        self.strategy.on_courier_free(self, c)

    def _on_logout(self, cid: str) -> None:
        c = self.couriers[cid]
        if c.state == "off":
            return
        self._release_unpicked(c)
        c.state = "leaving"
        self._maybe_leave(c)

    def _maybe_leave(self, c: SCourier) -> None:
        if c.state == "leaving" and not c.busy:
            self._close_intervals(c)
            c.state = "off"

    def _on_disconnect(self, arg: tuple[str, float]) -> None:
        cid, dur = arg
        c = self.couriers[cid]
        if c.state != "on":
            return
        self._release_unpicked(c)
        if c._active_since is not None:
            c.active_min += self.now - c._active_since
            c._active_since = None
        c.state = "disconnected"
        self._push(self.now + dur, "reconnect", cid)

    def _on_reconnect(self, cid: str) -> None:
        c = self.couriers[cid]
        if c.state != "disconnected":
            return
        c.state = "on" if self.now < c.shift.end else "leaving"
        if c.state == "on":
            c._active_since = self.now
            if not c.busy:
                c.idle_since = self.now
            self.strategy.on_courier_free(self, c)
        else:
            self._maybe_leave(c)

    def _release_unpicked(self, c: SCourier) -> None:
        """The dispatcher takes back orders the courier hasn't picked up.

        On-board orders stay with the courier, who physically still has them.
        A leg in progress to a pickup is abandoned; the courier stays at its
        last stop (approximation: the abandoned leg's distance is still counted).
        """
        unpicked = {s.order_id for s in c.route if s.kind == PICKUP}
        if c.target is not None and c.target.kind == PICKUP:
            unpicked.add(c.target.order_id)
            c.target = None
            c.leg_seq += 1  # invalidates the pending stop event
        c.route = [s for s in c.route if s.order_id not in unpicked]
        for oid in sorted(unpicked):
            self._requeue(oid)
        if c.target is None:
            self._start_next(c)

    def _requeue(self, oid: str) -> None:
        so = self.orders[oid]
        if so.picked is not None or so.delivered is not None:
            return
        so.courier = None
        so.requeues += 1
        self.counters["requeued"] += 1
        self.waiting[oid] = so

    # -- route execution -----------------------------------------------------------
    def assign(self, cid: str, stops: list[Stop]) -> None:
        """Replace courier ``cid``'s plan after its committed stop with ``stops``."""
        c = self.couriers[cid]
        for s in stops:
            so = self.orders[s.order_id]
            if s.kind == PICKUP and so.courier != cid:
                if so.courier is not None:
                    so.reassignments += 1
                    self.counters["reassigned"] += 1
                if so.last_planned is not None and so.last_planned != cid:
                    so.plan_changes += 1
                    self.counters["plan_changes"] += 1
                so.courier = so.last_planned = cid
                if so.first_assigned is None:
                    so.first_assigned = self.now
                if so.committed is None and not self.tentative:
                    so.committed = self.now
                self.waiting.pop(s.order_id, None)
        c.route = list(stops)
        if c.target is None:
            self._start_next(c)

    def release_tentative(self, c: SCourier) -> dict[str, str]:
        """Two-stage commitment: take back orders whose pickup the courier hasn't
        started driving to. Returns {order: courier} for the switching penalty.
        Not counted as reassignments (the courier was never told)."""
        tentative = {
            s.order_id
            for s in c.route
            if s.kind == PICKUP and not (c.target is not None and c.target.order_id == s.order_id)
        }
        if not tentative:
            return {}
        c.route = [s for s in c.route if s.order_id not in tentative]
        for oid in tentative:
            so = self.orders[oid]
            so.courier = None
            self.waiting[oid] = so
        return dict.fromkeys(tentative, c.id)

    def unassign(self, oid: str) -> None:
        """Take an un-picked order off its courier's plan (not the committed stop)."""
        so = self.orders[oid]
        if so.courier is None or so.picked is not None:
            return
        c = self.couriers[so.courier]
        if c.target is not None and c.target.order_id == oid:
            return
        c.route = [s for s in c.route if s.order_id != oid]
        so.courier = None
        # Counted here: assign() can't see the move once courier is cleared.
        so.reassignments += 1
        self.counters["reassigned"] += 1
        self.waiting[oid] = so

    def _start_next(self, c: SCourier) -> None:
        if c.target is not None:
            return
        if not c.route:
            self._mark_idle(c)
            return
        s = c.route.pop(0)
        c.target = s
        if c._busy_since is None:
            c._busy_since = self.now
        exp = self.expected_travel(c.pos, s.loc)
        actual = (
            exp
            * c.shift.speed_factor
            * c.shift.hidden_slow
            * c.rng.lognormvariate(0.0, self.sc.travel_noise_sigma)
        )
        dist = math.hypot(c.pos[0] - s.loc[0], c.pos[1] - s.loc[1]) * self.sc.road_factor
        c.km += dist
        if not c.onboard:
            c.km_empty += dist
        c.leg_seq += 1
        arrive = self.now + actual
        o = self.orders[s.order_id]
        if s.kind == PICKUP:
            if o.committed is None:
                o.committed = self.now  # the courier is now driving to it
            if o.pickup_started is None:
                o.pickup_started = self.now
            done = max(arrive, o.gen.ready) + s.service_min
            c.target_eta = (
                max(self.now + exp * c.shift.speed_factor, o.spec.ready_at) + s.service_min
            )
        else:
            extra = self.sc.failed_wait_min if o.gen.fails else 0.0
            done = arrive + s.service_min + extra
            c.target_eta = self.now + exp * c.shift.speed_factor + s.service_min
        c.target_done = done
        self._push(done, "stop", (c.id, c.leg_seq))

    def _on_stop(self, arg: tuple[str, int]) -> None:
        cid, seq = arg
        c = self.couriers[cid]
        if seq != c.leg_seq or c.target is None:
            return
        s = c.target
        c.pos = s.loc
        c.target = None
        o = self.orders[s.order_id]
        if s.kind == PICKUP:
            o.picked = self.now
            c.onboard[o.spec.id] = self.now
        else:
            c.onboard.pop(o.spec.id, None)
            if o.gen.fails:
                o.failed = self.now
            else:
                o.delivered = self.now
                c.deliveries += 1
        self._start_next(c)
        if c.target is None:
            self._maybe_leave(c)
            if c.state == "on":
                self.strategy.on_courier_free(self, c)

    def _mark_idle(self, c: SCourier) -> None:
        if c._busy_since is not None:
            c.busy_min += self.now - c._busy_since
            c._busy_since = None
        c.idle_since = self.now

    def _close_intervals(self, c: SCourier) -> None:
        if c._busy_since is not None:
            c.busy_min += self.now - c._busy_since
            c._busy_since = None
        if c._active_since is not None:
            c.active_min += self.now - c._active_since
            c._active_since = None

    # -- planner view ----------------------------------------------------------
    def route_state(self, c: SCourier, capacity: int) -> tuple[RouteState, dict[str, float]]:
        """The courier as the planner sees it: anchor, stops after it, on-board orders."""
        onboard = dict(c.onboard)
        if c.target is None:
            anchor_loc, anchor_t = c.pos, self.now
        else:
            anchor_loc, anchor_t = c.target.loc, max(self.now, c.target_eta)
            if c.target.kind == PICKUP:
                onboard[c.target.order_id] = anchor_t
            else:
                onboard.pop(c.target.order_id, None)
        rs = RouteState(
            c.id,
            anchor_loc,
            anchor_t,
            list(c.route),
            capacity,
            c.shift.speed_factor,
            available_until=c.shift.end,
        )
        return rs, onboard

    def timed_plan(self, fn: Callable[[], Any]) -> Any:
        t0 = time.perf_counter()
        out = fn()
        self.plan_ms.append((time.perf_counter() - t0) * 1000)
        self.counters["plans"] += 1
        return out
