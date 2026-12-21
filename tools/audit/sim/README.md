# Dispatch strategy simulator

A discrete-event simulation of couriers and orders. It compares assignment
strategies on **identical workloads** and checks that the strategies the
service actually runs behave in the simulator exactly as they do in the
service.

```bash
python -m tools.audit.sim --out results.md --json results.json   # full: 5 seeds, ~4 min
python -m tools.audit.sim --quick --scenarios A                  # 3 seeds, fewer loads
python -m tools.audit.sim.crosscheck [--postgres]                # simulator == service?
pytest tools/audit/sim                                           # regression tests
```

## Structure and baseline

* **`baseline_v1/`** holds the original simulator (`sim_v1.py`), its published
  results (`results_v1.md`) and its cross-check. It is frozen as the baseline:
  apart from a header comment it is byte-identical to the original, and lint is
  disabled for it so tools don't rewrite it.
* **`simulator.py`** (v2) builds on v1 rather than replacing it. It takes every
  workload from a v1 `Sim` with the same scenario, rate and seed (same RNG
  sequence). Travel, prep, dwell and road-factor mechanics are v1's, so v1 and
  v2 numbers are directly comparable.
  * `legacy` is the original service's algorithm. `test_sim.py` checks that it
    makes **the same decisions as v1's "CURRENT" policy** in 27 of 27 cases.
  * `app <policy>` calls the service's real `app.dispatch_policy.plan()`
    whenever the service would run a dispatch pass: on order arrival and when a
    courier frees up.
* **`crosscheck.py`** drives the real `DispatchService` (real SQL, transactions,
  candidate search, local passes) with a simulator's events and a fake clock.
  It compares every assignment decision. Verified identical on SQLite and
  PostgreSQL for `cost`, `matching` and `greedy_fifo` at loads 0.6, 0.95 and
  1.15. So the simulator's `app` numbers describe what the service does.

## Strategies compared

| name | what it does |
|---|---|
| `legacy (original code)` | The original service: one order at a time, oldest first. The oldest waiting order blocks the queue (head-of-line) if it has no courier. |
| `app greedy_fifo` | The new code's FIFO policy: oldest first, but an order with no courier doesn't block the others. |
| `app cost a=α` (**default α=0.25**) | Greedy on `travel_minutes − α·waiting_minutes` over all feasible (order, courier) pairs. α=0 is nearest-pair. |
| `app matching a=0.25` | Optimal assignment (Hungarian algorithm): maximum number of assignments, then minimum total cost. |
| `nearest_order` | A freed courier takes the nearest waiting order (the "nearest-order queue optimisation"). |
| `batch matching T=30s` | Collects orders for 30 s and then matches them optimally. |
| `batch … JIT` | Batching that times arrival to food readiness. **Needs a `ready_at` the API doesn't have**, so it shows the value of collecting that data. |

## Metrics

All metrics come from orders created after warm-up and before the horizon.
`inf` means some orders were never delivered.

| column | meaning |
|---|---|
| `deliv_per_courier_h` | deliveries per courier per hour |
| `ttd_mean / p50 / p95` | time from order creation to delivery (minutes): mean, median, 95th percentile |
| `tta_p95 / tta_max` | time to assignment: p95 and worst case (starvation) |
| `util_busy` | share of courier time not idle; split into `util_loaded` (carrying) and `util_deadhead` (driving empty to pickups) |
| `km_per_delivery` | distance travelled per delivery, including deadhead |
| `unassigned_pct` | orders never assigned |
| `late45_pct` | orders delivered after 45 min, or never |
| `gini_deliveries` | fairness of workload across couriers (0 means equal) |
| `plan_ms_p99` | CPU time of one `plan()` call (Python only, no database) |

Loads are labelled ρ: offered work relative to fleet capacity under a nominal
service time. Measured utilisation is reported separately.

## Results (`results_v2.md`, 5 seeds)

**Max sustainable load** (scenario A: every seed has 0% unassigned and p95
delivery ≤ 45 min):

| strategy | orders/h per courier | vs original |
|---|---|---|
| legacy (original) | 3.4 | – |
| greedy_fifo | 3.4 | +0% |
| cost α=0 / nearest_order | 5.2 | +53% |
| **cost α=0.25 (default)** | **5.8** | **+71%** |
| cost α=1.0 | 5.2 | +53% |
| matching α=0.25 | 5.8 | +71% |
| batch T=30 s | 5.6 | +65% |

**Scenario A at ρ=1.05** (5.73 orders/h per courier; the original is already
past saturation):

| strategy | deliv/courier-h | ttd p50 | ttd p95 | tta max | km/delivery | unassigned | late > 45 min |
|---|---|---|---|---|---|---|---|
| legacy | 3.60 | 94.7 | ∞ | ∞ | 6.49 | 7.1% | 85% |
| cost α=0 / nearest_order | 5.72 | 15.7 | 44.0 | 79.9 | 3.37 | 0 | 4.6% |
| **cost α=0.25** | 5.68 | 20.2 | **31.9** | **29.1** | 3.40 | 0 | **0.1%** |
| cost α=1.0 | 5.26 | 29.6 | 43.0 | 34.9 | 3.77 | 0 | 9.1% |
| batch T=30 s | 5.59 | 22.1 | 34.4 | 31.3 | 3.33 | 0 | 0.8% |

### Findings

1. **The original algorithm saturates early, and the queue blocks.** It is
   limited to about 3.4 orders/h per courier because the oldest order is always
   served first and wherever it is. Couriers spend over half their time
   driving empty: in scenario A at ρ ≥ 0.95, deadhead utilisation is
   0.50–0.53 against 0.19–0.22 for the new policies. Its high `util_busy` is wasted driving, not useful work. Past
   saturation (ρ ≥ 1.05), 7–31% of orders are never assigned across
   scenarios A, B, C and F.
2. **Choosing by distance is where most of the gain comes from.** Removing
   head-of-line blocking alone (`greedy_fifo`) changes nothing: still 3.4.
   Pairing by travel time (α=0) raises capacity by 53%.
3. **Nearest-only (α=0, nearest_order) gains median speed by starving distant
   orders.** It has the best median in every scenario. But under load its p95
   and worst-case wait are much worse: at A ρ=1.05 the worst wait is 79.9 min
   against 29.1; at B ρ=0.95, 133.5 against 47.9; at C ρ=1.05, 191.8 against
   38.2. Remote customers wait without limit while nearby ones get fast
   service. This is the "optimise one metric at the expense of the overall
   experience" case.
4. **A small age weight fixes the starvation at almost no cost.** α=0.25 keeps
   at least 98% of α=0's throughput (more in C, where it is higher) and
   about the same distance per delivery. It gives the best p95 and
   worst-case wait across A, B, C and F, and the highest sustainable load. A
   large weight (α=1.0) brings FIFO's long deadheads back and is worse on every
   metric. **α=0.25 is the default.**
5. **Optimal matching gives no gain over greedy cost.** The results are
   identical to the reported precision in every scenario. When the dispatcher
   runs on each event, there is rarely more than one free courier, so there is
   nothing to optimise jointly. Matching is available (`DISPATCH_DISPATCH_POLICY=matching`),
   but it isn't the default, because it costs more CPU for the same result.
6. **Batching (waiting 30 s to match more pairs together) is slightly worse.**
   The waiting costs more than the better matching saves at these densities.
   This agrees with v1.
7. **JIT dispatch would need `ready_at`.** In scenario C (food prep 5–15 min),
   timing arrival to readiness changes p95 only slightly (32.4 against 34.4 at
   ρ=0.95; equal at 1.05). It would need a new API field, and the measured gain
   doesn't justify one yet.
8. **Fairness is not a differentiator.** The Gini coefficient of deliveries per
   courier is 0.03–0.18 and similar across policies in each scenario. No policy
   concentrates work on a few couriers.
9. **The result holds at scale.** Scenario F (40×40 km, 600 couriers) at
   ρ=1.05: cost α=0.25 delivers 4.42 orders per courier-hour with 0%
   unassigned and p95 51.5 min. The original manages 2.93 with 19.5% of orders
   never assigned. `plan()` p99 is about 20 ms at this size (Python CPU).
   Database cost is measured separately by `tools/audit/bench`.

### Limitations: what the simulator does not model

* Travel is straight-line × road factor at constant speed: no road network, no
  traffic.
* Demand is synthetic (Poisson arrivals; clustered or uniform pickups). Real
  demand has peaks and hot spots that should be replayed from production data
  before tuning α further.
* Couriers have no shifts, no refusals and no breaks, and every courier is
  online for the whole run.
* One order per courier at a time (as in the service). Multi-order batching
  per courier is a separate, larger change and isn't evaluated here.
* `plan_ms` is CPU time only. Lock contention and SQL time are covered by
  `bench` and `races`.

These limits apply equally to every strategy, so the **comparisons** are
more reliable than the absolute numbers.
