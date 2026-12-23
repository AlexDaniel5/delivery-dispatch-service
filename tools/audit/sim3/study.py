"""v4 study: does two-stage commitment hold up under diverse conditions?

Runs scenarios x strategies x seeds in parallel and writes markdown with
per-seed paired differences against a baseline strategy (default
``production``) and 95% confidence intervals (t distribution, df = seeds - 1).

    python -m tools.audit.sim3.study                       # the full v4 study
    python -m tools.audit.sim3.study --scenarios normal v4_sla30 --seeds 3 \\
        --strategies production single_cost_2stage service_planned --out-prefix /tmp/x

Strategy names are looked up with ``strategies.build``; a name that doesn't
exist (e.g. ``service_planned`` before it is added) is skipped with a warning.
Every run is deterministic per (scenario, strategy, seed).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import platform
import shlex
import statistics
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from tools.audit.sim3.runner import run_one

REPO = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent

DEFAULT_STRATEGIES = (
    "production",
    "single_cost_2stage",
    "batch2_cost_2stage",
    "batch2_cost_2stage_fair",
    "single_cost",
    "batch2_cost_reassign",
    "service_planned",
)

# Two-sided 95% t critical values by degrees of freedom.
_T95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306,
    9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
    16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086, 25: 2.060, 30: 2.042,
}  # fmt: skip


def t95(df: int) -> float:
    if df <= 0:
        return math.nan
    if df in _T95:
        return _T95[df]
    if df > 30:
        return 1.96 + 2.4 / df  # within 0.005 of the exact value for df > 30
    return _T95[max(k for k in _T95 if k <= df)]  # conservative (wider)


def paired_ci(diffs: list[float]) -> tuple[float, float, int]:
    """Mean difference, 95% half-width, and how many pairs were not finite.

    Non-finite pairs (an infinite percentile in either run) are left out of
    the mean; the count is reported so a reader sees it."""
    fin = [d for d in diffs if math.isfinite(d)]
    bad = len(diffs) - len(fin)
    if not fin:
        return math.nan, math.nan, bad
    mean = sum(fin) / len(fin)
    if len(fin) < 2:
        return mean, math.nan, bad
    half = t95(len(fin) - 1) * statistics.stdev(fin) / math.sqrt(len(fin))
    return mean, half, bad


def available_strategies(names: list[str]) -> tuple[list[str], list[str]]:
    from tools.audit.sim3.strategies import build

    ok, missing = [], []
    for n in names:
        try:
            build(n)
        except KeyError:
            missing.append(n)
        else:
            ok.append(n)
    return ok, missing


def app_diff_hash() -> str:
    """sha256 of ``git diff app`` (the uncommitted service code the run used)."""
    try:
        out = subprocess.run(
            ["git", "diff", "app"], cwd=REPO, capture_output=True, check=True
        ).stdout
        head = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO,
            capture_output=True,
            check=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as e:
        return f"unavailable ({e})"
    return f"HEAD {head}, `git diff app | sha256sum` = {hashlib.sha256(out).hexdigest()}"


def _f(v: float, nd: int = 1) -> str:
    if isinstance(v, float) and math.isnan(v):
        return "-"
    if isinstance(v, float) and math.isinf(v):
        return "inf"
    return f"{v:.{nd}f}"


def _mean(xs: list[float]) -> float:
    if any(math.isinf(x) for x in xs):
        return math.inf
    xs = [x for x in xs if not math.isnan(x)]
    return sum(xs) / len(xs) if xs else math.nan


class Results:
    def __init__(self, rows: list[dict[str, Any]], baseline: str) -> None:
        self.rows = rows
        self.baseline = baseline
        self.by: dict[tuple[str, str], dict[int, dict[str, Any]]] = {}
        for r in rows:
            self.by.setdefault((r["scenario"], r["strategy"]), {})[r["seed"]] = r

    def mean(self, sc: str, st: str, key: str) -> float:
        return _mean([r[key] for r in self.by[(sc, st)].values()])

    def delta(self, sc: str, st: str, key: str) -> tuple[float, float, int]:
        a, b = self.by[(sc, st)], self.by[(sc, self.baseline)]
        diffs = []
        for seed in sorted(a.keys() & b.keys()):
            x, y = a[seed][key], b[seed][key]
            diffs.append(x - y if math.isfinite(x) and math.isfinite(y) else math.inf)
        return paired_ci(diffs)

    def cell(self, sc: str, st: str, key: str, nd: int = 1) -> str:
        if st == self.baseline:
            return _f(self.mean(sc, st, key), nd)
        m, h, bad = self.delta(sc, st, key)
        if math.isnan(m):
            return "n/a" if not bad else f"n/a ({bad} inf)"
        sig = "*" if math.isfinite(h) and abs(m) > h else ""
        s = f"{m:+.{nd}f} ±{_f(h, nd)}{sig}"
        return s + (f" ({bad} inf)" if bad else "")


# Metrics in the per-scenario tables (means over seeds).
FULL_COLS = [
    ("orders", 0),
    ("on_time_pct", 1),
    ("on_time_delivered_pct", 1),
    ("late_pct", 1),
    ("undelivered_pct", 2),
    ("undelivered_n", 1),
    ("ttd_mean", 1),
    ("ttd_p50", 1),
    ("ttd_p95", 1),
    ("ttd_p99", 1),
    ("deliv_per_courier_h", 2),
    ("utilization", 2),
    ("km_total", 0),
    ("km_per_delivery", 2),
    ("tta_plan_p50", 1),
    ("tta_plan_p95", 1),
    ("ttc_p50", 1),
    ("ttc_p95", 1),
    ("wait_commit_max", 1),
    ("starved20_pct", 1),
    ("starved40_pct", 1),
    ("tts_p95", 1),
    ("wait_start_max", 1),
    ("starved_start40_pct", 1),
    ("reassigned", 1),
    ("plan_changes_per_order", 2),
    ("gini_rate", 3),
    ("rate_p10_p90", 2),
    ("plan_ms_p50", 1),
    ("plan_ms_p99", 1),
]

# Paired-difference columns in the per-scenario tables.
DELTA_COLS = [
    ("on_time_pct", 1),
    ("late_pct", 1),
    ("undelivered_pct", 2),
    ("ttd_p50", 1),
    ("ttd_p95", 1),
    ("km_per_delivery", 2),
    ("starved40_pct", 1),
    ("wait_start_max", 1),
    ("gini_rate", 3),
]

HEADLINE = [
    ("on_time_pct", 1, "on-time % (undelivered = not on time), Δ percentage points"),
    ("late_pct", 1, "late % of *delivered* orders (v3 convention), Δ percentage points"),
    ("undelivered_pct", 2, "undelivered % (never delivered by the end of the drain), Δ points"),
    ("ttd_p95", 1, "P95 click-to-door minutes (undelivered = infinite), Δ minutes"),
    ("km_per_delivery", 2, "km per delivery, Δ km"),
    ("wait_start_max", 1, "longest wait, creation to a courier heading to the pickup, Δ min"),
    ("starved40_pct", 1, "orders committed > 40 min after creation (or never), Δ points"),
    ("gini_rate", 3, "Gini of per-courier deliveries per active hour, Δ"),
]  # fmt: skip


def header(
    args: argparse.Namespace, n_runs: int, wall: float, missing: list[str], code: str
) -> str:
    cmd = "python -m tools.audit.sim3.study " + " ".join(shlex.quote(a) for a in args.argv)
    lines = [
        f"Generated {dt.datetime.now().isoformat(timespec='seconds')} by `{cmd.strip()}`.",
        "",
        f"* Code at launch: {code}.",
        f"* Code at finish: {app_diff_hash()} (differs if app/ was edited during the run).",
        f"* Seeds: {args.seed_start}..{args.seed_start + args.seeds - 1} ({args.seeds} per cell);"
        f" {n_runs} runs on {args.workers} worker processes; wall clock {wall:.0f} s;"
        f" Python {platform.python_version()}.",
        f"* Baseline for paired differences: `{args.baseline}`. Cells: baseline mean, then"
        " Δ = strategy - baseline paired by seed, ± 95% CI half-width (t distribution);"
        " `*` = the interval excludes 0. `(k inf)` = k seeds left out because a percentile"
        " was infinite (undelivered orders).",
        "* These are **simulation results** (tools/audit/sim3, README.md: what the model"
        " leaves out), not measurements of the live service.",
    ]
    if missing:
        lines.append(f"* Skipped (no such strategy yet): {', '.join(missing)}.")
    return "\n".join(lines) + "\n"


def summary_md(res: Results, scenarios: list[str], strategies: list[str]) -> str:
    out = []
    others = [s for s in strategies if s != res.baseline]
    for key, nd, title in HEADLINE:
        out.append(f"\n### {title}\n")
        out.append(f"| scenario | {res.baseline} | " + " | ".join(others) + " |")
        out.append("|---" * (len(others) + 2) + "|")
        for sc in scenarios:
            cells = [res.cell(sc, st, key, nd) for st in [res.baseline, *others]]
            out.append(f"| {sc} | " + " | ".join(cells) + " |")
    # Tally of significant on-time changes.
    out.append("\n### Tally: scenarios where on-time % changed significantly vs baseline\n")
    out.append("| strategy | better | no significant change | worse |")
    out.append("|---|---|---|---|")
    for st in others:
        up = down = flat = 0
        for sc in scenarios:
            m, h, _ = res.delta(sc, st, "on_time_pct")
            if math.isfinite(h) and m > h:
                up += 1
            elif math.isfinite(h) and m < -h:
                down += 1
            else:
                flat += 1
        out.append(f"| {st} | {up} | {flat} | {down} |")
    # Priority split.
    prio = [
        sc
        for sc in scenarios
        if res.mean(sc, res.baseline, "hi_orders") not in (0, 0.0)
        and not math.isnan(res.mean(sc, res.baseline, "hi_orders"))
    ]
    if prio:
        out.append("\n### Priority split: on-time % (undelivered = not on time)\n")
        out.append(
            "High-priority orders carry `OrderSpec.weight` > 1. Means over seeds, then Δ of the"
            " high-priority on-time % vs baseline.\n"
        )
        out.append("| scenario | strategy | high | normal | high - normal | Δ high vs baseline |")
        out.append("|---|---|---|---|---|---|")
        for sc in prio:
            for st in strategies:
                hi = res.mean(sc, st, "hi_on_time_pct")
                lo = res.mean(sc, st, "lo_on_time_pct")
                d = "" if st == res.baseline else res.cell(sc, st, "hi_on_time_pct")
                out.append(f"| {sc} | {st} | {_f(hi)} | {_f(lo)} | {_f(hi - lo)} | {d} |")
    return "\n".join(out) + "\n"


def full_md(res: Results, scenarios: list[str], strategies: list[str]) -> str:
    from tools.audit.sim3.scenarios import ALL_SCENARIOS

    out = []
    for sc in scenarios:
        s = ALL_SCENARIOS[sc]
        hours = res.mean(sc, res.baseline, "courier_hours")
        out.append(f"\n## {sc}\n")
        out.append(
            f"{len(s.cities)} city; ~{res.mean(sc, res.baseline, 'orders'):.0f} measured orders,"
            f" ~{hours:.0f} courier-hours per run.\n"
        )
        out.append("Means over seeds:\n")
        out.append("| strategy | " + " | ".join(k for k, _ in FULL_COLS) + " |")
        out.append("|---" * (len(FULL_COLS) + 1) + "|")
        for st in strategies:
            out.append(
                f"| {st} | " + " | ".join(_f(res.mean(sc, st, k), nd) for k, nd in FULL_COLS) + " |"
            )
        out.append(f"\nPaired Δ vs {res.baseline} (± 95% CI):\n")
        out.append("| strategy | " + " | ".join(k for k, _ in DELTA_COLS) + " |")
        out.append("|---" * (len(DELTA_COLS) + 1) + "|")
        for st in strategies:
            if st == res.baseline:
                continue
            out.append(
                f"| {st} | " + " | ".join(res.cell(sc, st, k, nd) for k, nd in DELTA_COLS) + " |"
            )
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    from tools.audit.sim3.scenarios import ALL_SCENARIOS, STUDY_V4

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--scenarios", nargs="*", default=list(STUDY_V4))
    ap.add_argument("--strategies", nargs="*", default=list(DEFAULT_STRATEGIES))
    ap.add_argument("--baseline", default="production")
    ap.add_argument("--seeds", type=int, default=8)
    ap.add_argument("--seed-start", type=int, default=0)
    ap.add_argument("--workers", type=int, default=min(10, os.cpu_count() or 1))
    ap.add_argument(
        "--out-prefix",
        default=str(HERE / "results_v4"),
        help="writes <prefix>_summary.md and <prefix>_full.md",
    )
    ap.add_argument("--json", help="also write per-run records here")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args(argv)
    args.argv = list(sys.argv[1:] if argv is None else argv)
    if args.list:
        print("scenarios:", " ".join(ALL_SCENARIOS))
        print("study default:", " ".join(STUDY_V4))
        return 0
    unknown = [s for s in args.scenarios if s not in ALL_SCENARIOS]
    if unknown:
        ap.error(f"unknown scenarios: {unknown}")
    strategies, missing = available_strategies(args.strategies)
    for m in missing:
        print(f"warning: strategy {m!r} does not exist; skipped", file=sys.stderr)
    if args.baseline not in strategies:
        strategies.insert(0, args.baseline)
    seeds = list(range(args.seed_start, args.seed_start + args.seeds))
    jobs = [(sc, st, seed) for sc in args.scenarios for st in strategies for seed in seeds]
    code = app_diff_hash()
    t0 = time.monotonic()
    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(run_one, *j) for j in jobs]
        for i, f in enumerate(as_completed(futs), 1):
            rows.append(f.result())
            if i % 50 == 0 or i == len(futs):
                print(f"{i}/{len(futs)} runs, {time.monotonic() - t0:.0f} s", file=sys.stderr)
    wall = time.monotonic() - t0
    rows.sort(key=lambda r: (r["scenario"], r["strategy"], r["seed"]))
    res = Results(rows, args.baseline)
    head = header(args, len(rows), wall, missing, code)
    summary = (
        "# v4 study: headline paired differences\n\n"
        + head
        + summary_md(res, args.scenarios, strategies)
    )
    full = "# v4 study: all metrics\n\n" + head + full_md(res, args.scenarios, strategies)
    Path(f"{args.out_prefix}_summary.md").write_text(summary)
    Path(f"{args.out_prefix}_full.md").write_text(full)
    print(summary)
    print(f"wrote {args.out_prefix}_summary.md and {args.out_prefix}_full.md", file=sys.stderr)
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
