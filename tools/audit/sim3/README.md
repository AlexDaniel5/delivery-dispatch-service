# Simulator v3: multi-order dispatch in a realistic city

A discrete-event simulator for comparing dispatch strategies, including
multi-stop routes, on workloads that look like a food or parcel delivery
city. Results and conclusions: [`results_v3.md`](results_v3.md), and for the
v4 robustness study [`results_v4.md`](results_v4.md).

v1 and v2 (`tools/audit/sim`) remain the regression harness for the live
service's single-order policies. v3 exists because they can't express the
questions in the phase-2 brief: batching, deadlines, prep times, shifts,
disconnections, failed deliveries, traffic, multiple cities.

```bash
python -m tools.audit.sim3 --list                       # scenarios and strategies
python -m tools.audit.sim3 --scenarios normal high --strategies production batch2_cost_2stage_fair \
    --seeds 5 --workers 8 --out results.md --json results.json
python -m tools.audit.sim3.fairness_sweep               # section 3 of results_v3.md
python -m tools.audit.sim3.study --seeds 10             # v4 study -> results_v4_{summary,full}.md
pytest -q tools/audit/sim3 tests/test_routing.py        # runs in CI
```

## The model

**Workload (`workload.py`)** is generated up front from `(scenario, seed)`,
so every strategy sees the same orders and couriers.

| aspect | model | default |
|---|---|---|
| arrivals | non-homogeneous Poisson, hourly demand profile (lunch and dinner peaks), optional spikes (x multiplier for a window, per city) | 110 orders/h peak (metro) |
| merchants | clustered around hotspots (sigma 0.8 km), Zipf-like popularity | 120 merchants, 70% in 4 hotspots |
| drop-offs | lognormal distance from the merchant, clipped to the city | median 2.5 km, max 8 km |
| prep time | lognormal; the planner sees a noisy *estimate* of the ready time | median 10 min, estimate error sigma 0.25 |
| promise | deadline = created + SLA | 45 min (parcel: 90) |
| couriers | shifts generated so logged-in supply tracks demand x `supply_ratio`; per-courier speed heterogeneity | 18 km/h median, sigma 0.15 |
| travel | straight line x road factor x hourly traffic multiplier x per-leg lognormal noise; the planner sees the expected time | road factor 1.3, noise sigma 0.15 |
| disruptions | disconnects (Poisson per courier-hour, uniform duration; un-picked orders go back to the pool), failed deliveries (courier waits, then the order fails) | 0.05/h, 3-20 min; 2%, 5 min wait |

**Engine (`engine.py`).** Event loop over arrivals, stops, logins and
logouts, disconnects and reconnects, and planning ticks. A courier has a
*committed* stop (`target`) and a plan after it (`route`). Only the plan can
change. Picked-up orders stay with the courier through disconnects. The
engine executes *actual* travel and ready times; strategies plan with
*expected* ones.

**Strategies (`strategies.py`).**

* `production`, `production_a0`: the live service's `app.dispatch_policy.plan`
  (single order per courier, idle couriers only, `alpha` age credit), called
  as the service calls it (`test_production_strategy_calls_the_service_policy`).
* Everything else is `RoutePlanner` over `app.planner.plan_routes` (insertion
  into multi-stop routes from `app.routing`) with:
  * a capacity (`single_` = 1, `batch2_` = 2, `batch3_` = 3);
  * a method (`cost`, `regret`, `matching`, `greedy`);
  * options: `_reassign` (move orders that became late), `_2stage`
    (un-started pickups are tentative and re-planned every tick, with a
    switching penalty), `_fair` (fairness penalty), `_zones*` (partitioned
    planning), `_postpone` (hold orders that would only wait at the
    restaurant).

The pure planning modules, `app/routing.py` and `app/planner.py`, are the code
the service would run. The simulator imports them instead of copying them.

## Metrics (`metrics.py`)

Orders created during the warm-up period are excluded, as are failed
deliveries. Undelivered orders count as infinite delivery time in
percentiles, so a strategy can't improve its p95 by abandoning orders.
`late_pct` is over *delivered* orders. Read it together with
`undelivered_pct`. Courier metrics (`gini_rate`, `rate_p10_p90`,
deliveries per courier-hour) are per *active* hour. Fairness counts couriers
who worked at least an hour.

## What the model leaves out

Real road networks and turn costs; customer cancellations and order edits;
courier acceptance and rejection; batching acceptance by merchants; vehicle
types; parking and building access time (a fixed service time stands in for
them); learned ETAs. The planner knows each courier's true speed factor and
shift end; a real system would estimate them. Tentative (two-stage)
assignments are invisible to couriers here; in a product, how much of a
tentative plan a courier sees is a design decision. Treat absolute numbers
as model outputs and differences between strategies as the evidence.

## Tests (`test_sim3.py`)

Determinism per seed; order conservation and physical ordering (no pickup
before ready, no dropoff before pickup, no order on two couriers); capacity
and shift ends respected; the production strategy calls the service's
policy; the metrics count what they claim (reassignments, undelivered orders
as infinite). Each test was mutation-checked: it fails when the behaviour it
pins is removed.

## v4: scenario diversity, more metrics, study runner

v4 asks whether the v3 two-stage commitment gain survives more varied
conditions. Everything v4 added is off by default: the v3 scenarios generate
byte-identical workloads (`test_v3_workloads_are_unchanged` pins their
fingerprints) and every v3 metric is unchanged, so `results_v3*.md` stay
reproducible. New randomness (deadlines, order mix, priority, local spikes,
supply gaps, courier origin, slow couriers, incidents, warm start) is drawn
from separate seeded streams, so a variant of a base scenario keeps the base's
orders and differs only in what it changes
(`test_variants_keep_the_base_scenarios_orders`).

### v4 mechanisms (`workload.py`, `engine.py`)

| field | effect |
|---|---|
| `City.shape="rect"`, `half_extent_km` | a strip-shaped city (corridor/coast) instead of a disc |
| `City.hotspots` | explicit district positions (offsets from the centre) |
| `Spike.hotspot` | the surge's extra orders come from one district's merchants |
| `Scenario.sla_range` | promise drawn uniformly per order |
| `Scenario.order_mix` (`OrderClass`) | order classes with their own promise ranges; `prep=False` orders are ready at creation (parcels) |
| `prep_estimate_bias` | the ready-time estimate is `true prep x bias x noise` |
| `priority_share`, `priority_weight` | that share of orders gets `OrderSpec.weight` (lateness multiplier in `app.routing.objective`) |
| `supply_gaps` (`SupplyGap`) | logged-in target x factor during the window; shifts spanning its start end there with probability 1 - factor |
| `courier_origin`, `courier_origin_share` | that share of shifts starts in a small disc offset from the centre |
| `slow_courier_share`, `_factor`, `_known` | some couriers travel slower than the planner believes (`ShiftGen.hidden_slow`); with `_known` it goes into the speed factor the planner sees |
| `incidents_per_courier_hour`, `incident_minutes` | the courier's current leg stalls; idle or offline couriers are unaffected; the planner isn't told |
| `lead_in` | how long before the first order couriers log in (v3: 30 min) |
| `warm_share`, `warm_picked_share` | couriers logged in at the start already hold one order (created 2-20 min earlier; some already picked up). Carried orders are never measured (created before `start`); `warmup` still excludes early orders |

A strategy that holds assignments tentatively (like `_2stage`) should set
`tentative_assignments = True` so that commitment metrics mean "the courier
started driving to the pickup" for it. `RoutePlanner` sets it through
`replan_tentative`.

### v4 scenarios (`scenarios.py`, `SCENARIOS_V4`)

Each one changes one thing in a v3 base (`normal` unless noted) so its effect
reads against that base. **Every parameter below is an assumption** chosen to
make the stress visible. None is calibrated to a real platform. The v3
baselines (metro city, 110 orders/h and 50 couriers at peak, 45 min promise,
10 min median prep) are documented above and are also assumptions.

| scenario | base | change |
|---|---|---|
| `v4_low` | normal | 55 orders/h, 25 couriers at peak |
| `v4_very_high` | normal | 165 orders/h, same 50 couriers (overload) |
| `v4_geo_centre` | normal | one district at the centre holds 90% of merchants (sigma 1 km) |
| `v4_geo_polycentric` | normal | five districts on a 4.2 km ring, 85% of merchants (sigma 0.7 km) |
| `v4_geo_corridor` | normal | a 28 x 4 km strip with four districts along it |
| (suburban sprawl) | | the v3 `sprawl` scenario (12 km radius, 30% of merchants in districts, 3.5 km median drop-off) |
| `v4_spike_sharp` | normal | x3 demand for 20 min from 12:15, city-wide |
| `v4_spike_local` | normal | x2.5 for 30 min from 12:15, extra orders from one district |
| `v4_supply_remote` | normal | 80% of shifts start within 1 km of a point 6 km east of the centre |
| `v4_supply_gap` | normal | supply x0.5 from 12:00 to 12:45 |
| `v4_sla30` | normal | 30 min promise |
| `v4_sla45_60` | normal | promise U(45, 60) min |
| `v4_parcel_sameday` | parcel | no prep, 150 orders/h, promise U(120, 360) min |
| `v4_deadline_mix` | normal | 40% food U(25,35), 30% food U(45,60), 30% parcels U(120,240) with no prep |
| `v4_prep_lowvar` | normal | prep sigma 0.15, estimate error sigma 0.1 |
| `v4_prep_highvar` | normal | prep sigma 0.8, estimate error sigma 0.5 |
| `v4_prep_optimistic` | normal | estimate bias 0.7 (food ready ~1.4x later than the platform thinks) |
| `v4_slow_couriers` | normal | 25% of couriers 1.6x slower than the planner believes |
| `v4_incidents` | normal | 0.3 stalls per courier-hour, 5-20 min each |
| `v4_midday_warm` | normal | starts at 12:00 with no lead-in, 130 orders/h, 60% of couriers carry an order, measured from 12:20 |
| `v4_midday_cold` | normal | the same without carried orders (shows the start-up bias) |
| `v4_priority` | normal | 20% of orders high priority (weight 3) |
| `v4_priority_high` | high | the same under high load |
| `v4_combined` | high | lunch traffic, travel noise 0.25, prep sigma 0.6 / estimate sigma 0.4 / bias 0.8, 20% slow couriers, 0.15 incidents/h, 20% priority, 40/40/20 tight-food/food/parcel mix |

`STUDY_V4` is the study's default list: the seven v3 food/parcel scenarios
(not `scale`) and all of the above.

### v4 metrics (`metrics.py`, `v4_metrics`)

v3 names and definitions are unchanged. Added:

* `on_time_pct`: on-time deliveries over all measured non-failed orders, so
  an undelivered order counts as not on time. `on_time_delivered_pct` is over
  delivered orders only (= 100 - `late_pct`). `late_or_undelivered_pct`,
  `undelivered_n`.
* Assignment latency: `tta_plan_p50/p95` (creation -> first plan, tentative
  included), `ttc_p50/p95` (creation -> commitment: the first assignment a
  courier is told about; for tentative strategies, when the courier starts
  driving to the pickup), `tts_p50/p95` (creation -> a courier first starts
  driving to the pickup, which is comparable across all strategies).
* Starvation: `wait_commit_max`, `wait_start_max` (longest such wait;
  `inf` if some order never got there), `starved20_pct`, `starved40_pct`
  (committed after more than 20/40 min, or never), `starved_start40_pct`.
  These use the *first* commitment. An order handed back after a disconnect
  and left waiting again is not counted a second time.
* `plan_changes`, `plan_changes_per_order`: how many times the courier an
  order was planned on changed, tentative re-plans included. Note that v3's
  `reassigned` is 0 for `_2stage` strategies. `RoutePlanner._plan` reads the
  order's courier before `World.assign` sets it, so tentative moves are never
  counted there. `plan_changes` counts them.
* Priority split: `hi_*` / `lo_*` (`orders`, `on_time_pct`,
  `on_time_delivered_pct`, `ttd_p95`) for weight > 1 vs other orders; `nan`
  when the scenario has no high-priority orders.
* `plan_ms_p50`, `plan_ms_mean`, `incidents`, `warm_orders`.

### Study runner (`study.py`)

`python -m tools.audit.sim3.study [--scenarios ...] [--strategies ...] [--seeds 8]
[--workers 10] [--out-prefix tools/audit/sim3/results_v4] [--json runs.json]`
runs the matrix in parallel processes. It writes `<prefix>_summary.md` (headline
paired differences against `--baseline`, default `production`, with 95% t
intervals, a tally of significant on-time changes, and the priority split)
and `<prefix>_full.md` (every metric per scenario). Each header records the
command, `git diff app | sha256sum` at launch and at finish, HEAD, seeds and
wall clock. Strategy names go through `strategies.build`, and a name that
doesn't exist is skipped with a warning.

### `service_planned` (`service_strategy.py`)

This is the service's `planned` dispatch policy, as opposed to the research
`*_2stage` planners.

* **Shared with the service:**
  * the decision function `app.planner.plan_commitments`, with the default
    `app.config.Settings`;
  * the triggers (create, courier freed, sweep);
  * the candidates (k nearest idle plus k nearest busy, plus the incumbent);
  * the busy-courier estimate `app.planner.estimate_free`;
  * capacity 1.
* **Tentative plans** are held by the strategy, as the service holds them in
  `orders.planned_courier_id`. Only commitments reach the engine.
* **Variants** change one setting each: `_slack3`, `_nohold`, `_absolute`
  (absolute starvation precedence), `_hold10`, `_look5`, `_tick1`,
  `_idleonly`, `_h30`, `_h45`, `_h20b1`, `_h20b3`, `_h30b2`, `_h10b1`.
* **Results:** `results_v4_service.md`.
* **Service-to-model agreement on identical state:**
  `tests/test_planned_crosscheck.py`.

### v4 tests

The v3 workloads are unchanged. v4 workloads are deterministic per seed, and
variants keep their base's orders. Each scenario parameter takes effect:
corridor bounds, centre vs polycentric concentration, the local spike's
district share, the supply gap and its recovery, the depot share, promises
and order classes, prep spread and bias, the slow-courier share, the incident
rate. On a hand-built one-courier world with exact times, hidden slowness
delays the courier but not the planner's view, and an incident delays exactly
the current leg (idle couriers are unaffected). Warm start conserves carried
orders, puts picked orders on board, and keeps them out of the measured set.
Priority weight reaches `OrderSpec`. Commitment and plan-change bookkeeping
are checked for tentative and immediate strategies. The v4 metric definitions
are checked on a hand-computed four-order case. For the study runner, the
tests cover paired CIs, pairing by seed, the t table, and skipping unknown
strategies with the code hash in the header. Each test was mutation-checked
(results_v4.md, "Mutation check").
