"""Regression tests for the v3 simulator (``pytest tools/audit/sim3``).

They pin what the simulator's conclusions rest on: runs are reproducible, the
engine conserves orders and respects physical order (ready -> pickup ->
dropoff), multi-stop strategies respect courier capacity and shift ends, the
``production`` strategy really calls the service's dispatch policy, and the
counters behind the reported metrics count what they claim to.
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

import pytest

from tools.audit.sim3 import metrics
from tools.audit.sim3.engine import World
from tools.audit.sim3.scenarios import SCENARIOS
from tools.audit.sim3.strategies import build
from tools.audit.sim3.workload import City, Scenario, generate

# A small, quick scenario: one hour of a small town, busy enough that couriers
# are shared and batching happens, with disconnects and failed deliveries on.
TINY = Scenario(
    "tiny",
    (City("t", (0.0, 0.0), 4.0, n_merchants=30, orders_per_hour_peak=60, couriers_peak=18),),
    start=12 * 60.0,
    end=13 * 60.0,
    drain=60.0,
    warmup=10.0,
    disconnects_per_courier_hour=0.4,
    failed_delivery_rate=0.1,
    travel_noise_sigma=0.3,
)

STRATS = [
    "production",
    "single_cost_2stage",
    "batch3_cost_2stage",
    "batch2_cost_reassign",
    "service_planned",
]


def run(strategy: str, seed: int = 0, sc: Scenario = TINY) -> World:
    w = World(generate(sc, seed), build(strategy), seed)
    w.run()
    return w


def comparable(m: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in m.items() if not k.startswith("plan_ms")}


def test_workload_is_deterministic_per_seed() -> None:
    a, b, c = generate(TINY, 1), generate(TINY, 1), generate(TINY, 2)
    assert a.orders == b.orders and a.shifts == b.shifts
    assert a.orders != c.orders
    assert len(a.orders) > 30  # not vacuous


@pytest.mark.parametrize("strategy", STRATS)
def test_run_is_deterministic(strategy: str) -> None:
    assert comparable(metrics.compute(run(strategy))) == comparable(metrics.compute(run(strategy)))


@pytest.mark.parametrize("strategy", STRATS)
def test_orders_are_conserved_and_physically_ordered(strategy: str) -> None:
    w = run(strategy)
    gen = {str(o.id): o for o in w.wl.orders}
    assert len(w.orders) == len(gen)
    done = 0
    for so in w.orders.values():
        g = so.gen
        assert not (so.delivered is not None and so.failed is not None)
        if so.picked is not None:
            assert so.picked >= g.ready - 1e-9  # food can't leave before it's ready
            assert so.picked >= g.created
        if so.delivered is not None:
            assert so.picked is not None and so.delivered > so.picked
            done += 1
        if so.failed is not None:
            assert so.picked is not None and so.failed > so.picked
    # Every order the run measured ended somewhere, and most were delivered.
    assert done > 0.8 * len(w.orders)
    # Nothing is double-booked: each order is on at most one courier's plan.
    seen: dict[str, str] = {}
    for c in w.couriers.values():
        for s in ([c.target] if c.target else []) + c.route:
            assert seen.setdefault(s.order_id, c.id) == c.id


@pytest.mark.parametrize(
    ("strategy", "capacity"),
    [("batch3_cost_2stage", 3), ("single_cost_2stage", 1), ("service_planned", 1)],
)
def test_capacity_and_shift_end_are_respected(
    strategy: str, capacity: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    peak = {"load": 0}
    late_pickups: list[tuple[str, float, float]] = []
    orig = World.assign

    def spy(self: World, cid: str, stops: list[Any]) -> None:
        orig(self, cid, stops)
        c = self.couriers[cid]
        ids = {s.order_id for s in ([c.target] if c.target else []) + c.route} | set(c.onboard)
        # Chaining: an order whose dropoff is the committed stop is being
        # handed over now and doesn't count; everything else does.
        if c.target is not None and c.target.kind == "dropoff":
            ids.discard(c.target.order_id)
        peak["load"] = max(peak["load"], len(ids))
        assert len(ids) <= capacity, (cid, ids)
        assert len(c.onboard) <= capacity  # physically carried

    orig_start = World._start_next

    def start_spy(self: World, c: Any) -> None:
        orig_start(self, c)
        t = c.target
        if t is not None and t.kind == "pickup" and self.now > c.shift.end + 1e-9:
            late_pickups.append((c.id, self.now, c.shift.end))

    monkeypatch.setattr(World, "assign", spy)
    monkeypatch.setattr(World, "_start_next", start_spy)
    run(strategy)
    # Not vacuous: with capacity > 1 couriers really carried several orders.
    assert (peak["load"] > 1) == (capacity > 1)
    assert late_pickups == []


def test_service_planned_uses_the_service_decision_function_and_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import Settings
    from tools.audit.sim3 import service_strategy

    s = Settings()
    strat = build("service_planned")
    assert strat.tentative_assignments
    assert strat.tick_min == s.sweep_interval_seconds / 60
    assert strat.k == s.planned_candidates
    cfg = strat.cfg
    assert (cfg.commit_slack_min, cfg.lookahead_min, cfg.max_hold_min) == (
        s.planned_commit_slack_minutes,
        s.planned_lookahead_minutes,
        s.planned_max_hold_minutes,
    )
    assert cfg.starvation_credit_per_min == s.planned_starvation_credit_per_minute
    assert cfg.planner.switch_penalty_min == s.planned_switch_penalty_minutes
    assert cfg.planner.limits.lateness_weight == s.planned_lateness_weight
    assert build("service_planned_nohold").cfg.max_hold_min > 1e6
    calls = {"n": 0, "incumbent": 0, "fixed": 0}
    real = service_strategy.plan_commitments

    def spy(*a: Any, **kw: Any) -> Any:
        calls["n"] += 1
        # Earlier tentative plans reach the planner (orders.planned_courier_id
        # in the service): as incumbents when re-planned, else as fixed stops.
        calls["incumbent"] += bool(kw.get("incumbent"))
        calls["fixed"] += bool(a[2])
        return real(*a, **kw)

    monkeypatch.setattr(service_strategy, "plan_commitments", spy)
    # Commitments only ever go to idle couriers (capacity 1): assign() is
    # never called on a courier that already has work.
    orig = World.assign

    def assign(self: World, cid: str, stops: list[Any]) -> None:
        c = self.couriers[cid]
        assert c.target is None and not c.route and not c.onboard
        orig(self, cid, stops)

    monkeypatch.setattr(World, "assign", assign)
    w = run("service_planned")
    assert calls["n"] > 10 and calls["incumbent"] > 0 and calls["fixed"] > 0
    # Late commitment is visible: some orders were planned before committed.
    assert any(
        o.committed is not None and o.first_assigned is not None and o.committed > o.first_assigned
        for o in w.orders.values()
    )


def test_production_strategy_calls_the_service_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.dispatch_policy as dp
    from tools.audit.sim3 import strategies

    assert strategies.plan is dp.plan  # the strategy uses the service's function...
    calls = {"n": 0}
    real = dp.plan

    def spy(*a: Any, **k: Any) -> Any:
        calls["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(strategies, "plan", spy)  # ...and does call it
    w = run("production")
    assert calls["n"] > 10
    assert sum(1 for o in w.orders.values() if o.delivered is not None) > 30


def test_reassignment_counter_counts_moves() -> None:
    # Regression: World.unassign cleared the courier before assign() looked at
    # it, so the "reassigned" metric was always 0.
    w = run("batch2_cost_reassign", sc=replace(TINY, supply_ratio=0.7))
    moved = sum(o.reassignments for o in w.orders.values())
    assert moved > 0
    assert w.counters["reassigned"] == moved


def test_undelivered_orders_count_as_infinite_delivery_time() -> None:
    # Percentiles must not silently drop orders that never arrived (ttd_max is
    # the longest *observed* delivery and stays finite).
    sc = replace(TINY, supply_ratio=0.15, drain=5.0)
    m = metrics.compute(run("production", sc=sc))
    assert m["undelivered_pct"] > 5
    assert math.isinf(m["ttd_p95"])
    assert math.isfinite(m["ttd_max"])


def test_named_scenarios_generate() -> None:
    for name, sc in SCENARIOS.items():
        if name == "scale":
            continue  # large; exercised by the CLI
        wl = generate(sc, 0)
        assert wl.orders and wl.shifts, name


def test_planner_is_told_when_each_shift_ends() -> None:
    w = World(generate(TINY, 0), build("batch2_cost_2stage"), 0)
    for c in list(w.couriers.values())[:5]:
        rs, _ = w.route_state(c, 2)
        assert rs.available_until == c.shift.end


def test_shift_end_awareness_cuts_orders_handed_back_at_logout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Measured consequence of telling the planner when shifts end: orders are
    # no longer queued behind couriers about to log off and handed back.
    sc = replace(TINY, disconnects_per_courier_hour=0.0, shift_hours=(0.75, 1.5))
    count = {"n": 0}
    orig_logout = World._on_logout

    def logout_spy(self: World, cid: str) -> None:
        before = self.counters["requeued"]
        orig_logout(self, cid)
        count["n"] += self.counters["requeued"] - before

    monkeypatch.setattr(World, "_on_logout", logout_spy)

    def handed_back() -> int:
        count["n"] = 0
        for seed in (0, 1, 2):
            run("batch3_cost_2stage", seed, sc)
        return count["n"]

    aware = handed_back()
    orig_rs = World.route_state

    def blind(self: World, c: Any, capacity: int) -> Any:
        rs, onboard = orig_rs(self, c, capacity)
        rs.available_until = math.inf
        return rs, onboard

    monkeypatch.setattr(World, "route_state", blind)
    unaware = handed_back()
    assert unaware > 20  # the scenario exercises it
    assert aware < 0.5 * unaware


# ---------------------------------------------------------------------------
# v4: scenario mechanisms, warm start, priorities, metrics, study runner.

import hashlib  # noqa: E402
import statistics  # noqa: E402
from pathlib import Path  # noqa: E402

from tools.audit.sim3 import study  # noqa: E402
from tools.audit.sim3.scenarios import SCENARIOS_V4  # noqa: E402
from tools.audit.sim3.workload import (  # noqa: E402
    OrderClass,
    OrderGen,
    ShiftGen,
    Spike,
    SupplyGap,
    Workload,
)

# sha256 prefixes of the v3 workloads, recorded before the v4 changes: the
# v3 results (results_v3*.md) stay reproducible only if these hold.
V3_FINGERPRINTS = {
    "normal-0": "1f992f24ec623eac",
    "normal-1": "8b9445c91d4d4139",
    "high-0": "2c0bb7b783747741",
    "high-1": "e814583f1611e75b",
    "spike-0": "d54d1a1d3dea0e75",
    "spike-1": "33f91480bdc3d5bd",
    "undersupply-0": "3f1383054acf4e54",
    "undersupply-1": "0d1c37bca6114f4b",
    "sprawl-0": "efba1145c70c5ede",
    "sprawl-1": "a7c669979b468089",
    "parcel-0": "66e4d32c45fba513",
    "parcel-1": "1c9609b85a7d4114",
    "messy-0": "0c4738842f21f055",
    "messy-1": "76373b3a3cd1ac3c",
    "scale-0": "c71ad85c01a7f7d3",
    "scale-1": "409e4a1b78bf5163",
}


def v3_fingerprint(wl: Workload) -> str:
    h = hashlib.sha256()
    for o in wl.orders:
        h.update(
            repr(
                (o.id, o.city, o.created, o.pickup, o.dropoff, o.ready, o.ready_estimate,
                 o.deadline, o.fails)
            ).encode()
        )  # fmt: skip
    for s in wl.shifts:
        h.update(
            repr((s.courier, s.city, s.start, s.end, s.pos, s.speed_factor, s.disconnects)).encode()
        )
    return h.hexdigest()[:16]


def test_v3_workloads_are_unchanged() -> None:
    got = {
        f"{n}-{seed}": v3_fingerprint(generate(SCENARIOS[n], seed))
        for n in SCENARIOS
        for seed in (0, 1)
    }
    assert got == V3_FINGERPRINTS
    # v3 workloads carry none of the v4 features.
    wl = generate(SCENARIOS["messy"], 0)
    assert not wl.warm
    assert {(o.kind, o.weight) for o in wl.orders} == {("food", 1.0)}
    assert {(s.hidden_slow, s.incidents) for s in wl.shifts} == {(1.0, ())}


def _base(o: OrderGen) -> tuple[Any, ...]:
    return (o.id, o.created, o.pickup, o.dropoff, o.ready, o.fails)


@pytest.mark.parametrize("name", sorted(SCENARIOS_V4))
def test_v4_workloads_are_deterministic_per_seed(name: str) -> None:
    sc = SCENARIOS_V4[name]
    a, b, c = generate(sc, 3), generate(sc, 3), generate(sc, 4)
    assert (a.orders, a.shifts, a.warm) == (b.orders, b.shifts, b.warm)
    assert a.orders != c.orders
    assert len(a.orders) > 100


def test_variants_keep_the_base_scenarios_orders() -> None:
    # New randomness comes from separate streams, so a deadline/priority/prep
    # variant differs from "normal" only in what it changes.
    base = [_base(o) for o in generate(SCENARIOS["normal"], 0).orders]
    for name in ("v4_sla30", "v4_sla45_60", "v4_priority", "v4_deadline_mix",
                 "v4_prep_optimistic", "v4_slow_couriers", "v4_incidents",
                 "v4_supply_remote"):  # fmt: skip
        wl = generate(SCENARIOS_V4[name], 0)
        got = [_base(o) for o in wl.orders]
        if name == "v4_deadline_mix":  # parcels become ready at creation
            got = [g for g, o in zip(got, wl.orders, strict=True) if o.kind != "parcel"]
            keep = {g[0] for g in got}
            assert got == [b for b in base if b[0] in keep], name
        else:
            assert got == base, name
    normal_shifts = generate(SCENARIOS["normal"], 0).shifts
    for name in ("v4_slow_couriers", "v4_incidents"):
        shifts = generate(SCENARIOS_V4[name], 0).shifts
        assert [(s.start, s.end, s.pos, s.speed_factor) for s in shifts] == [
            (s.start, s.end, s.pos, s.speed_factor) for s in normal_shifts
        ], name


def test_geography_scenarios_shape_demand() -> None:
    corridor = generate(SCENARIOS_V4["v4_geo_corridor"], 0)
    pts = [p for o in corridor.orders for p in (o.pickup, o.dropoff)]
    pts += corridor.merchants["metro"] + [s.pos for s in corridor.shifts]
    assert all(abs(x) <= 14 + 1e-9 and abs(y) <= 2 + 1e-9 for x, y in pts)
    xs = [o.pickup[0] for o in corridor.orders]
    assert max(xs) - min(xs) > 20  # a strip, not a disc

    def median_r(name: str) -> float:
        wl = generate(SCENARIOS_V4[name], 0)
        return statistics.median(math.hypot(*o.pickup) for o in wl.orders)

    assert median_r("v4_geo_centre") < 0.5 * median_r("v4_geo_polycentric")
    poly = generate(SCENARIOS_V4["v4_geo_polycentric"], 0)
    assert len(poly.hotspots["metro"]) == 5
    near = sum(
        1 for o in poly.orders if min(math.dist(o.pickup, h) for h in poly.hotspots["metro"]) < 2.0
    )
    assert near > 0.7 * len(poly.orders)


def test_local_spike_draws_extra_orders_from_one_district() -> None:
    wl = generate(SCENARIOS_V4["v4_spike_local"], 0)
    sp = wl.scenario.spikes[0]
    hot = wl.hotspots["metro"][sp.hotspot or 0]

    def share(orders: list[OrderGen]) -> float:
        return sum(1 for o in orders if math.dist(o.pickup, hot) < 2.5) / len(orders)

    inside = [o for o in wl.orders if sp.start <= o.created < sp.start + sp.duration]
    outside = [o for o in wl.orders if not sp.start <= o.created < sp.start + sp.duration]
    assert share(inside) > share(outside) + 0.3


def _logged_in(wl: Workload, t: float) -> int:
    return sum(1 for s in wl.shifts if s.start <= t < s.end)


def test_supply_gap_and_remote_origin_take_effect() -> None:
    gap = generate(SCENARIOS_V4["v4_supply_gap"], 0)
    normal = generate(SCENARIOS["normal"], 0)
    g = gap.scenario.supply_gaps[0]
    mid = g.start + g.duration / 2
    assert _logged_in(gap, mid) < 0.7 * _logged_in(normal, mid)
    after = g.start + g.duration + 20
    assert _logged_in(gap, after) > 0.8 * _logged_in(normal, after)  # supply recovers

    remote = generate(SCENARIOS_V4["v4_supply_remote"], 0)
    ox, oy, r = remote.scenario.courier_origin or (0, 0, 0)
    at_depot = sum(1 for s in remote.shifts if math.dist(s.pos, (ox, oy)) <= r + 1e-9)
    assert 0.65 < at_depot / len(remote.shifts) < 0.95
    assert sum(1 for s in normal.shifts if math.dist(s.pos, (ox, oy)) <= r) < 5


def test_deadline_scenarios_set_promises() -> None:
    def slas(name: str) -> list[float]:
        return [o.deadline - o.created for o in generate(SCENARIOS_V4[name], 0).orders]

    assert all(abs(x - 30.0) < 1e-9 for x in slas("v4_sla30"))
    loose = slas("v4_sla45_60")
    assert min(loose) >= 45 and max(loose) <= 60 and max(loose) - min(loose) > 10
    same_day = slas("v4_parcel_sameday")
    assert min(same_day) >= 120 and max(same_day) <= 360
    mix = generate(SCENARIOS_V4["v4_deadline_mix"], 0).orders
    kinds = {k: [o for o in mix if o.kind == k] for k in ("food_tight", "food", "parcel")}
    shares = {k: len(v) / len(mix) for k, v in kinds.items()}
    assert abs(shares["food_tight"] - 0.4) < 0.08 and abs(shares["parcel"] - 0.3) < 0.08
    assert all(25 <= o.deadline - o.created <= 35 for o in kinds["food_tight"])
    assert all(120 <= o.deadline - o.created <= 240 for o in kinds["parcel"])
    assert all(o.ready == o.created == o.ready_estimate for o in kinds["parcel"])
    assert all(o.ready > o.created for o in kinds["food"])


def test_prep_time_scenarios_change_spread_and_estimate_bias() -> None:
    def prep(name: str) -> list[float]:
        return [o.ready - o.created for o in generate(SCENARIOS_V4[name], 0).orders]

    assert statistics.pstdev(prep("v4_prep_highvar")) > 2.5 * statistics.pstdev(
        prep("v4_prep_lowvar")
    )

    def est_ratio(wl: Workload) -> float:
        return statistics.median(
            (o.ready_estimate - o.created) / (o.ready - o.created) for o in wl.orders
        )

    assert 0.65 < est_ratio(generate(SCENARIOS_V4["v4_prep_optimistic"], 0)) < 0.75
    assert 0.93 < est_ratio(generate(SCENARIOS["normal"], 0)) < 1.07


def test_slow_couriers_and_incidents_are_generated() -> None:
    slow = generate(SCENARIOS_V4["v4_slow_couriers"], 0).shifts
    share = sum(1 for s in slow if s.hidden_slow > 1) / len(slow)
    assert 0.12 < share < 0.4
    assert {s.hidden_slow for s in slow} == {1.0, 1.6}
    inc = generate(SCENARIOS_V4["v4_incidents"], 0).shifts
    hours = sum(s.end - s.start for s in inc) / 60
    n = sum(len(s.incidents) for s in inc)
    assert 0.2 < n / hours < 0.4
    assert all(s.start <= t < s.end and 5 <= d <= 20 for s in inc for t, d in s.incidents)


# A hand-built world: one courier at the origin, one order at (3, 0) -> (3, 4),
# no noise. Expected travel is 1.3 / 18 * 60 = 4.333 min per km.
HAND = Scenario(
    "hand",
    (City("h", (0.0, 0.0), 6.0, n_merchants=1, orders_per_hour_peak=1, couriers_peak=1),),
    start=600.0,
    end=660.0,
    drain=120.0,
    warmup=0.0,
    travel_noise_sigma=0.0,
    disconnects_per_courier_hour=0.0,
    failed_delivery_rate=0.0,
)
KM_MIN = 1.3 / 18 * 60


def hand_world(
    slow: float = 1.0, incidents: tuple[tuple[float, float], ...] = (), strategy: str = "production"
) -> World:
    wl = Workload(HAND)
    wl.orders = [OrderGen(0, "h", 600.0, (3.0, 0.0), (3.0, 4.0), 600.0, 600.0, 650.0, False)]
    wl.shifts = [ShiftGen(0, "h", 570.0, 900.0, (0.0, 0.0), 1.0, (), slow, incidents)]
    w = World(wl, build(strategy), 0)
    w.run()
    return w


def test_hand_world_delivery_time_is_exact() -> None:
    o = hand_world().orders["o0"]
    assert o.delivered == pytest.approx(600 + 3 * KM_MIN + 2 + 4 * KM_MIN + 2)


def test_hidden_slowness_delays_the_courier_but_not_the_plan() -> None:
    fast, slow = hand_world().orders["o0"], hand_world(slow=2.0).orders["o0"]
    assert slow.delivered is not None and fast.delivered is not None
    assert slow.delivered - fast.delivered == pytest.approx(7 * KM_MIN)
    w = World(generate(SCENARIOS_V4["v4_slow_couriers"], 0), build("batch2_cost_2stage"), 0)
    c = next(c for c in w.couriers.values() if c.shift.hidden_slow > 1)
    rs, _ = w.route_state(c, 2)
    assert rs.speed_factor == c.shift.speed_factor  # the planner isn't told


def test_incident_stalls_the_current_leg_only() -> None:
    base = hand_world().orders["o0"].delivered
    w = hand_world(incidents=((605.0, 10.0),))
    assert w.orders["o0"].delivered == pytest.approx(base + 10.0)
    assert w.counters["incidents"] == 1
    idle = hand_world(incidents=((590.0, 10.0),))  # before any order: no effect
    assert idle.orders["o0"].delivered == pytest.approx(base)
    assert idle.counters["incidents"] == 0


# Every v4 mechanism at once, on the small TINY town.
KITCHEN_SINK = replace(
    TINY,
    name="sink",
    lead_in=0.0,
    warm_share=0.8,
    sla_range=(35.0, 55.0),
    order_mix=(OrderClass("food", 0.7, (30.0, 50.0)), OrderClass("parcel", 0.3, (90.0, 150.0),
                                                                prep=False)),
    prep_estimate_bias=0.8,
    priority_share=0.25,
    supply_gaps=(SupplyGap(12 * 60 + 20, 20, 0.5),),
    courier_origin=(2.0, 0.0, 1.0),
    courier_origin_share=0.5,
    slow_courier_share=0.3,
    incidents_per_courier_hour=0.3,
    spikes=(Spike(12 * 60 + 10, 15, 2.0, hotspot=0),),
)  # fmt: skip


@pytest.mark.parametrize("strategy", STRATS)
def test_v4_run_is_deterministic(strategy: str) -> None:
    a = metrics.compute(run(strategy, 5, KITCHEN_SINK))
    b = metrics.compute(run(strategy, 5, KITCHEN_SINK))
    assert comparable(a) == comparable(b)
    assert a["warm_orders"] > 5 and a["incidents"] > 0 and a["hi_orders"] > 0


@pytest.mark.parametrize("strategy", ["production", "batch2_cost_2stage"])
def test_warm_start_conserves_carried_orders_and_excludes_them(
    strategy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    at_start: list[tuple[bool, bool, bool]] = []
    orig = World._on_warm

    def spy(self: World, wo: Any) -> None:
        orig(self, wo)
        c = self.couriers[f"c{wo.courier}"]
        oid = f"o{wo.order.id}"
        # (picked, physically on board, courier is moving on it)
        at_start.append((wo.picked, oid in c.onboard, c.target is not None))

    monkeypatch.setattr(World, "_on_warm", spy)
    w = run(strategy, 1, KITCHEN_SINK)
    assert at_start and all(p == onboard and moving for p, onboard, moving in at_start)
    sc = KITCHEN_SINK
    warm = {f"o{wo.order.id}": wo for wo in w.wl.warm}
    assert {wo.picked for wo in warm.values()} == {True, False}
    assert len(w.orders) == len(w.wl.orders) + len(warm)  # nothing lost or invented
    planned = {
        s.order_id for c in w.couriers.values() for s in ([c.target] if c.target else []) + c.route
    }
    for oid, wo in warm.items():
        so = w.orders[oid]
        assert wo.order.created < sc.start  # placed before the simulation
        # Every carried order ends delivered, failed, or still accounted for
        # (waiting, or on a plan) when the run stops.
        done = so.delivered is not None or so.failed is not None
        assert done or oid in w.waiting or oid in planned, oid
        # Held by the same courier from the start (never handed back unless
        # the courier disconnected before picking it up).
        assert so.courier == f"c{wo.courier}" or so.requeues > 0
        if wo.picked:
            assert so.picked == sc.start - sc.lead_in
            assert so.delivered is None or so.delivered < sc.start + 45
    finished = sum(
        1 for oid in warm if w.orders[oid].delivered is not None or w.orders[oid].failed is not None
    )
    assert finished >= 0.85 * len(warm)
    m = metrics.compute(w)
    window = [o for o in w.wl.orders if sc.start + sc.warmup <= o.created <= sc.end]
    assert m["orders"] == len(window)  # warm orders are not measured
    assert m["hi_orders"] + m["lo_orders"] == m["orders"]


def test_order_priority_reaches_the_planner() -> None:
    w = run("batch2_cost_2stage", 0, KITCHEN_SINK)
    weights = [so.spec.weight for so in w.orders.values()]
    assert {so.spec.weight == so.gen.weight for so in w.orders.values()} == {True}
    assert set(weights) == {1.0, 3.0}
    wl = generate(SCENARIOS_V4["v4_priority"], 0)
    share = sum(1 for o in wl.orders if o.weight > 1) / len(wl.orders)
    assert 0.13 < share < 0.27


def test_commitment_and_plan_change_bookkeeping() -> None:
    two = run("batch2_cost_2stage", 0)
    assert two.tentative
    committed = [o for o in two.orders.values() if o.committed is not None]
    assert committed and all(o.committed == o.pickup_started for o in committed)
    # Tentative plans come first: many orders were planned before commitment.
    assert sum(1 for o in committed if o.first_assigned < o.committed) > 0.3 * len(committed)
    assert two.counters["plan_changes"] == sum(o.plan_changes for o in two.orders.values()) > 0
    assert metrics.compute(two)["plan_changes"] > 0
    once = run("batch2_cost", 0)
    assert not once.tentative
    assert all(
        o.committed == o.first_assigned for o in once.orders.values() if o.committed is not None
    )
    prod = run("production", 0)
    assert not prod.tentative


def test_v4_metric_definitions_on_a_hand_checked_case() -> None:
    sc = replace(HAND, warmup=0.0)
    wl = Workload(sc)
    for i in range(4):
        c = 610.0 + 5 * i
        wl.orders.append(
            OrderGen(i, "h", c, (1.0, 0.0), (2.0, 0.0), c, c, c + 30, i == 3, "food",
                     3.0 if i in (0, 3) else 1.0)
        )  # fmt: skip
    w = World(wl, build("production"), 0)
    for o in wl.orders:
        w._on_arrive(o)
    o0, o1, o2, o3 = (w.orders[f"o{i}"] for i in range(4))
    c0, c1, c3 = o0.gen.created, o1.gen.created, o3.gen.created
    # o0: high priority, on time, its planned courier changed twice.
    o0.first_assigned, o0.committed, o0.pickup_started = c0 + 1, c0 + 5, c0 + 5
    o0.picked, o0.delivered, o0.plan_changes = c0 + 10, c0 + 20, 2
    # o1: late (delivered 40 min after creation, promise 30), committed after 25 min.
    o1.first_assigned, o1.committed, o1.pickup_started = c1, c1 + 25, c1 + 25
    o1.picked, o1.delivered = c1 + 30, c1 + 40
    # o2: never planned, never delivered.
    # o3: high priority, failed delivery (excluded from on-time), committed at 45 min.
    o3.first_assigned, o3.committed, o3.pickup_started = c3 + 40, c3 + 45, c3 + 45
    o3.picked, o3.failed = c3 + 50, c3 + 60
    m = metrics.compute(w)
    assert m["orders"] == 4
    assert m["on_time_pct"] == pytest.approx(100 / 3)  # 1 of 3 non-failed
    assert m["on_time_delivered_pct"] == pytest.approx(50.0)  # 1 of 2 delivered
    assert m["late_or_undelivered_pct"] == pytest.approx(200 / 3)
    assert m["late_pct"] == pytest.approx(50.0)  # v3 metric unchanged
    assert m["undelivered_n"] == 1
    assert m["ttc_p50"] == 25 and math.isinf(m["ttc_p95"]) and math.isinf(m["wait_commit_max"])
    assert m["tta_plan_p50"] == 1  # [0, 1, 40, inf]
    assert m["starved20_pct"] == 75.0  # 25, 45, never
    assert m["starved40_pct"] == 50.0  # 45, never
    assert m["tts_p50"] == 25 and m["starved_start40_pct"] == 50.0
    assert m["plan_changes"] == 2 and m["plan_changes_per_order"] == 0.5
    assert (m["hi_orders"], m["lo_orders"]) == (2, 2)
    assert m["hi_on_time_pct"] == 100.0 and m["lo_on_time_pct"] == 0.0
    assert m["hi_ttd_p95"] == 20.0 and math.isinf(m["lo_ttd_p95"])
    # No high-priority orders: the split is reported as not applicable.
    for so in (o0, o3):
        so.gen = replace(so.gen, weight=1.0)
    m = metrics.compute(w)
    assert m["hi_orders"] == 0 and math.isnan(m["hi_on_time_pct"])


def test_study_paired_ci_and_pairing_by_seed() -> None:
    mean, half, bad = study.paired_ci([1.0, 2.0, 3.0, math.inf])
    assert (mean, bad) == (2.0, 1)
    assert half == pytest.approx(4.303 * 1.0 / math.sqrt(3))
    assert study.t95(7) == 2.365 and study.t95(40) == pytest.approx(2.02, abs=0.01)
    rows = [
        {"scenario": "s", "strategy": st, "seed": seed, "x": float(v)}
        for st, vals in (("production", (10, 20, 30)), ("new", (12, 21, 33)))
        for seed, v in zip((2, 0, 1), vals, strict=True)
    ]
    res = study.Results(rows, "production")
    mean, half, _ = res.delta("s", "new", "x")
    assert mean == pytest.approx(2.0)  # (2 + 1 + 3) / 3, paired by seed
    assert half == pytest.approx(4.303 * 1.0 / math.sqrt(3))
    assert res.cell("s", "new", "x") == "+2.0 ±2.5"


def test_study_runner_skips_unknown_strategies(tmp_path: Path, capsys: Any) -> None:
    prefix = tmp_path / "r"
    rc = study.main(
        ["--scenarios", "v4_low", "--strategies", "production", "single_cost",
         "no_such_strategy", "--seeds", "2", "--workers", "2", "--out-prefix", str(prefix)]
    )  # fmt: skip
    assert rc == 0
    assert "'no_such_strategy' does not exist" in capsys.readouterr().err
    text = Path(f"{prefix}_summary.md").read_text()
    assert "Seeds: 0..1" in text
    assert "Code at launch: HEAD" in text and "git diff app | sha256sum` = " in text
    assert "Skipped (no such strategy yet): no_such_strategy" in text
    assert "| v4_low |" in text and "single_cost" in text
    assert "## v4_low" in Path(f"{prefix}_full.md").read_text()
