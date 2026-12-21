"""Regression tests for the simulator (run in CI: ``pytest tools/audit/sim``).

These pin the two properties the simulator's conclusions rest on:

* the v2 ``legacy`` strategy reproduces the frozen v1 simulator's decisions for
  the original code, so v2 numbers are comparable with the v1 baseline;
* the ``app`` strategies make the same decisions as the real DispatchService
  (checked against a database by ``crosscheck.py``; a small case runs here).
"""

from __future__ import annotations

import math

import pytest

from tools.audit.sim.baseline_v1 import sim_v1
from tools.audit.sim.simulator import SCENARIOS, STRATEGIES, Sim

CASES = [
    (sc, rho, seed) for sc in ("A", "B", "C") for rho in (0.6, 0.95, 1.15) for seed in (0, 1, 2)
]


@pytest.mark.parametrize(("scenario", "rho", "seed"), CASES)
def test_v2_legacy_reproduces_v1_baseline(scenario: str, rho: float, seed: int) -> None:
    sc = SCENARIOS[scenario][1]
    rate = sim_v1.nominal_rate(sc, rho)
    v1 = sim_v1.Sim(sc, rate, seed, "current")
    v1.run()
    v2 = Sim(sc, rate, seed, STRATEGIES["legacy (original code)"])
    v2.run()
    assert {oid: cid for _, oid, cid in v2.decisions} == v1.assign_log
    assert v2.decisions  # not vacuous


def test_default_policy_beats_original_under_load() -> None:
    # The headline result (results_v2.md, scenario A at rho 1.05), on one seed:
    # the original code leaves orders unassigned; the default policy doesn't,
    # and its tail is bounded.
    sc = SCENARIOS["A"][1]
    rate = sim_v1.nominal_rate(sc, 1.05)
    legacy = Sim(sc, rate, 0, STRATEGIES["legacy (original code)"]).run()
    default = Sim(sc, rate, 0, STRATEGIES["app cost a=0.25 (default)"]).run()
    assert legacy["unassigned_pct"] > 0
    assert default["unassigned_pct"] == 0
    assert default["ttd_p95"] < 45 < legacy["late45_pct"]
    assert default["deliv_per_courier_h"] > 1.3 * legacy["deliv_per_courier_h"]


def test_metrics_are_finite_and_consistent() -> None:
    sc = SCENARIOS["C"][1]
    m = Sim(sc, sim_v1.nominal_rate(sc, 0.6), 3, STRATEGIES["app matching a=0.25"]).run()
    assert m["n"] > 0
    assert m["ttd_p50"] <= m["ttd_p95"] < math.inf
    assert 0 <= m["util_loaded"] <= m["util_busy"] <= 1
    assert 0 <= m["gini_deliveries"] < 1


def test_crosscheck_against_service_sqlite() -> None:
    from tools.audit.sim import crosscheck

    assert crosscheck.main(["--policies", "cost", "--cases", "1"]) == 0
