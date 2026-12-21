"""Pure dispatch policies, checked against brute force on random instances."""

from __future__ import annotations

import itertools
import random

import pytest

from app.dispatch_policy import (
    Assignment,
    FreeCourier,
    WaitingOrder,
    haversine_km,
    hungarian,
    plan,
)

RADIUS, SPEED, ALPHA = 3.0, 30.0, 0.25


def _instance(rng: random.Random, n_orders: int, n_couriers: int) -> tuple[list, list]:
    # ~10 km square around (0, 0): some pairs are out of the 3 km radius.
    orders = [
        WaitingOrder(f"o{i}", rng.uniform(0, 0.09), rng.uniform(0, 0.09), rng.uniform(0, 20))
        for i in range(n_orders)
    ]
    couriers = [
        FreeCourier(f"c{j}", rng.uniform(0, 0.09), rng.uniform(0, 0.09)) for j in range(n_couriers)
    ]
    return orders, couriers


def _cost(o: WaitingOrder, c: FreeCourier) -> float | None:
    d = haversine_km(c.lat, c.lon, o.lat, o.lon)
    if d > RADIUS:
        return None
    return d / SPEED * 60 - ALPHA * o.age_minutes


def _best_by_brute_force(orders: list, couriers: list) -> tuple[int, float]:
    """(max number of feasible assignments, min total cost among those)."""
    best = (0, 0.0)
    slots = couriers + [None] * len(orders)  # None = order left unassigned
    for perm in itertools.permutations(range(len(slots)), len(orders)):
        n, total, ok = 0, 0.0, True
        for o, j in zip(orders, perm, strict=True):
            c = slots[j]
            if c is None:
                continue
            cost = _cost(o, c)
            if cost is None:
                ok = False
                break
            n, total = n + 1, total + cost
        if ok and (n > best[0] or (n == best[0] and total < best[1] - 1e-9)):
            best = (n, total)
    return best


def _check_valid(result: list[Assignment], orders: list, couriers: list) -> None:
    assert len({a.order_id for a in result}) == len(result)
    assert len({a.courier_id for a in result}) == len(result)
    by_o = {o.id: o for o in orders}
    by_c = {c.id: c for c in couriers}
    for a in result:
        o, c = by_o[a.order_id], by_c[a.courier_id]
        assert a.distance_km == pytest.approx(haversine_km(c.lat, c.lon, o.lat, o.lon))
        assert a.distance_km <= RADIUS


def test_hungarian_matches_brute_force() -> None:
    rng = random.Random(1)
    for _ in range(300):
        n = rng.randint(1, 5)
        m = rng.randint(n, 7)
        c = [[rng.uniform(-5, 10) for _ in range(m)] for _ in range(n)]
        cols = hungarian(c)
        got = sum(c[i][cols[i]] for i in range(n))
        best = min(sum(c[i][p[i]] for i in range(n)) for p in itertools.permutations(range(m), n))
        assert got == pytest.approx(best) and len(set(cols)) == n


def test_matching_is_maximum_then_cheapest() -> None:
    rng = random.Random(7)
    for _ in range(150):
        orders, couriers = _instance(rng, rng.randint(1, 4), rng.randint(1, 4))
        result = plan(
            orders,
            couriers,
            radius_km=RADIUS,
            speed_kmh=SPEED,
            age_weight=ALPHA,
            policy="matching",
            max_candidates=None,
        )
        _check_valid(result, orders, couriers)
        n, total = _best_by_brute_force(orders, couriers)
        assert len(result) == n
        assert sum(a.cost for a in result) == pytest.approx(total, abs=1e-6)


@pytest.mark.parametrize("cap", [None, 25, 2])
@pytest.mark.parametrize("policy", ["greedy_fifo", "cost", "matching"])
def test_every_policy_is_valid_and_maximal(policy: str, cap: int | None) -> None:
    # Maximal: no order left waiting while a free courier is within range of it.
    # (This is the property whose violation stranded orders in audit D17.)
    rng = random.Random(3)
    for _ in range(200):
        orders, couriers = _instance(rng, rng.randint(0, 8), rng.randint(0, 8))
        result = plan(
            orders, couriers, radius_km=RADIUS, speed_kmh=SPEED, policy=policy, max_candidates=cap
        )
        _check_valid(result, orders, couriers)
        used_o = {a.order_id for a in result}
        used_c = {a.courier_id for a in result}
        for o in orders:
            if o.id in used_o:
                continue
            for c in couriers:
                assert c.id in used_c or _cost(o, c) is None, (policy, o, c)


def test_candidate_cap_keeps_nearest() -> None:
    o = WaitingOrder("o", 0.0, 0.0, 0.0)
    couriers = [FreeCourier(f"c{i:03}", 0.0, 0.0001 * (100 - i)) for i in range(100)]
    result = plan([o], couriers, radius_km=RADIUS, speed_kmh=SPEED, max_candidates=5)
    assert result[0].courier_id == "c099"  # the nearest, despite being last


def test_candidate_cap_handles_antimeridian() -> None:
    o = WaitingOrder("o", 0.0, 179.999, 0.0)
    near = FreeCourier("near", 0.0, -179.999)  # ~0.2 km across the date line
    far = [FreeCourier(f"f{i}", 0.0, 179.99 - 0.001 * i) for i in range(30)]
    result = plan([o], [*far, near], radius_km=RADIUS, speed_kmh=SPEED, max_candidates=5)
    assert result[0].courier_id == "near"


def test_greedy_fifo_serves_oldest_first() -> None:
    old = WaitingOrder("old", 0.0, 0.02, 30.0)
    new = WaitingOrder("new", 0.0, 0.0, 0.0)
    c = FreeCourier("c", 0.0, 0.0)
    result = plan([new, old], [c], radius_km=RADIUS, speed_kmh=SPEED, policy="greedy_fifo")
    assert [a.order_id for a in result] == ["old"]


def test_unknown_policy_and_bad_speed_rejected() -> None:
    o, c = WaitingOrder("o", 0, 0, 0), FreeCourier("c", 0, 0)
    with pytest.raises(ValueError):
        plan([o], [c], radius_km=1, speed_kmh=SPEED, policy="nope")
    with pytest.raises(ValueError):
        plan([o], [c], radius_km=1, speed_kmh=0)
