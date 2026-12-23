"""Outcome metrics for a finished v3 simulation."""

from __future__ import annotations

import math
from typing import Any

from tools.audit.sim3.engine import World

INF = math.inf


def pct(sorted_xs: list[float], q: float) -> float:
    if not sorted_xs:
        return math.nan
    k = min(len(sorted_xs) - 1, max(0, math.ceil(q / 100 * len(sorted_xs)) - 1))
    return sorted_xs[k]


def gini(xs: list[float]) -> float:
    xs = sorted(x for x in xs if x >= 0)
    n = len(xs)
    if n == 0 or sum(xs) == 0:
        return 0.0
    cum = sum((i + 1) * x for i, x in enumerate(xs))
    return (2 * cum) / (n * sum(xs)) - (n + 1) / n


def compute(w: World) -> dict[str, Any]:
    sc = w.sc
    measured = [o for o in w.orders.values() if sc.start + sc.warmup <= o.gen.created <= sc.end]
    n = len(measured)
    ttd = sorted(
        (o.delivered - o.gen.created) if o.delivered is not None else INF
        for o in measured
        if o.failed is None
    )
    delivered = [o for o in measured if o.delivered is not None]
    finite = [x for x in ttd if x < INF]
    tta = sorted(
        (o.first_assigned - o.gen.created) if o.first_assigned is not None else INF
        for o in measured
    )
    late = [max(0.0, o.delivered - o.gen.deadline) for o in delivered]
    # Courier side: only couriers that worked at least an hour, rates per active hour.
    active_h = sum(c.active_min for c in w.couriers.values()) / 60
    worked = [c for c in w.couriers.values() if c.active_min >= 60]
    rates = [c.deliveries / (c.active_min / 60) for c in worked]
    total_deliveries = sum(c.deliveries for c in w.couriers.values())
    km = sum(c.km for c in w.couriers.values())
    km_empty = sum(c.km_empty for c in w.couriers.values())
    busy = sum(c.busy_min for c in w.couriers.values())
    freshness = sorted(o.delivered - o.picked for o in delivered if o.picked is not None)
    plan_ms = sorted(w.plan_ms)
    rates_sorted = sorted(rates)
    return {
        "orders": n,
        "deliv_per_courier_h": total_deliveries / active_h if active_h else 0.0,
        "ttd_mean": sum(finite) / len(finite) if finite else math.nan,
        "ttd_p50": pct(ttd, 50),
        "ttd_p95": pct(ttd, 95),
        "ttd_p99": pct(ttd, 99),
        "ttd_max": max(finite) if finite else math.nan,
        "tta_p95": pct(tta, 95),
        "undelivered_pct": 100 * sum(1 for x in ttd if x == INF) / max(1, len(ttd)),
        "late_pct": 100 * sum(1 for x in late if x > 0) / max(1, len(delivered)),
        "late_mean_min": sum(late) / max(1, len(late)),
        "ride_p95": pct(freshness, 95),
        "utilization": busy / (active_h * 60) if active_h else 0.0,
        "km_total": km,
        "km_per_delivery": km / max(1, total_deliveries),
        "empty_km_share": km_empty / km if km else 0.0,
        "gini_rate": gini(rates),
        "rate_p10_p90": (pct(rates_sorted, 10) / pct(rates_sorted, 90))
        if rates_sorted and pct(rates_sorted, 90) > 0
        else math.nan,
        "reassigned": w.counters["reassigned"],
        "requeued": w.counters["requeued"],
        "plan_ms_p99": pct(plan_ms, 99),
        "courier_hours": active_h,
        **v4_metrics(w, measured, plan_ms),
    }


STARVE_MIN = (20.0, 40.0)


def _order_outcomes(orders: list[Any]) -> dict[str, float]:
    """On-time and delivery-time figures for a set of measured orders.

    Failed deliveries are excluded (as in v3). Two on-time conventions:
    ``on_time_pct`` counts an undelivered order as *not* on time (denominator:
    every non-failed order); ``on_time_delivered_pct`` is over delivered orders
    only (the complement of ``late_pct``)."""
    live = [o for o in orders if o.failed is None]
    delivered = [o for o in live if o.delivered is not None]
    on_time = sum(1 for o in delivered if o.delivered <= o.gen.deadline)
    ttd = sorted((o.delivered - o.gen.created) if o.delivered is not None else INF for o in live)
    return {
        "n": len(live),
        "on_time_pct": 100 * on_time / len(live) if live else math.nan,
        "on_time_delivered_pct": 100 * on_time / len(delivered) if delivered else math.nan,
        "ttd_p95": pct(ttd, 95),
    }


def v4_metrics(w: World, measured: list[Any], plan_ms: list[float]) -> dict[str, Any]:
    """Metrics added for the v4 study (names of the v3 metrics are unchanged).

    * ``tta_plan_*``: creation -> first time the order is on any courier's plan
      (for two-stage strategies, the first *tentative* plan).
    * ``ttc_*``: creation -> commitment: the first assignment a courier is
      told about. Two-stage strategies (``World.tentative``) commit when the
      courier starts driving to the pickup; others when they first assign.
      Never committed = infinite.
    * ``wait_commit_max``: the longest creation -> commitment wait (inf if an
      order was never committed).
    * ``starved{20,40}_pct``: orders committed more than 20/40 min after
      creation, or never.
    * ``tts_*``, ``wait_start_max``, ``starved_start40_pct``: the same, to
      the moment a courier first starts driving to the pickup. Comparable
      across strategies whatever "commit" means for them (a batching planner
      commits at once, to a courier who may reach the order much later).
    * ``plan_changes``: times a measured order's planned courier changed,
      tentative re-plans included (``reassigned`` counts only moves of
      assignments a courier was told about, fleet-wide).
    * ``hi_*`` / ``lo_*``: the on-time figures for high-priority
      (weight > 1) and normal orders; nan when the scenario has none.
    """
    out: dict[str, Any] = {}
    tta_plan = sorted(
        (o.first_assigned - o.gen.created) if o.first_assigned is not None else INF
        for o in measured
    )
    ttc = sorted(
        (o.committed - o.gen.created) if o.committed is not None else INF for o in measured
    )
    every = _order_outcomes(measured)
    out["on_time_pct"] = every["on_time_pct"]
    out["on_time_delivered_pct"] = every["on_time_delivered_pct"]
    out["late_or_undelivered_pct"] = 100 - every["on_time_pct"] if every["n"] else math.nan
    out["undelivered_n"] = sum(1 for o in measured if o.failed is None and o.delivered is None)
    out["tta_plan_p50"] = pct(tta_plan, 50)
    out["tta_plan_p95"] = pct(tta_plan, 95)
    out["ttc_p50"] = pct(ttc, 50)
    out["ttc_p95"] = pct(ttc, 95)
    out["wait_commit_max"] = ttc[-1] if ttc else math.nan
    for lim in STARVE_MIN:
        out[f"starved{lim:.0f}_pct"] = (
            100 * sum(1 for x in ttc if x > lim) / len(ttc) if ttc else math.nan
        )
    # Strategy-neutral: when a courier first started towards the pickup.
    tts = sorted(
        (o.pickup_started - o.gen.created) if o.pickup_started is not None else INF
        for o in measured
    )
    out["tts_p50"] = pct(tts, 50)
    out["tts_p95"] = pct(tts, 95)
    out["wait_start_max"] = tts[-1] if tts else math.nan
    out["starved_start40_pct"] = (
        100 * sum(1 for x in tts if x > 40.0) / len(tts) if tts else math.nan
    )
    out["plan_changes"] = sum(o.plan_changes for o in measured)
    out["plan_changes_per_order"] = out["plan_changes"] / max(1, len(measured))
    out["plan_ms_p50"] = pct(plan_ms, 50)
    out["plan_ms_mean"] = sum(plan_ms) / len(plan_ms) if plan_ms else math.nan
    hi = [o for o in measured if o.gen.weight > 1.0]
    lo = [o for o in measured if o.gen.weight <= 1.0]
    for tag, group in (("hi", hi), ("lo", lo)):
        g = _order_outcomes(group) if hi else None
        out[f"{tag}_orders"] = len(group) if hi else 0
        out[f"{tag}_on_time_pct"] = g["on_time_pct"] if g else math.nan
        out[f"{tag}_on_time_delivered_pct"] = g["on_time_delivered_pct"] if g else math.nan
        out[f"{tag}_ttd_p95"] = g["ttd_p95"] if g else math.nan
    out["incidents"] = w.counters["incidents"]
    out["warm_orders"] = len(w.wl.warm)
    return out
