"""Mergeable latency histograms and CPU accounting for the scale experiments.

Histograms use log-spaced buckets (10% wide), so percentiles are accurate to
about +-5% and histograms from several processes can be added and subtracted
(per-step deltas of cumulative counters).
"""

from __future__ import annotations

import math
import os
import subprocess
from dataclasses import dataclass, field
from typing import Any

_BASE_MS = 0.01
_GROWTH = 1.1
_NBUCKETS = 260


def _bucket(ms: float) -> int:
    if ms <= _BASE_MS:
        return 0
    return min(_NBUCKETS - 1, int(math.log(ms / _BASE_MS) / math.log(_GROWTH)) + 1)


def _bucket_upper(i: int) -> float:
    return _BASE_MS * _GROWTH**i


@dataclass
class Hist:
    """Latency histogram in milliseconds."""

    counts: list[int] = field(default_factory=lambda: [0] * _NBUCKETS)
    n: int = 0
    total: float = 0.0
    max: float = 0.0

    def add(self, ms: float) -> None:
        self.counts[_bucket(ms)] += 1
        self.n += 1
        self.total += ms
        if ms > self.max:
            self.max = ms

    def merge(self, other: Hist) -> None:
        for i, c in enumerate(other.counts):
            self.counts[i] += c
        self.n += other.n
        self.total += other.total
        self.max = max(self.max, other.max)

    def minus(self, earlier: Hist) -> Hist:
        """Delta since ``earlier`` (max is the cumulative max: an upper bound)."""
        out = Hist([a - b for a, b in zip(self.counts, earlier.counts, strict=True)])
        out.n = self.n - earlier.n
        out.total = self.total - earlier.total
        out.max = self.max if out.n else 0.0
        return out

    def pct(self, p: float) -> float:
        if self.n == 0:
            return float("nan")
        rank = p / 100.0 * self.n
        seen = 0
        for i, c in enumerate(self.counts):
            seen += c
            if seen >= rank and c:
                # Geometric midpoint of the bucket.
                return min(self.max, _bucket_upper(i) / math.sqrt(_GROWTH)) if i else _BASE_MS
        return self.max

    @property
    def mean(self) -> float:
        return self.total / self.n if self.n else float("nan")

    def to_json(self) -> dict[str, Any]:
        nz = {str(i): c for i, c in enumerate(self.counts) if c}
        return {"c": nz, "n": self.n, "t": self.total, "m": self.max}

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> Hist:
        h = cls()
        for k, v in d["c"].items():
            h.counts[int(k)] = v
        h.n, h.total, h.max = d["n"], d["t"], d["m"]
        return h


def fmt(ms: float) -> str:
    if ms != ms:  # NaN
        return "-"
    if ms >= 100:
        return f"{ms:.0f}"
    if ms >= 10:
        return f"{ms:.1f}"
    return f"{ms:.2f}"


# -- CPU -------------------------------------------------------------------------

_TICK = os.sysconf("SC_CLK_TCK")


def _proc_cpu(pid: int) -> float:
    try:
        with open(f"/proc/{pid}/stat") as f:
            parts = f.read().rsplit(")", 1)[1].split()
        return (int(parts[11]) + int(parts[12])) / _TICK
    except (OSError, IndexError, ValueError):
        return 0.0


def _children(pid: int) -> list[int]:
    out: list[int] = []
    try:
        for tid in os.listdir(f"/proc/{pid}/task"):
            with open(f"/proc/{pid}/task/{tid}/children") as f:
                out.extend(int(x) for x in f.read().split())
    except OSError:
        pass
    return out


def tree_cpu_seconds(pid: int) -> float:
    """CPU seconds (user+sys) of a process and its live descendants."""
    total = _proc_cpu(pid)
    for child in _children(pid):
        total += tree_cpu_seconds(child)
    return total


def db_backend_cpu_seconds(container: str, database: str) -> dict[int, float]:
    """CPU seconds per PostgreSQL backend serving ``database`` (inside the container).

    Backends are identified by their process title (``postgres: user db ...``).
    """
    script = (
        "for d in /proc/[0-9]*; do "
        f'c=$(tr "\\0" " " < $d/cmdline 2>/dev/null); case "$c" in *" {database} "*) '
        'echo "${d#/proc/} $(cat $d/stat 2>/dev/null | sed "s/.*) //")";; esac; done'
    )
    try:
        out = subprocess.run(
            ["docker", "exec", container, "sh", "-c", script],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    res: dict[int, float] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) > 13:
            try:
                res[int(parts[0])] = (int(parts[12]) + int(parts[13])) / _TICK
            except ValueError:
                continue
    return res


def db_cpu_delta(before: dict[int, float], after: dict[int, float]) -> float:
    """CPU used between two snapshots (backends that exited meanwhile are missed)."""
    return sum(v - before.get(pid, 0.0) for pid, v in after.items())
