"""Synthetic but structured workloads for the v3 simulator.

Everything random is drawn here, up front, from seeded generators, so every
strategy sees exactly the same orders, courier shifts, disconnections and
failed deliveries. (Travel-time noise is drawn per leg in the engine from a
per-courier stream, because different strategies drive different legs.)

Coordinates are planar kilometres. Times are minutes since the start of the
simulated day (0 = 00:00); a scenario usually simulates part of a day.

Parameter defaults and their sources are discussed in tools/audit/sim3/README.md.
"""

from __future__ import annotations

import bisect
import math
import random
from dataclasses import dataclass, field, replace

Point = tuple[float, float]


@dataclass(frozen=True)
class City:
    name: str
    center: Point
    radius_km: float  # service area (disc)
    n_merchants: int = 120
    n_hotspots: int = 4  # restaurant clusters
    hotspot_sigma_km: float = 0.8
    hotspot_share: float = 0.7  # rest of merchants uniform in the city
    orders_per_hour_peak: float = 200.0
    couriers_peak: int = 60
    # v4 additions (defaults reproduce v3 workloads exactly).
    # "disc": radius_km around center. "rect": a corridor/coastal strip,
    # half_extent_km = (half width x, half height y) around center.
    shape: str = "disc"
    half_extent_km: tuple[float, float] = (0.0, 0.0)
    # Explicit hotspot positions as offsets from center (None: random).
    hotspots: tuple[Point, ...] | None = None


@dataclass(frozen=True)
class Spike:
    start: float
    duration: float
    multiplier: float
    city: str | None = None  # None: every city
    # v4: the extra demand comes from merchants around this hotspot (index
    # into the city's hotspots), e.g. a stadium or a single busy district.
    hotspot: int | None = None


@dataclass(frozen=True)
class OrderClass:
    """v4: one kind of order in a mixed workload (food, parcel, ...)."""

    name: str
    share: float
    sla_min: tuple[float, float]  # promise drawn uniformly from this range
    prep: bool = True  # False: ready on creation (parcel, retail)


@dataclass(frozen=True)
class SupplyGap:
    """v4: logged-in supply falls to ``factor`` of target for a window.

    Shifts that span the gap's start end there with probability 1 - factor
    (break, rain, shift change), and fewer new shifts start during it."""

    start: float
    duration: float
    factor: float


@dataclass(frozen=True)
class Scenario:
    name: str
    cities: tuple[City, ...]
    start: float = 11 * 60.0
    end: float = 14 * 60.0  # orders stop arriving; the sim drains afterwards
    drain: float = 90.0
    warmup: float = 30.0  # orders created in the first `warmup` minutes are not measured
    # Demand profile: multiplier of orders_per_hour_peak by hour of day.
    demand_profile: tuple[float, ...] = (
        # 0   1    2    3    4    5    6    7    8    9    10   11
        0.05, 0.03, 0.02, 0.02, 0.02, 0.03, 0.08, 0.15, 0.20, 0.25, 0.40, 0.80,
        # 12  13   14   15   16   17   18   19   20   21   22   23
        1.00, 0.85, 0.45, 0.35, 0.40, 0.65, 0.95, 1.00, 0.80, 0.50, 0.30, 0.12,
    )  # fmt: skip
    spikes: tuple[Spike, ...] = ()
    # Courier supply follows demand with this lag-free coverage ratio; shifts
    # are generated so the number logged in tracks demand x supply_ratio.
    supply_ratio: float = 1.0
    shift_hours: tuple[float, float] = (2.0, 5.0)  # uniform shift length
    speed_kmh: float = 18.0  # median courier speed (bike/scooter mix, urban)
    speed_sigma: float = 0.15  # per-courier lognormal speed heterogeneity
    road_factor: float = 1.3  # network distance / straight line
    traffic_profile: tuple[float, ...] = (1.0,) * 24  # travel-time multiplier by hour
    travel_noise_sigma: float = 0.15  # per-leg lognormal multiplicative noise
    prep_median_min: float = 10.0  # 0 for parcels
    prep_sigma: float = 0.45
    prep_estimate_sigma: float = 0.25  # error of the ready-time estimate the planner sees
    drop_median_km: float = 2.5
    drop_sigma: float = 0.5
    drop_max_km: float = 8.0
    sla_min: float = 45.0  # promised click-to-door time
    pickup_service_min: float = 2.0
    dropoff_service_min: float = 2.0
    failed_delivery_rate: float = 0.02
    failed_wait_min: float = 5.0  # courier waits this long at the door before giving up
    disconnects_per_courier_hour: float = 0.05
    disconnect_minutes: tuple[float, float] = (3.0, 20.0)
    assignment_radius_km: float = 8.0
    # ---- v4 additions. Every default reproduces the v3 workload exactly
    # (test_v3_workloads_are_unchanged); new randomness comes from separate
    # seeded streams so a variant scenario keeps the same base orders.
    lead_in: float = 30.0  # couriers log in this long before orders start
    sla_range: tuple[float, float] | None = None  # promise ~ U(range) instead of sla_min
    order_mix: tuple[OrderClass, ...] = ()  # empty: every order is "food" with sla
    prep_estimate_bias: float = 1.0  # estimate = true prep x bias x noise (<1: optimistic)
    priority_share: float = 0.0  # fraction of orders that are high priority
    priority_weight: float = 3.0  # their OrderSpec.weight
    supply_gaps: tuple[SupplyGap, ...] = ()
    # Couriers start shifts here: (dx, dy, radius) offset from the city centre,
    # for this share of shifts (the rest start uniformly in the city).
    courier_origin: tuple[float, float, float] | None = None
    courier_origin_share: float = 1.0
    # Systematically slow couriers: this share travels slow_courier_factor x
    # slower than the planner believes (unless slow_courier_known).
    slow_courier_share: float = 0.0
    slow_courier_factor: float = 1.5
    slow_courier_known: bool = False
    # Incidents (puncture, police stop, lift broken): the courier's current
    # leg stalls for U(incident_minutes); the planner is not told.
    incidents_per_courier_hour: float = 0.0
    incident_minutes: tuple[float, float] = (5.0, 20.0)
    # Warm start: this share of the couriers logged in when the simulation
    # starts already carry an order (warm_picked_share of them picked up).
    warm_share: float = 0.0
    warm_picked_share: float = 0.5

    def demand_multiplier(self, t: float, city: str) -> float:
        h = int(t // 60) % 24
        frac = (t % 60) / 60
        a, b = self.demand_profile[h], self.demand_profile[(h + 1) % 24]
        m = a + (b - a) * frac
        for s in self.spikes:
            if (s.city is None or s.city == city) and s.start <= t < s.start + s.duration:
                m *= s.multiplier
        return m

    def traffic(self, t: float) -> float:
        return self.traffic_profile[int(t // 60) % 24]


@dataclass(frozen=True)
class OrderGen:
    id: int
    city: str
    created: float
    pickup: Point
    dropoff: Point
    ready: float  # true ready time
    ready_estimate: float  # what the platform believes
    deadline: float
    fails: bool  # nobody home
    kind: str = "food"  # v4: order class name
    weight: float = 1.0  # v4: priority (OrderSpec.weight)


@dataclass(frozen=True)
class ShiftGen:
    courier: int
    city: str
    start: float
    end: float
    pos: Point
    speed_factor: float  # travel-time multiplier (>1 slower)
    disconnects: tuple[tuple[float, float], ...]  # (start, duration)
    # v4: actual travel multiplier the planner doesn't know (1 = none).
    hidden_slow: float = 1.0
    incidents: tuple[tuple[float, float], ...] = ()  # (time, stall minutes)


@dataclass(frozen=True)
class WarmOrder:
    """v4: an order a courier already holds when the simulation starts."""

    order: OrderGen
    courier: int  # ShiftGen.courier
    picked: bool


@dataclass
class Workload:
    scenario: Scenario
    orders: list[OrderGen] = field(default_factory=list)
    shifts: list[ShiftGen] = field(default_factory=list)
    merchants: dict[str, list[Point]] = field(default_factory=dict)
    warm: list[WarmOrder] = field(default_factory=list)
    hotspots: dict[str, list[Point]] = field(default_factory=dict)


def _in_disc(rng: random.Random, center: Point, r: float) -> Point:
    a = rng.uniform(0, 2 * math.pi)
    d = r * math.sqrt(rng.random())
    return (center[0] + d * math.cos(a), center[1] + d * math.sin(a))


def _clip(p: Point, center: Point, r: float) -> Point:
    dx, dy = p[0] - center[0], p[1] - center[1]
    d = math.hypot(dx, dy)
    if d <= r:
        return p
    return (center[0] + dx * r / d, center[1] + dy * r / d)


def _sample_area(rng: random.Random, city: City, scale: float) -> Point:
    """A uniform point in ``scale`` x the city's area (disc: same draws as v3)."""
    if city.shape == "disc":
        return _in_disc(rng, city.center, city.radius_km * scale)
    hx, hy = city.half_extent_km
    return (
        city.center[0] + rng.uniform(-hx, hx) * scale,
        city.center[1] + rng.uniform(-hy, hy) * scale,
    )


def _clip_city(p: Point, city: City) -> Point:
    if city.shape == "disc":
        return _clip(p, city.center, city.radius_km)
    hx, hy = city.half_extent_km
    cx, cy = city.center
    return (min(cx + hx, max(cx - hx, p[0])), min(cy + hy, max(cy - hy, p[1])))


def _in_gap(sc: Scenario, t: float) -> float:
    f = 1.0
    for g in sc.supply_gaps:
        if g.start <= t < g.start + g.duration:
            f *= g.factor
    return f


def generate(sc: Scenario, seed: int) -> Workload:
    wl = Workload(sc)
    rng_m = random.Random(f"merchants-{seed}")
    rng_o = random.Random(f"orders-{seed}")
    rng_c = random.Random(f"couriers-{seed}")
    # v4 streams: drawn only when the feature is on, so v3 scenarios are
    # unchanged and variants of one base scenario share its orders.
    rng_sla = random.Random(f"sla-{seed}")
    rng_mix = random.Random(f"mix-{seed}")
    rng_prio = random.Random(f"priority-{seed}")
    rng_spike = random.Random(f"spike-{seed}")
    rng_gap = random.Random(f"gaps-{seed}")
    rng_slow = random.Random(f"slow-{seed}")
    rng_inc = random.Random(f"incidents-{seed}")
    rng_warm = random.Random(f"warm-{seed}")
    rng_orig = random.Random(f"origin-{seed}")
    oid = 0
    for city in sc.cities:
        if city.hotspots is None:
            hot = [_sample_area(rng_m, city, 0.6) for _ in range(city.n_hotspots)]
        else:
            hot = [(city.center[0] + dx, city.center[1] + dy) for dx, dy in city.hotspots]
        wl.hotspots[city.name] = hot
        merchants: list[Point] = []
        near_hot: dict[int, list[Point]] = {i: [] for i in range(len(hot))}
        for _ in range(city.n_merchants):
            if rng_m.random() < city.hotspot_share:
                hi = rng_m.randrange(len(hot)) if city.hotspots is not None else None
                h = hot[hi] if hi is not None else rng_m.choice(hot)
                p = (
                    rng_m.gauss(h[0], city.hotspot_sigma_km),
                    rng_m.gauss(h[1], city.hotspot_sigma_km),
                )
                m = _clip_city(p, city)
                if hi is None:
                    hi = hot.index(h)
                near_hot[hi].append(m)
                merchants.append(m)
            else:
                merchants.append(_sample_area(rng_m, city, 1.0))
        wl.merchants[city.name] = merchants
        # Zipf-like popularity (a few merchants get much of the demand).
        weights = [1.0 / (k + 1) ** 0.8 for k in range(len(merchants))]
        cum = []
        acc = 0.0
        for w in weights:
            acc += w
            cum.append(acc)

        def draw_order(
            t: float,
            rng: random.Random,
            m: Point | None = None,
            *,
            city: City = city,
            merchants: list[Point] = merchants,
            cum: list[float] = cum,
            acc: float = acc,
        ) -> OrderGen:
            nonlocal oid
            if m is None:
                m = merchants[bisect.bisect_left(cum, rng.random() * acc)]
            dist = min(
                sc.drop_max_km, rng.lognormvariate(math.log(sc.drop_median_km), sc.drop_sigma)
            )
            ang = rng.uniform(0, 2 * math.pi)
            drop = _clip_city((m[0] + dist * math.cos(ang), m[1] + dist * math.sin(ang)), city)
            if sc.prep_median_min > 0:
                prep = rng.lognormvariate(math.log(sc.prep_median_min), sc.prep_sigma)
                est = prep * rng.lognormvariate(0.0, sc.prep_estimate_sigma)
                if sc.prep_estimate_bias != 1.0:
                    est *= sc.prep_estimate_bias
            else:
                prep = est = 0.0
            fails = rng.random() < sc.failed_delivery_rate
            kind = "food"
            sla = rng_sla.uniform(*sc.sla_range) if sc.sla_range is not None else sc.sla_min
            if sc.order_mix:
                x = rng_mix.random() * sum(c.share for c in sc.order_mix)
                cls = sc.order_mix[-1]
                for c in sc.order_mix:
                    if x < c.share:
                        cls = c
                        break
                    x -= c.share
                kind = cls.name
                sla = rng_mix.uniform(*cls.sla_min)
                if not cls.prep:
                    prep = est = 0.0
            weight = 1.0
            if sc.priority_share > 0 and rng_prio.random() < sc.priority_share:
                weight = sc.priority_weight
            o = OrderGen(
                oid, city.name, t, m, drop, t + prep, t + est, t + sla, fails, kind, weight
            )
            oid += 1
            return o

        # Non-homogeneous Poisson arrivals by thinning.
        peak = city.orders_per_hour_peak / 60.0
        max_mult = max(sc.demand_profile) * max([1.0, *(s.multiplier for s in sc.spikes)])
        lam_max = peak * max_mult
        t = sc.start
        while True:
            t += rng_o.expovariate(lam_max)
            if t >= sc.end:
                break
            if rng_o.random() > peak * sc.demand_multiplier(t, city.name) / lam_max:
                continue
            o = draw_order(t, rng_o)
            for sp in sc.spikes:
                if (
                    sp.hotspot is not None
                    and (sp.city is None or sp.city == city.name)
                    and sp.start <= t < sp.start + sp.duration
                    and near_hot[sp.hotspot]
                    and rng_spike.random() < 1.0 - 1.0 / sp.multiplier
                ):
                    # The surge's extra orders come from the hotspot.
                    m = rng_spike.choice(near_hot[sp.hotspot])
                    drop = _clip_city(
                        (m[0] + o.dropoff[0] - o.pickup[0], m[1] + o.dropoff[1] - o.pickup[1]),
                        city,
                    )
                    o = replace(o, pickup=m, dropoff=drop)
                    break
            wl.orders.append(o)

        # Courier shifts: cover demand x supply ratio. Walk the day in 15-min
        # steps and start shifts whenever logged-in supply falls below target.
        cid_base = len(wl.shifts)
        active: list[float] = []  # end times
        step = 15.0
        t = sc.start - sc.lead_in
        first_batch: list[ShiftGen] = []
        while t < sc.end + sc.drain:
            active = [e for e in active if e > t]
            # Target looks ahead an hour: couriers log in for coming demand.
            look = max(sc.demand_multiplier(t + d, city.name) for d in (0.0, 30.0, 60.0))
            target = round(city.couriers_peak * sc.supply_ratio * min(1.0, look) * _in_gap(sc, t))
            # Supply keeps following the demand profile through the drain period:
            # zeroing it when orders stop arriving strands the last orders and
            # shows up as "undelivered" for every strategy (a simulator artifact).
            while len(active) < target:
                length = rng_c.uniform(*sc.shift_hours) * 60
                end = t + length
                speed = rng_c.lognormvariate(0.0, sc.speed_sigma)
                discs: list[tuple[float, float]] = []
                tt = t
                rate = sc.disconnects_per_courier_hour / 60
                while rate > 0:
                    tt += rng_c.expovariate(rate)
                    if tt >= end:
                        break
                    discs.append((tt, rng_c.uniform(*sc.disconnect_minutes)))
                for g in sc.supply_gaps:
                    if t < g.start < end and rng_gap.random() >= g.factor:
                        end = g.start
                        discs = [d for d in discs if d[0] < end]
                pos = _sample_area(rng_c, city, 0.8)
                if sc.courier_origin is not None and rng_orig.random() < sc.courier_origin_share:
                    ox, oy, orad = sc.courier_origin
                    pos = _in_disc(rng_orig, (city.center[0] + ox, city.center[1] + oy), orad)
                    pos = _clip_city(pos, city)
                slow = 1.0
                if sc.slow_courier_share > 0 and rng_slow.random() < sc.slow_courier_share:
                    if sc.slow_courier_known:
                        speed *= sc.slow_courier_factor
                    else:
                        slow = sc.slow_courier_factor
                incidents: list[tuple[float, float]] = []
                irate = sc.incidents_per_courier_hour / 60
                ti = t
                while irate > 0:
                    ti += rng_inc.expovariate(irate)
                    if ti >= end:
                        break
                    incidents.append((ti, rng_inc.uniform(*sc.incident_minutes)))
                sh = ShiftGen(
                    cid_base + len(wl.shifts) - cid_base,
                    city.name,
                    t,
                    end,
                    pos,
                    speed,
                    tuple(discs),
                    slow,
                    tuple(incidents),
                )
                wl.shifts.append(sh)
                if t == sc.start - sc.lead_in:
                    first_batch.append(sh)
                active.append(end)
            t += step

        # Warm start: couriers logged in at the start already hold an order,
        # placed (and created) before the measured period.
        if sc.warm_share > 0:
            t0 = sc.start - sc.lead_in
            for sh in first_batch:
                if rng_warm.random() >= sc.warm_share:
                    continue
                created = t0 - rng_warm.uniform(2.0, 20.0)
                picked = rng_warm.random() < sc.warm_picked_share
                o = draw_order(created, rng_warm)
                if picked:
                    o = replace(o, ready=min(o.ready, t0), ready_estimate=min(o.ready_estimate, t0))
                wl.warm.append(WarmOrder(o, sh.courier, picked))
    wl.orders.sort(key=lambda o: (o.created, o.id))
    return wl
