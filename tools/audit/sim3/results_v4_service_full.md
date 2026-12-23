# v4 study: all metrics

Generated 2026-12-22T01:48:27 by `python -m tools.audit.sim3.study --seeds 10 --workers 10 --strategies production single_cost_2stage batch2_cost_2stage service_planned service_planned_absolute service_planned_nohold --out-prefix tools/audit/sim3/results_v4_service --json /tmp/claude-1000/s/524240135651/scratchpad/simstudy/study_v4_service_runs.json`.

* Code at launch: HEAD 156332e, `git diff app | sha256sum` = 5208bed54d9db83be13b35a2c2f3fc3762441f62d1102062a9b9faf06d49182c.
* Code at finish: HEAD 156332e, `git diff app | sha256sum` = 4159118c42becaa54fa771ad03d1fe02bb7f3392860917131f9454ab940b65e5 (differs if app/ was edited during the run).
* Seeds: 0..9 (10 per cell); 1800 runs on 10 worker processes; wall clock 1215 s; Python 3.14.4.
* Baseline for paired differences: `production`. Cells: baseline mean, then Δ = strategy - baseline paired by seed, ± 95% CI half-width (t distribution); `*` = the interval excludes 0. `(k inf)` = k seeds left out because a percentile was infinite (undelivered orders).
* These are **simulation results** (tools/audit/sim3, README.md: what the model leaves out), not measurements of the live service.

## normal

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 79.4 | 79.5 | 20.5 | 0.09 | 0.2 | 35.9 | 33.7 | 59.4 | 77.6 | 1.42 | 0.70 | 1893 | 7.13 | 3.9 | 23.7 | 3.9 | 23.7 | 36.6 | 9.4 | 0.7 | 23.7 | 36.6 | 0.7 | 0.0 | 0.08 | 0.157 | 0.49 | 0.0 | 0.4 |
| single_cost_2stage | 225 | 90.8 | 90.8 | 9.2 | 0.00 | 0.0 | 32.5 | 30.8 | 52.4 | 74.8 | 1.42 | 0.63 | 1717 | 6.46 | 0.0 | 0.3 | 4.7 | 19.3 | 40.8 | 4.4 | 0.7 | 19.3 | 40.8 | 0.7 | 0.0 | 0.73 | 0.215 | 0.33 | 0.3 | 17.6 |
| batch2_cost_2stage | 225 | 92.1 | 92.1 | 7.9 | 0.00 | 0.0 | 31.8 | 30.3 | 48.3 | 68.2 | 1.41 | 0.61 | 1641 | 6.17 | 0.0 | 0.0 | 3.7 | 18.4 | 37.1 | 3.7 | 0.3 | 18.4 | 37.1 | 0.3 | 0.0 | 0.58 | 0.233 | 0.25 | 0.5 | 22.3 |
| service_planned | 225 | 86.8 | 86.8 | 13.2 | 0.05 | 0.1 | 33.7 | 31.3 | 56.4 | 83.7 | 1.42 | 0.67 | 1810 | 6.81 | 0.0 | 6.2 | 2.9 | 20.6 | 60.9 | 5.2 | 1.4 | 20.6 | 60.9 | 1.4 | 0.0 | 1.12 | 0.176 | 0.43 | 0.8 | 9.9 |
| service_planned_absolute | 225 | 85.7 | 85.7 | 14.3 | 0.00 | 0.0 | 33.9 | 31.6 | 58.3 | 75.9 | 1.42 | 0.67 | 1819 | 6.84 | 0.0 | 7.8 | 2.9 | 22.1 | 45.0 | 6.6 | 1.1 | 22.1 | 45.0 | 1.1 | 0.0 | 1.13 | 0.172 | 0.44 | 0.8 | 11.0 |
| service_planned_nohold | 225 | 87.2 | 87.2 | 12.8 | 0.04 | 0.1 | 33.7 | 31.1 | 57.6 | 90.8 | 1.42 | 0.67 | 1813 | 6.82 | 0.0 | 6.3 | 2.8 | 18.7 | 69.8 | 4.5 | 1.4 | 18.7 | 69.8 | 1.4 | 0.0 | 1.15 | 0.179 | 0.41 | 0.8 | 12.1 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +11.4 ±3.2* | -11.3 ±3.1* | -0.09 ±0.20 | -3.0 ±0.8* | -7.1 ±6.4* | -0.67 ±0.17* | -0.0 ±1.3 | +4.1 ±11.9 | +0.058 ±0.007* |
| batch2_cost_2stage | +12.6 ±3.7* | -12.6 ±3.6* | -0.09 ±0.20 | -3.4 ±0.9* | -11.1 ±5.2* | -0.96 ±0.16* | -0.4 ±1.3 | +0.5 ±7.8 | +0.076 ±0.009* |
| service_planned | +7.3 ±3.6* | -7.3 ±3.5* | -0.04 ±0.24 | -2.4 ±1.1* | -3.0 ±5.7 | -0.32 ±0.18* | +0.6 ±1.4 | +24.3 ±7.4* | +0.019 ±0.012* |
| service_planned_absolute | +6.2 ±3.0* | -6.2 ±2.9* | -0.09 ±0.20 | -2.1 ±0.8* | -1.2 ±3.8 | -0.29 ±0.17* | +0.4 ±1.4 | +8.4 ±7.8* | +0.015 ±0.014* |
| service_planned_nohold | +7.7 ±3.8* | -7.7 ±3.7* | -0.04 ±0.10 | -2.6 ±1.1* | -1.9 ±5.4 | -0.31 ±0.18* | +0.6 ±1.4 | +33.2 ±9.7* | +0.022 ±0.013* |

## high

1 city; ~288 measured orders, ~189 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 288 | 55.1 | 56.4 | 43.6 | 2.41 | 6.8 | 46.2 | 42.7 | inf | inf | 1.75 | 0.79 | 2198 | 6.66 | 17.4 | 58.6 | 17.4 | 58.6 | 75.3 | 44.2 | 15.4 | 58.6 | 75.3 | 15.4 | 0.0 | 0.07 | 0.135 | 0.53 | 0.1 | 1.4 |
| single_cost_2stage | 288 | 80.5 | 82.0 | 18.0 | 1.84 | 5.2 | 41.5 | 35.2 | inf | inf | 1.76 | 0.76 | 2116 | 6.38 | 0.0 | 6.3 | 11.1 | 80.9 | 163.7 | 22.3 | 8.5 | 80.9 | 163.7 | 8.5 | 0.0 | 1.41 | 0.145 | 0.49 | 0.2 | 52.5 |
| batch2_cost_2stage | 288 | 79.4 | 79.6 | 20.4 | 0.25 | 0.7 | 39.2 | 35.7 | 80.7 | inf | 1.78 | 0.72 | 1965 | 5.85 | 0.0 | 0.0 | 9.2 | 46.2 | 106.7 | 19.4 | 4.7 | 46.2 | 106.7 | 4.7 | 0.0 | 2.12 | 0.164 | 0.45 | 0.4 | 94.9 |
| service_planned | 288 | 72.8 | 74.0 | 26.0 | 1.77 | 5.0 | 42.8 | 36.2 | inf | inf | 1.76 | 0.77 | 2133 | 6.42 | 0.2 | 37.4 | 11.0 | 66.8 | inf | 26.4 | 15.0 | 66.8 | inf | 15.0 | 0.0 | 1.67 | 0.133 | 0.54 | 3.8 | 27.4 |
| service_planned_absolute | 288 | 60.1 | 62.0 | 38.0 | 3.32 | 9.4 | 44.6 | 40.0 | inf | inf | 1.74 | 0.79 | 2212 | 6.75 | 0.8 | 35.3 | 15.3 | 70.4 | inf | 40.7 | 12.4 | 70.4 | inf | 12.4 | 0.0 | 1.93 | 0.133 | 0.54 | 4.0 | 28.8 |
| service_planned_nohold | 288 | 81.0 | 82.7 | 17.3 | 2.07 | 5.9 | 40.9 | 34.6 | inf | inf | 1.75 | 0.78 | 2154 | 6.51 | 0.1 | 20.9 | 9.5 | 90.0 | 176.0 | 17.5 | 8.8 | 90.0 | 176.0 | 8.8 | 0.0 | 1.69 | 0.134 | 0.54 | 3.9 | 29.6 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +25.4 ±4.2* | -25.6 ±4.3* | -0.57 ±0.54* | -7.5 ±2.2* | +28.4 ±14.7* (1 inf) | -0.28 ±0.10* | -6.9 ±4.0* | +88.4 ±17.0* | +0.009 ±0.014 |
| batch2_cost_2stage | +24.3 ±4.9* | -23.2 ±4.9* | -2.16 ±1.24* | -7.0 ±1.9* | -17.6 ±10.1* (1 inf) | -0.81 ±0.12* | -10.7 ±3.6* | +31.4 ±23.8* | +0.028 ±0.017* |
| service_planned | +17.7 ±4.4* | -17.6 ±4.1* | -0.64 ±0.77 | -6.5 ±1.6* | +7.9 ±6.5* (1 inf) | -0.24 ±0.14* | -0.4 ±3.2 | +51.8 ±13.4* (1 inf) | -0.002 ±0.012 |
| service_planned_absolute | +5.1 ±3.5* | -5.6 ±3.1* | +0.91 ±1.27 | -2.7 ±1.4* | +10.7 ±11.9 (2 inf) | +0.09 ±0.16 | -3.0 ±3.1 | +51.3 ±16.1* (1 inf) | -0.003 ±0.011 |
| service_planned_nohold | +26.0 ±4.6* | -26.4 ±4.6* | -0.34 ±0.74 | -8.2 ±2.2* | +39.1 ±18.9* (1 inf) | -0.15 ±0.14* | -6.6 ±4.3* | +100.7 ±15.8* | -0.001 ±0.014 |

## spike

1 city; ~288 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 288 | 51.2 | 52.8 | 47.2 | 3.30 | 9.3 | 49.5 | 45.2 | inf | inf | 1.69 | 0.77 | 2134 | 6.71 | 19.6 | 69.1 | 19.6 | 69.1 | inf | 48.6 | 25.1 | 69.1 | inf | 25.1 | 0.0 | 0.08 | 0.140 | 0.51 | 0.1 | 1.6 |
| single_cost_2stage | 288 | 77.7 | 80.3 | 19.7 | 3.31 | 9.4 | 43.5 | 35.1 | inf | inf | 1.69 | 0.74 | 2055 | 6.46 | 0.0 | 11.5 | 10.1 | 120.8 | inf | 25.4 | 12.1 | 120.8 | inf | 12.1 | 0.0 | 1.19 | 0.154 | 0.46 | 0.3 | 69.6 |
| batch2_cost_2stage | 288 | 74.7 | 75.2 | 24.8 | 0.64 | 1.8 | 42.2 | 36.6 | 102.7 | inf | 1.72 | 0.70 | 1906 | 5.85 | 0.0 | 0.0 | 9.7 | 67.0 | 140.1 | 25.5 | 8.8 | 67.0 | 140.1 | 8.8 | 0.0 | 2.60 | 0.175 | 0.42 | 0.4 | 90.9 |
| service_planned | 288 | 66.8 | 68.4 | 31.6 | 2.48 | 7.0 | 45.7 | 37.8 | inf | inf | 1.70 | 0.76 | 2084 | 6.51 | 0.1 | 53.1 | 11.8 | 75.8 | inf | 34.9 | 20.9 | 75.8 | inf | 20.9 | 0.0 | 1.46 | 0.137 | 0.51 | 2.6 | 36.7 |
| service_planned_absolute | 288 | 54.0 | 56.5 | 43.5 | 4.66 | 13.2 | 46.6 | 42.6 | inf | inf | 1.67 | 0.77 | 2155 | 6.86 | 1.2 | 41.0 | 18.0 | 96.5 | inf | 47.0 | 16.9 | 96.5 | inf | 16.9 | 0.0 | 1.83 | 0.136 | 0.50 | 3.6 | 36.0 |
| service_planned_nohold | 288 | 77.1 | 79.8 | 20.2 | 3.42 | 9.7 | 43.9 | 35.0 | inf | inf | 1.68 | 0.77 | 2118 | 6.67 | 0.1 | 59.3 | 8.6 | 127.7 | inf | 23.8 | 12.5 | 127.7 | inf | 12.5 | 0.0 | 1.57 | 0.134 | 0.52 | 2.6 | 29.9 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +26.5 ±4.4* | -27.5 ±4.7* | +0.00 ±1.01 | -10.1 ±2.5* | +50.7 ±17.1* (4 inf) | -0.25 ±0.18* | -13.0 ±5.9* | +72.9 ±9.9* (3 inf) | +0.014 ±0.014 |
| batch2_cost_2stage | +23.5 ±5.0* | -22.3 ±4.9* | -2.66 ±1.44* | -8.7 ±1.9* | -2.5 ±12.0 (2 inf) | -0.86 ±0.16* | -16.3 ±6.0* | +52.3 ±10.6* (2 inf) | +0.035 ±0.017* |
| service_planned | +15.6 ±3.2* | -15.6 ±3.2* | -0.83 ±0.78* | -7.4 ±1.8* | +12.9 ±2.4* (2 inf) | -0.21 ±0.13* | -4.2 ±3.8* | +33.0 ±11.2* (2 inf) | -0.003 ±0.012 |
| service_planned_absolute | +2.8 ±3.1 | -3.7 ±3.3* | +1.36 ±1.07* | -2.6 ±1.6* | +27.3 ±28.7 (5 inf) | +0.14 ±0.15 | -8.2 ±4.9* | +57.8 ±21.4* (3 inf) | -0.004 ±0.011 |
| service_planned_nohold | +25.9 ±4.7* | -26.9 ±5.0* | +0.12 ±0.72 | -10.2 ±2.0* | +61.4 ±7.6* (2 inf) | -0.05 ±0.13 | -12.6 ±6.2* | +86.3 ±6.4* (2 inf) | -0.006 ±0.013 |

## undersupply

1 city; ~225 measured orders, ~143 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 50.3 | 52.6 | 47.4 | 4.82 | 10.9 | 48.6 | 45.6 | inf | inf | 1.78 | 0.81 | 1726 | 6.77 | 20.4 | 71.2 | 20.4 | 71.2 | inf | 49.1 | 21.5 | 71.2 | inf | 21.5 | 0.0 | 0.07 | 0.130 | 0.54 | 0.1 | 0.8 |
| single_cost_2stage | 225 | 77.5 | 81.1 | 18.9 | 4.46 | 10.0 | 42.1 | 36.1 | inf | inf | 1.78 | 0.79 | 1702 | 6.66 | 0.0 | 9.9 | 11.8 | 111.1 | inf | 24.1 | 11.4 | 111.1 | inf | 11.4 | 0.0 | 1.38 | 0.145 | 0.49 | 0.5 | 32.3 |
| batch2_cost_2stage | 225 | 75.7 | 77.0 | 23.0 | 1.85 | 4.2 | 41.5 | 37.4 | 102.6 | inf | 1.82 | 0.75 | 1592 | 6.08 | 0.0 | 0.1 | 11.3 | 60.2 | 136.4 | 24.4 | 8.2 | 60.2 | 136.4 | 8.2 | 0.0 | 2.38 | 0.166 | 0.44 | 0.5 | 71.5 |
| service_planned | 225 | 67.5 | 69.8 | 30.2 | 3.60 | 8.2 | 45.5 | 38.0 | inf | inf | 1.80 | 0.79 | 1693 | 6.56 | 0.8 | 51.1 | 12.8 | 80.3 | inf | 32.5 | 19.9 | 80.3 | inf | 19.9 | 0.0 | 1.43 | 0.130 | 0.54 | 2.6 | 17.9 |
| service_planned_absolute | 225 | 52.7 | 56.2 | 43.8 | 6.69 | 15.0 | 46.5 | 43.4 | inf | inf | 1.75 | 0.80 | 1741 | 6.94 | 2.0 | 43.0 | 18.8 | inf | inf | 47.6 | 17.1 | inf | inf | 17.1 | 0.0 | 1.78 | 0.130 | 0.54 | 2.7 | 16.9 |
| service_planned_nohold | 225 | 77.3 | 81.1 | 18.9 | 4.77 | 10.7 | 41.5 | 35.5 | inf | inf | 1.78 | 0.80 | 1717 | 6.74 | 0.6 | 29.6 | 10.6 | 118.5 | inf | 21.7 | 11.2 | 118.5 | inf | 11.2 | 0.0 | 1.52 | 0.129 | 0.54 | 2.4 | 16.6 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +27.2 ±4.3* | -28.5 ±5.2* | -0.36 ±1.16 | -9.5 ±2.9* | +43.7 ±23.7* (5 inf) | -0.10 ±0.13 | -10.0 ±5.9* | +93.1 ±32.1* (3 inf) | +0.016 ±0.019 |
| batch2_cost_2stage | +25.3 ±4.3* | -24.4 ±4.5* | -2.97 ±1.57* | -8.2 ±2.7* | -11.4 ±10.4* (5 inf) | -0.68 ±0.12* | -13.2 ±5.4* | +40.9 ±7.2* (3 inf) | +0.036 ±0.020* |
| service_planned | +17.2 ±2.1* | -17.2 ±2.4* | -1.22 ±0.62* | -7.6 ±2.2* | +15.1 ±6.1* (5 inf) | -0.20 ±0.10* | -1.6 ±3.8 | +40.5 ±19.3* (3 inf) | +0.000 ±0.014 |
| service_planned_absolute | +2.3 ±2.0* | -3.6 ±2.1* | +1.88 ±0.64* | -2.2 ±1.2* | +13.3 ±21.6 (7 inf) | +0.18 ±0.09* | -4.4 ±4.3* | +46.9 ±17.9* (5 inf) | +0.000 ±0.011 |
| service_planned_nohold | +27.0 ±4.6* | -28.5 ±5.4* | -0.05 ±0.77 | -10.1 ±2.9* | +54.2 ±28.0* (5 inf) | -0.03 ±0.09 | -10.3 ±5.9* | +108.5 ±13.0* (3 inf) | -0.001 ±0.012 |

## sprawl

1 city; ~182 measured orders, ~171 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 182 | 44.6 | 46.3 | 53.7 | 4.03 | 7.3 | 51.4 | 47.6 | inf | inf | 1.22 | 0.75 | 2052 | 9.83 | 11.8 | 61.6 | 11.8 | 61.6 | inf | 33.6 | 13.0 | 61.6 | inf | 13.0 | 0.0 | 0.11 | 0.153 | 0.49 | 0.0 | 0.3 |
| single_cost_2stage | 182 | 61.6 | 63.8 | 36.2 | 3.47 | 6.4 | 46.5 | 40.4 | inf | inf | 1.22 | 0.71 | 1931 | 9.20 | 0.0 | 4.7 | 7.7 | 81.7 | inf | 18.7 | 10.2 | 81.7 | inf | 10.2 | 0.0 | 1.28 | 0.186 | 0.40 | 0.3 | 20.2 |
| batch2_cost_2stage | 182 | 60.6 | 62.2 | 37.8 | 2.59 | 4.8 | 46.8 | 41.6 | inf | inf | 1.23 | 0.68 | 1835 | 8.69 | 0.0 | 0.1 | 8.5 | 66.3 | inf | 21.1 | 9.1 | 66.3 | inf | 9.1 | 0.0 | 1.66 | 0.204 | 0.36 | 0.8 | 45.1 |
| service_planned | 182 | 56.0 | 58.0 | 42.0 | 3.65 | 6.6 | 49.6 | 42.4 | inf | inf | 1.23 | 0.73 | 1974 | 9.42 | 0.5 | 57.4 | 6.7 | 75.3 | inf | 24.0 | 15.8 | 75.3 | inf | 15.8 | 0.0 | 0.73 | 0.154 | 0.48 | 0.6 | 8.7 |
| service_planned_absolute | 182 | 47.6 | 50.0 | 50.0 | 5.10 | 9.2 | 51.0 | 47.7 | inf | inf | 1.21 | 0.74 | 2030 | 9.81 | 1.6 | 44.6 | 11.1 | 68.7 | inf | 35.8 | 14.1 | 68.7 | inf | 14.1 | 0.0 | 0.78 | 0.152 | 0.48 | 0.7 | 14.2 |
| service_planned_nohold | 182 | 58.9 | 61.7 | 38.3 | 4.61 | 8.3 | 47.9 | 41.3 | inf | inf | 1.21 | 0.74 | 2008 | 9.66 | 0.4 | 46.0 | 6.0 | 93.5 | inf | 18.9 | 11.4 | 93.5 | inf | 11.4 | 0.0 | 0.75 | 0.156 | 0.48 | 0.6 | 13.5 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +17.0 ±3.0* | -17.4 ±3.4* | -0.56 ±1.29 | -7.2 ±2.3* | +22.6 ±22.7 (3 inf) | -0.64 ±0.26* | -2.8 ±3.7 | +79.7 ±19.8* (4 inf) | +0.033 ±0.015* |
| batch2_cost_2stage | +16.1 ±2.6* | -15.8 ±2.4* | -1.44 ±2.00 | -6.1 ±1.5* | +6.7 ±13.9 (3 inf) | -1.15 ±0.27* | -3.9 ±3.9 | +46.8 ±21.5* (4 inf) | +0.051 ±0.017* |
| service_planned | +11.4 ±3.4* | -11.7 ±3.3* | -0.38 ±1.68 | -5.2 ±2.0* | +18.5 ±12.1* (3 inf) | -0.41 ±0.23* | +2.9 ±4.1 | +30.2 ±17.8* (4 inf) | +0.001 ±0.009 |
| service_planned_absolute | +3.0 ±2.6* | -3.7 ±2.5* | +1.06 ±1.52 | +0.1 ±2.3 | +11.5 ±29.9 (7 inf) | -0.02 ±0.25 | +1.1 ±3.4 | +38.8 ±33.1* (4 inf) | -0.001 ±0.009 |
| service_planned_nohold | +14.3 ±3.9* | -15.4 ±4.1* | +0.58 ±1.47 | -6.3 ±2.2* | +45.1 ±30.8* (4 inf) | -0.17 ±0.24 | -1.6 ±4.4 | +79.3 ±17.5* (4 inf) | +0.002 ±0.011 |

## parcel

1 city; ~306 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 306 | 91.9 | 95.1 | 4.9 | 3.58 | 10.9 | 44.9 | 42.1 | inf | inf | 1.87 | 0.80 | 2332 | 6.61 | 16.7 | 64.8 | 16.7 | 64.8 | inf | 41.5 | 17.4 | 64.8 | inf | 17.4 | 0.0 | 0.08 | 0.141 | 0.49 | 0.1 | 1.8 |
| single_cost_2stage | 306 | 95.1 | 97.9 | 2.1 | 2.82 | 8.6 | 43.2 | 39.7 | inf | inf | 1.88 | 0.77 | 2211 | 6.22 | 0.0 | 39.6 | 15.1 | 63.6 | inf | 38.6 | 16.1 | 63.6 | inf | 16.1 | 0.0 | 1.12 | 0.131 | 0.52 | 0.3 | 57.8 |
| batch2_cost_2stage | 306 | 99.8 | 99.8 | 0.2 | 0.00 | 0.0 | 33.7 | 31.6 | 57.6 | 69.3 | 1.92 | 0.69 | 1925 | 5.30 | 0.0 | 0.0 | 5.5 | 27.8 | 48.5 | 11.6 | 1.6 | 27.8 | 48.5 | 1.6 | 0.0 | 1.00 | 0.176 | 0.43 | 0.4 | 49.7 |
| service_planned | 306 | 90.6 | 95.0 | 5.0 | 4.82 | 14.7 | 45.0 | 43.1 | inf | inf | 1.84 | 0.79 | 2291 | 6.57 | 5.7 | 58.5 | 17.4 | inf | inf | 45.7 | 18.0 | inf | inf | 18.0 | 0.0 | 1.24 | 0.132 | 0.54 | 3.9 | 27.3 |
| service_planned_absolute | 306 | 95.0 | 97.9 | 2.1 | 2.99 | 9.1 | 44.3 | 42.2 | inf | inf | 1.88 | 0.79 | 2270 | 6.41 | 6.3 | 52.1 | 17.7 | 65.8 | inf | 49.3 | 16.5 | 65.8 | inf | 16.5 | 0.0 | 1.16 | 0.133 | 0.53 | 4.2 | 32.6 |
| service_planned_nohold | 306 | 95.6 | 98.3 | 1.7 | 2.78 | 8.5 | 41.6 | 38.5 | inf | inf | 1.88 | 0.78 | 2231 | 6.29 | 3.9 | 50.4 | 13.5 | 63.7 | inf | 36.2 | 15.1 | 63.7 | inf | 15.1 | 0.0 | 0.92 | 0.138 | 0.53 | 4.1 | 30.4 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +3.2 ±3.0* | -2.7 ±2.7* | -0.76 ±0.98 | -2.4 ±1.0* | -6.3 ±4.7* (2 inf) | -0.39 ±0.14* | -1.3 ±1.6 | +18.3 ±12.2* (2 inf) | -0.010 ±0.014 |
| batch2_cost_2stage | +7.9 ±5.5* | -4.7 ±3.2* | -3.58 ±2.66* | -10.5 ±3.1* | -32.3 ±8.1* (2 inf) | -1.31 ±0.13* | -15.7 ±6.8* | -27.5 ±10.1* (2 inf) | +0.035 ±0.025* |
| service_planned | -1.3 ±2.0 | +0.2 ±1.3 | +1.24 ±0.98* | +1.0 ±2.3 | -2.8 ±4.4 (4 inf) | -0.04 ±0.08 | +0.6 ±2.2 | +0.8 ±7.0 (3 inf) | -0.009 ±0.009 |
| service_planned_absolute | +3.1 ±2.9* | -2.7 ±2.9 | -0.59 ±0.66 | +0.1 ±1.0 | -4.3 ±6.9 (2 inf) | -0.20 ±0.07* | -0.8 ±2.5 | +18.3 ±16.3* (2 inf) | -0.008 ±0.011 |
| service_planned_nohold | +3.7 ±2.8* | -3.2 ±2.5* | -0.80 ±0.83 | -3.6 ±1.3* | -7.7 ±2.9* (2 inf) | -0.33 ±0.06* | -2.3 ±2.2* | +17.3 ±20.4 (2 inf) | -0.003 ±0.014 |

## messy

1 city; ~225 measured orders, ~182 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 41.9 | 43.7 | 56.3 | 4.30 | 9.4 | 52.8 | 50.1 | inf | inf | 1.37 | 0.79 | 1818 | 7.31 | 17.5 | 63.4 | 17.5 | 63.4 | inf | 43.8 | 19.5 | 63.4 | inf | 19.5 | 0.0 | 0.16 | 0.170 | 0.44 | 0.0 | 0.8 |
| single_cost_2stage | 225 | 63.1 | 66.0 | 34.0 | 4.42 | 9.6 | 47.5 | 40.2 | inf | inf | 1.37 | 0.76 | 1747 | 7.03 | 0.0 | 2.2 | 9.8 | 94.8 | inf | 21.0 | 10.9 | 94.8 | inf | 10.9 | 0.0 | 1.95 | 0.177 | 0.42 | 0.7 | 54.1 |
| batch2_cost_2stage | 225 | 59.9 | 61.7 | 38.3 | 3.03 | 6.6 | 47.7 | 41.6 | inf | inf | 1.38 | 0.74 | 1673 | 6.67 | 0.0 | 0.0 | 9.5 | 65.7 | inf | 24.3 | 9.2 | 65.7 | inf | 9.2 | 0.0 | 3.31 | 0.198 | 0.38 | 0.9 | 103.4 |
| service_planned | 225 | 56.6 | 58.9 | 41.1 | 3.90 | 8.4 | 50.2 | 41.8 | inf | inf | 1.37 | 0.78 | 1767 | 7.07 | 0.4 | 54.8 | 8.0 | 82.2 | 139.2 | 27.0 | 20.1 | 82.2 | 139.2 | 20.1 | 0.0 | 1.29 | 0.169 | 0.45 | 1.8 | 17.1 |
| service_planned_absolute | 225 | 43.4 | 46.4 | 53.6 | 6.51 | 14.1 | 52.6 | 49.3 | inf | inf | 1.34 | 0.79 | 1832 | 7.52 | 2.0 | 51.8 | 16.3 | 89.3 | inf | 45.0 | 17.6 | 89.3 | inf | 17.6 | 0.0 | 1.52 | 0.164 | 0.46 | 2.0 | 20.2 |
| service_planned_nohold | 225 | 65.0 | 68.7 | 31.3 | 5.45 | 11.8 | 47.3 | 38.6 | inf | inf | 1.35 | 0.79 | 1795 | 7.28 | 0.2 | 41.5 | 6.5 | 122.4 | inf | 17.2 | 11.4 | 122.4 | inf | 11.4 | 0.0 | 1.34 | 0.172 | 0.43 | 1.8 | 18.8 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +21.2 ±4.4* | -22.3 ±4.6* | +0.11 ±0.91 | -9.9 ±3.9* | +42.8 ±25.1* (4 inf) | -0.27 ±0.21* | -8.6 ±6.5* | +74.1 ±26.7* (3 inf) | +0.007 ±0.017 |
| batch2_cost_2stage | +17.9 ±4.8* | -18.0 ±4.8* | -1.27 ±1.50 | -8.4 ±3.9* | +8.6 ±14.1 (4 inf) | -0.64 ±0.21* | -10.2 ±6.2* | +48.2 ±29.2* (3 inf) | +0.028 ±0.016* |
| service_planned | +14.7 ±4.8* | -15.2 ±4.5* | -0.40 ±1.66 | -8.3 ±3.3* | +21.6 ±17.7* (5 inf) | -0.23 ±0.20* | +0.7 ±4.8 | +63.0 ±24.0* (2 inf) | -0.001 ±0.015 |
| service_planned_absolute | +1.5 ±3.6 | -2.7 ±3.4 | +2.21 ±1.16* | -0.8 ±2.6 | +28.4 ±40.3 (6 inf) | +0.21 ±0.15* | -1.8 ±5.2 | +65.9 ±41.0* (4 inf) | -0.005 ±0.013 |
| service_planned_nohold | +23.1 ±6.0* | -25.1 ±6.0* | +1.15 ±1.35 | -11.4 ±4.0* | +68.3 ±61.4* (6 inf) | -0.03 ±0.20 | -8.0 ±6.3* | +100.6 ±25.1* (3 inf) | +0.002 ±0.011 |

## v4_low

1 city; ~115 measured orders, ~95 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 115 | 71.5 | 71.6 | 28.4 | 0.09 | 0.1 | 39.2 | 36.4 | 69.4 | 78.1 | 1.39 | 0.70 | 1004 | 7.60 | 6.7 | 28.1 | 6.7 | 28.1 | 41.9 | 16.9 | 1.4 | 28.1 | 41.9 | 1.4 | 0.0 | 0.09 | 0.154 | 0.47 | 0.0 | 0.9 |
| single_cost_2stage | 115 | 85.8 | 85.9 | 14.1 | 0.17 | 0.2 | 35.3 | 33.1 | 64.9 | 102.1 | 1.39 | 0.65 | 931 | 7.02 | 0.0 | 1.4 | 5.5 | 30.0 | 58.9 | 8.4 | 2.3 | 30.0 | 58.9 | 2.3 | 0.0 | 0.87 | 0.188 | 0.38 | 0.5 | 16.2 |
| batch2_cost_2stage | 115 | 86.3 | 86.3 | 13.7 | 0.00 | 0.0 | 34.7 | 32.8 | 57.8 | 76.1 | 1.39 | 0.62 | 875 | 6.59 | 0.0 | 0.0 | 5.1 | 23.4 | 45.0 | 8.0 | 1.0 | 23.4 | 45.0 | 1.0 | 0.0 | 0.77 | 0.215 | 0.30 | 1.1 | 21.0 |
| service_planned | 115 | 81.1 | 81.2 | 18.8 | 0.18 | 0.2 | 36.8 | 33.7 | 69.1 | inf | 1.39 | 0.68 | 954 | 7.20 | 0.0 | 10.5 | 4.2 | 30.4 | 67.2 | 10.5 | 3.8 | 30.4 | 67.2 | 3.8 | 0.0 | 0.99 | 0.159 | 0.44 | 0.5 | 10.4 |
| service_planned_absolute | 115 | 77.8 | 78.1 | 21.9 | 0.51 | 0.6 | 37.7 | 34.7 | 70.4 | inf | 1.39 | 0.68 | 967 | 7.31 | 0.1 | 14.1 | 5.1 | 31.2 | 61.4 | 14.7 | 3.8 | 31.2 | 61.4 | 3.8 | 0.0 | 1.04 | 0.156 | 0.44 | 0.5 | 10.4 |
| service_planned_nohold | 115 | 82.0 | 82.3 | 17.7 | 0.36 | 0.4 | 37.0 | 33.2 | 72.3 | inf | 1.39 | 0.68 | 966 | 7.29 | 0.0 | 8.2 | 4.2 | 33.4 | 95.5 | 8.4 | 3.3 | 33.4 | 95.5 | 3.3 | 0.0 | 1.00 | 0.160 | 0.44 | 0.5 | 10.3 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +14.2 ±3.0* | -14.3 ±3.1* | +0.07 ±0.36 | -3.4 ±1.4* | -4.5 ±10.1 | -0.58 ±0.40* | +0.9 ±1.5 | +17.0 ±25.7 | +0.034 ±0.023* |
| batch2_cost_2stage | +14.8 ±2.9* | -14.7 ±2.9* | -0.09 ±0.21 | -3.6 ±1.5* | -11.6 ±6.1* | -1.01 ±0.32* | -0.4 ±1.7 | +3.1 ±12.6 | +0.062 ±0.033* |
| service_planned | +9.6 ±2.0* | -9.6 ±1.9* | +0.09 ±0.38 | -2.7 ±1.3* | -0.3 ±8.6 | -0.40 ±0.31* | +2.4 ±1.7* | +25.3 ±15.5* | +0.005 ±0.022 |
| service_planned_absolute | +6.2 ±4.7* | -6.5 ±4.3* | +0.42 ±0.71 | -1.7 ±1.7* | +1.0 ±8.8 | -0.29 ±0.39 | +2.4 ±2.5 | +19.5 ±21.2 | +0.002 ±0.020 |
| service_planned_nohold | +10.5 ±2.0* | -10.7 ±1.8* | +0.26 ±0.53 | -3.2 ±1.1* | +2.9 ±11.3 | -0.30 ±0.36 | +1.9 ±1.4* | +53.6 ±34.8* | +0.006 ±0.018 |

## v4_very_high

1 city; ~342 measured orders, ~189 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 342 | 37.5 | 42.4 | 57.6 | 12.35 | 42.1 | 56.0 | 55.8 | inf | inf | 1.90 | 0.83 | 2327 | 6.47 | 31.1 | inf | 31.1 | inf | inf | 64.4 | 39.4 | inf | inf | 39.4 | 0.0 | 0.07 | 0.133 | 0.53 | 0.1 | 2.3 |
| single_cost_2stage | 342 | 70.9 | 79.4 | 20.6 | 10.73 | 36.5 | 43.2 | 38.6 | inf | inf | 1.93 | 0.82 | 2319 | 6.35 | 0.0 | 31.3 | 15.1 | inf | inf | 35.5 | 18.1 | inf | inf | 18.1 | 0.0 | 1.32 | 0.120 | 0.56 | 0.2 | 108.9 |
| batch2_cost_2stage | 342 | 69.6 | 73.2 | 26.8 | 5.15 | 17.5 | 44.1 | 39.7 | inf | inf | 2.02 | 0.80 | 2229 | 5.82 | 0.0 | 0.3 | 14.0 | inf | inf | 33.0 | 12.6 | inf | inf | 12.6 | 0.0 | 3.10 | 0.144 | 0.50 | 0.4 | 203.5 |
| service_planned | 342 | 54.2 | 60.1 | 39.9 | 10.31 | 35.1 | 51.7 | 44.5 | inf | inf | 1.94 | 0.82 | 2311 | 6.31 | 2.0 | inf | 21.3 | inf | inf | 48.9 | 33.2 | inf | inf | 33.2 | 0.0 | 1.61 | 0.125 | 0.56 | 9.5 | 47.9 |
| service_planned_absolute | 342 | 41.3 | 47.3 | 52.7 | 13.54 | 46.1 | 49.5 | 49.4 | inf | inf | 1.88 | 0.83 | 2348 | 6.61 | 8.0 | 61.4 | 26.3 | inf | inf | 63.0 | 25.0 | inf | inf | 25.0 | 0.0 | 2.09 | 0.125 | 0.55 | 10.6 | 54.6 |
| service_planned_nohold | 342 | 71.9 | 80.1 | 19.9 | 10.32 | 35.1 | 42.2 | 38.0 | inf | inf | 1.94 | 0.82 | 2314 | 6.32 | 1.3 | inf | 14.8 | inf | inf | 33.8 | 17.0 | inf | inf | 17.0 | 0.0 | 1.72 | 0.129 | 0.54 | 10.0 | 63.2 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +33.4 ±5.5* | -36.9 ±6.3* | -1.62 ±1.08* | -17.2 ±5.8* | n/a (10 inf) | -0.12 ±0.08* | -21.3 ±6.0* | +126.6 ±259.6 (8 inf) | -0.013 ±0.010* |
| batch2_cost_2stage | +32.1 ±4.6* | -30.8 ±4.7* | -7.20 ±1.78* | -16.1 ±5.3* | -21.5 ±- (9 inf) | -0.66 ±0.09* | -26.8 ±5.4* | +23.8 ±209.2 (8 inf) | +0.011 ±0.011* |
| service_planned | +16.7 ±2.7* | -17.6 ±2.4* | -2.04 ±1.18* | -11.3 ±2.9* | +40.4 ±- (9 inf) | -0.17 ±0.05* | -6.2 ±3.0* | +31.8 ±216.0 (8 inf) | -0.008 ±0.011 |
| service_planned_absolute | +3.8 ±1.9* | -4.8 ±2.2* | +1.20 ±0.96* | -6.4 ±3.2* | n/a (10 inf) | +0.13 ±0.08* | -14.5 ±5.1* | n/a (10 inf) | -0.008 ±0.013 |
| service_planned_nohold | +34.4 ±5.1* | -37.7 ±6.0* | -2.03 ±1.41* | -17.8 ±5.6* | +123.3 ±- (9 inf) | -0.15 ±0.07* | -22.5 ±6.1* | +121.6 ±196.7 (8 inf) | -0.004 ±0.010 |

## v4_geo_centre

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 80.3 | 80.3 | 19.7 | 0.04 | 0.1 | 36.0 | 33.7 | 60.2 | 73.8 | 1.42 | 0.70 | 1920 | 7.23 | 4.7 | 23.3 | 4.7 | 23.3 | 34.4 | 7.8 | 0.5 | 23.3 | 34.4 | 0.5 | 0.0 | 0.09 | 0.167 | 0.46 | 0.0 | 0.9 |
| single_cost_2stage | 225 | 89.4 | 89.4 | 10.6 | 0.00 | 0.0 | 34.5 | 32.3 | 57.5 | 86.8 | 1.42 | 0.65 | 1813 | 6.82 | 0.0 | 0.0 | 5.7 | 23.1 | 54.5 | 5.7 | 1.4 | 23.1 | 54.5 | 1.4 | 0.0 | 1.20 | 0.215 | 0.34 | 0.3 | 31.7 |
| batch2_cost_2stage | 225 | 89.3 | 89.3 | 10.7 | 0.00 | 0.0 | 33.2 | 32.0 | 49.7 | 65.1 | 1.41 | 0.62 | 1697 | 6.39 | 0.0 | 0.0 | 3.5 | 17.3 | 39.4 | 3.6 | 0.3 | 17.3 | 39.4 | 0.3 | 0.0 | 0.92 | 0.221 | 0.32 | 0.5 | 34.8 |
| service_planned | 225 | 87.8 | 87.8 | 12.2 | 0.04 | 0.1 | 33.7 | 31.1 | 57.1 | 90.5 | 1.41 | 0.68 | 1865 | 7.02 | 0.0 | 5.3 | 3.2 | 20.6 | 61.6 | 4.5 | 2.0 | 20.6 | 61.6 | 2.0 | 0.0 | 1.48 | 0.177 | 0.44 | 1.3 | 18.1 |
| service_planned_absolute | 225 | 86.0 | 86.0 | 14.0 | 0.04 | 0.1 | 33.8 | 31.5 | 56.4 | 77.6 | 1.41 | 0.68 | 1870 | 7.04 | 0.0 | 6.4 | 3.3 | 21.2 | 47.2 | 6.1 | 1.4 | 21.2 | 47.2 | 1.4 | 0.0 | 1.43 | 0.178 | 0.43 | 1.2 | 16.3 |
| service_planned_nohold | 225 | 88.4 | 88.4 | 11.6 | 0.00 | 0.0 | 33.7 | 31.0 | 55.5 | 93.5 | 1.41 | 0.68 | 1865 | 7.02 | 0.0 | 4.7 | 3.1 | 18.7 | 77.1 | 3.7 | 1.6 | 18.7 | 77.1 | 1.6 | 0.0 | 1.49 | 0.178 | 0.45 | 1.2 | 17.3 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +9.1 ±2.8* | -9.0 ±2.8* | -0.04 ±0.10 | -1.4 ±0.7* | -2.7 ±6.4 | -0.41 ±0.09* | +0.9 ±0.6* | +20.1 ±14.3* | +0.048 ±0.021* |
| batch2_cost_2stage | +9.0 ±2.9* | -9.0 ±2.8* | -0.04 ±0.10 | -1.7 ±0.6* | -10.5 ±3.5* | -0.84 ±0.14* | -0.3 ±0.6 | +5.0 ±8.3 | +0.053 ±0.026* |
| service_planned | +7.5 ±3.3* | -7.5 ±3.3* | +0.00 ±0.00 | -2.6 ±0.7* | -3.1 ±6.6 | -0.21 ±0.13* | +1.5 ±1.3* | +27.3 ±18.5* | +0.010 ±0.021 |
| service_planned_absolute | +5.7 ±2.4* | -5.7 ±2.4* | +0.00 ±0.00 | -2.3 ±0.7* | -3.8 ±4.5 | -0.19 ±0.12* | +0.9 ±0.7* | +12.8 ±7.9* | +0.011 ±0.019 |
| service_planned_nohold | +8.1 ±3.3* | -8.1 ±3.3* | -0.04 ±0.10 | -2.8 ±0.8* | -4.8 ±4.6* | -0.21 ±0.13* | +1.1 ±0.8* | +42.7 ±29.0* | +0.011 ±0.018 |

## v4_geo_polycentric

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 79.0 | 79.1 | 20.9 | 0.04 | 0.1 | 36.2 | 33.9 | 60.5 | 78.1 | 1.41 | 0.70 | 1903 | 7.17 | 4.0 | 24.3 | 4.0 | 24.3 | 36.6 | 8.9 | 0.5 | 24.3 | 36.6 | 0.5 | 0.0 | 0.08 | 0.163 | 0.48 | 0.0 | 0.9 |
| single_cost_2stage | 225 | 90.4 | 90.4 | 9.6 | 0.00 | 0.0 | 32.9 | 30.8 | 53.1 | 77.2 | 1.42 | 0.63 | 1744 | 6.56 | 0.0 | 0.6 | 4.4 | 20.8 | 48.6 | 4.9 | 0.8 | 20.8 | 48.6 | 0.8 | 0.0 | 0.72 | 0.197 | 0.40 | 0.3 | 25.1 |
| batch2_cost_2stage | 225 | 92.3 | 92.3 | 7.7 | 0.00 | 0.0 | 31.7 | 30.1 | 47.3 | 62.7 | 1.42 | 0.61 | 1641 | 6.18 | 0.0 | 0.0 | 3.5 | 18.2 | 37.6 | 3.8 | 0.3 | 18.2 | 37.6 | 0.3 | 0.0 | 0.49 | 0.217 | 0.35 | 0.5 | 33.1 |
| service_planned | 225 | 86.9 | 87.0 | 13.0 | 0.04 | 0.1 | 33.7 | 31.2 | 58.3 | 79.4 | 1.42 | 0.67 | 1816 | 6.84 | 0.0 | 5.8 | 2.7 | 22.6 | 55.0 | 5.5 | 1.6 | 22.6 | 55.0 | 1.6 | 0.0 | 1.02 | 0.169 | 0.46 | 0.8 | 15.7 |
| service_planned_absolute | 225 | 86.0 | 86.0 | 14.0 | 0.00 | 0.0 | 33.8 | 31.1 | 57.9 | 75.3 | 1.42 | 0.67 | 1823 | 6.86 | 0.0 | 7.6 | 2.7 | 22.4 | 42.7 | 6.3 | 1.0 | 22.4 | 42.7 | 1.0 | 0.0 | 1.02 | 0.168 | 0.46 | 0.8 | 14.8 |
| service_planned_nohold | 225 | 87.7 | 87.7 | 12.3 | 0.04 | 0.1 | 33.7 | 31.1 | 57.5 | 90.8 | 1.42 | 0.67 | 1819 | 6.85 | 0.0 | 5.5 | 2.7 | 20.9 | 70.2 | 4.8 | 1.6 | 20.9 | 70.2 | 1.6 | 0.0 | 1.02 | 0.171 | 0.46 | 0.8 | 14.5 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +11.4 ±2.6* | -11.3 ±2.6* | -0.04 ±0.10 | -3.1 ±1.0* | -7.4 ±4.8* | -0.60 ±0.18* | +0.4 ±0.8 | +12.0 ±21.0 | +0.034 ±0.018* |
| batch2_cost_2stage | +13.3 ±2.6* | -13.3 ±2.5* | -0.04 ±0.10 | -3.8 ±0.9* | -13.2 ±2.5* | -0.99 ±0.12* | -0.2 ±0.6 | +1.0 ±8.8 | +0.054 ±0.015* |
| service_planned | +7.9 ±2.8* | -7.9 ±2.8* | +0.00 ±0.00 | -2.7 ±1.0* | -2.1 ±6.6 | -0.33 ±0.14* | +1.1 ±1.0* | +18.3 ±10.2* | +0.006 ±0.017 |
| service_planned_absolute | +7.0 ±2.7* | -7.0 ±2.7* | -0.04 ±0.10 | -2.7 ±0.9* | -2.6 ±5.2 | -0.31 ±0.15* | +0.5 ±0.8 | +6.1 ±6.8 | +0.005 ±0.023 |
| service_planned_nohold | +8.6 ±2.6* | -8.6 ±2.6* | +0.00 ±0.00 | -2.8 ±1.0* | -3.0 ±6.7 | -0.32 ±0.15* | +1.1 ±1.0* | +33.6 ±21.5* | +0.008 ±0.017 |

## v4_geo_corridor

1 city; ~225 measured orders, ~187 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 82.8 | 82.8 | 17.2 | 0.00 | 0.0 | 34.4 | 31.9 | 59.3 | 77.1 | 1.42 | 0.68 | 1803 | 6.79 | 2.5 | 24.0 | 2.5 | 24.0 | 37.3 | 8.4 | 0.7 | 24.0 | 37.3 | 0.7 | 0.0 | 0.09 | 0.162 | 0.47 | 0.0 | 0.7 |
| single_cost_2stage | 225 | 93.1 | 93.1 | 6.9 | 0.00 | 0.0 | 30.7 | 28.8 | 48.5 | 70.9 | 1.42 | 0.60 | 1590 | 5.98 | 0.0 | 0.5 | 3.8 | 18.8 | 49.1 | 4.1 | 0.8 | 18.8 | 49.1 | 0.8 | 0.0 | 0.61 | 0.217 | 0.33 | 0.2 | 21.0 |
| batch2_cost_2stage | 225 | 94.0 | 94.0 | 6.0 | 0.00 | 0.0 | 30.1 | 28.7 | 46.2 | 58.1 | 1.42 | 0.57 | 1479 | 5.57 | 0.0 | 0.0 | 3.2 | 19.5 | 44.3 | 4.7 | 0.3 | 19.5 | 44.3 | 0.3 | 0.0 | 0.56 | 0.247 | 0.24 | 0.5 | 31.7 |
| service_planned | 225 | 90.3 | 90.4 | 9.6 | 0.04 | 0.1 | 31.6 | 29.3 | 51.8 | 78.6 | 1.42 | 0.64 | 1662 | 6.26 | 0.0 | 5.6 | 2.0 | 19.8 | 50.7 | 4.4 | 1.5 | 19.8 | 50.7 | 1.5 | 0.0 | 0.97 | 0.173 | 0.45 | 0.8 | 14.3 |
| service_planned_absolute | 225 | 89.4 | 89.4 | 10.6 | 0.00 | 0.0 | 31.7 | 29.5 | 53.1 | 70.2 | 1.42 | 0.64 | 1662 | 6.25 | 0.0 | 6.8 | 2.1 | 20.5 | 43.1 | 5.6 | 1.0 | 20.5 | 43.1 | 1.0 | 0.0 | 0.99 | 0.167 | 0.48 | 0.7 | 15.2 |
| service_planned_nohold | 225 | 91.2 | 91.3 | 8.7 | 0.09 | 0.2 | 31.6 | 29.1 | 51.2 | 89.0 | 1.42 | 0.64 | 1664 | 6.27 | 0.0 | 5.3 | 1.8 | 17.8 | 62.8 | 4.1 | 1.5 | 17.8 | 62.8 | 1.5 | 0.0 | 0.97 | 0.173 | 0.45 | 0.7 | 14.3 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +10.3 ±2.6* | -10.3 ±2.6* | +0.00 ±0.00 | -3.1 ±1.0* | -10.8 ±3.7* | -0.81 ±0.14* | +0.1 ±0.3 | +11.8 ±17.9 | +0.055 ±0.007* |
| batch2_cost_2stage | +11.2 ±4.8* | -11.2 ±4.8* | +0.00 ±0.00 | -3.2 ±1.4* | -13.1 ±3.6* | -1.22 ±0.11* | -0.4 ±0.5 | +7.0 ±25.4 | +0.085 ±0.014* |
| service_planned | +7.5 ±1.8* | -7.6 ±1.8* | +0.04 ±0.10 | -2.5 ±0.8* | -7.5 ±2.1* | -0.53 ±0.13* | +0.8 ±0.6* | +13.4 ±8.6* | +0.011 ±0.016 |
| service_planned_absolute | +6.6 ±2.1* | -6.6 ±2.1* | +0.00 ±0.00 | -2.4 ±0.8* | -6.2 ±3.0* | -0.53 ±0.15* | +0.3 ±0.3 | +5.8 ±4.2* | +0.005 ±0.013 |
| service_planned_nohold | +8.4 ±2.0* | -8.5 ±2.1* | +0.09 ±0.13 | -2.8 ±0.9* | -8.1 ±2.9* | -0.52 ±0.14* | +0.7 ±0.5* | +25.5 ±20.3* | +0.011 ±0.016 |

## v4_spike_sharp

1 city; ~301 measured orders, ~189 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 301 | 43.6 | 46.0 | 54.0 | 5.43 | 16.1 | 54.1 | 50.8 | inf | inf | 1.72 | 0.79 | 2212 | 6.83 | 27.3 | 82.3 | 27.3 | 82.3 | inf | 56.4 | 35.0 | 82.3 | inf | 35.0 | 0.0 | 0.08 | 0.145 | 0.49 | 0.1 | 3.7 |
| single_cost_2stage | 301 | 73.8 | 76.8 | 23.2 | 3.97 | 11.8 | 47.0 | 36.0 | inf | inf | 1.74 | 0.75 | 2108 | 6.41 | 0.0 | 45.0 | 11.7 | 137.6 | inf | 29.3 | 15.1 | 137.6 | inf | 15.1 | 0.0 | 1.12 | 0.147 | 0.48 | 0.3 | 121.4 |
| batch2_cost_2stage | 301 | 72.4 | 73.3 | 26.7 | 1.22 | 3.6 | 44.0 | 37.9 | inf | inf | 1.78 | 0.71 | 1956 | 5.81 | 0.0 | 0.0 | 11.2 | 84.2 | 141.3 | 28.9 | 10.8 | 84.2 | 141.3 | 10.8 | 0.0 | 2.95 | 0.166 | 0.45 | 0.5 | 219.0 |
| service_planned | 301 | 60.3 | 62.6 | 37.4 | 3.81 | 11.4 | 49.2 | 40.1 | inf | inf | 1.74 | 0.77 | 2138 | 6.50 | 0.7 | 64.6 | 15.4 | 86.0 | inf | 41.7 | 27.4 | 86.0 | inf | 27.4 | 0.0 | 1.39 | 0.139 | 0.51 | 3.4 | 50.6 |
| service_planned_absolute | 301 | 49.6 | 52.5 | 47.5 | 5.82 | 17.3 | 48.0 | 45.4 | inf | inf | 1.71 | 0.78 | 2197 | 6.79 | 3.9 | 40.1 | 23.9 | 121.2 | inf | 53.1 | 18.5 | 121.2 | inf | 18.5 | 0.0 | 1.85 | 0.137 | 0.52 | 3.9 | 33.6 |
| service_planned_nohold | 301 | 74.6 | 78.1 | 21.9 | 4.54 | 13.5 | 46.4 | 35.5 | inf | inf | 1.73 | 0.77 | 2153 | 6.58 | 0.2 | 110.8 | 9.7 | 142.7 | inf | 27.0 | 15.1 | 142.7 | inf | 15.1 | 0.0 | 1.46 | 0.138 | 0.52 | 4.3 | 52.5 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +30.2 ±4.3* | -30.8 ±4.5* | -1.45 ±1.07* | -14.7 ±3.2* | +49.9 ±21.9* (5 inf) | -0.42 ±0.14* | -19.9 ±6.2* | +73.6 ±5.7* (4 inf) | +0.002 ±0.014 |
| batch2_cost_2stage | +28.8 ±4.5* | -27.2 ±4.3* | -4.20 ±1.67* | -12.9 ±3.2* | -6.6 ±19.5 (5 inf) | -1.02 ±0.17* | -24.2 ±5.9* | +35.7 ±28.6* (4 inf) | +0.021 ±0.020* |
| service_planned | +16.7 ±3.4* | -16.6 ±3.4* | -1.62 ±1.06* | -10.6 ±2.4* | +6.3 ±10.6 (5 inf) | -0.33 ±0.13* | -7.5 ±3.9* | +36.2 ±14.3* (4 inf) | -0.006 ±0.014 |
| service_planned_absolute | +6.0 ±2.6* | -6.5 ±2.8* | +0.39 ±0.82 | -5.3 ±2.1* | +34.3 ±31.8* (5 inf) | -0.03 ±0.12 | -16.5 ±5.9* | +72.1 ±28.5* (4 inf) | -0.008 ±0.010 |
| service_planned_nohold | +31.0 ±4.3* | -32.1 ±4.4* | -0.89 ±1.59 | -15.3 ±3.0* | +54.1 ±20.2* (5 inf) | -0.24 ±0.15* | -19.8 ±5.5* | +77.5 ±17.3* (4 inf) | -0.007 ±0.013 |

## v4_spike_local

1 city; ~309 measured orders, ~189 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 309 | 43.3 | 47.6 | 52.4 | 9.13 | 28.1 | 57.2 | 51.5 | inf | inf | 1.71 | 0.79 | 2234 | 6.92 | 26.0 | inf | 26.0 | inf | inf | 54.8 | 39.3 | inf | inf | 39.3 | 0.0 | 0.08 | 0.145 | 0.50 | 0.1 | 6.3 |
| single_cost_2stage | 309 | 70.7 | 77.1 | 22.9 | 8.32 | 25.7 | 46.7 | 37.2 | inf | inf | 1.72 | 0.75 | 2132 | 6.55 | 0.0 | 42.6 | 11.6 | inf | inf | 32.4 | 19.4 | inf | inf | 19.4 | 0.0 | 1.18 | 0.152 | 0.48 | 0.3 | 108.8 |
| batch2_cost_2stage | 309 | 69.7 | 72.5 | 27.5 | 4.00 | 12.4 | 46.0 | 38.6 | inf | inf | 1.78 | 0.73 | 2043 | 6.04 | 0.0 | 0.0 | 11.7 | 125.5 | inf | 30.6 | 14.8 | 125.5 | inf | 14.8 | 0.0 | 2.95 | 0.172 | 0.44 | 0.7 | 236.2 |
| service_planned | 309 | 57.4 | 61.3 | 38.7 | 6.59 | 20.3 | 51.6 | 41.6 | inf | inf | 1.75 | 0.78 | 2169 | 6.57 | 0.7 | 87.5 | 16.0 | inf | inf | 44.6 | 31.7 | inf | inf | 31.7 | 0.0 | 1.41 | 0.139 | 0.52 | 5.4 | 79.5 |
| service_planned_absolute | 309 | 46.6 | 51.6 | 48.4 | 9.86 | 30.4 | 48.3 | 47.5 | inf | inf | 1.70 | 0.78 | 2215 | 6.91 | 4.6 | 44.8 | 25.7 | inf | inf | 55.4 | 21.9 | inf | inf | 21.9 | 0.0 | 1.94 | 0.138 | 0.54 | 6.8 | 76.4 |
| service_planned_nohold | 309 | 71.7 | 78.4 | 21.6 | 8.60 | 26.6 | 45.5 | 36.4 | inf | inf | 1.71 | 0.78 | 2172 | 6.70 | 0.2 | inf | 9.9 | inf | inf | 30.7 | 18.4 | inf | inf | 18.4 | 0.0 | 1.46 | 0.142 | 0.50 | 7.3 | 74.5 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +27.4 ±2.6* | -29.5 ±2.7* | -0.80 ±1.35 | -14.3 ±2.4* | +52.4 ±41.9* (8 inf) | -0.37 ±0.15* | -19.9 ±3.6* | +80.8 ±74.2* (8 inf) | +0.007 ±0.014 |
| batch2_cost_2stage | +26.4 ±3.9* | -25.0 ±4.0* | -5.12 ±1.42* | -12.9 ±2.7* | +4.3 ±174.9 (8 inf) | -0.88 ±0.16* | -24.5 ±3.6* | +52.0 ±70.7 (7 inf) | +0.026 ±0.021* |
| service_planned | +14.1 ±2.9* | -13.7 ±3.1* | -2.54 ±0.88* | -10.0 ±2.4* | -4.2 ±23.4 (8 inf) | -0.36 ±0.10* | -7.6 ±2.1* | +28.1 ±29.4 (7 inf) | -0.006 ±0.014 |
| service_planned_absolute | +3.3 ±2.0* | -4.1 ±2.2* | +0.73 ±0.99 | -4.1 ±2.1* | +18.1 ±259.8 (8 inf) | -0.02 ±0.09 | -17.4 ±3.1* | +59.6 ±326.6 (8 inf) | -0.008 ±0.019 |
| service_planned_nohold | +28.4 ±2.2* | -30.8 ±2.7* | -0.52 ±1.23 | -15.2 ±2.8* | +58.3 ±70.8 (8 inf) | -0.22 ±0.08* | -20.9 ±3.5* | +85.2 ±57.7* (8 inf) | -0.003 ±0.016 |

## v4_supply_remote

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 72.3 | 72.3 | 27.7 | 0.04 | 0.1 | 38.8 | 36.4 | 64.3 | 79.4 | 1.42 | 0.71 | 2018 | 7.60 | 8.3 | 28.4 | 8.3 | 28.4 | 39.1 | 16.5 | 1.5 | 28.4 | 39.1 | 1.5 | 0.0 | 0.09 | 0.169 | 0.46 | 0.0 | 1.4 |
| single_cost_2stage | 225 | 84.1 | 84.2 | 15.8 | 0.04 | 0.1 | 37.0 | 33.6 | 69.3 | 101.6 | 1.41 | 0.67 | 1916 | 7.22 | 0.0 | 0.4 | 7.6 | 33.3 | 76.8 | 10.5 | 2.5 | 33.3 | 76.8 | 2.5 | 0.0 | 1.46 | 0.211 | 0.34 | 0.2 | 38.6 |
| batch2_cost_2stage | 225 | 79.8 | 79.8 | 20.2 | 0.00 | 0.0 | 38.0 | 35.2 | 67.9 | 96.8 | 1.41 | 0.62 | 1766 | 6.65 | 0.0 | 0.0 | 8.3 | 31.6 | 87.1 | 15.3 | 2.6 | 31.6 | 87.1 | 2.6 | 0.0 | 1.88 | 0.253 | 0.25 | 0.7 | 71.0 |
| service_planned | 225 | 82.5 | 82.6 | 17.4 | 0.09 | 0.2 | 36.5 | 33.2 | 68.5 | 104.0 | 1.41 | 0.69 | 1960 | 7.39 | 0.1 | 9.5 | 5.5 | 29.6 | 75.9 | 9.1 | 3.5 | 29.6 | 75.9 | 3.5 | 0.0 | 1.56 | 0.181 | 0.43 | 1.6 | 17.1 |
| service_planned_absolute | 225 | 77.9 | 78.1 | 21.9 | 0.36 | 0.8 | 37.7 | 34.6 | 69.6 | inf | 1.41 | 0.70 | 1990 | 7.52 | 0.2 | 11.8 | 7.1 | 33.1 | 56.2 | 15.0 | 2.7 | 33.1 | 56.2 | 2.7 | 0.0 | 1.60 | 0.174 | 0.46 | 1.6 | 17.2 |
| service_planned_nohold | 225 | 83.6 | 83.7 | 16.3 | 0.22 | 0.5 | 36.3 | 32.7 | 66.5 | inf | 1.41 | 0.70 | 1978 | 7.47 | 0.1 | 7.5 | 5.3 | 24.2 | 108.2 | 7.1 | 2.7 | 24.2 | 108.2 | 2.7 | 0.0 | 1.58 | 0.184 | 0.44 | 1.6 | 16.5 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +11.9 ±5.3* | -11.9 ±5.3* | +0.00 ±0.00 | -2.9 ±1.2* | +5.0 ±13.1 | -0.39 ±0.18* | +1.0 ±1.6 | +37.7 ±19.9* | +0.042 ±0.023* |
| batch2_cost_2stage | +7.6 ±4.9* | -7.5 ±4.9* | -0.04 ±0.10 | -1.2 ±1.4 | +3.7 ±10.8 | -0.95 ±0.17* | +1.1 ±2.1 | +47.9 ±31.2* | +0.084 ±0.014* |
| service_planned | +10.3 ±3.9* | -10.3 ±3.9* | +0.05 ±0.24 | -3.2 ±1.3* | +4.2 ±3.1* | -0.21 ±0.09* | +2.0 ±1.3* | +36.7 ±8.4* | +0.013 ±0.016 |
| service_planned_absolute | +5.7 ±3.4* | -5.8 ±3.3* | +0.31 ±0.60 | -1.8 ±0.8* | +5.3 ±5.9 | -0.08 ±0.11 | +1.2 ±1.0* | +17.1 ±11.3* | +0.005 ±0.015 |
| service_planned_nohold | +11.3 ±5.1* | -11.5 ±5.2* | +0.18 ±0.22 | -3.8 ±1.6* | +2.3 ±5.8 | -0.13 ±0.12* | +1.2 ±2.1 | +69.1 ±25.1* | +0.015 ±0.016 |

## v4_supply_gap

1 city; ~225 measured orders, ~183 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 56.7 | 56.7 | 43.3 | 0.00 | 0.0 | 43.5 | 42.6 | 68.4 | 79.7 | 1.45 | 0.65 | 1780 | 6.70 | 17.6 | 36.0 | 17.6 | 36.0 | 47.2 | 42.4 | 2.9 | 36.0 | 47.2 | 2.9 | 0.0 | 0.10 | 0.237 | 0.32 | 0.1 | 1.3 |
| single_cost_2stage | 225 | 80.0 | 80.0 | 20.0 | 0.00 | 0.0 | 41.4 | 35.1 | 97.5 | 144.0 | 1.45 | 0.62 | 1695 | 6.38 | 0.0 | 11.7 | 10.3 | 60.9 | 127.3 | 19.6 | 6.6 | 60.9 | 127.3 | 6.6 | 0.0 | 1.44 | 0.247 | 0.29 | 0.4 | 63.0 |
| batch2_cost_2stage | 225 | 80.7 | 80.7 | 19.3 | 0.00 | 0.0 | 38.0 | 35.1 | 67.8 | 96.2 | 1.45 | 0.59 | 1582 | 5.95 | 0.0 | 0.0 | 9.4 | 36.4 | 80.4 | 17.6 | 3.7 | 36.4 | 80.4 | 3.7 | 0.0 | 2.08 | 0.261 | 0.27 | 0.5 | 134.5 |
| service_planned | 225 | 76.2 | 76.2 | 23.8 | 0.00 | 0.0 | 40.7 | 35.3 | 86.0 | 115.8 | 1.45 | 0.64 | 1712 | 6.45 | 0.4 | 26.1 | 9.6 | 53.5 | 105.7 | 22.2 | 9.6 | 53.5 | 105.7 | 9.6 | 0.0 | 1.54 | 0.229 | 0.32 | 2.8 | 31.3 |
| service_planned_absolute | 225 | 61.4 | 61.5 | 38.5 | 0.04 | 0.1 | 43.8 | 40.3 | 76.3 | 97.3 | 1.45 | 0.65 | 1771 | 6.66 | 1.3 | 30.4 | 16.0 | 42.2 | 69.4 | 39.3 | 6.6 | 42.2 | 69.4 | 6.6 | 0.0 | 1.81 | 0.228 | 0.32 | 3.0 | 29.6 |
| service_planned_nohold | 225 | 81.3 | 81.4 | 18.6 | 0.04 | 0.1 | 41.8 | 33.6 | 123.8 | 172.0 | 1.45 | 0.65 | 1746 | 6.57 | 0.2 | 18.8 | 7.6 | 80.2 | 136.2 | 15.6 | 6.9 | 80.2 | 136.2 | 6.9 | 0.0 | 1.63 | 0.225 | 0.32 | 2.7 | 31.3 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +23.3 ±7.0* | -23.3 ±7.0* | +0.00 ±0.00 | -7.5 ±2.9* | +29.1 ±19.1* | -0.32 ±0.14* | +3.6 ±1.3* | +80.1 ±11.4* | +0.011 ±0.021 |
| batch2_cost_2stage | +24.0 ±6.5* | -24.0 ±6.5* | +0.00 ±0.00 | -7.5 ±2.3* | -0.6 ±5.9 | -0.75 ±0.15* | +0.7 ±1.6 | +33.2 ±15.0* | +0.025 ±0.014* |
| service_planned | +19.5 ±7.0* | -19.5 ±7.0* | +0.00 ±0.00 | -7.3 ±2.1* | +17.6 ±3.4* | -0.25 ±0.10* | +6.7 ±1.7* | +58.5 ±8.3* | -0.007 ±0.010 |
| service_planned_absolute | +4.7 ±4.2* | -4.7 ±4.1* | +0.04 ±0.10 | -2.3 ±1.4* | +7.9 ±3.4* | -0.03 ±0.14 | +3.7 ±2.1* | +22.2 ±11.5* | -0.009 ±0.011 |
| service_planned_nohold | +24.6 ±7.9* | -24.6 ±7.9* | +0.04 ±0.10 | -9.0 ±2.2* | +55.4 ±13.0* | -0.13 ±0.09* | +4.0 ±1.5* | +89.0 ±7.4* | -0.011 ±0.012 |

## v4_sla30

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 36.8 | 36.8 | 63.2 | 0.09 | 0.2 | 35.9 | 33.7 | 59.4 | 77.6 | 1.42 | 0.70 | 1893 | 7.13 | 3.9 | 23.7 | 3.9 | 23.7 | 36.6 | 9.4 | 0.7 | 23.7 | 36.6 | 0.7 | 0.0 | 0.08 | 0.157 | 0.49 | 0.0 | 1.1 |
| single_cost_2stage | 225 | 52.8 | 52.8 | 47.2 | 0.00 | 0.0 | 32.9 | 29.5 | 58.8 | 84.7 | 1.42 | 0.63 | 1730 | 6.51 | 0.0 | 0.2 | 4.3 | 22.6 | 63.6 | 5.3 | 1.7 | 22.6 | 63.6 | 1.7 | 0.0 | 1.14 | 0.217 | 0.33 | 0.3 | 27.3 |
| batch2_cost_2stage | 225 | 51.0 | 51.0 | 49.0 | 0.00 | 0.0 | 33.3 | 29.9 | 58.9 | 86.2 | 1.42 | 0.63 | 1693 | 6.37 | 0.0 | 0.0 | 3.7 | 22.9 | 62.7 | 6.4 | 1.3 | 22.9 | 62.7 | 1.3 | 0.0 | 1.25 | 0.228 | 0.28 | 0.4 | 41.1 |
| service_planned | 225 | 50.9 | 50.9 | 49.1 | 0.09 | 0.2 | 34.5 | 29.8 | 69.3 | 95.5 | 1.41 | 0.68 | 1839 | 6.92 | 0.0 | 2.9 | 2.0 | 29.5 | 70.6 | 6.4 | 3.6 | 29.5 | 70.6 | 3.6 | 0.0 | 1.59 | 0.171 | 0.44 | 0.9 | 16.0 |
| service_planned_absolute | 225 | 49.1 | 49.2 | 50.8 | 0.18 | 0.4 | 34.8 | 30.5 | 66.3 | 84.7 | 1.41 | 0.68 | 1849 | 6.96 | 0.0 | 7.1 | 2.4 | 26.8 | 54.8 | 9.4 | 2.2 | 26.8 | 54.8 | 2.2 | 0.0 | 1.61 | 0.166 | 0.44 | 0.9 | 13.4 |
| service_planned_nohold | 225 | 50.7 | 50.7 | 49.3 | 0.13 | 0.3 | 34.6 | 29.9 | 70.0 | 113.3 | 1.41 | 0.68 | 1847 | 6.96 | 0.0 | 2.9 | 2.0 | 25.8 | 89.8 | 5.7 | 2.6 | 25.8 | 89.8 | 2.6 | 0.0 | 1.60 | 0.167 | 0.44 | 0.9 | 14.1 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +16.1 ±3.5* | -16.0 ±3.5* | -0.09 ±0.20 | -4.2 ±1.2* | -0.6 ±4.2 | -0.62 ±0.15* | +1.0 ±1.2 | +27.0 ±12.7* | +0.060 ±0.009* |
| batch2_cost_2stage | +14.2 ±2.0* | -14.2 ±2.0* | -0.09 ±0.20 | -3.8 ±0.9* | -0.6 ±5.4 | -0.76 ±0.20* | +0.6 ±1.2 | +26.1 ±14.6* | +0.071 ±0.009* |
| service_planned | +14.1 ±3.8* | -14.1 ±3.8* | -0.00 ±0.15 | -3.9 ±1.2* | +9.9 ±5.6* | -0.21 ±0.17* | +2.9 ±1.8* | +34.0 ±7.3* | +0.014 ±0.011* |
| service_planned_absolute | +12.4 ±2.9* | -12.4 ±2.9* | +0.09 ±0.20 | -3.2 ±0.9* | +6.9 ±5.4* | -0.17 ±0.23 | +1.4 ±1.7 | +18.2 ±9.9* | +0.010 ±0.016 |
| service_planned_nohold | +13.9 ±3.9* | -13.9 ±3.9* | +0.04 ±0.23 | -3.8 ±1.2* | +10.6 ±6.5* | -0.17 ±0.21 | +1.9 ±1.6* | +53.2 ±21.1* | +0.011 ±0.011 |

## v4_sla45_60

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 89.0 | 89.0 | 11.0 | 0.09 | 0.2 | 35.9 | 33.7 | 59.4 | 77.6 | 1.42 | 0.70 | 1893 | 7.13 | 3.9 | 23.7 | 3.9 | 23.7 | 36.6 | 9.4 | 0.7 | 23.7 | 36.6 | 0.7 | 0.0 | 0.08 | 0.157 | 0.49 | 0.0 | 1.4 |
| single_cost_2stage | 225 | 95.3 | 95.3 | 4.7 | 0.00 | 0.0 | 32.6 | 30.9 | 51.5 | 69.7 | 1.42 | 0.63 | 1719 | 6.47 | 0.0 | 0.3 | 4.7 | 20.1 | 44.4 | 5.2 | 0.7 | 20.1 | 44.4 | 0.7 | 0.0 | 0.71 | 0.214 | 0.31 | 0.3 | 24.7 |
| batch2_cost_2stage | 225 | 96.7 | 96.7 | 3.3 | 0.00 | 0.0 | 31.6 | 30.1 | 48.4 | 58.4 | 1.42 | 0.60 | 1624 | 6.11 | 0.0 | 0.0 | 3.8 | 18.0 | 33.9 | 3.8 | 0.1 | 18.0 | 33.9 | 0.1 | 0.0 | 0.52 | 0.238 | 0.24 | 0.5 | 32.0 |
| service_planned | 225 | 92.7 | 92.7 | 7.3 | 0.05 | 0.1 | 33.8 | 31.6 | 56.2 | 77.9 | 1.42 | 0.67 | 1811 | 6.82 | 0.0 | 8.5 | 2.9 | 20.2 | 49.3 | 6.3 | 0.8 | 20.2 | 49.3 | 0.8 | 0.0 | 1.01 | 0.174 | 0.44 | 0.9 | 13.7 |
| service_planned_absolute | 225 | 91.4 | 91.5 | 8.5 | 0.09 | 0.2 | 34.1 | 31.8 | 59.1 | 78.6 | 1.42 | 0.68 | 1824 | 6.87 | 0.0 | 10.3 | 3.0 | 23.1 | 41.0 | 7.7 | 1.0 | 23.1 | 41.0 | 1.0 | 0.0 | 1.00 | 0.170 | 0.45 | 0.8 | 21.9 |
| service_planned_nohold | 225 | 92.8 | 92.8 | 7.2 | 0.00 | 0.0 | 33.9 | 31.4 | 56.9 | 81.1 | 1.42 | 0.67 | 1816 | 6.83 | 0.0 | 8.1 | 2.8 | 19.3 | 61.0 | 5.0 | 1.0 | 19.3 | 61.0 | 1.0 | 0.0 | 1.00 | 0.171 | 0.46 | 0.9 | 18.8 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +6.3 ±2.5* | -6.2 ±2.3* | -0.09 ±0.20 | -2.8 ±0.7* | -7.9 ±4.4* | -0.66 ±0.16* | -0.0 ±1.5 | +7.8 ±10.4 | +0.057 ±0.008* |
| batch2_cost_2stage | +7.8 ±3.0* | -7.7 ±2.9* | -0.09 ±0.20 | -3.6 ±0.9* | -11.0 ±5.6* | -1.02 ±0.18* | -0.6 ±1.3 | -2.8 ±9.5 | +0.081 ±0.008* |
| service_planned | +3.7 ±1.9* | -3.7 ±1.8* | -0.04 ±0.24 | -2.1 ±0.8* | -3.2 ±3.6 | -0.31 ±0.17* | +0.1 ±0.9 | +12.7 ±14.3 | +0.017 ±0.012* |
| service_planned_absolute | +2.4 ±1.7* | -2.5 ±1.7* | +0.00 ±0.15 | -1.9 ±0.8* | -0.3 ±4.0 | -0.26 ±0.18* | +0.3 ±1.0 | +4.3 ±8.7 | +0.013 ±0.014 |
| service_planned_nohold | +3.8 ±2.6* | -3.7 ±2.5* | -0.09 ±0.20 | -2.3 ±0.9* | -2.5 ±5.7 | -0.30 ±0.17* | +0.3 ±1.1 | +24.4 ±21.0* | +0.014 ±0.012* |

## v4_parcel_sameday

1 city; ~306 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 306 | 96.4 | 100.0 | 0.0 | 3.58 | 10.9 | 44.9 | 42.1 | inf | inf | 1.87 | 0.80 | 2332 | 6.61 | 16.7 | 64.8 | 16.7 | 64.8 | inf | 41.5 | 17.4 | 64.8 | inf | 17.4 | 0.0 | 0.08 | 0.141 | 0.49 | 0.1 | 2.4 |
| single_cost_2stage | 306 | 97.0 | 100.0 | 0.0 | 2.99 | 9.1 | 43.9 | 39.8 | inf | inf | 1.88 | 0.77 | 2211 | 6.24 | 0.0 | 45.6 | 15.1 | 65.0 | inf | 38.6 | 16.8 | 65.0 | inf | 16.8 | 0.0 | 1.12 | 0.128 | 0.54 | 0.3 | 81.9 |
| batch2_cost_2stage | 306 | 100.0 | 100.0 | 0.0 | 0.00 | 0.0 | 33.7 | 31.7 | 58.0 | 69.1 | 1.92 | 0.69 | 1924 | 5.30 | 0.0 | 0.0 | 5.5 | 27.8 | 49.1 | 11.8 | 1.6 | 27.8 | 49.1 | 1.6 | 0.0 | 1.00 | 0.177 | 0.42 | 0.4 | 64.9 |
| service_planned | 306 | 94.6 | 100.0 | 0.0 | 5.38 | 16.4 | 45.0 | 43.2 | inf | inf | 1.84 | 0.79 | 2297 | 6.62 | 5.7 | inf | 17.4 | inf | inf | 45.7 | 17.9 | inf | inf | 17.9 | 0.0 | 1.24 | 0.134 | 0.53 | 3.4 | 27.7 |
| service_planned_absolute | 306 | 96.6 | 100.0 | 0.0 | 3.42 | 10.4 | 44.8 | 42.2 | inf | inf | 1.87 | 0.79 | 2268 | 6.43 | 6.3 | 56.5 | 17.7 | 66.7 | inf | 49.3 | 16.8 | 66.7 | inf | 16.8 | 0.0 | 1.11 | 0.134 | 0.53 | 3.2 | 17.0 |
| service_planned_nohold | 306 | 97.5 | 100.0 | 0.0 | 2.46 | 7.5 | 42.4 | 38.5 | inf | inf | 1.89 | 0.78 | 2236 | 6.28 | 4.0 | 55.2 | 13.5 | 61.6 | inf | 36.3 | 15.3 | 61.6 | inf | 15.3 | 0.0 | 0.86 | 0.139 | 0.53 | 3.0 | 17.7 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +0.6 ±1.0 | -0.0 ±0.1 | -0.59 ±1.02 | -2.3 ±0.7* | -3.2 ±5.3 (2 inf) | -0.38 ±0.15* | -0.5 ±1.1 | +5.2 ±5.7 (2 inf) | -0.013 ±0.013* |
| batch2_cost_2stage | +3.6 ±2.7* | -0.0 ±0.1 | -3.58 ±2.66* | -10.4 ±3.2* | -32.2 ±8.1* (2 inf) | -1.32 ±0.14* | -15.8 ±6.9* | -26.7 ±9.2* (2 inf) | +0.036 ±0.025* |
| service_planned | -1.8 ±1.7* | -0.0 ±0.1 | +1.80 ±1.72* | +1.1 ±2.5 | -1.0 ±6.1 (4 inf) | +0.01 ±0.11 | +0.6 ±2.2 | -2.3 ±7.0 (4 inf) | -0.007 ±0.009 |
| service_planned_absolute | +0.2 ±0.7 | -0.0 ±0.1 | -0.16 ±0.75 | +0.1 ±1.0 | -2.2 ±6.9 (2 inf) | -0.19 ±0.07* | -0.5 ±2.4 | +4.6 ±7.4 (2 inf) | -0.007 ±0.010 |
| service_planned_nohold | +1.1 ±1.3 | -0.0 ±0.0 | -1.12 ±1.25 | -3.6 ±1.3* | -1.3 ±11.0 (2 inf) | -0.33 ±0.08* | -2.1 ±2.1 | +0.6 ±9.1 (2 inf) | -0.002 ±0.013 |

## v4_deadline_mix

1 city; ~225 measured orders, ~187 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 72.4 | 72.4 | 27.6 | 0.05 | 0.1 | 35.0 | 32.4 | 60.4 | 75.7 | 1.42 | 0.69 | 1922 | 7.24 | 2.8 | 22.2 | 2.8 | 22.2 | 38.4 | 8.5 | 0.3 | 22.2 | 38.4 | 0.3 | 0.0 | 0.09 | 0.163 | 0.45 | 0.0 | 0.5 |
| single_cost_2stage | 225 | 78.5 | 78.5 | 21.5 | 0.00 | 0.0 | 31.6 | 29.3 | 53.6 | 77.2 | 1.42 | 0.62 | 1716 | 6.45 | 0.0 | 0.2 | 3.4 | 18.4 | 54.0 | 4.2 | 1.1 | 18.4 | 54.0 | 1.1 | 0.0 | 0.84 | 0.210 | 0.35 | 0.3 | 14.7 |
| batch2_cost_2stage | 225 | 79.6 | 79.6 | 20.4 | 0.00 | 0.0 | 30.7 | 28.9 | 50.2 | 62.7 | 1.42 | 0.60 | 1632 | 6.15 | 0.0 | 0.0 | 2.7 | 17.8 | 38.3 | 3.9 | 0.3 | 17.8 | 38.3 | 0.3 | 0.0 | 0.61 | 0.234 | 0.26 | 0.4 | 15.6 |
| service_planned | 225 | 76.6 | 76.6 | 23.4 | 0.04 | 0.1 | 33.2 | 29.7 | 64.0 | 87.8 | 1.42 | 0.67 | 1838 | 6.92 | 0.0 | 3.3 | 1.7 | 23.0 | 59.9 | 5.2 | 2.2 | 23.0 | 59.9 | 2.2 | 0.0 | 1.14 | 0.178 | 0.43 | 0.6 | 6.3 |
| service_planned_absolute | 225 | 75.7 | 75.8 | 24.2 | 0.05 | 0.1 | 33.4 | 30.1 | 60.7 | 77.1 | 1.42 | 0.67 | 1851 | 6.97 | 0.0 | 6.5 | 1.9 | 23.0 | 45.9 | 7.2 | 1.6 | 23.0 | 45.9 | 1.6 | 0.0 | 1.18 | 0.174 | 0.43 | 0.6 | 6.9 |
| service_planned_nohold | 225 | 76.8 | 76.9 | 23.1 | 0.04 | 0.1 | 33.2 | 29.6 | 63.1 | 95.6 | 1.42 | 0.67 | 1841 | 6.93 | 0.0 | 3.4 | 1.7 | 21.4 | 68.2 | 4.5 | 1.8 | 21.4 | 68.2 | 1.8 | 0.0 | 1.15 | 0.175 | 0.44 | 0.6 | 6.6 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +6.2 ±2.1* | -6.1 ±2.1* | -0.05 ±0.10 | -3.1 ±0.8* | -6.8 ±3.8* | -0.79 ±0.22* | +0.8 ±0.9 | +15.6 ±18.9 | +0.047 ±0.017* |
| batch2_cost_2stage | +7.2 ±1.7* | -7.2 ±1.7* | -0.05 ±0.10 | -3.5 ±1.0* | -10.1 ±3.4* | -1.09 ±0.20* | -0.0 ±0.4 | -0.1 ±12.2 | +0.070 ±0.019* |
| service_planned | +4.2 ±1.8* | -4.2 ±1.8* | -0.00 ±0.15 | -2.6 ±0.9* | +3.6 ±8.7 | -0.32 ±0.18* | +1.9 ±1.8* | +21.5 ±15.5* | +0.015 ±0.019 |
| service_planned_absolute | +3.4 ±1.4* | -3.4 ±1.4* | +0.00 ±0.00 | -2.2 ±1.0* | +0.4 ±3.2 | -0.27 ±0.19* | +1.3 ±1.5 | +7.5 ±8.1 | +0.011 ±0.020 |
| service_planned_nohold | +4.5 ±1.8* | -4.5 ±1.9* | -0.00 ±0.15 | -2.8 ±1.0* | +2.8 ±8.9 | -0.31 ±0.21* | +1.5 ±1.4* | +29.7 ±24.6* | +0.011 ±0.019 |

## v4_prep_lowvar

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 83.7 | 83.7 | 16.3 | 0.00 | 0.0 | 34.6 | 31.8 | 59.6 | 77.0 | 1.42 | 0.69 | 1948 | 7.33 | 2.4 | 21.3 | 2.4 | 21.3 | 37.1 | 6.9 | 0.4 | 21.3 | 37.1 | 0.4 | 0.0 | 0.09 | 0.163 | 0.48 | 0.0 | 0.2 |
| single_cost_2stage | 225 | 93.3 | 93.3 | 6.7 | 0.00 | 0.0 | 30.8 | 28.8 | 47.2 | 68.7 | 1.42 | 0.61 | 1696 | 6.38 | 0.0 | 0.1 | 4.0 | 16.9 | 41.3 | 3.2 | 0.4 | 16.9 | 41.3 | 0.4 | 0.0 | 0.55 | 0.228 | 0.28 | 0.3 | 14.0 |
| batch2_cost_2stage | 225 | 94.3 | 94.3 | 5.7 | 0.00 | 0.0 | 30.4 | 28.7 | 45.6 | 58.4 | 1.42 | 0.59 | 1625 | 6.12 | 0.0 | 0.0 | 3.2 | 15.3 | 29.9 | 1.6 | 0.1 | 15.3 | 29.9 | 0.1 | 0.0 | 0.44 | 0.241 | 0.27 | 0.4 | 16.5 |
| service_planned | 225 | 89.2 | 89.3 | 10.7 | 0.09 | 0.2 | 32.4 | 29.7 | 54.1 | 76.8 | 1.42 | 0.66 | 1811 | 6.82 | 0.0 | 5.6 | 2.1 | 18.2 | 50.1 | 3.7 | 1.3 | 18.2 | 50.1 | 1.3 | 0.0 | 0.99 | 0.169 | 0.44 | 0.6 | 5.6 |
| service_planned_absolute | 225 | 88.1 | 88.2 | 11.8 | 0.09 | 0.2 | 32.6 | 29.9 | 56.5 | 75.5 | 1.42 | 0.66 | 1817 | 6.84 | 0.0 | 6.2 | 2.3 | 20.2 | 36.0 | 5.0 | 0.3 | 20.2 | 36.0 | 0.3 | 0.0 | 1.02 | 0.165 | 0.45 | 0.6 | 5.7 |
| service_planned_nohold | 225 | 89.7 | 89.7 | 10.3 | 0.04 | 0.1 | 32.4 | 29.6 | 52.6 | 86.3 | 1.42 | 0.66 | 1813 | 6.82 | 0.0 | 5.5 | 2.2 | 16.0 | 59.7 | 3.1 | 1.1 | 16.0 | 59.7 | 1.1 | 0.0 | 1.00 | 0.172 | 0.43 | 0.7 | 8.5 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +9.5 ±2.2* | -9.5 ±2.2* | +0.00 ±0.00 | -3.0 ±0.7* | -12.4 ±3.1* | -0.95 ±0.16* | +0.0 ±0.4 | +4.3 ±10.4 | +0.065 ±0.012* |
| batch2_cost_2stage | +10.6 ±2.4* | -10.6 ±2.4* | +0.00 ±0.00 | -3.1 ±0.9* | -14.0 ±2.7* | -1.21 ±0.14* | -0.3 ±0.4 | -7.2 ±7.3 | +0.078 ±0.014* |
| service_planned | +5.5 ±2.2* | -5.6 ±2.2* | +0.09 ±0.13 | -2.1 ±1.1* | -5.5 ±3.7* | -0.51 ±0.19* | +0.9 ±0.9* | +13.0 ±9.8* | +0.006 ±0.018 |
| service_planned_absolute | +4.4 ±2.6* | -4.5 ±2.6* | +0.09 ±0.14 | -2.0 ±1.1* | -3.1 ±4.5 | -0.49 ±0.19* | -0.1 ±0.3 | -1.1 ±4.5 | +0.002 ±0.017 |
| service_planned_nohold | +5.9 ±2.2* | -6.0 ±2.2* | +0.04 ±0.10 | -2.2 ±1.1* | -7.0 ±3.6* | -0.51 ±0.19* | +0.7 ±0.6* | +22.6 ±16.9* | +0.010 ±0.018 |

## v4_prep_highvar

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 67.6 | 67.9 | 32.1 | 0.43 | 1.0 | 41.1 | 38.1 | 73.7 | inf | 1.41 | 0.73 | 1845 | 6.97 | 7.6 | 36.3 | 7.6 | 36.3 | 49.1 | 20.6 | 3.8 | 36.3 | 49.1 | 3.8 | 0.0 | 0.10 | 0.163 | 0.46 | 0.0 | 0.4 |
| single_cost_2stage | 225 | 80.4 | 80.5 | 19.5 | 0.22 | 0.5 | 38.3 | 33.6 | 82.5 | inf | 1.41 | 0.68 | 1761 | 6.64 | 0.0 | 1.3 | 6.7 | 34.5 | 93.0 | 11.0 | 3.5 | 34.5 | 93.0 | 3.5 | 0.0 | 1.37 | 0.195 | 0.38 | 0.3 | 33.3 |
| batch2_cost_2stage | 225 | 79.6 | 79.6 | 20.4 | 0.04 | 0.1 | 37.0 | 33.9 | 66.7 | 95.6 | 1.42 | 0.64 | 1662 | 6.26 | 0.0 | 0.0 | 6.1 | 30.4 | 77.4 | 13.2 | 2.2 | 30.4 | 77.4 | 2.2 | 0.0 | 1.39 | 0.220 | 0.34 | 0.5 | 48.9 |
| service_planned | 225 | 78.2 | 78.4 | 21.6 | 0.27 | 0.6 | 39.0 | 33.2 | 87.2 | inf | 1.41 | 0.71 | 1844 | 6.95 | 0.0 | 8.6 | 4.1 | 43.6 | 117.7 | 10.9 | 5.2 | 43.6 | 117.7 | 5.2 | 0.0 | 1.51 | 0.167 | 0.46 | 1.3 | 16.1 |
| service_planned_absolute | 225 | 74.3 | 74.7 | 25.3 | 0.56 | 1.3 | 39.7 | 34.4 | 89.1 | inf | 1.41 | 0.71 | 1870 | 7.07 | 0.0 | 13.3 | 4.8 | 43.9 | 110.3 | 14.7 | 6.4 | 43.9 | 110.3 | 6.4 | 0.0 | 1.52 | 0.163 | 0.46 | 1.3 | 15.2 |
| service_planned_nohold | 225 | 78.4 | 78.7 | 21.3 | 0.36 | 0.8 | 39.2 | 33.1 | 89.7 | inf | 1.41 | 0.71 | 1855 | 7.00 | 0.0 | 8.1 | 4.1 | 40.6 | 126.2 | 10.2 | 4.8 | 40.6 | 126.2 | 4.8 | 0.0 | 1.50 | 0.164 | 0.46 | 1.3 | 13.6 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +12.8 ±4.0* | -12.7 ±4.0* | -0.22 ±0.30 | -4.5 ±1.2* | +8.8 ±10.7 | -0.33 ±0.21* | -0.3 ±2.1 | +43.9 ±20.6* | +0.032 ±0.008* |
| batch2_cost_2stage | +12.0 ±3.5* | -11.7 ±3.3* | -0.39 ±0.44 | -4.2 ±1.3* | -7.0 ±4.5* | -0.71 ±0.26* | -1.6 ±3.1 | +28.2 ±19.3* | +0.058 ±0.017* |
| service_planned | +10.6 ±4.0* | -10.5 ±3.8* | -0.16 ±0.47 | -4.9 ±1.5* | +13.5 ±8.7* | -0.01 ±0.17 | +1.4 ±2.1 | +68.5 ±17.8* | +0.004 ±0.009 |
| service_planned_absolute | +6.7 ±2.4* | -6.8 ±2.4* | +0.13 ±0.46 | -3.8 ±1.2* | +15.4 ±12.3* | +0.10 ±0.21 | +2.6 ±1.3* | +61.2 ±26.5* | +0.001 ±0.015 |
| service_planned_nohold | +10.8 ±4.1* | -10.8 ±4.0* | -0.08 ±0.49 | -5.1 ±1.6* | +16.0 ±12.5* | +0.03 ±0.18 | +1.0 ±2.4 | +77.1 ±19.2* | +0.001 ±0.014 |

## v4_prep_optimistic

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 79.4 | 79.5 | 20.5 | 0.09 | 0.2 | 35.9 | 33.7 | 59.4 | 77.6 | 1.42 | 0.70 | 1893 | 7.13 | 3.9 | 23.7 | 3.9 | 23.7 | 36.6 | 9.4 | 0.7 | 23.7 | 36.6 | 0.7 | 0.0 | 0.08 | 0.157 | 0.49 | 0.0 | 0.6 |
| single_cost_2stage | 225 | 90.3 | 90.3 | 9.7 | 0.00 | 0.0 | 33.0 | 30.6 | 54.6 | 85.1 | 1.42 | 0.63 | 1700 | 6.39 | 0.0 | 0.5 | 4.6 | 19.5 | 47.5 | 4.6 | 1.0 | 19.5 | 47.5 | 1.0 | 0.0 | 0.77 | 0.201 | 0.36 | 0.3 | 18.8 |
| batch2_cost_2stage | 225 | 90.8 | 90.8 | 9.2 | 0.00 | 0.0 | 32.0 | 30.3 | 49.6 | 62.2 | 1.42 | 0.61 | 1595 | 6.00 | 0.0 | 0.0 | 3.5 | 18.0 | 33.4 | 3.4 | 0.1 | 18.0 | 33.4 | 0.1 | 0.0 | 0.56 | 0.235 | 0.26 | 0.4 | 21.8 |
| service_planned | 225 | 88.1 | 88.1 | 11.9 | 0.04 | 0.1 | 33.5 | 31.2 | 57.4 | 78.8 | 1.42 | 0.67 | 1788 | 6.73 | 0.0 | 5.8 | 2.6 | 22.2 | 52.9 | 5.1 | 1.6 | 22.2 | 52.9 | 1.6 | 0.0 | 1.13 | 0.172 | 0.45 | 0.8 | 8.8 |
| service_planned_absolute | 225 | 86.1 | 86.2 | 13.8 | 0.04 | 0.1 | 34.0 | 31.6 | 58.7 | 77.6 | 1.42 | 0.68 | 1810 | 6.81 | 0.0 | 8.1 | 2.8 | 21.8 | 42.1 | 7.0 | 0.5 | 21.8 | 42.1 | 0.5 | 0.0 | 1.12 | 0.168 | 0.47 | 0.8 | 9.4 |
| service_planned_nohold | 225 | 88.9 | 88.9 | 11.1 | 0.04 | 0.1 | 33.5 | 31.0 | 55.8 | 94.9 | 1.42 | 0.67 | 1792 | 6.75 | 0.0 | 5.1 | 2.6 | 18.9 | 72.0 | 4.2 | 1.5 | 18.9 | 72.0 | 1.5 | 0.0 | 1.13 | 0.171 | 0.46 | 0.8 | 10.0 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +10.9 ±3.3* | -10.8 ±3.2* | -0.09 ±0.20 | -3.1 ±0.9* | -4.9 ±5.6 | -0.74 ±0.17* | +0.3 ±1.4 | +10.9 ±14.0 | +0.044 ±0.016* |
| batch2_cost_2stage | +11.3 ±3.9* | -11.3 ±3.9* | -0.09 ±0.20 | -3.4 ±1.0* | -9.9 ±5.1* | -1.13 ±0.18* | -0.6 ±1.4 | -3.2 ±9.4 | +0.078 ±0.012* |
| service_planned | +8.7 ±3.4* | -8.7 ±3.4* | -0.04 ±0.10 | -2.6 ±1.0* | -2.1 ±4.2 | -0.40 ±0.14* | +0.9 ±1.4 | +16.3 ±5.3* | +0.015 ±0.015 |
| service_planned_absolute | +6.7 ±2.8* | -6.7 ±2.7* | -0.05 ±0.23 | -2.1 ±0.9* | -0.8 ±4.5 | -0.32 ±0.14* | -0.2 ±1.4 | +5.5 ±7.4 | +0.011 ±0.011 |
| service_planned_nohold | +9.4 ±3.7* | -9.4 ±3.6* | -0.04 ±0.10 | -2.7 ±1.1* | -3.7 ±5.4 | -0.38 ±0.13* | +0.7 ±1.5 | +35.3 ±11.4* | +0.014 ±0.018 |

## v4_slow_couriers

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 68.8 | 69.1 | 30.9 | 0.46 | 1.0 | 40.7 | 37.4 | 73.8 | inf | 1.41 | 0.73 | 1843 | 6.97 | 6.9 | 34.4 | 6.9 | 34.4 | 47.5 | 18.5 | 4.1 | 34.4 | 47.5 | 4.1 | 0.0 | 0.09 | 0.184 | 0.44 | 0.0 | 0.5 |
| single_cost_2stage | 225 | 81.3 | 81.7 | 18.3 | 0.49 | 1.1 | 37.3 | 34.1 | 71.1 | inf | 1.41 | 0.67 | 1715 | 6.48 | 0.0 | 1.5 | 6.8 | 30.7 | 82.5 | 9.8 | 2.7 | 30.7 | 82.5 | 2.7 | 0.0 | 1.12 | 0.209 | 0.37 | 0.3 | 25.7 |
| batch2_cost_2stage | 225 | 81.2 | 81.2 | 18.8 | 0.00 | 0.0 | 36.6 | 33.5 | 64.4 | 85.5 | 1.41 | 0.65 | 1638 | 6.17 | 0.0 | 0.0 | 5.7 | 26.8 | 62.4 | 10.7 | 1.8 | 26.8 | 62.4 | 1.8 | 0.0 | 1.03 | 0.222 | 0.31 | 0.5 | 43.7 |
| service_planned | 225 | 78.2 | 78.3 | 21.7 | 0.13 | 0.3 | 38.2 | 33.9 | 75.4 | 109.0 | 1.41 | 0.70 | 1782 | 6.71 | 0.0 | 8.8 | 4.9 | 35.9 | 79.9 | 10.4 | 4.8 | 35.9 | 79.9 | 4.8 | 0.0 | 1.42 | 0.174 | 0.43 | 1.2 | 10.2 |
| service_planned_absolute | 225 | 73.9 | 74.4 | 25.6 | 0.85 | 1.9 | 39.0 | 35.0 | 75.5 | inf | 1.40 | 0.71 | 1813 | 6.87 | 0.0 | 15.0 | 5.6 | 34.9 | 65.0 | 15.2 | 3.9 | 34.9 | 65.0 | 3.9 | 0.0 | 1.47 | 0.179 | 0.43 | 1.2 | 8.8 |
| service_planned_nohold | 225 | 79.5 | 79.8 | 20.2 | 0.40 | 0.9 | 38.2 | 33.5 | 79.0 | inf | 1.41 | 0.71 | 1792 | 6.77 | 0.0 | 8.6 | 4.6 | 31.4 | 110.9 | 8.3 | 3.5 | 31.4 | 110.9 | 3.5 | 0.0 | 1.41 | 0.179 | 0.43 | 1.2 | 11.1 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +12.5 ±3.8* | -12.6 ±3.8* | +0.03 ±0.42 | -3.3 ±1.7* | -2.7 ±7.2 | -0.49 ±0.25* | -1.4 ±2.4 | +35.0 ±21.4* | +0.025 ±0.012* |
| batch2_cost_2stage | +12.4 ±2.1* | -12.1 ±2.1* | -0.46 ±0.52 | -3.9 ±0.9* | -9.4 ±4.2* | -0.80 ±0.19* | -2.2 ±2.5 | +14.9 ±11.9* | +0.038 ±0.016* |
| service_planned | +9.5 ±2.5* | -9.3 ±2.4* | -0.33 ±0.54 | -3.5 ±1.2* | +1.6 ±6.0 | -0.25 ±0.18* | +0.7 ±1.6 | +32.5 ±12.0* | -0.010 ±0.021 |
| service_planned_absolute | +5.1 ±1.4* | -5.4 ±1.3* | +0.39 ±0.84 | -2.4 ±1.1* | +1.7 ±4.6 | -0.10 ±0.20 | -0.2 ±1.8 | +17.5 ±13.6* | -0.005 ±0.016 |
| service_planned_nohold | +10.8 ±3.5* | -10.8 ±3.4* | -0.06 ±0.47 | -3.9 ±1.4* | +5.1 ±10.2 | -0.20 ±0.16* | -0.6 ±2.6 | +63.5 ±19.6* | -0.005 ±0.016 |

## v4_incidents

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 67.6 | 67.8 | 32.2 | 0.39 | 0.9 | 40.4 | 37.6 | 71.6 | inf | 1.41 | 0.72 | 1843 | 6.96 | 7.3 | 32.8 | 7.3 | 32.8 | 47.9 | 17.9 | 3.3 | 32.8 | 47.9 | 3.3 | 0.0 | 0.09 | 0.162 | 0.46 | 0.0 | 0.3 |
| single_cost_2stage | 225 | 79.9 | 80.0 | 20.0 | 0.22 | 0.5 | 37.4 | 33.1 | 73.9 | 111.6 | 1.41 | 0.67 | 1724 | 6.50 | 0.0 | 0.7 | 6.2 | 31.1 | 78.4 | 10.2 | 2.8 | 31.1 | 78.4 | 2.8 | 0.0 | 1.12 | 0.204 | 0.35 | 0.3 | 27.9 |
| batch2_cost_2stage | 225 | 81.8 | 81.9 | 18.1 | 0.13 | 0.3 | 36.0 | 33.5 | 63.1 | 86.3 | 1.41 | 0.64 | 1635 | 6.16 | 0.0 | 0.0 | 5.3 | 25.6 | 55.8 | 9.0 | 1.3 | 25.6 | 55.8 | 1.3 | 0.0 | 0.98 | 0.221 | 0.31 | 0.5 | 43.0 |
| service_planned | 225 | 77.1 | 77.3 | 22.7 | 0.22 | 0.5 | 37.9 | 33.6 | 74.4 | 108.6 | 1.41 | 0.70 | 1785 | 6.73 | 0.0 | 9.8 | 4.5 | 32.7 | 83.0 | 10.3 | 4.3 | 32.7 | 83.0 | 4.3 | 0.0 | 1.37 | 0.160 | 0.46 | 1.2 | 16.2 |
| service_planned_absolute | 225 | 74.1 | 74.4 | 25.6 | 0.53 | 1.2 | 38.6 | 34.5 | 74.2 | inf | 1.40 | 0.71 | 1810 | 6.84 | 0.0 | 14.4 | 5.1 | 33.5 | 67.4 | 14.3 | 3.4 | 33.5 | 67.4 | 3.4 | 0.0 | 1.39 | 0.160 | 0.46 | 1.1 | 15.9 |
| service_planned_nohold | 225 | 78.7 | 79.0 | 21.0 | 0.36 | 0.8 | 37.9 | 33.1 | 77.0 | 142.6 | 1.41 | 0.71 | 1801 | 6.80 | 0.0 | 7.9 | 4.4 | 29.6 | 105.2 | 7.9 | 3.4 | 29.6 | 105.2 | 3.4 | 0.0 | 1.40 | 0.157 | 0.48 | 1.2 | 15.8 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +12.2 ±5.7* | -12.2 ±5.7* | -0.17 ±0.44 | -4.5 ±2.1* | +2.3 ±8.6 | -0.46 ±0.19* | -0.6 ±1.6 | +30.6 ±21.9* | +0.043 ±0.017* |
| batch2_cost_2stage | +14.2 ±5.4* | -14.1 ±5.3* | -0.26 ±0.36 | -4.1 ±1.8* | -8.5 ±7.7* | -0.80 ±0.23* | -2.0 ±2.2 | +7.9 ±14.1 | +0.059 ±0.022* |
| service_planned | +9.5 ±5.0* | -9.4 ±4.9* | -0.17 ±0.42 | -4.0 ±2.0* | +2.8 ±6.2 | -0.23 ±0.16* | +1.0 ±0.9* | +35.2 ±11.7* | -0.002 ±0.013 |
| service_planned_absolute | +6.4 ±3.5* | -6.6 ±3.6* | +0.14 ±0.45 | -3.1 ±1.5* | +2.6 ±6.9 | -0.12 ±0.17 | +0.1 ±1.2 | +19.5 ±14.8* | -0.002 ±0.013 |
| service_planned_nohold | +11.1 ±5.5* | -11.1 ±5.5* | -0.03 ±0.34 | -4.4 ±2.2* | +5.4 ±7.2 | -0.17 ±0.15* | +0.1 ±1.5 | +57.3 ±21.4* | -0.005 ±0.013 |

## v4_midday_warm

1 city; ~163 measured orders, ~155 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 163 | 84.0 | 84.0 | 16.0 | 0.00 | 0.0 | 34.8 | 33.1 | 53.6 | 64.1 | 1.48 | 0.70 | 1567 | 6.83 | 6.4 | 19.5 | 6.4 | 19.5 | 26.8 | 5.4 | 0.0 | 19.5 | 26.8 | 0.0 | 0.0 | 0.02 | 0.151 | 0.50 | 0.0 | 0.8 |
| single_cost_2stage | 163 | 91.8 | 91.8 | 8.2 | 0.00 | 0.0 | 32.6 | 31.0 | 48.9 | 70.5 | 1.48 | 0.64 | 1487 | 6.48 | 0.0 | 0.0 | 6.4 | 18.9 | 40.1 | 4.9 | 0.4 | 18.9 | 40.1 | 0.4 | 0.0 | 1.05 | 0.170 | 0.45 | 0.2 | 31.9 |
| batch2_cost_2stage | 163 | 92.7 | 92.7 | 7.3 | 0.00 | 0.0 | 31.7 | 30.5 | 47.5 | 60.2 | 1.48 | 0.62 | 1406 | 6.12 | 0.0 | 0.0 | 4.7 | 18.2 | 34.3 | 3.4 | 0.3 | 18.2 | 34.3 | 0.3 | 0.0 | 0.73 | 0.199 | 0.38 | 0.4 | 41.4 |
| service_planned | 163 | 89.0 | 89.0 | 11.0 | 0.00 | 0.0 | 33.3 | 31.5 | 52.2 | 82.3 | 1.48 | 0.68 | 1564 | 6.81 | 0.0 | 4.8 | 4.4 | 17.8 | 49.3 | 3.9 | 1.0 | 17.8 | 49.3 | 1.0 | 0.0 | 1.42 | 0.156 | 0.51 | 1.4 | 16.0 |
| service_planned_absolute | 163 | 88.2 | 88.2 | 11.8 | 0.00 | 0.0 | 33.4 | 31.6 | 54.1 | 73.9 | 1.48 | 0.68 | 1561 | 6.80 | 0.0 | 4.9 | 4.9 | 19.1 | 42.4 | 4.7 | 0.7 | 19.1 | 42.4 | 0.7 | 0.0 | 1.48 | 0.156 | 0.50 | 1.4 | 15.9 |
| service_planned_nohold | 163 | 89.0 | 89.0 | 11.0 | 0.00 | 0.0 | 33.2 | 31.2 | 51.7 | 84.2 | 1.48 | 0.68 | 1567 | 6.83 | 0.0 | 4.8 | 4.4 | 17.5 | 51.8 | 3.8 | 1.0 | 17.5 | 51.8 | 1.0 | 0.0 | 1.44 | 0.154 | 0.51 | 1.4 | 16.6 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +7.8 ±3.4* | -7.8 ±3.4* | +0.00 ±0.00 | -2.1 ±0.8* | -4.7 ±3.2* | -0.35 ±0.22* | +0.4 ±0.4* | +13.2 ±12.2* | +0.019 ±0.013* |
| batch2_cost_2stage | +8.7 ±3.2* | -8.7 ±3.2* | +0.00 ±0.00 | -2.6 ±1.2* | -6.1 ±2.5* | -0.70 ±0.24* | +0.3 ±0.4 | +7.5 ±10.5 | +0.048 ±0.014* |
| service_planned | +5.1 ±3.9* | -5.1 ±3.9* | +0.00 ±0.00 | -1.6 ±0.8* | -1.4 ±4.0 | -0.01 ±0.14 | +1.0 ±0.7* | +22.5 ±10.3* | +0.005 ±0.011 |
| service_planned_absolute | +4.3 ±3.4* | -4.3 ±3.4* | +0.00 ±0.00 | -1.5 ±1.0* | +0.5 ±4.1 | -0.03 ±0.16 | +0.7 ±0.6* | +15.6 ±8.6* | +0.005 ±0.010 |
| service_planned_nohold | +5.0 ±3.9* | -5.0 ±3.9* | +0.00 ±0.00 | -1.9 ±0.9* | -1.9 ±3.5 | -0.00 ±0.16 | +1.0 ±0.7* | +25.0 ±11.9* | +0.003 ±0.012 |

## v4_midday_cold

1 city; ~163 measured orders, ~155 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 163 | 86.8 | 86.8 | 13.2 | 0.00 | 0.0 | 33.7 | 31.9 | 53.1 | 63.9 | 1.30 | 0.64 | 1402 | 6.98 | 3.2 | 16.2 | 3.2 | 16.2 | 24.6 | 2.0 | 0.0 | 16.2 | 24.6 | 0.0 | 0.0 | 0.02 | 0.146 | 0.51 | 0.0 | 0.3 |
| single_cost_2stage | 163 | 93.4 | 93.4 | 6.6 | 0.00 | 0.0 | 31.4 | 29.7 | 47.4 | 66.8 | 1.30 | 0.58 | 1303 | 6.48 | 0.0 | 0.0 | 4.6 | 16.3 | 33.3 | 2.3 | 0.1 | 16.3 | 33.3 | 0.1 | 0.0 | 0.74 | 0.198 | 0.39 | 0.2 | 25.3 |
| batch2_cost_2stage | 163 | 93.8 | 93.8 | 6.2 | 0.00 | 0.0 | 30.9 | 29.9 | 46.7 | 57.8 | 1.30 | 0.55 | 1237 | 6.16 | 0.0 | 0.0 | 3.4 | 16.5 | 32.3 | 2.5 | 0.1 | 16.5 | 32.3 | 0.1 | 0.0 | 0.52 | 0.220 | 0.35 | 0.4 | 32.4 |
| service_planned | 163 | 89.9 | 89.9 | 10.1 | 0.00 | 0.0 | 32.1 | 30.3 | 51.0 | 75.1 | 1.30 | 0.62 | 1380 | 6.87 | 0.0 | 2.6 | 2.4 | 14.1 | 34.6 | 1.3 | 0.2 | 14.1 | 34.6 | 0.2 | 0.0 | 1.17 | 0.163 | 0.47 | 0.9 | 14.8 |
| service_planned_absolute | 163 | 89.8 | 89.8 | 10.2 | 0.00 | 0.0 | 32.3 | 30.5 | 51.3 | 72.3 | 1.30 | 0.62 | 1382 | 6.88 | 0.0 | 2.8 | 2.5 | 14.3 | 30.7 | 1.6 | 0.1 | 14.3 | 30.7 | 0.1 | 0.0 | 1.16 | 0.162 | 0.47 | 0.9 | 15.2 |
| service_planned_nohold | 163 | 89.9 | 89.9 | 10.1 | 0.00 | 0.0 | 32.1 | 30.3 | 50.6 | 76.2 | 1.30 | 0.62 | 1380 | 6.87 | 0.0 | 2.6 | 2.4 | 14.1 | 35.5 | 1.3 | 0.2 | 14.1 | 35.5 | 0.2 | 0.0 | 1.16 | 0.163 | 0.47 | 0.9 | 14.1 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +6.6 ±2.1* | -6.6 ±2.1* | +0.00 ±0.00 | -2.2 ±0.9* | -5.7 ±3.3* | -0.50 ±0.31* | +0.1 ±0.2 | +8.7 ±10.7 | +0.052 ±0.020* |
| batch2_cost_2stage | +7.0 ±2.7* | -7.0 ±2.7* | +0.00 ±0.00 | -2.0 ±1.0* | -6.4 ±2.9* | -0.82 ±0.30* | +0.1 ±0.2 | +7.7 ±8.6 | +0.075 ±0.019* |
| service_planned | +3.1 ±2.2* | -3.1 ±2.2* | +0.00 ±0.00 | -1.6 ±0.7* | -2.1 ±2.0* | -0.11 ±0.22 | +0.2 ±0.3 | +10.0 ±14.4 | +0.017 ±0.011* |
| service_planned_absolute | +2.9 ±2.3* | -2.9 ±2.3* | +0.00 ±0.00 | -1.5 ±0.7* | -1.8 ±2.2 | -0.10 ±0.22 | +0.1 ±0.2 | +6.1 ±9.9 | +0.016 ±0.011* |
| service_planned_nohold | +3.1 ±2.2* | -3.1 ±2.2* | +0.00 ±0.00 | -1.6 ±0.7* | -2.5 ±2.1* | -0.11 ±0.22 | +0.2 ±0.3 | +10.9 ±15.7 | +0.017 ±0.011* |

## v4_priority

1 city; ~225 measured orders, ~188 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 225 | 79.4 | 79.5 | 20.5 | 0.09 | 0.2 | 35.9 | 33.7 | 59.4 | 77.6 | 1.42 | 0.70 | 1893 | 7.13 | 3.9 | 23.7 | 3.9 | 23.7 | 36.6 | 9.4 | 0.7 | 23.7 | 36.6 | 0.7 | 0.0 | 0.08 | 0.157 | 0.49 | 0.0 | 0.7 |
| single_cost_2stage | 225 | 89.7 | 89.8 | 10.2 | 0.09 | 0.2 | 33.4 | 30.7 | 57.8 | 85.5 | 1.42 | 0.64 | 1740 | 6.55 | 0.0 | 0.2 | 4.5 | 21.8 | 58.5 | 6.0 | 1.6 | 21.8 | 58.5 | 1.6 | 0.0 | 0.87 | 0.204 | 0.35 | 0.3 | 21.8 |
| batch2_cost_2stage | 225 | 90.5 | 90.5 | 9.5 | 0.00 | 0.0 | 32.2 | 30.7 | 50.5 | 66.4 | 1.41 | 0.61 | 1649 | 6.21 | 0.0 | 0.0 | 3.6 | 18.7 | 43.2 | 4.3 | 0.4 | 18.7 | 43.2 | 0.4 | 0.0 | 0.72 | 0.231 | 0.27 | 0.4 | 25.8 |
| service_planned | 225 | 85.1 | 85.2 | 14.8 | 0.14 | 0.3 | 34.4 | 31.5 | 61.4 | 86.7 | 1.41 | 0.68 | 1824 | 6.87 | 0.0 | 7.0 | 2.6 | 26.0 | 63.4 | 7.2 | 2.6 | 26.0 | 63.4 | 2.6 | 0.0 | 1.21 | 0.170 | 0.45 | 0.9 | 11.7 |
| service_planned_absolute | 225 | 83.1 | 83.3 | 16.7 | 0.14 | 0.3 | 35.1 | 32.1 | 63.3 | 85.5 | 1.41 | 0.68 | 1853 | 6.98 | 0.0 | 8.6 | 2.8 | 26.1 | 52.3 | 9.3 | 1.9 | 26.1 | 52.3 | 1.9 | 0.0 | 1.28 | 0.165 | 0.45 | 0.9 | 13.0 |
| service_planned_nohold | 225 | 86.3 | 86.4 | 13.6 | 0.22 | 0.5 | 34.6 | 31.5 | 61.3 | inf | 1.41 | 0.68 | 1839 | 6.93 | 0.0 | 5.9 | 2.6 | 21.8 | 79.3 | 5.5 | 2.1 | 21.8 | 79.3 | 2.1 | 0.0 | 1.23 | 0.166 | 0.44 | 0.9 | 13.4 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +10.3 ±2.9* | -10.3 ±2.9* | +0.00 ±0.15 | -3.0 ±0.8* | -1.7 ±4.7 | -0.58 ±0.15* | +0.9 ±1.2 | +21.9 ±21.5* | +0.047 ±0.015* |
| batch2_cost_2stage | +11.1 ±3.2* | -11.0 ±3.2* | -0.09 ±0.20 | -3.0 ±1.1* | -8.9 ±3.5* | -0.92 ±0.17* | -0.3 ±1.4 | +6.6 ±10.8 | +0.074 ±0.011* |
| service_planned | +5.6 ±2.7* | -5.7 ±2.6* | +0.05 ±0.28 | -2.2 ±0.9* | +2.0 ±3.2 | -0.26 ±0.15* | +1.8 ±1.5* | +26.8 ±12.1* | +0.013 ±0.010* |
| service_planned_absolute | +3.7 ±2.4* | -3.8 ±2.4* | +0.05 ±0.24 | -1.6 ±0.6* | +3.9 ±2.9* | -0.15 ±0.17 | +1.1 ±1.1* | +15.7 ±5.0* | +0.008 ±0.012 |
| service_planned_nohold | +6.8 ±3.1* | -7.0 ±3.2* | +0.13 ±0.15 | -2.2 ±0.8* | +1.9 ±2.8 | -0.20 ±0.18* | +1.4 ±1.3* | +42.6 ±20.2* | +0.009 ±0.010 |

## v4_priority_high

1 city; ~288 measured orders, ~189 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 288 | 55.1 | 56.4 | 43.6 | 2.41 | 6.8 | 46.2 | 42.7 | inf | inf | 1.75 | 0.79 | 2198 | 6.66 | 17.4 | 58.6 | 17.4 | 58.6 | 75.3 | 44.2 | 15.4 | 58.6 | 75.3 | 15.4 | 0.0 | 0.07 | 0.135 | 0.53 | 0.1 | 1.3 |
| single_cost_2stage | 288 | 78.4 | 80.9 | 19.1 | 3.07 | 8.7 | 41.8 | 34.9 | inf | inf | 1.74 | 0.77 | 2138 | 6.51 | 0.0 | 4.0 | 9.9 | 101.5 | inf | 22.2 | 10.7 | 101.5 | inf | 10.7 | 0.0 | 1.55 | 0.136 | 0.52 | 0.2 | 58.1 |
| batch2_cost_2stage | 288 | 78.5 | 78.6 | 21.4 | 0.25 | 0.7 | 39.2 | 35.6 | 79.8 | inf | 1.77 | 0.72 | 1960 | 5.83 | 0.0 | 0.0 | 9.1 | 45.5 | 105.1 | 18.8 | 5.4 | 45.5 | 105.1 | 5.4 | 0.0 | 2.28 | 0.173 | 0.44 | 0.4 | 84.3 |
| service_planned | 288 | 68.2 | 69.9 | 30.1 | 2.63 | 7.5 | 45.0 | 37.4 | inf | inf | 1.75 | 0.78 | 2163 | 6.56 | 0.1 | 44.1 | 10.4 | 74.4 | inf | 31.7 | 20.1 | 74.4 | inf | 20.1 | 0.0 | 1.80 | 0.135 | 0.53 | 3.9 | 25.8 |
| service_planned_absolute | 288 | 53.3 | 55.9 | 44.1 | 4.92 | 14.0 | 46.8 | 43.0 | inf | inf | 1.71 | 0.80 | 2254 | 6.97 | 0.9 | 36.2 | 18.3 | 89.8 | inf | 47.7 | 15.8 | 89.8 | inf | 15.8 | 0.0 | 2.19 | 0.138 | 0.51 | 3.8 | 23.0 |
| service_planned_nohold | 288 | 78.8 | 81.6 | 18.4 | 3.52 | 10.0 | 42.1 | 34.9 | inf | inf | 1.73 | 0.79 | 2188 | 6.70 | 0.1 | 18.3 | 8.1 | 121.5 | inf | 20.8 | 11.6 | 121.5 | inf | 11.6 | 0.0 | 1.86 | 0.136 | 0.52 | 3.5 | 22.6 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +23.4 ±3.9* | -24.5 ±4.0* | +0.65 ±1.15 | -7.9 ±2.0* | +41.1 ±18.9* (2 inf) | -0.15 ±0.15* | -4.7 ±3.9* | +99.1 ±15.0* (1 inf) | +0.000 ±0.011 |
| batch2_cost_2stage | +23.4 ±3.1* | -22.3 ±3.2* | -2.16 ±1.27* | -7.2 ±1.7* | -16.6 ±8.5* (1 inf) | -0.83 ±0.09* | -10.0 ±3.7* | +29.8 ±23.7* | +0.038 ±0.021* |
| service_planned | +13.1 ±4.4* | -13.6 ±4.2* | +0.22 ±1.08 | -5.4 ±2.1* | +16.7 ±10.7* (2 inf) | -0.10 ±0.13 | +4.7 ±3.5* | +76.7 ±21.9* (1 inf) | -0.000 ±0.011 |
| service_planned_absolute | -1.8 ±4.4 | +0.5 ±4.3 | +2.50 ±1.64* | +0.3 ±1.8 | +25.1 ±21.2* (5 inf) | +0.31 ±0.17* | +0.4 ±3.5 | +49.6 ±25.8* (4 inf) | +0.003 ±0.010 |
| service_planned_nohold | +23.7 ±4.3* | -25.3 ±4.5* | +1.11 ±1.47 | -7.8 ±2.2* | +65.3 ±22.3* (1 inf) | +0.04 ±0.16 | -3.8 ±3.9 | +104.0 ±18.4* (1 inf) | +0.001 ±0.011 |

## v4_combined

1 city; ~288 measured orders, ~191 courier-hours per run.

Means over seeds:

| strategy | orders | on_time_pct | on_time_delivered_pct | late_pct | undelivered_pct | undelivered_n | ttd_mean | ttd_p50 | ttd_p95 | ttd_p99 | deliv_per_courier_h | utilization | km_total | km_per_delivery | tta_plan_p50 | tta_plan_p95 | ttc_p50 | ttc_p95 | wait_commit_max | starved20_pct | starved40_pct | tts_p95 | wait_start_max | starved_start40_pct | reassigned | plan_changes_per_order | gini_rate | rate_p10_p90 | plan_ms_p50 | plan_ms_p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| production | 288 | 27.8 | 35.8 | 64.2 | 22.69 | 64.1 | 71.7 | 81.9 | inf | inf | 1.44 | 0.82 | 1826 | 6.67 | 48.9 | inf | 48.9 | inf | inf | 75.7 | 54.7 | inf | inf | 54.7 | 0.0 | 0.07 | 0.178 | 0.40 | 0.1 | 1.3 |
| single_cost_2stage | 288 | 50.1 | 64.8 | 35.2 | 22.68 | 64.0 | 52.2 | 52.2 | inf | inf | 1.43 | 0.81 | 1785 | 6.55 | 0.0 | 61.9 | 18.0 | inf | inf | 46.4 | 31.5 | inf | inf | 31.5 | 0.0 | 1.85 | 0.171 | 0.45 | 0.3 | 100.3 |
| batch2_cost_2stage | 288 | 47.7 | 55.2 | 44.8 | 13.81 | 38.9 | 55.5 | 52.5 | inf | inf | 1.55 | 0.80 | 1761 | 5.90 | 0.0 | 0.5 | 17.2 | inf | inf | 44.5 | 26.0 | inf | inf | 26.0 | 0.0 | 4.17 | 0.186 | 0.41 | 0.7 | 268.8 |
| service_planned | 288 | 42.9 | 56.4 | 43.6 | 23.91 | 67.7 | 66.1 | 70.7 | inf | inf | 1.42 | 0.82 | 1801 | 6.66 | 6.4 | inf | 33.8 | inf | inf | 59.0 | 46.3 | inf | inf | 46.3 | 0.0 | 1.16 | 0.178 | 0.42 | 7.4 | 39.5 |
| service_planned_absolute | 288 | 35.4 | 50.3 | 49.7 | 29.85 | 84.6 | 60.6 | 71.0 | inf | inf | 1.34 | 0.82 | 1821 | 7.17 | 21.4 | inf | 31.9 | inf | inf | 77.8 | 39.1 | inf | inf | 39.1 | 0.0 | 1.28 | 0.192 | 0.40 | 6.7 | 39.7 |
| service_planned_nohold | 288 | 51.1 | 68.3 | 31.7 | 25.21 | 71.3 | 50.6 | 52.5 | inf | inf | 1.40 | 0.82 | 1792 | 6.75 | 2.1 | inf | 15.6 | inf | inf | 43.6 | 32.8 | inf | inf | 32.8 | 0.0 | 1.15 | 0.183 | 0.42 | 6.9 | 37.2 |

Paired Δ vs production (± 95% CI):

| strategy | on_time_pct | late_pct | undelivered_pct | ttd_p50 | ttd_p95 | km_per_delivery | starved40_pct | wait_start_max | gini_rate |
|---|---|---|---|---|---|---|---|---|---|
| single_cost_2stage | +22.3 ±2.0* | -29.0 ±2.9* | -0.01 ±1.17 | -29.7 ±7.8* | n/a (10 inf) | -0.12 ±0.09* | -23.2 ±3.3* | n/a (10 inf) | -0.007 ±0.021 |
| batch2_cost_2stage | +19.9 ±2.3* | -19.5 ±3.0* | -8.88 ±1.22* | -29.4 ±8.7* | n/a (10 inf) | -0.77 ±0.11* | -28.7 ±2.6* | n/a (10 inf) | +0.008 ±0.014 |
| service_planned | +15.1 ±1.8* | -20.6 ±2.7* | +1.22 ±1.55 | -11.2 ±4.9* | n/a (10 inf) | -0.01 ±0.10 | -8.4 ±1.7* | n/a (10 inf) | +0.000 ±0.011 |
| service_planned_absolute | +7.6 ±1.5* | -14.5 ±2.3* | +7.16 ±1.79* | -11.0 ±6.3* | n/a (10 inf) | +0.50 ±0.15* | -15.6 ±2.6* | n/a (10 inf) | +0.014 ±0.012* |
| service_planned_nohold | +23.3 ±2.4* | -32.5 ±3.2* | +2.52 ±1.61* | -29.4 ±7.9* | n/a (10 inf) | +0.08 ±0.10 | -22.0 ±3.4* | n/a (10 inf) | +0.005 ±0.012 |
