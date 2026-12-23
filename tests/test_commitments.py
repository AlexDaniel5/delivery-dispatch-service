"""app.planner.plan_commitments: plan, then commit late (pure)."""

from __future__ import annotations

import math

from app.planner import (
    CommitConfig,
    CourierPlanState,
    PlannerConfig,
    plan_commitments,
    plan_routes,
)
from app.routing import Limits, OrderSpec, RouteState


def travel(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.dist(a, b)  # 1 km per minute on a plane


def order(oid: str, at: tuple[float, float], **kw: float) -> OrderSpec:
    created = kw.pop("created_at", 0.0)
    return OrderSpec(
        oid,
        at,
        (at[0] + 1.0, at[1]),
        created_at=created,
        ready_at=kw.pop("ready_at", created),
        **kw,
    )


def everyone(couriers: list[CourierPlanState]):  # type: ignore[no-untyped-def]
    return lambda _o: [c.id for c in couriers]


def run(couriers, waiting, cfg=None, now=0.0, fixed=None, incumbent=None):  # type: ignore[no-untyped-def]
    return plan_commitments(
        couriers,
        waiting,
        fixed or {},
        everyone(couriers),
        travel,
        cfg or CommitConfig(),
        now=now,
        incumbent=incumbent,
    )


IDLE_FAR = CourierPlanState("idle", (15.0, 0.0), 0.0, True)
BUSY_NEAR = CourierPlanState("busy", (1.0, 0.0), 4.0, False)  # free at t=4, 1 km away


def test_ready_order_with_only_an_idle_courier_is_committed() -> None:
    decisions, unplanned = run([IDLE_FAR], [order("o", (0.0, 0.0))])
    assert [(d.order_id, d.courier_id, d.commit) for d in decisions] == [("o", "idle", True)]
    assert unplanned == []


def test_a_courier_about_to_be_free_nearby_beats_a_far_idle_one_tentatively() -> None:
    decisions, _ = run([IDLE_FAR, BUSY_NEAR], [order("o", (0.0, 0.0))])
    (d,) = decisions
    assert (d.courier_id, d.commit) == ("busy", False)
    assert d.arrival_at == 5.0  # free at 4, then 1 km


def test_busy_couriers_beyond_the_lookahead_are_not_waited_for() -> None:
    cfg = CommitConfig(lookahead_min=3.0)
    (d,), _ = run([IDLE_FAR, BUSY_NEAR], [order("o", (0.0, 0.0))], cfg)
    assert (d.courier_id, d.commit) == ("idle", True)


def test_an_order_waiting_long_after_readiness_wins_a_contested_courier() -> None:
    # An order whose promise has already passed costs more lateness wherever
    # it goes, so the cost method alone keeps serving newer orders first:
    # the starvation the guard exists to break.
    def stale(created: float, ready: float | None = None) -> OrderSpec:
        return order(
            "old", (0.0, 0.0), created_at=created,
            ready_at=created if ready is None else ready, deadline=created + 10.0,
        )  # fmt: skip

    new = order("new", (0.0, 0.0))
    guarded = CommitConfig(max_hold_min=20.0, starvation_credit_per_min=3.0)
    absolute = CommitConfig(max_hold_min=20.0, starvation_credit_per_min=None)

    def first(o: OrderSpec, cfg: CommitConfig) -> str:
        decisions, _ = run([BUSY_NEAR], [o, new], cfg)
        return str(decisions[0].order_id)

    assert first(stale(-60.0), guarded) == "old"
    assert first(stale(-60.0), CommitConfig(max_hold_min=1e9)) == "new"
    assert first(stale(-21.0), guarded) == "new"  # graded: little credit yet
    assert first(stale(-21.0), absolute) == "old"
    # Counted from readiness: created 60 min ago, ready only 10 min ago.
    assert first(stale(-60.0, ready=-10.0), guarded) == "new"


def test_commit_slack_holds_an_idle_courier_until_the_pickup_is_due() -> None:
    near = CourierPlanState("near", (2.0, 0.0), 0.0, True)
    cfg = CommitConfig(commit_slack_min=3.0)
    o = order("o", (0.0, 0.0), ready_at=30.0)
    (early,), _ = run([near], [o], cfg, now=0.0)
    assert (early.courier_id, early.commit) == ("near", False)
    (due,), _ = run([near], [o], cfg, now=25.0)  # arrives at 27 >= 30 - 3
    assert due.commit
    (immediate,), _ = run([near], [o], CommitConfig(), now=0.0)  # slack None
    assert immediate.commit


def test_switch_penalty_keeps_a_tentative_plan_unless_the_gain_is_larger() -> None:
    a = CourierPlanState("a", (0.0, 0.0), 5.0, False)
    b = CourierPlanState("b", (0.0, 0.0), 4.0, False)  # one minute better
    o = order("o", (0.0, 0.0))
    (kept,), _ = run([a, b], [o], incumbent={"o": "a"})
    assert kept.courier_id == "a"
    c = CourierPlanState("c", (0.0, 0.0), 1.0, False)  # four minutes better
    (moved,), _ = run([a, c], [o], incumbent={"o": "a"})
    assert moved.courier_id == "c"


def test_fixed_tentative_orders_occupy_their_courier() -> None:
    held = order("held", (0.0, 0.0))
    near = CourierPlanState("near", (0.0, 0.0), 0.0, True)
    (d,), _ = run([near, IDLE_FAR], [order("new", (0.0, 0.0))], fixed={"near": [held]})
    assert d.courier_id == "idle"


def test_no_pickup_after_the_shift_ends() -> None:
    leaving = CourierPlanState("leaving", (1.0, 0.0), 0.0, True, available_until=0.5)
    decisions, unplanned = run([leaving], [order("o", (0.0, 0.0))])
    assert decisions == [] and unplanned == ["o"]


def test_priority_orders_are_served_first_when_couriers_are_scarce() -> None:
    courier = {"c": RouteState("c", (0.0, 0.0), 0.0)}
    normal = order("normal", (1.0, 0.0), deadline=5.0)
    high = order("high", (1.0, 0.0), deadline=5.0, weight=3.0)
    for method in ("cost", "regret"):
        routes = {
            k: RouteState(v.courier_id, v.anchor_loc, v.anchor_time) for k, v in courier.items()
        }
        result = plan_routes(
            routes,
            [normal, high],
            {},
            lambda _o: ["c"],
            travel,
            PlannerConfig(method=method, limits=Limits()),
            now=0.0,
        )
        assert [i.order_id for i in result.insertions] == ["high"], method
