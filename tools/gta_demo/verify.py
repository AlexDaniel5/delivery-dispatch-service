"""Check the demo's JavaScript solver against the service's own Python code.

    python -m tools.gta_demo.verify [--seed 1] [--small 150] [--tight 300] [--large 12]
    python -m tools.gta_demo.verify --mutants    # does the check notice a broken solver?

Needs Node. The JavaScript is not trusted for anything it reports: every plan is
re-timed with ``app.routing.evaluate`` and re-priced with ``app.routing.objective``.

1. Small instances (up to 4 orders): the "proven optimal" cost must equal an
   exhaustive search over every split of orders and every stop sequence.
2. Demo-sized instances: no plan from ``app.planner.plan_routes`` (all four
   methods) may beat it.
3. The "one order at a time" comparison must make the same choices as
   ``app.dispatch_policy._plan_cost_greedy``, the service's default policy.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from app.dispatch_policy import _plan_cost_greedy
from app.planner import METHODS, PlannerConfig, plan_routes
from app.routing import (
    DROPOFF,
    PICKUP,
    Limits,
    Location,
    OrderSpec,
    RouteState,
    Stop,
    evaluate,
    objective,
)

HERE = Path(__file__).parent
TOLERANCE = 1e-6
Instance = dict[str, Any]


def make_instance(rng: random.Random, n: int, drivers: int, tight: bool = False) -> Instance:
    """Random points in a 60 x 40 km area; asymmetric times that respect shortest paths.

    ``tight``: promises that can't all be kept, so finishing cheaply and finishing
    early pull apart. Without these the check misses a solver that keeps only the
    cheapest of two partial routes.
    """
    size = 2 * n + drivers
    pts = [(rng.uniform(0, 60), rng.uniform(0, 40)) for _ in range(size)]
    t = [[math.dist(a, b) * rng.uniform(1.0, 1.6) for b in pts] for a in pts]
    for m, a, b in itertools.product(range(size), repeat=3):
        t[a][b] = min(t[a][b], t[a][m] + t[m][b])
    for a in range(size):
        t[a][a] = 0.0
    promise = (5, 120) if tight else (25, 90)
    ready = [float(rng.choice([0, 0, rng.randint(1, 60)])) for _ in range(n)]
    return {
        "n": n,
        "drivers": drivers,
        "capacity": rng.choice([2, 3] if tight else [1, 2, 3]),
        "service": 2.0,
        "latenessWeight": rng.choice([2.0, 10.0]) if tight else 2.0,
        "driveWeight": rng.choice([0.0, 0.01, 1.0]),
        "ready": ready,
        "deadline": [r + rng.uniform(*promise) if rng.random() < 0.8 else None for r in ready],
        "start": [t[2 * n + k][: 2 * n] for k in range(drivers)],
        "travel": [row[: 2 * n] for row in t[: 2 * n]],
    }


class Model:
    """An instance expressed in the service's own types."""

    def __init__(self, inst: Instance) -> None:
        self.inst, self.n = inst, inst["n"]
        self.limits = Limits(
            max_added_delay_min=math.inf,
            max_ride_min=math.inf,
            lateness_weight=inst["latenessWeight"],
        )
        n = self.n
        self.orders = {
            str(i): OrderSpec(
                str(i), (0.0, i), (0.0, n + i), 0.0, inst["ready"][i], inst["deadline"][i]
            )
            for i in range(n)
        }

    def travel(self, a: Location, b: Location) -> float:
        """Locations are (0, stop) or (1, driver)."""
        table = self.inst["start"] if a[0] else self.inst["travel"]
        return float(table[int(a[1])][int(b[1])])

    def stop(self, s: int) -> Stop:
        kind = PICKUP if s < self.n else DROPOFF
        return Stop(str(s % self.n), kind, (0.0, s), self.inst["service"])

    def price(self, k: int, stops: list[int]) -> float:
        """Cost of a driver's stop list, or infinity if it breaks a rule."""
        load = 0
        for s in stops:
            load += 1 if s < self.n else -1
            if load > self.inst["capacity"]:
                return math.inf
        route = RouteState(str(k), (1.0, k), 0.0)
        plan = [self.stop(s) for s in stops]
        sched = evaluate(route, plan, self.orders, self.travel)
        if not sched.feasible:
            return math.inf
        locs = [route.anchor_loc, *(s.loc for s in plan)]
        drive = sum(self.travel(a, b) for a, b in itertools.pairwise(locs))
        cost = objective(sched, self.orders, self.limits, 0.0)
        return cost + float(self.inst["driveWeight"]) * drive

    def price_plan(self, routes: list[list[int]]) -> float:
        served = sorted(s for r in routes for s in r)
        if served != list(range(2 * self.n)):
            return math.inf
        return sum(self.price(k, r) for k, r in enumerate(routes))


def sequences(group: tuple[int, ...], n: int) -> Iterator[list[int]]:
    """Every stop order for a group in which each pickup precedes its drop-off."""

    def extend(done: list[int], options: frozenset[int]) -> Iterator[list[int]]:
        if not options:
            yield done
        for s in options:
            unlocked = {n + s} if s < n else set()
            yield from extend([*done, s], (options - {s}) | unlocked)

    return extend([], frozenset(group))


def brute_force(m: Model) -> float:
    """Cheapest over every split of orders over drivers and every stop order."""
    n, drivers = m.n, m.inst["drivers"]
    groups = [g for size in range(n + 1) for g in itertools.combinations(range(n), size)]
    cheapest = {
        (k, g): min(m.price(k, seq) for seq in sequences(g, n))
        for g in groups
        for k in range(drivers)
    }
    return min(
        sum(cheapest[k, tuple(i for i in range(n) if owner[i] == k)] for k in range(drivers))
        for owner in itertools.product(range(drivers), repeat=n)
    )


def exhaustive(inst: Instance) -> float:
    return brute_force(Model(inst))


def planner_costs(m: Model) -> dict[str, float]:
    """Cost of the service library's own plans for the same instance."""
    found = {}
    for method in METHODS:
        routes = {
            # RouteState.capacity counts every order on the route, not those on board
            # at once, so leave it open and let price_plan() check the load.
            str(k): RouteState(str(k), (1.0, k), 0.0, capacity=m.n)
            for k in range(m.inst["drivers"])
        }
        cfg = PlannerConfig(method=method, limits=m.limits)
        ids = list(routes)
        plan_routes(
            routes, list(m.orders.values()), {}, lambda o, ids=ids: ids, m.travel, cfg, now=0.0
        )
        found[method] = m.price_plan([[int(s.loc[1]) for s in r.stops] for r in routes.values()])
    return found


def service_rule(m: Model) -> list[list[int]]:
    """Drive the service's default policy over the instance's travel times."""
    n, inst = m.n, m.inst
    routes: list[list[int]] = [[] for _ in range(inst["drivers"])]
    free = [0.0] * inst["drivers"]
    waiting = set(range(n))
    while waiting:
        now = min(free)
        move = {
            (i, k): inst["travel"][routes[k][-1]][i] if routes[k] else inst["start"][k][i]
            for i in waiting
            for k in range(inst["drivers"])
            if free[k] <= now + 1e-9
        }
        pairs = [(mv - 0.25 * now, f"{i:03}", f"{k:03}", mv) for (i, k), mv in move.items()]
        for a in _plan_cost_greedy(pairs):
            i, k = int(a.order_id), int(a.courier_id)
            waiting.discard(i)
            routes[k] += [i, n + i]
            start = max(now + move[i, k], inst["ready"][i])
            free[k] = start + inst["travel"][i][n + i] + 2 * inst["service"]
    return routes


# Deliberate faults in solver.js: (what breaks, original text, replacement).
MUTANTS = [
    ("ready times ignored", "if (pickup) t = Math.max(t, inst.ready[i]);", ""),
    ("cheaper route replaces an earlier one", "p.t <= t + EPS && p.c <= c + EPS", "p.c <= c + EPS"),
    ("earlier route replaces a cheaper one", "p.t <= t + EPS && p.c <= c + EPS", "p.t <= t + EPS"),
    ("one order too many on board", "|| load >= capacity", "|| load > capacity"),
    ("one order too few on board", "|| load >= capacity", "|| load >= Math.max(1, capacity - 1)"),
    (
        "prunes routes it needs",
        "if (bound > slack) continue;",
        "if (bound > slack * 0.5) continue;",
    ),
    ("lateness not charged", "inst.latenessWeight * (t - due)", "0"),
    (
        "last driver never used",
        "for (let k = 0; k < drivers; k++) {\n      const { cheapest }",
        "for (let k = 0; k < Math.max(1, drivers - 1); k++) {\n      const { cheapest }",
    ),
    ("comparison ignores waiting time", "ageWeight * now, i, k, move", "0, i, -k, move"),
]


def check(
    folder: Path, small: list[Instance], truth: list[float], large: list[Instance]
) -> tuple[list[str], str]:
    done = subprocess.run(
        ["node", str(folder / "solve_cli.mjs")],
        input=json.dumps(small + large),
        capture_output=True,
        text=True,
        timeout=90,
    )
    if done.returncode:
        return [f"solver crashed: {done.stderr.strip()[-300:]}"], ""
    results = json.loads(done.stdout)
    failures: list[str] = []
    beaten = compared = 0
    for x, (inst, res) in enumerate(zip(small + large, results, strict=True)):
        m = Model(inst)
        plan = res["exact"]
        cost = m.price_plan([r or [] for r in plan["routes"]])
        if not plan["proven"]:
            failures.append(f"#{x}: not solved to optimality")
        if cost == math.inf or not abs(cost - (plan["cost"] or math.inf)) < TOLERANCE:
            failures.append(f"#{x}: reports {plan['cost']}, app.routing says {cost}")
        if x < len(small):
            if not abs(cost - truth[x]) < TOLERANCE:
                failures.append(
                    f"#{x}: claims {cost} is optimal, exhaustive search finds {truth[x]}"
                )
        else:
            for method, other in planner_costs(m).items():
                if other == math.inf:
                    continue  # exceeds the vehicle's capacity: not comparable
                compared += 1
                beaten += cost < other - TOLERANCE
                if other < cost - TOLERANCE:
                    failures.append(f"#{x}: planner '{method}' beats the optimum: {other} < {cost}")
        if res["today"]["routes"] != service_rule(m):
            failures.append(f"#{x}: 'one at a time' differs from the service's policy")
    slowest = max(r["ms"] for r in results)
    return failures, (
        f"{len(small)} small instances vs exhaustive search, {len(large)} large vs app.planner "
        f"({beaten}/{compared} plans improved on, rest equal); slowest solve {slowest:.0f} ms"
    )


def try_mutant(
    mutant: tuple[str, str, str], small: list[Instance], truth: list[float], large: list[Instance]
) -> tuple[str, int]:
    name, old, new = mutant
    source = (HERE / "solver.js").read_text()
    if old not in source:
        raise SystemExit(f"mutant '{name}' no longer matches solver.js")
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "solver.js").write_text(source.replace(old, new))
        shutil.copy(HERE / "solve_cli.mjs", tmp)
        return name, len(check(Path(tmp), small, truth, large)[0])


def check_page_plan(solved: dict[str, Any]) -> int:
    """Re-price the plan the page displayed and try to beat it with app.planner."""
    m = Model(solved["inst"])
    best, today = (m.price_plan(solved[k]["routes"]) for k in ("best", "today"))
    others = planner_costs(m)
    ok = (
        solved["best"]["proven"]
        and abs(best - solved["best"]["cost"]) < TOLERANCE
        and all(best <= c + TOLERANCE for c in others.values())
        and solved["today"]["routes"] == service_rule(m)
    )
    print(
        f"page plan {best:.2f}, one at a time {today:.2f}, app.planner",
        {k: round(c, 2) for k, c in others.items()},
        "ok" if ok else "FAIL",
    )
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--small", type=int, default=150)
    ap.add_argument("--tight", type=int, default=300)
    ap.add_argument("--large", type=int, default=12)
    ap.add_argument("--mutants", action="store_true")
    ap.add_argument("--plan", type=Path, help="page_plan.json from browser_check.mjs")
    args = ap.parse_args()
    if args.plan:
        return check_page_plan(json.loads(args.plan.read_text()))
    rng = random.Random(args.seed)
    small = [make_instance(rng, rng.randint(1, 4), rng.randint(1, 3)) for _ in range(args.small)]
    small += [make_instance(rng, 4, 1, tight=True) for _ in range(args.tight)]
    large = [make_instance(rng, rng.randint(9, 12), rng.randint(4, 6)) for _ in range(args.large)]
    with ProcessPoolExecutor(max_workers=max(1, min(6, (os.cpu_count() or 2) // 2))) as pool:
        truth = list(pool.map(exhaustive, small, chunksize=8))
        if args.mutants:
            n = len(MUTANTS)
            outcomes = list(pool.map(try_mutant, MUTANTS, [small] * n, [truth] * n, [large] * n))
            for name, caught in outcomes:
                print(f"{'caught  ' if caught else 'SURVIVED'} {name} ({caught} failures)")
            return 0 if all(caught for _, caught in outcomes) else 1
    failures, summary = check(HERE, small, truth, large)
    for f in failures[:20]:
        print("FAIL", f)
    print(f"{summary}; {len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
