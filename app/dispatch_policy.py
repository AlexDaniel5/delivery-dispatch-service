"""Pure dispatch policies: which free courier serves which waiting order.

This module has no database, clock or framework dependencies. The application
(``app.dispatch``) and the simulator (``tools/audit/sim``) both call
:func:`plan`, so simulated results describe the code that actually runs.

Policies
--------
``greedy_fifo``
    The original behaviour minus head-of-line blocking: orders are taken
    oldest-first and each gets the nearest free courier in range. Kept as a
    reference point.

``cost`` (default)
    Greedy matching on ``travel_minutes - age_weight * age_minutes``: the
    globally cheapest feasible pair is assigned first, then the next, and so on.
    When a single courier frees up this means "nearest waiting order, with a
    bonus for having waited"; when a single order arrives it means "nearest
    courier". The age term bounds how long a far-away order can be starved.

``matching``
    Minimum-total-cost assignment (Hungarian algorithm) over the same cost.
    Optimal for the batch, more expensive (cubic), and in simulation only
    marginally better than ``cost`` (see tools/audit/sim/README.md).

All policies only pair an order with a courier within ``radius_km`` of its
pickup, never assign a courier twice, and break ties deterministically by id.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Sequence
from dataclasses import dataclass

from app.geo import haversine_km

POLICIES = ("greedy_fifo", "cost", "matching")


@dataclass(frozen=True)
class WaitingOrder:
    id: str
    lat: float
    lon: float
    age_minutes: float  # how long the order has been waiting (>= 0)


@dataclass(frozen=True)
class FreeCourier:
    id: str
    lat: float
    lon: float


@dataclass(frozen=True)
class Assignment:
    order_id: str
    courier_id: str
    distance_km: float
    cost: float


def _nearest(o: WaitingOrder, couriers: Sequence[FreeCourier], k: int) -> Sequence[FreeCourier]:
    """The ~k couriers nearest to ``o`` by a cheap equirectangular estimate."""
    if len(couriers) <= k:
        return couriers
    cos_lat = math.cos(math.radians(o.lat))

    def approx(c: FreeCourier) -> tuple[float, str]:
        dlon = abs(c.lon - o.lon)
        dlon = min(dlon, 360.0 - dlon)  # wrap at the antimeridian
        dy, dx = c.lat - o.lat, dlon * cos_lat
        return (dy * dy + dx * dx, c.id)

    return heapq.nsmallest(k, couriers, key=approx)


def _feasible_pairs(
    orders: Sequence[WaitingOrder],
    couriers: Sequence[FreeCourier],
    radius_km: float,
    speed_kmh: float,
    age_weight: float,
    max_candidates: int | None,
) -> list[tuple[float, str, str, float]]:
    """(cost, order_id, courier_id, distance) pairs within radius.

    With ``max_candidates`` each order only considers its nearest couriers, which
    bounds planning work at O(orders x k) for large fleets.
    """
    pairs = []
    for o in orders:
        bonus = age_weight * max(0.0, o.age_minutes)
        pool = couriers if max_candidates is None else _nearest(o, couriers, max_candidates)
        for c in pool:
            d = haversine_km(c.lat, c.lon, o.lat, o.lon)
            if d > radius_km:
                continue
            travel = d / speed_kmh * 60.0
            pairs.append((travel - bonus, o.id, c.id, d))
    return pairs


def _plan_greedy_fifo(
    orders: Sequence[WaitingOrder],
    couriers: Sequence[FreeCourier],
    radius_km: float,
    speed_kmh: float,
) -> list[Assignment]:
    free = {c.id: c for c in couriers}
    out: list[Assignment] = []
    for o in sorted(orders, key=lambda o: (-o.age_minutes, o.id)):
        best: tuple[float, str] | None = None
        for cid in sorted(free):
            c = free[cid]
            d = haversine_km(c.lat, c.lon, o.lat, o.lon)
            if d <= radius_km and (best is None or d < best[0]):
                best = (d, cid)
        if best is None:
            continue  # skip, don't block the rest of the queue
        d, cid = best
        del free[cid]
        out.append(Assignment(o.id, cid, d, d / speed_kmh * 60.0))
        if not free:
            break
    return out


def _plan_cost_greedy(pairs: list[tuple[float, str, str, float]]) -> list[Assignment]:
    pairs.sort()
    used_o: set[str] = set()
    used_c: set[str] = set()
    out = []
    for cost, oid, cid, d in pairs:
        if oid in used_o or cid in used_c:
            continue
        used_o.add(oid)
        used_c.add(cid)
        out.append(Assignment(oid, cid, d, cost))
    return out


def hungarian(cost: list[list[float]]) -> list[int]:
    """Min-cost assignment for an n x m matrix with n <= m; returns a column per row.

    Classic O(n^2 m) potentials implementation.
    """
    n, m = len(cost), len(cost[0])
    if n > m:
        raise ValueError("hungarian() needs rows <= columns")
    inf = float("inf")
    u = [0.0] * (n + 1)
    v = [0.0] * (m + 1)
    p = [0] * (m + 1)
    way = [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            row = cost[i0 - 1]
            ui0 = u[i0]
            for j in range(1, m + 1):
                if not used[j]:
                    cur = row[j - 1] - ui0 - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    res = [-1] * n
    for j in range(1, m + 1):
        if p[j]:
            res[p[j] - 1] = j - 1
    return res


def _plan_matching(
    orders: Sequence[WaitingOrder],
    couriers: Sequence[FreeCourier],
    pairs: list[tuple[float, str, str, float]],
) -> list[Assignment]:
    if not pairs:
        return []
    # Only rows/columns that have at least one feasible pair take part.
    oids = sorted({p[1] for p in pairs})
    cids = sorted({p[2] for p in pairs})
    feasible = {(p[1], p[2]): (p[0], p[3]) for p in pairs}
    # Infeasible cells cost more than any feasible combination can save, so the
    # solver never trades a feasible assignment for an infeasible one.
    span = max(abs(p[0]) for p in pairs) + 1.0
    big = span * (len(oids) + len(cids) + 1) * 4
    rows, cols, transpose = (oids, cids, False) if len(oids) <= len(cids) else (cids, oids, True)
    matrix = []
    for r in rows:
        line = []
        for c in cols:
            key = (c, r) if transpose else (r, c)
            line.append(feasible[key][0] if key in feasible else big)
        matrix.append(line)
    out = []
    for i, j in enumerate(hungarian(matrix)):
        key = (cols[j], rows[i]) if transpose else (rows[i], cols[j])
        if key in feasible:
            cost, d = feasible[key]
            out.append(Assignment(key[0], key[1], d, cost))
    out.sort(key=lambda a: (a.cost, a.order_id))
    return out


def plan(
    orders: Sequence[WaitingOrder],
    couriers: Sequence[FreeCourier],
    *,
    radius_km: float,
    speed_kmh: float,
    age_weight: float = 0.25,
    policy: str = "cost",
    max_candidates: int | None = 25,
) -> list[Assignment]:
    """Return assignments for waiting ``orders`` and ``free`` couriers.

    The result never repeats an order or a courier and only contains pairs whose
    courier->pickup distance is within ``radius_km``.
    """
    if speed_kmh <= 0:
        raise ValueError("speed_kmh must be positive")
    if not orders or not couriers:
        return []
    if policy == "greedy_fifo":
        return _plan_greedy_fifo(orders, couriers, radius_km, speed_kmh)
    if policy not in ("cost", "matching"):
        raise ValueError(f"unknown dispatch policy {policy!r}; expected one of {POLICIES}")
    # With a candidate cap, orders crowded around the same couriers can all
    # lose their k nearest to each other while other couriers in range stay
    # free. Re-plan the leftovers against the unused couriers until nothing
    # changes, so the result is maximal: no order is left waiting while a
    # free courier is within range of it.
    result: list[Assignment] = []
    todo_orders, todo_couriers = list(orders), list(couriers)
    while todo_orders and todo_couriers:
        pairs = _feasible_pairs(
            todo_orders, todo_couriers, radius_km, speed_kmh, age_weight, max_candidates
        )
        batch = (
            _plan_cost_greedy(pairs)
            if policy == "cost"
            else _plan_matching(todo_orders, todo_couriers, pairs)
        )
        if not batch:
            break
        result.extend(batch)
        used_o = {a.order_id for a in batch}
        used_c = {a.courier_id for a in batch}
        todo_orders = [o for o in todo_orders if o.id not in used_o]
        todo_couriers = [c for c in todo_couriers if c.id not in used_c]
        if max_candidates is None:
            break  # uncapped: the first round is already maximal
    return result
