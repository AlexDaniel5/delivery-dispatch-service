"""Fairness-weight sweep for the two-stage planner (results_v3.md, section 3).

Run: python -m tools.audit.sim3.fairness_sweep
"""

import statistics as st
from concurrent.futures import ProcessPoolExecutor
from itertools import product


def one(args):
    scn, fw, cap, seed = args
    from app.planner import PlannerConfig
    from app.routing import Limits
    from tools.audit.sim3 import metrics
    from tools.audit.sim3.engine import World
    from tools.audit.sim3.scenarios import SCENARIOS
    from tools.audit.sim3.strategies import build
    from tools.audit.sim3.workload import generate

    name = {1: "single_cost_2stage", 2: "batch2_cost_2stage"}[cap]
    s = build(name, cfg=PlannerConfig(method="cost", limits=Limits(), fairness_weight=fw))
    w = World(generate(SCENARIOS[scn], seed), s, seed)
    w.run()
    m = metrics.compute(w)
    return scn, fw, cap, m


if __name__ == "__main__":
    jobs = list(
        product(["normal", "high", "undersupply", "messy"], [0.0, 1.0, 3.0, 6.0], [1, 2], range(5))
    )
    out = {}
    with ProcessPoolExecutor(14) as ex:
        for scn, fw, cap, m in ex.map(one, jobs):
            out.setdefault((scn, cap, fw), []).append(m)
    keys = (
        "ttd_p50",
        "undelivered_pct",
        "late_pct",
        "km_per_delivery",
        "gini_rate",
        "rate_p10_p90",
    )
    print("scenario     cap fw    " + " ".join(f"{k:>16}" for k in keys))
    for (scn, cap, fw), ms in sorted(out.items()):
        means = [st.mean(x[k] for x in ms) for k in keys]
        print(f"{scn:12} {cap:3} {fw:<5} " + " ".join(f"{v:16.3f}" for v in means))
