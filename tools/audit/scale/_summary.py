"""``summary``: one comparison table from several ``load --json`` results."""

from __future__ import annotations

import json
import os
from typing import Any

from tools.audit.scale._stats import fmt


def _pct(h: dict[str, Any] | None, key: str) -> str:
    return fmt(h[key]) if h and key in h else "-"


def summarize(paths: list[str]) -> str:
    lines = [
        "| run | m | offered ev/s | done ev/s | create p50/p99 ms | ping p99 | deliver p99 | "
        "assign p50/p99 ms | errors | lock busy | adv. waiters | app CPU | lost claims | "
        "deadlocks | sweep-assigned |",
        "|" + "---|" * 15,
    ]
    for p in paths:
        with open(p) as f:
            rep = json.load(f)
        name = os.path.basename(p).removesuffix(".json")
        lat = {a["m"]: a for a in rep["post"].get("assignment_latency", {}).get("per_step", [])}
        for st in rep["steps"]:
            m = st["multiplier"]
            offered = sum(st["offered_per_s"].values())
            done = sum(st["completed_per_s"].values())
            L = st["latency_ms"]
            errs = sum(v for k, v in st["codes"].items() if not k.endswith(":ok"))
            c = st["counters"]
            dl = sum(v for k, v in c.items() if k.startswith("retryable:"))
            a = lat.get(m, {})
            waiters = sum(v for k, v in st["pg"].items() if k.startswith("advisory_waiters"))
            cpu = st["cpu_cores"].get("app")
            lines.append(
                f"| {name} | {m:g} | {offered:.0f} | {done:.0f} | "
                f"{_pct(L.get('create'), 'p50')}/{_pct(L.get('create'), 'p99')} | "
                f"{_pct(L.get('ping'), 'p99')} | {_pct(L.get('deliver'), 'p99')} | "
                f"{_pct(a, 'p50')}/{_pct(a, 'p99')} | {errs} | "
                f"{st['lock_busy_fraction']:.0%} | {waiters:.1f} | "
                f"{'-' if cpu is None else f'{cpu:.2f}'} | {c.get('lost_claims', 0)} | {dl} | "
                f"{a.get('by_sweep', '-')} |"
            )
        post = rep["post"]
        inv = post.get("invariants", {})
        lines.append(
            f"| {name} | post | two-active={post.get('couriers_with_two_active_orders')} "
            f"busy-without-order={post.get('busy_couriers_without_order')} "
            f"invariant violations={inv.get('violations')} quiescent-only="
            f"{inv.get('quiescent_only')} waiting={post.get('waiting_at_end')} | | | | | | | | | "
            "| | | |"
        )
    return "\n".join(lines)
