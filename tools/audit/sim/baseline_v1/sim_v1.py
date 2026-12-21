"""FROZEN BASELINE (v1) of the dispatch simulator -- do not modify.

This is the simulator exactly as written during the second audit pass
(2026-12-20) against commit a554fef. It is kept unchanged so later results can
always be compared with the original numbers in ``results_v1.md``. The only
edits are this header and nothing else. New work belongs in
``tools/audit/sim/`` (see its README).

Run from the repository root:
    python -m tools.audit.sim.baseline_v1.sim_v1 [A B C D E] [--quick]

Model (all times in minutes, distances in km):
- City is a WxH km rectangle mapped to lat/lon near LAT0; distances use the
  repo's own ``app.geo.haversine_km`` and ETA uses ``app.geo.eta_minutes``.
- Orders arrive as a Poisson process. Pickups come from a fixed set of merchants
  (Gaussian around the centre), dropoffs uniform within DROP_R km of the pickup.
- Couriers move in straight lines at SPEED km/h (x ROAD factor for *actual*
  travel; the dispatcher always estimates with straight line / SPEED, as the repo does).
- Service = travel to pickup + wait for readiness (prep) + pickup dwell
  + travel to dropoff + dropoff dwell. Courier ends at the dropoff and its
  location is assumed to be reported (unless policy has stale=True).
"""

from __future__ import annotations

import heapq
import math
import random
import statistics
import sys
from dataclasses import dataclass, field

from app.geo import eta_minutes, haversine_km  # reuse the repo's functions

LAT0, LON0 = 52.50, 13.40
KM_LAT = 111.195
KM_LON = KM_LAT * math.cos(math.radians(LAT0))


def to_ll(x: float, y: float) -> tuple[float, float]:
    return LAT0 + y / KM_LAT, LON0 + x / KM_LON


@dataclass
class Scenario:
    width: float = 10.0
    height: float = 10.0
    n_couriers: int = 40
    n_merchants: int = 60
    merchant_sd: float = 2.5
    drop_r: float = 3.0
    speed: float = 30.0
    radius: float = 10.0
    dwell_pick: float = 2.0
    dwell_drop: float = 2.0
    prep_lo: float = 0.0
    prep_hi: float = 0.0
    road: float = 1.0  # actual-travel multiplier over straight line
    horizon: float = 240.0
    warmup: float = 30.0
    drain: float = 120.0
    uniform_pickups: bool = False


@dataclass
class Order:
    id: int
    created: float
    p: tuple[float, float]  # lat, lon
    d: tuple[float, float]
    ready: float
    assigned: float | None = None
    eta_field: float | None = None  # what the repo would store in eta_minutes
    picked: float | None = None
    delivered: float | None = None
    deadhead_km: float = 0.0


@dataclass
class Courier:
    id: int
    pos: tuple[float, float]
    reported: tuple[float, float]  # what the dispatcher believes
    busy: bool = False
    km: float = 0.0
    busy_time: float = 0.0
    wait_at_merchant: float = 0.0


def dist(a, b) -> float:
    return haversine_km(a[0], a[1], b[0], b[1])


# --------------------------------------------------------------------------
# Hungarian (rectangular, n rows <= m cols), O(n^2 m). Returns col for each row.
def hungarian(cost: list[list[float]]) -> list[int]:
    n, m = len(cost), len(cost[0])
    assert n <= m
    INF = float("inf")
    u = [0.0] * (n + 1)
    v = [0.0] * (m + 1)
    p = [0] * (m + 1)
    way = [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [INF] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = INF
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


# --------------------------------------------------------------------------
class Sim:
    def __init__(self, sc: Scenario, rate_per_min: float, seed: int, policy: str, **kw):
        self.sc, self.rate, self.policy, self.kw = sc, rate_per_min, policy, kw
        self.rng = random.Random(seed)
        r = self.rng
        cx, cy = sc.width / 2, sc.height / 2

        def clip(v, hi):
            return min(max(v, 0.0), hi)

        self.merchants = []
        for _ in range(sc.n_merchants):
            if sc.uniform_pickups:
                self.merchants.append((r.uniform(0, sc.width), r.uniform(0, sc.height)))
            else:
                self.merchants.append(
                    (clip(r.gauss(cx, sc.merchant_sd), sc.width), clip(r.gauss(cy, sc.merchant_sd), sc.height))
                )
        self.couriers = []
        for i in range(sc.n_couriers):
            ll = to_ll(r.uniform(0, sc.width), r.uniform(0, sc.height))
            self.couriers.append(Courier(i, ll, ll))
        self.orders: list[Order] = []
        self.queue: list[Order] = []  # unassigned, in created order
        self.assign_log: dict[int, int] = {}
        self.ev: list = []
        self.seq = 0
        t = 0.0
        while True:
            t += r.expovariate(rate_per_min)
            if t > sc.horizon:
                break
            mx, my = self.merchants[r.randrange(len(self.merchants))]
            ang, rad = r.uniform(0, 2 * math.pi), sc.drop_r * math.sqrt(r.random())
            dx, dy = clip(mx + rad * math.cos(ang), sc.width), clip(my + rad * math.sin(ang), sc.height)
            o = Order(len(self.orders), t, to_ll(mx, my), to_ll(dx, dy), t + r.uniform(sc.prep_lo, sc.prep_hi))
            self.orders.append(o)
            self.push(t, "arrive", o)
        self.T = kw.get("T", 0)
        if self.T:
            self.push(self.T, "tick", None)

    def push(self, t, kind, obj):
        self.seq += 1
        heapq.heappush(self.ev, (t, self.seq, kind, obj))

    # -- mechanics ----------------------------------------------------------
    def assign(self, now: float, o: Order, c: Courier, est_km: float):
        sc = self.sc
        c.busy = True
        o.assigned = now
        self.assign_log[o.id] = c.id
        o.eta_field = eta_minutes(est_km, sc.speed)  # == repo's order.eta_minutes
        d1 = dist(c.pos, o.p) * sc.road
        d2 = dist(o.p, o.d) * sc.road
        t1 = now + d1 / sc.speed * 60
        o.picked = max(t1, o.ready) + sc.dwell_pick
        c.wait_at_merchant += max(0.0, o.ready - t1)
        o.delivered = o.picked + d2 / sc.speed * 60 + sc.dwell_drop
        o.deadhead_km = d1
        c.km += d1 + d2
        c.busy_time += o.delivered - now
        if o in self.queue:
            self.queue.remove(o)
        self.push(o.delivered, "free", (c, o))

    def nearest(self, o: Order):
        best = None
        for c in self.couriers:  # repo: iterate all available couriers, strict '<'
            if c.busy:
                continue
            dd = dist(c.reported, o.p)
            if dd > self.sc.radius:
                continue
            if best is None or dd < best[1]:
                best = (c, dd)
        return best

    def try_assign(self, now, o) -> bool:
        b = self.nearest(o)
        if b is None:
            return False
        self.assign(now, o, b[0], b[1])
        return True

    # -- policies ------------------------------------------------------------
    def on_arrive(self, now, o):
        self.queue.append(o)
        if self.policy.startswith("batch"):
            return  # wait for tick
        self.try_assign(now, o)  # create_order: try_assign, else QUEUED

    def on_free(self, now, c, o):
        c.busy = False
        c.pos = o.d
        if not self.kw.get("stale"):
            c.reported = c.pos
        pol = self.policy
        if pol == "current":
            # process_queue: oldest queued, try_assign, break on first failure (HOL)
            while self.queue:
                if not self.try_assign(now, self.queue[0]):
                    break
        elif pol == "fifo_skip":
            # process_queue that skips unassignable orders (roadmap P1-4)
            for q in list(self.queue):
                if not any(not x.busy for x in self.couriers):
                    break
                self.try_assign(now, q)
        elif pol == "nearest_order":
            # freed courier takes the nearest queued order in radius (pure proximity)
            best = None
            for q in self.queue:
                dd = dist(c.reported, q.p)
                if dd <= self.sc.radius and (best is None or dd < best[1]):
                    best = (q, dd)
            if best:
                self.assign(now, best[0], c, best[1])

    def on_tick(self, now):
        sc = self.sc
        free = [c for c in self.couriers if not c.busy]
        alpha = self.kw.get("alpha", 0.0)  # minutes of travel traded per minute of age
        jit = self.kw.get("jit", False)
        orders = list(self.queue)
        if free and orders:
            BIG = 1e6
            # cost[i][j]: courier-centric or order-centric depending on shape
            def c_ij(c, o):
                dd = dist(c.reported, o.p)
                if dd > sc.radius:
                    return BIG, dd
                tt = dd / sc.speed * 60
                cost = tt - alpha * (now - o.created)
                if jit:
                    # penalise idle waiting at merchant (arrive before ready)
                    cost += 1.0 * max(0.0, o.ready - (now + tt))
                return cost, dd

            if jit:
                # hold orders whose food will not be ready even if the nearest
                # courier left now (+2 min slack); they re-enter at a later tick
                keep = []
                for o in orders:
                    tmin = min(dist(c.reported, o.p) for c in free) / sc.speed * 60
                    if o.ready - now <= tmin + 2.0 + self.T:
                        keep.append(o)
                orders = keep
            if orders:
                rows, cols = (free, orders) if len(free) <= len(orders) else (orders, free)
                mat, dmat = [], []
                for a in rows:
                    rc, rd = [], []
                    for b in cols:
                        cc, dd = c_ij(a, b) if rows is free else c_ij(b, a)
                        rc.append(cc)
                        rd.append(dd)
                    mat.append(rc)
                    dmat.append(rd)
                sol = hungarian(mat)
                for i, j in enumerate(sol):
                    if mat[i][j] >= 1e5:
                        continue
                    c, o = (rows[i], cols[j]) if rows is free else (cols[j], rows[i])
                    self.assign(now, o, c, dmat[i][j])
        if now < sc.horizon + sc.drain:
            self.push(now + self.T, "tick", None)

    def run(self):
        end = self.sc.horizon + self.sc.drain
        while self.ev:
            t, _, kind, obj = heapq.heappop(self.ev)
            if t > end:
                break
            if kind == "arrive":
                self.on_arrive(t, obj)
            elif kind == "free":
                self.on_free(t, *obj)
            else:
                self.on_tick(t)
        return self.kpis()

    def kpis(self):
        sc = self.sc
        win = [o for o in self.orders if sc.warmup <= o.created <= sc.horizon]
        done = [o for o in win if o.delivered is not None and o.delivered <= sc.horizon + sc.drain]
        tta = [o.assigned - o.created for o in win if o.assigned is not None]
        ttd = [o.delivered - o.created for o in done]
        unassigned = sum(1 for o in win if o.assigned is None)
        late30 = sum(1 for o in win if o.assigned is None or o.delivered - o.created > 45)
        eta_err = [(o.delivered - o.created) - o.eta_field for o in done]
        km = sum(c.km for c in self.couriers) / max(1, sum(1 for o in self.orders if o.assigned is not None))
        util = sum(c.busy_time for c in self.couriers) / (len(self.couriers) * (sc.horizon + sc.drain))
        wait = sum(c.wait_at_merchant for c in self.couriers) / max(1, len(done))
        return dict(
            n=len(win), tta_mean=mean(tta), tta_p90=pct(tta, 90), tta_max=max(tta) if tta else float("nan"), ttd_mean=mean(ttd), ttd_p90=pct(ttd, 90),
            km=km, dead=mean([o.deadhead_km for o in done]), unassigned=100 * unassigned / max(1, len(win)),
            over45=100 * late30 / max(1, len(win)), util=util,
            eta_field=mean([o.eta_field for o in done]), eta_err=mean(eta_err), eta_err_p90=pct(eta_err, 90),
            merchant_wait=wait,
        )


def mean(xs):
    return statistics.fmean(xs) if xs else float("nan")


def pct(xs, q):
    if not xs:
        return float("nan")
    s = sorted(xs)
    return s[min(len(s) - 1, int(math.ceil(q / 100 * len(s))) - 1)]


# --------------------------------------------------------------------------
def nominal_rate(sc: Scenario, rho: float) -> float:
    """Orders/min so that rho = lambda * E[service] / N, with E[service] using
    the mean pickup->dropoff leg, mean prep slack ignored, and a 1.5 km deadhead
    assumption (a load *label*; measured utilisation is reported separately)."""
    leg = (2 / 3) * sc.drop_r  # mean distance of uniform point in disk
    svc = sc.dwell_pick + sc.dwell_drop + (1.5 + leg) * sc.road / sc.speed * 60
    return rho * sc.n_couriers / svc


POLICIES = {
    "CURRENT (greedy+FIFO+HOL)": ("current", {}),
    "CURRENT, stale courier loc": ("current", {"stale": True}),
    "greedy, FIFO skip (P1-4)": ("fifo_skip", {}),
    "greedy, freed->nearest order": ("nearest_order", {}),
    "batch match T=30s": ("batch", {"T": 0.5}),
    "batch match T=30s +age": ("batch", {"T": 0.5, "alpha": 0.25}),
    "batch match T=60s": ("batch", {"T": 1.0}),
}

COLS = ["util", "tta_mean", "tta_p90", "tta_max", "ttd_mean", "ttd_p90", "km", "dead", "unassigned", "over45"]


def run_grid(sc, rhos, seeds, policies, cols=COLS, title=""):
    print(f"\n### {title}")
    print("| load (ord/h/courier) | policy | " + " | ".join(cols) + " |")
    print("|---" * (len(cols) + 2) + "|")
    for rho in rhos:
        rate = nominal_rate(sc, rho)
        for name, (pol, kw) in policies.items():
            res = [Sim(sc, rate, s, pol, **kw).run() for s in seeds]
            cells = []
            for k in cols:
                vals = [r[k] for r in res]
                m = mean(vals)
                sd = statistics.pstdev(vals) if len(vals) > 1 else 0.0
                cells.append(f"{m:.2f}±{sd:.2f}" if k in ("util", "km", "dead") else f"{m:.1f}±{sd:.1f}")
            print(f"| {rho:.2f} ({rate*60/sc.n_couriers:.2f}) | {name} | " + " | ".join(cells) + " |", flush=True)


def main():
    quick = "--quick" in sys.argv
    seeds = range(3) if quick else range(5)
    which = [a for a in sys.argv[1:] if not a.startswith("--")] or ["A", "B", "C", "D", "E"]
    if "A" in which:
        run_grid(Scenario(), [0.5, 0.8, 0.95, 1.05], seeds, POLICIES,
                 title="A: 10x10 km, 40 couriers, clustered merchants, no prep")
    if "B" in which:
        sc = Scenario(width=24, height=24, uniform_pickups=True, n_couriers=60, drop_r=4)
        pol = {k: POLICIES[k] for k in ["CURRENT (greedy+FIFO+HOL)", "greedy, FIFO skip (P1-4)", "batch match T=30s"]}
        run_grid(sc, [0.5, 0.8, 0.95], seeds, pol, title="B: 24x24 km metro, uniform pickups (radius 10 km binds)")
    if "C" in which:
        sc = Scenario(prep_lo=5, prep_hi=15)
        pol = {
            "CURRENT (greedy+FIFO+HOL)": ("current", {}),
            "batch match T=30s": ("batch", {"T": 0.5}),
            "batch T=30s, readiness-aware (JIT)": ("batch", {"T": 0.5, "jit": True}),
        }
        run_grid(sc, [0.5, 0.8, 0.95], seeds, pol, cols=COLS + ["merchant_wait"],
                 title="C: as A but food prep U(5,15) min (repo has no ready_at)")
    if "E" in which:
        # throughput sweep: highest orders/h/courier with mean time-to-assign < 5 min
        sc = Scenario()
        print("\n### E: max sustainable orders/h/courier (mean time-to-assign < 5 min, all seeds)")
        for name, (pol, kw) in POLICIES.items():
            if "stale" in name:
                continue
            best = 0.0
            for k in range(20, 61):
                rate = k / 10 * sc.n_couriers / 60
                res = [Sim(sc, rate, s, pol, **kw).run() for s in seeds]
                if all(r["tta_mean"] < 5 and r["unassigned"] == 0 for r in res):
                    best = k / 10
                else:
                    break
            print(f"| {name} | {best:.1f} |", flush=True)
    if "D" in which:
        pol = {"CURRENT (greedy+FIFO+HOL)": ("current", {})}
        ecols = ["eta_field", "ttd_mean", "eta_err", "eta_err_p90"]
        run_grid(Scenario(), [0.5, 0.95], seeds, pol, cols=ecols, title="D1: ETA field vs actual delivery, no prep, road=1.0")
        run_grid(Scenario(prep_lo=5, prep_hi=15, road=1.35), [0.5, 0.95], seeds, pol, cols=ecols,
                 title="D2: ETA field vs actual delivery, prep U(5,15), actual road factor 1.35")


if __name__ == "__main__":
    main()
