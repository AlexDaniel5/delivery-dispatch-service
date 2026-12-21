"""Dispatch simulator v2: compares strategies on identical workloads.

Builds on the frozen v1 simulator (``baseline_v1/sim_v1.py``):

* **Same workloads.** Orders, merchants and initial courier positions are taken
  from a v1 ``Sim`` built with the same scenario, rate and seed, so every
  strategy (and v1's own numbers) sees exactly the same demand.
* **Same mechanics.** Travel, prep, dwell and road-factor model are v1's.
* **The app's own decisions.** Strategies prefixed ``app:`` call
  ``app.dispatch_policy.plan`` -- the code the service runs -- and are triggered
  the way the service triggers dispatch: a full pass over all waiting orders on
  every new order and every delivery. ``tools/audit/sim/crosscheck.py`` checks
  this decision-for-decision against the real ``DispatchService``.
* Other strategies (``legacy``, ``nearest_order``, ``batch``, ``jit``) are
  reference points or candidates the app doesn't implement.

Metrics (orders created in the measurement window [warmup, horizon]):

    deliv_per_courier_h  deliveries completed in the window per courier-hour
    ttd_mean / _p50 / _p95   created -> delivered, minutes. Percentiles count
                         orders not delivered by the end as infinitely late, so
                         a policy can't look good by abandoning orders.
    tta_p95 / tta_max    created -> assigned (max = worst starvation)
    util_busy            share of courier time with an assignment
    util_loaded          ... of which carrying an order (pickup dwell, loaded
                         travel, drop-off dwell) -- the productive part
    util_deadhead        ... travelling empty to a pickup
    km_per_delivery      total km driven / deliveries (deadhead + loaded)
    unassigned_pct       window orders never assigned by the end of the drain
    late45_pct           window orders not delivered within 45 min
    gini_deliveries      inequality of deliveries per courier (0 = equal)
    plan_ms_p99          planner CPU per dispatch pass (app strategies)

Run from the repository root:

    python -m tools.audit.sim                 # all scenarios, 5 seeds
    python -m tools.audit.sim --quick         # 3 seeds, fewer load points
    python -m tools.audit.sim --scenarios A E --seeds 8 --out results.md
"""

from __future__ import annotations

import argparse
import heapq
import json
import math
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.dispatch_policy import FreeCourier, WaitingOrder, plan
from tools.audit.sim.baseline_v1 import sim_v1
from tools.audit.sim.baseline_v1.sim_v1 import Scenario, dist, nominal_rate

INF = float("inf")


@dataclass
class Strategy:
    kind: str  # legacy | app | nearest_order | batch
    policy: str = "cost"  # for app/batch: greedy_fifo | cost | matching
    alpha: float = 0.25
    T: float = 0.0  # batch window (minutes)
    jit: bool = False  # batch only: hold orders until food is nearly ready
    max_candidates: int | None = 25


@dataclass
class SimOrder:
    id: int
    created: float
    p: tuple[float, float]
    d: tuple[float, float]
    ready: float
    assigned: float | None = None
    courier: int | None = None
    delivered: float | None = None


@dataclass
class SimCourier:
    id: int
    pos: tuple[float, float]
    busy: bool = False
    km: float = 0.0
    deadhead_t: float = 0.0
    loaded_t: float = 0.0
    wait_t: float = 0.0
    window_deliveries: int = 0


@dataclass
class Sim:
    sc: Scenario
    rate: float
    seed: int
    strategy: Strategy
    orders: list[SimOrder] = field(default_factory=list)
    couriers: list[SimCourier] = field(default_factory=list)
    waiting: dict[int, SimOrder] = field(default_factory=dict)  # insertion = creation order
    decisions: list[tuple[float, int, int]] = field(default_factory=list)
    plan_ms: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Identical workload to v1 (same RNG sequence): reuse its generator.
        base = sim_v1.Sim(self.sc, self.rate, self.seed, "current")
        self.orders = [SimOrder(o.id, o.created, o.p, o.d, o.ready) for o in base.orders]
        self.couriers = [SimCourier(c.id, c.pos) for c in base.couriers]
        self._ev: list[tuple[float, int, str, Any]] = []
        self._seq = 0
        for o in self.orders:
            self._push(o.created, "arrive", o)
        if self.strategy.kind == "batch":
            self._push(self.strategy.T, "tick", None)

    def _push(self, t: float, kind: str, obj: Any) -> None:
        self._seq += 1
        heapq.heappush(self._ev, (t, self._seq, kind, obj))

    # -- mechanics (as v1) ---------------------------------------------------------
    def _assign(self, now: float, o: SimOrder, c: SimCourier) -> None:
        sc = self.sc
        c.busy = True
        o.assigned, o.courier = now, c.id
        del self.waiting[o.id]
        self.decisions.append((now, o.id, c.id))
        d1 = dist(c.pos, o.p) * sc.road
        d2 = dist(o.p, o.d) * sc.road
        t1 = now + d1 / sc.speed * 60
        picked = max(t1, o.ready) + sc.dwell_pick
        o.delivered = picked + d2 / sc.speed * 60 + sc.dwell_drop
        c.km += d1 + d2
        c.deadhead_t += t1 - now
        c.wait_t += max(0.0, o.ready - t1)
        c.loaded_t += o.delivered - max(t1, o.ready)
        self._push(o.delivered, "free", (c, o))

    def _free(self) -> list[SimCourier]:
        return [c for c in self.couriers if not c.busy]

    # -- strategies ----------------------------------------------------------------------
    def _app_pass(
        self, now: float, orders: list[SimOrder] | None = None, policy: str | None = None
    ) -> None:
        s = self.strategy
        pending = orders if orders is not None else list(self.waiting.values())
        free = self._free()
        if not pending or not free:
            return
        by_o = {o.id: o for o in pending}
        by_c = {c.id: c for c in free}
        t0 = time.perf_counter()
        decided = plan(
            [WaitingOrder(o.id, o.p[0], o.p[1], now - o.created) for o in pending],  # type: ignore[arg-type]
            [FreeCourier(c.id, c.pos[0], c.pos[1]) for c in free],  # type: ignore[arg-type]
            radius_km=self.sc.radius,
            speed_kmh=self.sc.speed,
            age_weight=s.alpha,
            policy=policy or s.policy,
            max_candidates=s.max_candidates,
        )
        self.plan_ms.append((time.perf_counter() - t0) * 1000)
        for a in decided:
            self._assign(now, by_o[a.order_id], by_c[a.courier_id])  # type: ignore[index]

    def _legacy_try(self, now: float, o: SimOrder) -> bool:
        best: tuple[SimCourier, float] | None = None
        for c in self.couriers:
            if c.busy:
                continue
            dd = dist(c.pos, o.p)
            if dd <= self.sc.radius and (best is None or dd < best[1]):
                best = (c, dd)
        if best is None:
            return False
        self._assign(now, o, best[0])
        return True

    def _on_arrive(self, now: float, o: SimOrder) -> None:
        self.waiting[o.id] = o
        k = self.strategy.kind
        if k == "app":
            self._app_pass(now)  # create_order dispatches every waiting order
        elif k in ("legacy", "nearest_order"):
            self._legacy_try(now, o)

    def _on_free(self, now: float, c: SimCourier, o: SimOrder) -> None:
        c.busy = False
        c.pos = o.d
        if self.sc.warmup <= now <= self.sc.horizon:
            c.window_deliveries += 1
        k = self.strategy.kind
        if k == "app":
            self._app_pass(now)
        elif k == "legacy":
            # Original code: oldest queued first, stop at the first failure (HOL).
            while self.waiting:
                if not self._legacy_try(now, next(iter(self.waiting.values()))):
                    break
        elif k == "nearest_order":
            best: tuple[SimOrder, float] | None = None
            for q in self.waiting.values():
                dd = dist(c.pos, q.p)
                if dd <= self.sc.radius and (best is None or dd < best[1]):
                    best = (q, dd)
            if best:
                self._assign(now, best[0], c)

    def _on_tick(self, now: float) -> None:
        s = self.strategy
        orders = list(self.waiting.values())
        if s.jit and orders:
            free = self._free()
            if free:
                keep = []
                for o in orders:
                    tmin = min(dist(c.pos, o.p) for c in free) / self.sc.speed * 60
                    if o.ready - now <= tmin + 2.0 + s.T:
                        keep.append(o)
                orders = keep
        self._app_pass(now, orders)
        if now < self.sc.horizon + self.sc.drain:
            self._push(now + s.T, "tick", None)

    def run(self) -> dict[str, float]:
        end = self.sc.horizon + self.sc.drain
        handlers: dict[str, Callable[..., None]] = {
            "arrive": self._on_arrive,
            "free": lambda now, obj: self._on_free(now, *obj),
            "tick": lambda now, obj: self._on_tick(now),
        }
        while self._ev:
            t, _, kind, obj = heapq.heappop(self._ev)
            if t > end:
                break
            handlers[kind](t, obj)
        return self.metrics()

    # -- metrics ---------------------------------------------------------------------------
    def metrics(self) -> dict[str, float]:
        sc = self.sc
        end = sc.horizon + sc.drain
        win = [o for o in self.orders if sc.warmup <= o.created <= sc.horizon]
        ttd_all = sorted(
            (o.delivered - o.created) if o.delivered is not None and o.delivered <= end else INF
            for o in win
        )
        finite = [x for x in ttd_all if x < INF]
        tta = sorted((o.assigned - o.created) if o.assigned is not None else INF for o in win)
        window_h = (sc.horizon - sc.warmup) / 60
        total_t = len(self.couriers) * end
        deliveries = sum(1 for o in self.orders if o.delivered is not None and o.delivered <= end)
        dead = sum(c.deadhead_t for c in self.couriers)
        loaded = sum(c.loaded_t for c in self.couriers)
        wait = sum(c.wait_t for c in self.couriers)
        per = [c.window_deliveries for c in self.couriers]
        return {
            "n": len(win),
            "deliv_per_courier_h": sum(per) / (len(self.couriers) * window_h),
            "ttd_mean": mean(finite),
            "ttd_p50": pct(ttd_all, 50),
            "ttd_p95": pct(ttd_all, 95),
            "tta_p95": pct(tta, 95),
            "tta_max": tta[-1] if tta else math.nan,
            "util_busy": (dead + loaded + wait) / total_t,
            "util_loaded": loaded / total_t,
            "util_deadhead": dead / total_t,
            "km_per_delivery": sum(c.km for c in self.couriers) / max(1, deliveries),
            "unassigned_pct": 100 * sum(1 for o in win if o.assigned is None) / max(1, len(win)),
            "late45_pct": 100 * sum(1 for x in ttd_all if x > 45) / max(1, len(win)),
            "gini_deliveries": gini(per),
            "plan_ms_p99": pct(sorted(self.plan_ms), 99) if self.plan_ms else 0.0,
        }


def mean(xs: list[float]) -> float:
    return statistics.fmean(xs) if xs else math.nan


def pct(sorted_xs: list[float], q: float) -> float:
    if not sorted_xs:
        return math.nan
    return sorted_xs[min(len(sorted_xs) - 1, max(0, math.ceil(q / 100 * len(sorted_xs)) - 1))]


def gini(xs: list[int]) -> float:
    if not xs or sum(xs) == 0:
        return 0.0
    s = sorted(xs)
    n = len(s)
    cum = sum((i + 1) * x for i, x in enumerate(s))
    return (2 * cum) / (n * sum(s)) - (n + 1) / n


# -- experiment definitions ----------------------------------------------------------------

STRATEGIES: dict[str, Strategy] = {
    "legacy (original code)": Strategy("legacy"),
    "app greedy_fifo": Strategy("app", "greedy_fifo"),
    "app cost a=0": Strategy("app", "cost", alpha=0.0),
    "app cost a=0.25 (default)": Strategy("app", "cost", alpha=0.25),
    "app cost a=1.0": Strategy("app", "cost", alpha=1.0),
    "app matching a=0.25": Strategy("app", "matching", alpha=0.25),
    "nearest_order (freed->nearest)": Strategy("nearest_order"),
    "batch matching T=30s a=0.25": Strategy("batch", "matching", alpha=0.25, T=0.5),
}

COLS = [
    "deliv_per_courier_h",
    "ttd_mean",
    "ttd_p50",
    "ttd_p95",
    "tta_p95",
    "tta_max",
    "util_busy",
    "util_loaded",
    "util_deadhead",
    "km_per_delivery",
    "unassigned_pct",
    "late45_pct",
    "gini_deliveries",
    "plan_ms_p99",
]

SCENARIOS: dict[str, tuple[str, Scenario]] = {
    "A": ("10x10 km, 40 couriers, clustered merchants, no prep", Scenario()),
    "B": (
        "24x24 km metro, 60 couriers, uniform pickups (10 km radius binds)",
        Scenario(width=24, height=24, uniform_pickups=True, n_couriers=60, drop_r=4),
    ),
    "C": ("as A, food prep U(5,15) min", Scenario(prep_lo=5, prep_hi=15)),
    "F": (
        "40x40 km, 600 couriers, uniform pickups (scale)",
        Scenario(
            width=40,
            height=40,
            n_couriers=600,
            uniform_pickups=True,
            drop_r=4,
            horizon=150,
            warmup=30,
            drain=60,
        ),
    ),
}


def fmt(v: float) -> str:
    if v == INF:
        return "inf"
    if isinstance(v, float) and math.isnan(v):
        return "-"
    return f"{v:.2f}" if abs(v) < 10 else f"{v:.1f}"


def run_cell(sc: Scenario, rate: float, seeds: list[int], st: Strategy) -> dict[str, Any]:
    runs = [Sim(sc, rate, s, st).run() for s in seeds]
    out: dict[str, Any] = {}
    for k in COLS:
        vals = [r[k] for r in runs]
        if any(v == INF for v in vals):
            out[k] = (INF, 0.0)
        else:
            out[k] = (mean(vals), statistics.pstdev(vals) if len(vals) > 1 else 0.0)
    return out


def grid(
    key: str, rhos: list[float], seeds: list[int], strategies: dict[str, Strategy]
) -> tuple[list[str], list[dict[str, Any]]]:
    title, sc = SCENARIOS[key]
    lines = [
        f"\n### {key}: {title}",
        "",
        "| load rho (orders/h/courier) | strategy | " + " | ".join(COLS) + " |",
        "|---" * (len(COLS) + 2) + "|",
    ]
    records = []
    for rho in rhos:
        rate = nominal_rate(sc, rho)
        for name, st in strategies.items():
            cell = run_cell(sc, rate, seeds, st)
            cells = [fmt(cell[k][0]) for k in COLS]
            lines.append(
                f"| {rho:.2f} ({rate * 60 / sc.n_couriers:.2f}) | {name} | "
                + " | ".join(cells)
                + " |"
            )
            print(lines[-1], flush=True)
            records.append(
                {
                    "scenario": key,
                    "rho": rho,
                    "strategy": name,
                    **{k: cell[k][0] for k in COLS},
                    **{k + "_sd": cell[k][1] for k in COLS},
                }
            )
    return lines, records


def max_throughput(seeds: list[int], strategies: dict[str, Strategy]) -> list[str]:
    """Highest load (orders/h/courier) where, in every seed, nothing is left
    unassigned and p95 delivery time stays under 45 min (scenario A)."""
    sc = SCENARIOS["A"][1]
    lines = [
        "\n### E: max sustainable load, scenario A",
        "(all seeds: unassigned = 0 and p95 delivery time <= 45 min)",
        "",
        "| strategy | orders/h/courier | deliveries/courier-hour at that load |",
        "|---|---|---|",
    ]
    for name, st in strategies.items():
        best, best_d = 0.0, 0.0
        for k in range(20, 71, 2):
            rate = k / 10 * sc.n_couriers / 60
            runs = [Sim(sc, rate, s, st).run() for s in seeds]
            if all(r["unassigned_pct"] == 0 and r["ttd_p95"] <= 45 for r in runs):
                best, best_d = k / 10, mean([r["deliv_per_courier_h"] for r in runs])
            else:
                break
        lines.append(f"| {name} | {best:.1f} | {best_d:.2f} |")
        print(lines[-1], flush=True)
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Dispatch strategy simulator (v2)")
    ap.add_argument("--quick", action="store_true", help="3 seeds, fewer load points")
    ap.add_argument("--seeds", type=int, default=None)
    ap.add_argument("--scenarios", nargs="*", default=["A", "B", "C", "E", "F"])
    ap.add_argument("--out", help="write the markdown tables here")
    ap.add_argument("--json", help="write raw records here")
    args = ap.parse_args(argv)
    seeds = list(range(args.seeds or (3 if args.quick else 5)))
    rhos = [0.5, 0.95, 1.1] if args.quick else [0.5, 0.8, 0.95, 1.05, 1.2]
    out: list[str] = [
        f"Seeds: {seeds}. Generated by `python -m tools.audit.sim {' '.join(argv or sys.argv[1:])}`"
    ]
    records: list[dict[str, Any]] = []
    for key in args.scenarios:
        if key == "E":
            out += max_throughput(seeds, dict(STRATEGIES))
        elif key == "F":
            sel = {
                k: STRATEGIES[k]
                for k in [
                    "legacy (original code)",
                    "app cost a=0.25 (default)",
                    "app matching a=0.25",
                    "nearest_order (freed->nearest)",
                ]
            }
            lines, recs = grid("F", [0.8, 1.05], seeds[:2], sel)
            out += lines
            records += recs
        else:
            strategies = dict(STRATEGIES)
            if key == "C":
                strategies["batch matching T=30s JIT (needs ready_at)"] = Strategy(
                    "batch", "matching", alpha=0.25, T=0.5, jit=True
                )
            lines, recs = grid(key, rhos, seeds, strategies)
            out += lines
            records += recs
    if args.out:
        with open(args.out, "w") as fh:
            fh.write("\n".join(out) + "\n")
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(records, fh, indent=1, default=lambda v: None if v == INF else v)
    return 0


if __name__ == "__main__":
    sys.exit(main())
