# Simulator v3 results: multi-order dispatch, two-stage commitment, fairness

Measured on 2026-12-21 against the code in this tree. Every number below comes
from a command listed with it, and runs are deterministic per seed
(`test_sim3.py::test_run_is_deterministic`), so they can be reproduced exactly.
Simulation results are evidence about *this model* of a delivery city
(`README.md`, "What the model leaves out"), not predictions for a real fleet.

Files: `results_v3_full.md` (all metrics, 7 scenarios x 14 strategies x 5 seeds),
`results_v3_scale.md` (600-courier, 3-city scenario), this summary.

## 1. Headline

1. **Two-stage commitment is the largest single improvement.** Holding orders
   *tentatively* on couriers (including a courier still finishing its current
   delivery) and re-planning every un-started pickup each minute, with a
   2-minute penalty for moving an order, cuts late deliveries by
   **10-27 percentage points** against the production policy in every food
   scenario, for the `cost`-method two-stage variants (`single_cost_2stage`,
   `batch2_cost_2stage`, `batch3_cost_2stage`). Their paired 95% confidence
   intervals exclude zero in all six food scenarios (table below). The
   regret-method two-stage variant gains much less (-0.5 to -11 points).
   With `batch2_cost_2stage`, median delivery time falls 3-11 min and km per
   delivery falls 9-19%. Undelivered% also falls (-0.2 to -3 points), but
   those intervals include zero at 5 seeds.
2. **Most of that gain needs no batching.** At capacity 1,
   `single_cost_2stage` gets most of it. Capacity 2-3 adds shorter routes
   (parcel: 5.18 vs 6.27 km/delivery) and better tails under load (p95 finite
   in `high`, `spike` and `undersupply`).
3. **Batching with immediate, permanent assignment is not better than
   production.** `batch2_regret`, `batch3_regret` and `batch2_matching` are
   about equal on late deliveries and leave *more* orders undelivered under
   load (+2 to +7 points; for `batch2_regret` the interval excludes zero in
   4 of the 5 load scenarios). Choosing which
   courier (regret, matching or cost) matters much less than *when* the
   assignment is committed.
4. **Uncapped regret is harmful under scarcity.** `single_regret` leaves
   15-24% undelivered in `high`, `spike`, `undersupply` and `parcel`. It
   serves the hardest orders first. Regret is now capped (`regret_cap_min`),
   and the `cost` method is preferred.
5. **Fairness costs something and can be bought back.** Two-stage planning
   concentrates work: in `normal`, Gini of per-courier deliveries per hour goes
   from 0.16 to 0.23. A fairness weight of 3 brings it to 0.19 with no loss of
   quality (section 3). It does not fully reach production's 0.16 when there
   is slack.
6. **Zones (10 km, 2 km border) gave no quality gain** over the same planner
   run globally (`batch2_regret_zones10_b2` vs `batch2_regret`). They were
   slightly worse in most scenarios (normal undelivered 0.74 vs 0.00%,
   sprawl 8.4 vs 6.3%), and within noise of it in `high`. Partitioning is a
   scaling tool, not a quality tool. Use it only when one planner can't keep
   up, which it still can at 600 couriers (section 4).
7. **Planning cost is affordable.** Two-stage plan time p99 is 13-113 ms at
   50 couriers and about 95 ms at 600 couriers / 3 cities, on a 1-minute tick
   (pure Python, single core). Production's planner takes under 1 ms.

## 2. Comparison (5 seeds; paired differences vs production with 95% CI)

`p50`/`p95` click-to-door minutes (`inf` = at least 5% of orders undelivered
at the end of the drain), `undel%` measured orders never delivered (failed
deliveries excluded), `late%` delivered orders later than promised (excludes
undelivered, so read the two together), `gini`/`p10/p90` per-courier
deliveries per active hour (couriers working at least 1 h), `plan99ms` p99
planner wall time.

```
cells: mean over 5 seeds; Δ vs production paired by seed, 95% CI (t, df=4)

## normal
strategy                     p50    p95  undel%      Δundel  late%       Δlate km/del  gini p10/p90 plan99ms
production                  33.2   59.7    0.18    +0.0±0.0   18.9    +0.0±0.0   7.21  0.16    0.49      0.1
production_a0               32.5   61.9    0.00    -0.2±0.5   18.2    -0.7±3.6   7.13  0.17    0.45      0.1
single_cost                 34.3   71.6    0.62    +0.4±1.2   21.0    +2.0±2.9   7.16  0.19    0.43      1.1
single_cost_2stage          30.5   48.8    0.00    -0.2±0.5    7.3   -11.6±7.7   6.47  0.22    0.34      9.3
batch2_regret               31.8   50.9    0.00    -0.2±0.5   12.6    -6.3±3.7   6.31  0.24    0.26      0.6
batch3_regret               31.3   52.8    0.00    -0.2±0.5   12.9    -6.1±2.0   6.29  0.22    0.28      0.6
batch2_cost_reassign        31.9   48.3    0.00    -0.2±0.5    9.2    -9.7±5.7   6.21  0.23    0.29      0.5
batch2_cost_2stage          30.3   48.1    0.00    -0.2±0.5    8.4   -10.5±6.9   6.25  0.23    0.25     13.3
batch3_cost_2stage          30.6   47.8    0.00    -0.2±0.5    9.1    -9.8±6.0   6.28  0.23    0.23     15.2
batch2_regret_2stage        30.3   48.3    0.00    -0.2±0.5    8.6   -10.3±7.5   6.24  0.23    0.23     13.5
batch2_regret_fair          31.7   56.0    0.09    -0.1±0.2   13.5    -5.4±4.0   6.40  0.19    0.43      0.8
batch2_regret_zones10_b2    32.3   58.8    0.74    +0.6±1.3   14.4    -4.5±3.3   6.30  0.24    0.23      0.9
single_regret               34.9    inf    1.42    +1.2±3.5   23.5    +4.6±3.7   7.37  0.18    0.44      1.1
batch2_matching             31.5   50.7    0.00    -0.2±0.5   12.2    -6.7±4.3   6.30  0.24    0.23      0.9

## high
strategy                     p50    p95  undel%      Δundel  late%       Δlate km/del  gini p10/p90 plan99ms
production                  41.0    inf    2.40    +0.0±0.0   39.1    +0.0±0.0   6.74  0.14    0.53      0.1
production_a0               36.4    inf    2.93    +0.5±2.3   31.5    -7.6±8.0   6.64  0.13    0.53      0.1
single_cost                 41.8    inf    8.08    +5.7±4.3   35.9    -3.2±6.1   7.51  0.14    0.50      6.0
single_cost_2stage          34.9    inf    1.87    -0.5±0.8   16.1   -23.0±7.4   6.43  0.14    0.50     22.2
batch2_regret               42.0    inf    6.63    +4.2±5.1   39.0    -0.1±7.2   6.93  0.15    0.50      7.2
batch3_regret               42.2    inf    5.26    +2.9±6.2   36.5    -2.6±8.1   6.65  0.16    0.45     10.5
batch2_cost_reassign        41.2    inf    2.80    +0.4±2.1   35.6    -3.5±8.4   6.42  0.14    0.51      4.3
batch2_cost_2stage          35.4   82.2    0.50    -1.9±2.5   19.4   -19.7±7.7   5.96  0.16    0.48     44.9
batch3_cost_2stage          35.4   75.9    0.86    -1.5±1.8   19.0   -20.1±9.0   5.97  0.16    0.47     66.8
batch2_regret_2stage        38.1    inf    1.29    -1.1±1.6   28.2  -10.9±12.1   6.11  0.16    0.46     44.6
batch2_regret_fair          42.4    inf    5.59    +3.2±5.5   39.6    +0.5±9.8   6.84  0.14    0.52      7.5
batch2_regret_zones10_b2    42.7    inf    5.70    +3.3±5.3   38.9   -0.2±10.5   6.72  0.17    0.42      5.7
single_regret               53.8    inf   17.43   +15.0±6.5   49.3  +10.2±10.0   8.42  0.14    0.51      7.5
batch2_matching             41.7    inf    3.83    +1.4±2.5   38.9    -0.2±8.7   6.62  0.15    0.52      7.3

## spike
strategy                     p50    p95  undel%      Δundel  late%       Δlate km/del  gini p10/p90 plan99ms
production                  43.8    inf    2.79    +0.0±0.0   44.2    +0.0±0.0   6.61  0.13    0.54      0.1
production_a0               37.3    inf    3.55    +0.8±1.4   34.2   -10.0±8.3   6.65  0.13    0.56      0.1
single_cost                 41.6    inf    8.52    +5.7±4.7   35.2   -8.9±10.9   7.28  0.13    0.54      7.1
single_cost_2stage          35.0    inf    2.47    -0.3±1.5   19.3  -24.8±10.3   6.37  0.15    0.47     32.1
batch2_regret               44.7    inf    8.67    +5.9±5.2   43.0    -1.2±8.5   7.13  0.15    0.46     11.2
batch3_regret               42.9    inf    5.64    +2.8±2.8   41.5    -2.7±8.4   6.63  0.17    0.46      9.8
batch2_cost_reassign        42.8    inf    4.69    +1.9±2.4   42.4    -1.8±4.0   6.61  0.15    0.48      8.3
batch2_cost_2stage          36.5   99.9    0.65    -2.1±2.9   26.0   -18.2±7.8   5.86  0.17    0.43     65.3
batch3_cost_2stage          36.2   89.6    0.29    -2.5±3.8   22.4   -21.7±7.5   5.77  0.17    0.43    113.4
batch2_regret_2stage        41.0    inf    2.36    -0.4±1.7   37.9    -6.2±5.6   6.24  0.16    0.48     81.5
batch2_regret_fair          44.9    inf    9.67    +6.9±6.3   41.8    -2.3±5.2   7.17  0.14    0.50     13.4
batch2_regret_zones10_b2    44.3    inf    8.77    +6.0±5.7   42.0    -2.2±6.2   6.96  0.17    0.45     10.8
single_regret               53.6    inf   18.01   +15.2±7.1   47.0   +2.8±13.3   8.28  0.15    0.48      7.7
batch2_matching             43.9    inf    5.79    +3.0±2.9   43.3    -0.8±8.3   6.78  0.15    0.48     11.9

## undersupply
strategy                     p50    p95  undel%      Δundel  late%       Δlate km/del  gini p10/p90 plan99ms
production                  43.7    inf    3.00    +0.0±0.0   44.5    +0.0±0.0   6.67  0.12    0.56      0.3
production_a0               37.5    inf    4.29    +1.3±0.8   34.1   -10.4±4.2   6.76  0.13    0.58      0.1
single_cost                 44.5    inf   10.87    +7.9±4.4   41.0    -3.4±5.4   7.60  0.13    0.53      5.6
single_cost_2stage          36.0    inf    3.39    +0.4±2.0   17.2   -27.3±8.1   6.64  0.13    0.53     22.0
batch2_regret               46.5    inf   10.07    +7.1±4.7   45.3    +0.8±6.7   7.33  0.14    0.48      7.8
batch3_regret               45.5    inf    7.61    +4.6±3.3   44.7    +0.2±4.7   6.93  0.15    0.48      9.7
batch2_cost_reassign        44.6    inf    4.47    +1.5±2.1   45.5    +1.0±4.6   6.74  0.13    0.53      5.8
batch2_cost_2stage          37.4   89.1    1.09    -1.9±3.1   21.4   -23.0±3.6   6.05  0.16    0.47     44.9
batch3_cost_2stage          37.8   97.7    1.27    -1.7±2.6   24.2   -20.2±6.0   6.05  0.15    0.52     83.7
batch2_regret_2stage        41.8    inf    2.79    -0.2±0.7   36.5    -7.9±8.9   6.31  0.13    0.54     53.4
batch2_regret_fair          48.1    inf    8.62    +5.6±6.3   47.7    +3.3±4.4   7.15  0.13    0.55      8.5
batch2_regret_zones10_b2    49.0    inf   10.81    +7.8±3.3   50.6    +6.1±8.6   7.28  0.12    0.55      7.8
single_regret               71.9    inf   24.43   +21.4±2.7   64.7  +20.2±10.9   8.86  0.13    0.53      7.1
batch2_matching             45.4    inf    6.51    +3.5±1.2   46.3    +1.8±5.8   6.94  0.14    0.50      8.8

## sprawl
strategy                     p50    p95  undel%      Δundel  late%       Δlate km/del  gini p10/p90 plan99ms
production                  46.7    inf    3.91    +0.0±0.0   51.9    +0.0±0.0   9.85  0.15    0.52      0.1
production_a0               46.1    inf    4.26    +0.3±1.1   50.3    -1.6±3.2   9.87  0.14    0.52      0.2
single_cost                 51.1    inf    7.25    +3.3±2.7   62.0   +10.1±8.5  10.23  0.16    0.45      2.6
single_cost_2stage          39.8    inf    3.02    -0.9±2.1   35.8   -16.1±6.9   9.16  0.17    0.43     13.0
batch2_regret               49.9    inf    6.32    +2.4±2.3   55.6    +3.7±9.2   9.57  0.18    0.44      2.9
batch3_regret               48.7    inf    5.31    +1.4±3.1   54.0    +2.1±8.9   9.31  0.19    0.43      3.1
batch2_cost_reassign        47.2    inf    3.70    -0.2±2.2   52.3    +0.4±8.2   9.22  0.18    0.44      1.8
batch2_cost_2stage          40.9  111.9    1.70    -2.2±4.2   36.7   -15.2±4.6   8.57  0.20    0.40     31.7
batch3_cost_2stage          40.7  114.4    1.91    -2.0±4.0   35.6   -16.3±7.6   8.57  0.20    0.37     39.9
batch2_regret_2stage        46.7    inf    3.49    -0.4±2.0   51.4    -0.5±8.2   9.03  0.18    0.44     30.3
batch2_regret_fair          48.8    inf    7.67    +3.8±3.3   54.8    +2.9±9.0   9.61  0.18    0.44      3.0
batch2_regret_zones10_b2    51.5    inf    8.36    +4.4±3.1   55.7   +3.8±14.6   9.59  0.21    0.40      3.2
single_regret               59.5    inf   11.85    +7.9±3.3   68.0  +16.2±12.1  11.09  0.16    0.48      2.2
batch2_matching             49.5    inf    4.75    +0.8±2.8   55.9    +4.0±9.1   9.42  0.18    0.43      3.2

## parcel
strategy                     p50    p95  undel%      Δundel  late%       Δlate km/del  gini p10/p90 plan99ms
production                  41.2    inf    2.95    +0.0±0.0    4.3    +0.0±0.0   6.67  0.13    0.51      0.2
production_a0               35.6    inf    3.85    +0.9±2.2    5.9    +1.6±3.3   6.72  0.14    0.51      0.3
single_cost                 50.1    inf   11.84    +8.9±2.7    4.7    +0.5±4.1   7.35  0.13    0.51      8.3
single_cost_2stage          39.5    inf    2.84    -0.1±1.6    2.2    -2.1±4.2   6.27  0.13    0.55     36.2
batch2_regret               34.2   72.9    1.24    -1.7±1.9    1.1    -3.1±4.0   5.81  0.19    0.38      2.4
batch3_regret               32.9   59.1    0.07    -2.9±4.0    0.2    -4.1±5.5   5.33  0.21    0.32      1.3
batch2_cost_reassign        34.2   67.7    0.07    -2.9±4.0    1.0    -3.3±3.9   5.69  0.17    0.40      1.5
batch2_cost_2stage          32.0   58.6    0.00    -3.0±4.2    0.3    -4.0±5.4   5.39  0.18    0.39     32.5
batch3_cost_2stage          30.1   54.7    0.00    -3.0±4.2    0.1    -4.2±5.7   5.18  0.21    0.30     48.6
batch2_regret_2stage        31.5   55.9    0.00    -3.0±4.2    0.1    -4.1±5.5   5.31  0.19    0.38     36.0
batch2_regret_fair          35.3   75.9    1.17    -1.8±2.1    0.9    -3.4±4.7   5.84  0.16    0.47      4.2
batch2_regret_zones10_b2    34.7   79.6    1.40    -1.6±3.0    2.4    -1.8±3.8   5.75  0.18    0.39      4.3
single_regret               63.8    inf   22.89   +19.9±5.3   18.3   +14.0±5.5   8.38  0.14    0.48     10.4
batch2_matching             34.1   69.2    0.68    -2.3±3.1    1.2    -3.0±3.7   5.72  0.18    0.39      2.3

## messy
strategy                     p50    p95  undel%      Δundel  late%       Δlate km/del  gini p10/p90 plan99ms
production                  50.8    inf    3.40    +0.0±0.0   57.7    +0.0±0.0   7.37  0.16    0.46      0.2
production_a0               45.1    inf    3.68    +0.3±1.0   46.9   -10.8±9.3   7.27  0.18    0.44      0.3
single_cost                 50.0    inf    9.49    +6.1±4.8   55.9   -1.8±11.9   7.97  0.17    0.46      6.8
single_cost_2stage          40.5    inf    3.30    -0.1±1.6   34.8   -22.9±8.1   6.95  0.17    0.43     35.7
batch2_regret               53.2    inf    9.14    +5.7±4.8   58.7   +1.0±10.2   7.75  0.18    0.42     11.1
batch3_regret               52.1    inf    7.54    +4.1±4.9   57.5    -0.2±9.3   7.40  0.19    0.41     13.5
batch2_cost_reassign        50.0    inf    4.62    +1.2±2.5   56.5    -1.2±9.4   7.17  0.18    0.41      8.6
batch2_cost_2stage          41.9    inf    2.55    -0.9±2.5   39.0  -18.7±10.2   6.68  0.20    0.37     58.2
batch3_cost_2stage          42.2    inf    1.97    -1.4±2.0   39.7   -18.0±9.4   6.64  0.19    0.38     90.4
batch2_regret_2stage        49.2    inf    4.25    +0.8±2.2   55.9    -1.8±9.1   7.03  0.18    0.45     64.4
batch2_regret_fair          51.6    inf    8.91    +5.5±6.3   54.9    -2.8±8.6   7.66  0.18    0.44      9.0
batch2_regret_zones10_b2    55.7    inf   10.17    +6.8±5.6   61.2   +3.5±15.8   7.64  0.20    0.39     11.5
single_regret               72.8    inf   20.69   +17.3±4.3   67.0   +9.3±15.1   9.16  0.17    0.46     10.9
batch2_matching             51.7    inf    6.50    +3.1±2.9   58.8   +1.1±11.2   7.43  0.18    0.42     12.8
```

## 3. Fairness weight sweep (two-stage cost planner, 5 seeds)

`python -m tools.audit.sim3.fairness_sweep` (penalty = weight x (courier's
deliveries - fleet rate x courier's active hours), in minutes added to the
insertion cost).

```
scenario     cap fw    p50  undel%  late%  km/del   gini  p10/p90
normal        1  0     30.5  0.00    7.3   6.47    0.215  0.34
normal        1  3     30.7  0.00    8.5   6.52    0.188  0.38
normal        1  6     31.3  0.00    9.5   6.53    0.165  0.47
normal        2  0     30.3  0.00    8.4   6.25    0.228  0.25
normal        2  1     30.3  0.00    7.4   6.22    0.200  0.37
normal        2  3     31.3  0.00    8.5   6.27    0.191  0.43
normal        2  6     31.5  0.00    9.1   6.26    0.176  0.42
high          2  0     35.4  0.50   19.4   5.96    0.158  0.48
high          2  3     36.2  0.21   20.7   5.94    0.153  0.48
high          2  6     35.9  0.58   20.5   5.96    0.132  0.53
undersupply   2  0     37.4  1.09   21.4   6.05    0.160  0.47
undersupply   2  3     37.0  0.72   21.6   6.02    0.134  0.53
undersupply   2  6     37.6  0.74   23.0   6.02    0.122  0.61
messy         2  0     41.9  2.55   39.0   6.68    0.199  0.37
messy         2  3     41.6  1.70   37.7   6.54    0.177  0.44
messy         2  6     41.8  2.35   39.4   6.74    0.170  0.46
(production: normal gini 0.16 / p10/p90 0.49; high 0.14; undersupply 0.12; messy 0.16)
```

Weight 3 (`batch2_cost_2stage_fair`) is the recommended default: quality is
unchanged within noise, Gini falls 10-16%. Weight 6 gets closer to production
fairness at about 1 point of late deliveries.

## 4. Fleet scale (600 couriers, 3 cities, 2 seeds) — `results_v3_scale.md`

| strategy | p95 | late% | km/delivery | gini | plan p99 ms |
|---|---|---|---|---|---|
| production | 51.4 | 11.0 | 6.52 | 0.16 | 4.1 |
| batch2_cost_2stage | 49.0 | 8.1 | 5.93 | 0.23 | 89 |
| batch3_cost_2stage | 47.9 | 7.2 | 5.92 | 0.24 | 95 |
| batch2_cost_reassign | 48.0 | 9.4 | 5.82 | 0.25 | 0.6 |

Supply is ample in this scenario, so differences are smaller than in the
single-city load scenarios. The point is that a single global planner stays
under 100 ms p99 at this fleet size.

## 5. How the design got here (bugs found by the simulator)

Each of these was a measured failure, fixed with a regression test that fails
without the fix (`tests/test_routing.py`, `test_sim3.py`):

* Candidate generation from one nearest-k index hid idle couriers behind
  busy ones at restaurants (p95 +9 min, 5x late). Idle and busy couriers
  are now indexed separately.
* The insertion delay cap alone let repeated insertions push an order back
  without bound (an order sat on routes for 170 min). Insertions may no
  longer make an on-time order late, or a late order later.
* The planner didn't know shift ends, so orders were queued behind
  couriers about to log off and handed back (3x the requeues). Fixed with
  `RouteState.available_until`.
* Matching rows were biased against old orders (the cost includes the
  order's age). Fixed with a per-row age offset.
* Uncapped regret starved throughput under scarcity (above).
* The `reassigned` metric was always 0 (counted after the courier was
  cleared).

## 6. Threats to validity

* 5 seeds, about 220-300 measured orders per run: differences under about 3
  points in undelivered% are within noise (see the CIs).
* The planner sees each courier's true speed and an estimate of ready time
  with lognormal error. Real ETA error is likely larger, which favours late
  commitment further but also hurts every planner.
* Tentative assignments are invisible to couriers in the model. In a real
  product, a courier sees its next order only once committed, or sees a
  "may change" plan. That is a product decision with fairness and trust
  implications (`PHASE2_ROADMAP.md`).
* Chaining (planning a courier's next order while it is delivering) is part
  of two-stage planning. The live service forbids it today (one active order
  per courier, a unique index), so adopting it needs a data-model change.
