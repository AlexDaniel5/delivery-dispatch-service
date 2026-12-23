"""Multi-stop route evaluation, insertion and planning (app.routing, app.planner)."""

from __future__ import annotations

import itertools
import math
import random

import pytest

from app.planner import METHODS, PlannerConfig, plan_routes
from app.routing import (
    DROPOFF,
    PICKUP,
    Limits,
    OrderSpec,
    RouteState,
    Stop,
    best_insertion,
    evaluate,
    objective,
)


def travel(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1]) * 3.0  # 3 min per unit


def order(oid: str, p: tuple[float, float], d: tuple[float, float], **kw: float) -> OrderSpec:
    return OrderSpec(
        id=oid,
        pickup=p,
        dropoff=d,
        created_at=kw.get("created_at", 0.0),
        ready_at=kw.get("ready_at", 0.0),
        deadline=kw.get("deadline"),
    )


def stops_for(o: OrderSpec) -> list[Stop]:
    return [Stop(o.id, PICKUP, o.pickup, 1.0), Stop(o.id, DROPOFF, o.dropoff, 1.0)]


def test_evaluate_waits_for_food_and_rejects_dropoff_before_pickup() -> None:
    o = order("a", (1, 0), (2, 0), ready_at=10.0)
    r = RouteState("c", (0, 0), 0.0, capacity=2)
    sched = evaluate(r, stops_for(o), {"a": o}, travel)
    assert sched.arrived_at["a"] == pytest.approx(3.0)
    assert sched.picked_at["a"] == pytest.approx(11.0)  # waited until 10, 1 min service
    assert sched.delivered_at["a"] == pytest.approx(15.0)
    assert not evaluate(r, list(reversed(stops_for(o))), {"a": o}, travel).feasible


def test_onboard_order_needs_no_pickup() -> None:
    o = order("a", (1, 0), (2, 0))
    r = RouteState("c", (1, 0), 5.0, [Stop("a", DROPOFF, (2, 0), 1.0)], capacity=2)
    sched = evaluate(r, r.stops, {"a": o}, travel, {"a": 4.0})
    assert sched.feasible and sched.delivered_at["a"] == pytest.approx(9.0)


def _brute_force(
    r: RouteState, new: OrderSpec, orders: dict[str, OrderSpec], limits: Limits
) -> float:
    """Best objective increase over every ordering that keeps the existing
    stops in order (insertion semantics) and respects precedence and limits."""
    allo = {**orders, new.id: new}
    base = evaluate(r, r.stops, allo, travel)
    best = math.inf
    p, d = stops_for(new)
    n = len(r.stops)
    for i, j in itertools.combinations_with_replacement(range(n + 1), 2):
        cand = [*r.stops[:i], p, *r.stops[i:j], d, *r.stops[j:]]
        s = evaluate(r, cand, allo, travel)
        if not s.feasible:
            continue
        if any(
            t - base.delivered_at[o] > limits.max_added_delay_min + 1e-9
            for o, t in s.delivered_at.items()
            if o != new.id
        ):
            continue
        if any(
            t > base.delivered_at[o] + 1e-9
            and allo[o].deadline is not None
            and t > allo[o].deadline + 1e-9  # type: ignore[operator]
            for o, t in s.delivered_at.items()
            if o != new.id
        ):
            continue  # made an existing order late, or later
        if any(
            s.delivered_at[o] - s.picked_at[o] > limits.max_ride_min + 1e-9 for o in s.picked_at
        ):
            continue
        cost = objective(s, allo, limits, r.anchor_time) - objective(
            base, allo, limits, r.anchor_time
        )
        best = min(best, cost + r.anchor_time - new.created_at)
    return best


@pytest.mark.parametrize("seed", range(25))
def test_best_insertion_matches_brute_force(seed: int) -> None:
    rng = random.Random(seed)

    def pt() -> tuple[float, float]:
        return (rng.uniform(0, 5), rng.uniform(0, 5))

    existing = [
        order(f"o{i}", pt(), pt(), ready_at=rng.uniform(0, 15), deadline=rng.uniform(20, 60))
        for i in range(2)
    ]
    r = RouteState("c", pt(), 2.0, [s for o in existing for s in stops_for(o)], capacity=3)
    new = order("n", pt(), pt(), created_at=1.0, ready_at=rng.uniform(0, 15), deadline=40.0)
    limits = Limits(max_added_delay_min=rng.choice([5.0, 15.0, 60.0]), max_ride_min=40.0)
    ins = best_insertion(
        r,
        new,
        {o.id: o for o in existing},
        travel,
        limits,
        pickup_service=1.0,
        dropoff_service=1.0,
    )
    expected = _brute_force(r, new, {o.id: o for o in existing}, limits)
    if math.isinf(expected):
        assert ins is None
    else:
        assert ins is not None and ins.cost == pytest.approx(expected)


def test_capacity_and_added_delay_limits() -> None:
    a = order("a", (0, 1), (0, 2))
    r = RouteState("c", (0, 0), 0.0, stops_for(a), capacity=1)
    far = order("b", (5, 5), (9, 9))
    args = {"pickup_service": 1.0, "dropoff_service": 1.0}
    assert best_insertion(r, far, {"a": a}, travel, Limits(), **args) is None  # full
    r.capacity = 2
    # Any placement of the far order before a's dropoff delays a by > 1 min, so
    # it must go after (or nowhere).
    ins = best_insertion(r, far, {"a": a}, travel, Limits(max_added_delay_min=1.0), **args)
    assert ins is not None
    assert [s.order_id for s in ins.stops] == ["a", "a", "b", "b"]


def test_batching_same_restaurant_beats_second_courier_when_it_should() -> None:
    # Two orders from one restaurant to nearby doors; the second courier is far
    # away. Batching both on the first courier is cheaper overall.
    rest = (1.0, 0.0)
    a = order("a", rest, (3.0, 0.0), ready_at=5.0)
    b = order("b", rest, (3.2, 0.2), ready_at=5.0, created_at=0.5)
    routes = {
        "near": RouteState("near", (0.0, 0.0), 0.0, capacity=2),
        "far": RouteState("far", (8.0, 8.0), 0.0, capacity=2),
    }
    res = plan_routes(
        routes,
        [a, b],
        {},
        lambda o: ["near", "far"],
        travel,
        PlannerConfig(method="regret", pickup_service_min=1.0, dropoff_service_min=1.0),
        now=0.0,
    )
    assert {i.courier_id for i in res.insertions} == {"near"}
    assert sorted(s.order_id for s in routes["near"].stops) == ["a", "a", "b", "b"]


@pytest.mark.parametrize("method", METHODS)
def test_planner_respects_capacity_and_assigns_each_order_once(method: str) -> None:
    rng = random.Random(7)
    routes = {
        f"c{i}": RouteState(f"c{i}", (rng.uniform(0, 4), rng.uniform(0, 4)), 0.0, capacity=2)
        for i in range(4)
    }
    waiting = [
        order(
            f"o{i}", (rng.uniform(0, 4), rng.uniform(0, 4)), (rng.uniform(0, 4), rng.uniform(0, 4))
        )
        for i in range(12)
    ]
    res = plan_routes(
        routes,
        waiting,
        {},
        lambda o: list(routes),
        travel,
        PlannerConfig(method=method, limits=Limits(max_added_delay_min=1e9, max_ride_min=1e9)),
        now=0.0,
    )
    placed = [s.order_id for r in routes.values() for s in r.stops if s.kind == PICKUP]
    assert len(placed) == len(set(placed)) == 8  # 4 couriers x capacity 2
    assert {i.order_id for i in res.insertions} == set(placed)
    assert len(res.unassignable) == 4
    for r in routes.values():
        assert evaluate(r, r.stops, {o.id: o for o in waiting}, travel).feasible


def test_age_priority_serves_older_order_when_couriers_are_scarce() -> None:
    # One courier, two orders: the younger one is slightly closer. With age
    # priority the old one wins; without, the near one does.
    old = order("old", (2.0, 0.0), (2.0, 1.0), created_at=-30.0)
    near = order("near", (1.0, 0.0), (1.0, 1.0), created_at=0.0)

    def run(method: str, age_weight: float) -> str:
        routes = {"c": RouteState("c", (0.0, 0.0), 0.0, capacity=1)}
        res = plan_routes(
            routes,
            [old, near],
            {},
            lambda o: ["c"],
            travel,
            PlannerConfig(method=method, age_weight=age_weight),
            now=0.0,
        )
        return res.insertions[0].order_id

    # Matching: the age credit decides. (Regression: the age already counted
    # in the insertion cost used to make the *older* order lose.)
    assert run("matching", 0.5) == "old"
    assert run("matching", 0.0) == "near"
    # Greedy and regret serve the older order first on ties / by construction.
    assert run("greedy", 0.0) == "old"
    assert run("regret", 0.5) == "old"
    # Cost: cheapest commitment wins unless age outweighs it (production's alpha).
    assert run("cost", 0.5) == "old"
    assert run("cost", 0.0) == "near"


def test_postponement_holds_order_until_courier_is_needed() -> None:
    o = order("a", (1.0, 0.0), (2.0, 0.0), ready_at=30.0)
    routes = {"c": RouteState("c", (0.0, 0.0), 0.0, capacity=2)}
    cfg = PlannerConfig(method="greedy", postpone_slack_min=5.0)
    res = plan_routes(routes, [o], {}, lambda x: ["c"], travel, cfg, now=0.0)
    assert res.postponed == ["a"] and not routes["c"].stops
    routes["c"].anchor_time = 24.0  # the planner always sees a current anchor
    res = plan_routes(routes, [o], {}, lambda x: ["c"], travel, cfg, now=24.0)
    assert res.insertions and routes["c"].stops


def test_repeated_insertions_cannot_push_an_order_past_its_deadline() -> None:
    # Regression: each insertion was limited to max_added_delay, but repeated
    # insertions accumulated without bound and an order could be stranded on a
    # route indefinitely.
    a = order("a", (1.0, 0.0), (6.0, 0.0), deadline=40.0)
    r = RouteState("c", (0.0, 0.0), 0.0, stops_for(a), capacity=50)
    known = {"a": a}
    limits = Limits(max_added_delay_min=8.0, max_ride_min=1e9)
    rng = random.Random(3)
    for i in range(30):
        new = order(
            f"n{i}",
            (rng.uniform(0, 2), rng.uniform(-1, 1)),
            (rng.uniform(0, 2), rng.uniform(-1, 1)),
        )
        ins = best_insertion(r, new, known, travel, limits, pickup_service=1.0, dropoff_service=1.0)
        if ins is None:
            continue
        r.stops = list(ins.stops)
        known[new.id] = new
    sched = evaluate(r, r.stops, known, travel)
    assert sched.delivered_at["a"] <= 40.0 + 1e-9
    # ...and it still accepted orders that fit (not a vacuous pass).
    assert len(known) > 3


def test_already_late_order_is_not_delayed_further() -> None:
    a = order("a", (1.0, 0.0), (6.0, 0.0), deadline=5.0)  # can't make it anyway
    r = RouteState("c", (0.0, 0.0), 0.0, stops_for(a), capacity=3)
    new = order("n", (1.0, 0.5), (2.0, 2.0))
    ins = best_insertion(
        r, new, {"a": a}, travel, Limits(), pickup_service=1.0, dropoff_service=1.0
    )
    assert ins is not None
    before = evaluate(r, r.stops, {"a": a}, travel).delivered_at["a"]
    after = evaluate(r, list(ins.stops), {"a": a, "n": new}, travel).delivered_at["a"]
    assert after <= before + 1e-9  # the new order goes after a's dropoff


def test_no_pickup_planned_after_the_couriers_shift_ends() -> None:
    o = order("a", (5.0, 0.0), (6.0, 0.0))
    args = {"pickup_service": 1.0, "dropoff_service": 1.0}
    leaving = RouteState("c", (0.0, 0.0), 0.0, capacity=2, available_until=10.0)
    assert best_insertion(leaving, o, {}, travel, Limits(), **args) is None  # arrives at 15
    staying = RouteState("c", (0.0, 0.0), 0.0, capacity=2, available_until=20.0)
    ins = best_insertion(staying, o, {}, travel, Limits(), **args)
    # The pickup (t=15) is before the shift end; the dropoff may be after it.
    assert ins is not None and ins.delivered_at > 20.0 - 4.0
