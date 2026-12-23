"""Single simulation run (a separate module so process pools can import it)."""

from __future__ import annotations

import time
from typing import Any


def run_one(scenario: str, strategy: str, seed: int) -> dict[str, Any]:
    from tools.audit.sim3 import metrics
    from tools.audit.sim3.engine import World
    from tools.audit.sim3.scenarios import ALL_SCENARIOS
    from tools.audit.sim3.strategies import build
    from tools.audit.sim3.workload import generate

    wl = generate(ALL_SCENARIOS[scenario], seed)
    w = World(wl, build(strategy), seed)
    t0 = time.perf_counter()
    w.run()
    m = metrics.compute(w)
    m.update(scenario=scenario, strategy=strategy, seed=seed, wall_s=time.perf_counter() - t0)
    return m
