# Simulator v4 results: does two-stage commitment hold under diverse conditions?

**These are simulation results.** They describe the model in `README.md`,
whose workloads are synthetic and whose parameters are assumptions (see "v4
scenarios" there). They are not measurements of the live service. The
strategies call the real planning code (`app.dispatch_policy`, `app.planner`,
`app.routing`), but the world around them is simulated.

* Command: `python -m tools.audit.sim3.study --seeds 10 --workers 10 --json <scratch>/study_v4_runs.json`
  (30 scenarios x 6 strategies x 10 seeds = 1800 runs, 458 s wall clock on 10 processes).
* Code: HEAD 156332e plus the uncommitted tree. `git diff app | sha256sum` =
  `a9e93b793f438990f3e197f2fe26f665492825d9bad089b59e1715c087941569`, the
  same before launch (01:07) and after the run (the generated header records
  the hash at finish; the runner now records both).
* Generated tables: [`results_v4_summary.md`](results_v4_summary.md)
  (paired differences vs production for the headline metrics, the tally, the
  priority split) and [`results_v4_full.md`](results_v4_full.md) (every metric,
  every scenario). The tables below come from those runs.
* `service_planned` did not exist yet and was skipped. To include it:
  `python -m tools.audit.sim3.study --seeds 10 --strategies production single_cost_2stage batch2_cost_2stage service_planned`.
* Δ = strategy - production, paired by seed. ± is the 95% CI half-width
  (t, df = 9). `*` means the interval excludes 0.

## 1. Headline

1. **The on-time gain of two-stage commitment holds in every scenario.**
   `batch2_cost_2stage` and `batch2_cost_2stage_fair` improve on-time % (an
   undelivered order counts as not on time) significantly in all 30
   scenarios, and `single_cost_2stage` in 29 of 30. No two-stage variant is
   significantly worse than production on on-time % anywhere. The gain is
   +3.6 to +33 points.
2. **It scales with scarcity.** The gain is largest when couriers are short
   or demand jumps: +23 to +33 points in `high`, `undersupply`, `spike`,
   `v4_very_high`, `v4_spike_sharp`, `v4_spike_local`, `v4_supply_gap`,
   `v4_priority_high`. It is +6 to +15 points at normal load, whatever the
   geography, prep-time variance or bias, slow couriers or incidents.
3. **It shrinks where promises are loose.** In `v4_parcel_sameday` (2-6 h
   promises), production is already 96% on time. `batch2_cost_2stage` adds
   +3.6 ±2.7, and `single_cost_2stage` adds +0.6 ±1.0, which is not
   significant. The remaining batching benefit there is distance: -1.3 km per
   delivery and a P95 time to pickup start 37 min shorter. The gain is also
   smaller (+6 to +9 points) with loose or mixed promises (`v4_sla45_60`,
   `v4_deadline_mix`), at mid-day start (`v4_midday_*`), and with couriers
   starting far from demand (`v4_supply_remote`: batch2 +7.6 ±4.9).
4. **Negative result: the worst-off orders wait longer.** Two-stage planning
   lowers the *share* of orders that wait more than 40 min for a courier
   (significantly, under load), but the *single longest wait* until a
   courier heads to the pickup (`wait_start_max`) is significantly longer
   in 12 of the 30 scenarios with `batch2_cost_2stage` (shorter in 2, both
   parcel), 13 with `_fair`, and 18 with `single_cost_2stage`. Examples for
   batch2: +31 min in
   `high`, +52 in `spike`, +33 in `v4_supply_gap`, +48 in
   `v4_supply_remote`, +26 in `v4_sla30`. Re-planning tentative orders every
   tick can keep pushing an unattractive order back. Production's age credit
   (`alpha`) bounds this better.
5. **Negative result: `single_cost_2stage` (capacity 1, the service's
   current one-order-per-courier model) starves a tail of orders under
   load.** Its P95 time from creation until a courier heads to the pickup
   (`tts_p95`) is +20 to +60 min worse than production in `high`, `spike`,
   `undersupply`, `sprawl`, `messy`, `v4_very_high`, `v4_spike_*`,
   `v4_supply_gap` and `v4_priority_high` (table in section 3).
   `batch2_cost_2stage` does not have this problem (its `tts_p95` is neutral
   or better except in `v4_spike_local`). A capacity-1 decision function
   modelled on `single_cost_2stage` needs an explicit anti-starvation rule
   (an age-based priority or a maximum wait before forced commitment), and
   that rule has to be measured with `tts_p95` and `wait_start_max`, not
   only on-time %.
6. **Priority weights work, but only in planners that read them.** With 20%
   of orders at weight 3, production (which ignores weights) serves high and
   normal orders alike, with a high minus normal gap of -5.7 to +0.2 points.
   Under high load the two-stage planners put high-priority orders 15-20
   points ahead of normal ones (`v4_priority_high`: 94.3 vs 74.7 % for
   `single_cost_2stage`, 90.5 vs 75.7 for `batch2_cost_2stage`), and
   high-priority on-time is +35 to +39 points over production. At normal
   load the gap is small (+2 to +5) because almost everything is on time.
   Overall on-time in `v4_priority_high` is 1-2 points below `high` (the
   same orders, all at weight 1): 78.5 vs 79.4 for batch2, 78.4 vs 80.5 for
   single. That comparison was not tested for significance.
7. **Fairness cost confirmed. The fairness penalty halves it.** Gini of
   per-courier deliveries per hour rises by +0.01 to +0.09 with
   `batch2_cost_2stage` (significant in 29 of 30). `_fair` (weight 3) roughly
   halves the increase (+0.00 to +0.05, significant in 18 of 30). Its mean
   on-time differs from `batch2_cost_2stage` by -2.7 to +2.3 points
   depending on the scenario.
8. **Commitment timing matters more than the cost function, again.**
   `single_cost` uses the same cost function as `single_cost_2stage` but
   commits immediately. It is significantly *worse* than production in 8
   scenarios and better in only 5. `batch2_cost_reassign` is better in 22 and
   never worse on on-time %, but it leaves significantly more orders
   undelivered under load (`spike` +1.9, `undersupply` +1.2, `messy` +1.5,
   `v4_spike_local` +2.7, `v4_very_high` +2.4 points).
9. **Plan churn and planning cost.** Two-stage strategies change an order's
   tentative courier 0.4-4.3 times on average (production: 0.02-0.16). That
   is invisible to couriers in this model, but it matters if tentative plans
   are ever shown. Plan time p99 is 9-221 ms at 50 couriers. It is highest
   in overload and spikes, where the waiting set is largest.

## 2. On-time % (undelivered = not on time): production level and Δ vs production

| scenario | production on-time % | single_cost_2stage | batch2_cost_2stage | batch2_cost_2stage_fair | batch2_cost_reassign | single_cost |
|---|---|---|---|---|---|---|
| normal | 79.4 | +11.4 ±3.2* | +12.6 ±3.7* | +11.7 ±2.8* | +10.6 ±3.3* | -1.3 ±3.2 |
| high | 55.1 | +25.4 ±4.2* | +24.3 ±4.9* | +23.2 ±4.8* | +6.4 ±5.1* | +1.5 ±3.5 |
| spike | 51.2 | +26.5 ±4.4* | +23.5 ±5.0* | +24.4 ±4.0* | +1.6 ±2.6 | +8.2 ±4.2* |
| undersupply | 50.3 | +27.2 ±4.3* | +25.3 ±4.3* | +24.9 ±4.5* | +0.9 ±4.3 | +1.2 ±5.3 |
| sprawl | 44.6 | +17.0 ±3.0* | +16.1 ±2.6* | +15.0 ±2.0* | -1.7 ±4.5 | -9.3 ±3.8* |
| parcel | 91.9 | +3.2 ±3.0* | +7.9 ±5.5* | +7.9 ±5.5* | +6.3 ±4.3* | -8.3 ±2.2* |
| messy | 41.9 | +21.2 ±4.4* | +17.9 ±4.8* | +17.2 ±5.8* | -0.1 ±4.3 | +0.7 ±6.0 |
| v4_low | 71.5 | +14.2 ±3.0* | +14.8 ±2.9* | +15.6 ±4.3* | +11.5 ±5.3* | -2.8 ±6.9 |
| v4_very_high | 37.5 | +33.4 ±5.5* | +32.1 ±4.6* | +31.4 ±3.9* | +2.0 ±2.4 | +8.1 ±5.0* |
| v4_geo_centre | 80.3 | +9.1 ±2.8* | +9.0 ±2.9* | +7.9 ±2.9* | +6.2 ±2.2* | -4.9 ±3.1* |
| v4_geo_polycentric | 79.0 | +11.4 ±2.6* | +13.3 ±2.6* | +12.8 ±2.8* | +11.4 ±2.7* | -2.1 ±4.2 |
| v4_geo_corridor | 82.8 | +10.3 ±2.6* | +11.2 ±4.8* | +12.1 ±3.8* | +9.5 ±4.6* | -0.7 ±5.7 |
| v4_spike_sharp | 43.6 | +30.2 ±4.3* | +28.8 ±4.5* | +30.0 ±4.0* | +6.4 ±4.0* | +13.0 ±4.7* |
| v4_spike_local | 43.3 | +27.4 ±2.6* | +26.4 ±3.9* | +25.4 ±2.7* | -0.1 ±2.4 | +11.0 ±3.0* |
| v4_supply_remote | 72.3 | +11.9 ±5.3* | +7.6 ±4.9* | +9.9 ±5.1* | -3.6 ±6.9 | -14.6 ±5.8* |
| v4_supply_gap | 56.7 | +23.3 ±7.0* | +24.0 ±6.5* | +24.2 ±5.5* | -2.5 ±8.7 | +2.4 ±8.2 |
| v4_sla30 | 36.8 | +16.1 ±3.5* | +14.2 ±2.0* | +14.6 ±2.7* | +5.2 ±3.7* | -0.8 ±6.0 |
| v4_sla45_60 | 89.0 | +6.3 ±2.5* | +7.8 ±3.0* | +7.9 ±2.7* | +7.4 ±2.9* | -2.2 ±2.2* |
| v4_parcel_sameday | 96.4 | +0.6 ±1.0 | +3.6 ±2.7* | +3.6 ±2.7* | +2.8 ±1.9* | -8.0 ±1.9* |
| v4_deadline_mix | 72.4 | +6.2 ±2.1* | +7.2 ±1.7* | +6.9 ±1.4* | +6.3 ±2.1* | -0.7 ±3.2 |
| v4_prep_lowvar | 83.7 | +9.5 ±2.2* | +10.6 ±2.4* | +10.6 ±2.4* | +9.4 ±2.4* | +0.9 ±5.3 |
| v4_prep_highvar | 67.6 | +12.8 ±4.0* | +12.0 ±3.5* | +13.3 ±3.7* | +5.7 ±4.0* | -6.4 ±5.4* |
| v4_prep_optimistic | 79.4 | +10.9 ±3.3* | +11.3 ±3.9* | +12.3 ±3.3* | +10.6 ±3.1* | +0.4 ±1.8 |
| v4_slow_couriers | 68.8 | +12.5 ±3.8* | +12.4 ±2.1* | +9.7 ±3.9* | +6.3 ±2.9* | -5.3 ±5.3 |
| v4_incidents | 67.6 | +12.2 ±5.7* | +14.2 ±5.4* | +13.9 ±5.0* | +9.7 ±4.0* | -3.9 ±5.4 |
| v4_midday_warm | 84.0 | +7.8 ±3.4* | +8.7 ±3.2* | +7.5 ±3.2* | +8.5 ±3.9* | -14.1 ±10.5* |
| v4_midday_cold | 86.8 | +6.6 ±2.1* | +7.0 ±2.7* | +6.0 ±2.9* | +6.2 ±2.0* | -1.4 ±6.7 |
| v4_priority | 79.4 | +10.3 ±2.9* | +11.1 ±3.2* | +10.4 ±3.1* | +11.1 ±3.1* | -1.2 ±3.4 |
| v4_priority_high | 55.1 | +23.4 ±3.9* | +23.4 ±3.1* | +20.9 ±4.3* | +6.6 ±4.9* | +0.5 ±3.7 |
| v4_combined | 27.8 | +22.3 ±2.0* | +19.9 ±2.3* | +17.5 ±3.1* | +4.0 ±2.0* | +4.9 ±2.4* |

Both on-time conventions are in `results_v4_summary.md`: "late % of
delivered" (the v3 convention) moves the same way. In the load scenarios
production also leaves 2-23% of orders undelivered, and two-stage cuts that
by 2-9 points (`batch2_cost_2stage`: significant in `high`, `spike`,
`undersupply`, `parcel`, `v4_parcel_sameday`, `v4_combined`, `v4_spike_*`,
`v4_very_high`, `v4_priority_high`).

## 3. Where it gets worse: P95 time until a courier heads to the pickup (`tts_p95`, min)

| scenario | production tts_p95 | single_cost_2stage | batch2_cost_2stage | batch2_cost_2stage_fair |
|---|---|---|---|---|
| normal | 23.7 | -4.4 ±3.9* | -5.3 ±4.5* | -4.9 ±3.5* |
| high | 58.6 | +22.3 ±17.1* | -12.4 ±13.3 | -14.7 ±11.9* |
| spike | 69.1 | +51.6 ±10.9* | -2.2 ±9.9 | -5.7 ±8.5 |
| undersupply | 71.2 | +39.9 ±20.3* | -11.0 ±9.1* | -10.1 ±10.5 |
| sprawl | 61.6 | +20.1 ±16.3* | +4.7 ±14.5 | +4.3 ±12.9 |
| parcel | 64.8 | -1.1 ±5.6 | -37.0 ±10.9* | -37.2 ±11.5* |
| messy | 63.4 | +31.4 ±11.0* | +2.3 ±9.4 | +3.0 ±10.3 |
| v4_low | 28.1 | +2.0 ±8.8 | -4.6 ±5.8 | -4.2 ±4.8 |
| v4_very_high | inf | +47.4 ±16.7* (5 inf) | -13.5 ±15.9 (5 inf) | -7.1 ±4.9* (5 inf) |
| v4_geo_centre | 23.3 | -0.2 ±4.5 | -6.0 ±4.6* | -4.9 ±3.9* |
| v4_geo_polycentric | 24.3 | -3.5 ±2.7* | -6.0 ±2.7* | -6.1 ±2.4* |
| v4_geo_corridor | 24.0 | -5.2 ±2.7* | -4.5 ±4.8 | -5.7 ±4.3* |
| v4_spike_sharp | 82.3 | +55.2 ±11.7* | +1.9 ±12.2 | -2.8 ±13.6 |
| v4_spike_local | inf | +59.6 ±11.4* (3 inf) | +18.3 ±16.7* (3 inf) | +20.2 ±21.1 (3 inf) |
| v4_supply_remote | 28.4 | +4.9 ±13.2 | +3.1 ±7.1 | -0.7 ±5.4 |
| v4_supply_gap | 36.0 | +24.9 ±18.2* | +0.4 ±5.4 | -0.2 ±4.8 |
| v4_sla30 | 23.7 | -1.1 ±3.8 | -0.8 ±4.4 | +0.4 ±4.0 |
| v4_sla45_60 | 23.7 | -3.7 ±3.0* | -5.7 ±4.8* | -5.5 ±4.1* |
| v4_parcel_sameday | 64.8 | +0.2 ±2.4 | -37.0 ±11.0* | -37.8 ±12.1* |
| v4_deadline_mix | 22.2 | -3.8 ±2.7* | -4.4 ±3.4* | -5.2 ±2.6* |
| v4_prep_lowvar | 21.3 | -4.4 ±3.8* | -6.0 ±4.7* | -5.8 ±4.3* |
| v4_prep_highvar | 36.3 | -1.8 ±6.1 | -5.9 ±5.2* | -7.1 ±4.0* |
| v4_prep_optimistic | 23.7 | -4.2 ±3.7* | -5.8 ±4.5* | -6.1 ±4.4* |
| v4_slow_couriers | 34.4 | -3.7 ±6.5 | -7.6 ±4.5* | -8.0 ±6.6* |
| v4_incidents | 32.8 | -1.7 ±5.5 | -7.2 ±7.1* | -4.9 ±6.7 |
| v4_midday_warm | 19.5 | -0.6 ±1.8 | -1.3 ±1.8 | -0.4 ±2.0 |
| v4_midday_cold | 16.2 | +0.1 ±1.6 | +0.3 ±1.8 | +0.6 ±1.3 |
| v4_priority | 23.7 | -1.9 ±2.7 | -5.0 ±4.2* | -4.1 ±4.4 |
| v4_priority_high | 58.6 | +42.9 ±20.6* | -13.1 ±12.1* | -6.6 ±11.9 |
| v4_combined | inf | n/a (10 inf) | n/a (10 inf) | n/a (10 inf) |

`wait_start_max` (the single longest such wait) is in
`results_v4_summary.md`. `(k inf)` marks seeds left out because an order
never got a courier in one of the two runs. Those are the overload cases,
where production leaves more orders undelivered.

## 4. Scenario-by-scenario reading

* **Volume.** The gain grows with load: `v4_low` +15, `normal` +13, `high`
  +24, `v4_very_high` +32 (batch2). At low volume there is still a gain
  because production commits the nearest idle courier without looking at
  deadlines.
* **Geography.** Dense centre +9, polycentric +13, corridor +11, sprawl +16.
  The geography changes the size of the gain, never its sign.
* **Spikes.** City-wide x3 (+29) and a district surge (+26) give the
  largest gains, and also the worst tails (section 3).
* **Uneven supply.** A 45-min supply halving gives +24. Couriers starting 6
  km from demand give the smallest normal-load gain for batch2 (+7.6 ±4.9),
  with the longest-wait penalty largest there (+48 min).
* **Deadlines.** Tight 30-min promises give +14 to +16, though production is
  only 37% on time and two-stage reaches about 51-53%. Loose or mixed
  promises give +6 to +8. Same-day parcels give about 0 to +4 (section 1.3).
* **Prep time.** Low variance +10.6, high variance +12, optimistic estimates
  (food ready 1.4x later than estimated) +11. The gain is insensitive to
  estimate quality in this model. Production does not use ready estimates.
* **Delayed couriers.** Hidden slowness +12.4 and incidents +14 are about
  the same as `normal` (+12.6). The planner was not told about either.
* **Warm start.** Starting mid-peak with 60% of couriers already carrying
  an order lowers production's on-time from 86.8 (cold) to 84.0, so a cold
  start flatters every strategy. The two-stage gain is similar either way
  (+8.7 warm, +7.0 cold).
* **Combined bad day.** Production is 28% on time with 23% undelivered. Two-stage
  adds +18 to +22 on-time and cuts undelivered by 8-9 points. The longest
  waits are infinite for every strategy in some seeds.

## 5. What this does and does not show

* It shows that, in this model, delaying commitment and re-planning
  tentative pickups beats immediate nearest-courier dispatch on on-time %
  across a wide range of conditions, with no on-time reversal found.
* It does not show that the live service would gain the same. Absolute
  levels depend on assumed parameters (none calibrated). The planner here
  knows true courier speeds except in `v4_slow_couriers` and
  `v4_incidents`. Couriers never reject or see tentative plans.
* The tail-wait and fairness costs are real effects of the planners in this
  model, and a service implementation should be measured on them:
  `tts_p95`, `wait_start_max`, `starved*_pct`, `gini_rate`.
* 10 seeds and about 140-440 measured orders per run. Differences under
  about 3 points of on-time are often inside the CI.
* The v3 metric `reassigned` reads 0 for `_2stage` strategies.
  `RoutePlanner._plan` compares the order's courier with the incumbent
  before `World.assign` has set it, so tentative moves are never counted.
  This is a metric bug, not a decision bug. It was left unchanged so v3
  numbers stay comparable. The v4 `plan_changes` counts these moves.

## 6. Mutation check of the v4 tests

Each new test was checked by breaking the mechanism it protects, running the
test (it must fail), and restoring the file. Restoration was verified
byte-for-byte against a saved copy. Harness:
`<scratch>/simstudy/mutate.py` (not kept in the tree; the list below is the
record).

| # | mutation | protecting test | result |
|---|---|---|---|
| M1 | lead_in default 30->25 | `v3_workloads_are_unchanged` | KILLED |
| M2 | sla range drawn from order stream | `variants_keep` | KILLED |
| M3 | priority drawn from order stream | `variants_keep` | KILLED |
| M4 | unseeded priority stream | `v4_workloads_are_deterministic` | KILLED |
| M5 | corridor not clipped | `geography` | KILLED |
| M6 | explicit hotspots ignored | `geography` | KILLED |
| M7 | local spike not localised | `local_spike` | KILLED |
| M8a | supply gap: no target reduction | `supply_gap` | KILLED |
| M8b | supply gap: no shift truncation | `supply_gap` | KILLED |
| M9 | courier origin ignored | `supply_gap` | KILLED |
| M10 | parcel class keeps prep | `deadline_scenarios` | KILLED |
| M11 | sla_range ignored | `deadline_scenarios` | KILLED |
| M12 | prep bias ignored | `prep_time` | KILLED |
| M13 | slow share ignored | `slow_couriers_and_incidents` | KILLED |
| M14 | incidents not generated | `slow_couriers_and_incidents` | KILLED |
| M15 | engine ignores hidden slowness | `hidden_slowness` | KILLED |
| M16 | planner told hidden slowness | `hidden_slowness` | KILLED |
| M17 | incident does not delay | `incident` | KILLED |
| M18 | incident hits idle couriers | `incident` | KILLED |
| M19 | warm order never started | `warm_start` | KILLED |
| M20 | warm orders created after start | `warm_start` | KILLED |
| M21 | warm picked order not on board | `warm_start` | SURVIVED, then KILLED after the test was strengthened (on-board check at t0) |
| M22 | weight not passed to OrderSpec | `priority_reaches` | KILLED |
| M23 | tentative plans count as commitment | `commitment` | KILLED |
| M24 | per-order plan changes not counted | `commitment` | KILLED |
| M25 | tentative flag ignored | `commitment` | KILLED |
| M26 | on-time over delivered only | `metric_definitions` | KILLED |
| M27 | failed deliveries not excluded | `metric_definitions` | KILLED |
| M28 | never-committed counted as 0 | `metric_definitions` | KILLED |
| M29 | priority split threshold | `metric_definitions` | KILLED |
| M30 | starvation threshold shifted by 10 min | `metric_definitions` | KILLED |
| M31 | study: unpaired seeds | `study_paired` | KILLED |
| M32 | study: wrong df | `study_paired` | KILLED |
| M33 | study: inf not excluded | `study_paired` | KILLED |
| M34 | study: unknown strategy not skipped | `study_runner` | KILLED |
| M35 | study: no launch code hash in header | `study_runner` | KILLED |
| M36 | engine start ignores lead_in | `warm_start, v4_run` | SURVIVED: equivalent mutant (the first event resets the clock; no observable effect) |
| M37 | warm couriers not logged in at t0 (lead_in ignored in shifts) | `warm_start or v3_workloads` | KILLED |
