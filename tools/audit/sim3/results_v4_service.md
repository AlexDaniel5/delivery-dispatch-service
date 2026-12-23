# v4 study, part 2: the service's `planned` policy in simulation

**Simulation results**, not measurements of the live service. Workloads are synthetic and every v4
parameter is an assumption (README.md, "v4"). The generated tables are in
`results_v4_service_summary.md` and `results_v4_service_full.md`:

    python -m tools.audit.sim3.study --seeds 10 --workers 10 \
      --strategies production single_cost_2stage batch2_cost_2stage \
                   service_planned service_planned_absolute service_planned_nohold \
      --out-prefix tools/audit/sim3/results_v4_service

That run took 1800 runs (30 scenarios × 6 strategies × 10 seeds) and 1215 s. Every Δ below is paired
by seed against `production` (the service's default `cost` policy), with a 95% t interval; `*`
means the interval excludes 0. The header's code hash changed during the run because
`app/dispatch.py` was edited: the simulation does not import that file. It reads `app/planner.py`,
`app/routing.py` and `app/config.py`, and none of them changed.

## What is simulated

`service_planned` (`service_strategy.py`) is the service's `DISPATCH_DISPATCH_POLICY=planned`, not
the research two-stage planner:

- **Decision function:** the same one, `app.planner.plan_commitments`, with the service's default
  settings read from `app.config.Settings`.
- **Triggers:** the same as the service. A pass runs when an order is created, a local pass when a
  courier is freed, and a full pass every sweep (10 s).
- **Candidates and free times:** the same as the service. Candidates are the k nearest idle couriers
  plus the k nearest busy ones, plus the incumbent. A busy courier's free time comes from
  `app.planner.estimate_free`.
- **Capacity:** 1. Tentative plans are kept in the strategy, as the service keeps them in
  `orders.planned_courier_id`; only a commitment reaches a courier.

**Service equals model, given the same state.** `tests/test_planned_crosscheck.py` writes 40 random
fleet states to SQLite and PostgreSQL and runs one real service pass on each. Every pass matches
`plan_commitments` evaluated on the same state.

**What that check does not cover:** traffic, travel-time noise, courier behaviour and the time
between events. In the service these come from the real world; in the simulator they come from the
model.

## Results

**Variants:**

| strategy | starvation guard |
| --- | --- |
| `service_planned` | the shipped default: after an order has been *ready* for 20 min, each further minute earns 3 min of selection credit over newer orders |
| `service_planned_absolute` | every order past the hold goes before all others |
| `service_planned_nohold` | no guard |
| `single_cost_2stage`, `batch2_cost_2stage` | the v3 research planners, for reference |

**On-time % (undelivered counts as not on time), Δ points vs production:**

| scenario group | `service_planned` | `_nohold` | `_absolute` |
| --- | --- | --- | --- |
| normal load: `normal`, `v4_low`, geographies, prep variance, slow couriers, incidents, remote supply, `v4_priority` | +5.5 to +10.6* | +5.9 to +10.8* | +3.7 to +7.0* |
| overload: `high`, `spike`, `undersupply`, `v4_very_high`, `v4_spike_*`, `v4_supply_gap` | +14.1 to +19.5* | +24.6 to +34.4* | +2.3 to +6.0 (`spike` n.s.) |
| 30-min promises (`v4_sla30`) | +14.1* | +13.9* | +12.4* |
| loose promises (`v4_sla45_60`, `v4_deadline_mix`) | +3.7*, +4.2* | +3.8*, +4.5* | +2.4*, +3.4* |
| mid-day start, warm / cold | +5.1*, +3.1* | +5.0*, +3.1* | +4.3*, +2.9* |
| parcels: `v4_parcel_sameday`, `parcel` | **−1.8 ±1.7\***, −1.3 (n.s.) | +1.1 (n.s.), +3.7* | +0.2 (n.s.), +3.1* |

**Tally:**

- `service_planned` is significantly better in 28 of 30 scenarios and worse in 1 (`v4_parcel_sameday`).
- `_nohold` is better in 29 of 30 and worse in none.

**The price of on-time gains is the tail.** Each figure is a Δ against production.

| | `service_planned` | `_nohold` |
| --- | --- | --- |
| longest wait until a courier heads to the pickup (significant cells) | +13 to +77 min* | +23 to +109 min* |
| P95 click-to-door: `high`, `spike`, `undersupply`, `sprawl`, `messy`, `v4_supply_gap`, `v4_priority_high` | +8 to +22 min* | +39 to +68 min* |
| P95 click-to-door, `v4_very_high` (9 of 10 seeds infinite, no interval) | +40 | +123 |

At normal load, P95 for both variants is within the interval of production or better
(`v4_geo_corridor` −7.5*, `v4_prep_lowvar` −5.5*). Exception: high prep variance (+13.5* and +16.0*).

**Interpretation.** The cost method serves the cheapest order first, so an order whose promise has
already expired, the most expensive kind, keeps losing its courier to newer orders. The graded guard
gives back part of the unguarded on-time gain (8–17 points under overload) to cut the P95 penalty by
roughly 70–80% in those scenarios.

The absolute guard is worse than both: holding every old order first wastes couriers during
overload. Its on-time gain under load is only +2 to +6, and it leaves more orders undelivered.

**Priorities.** `high` orders gain over production:

- +16.2* points in `v4_priority`;
- +37.4* points in `v4_priority_high`.

Production ignores priority.

## Answer: does the −10 to −27 point late-delivery reduction hold?

**In simulation, for the policy as shipped:** on-time improves by **+3 to +20 points**.

- **Normal load:** +5 to +11.
- **High load and spikes:** +14 to +20.
- **Loose promises and mid-day starts:** +3 to +5.
- **Same-day parcels:** −1.8.

The −10 to −27 range, and up to −34 under overload, holds only for variants that do not protect
waiting orders. Those variants make the longest waits 1.5–2 hours longer than production.

Nothing here is measured on the live service: `tools/audit/bench` measures the real service's pass
time and latency, not punctuality. These numbers become evidence only with an A/B test or a shadow
run on real traffic. The service logs the inputs for that (`orders.estimated_delivery_at`,
`delivered_at`, `deliver_by`) and the metric `dispatch_deliveries_total{outcome}`.

## Choices made from this study

- **`DISPATCH_PLANNED_STARVATION_CREDIT_PER_MINUTE=3`**, with a 20-minute hold.
  - **Why this setting:** it was chosen over no guard and over the absolute guard because it bounds
    the tail. In a 6-seed sweep, credit 1/min behaved like no guard. 3/min was the first value with a
    clear tail effect.
  - **Tuning:** operators who value on-time % over tail latency can lower it. Setting it to 0 gives
    the unguarded behaviour.
- **The commit slack default stays at "commit idle couriers at once".**
  - **Run:** 6 seeds over `normal`, `high`, `spike`, `v4_sla30` and `v4_prep_highvar`, comparing a
    3-minute slack (`service_planned_slack3`) with the default.
  - **On-time %:** within 1.6 points of the default everywhere.
  - **P95:** worse with high prep variance, +27.4* against +14.6*. Holding an idle courier for food
    that is late anyway does not pay.
  - **To re-run:** `--strategies production service_planned service_planned_slack3`.
- **No new mode for parcels.** The planned policy brings no benefit on same-day parcel workloads
  (−1.8 points). For a parcel-only deployment, the `cost` policy is the better default.
