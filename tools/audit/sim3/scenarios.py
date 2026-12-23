"""Named scenarios for the v3 simulator.

Load levels are calibrated against the current production policy: "normal"
loads are ones it handles, "high" loads are beyond what one-order-at-a-time
dispatch sustains, which is where batching has something to offer.
"""

from __future__ import annotations

from dataclasses import replace

from tools.audit.sim3.workload import City, OrderClass, Scenario, Spike, SupplyGap

_METRO = City("metro", (0.0, 0.0), 7.0, orders_per_hour_peak=110, couriers_peak=50)

LUNCH_TRAFFIC = (
    (1.0,) * 7
    + (1.15, 1.3, 1.15, 1.05, 1.2, 1.3, 1.25, 1.1)
    + (1.0,) * 2
    + (
        1.2,
        1.35,
        1.3,
        1.15,
        1.05,
        1.0,
        1.0,
    )
)

SCENARIOS: dict[str, Scenario] = {
    # One city, lunch peak, supply that copes with single-order dispatch.
    "normal": Scenario("normal", (_METRO,)),
    # Same city, ~27% more demand: around what single-order dispatch sustains.
    "high": Scenario("high", (replace(_METRO, orders_per_hour_peak=140),)),
    # Normal demand with a 30-minute surge (x2) at 12:15, e.g. weather.
    "spike": Scenario(
        "spike", (_METRO,), spikes=(Spike(12 * 60 + 15, 30, 2.0),)
    ),
    # Couriers log in for only 75% of what demand needs.
    "undersupply": Scenario("undersupply", (_METRO,), supply_ratio=0.75),
    # Low-density sprawl: wide area, merchants spread out.
    "sprawl": Scenario(
        "sprawl",
        (City("sprawl", (0.0, 0.0), 12.0, n_merchants=150, hotspot_share=0.3,
              orders_per_hour_peak=90, couriers_peak=45),),
        drop_median_km=3.5,
    ),
    # Parcels: no prep time, longer promise.
    "parcel": Scenario(
        "parcel", (replace(_METRO, orders_per_hour_peak=150),), prep_median_min=0.0, sla_min=90.0
    ),
    # Messy reality: traffic, noisy travel, disconnects, more failed deliveries.
    "messy": Scenario(
        "messy",
        (_METRO,),
        traffic_profile=LUNCH_TRAFFIC,
        travel_noise_sigma=0.3,
        disconnects_per_courier_hour=0.3,
        failed_delivery_rate=0.05,
        prep_estimate_sigma=0.4,
    ),
    # Fleet scale: three cities, ~600 couriers at peak.
    "scale": Scenario(
        "scale",
        (
            City("a", (0.0, 0.0), 10.0, n_merchants=400, n_hotspots=8,
                 orders_per_hour_peak=700, couriers_peak=300),
            City("b", (40.0, 0.0), 8.0, n_merchants=250, n_hotspots=6,
                 orders_per_hour_peak=450, couriers_peak=200),
            City("c", (0.0, 40.0), 6.0, n_merchants=120, n_hotspots=3,
                 orders_per_hour_peak=220, couriers_peak=100),
        ),
        end=13 * 60.0,
    ),
}  # fmt: skip


# ---------------------------------------------------------------------------
# v4 study scenarios. Each varies one aspect of a v3 base scenario (usually
# "normal": metro, 110 orders/h and 50 couriers at peak, 11:00-14:00) so its
# effect can be read against that base; "v4_combined" stacks several. The
# v3 scenarios above are unchanged. Every number is an assumption chosen to
# make the stress visible, not a calibrated value (README.md, "v4 scenarios").
_T = 12 * 60.0  # 12:00
_NORMAL = SCENARIOS["normal"]


def _v(name: str, base: Scenario = _NORMAL, **kw: object) -> Scenario:
    return replace(base, name=name, **kw)  # type: ignore[arg-type]


_POLY_HOTSPOTS = ((4.2, 0.0), (1.3, 4.0), (-3.4, 2.5), (-3.4, -2.5), (1.3, -4.0))

SCENARIOS_V4: dict[str, Scenario] = {
    # -- volume ------------------------------------------------------------
    # Half the demand and half the couriers of "normal".
    "v4_low": _v("v4_low", cities=(replace(_METRO, orders_per_hour_peak=55, couriers_peak=25),)),
    # 50% more demand than "normal" with the same couriers (overload).
    "v4_very_high": _v(
        "v4_very_high", cities=(replace(_METRO, orders_per_hour_peak=165),)
    ),
    # -- geography (suburban sprawl: the v3 "sprawl" scenario) ---------------
    # One dense centre: 90% of merchants within ~1 km of the middle.
    "v4_geo_centre": _v(
        "v4_geo_centre",
        cities=(replace(_METRO, hotspots=((0.0, 0.0),), hotspot_share=0.9,
                        hotspot_sigma_km=1.0),),
    ),
    # Polycentric: five districts on a 4.2 km ring, no dominant centre.
    "v4_geo_polycentric": _v(
        "v4_geo_polycentric",
        cities=(replace(_METRO, hotspots=_POLY_HOTSPOTS, hotspot_share=0.85,
                        hotspot_sigma_km=0.7),),
    ),
    # Linear corridor / coastal city: a 28 x 4 km strip, districts along it.
    "v4_geo_corridor": _v(
        "v4_geo_corridor",
        cities=(replace(_METRO, shape="rect", half_extent_km=(14.0, 2.0),
                        hotspots=((-9.0, 0.0), (-3.0, 0.0), (3.0, 0.0), (9.0, 0.0))),),
    ),
    # -- demand spikes (the v3 "spike" is x2 for 30 min city-wide) -----------
    # Sharp: x3 for 20 minutes city-wide.
    "v4_spike_sharp": _v("v4_spike_sharp", spikes=(Spike(_T + 15, 20, 3.0),)),
    # Local: x2.5 for 30 minutes, the extra orders all from one district.
    "v4_spike_local": _v("v4_spike_local", spikes=(Spike(_T + 15, 30, 2.5, hotspot=0),)),
    # -- uneven courier availability (v3 "undersupply": 75% supply) ---------
    # 80% of shifts start at a depot/suburb 6 km east of the centre.
    "v4_supply_remote": _v(
        "v4_supply_remote", courier_origin=(6.0, 0.0, 1.0), courier_origin_share=0.8
    ),
    # Supply halves for 45 minutes at the lunch peak (shift change, rain).
    "v4_supply_gap": _v("v4_supply_gap", supply_gaps=(SupplyGap(_T, 45, 0.5),)),
    # -- deadlines -----------------------------------------------------------
    "v4_sla30": _v("v4_sla30", sla_min=30.0),  # tight food promise
    "v4_sla45_60": _v("v4_sla45_60", sla_range=(45.0, 60.0)),  # loose, varied
    # Parcels with same-day windows: no prep, 2-6 h promises, more volume.
    "v4_parcel_sameday": _v(
        "v4_parcel_sameday",
        base=SCENARIOS["parcel"],
        sla_range=(120.0, 360.0),
    ),
    # A mixed platform: tight food, standard food, parcels.
    "v4_deadline_mix": _v(
        "v4_deadline_mix",
        order_mix=(
            OrderClass("food_tight", 0.4, (25.0, 35.0)),
            OrderClass("food", 0.3, (45.0, 60.0)),
            OrderClass("parcel", 0.3, (120.0, 240.0), prep=False),
        ),
    ),
    # -- preparation time ----------------------------------------------------
    "v4_prep_lowvar": _v("v4_prep_lowvar", prep_sigma=0.15, prep_estimate_sigma=0.1),
    "v4_prep_highvar": _v("v4_prep_highvar", prep_sigma=0.8, prep_estimate_sigma=0.5),
    # Restaurants are optimistic: food is ready ~1.4x later than estimated.
    "v4_prep_optimistic": _v("v4_prep_optimistic", prep_estimate_bias=0.7),
    # -- delayed couriers ----------------------------------------------------
    # A quarter of couriers are 1.6x slower than the planner believes.
    "v4_slow_couriers": _v("v4_slow_couriers", slow_courier_share=0.25,
                           slow_courier_factor=1.6),
    # Incidents stall a courier's current leg for 5-20 min, 0.3 per hour.
    "v4_incidents": _v("v4_incidents", incidents_per_courier_hour=0.3),
    # -- warm start ------------------------------------------------------------
    # Start at 12:00 mid-peak, no lead-in; 60% of couriers already hold an
    # order. Orders created before 12:20 are not measured. "cold" is the same
    # without the carried orders (shows the start-up bias warm start removes).
    "v4_midday_warm": _v("v4_midday_warm", start=_T, end=_T + 120, lead_in=0.0, warmup=20.0,
                         warm_share=0.6, cities=(replace(_METRO, orders_per_hour_peak=130),)),
    "v4_midday_cold": _v("v4_midday_cold", start=_T, end=_T + 120, lead_in=0.0, warmup=20.0,
                         cities=(replace(_METRO, orders_per_hour_peak=130),)),
    # -- priority --------------------------------------------------------------
    # 20% of orders are high priority (OrderSpec.weight 3).
    "v4_priority": _v("v4_priority", priority_share=0.2),
    "v4_priority_high": _v("v4_priority_high", base=SCENARIOS["high"], priority_share=0.2),
    # -- a bad day: several stresses at once --------------------------------
    "v4_combined": _v(
        "v4_combined",
        base=SCENARIOS["high"],
        traffic_profile=LUNCH_TRAFFIC,
        travel_noise_sigma=0.25,
        prep_sigma=0.6,
        prep_estimate_sigma=0.4,
        prep_estimate_bias=0.8,
        slow_courier_share=0.2,
        incidents_per_courier_hour=0.15,
        priority_share=0.2,
        order_mix=(
            OrderClass("food_tight", 0.4, (25.0, 35.0)),
            OrderClass("food", 0.4, (45.0, 60.0)),
            OrderClass("parcel", 0.2, (120.0, 240.0), prep=False),
        ),
    ),
}  # fmt: skip

# The v4 study: the v3 scenarios as references, then the v4 variants.
STUDY_V4 = (
    "normal", "high", "spike", "undersupply", "sprawl", "parcel", "messy",
    *SCENARIOS_V4,
)  # fmt: skip

ALL_SCENARIOS: dict[str, Scenario] = {**SCENARIOS, **SCENARIOS_V4}
