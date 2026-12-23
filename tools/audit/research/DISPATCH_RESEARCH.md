# Dispatch research brief: multi-order assignment, deadlines, prediction, fairness, partitioning

Date: 2026-12-21. Scope: literature and practitioner review to guide the next phase of
`app/dispatch_policy.py` and the simulator (`tools/audit/sim/`). No code in the repository was
changed; this file is the only artefact.

**Evidence conventions.** Every external claim carries a URL. Each claim is also labelled:
**[read]** means I read the primary text (full paper or post); **[abstract]** means only the
abstract or publisher metadata; **[secondary]** means a search excerpt or a third-party summary,
because the primary page refused automated fetches (DoorDash's blog returned HTTP 403). Numbers
marked *assumption* are my proposals and are not sourced. Where a figure could not be verified,
the text says so.

---

## 0. Where the project is today (what the research must plug into)

Taken from the repository code, not from the literature:

* `app/dispatch_policy.plan()` pairs **one waiting order with one free courier**. The policies are
  `greedy_fifo`, `cost` (greedy on `travel_min − α·age_min`, α = 0.25) and `matching`
  (pure-Python Hungarian). Candidates are capped at the k = 25 nearest couriers, within `radius_km`.
* The simulator (`tools/audit/sim/simulator.py`) represents a courier as `busy: bool`. `_assign`
  computes the entire trip at assignment time (travel → `max(arrive, ready)` + dwell → travel to
  drop-off + dwell) and schedules one `free` event. The model has no route, no capacity, no
  deadline, no shifts and no travel-time noise. Workloads come from `sim_v1.Sim`: Poisson
  arrivals, merchants drawn from a Gaussian (or uniformly), drop-offs within 3 km, prep time
  `U(prep_lo, prep_hi)` (0 in scenario A, 5–15 min in C), and a constant 30 km/h.
* **Update (same day).** Multi-order planning now exists in `app/routing.py`, `app/planner.py`
  and a new simulator `tools/audit/sim3/`. **Section 9** compares that code against the
  literature, including a short sim3 run made for this brief, and lists concrete next steps.
  Sections 1–8 are the general research. Where they recommend something that already exists,
  Section 9 says so.
* Measured results (`results_v2.md`): matching = greedy to the reported precision, and a 30 s
  batch window is slightly worse. Both are expected **for one-order-per-courier with
  event-triggered dispatch and zero or short prep times**. The literature below suggests this
  changes once (a) couriers can carry more than one order, (b) prep times create slack, and
  (c) demand is dense and peaky. That is exactly the next phase, so the simulator must model all
  three before any algorithm comparison is meaningful.

---

## 1. Problem formulations

### 1.1 Meal Delivery Routing Problem (Reyes, Erera, Savelsbergh, Sahasrabudhe, O'Neil, 2018; Georgia Tech + Grubhub) [read]
Source: https://optimization-online.org/?p=15139 (PDF https://optimization-online.org/wp-content/uploads/2018/04/6571.pdf)

* **Entities.** Each order has a placement time, a restaurant, a **ready time e_o** (release date at
  the restaurant) and a drop-off location. Each courier has an on-time and an off-time (a shift)
  and an initial location. A bundle's ready time is the latest ready time of its orders, and
  bundle size has no hard limit.
* **Service times.** Pickup is at `max(ready, courier arrival + ½ restaurant service time)`.
  Both service times are 4 minutes in the instances.
* **Targets.** The click-to-door target is **40 min**, and the **maximum allowed click-to-door is
  90 min**. Couriers are paid $10 per order with a $15/h guaranteed minimum.
* **Metrics.** % undelivered, click-to-door (CtD), CtD overage (time beyond the target),
  ready-to-door, **ready-to-pickup** (a freshness proxy), courier utilization, cost per order and
  orders per bundle.
* **Scale of the 240 public instances.** 242–3,213 orders, 54–323 restaurants, 53–457 couriers
  and 123–1,542 courier-hours per day. Travel time is `ceil(γ·Euclidean)`.

### 1.2 Restaurant Meal Delivery Problem (Ulmer, Thomas, Campbell, Woyak, Transportation Science 55(1):75–100, 2021) [abstract + secondary]
Source: https://doi.org/10.1287/trsc.2020.1000. Description via the review of Li, Archetti and
Ljubić, https://arxiv.org/abs/2405.05620 [read].

* The problem is a dynamic pickup and delivery problem with **deadlines** and **random ready
  times**, where the distributions of order times, ready times and locations are known. The
  objective is to **minimise expected delay** past the promised deadline.
* The policy is **Anticipatory Customer Assignment (ACA)**. It postpones assignment for selected
  customers, allows bundling, and adds a **time buffer** to the planned arrival times (a "cost
  function approximation") so that decisions likely to cause delays are avoided. The review
  reports that the paper shows the **buffer matters beyond postponement and bundling alone**.
  I could not access the paper's own figures and do not quote any.

### 1.3 Other formulations worth knowing
* **FoodMatch (Joshi et al., ICDE 2021; Swiggy co-authors)** [read], https://arxiv.org/abs/2008.12905.
  * The objective is **Extra Delivery Time (XDT)**: actual delivery time minus the shortest
    possible delivery time, plus a penalty Ω for each rejected order.
  * Constraints are **MAXO** orders per vehicle ("Swiggy allows at most 3 orders per rider") and
    **MAXI** items. An order that stays unassigned for 30 min is rejected (per the paper's Swiggy
    constraints, [secondary] via search). A 45-min maximum delivery time bounds how far the
    first mile can be.
* **Meituan's many-to-one assignment (Liang et al., INFORMS J. Applied Analytics 54(1), 2024)** [read],
  https://doi.org/10.1287/inte.2023.0084. Each (order combination, courier) pair receives a
  **matching-degree (MD) score**. The score combines a "time score" (severity of lateness against
  the promised time) and a "distance score" (increase in courier distance) with
  stakeholder-weighted terms. Constraints are precedence and courier capacity.
* **Meituan challenge model (Auad, Lagos, Lagos, 2025)** [read],
  https://optimization-online.org/wp-content/uploads/2025/10/Meituan_INFORMS_TSL_OO.pdf.
  * Decision epochs are every **Δ = 30 s**. The reward is distance + K_late·lateness +
    K_lost·lost orders (K_dist = 1, K_late = 4, K_lost = 16).
  * **N_max = 4** concurrent orders per courier, "consistent with the dataset, where 98.2% of
    couriers handle four or fewer concurrent orders".
  * Couriers may **reject offers**. A rejected order is never re-offered to the same courier.
    Orders are lost if they stay unassigned for 2 h past the deadline.
* **Ghost-kitchen RMDP (Neria, Tzur, Hildebrandt, Ulmer, 2024)** [read via fetch summary],
  https://arxiv.org/abs/2408.07417. The model uses a **30-min promise**, a **20-min ready-to-door
  freshness limit** and vehicle capacity 3. The authors note that capacity is "rarely reached
  because of the freshness constraint".

### 1.4 Synthesis: what the objective should look like here
Across these papers the common structure is:

```
minimise   Σ_orders  w_late · max(0, drop_o − deadline_o)            (customer promise)
         + w_dist · Σ_couriers route_time_or_km                     (courier efficiency)
         + w_fresh · Σ_orders max(0, pickup_o − ready_o)            (food waits on courier)
         + w_idle  · Σ_couriers wait_at_restaurant                  (courier waits on food)
         + Ω · |unassigned past hard limit|
subject to precedence (pickup before drop-off, same courier), capacity Q (3–4),
           drop_o − created_o ≤ hard max (e.g. 90 min Reyes / 45 min Swiggy),
           optionally drop_o − ready_o ≤ freshness limit (e.g. 20 min),
           committed stops are not re-sequenced.
```

The current `travel − α·age` cost is a special case: one order, no deadline, and age standing in
for lateness. The new cost should keep an anti-starvation term. The v2 simulation showed α = 0
starving distant orders. A **deadline-slack term** (urgency grows as `deadline − predicted_drop`
shrinks) is the natural generalisation, and it is what Reyes's priority groups implement
(Section 2.4).

---

## 2. Algorithms practical at real-time scale

Budget assumed by the caller: one planning round per zone in ≲100–500 ms of Python, every few
seconds. For calibration, practitioners publish these cadences and budgets:

| system | cadence | budget / scale | source |
|---|---|---|---|
| Meituan | city-level batch **every 30 s** | OA solved in **< 10 s**; route planner reaches the offline optimum **within 10 ms in 97% of cases**; RP called **> 48.3 M times/min** at the 11:00–12:00 peak | [read] https://doi.org/10.1287/inte.2023.0084 |
| Meituan (KDD'24) | every 30 s | e.g. 500 orders × 2,500 couriers per cycle in a mid-size city; online computation went from 5.6 s to 6.9 s | [read via fetch] https://arxiv.org/abs/2406.14635 |
| Reyes et al. | re-optimise every **f = 5 min** (2 min tested) | linear assignment LP | [read] Reyes PDF |
| FoodMatch | accumulation window **Δ = 3 min** (1 min in the small city) | 0% "overflowed" windows, versus ≥ 80% for Greedy and plain Kuhn–Munkres at peak in the two big cities | [read] arXiv 2008.12905 |
| Swiggy ML platform | city-level batch jobs on a timer; "city-wide flow targeted to finish within one minute" | — | [secondary] https://akka.io/blog/2x-latency-improvement-in-swiggy-ml-and-ai-platform |
| DoorDash (2026 platform) | per "tick" | **> 99.96% of runs complete within 20 s**; ~10× throughput over the legacy engine | [secondary] https://www.infoq.com/news/2026/11/doordash-dispatch-redesign/ |

These are **seconds-to-minutes** cadences, far slower than "every event". A Python zone planner
with a 100–500 ms budget is therefore comfortably inside industry practice.

### 2.1 Cheapest insertion into an existing courier route (with precedence, capacity, deadline checks)
* **What it does.** For a new order o and courier c with a planned route of n stops, it tries
  every pickup position i and every drop-off position j > i (O(n²) pairs). For each pair it checks
  capacity, ready time (wait if early) and each affected order's deadline, then keeps the cheapest
  Δcost.
* **Complexity.**
  * A naive check costs O(n) per pair, so O(n³) per (order, courier).
  * Campbell and Savelsbergh show that with precomputed forward time slack, insertion heuristics
    with complicating constraints (time windows, shifts) stay at the base complexity rather than
    growing by a factor of n. Basic VRP insertion is O(n³), and naive constraint handling leads to
    O(n⁴). [abstract/secondary] https://doi.org/10.1287/trsc.1030.0046 (authors' PDF:
    https://myweb.uiowa.edu/acampbll/papers/CampbellSavelsbergh_EfficientInsertion.pdf)
  * With a capacity of 3–4 orders, n ≤ 8 stops, so the slack optimisation is optional.
* **Industry use.** Meituan's route planner initialises with **greedy insertion** (orders sorted
  by ETA) and then runs local search that moves the latest and earliest delivery points
  backwards or forwards [read, Interfaces 2024]. Auad et al.'s operators are all
  insert/remove-reinsert moves [read].
* **Measured locally** (this machine: i7-10700KF, CPython 3.14, naive O(n³) code; script in
  Appendix A). One (order, courier) best-insertion evaluation takes **~2 µs (empty route), ~16 µs
  (2 stops), ~40 µs (4 stops), ~63 µs (6 stops)**.
  * At k = 25 candidate couriers per order and 6-stop routes, 100 waiting orders ≈ 2,500
    evaluations ≈ **160 ms**. This fits the budget only with candidate pruning.
  * The figures are CPU only, from one run each, so they indicate magnitude, not a benchmark.
* **Exact sequencing is feasible for small bundles.** The number of precedence-feasible sequences
  of k orders is (2k)!/2^k, enumerated locally as **6 (k=2), 90 (k=3), 2,520 (k=4)**. Exhaustive
  re-sequencing is therefore cheap for k ≤ 3. For k = 4 it is borderline per pair in Python, so
  use insertion followed by one pass of remove-reinsert.
* **Pitfalls.**
  1. Insertion is myopic about *which* courier should take the order. It needs matching or
     regret on top (2.3).
  2. Insertions accepted early can lock couriers into routes that later prove poor. Keep
     un-picked-up orders re-plannable (2.6, 2.7).
  3. Without a deadline/slack check, insertion piles orders onto one well-placed courier and
     lateness explodes. Reyes cap bundle growth past the target size unless "time per order
     delivered … decreases" [read].
  4. Ready-time uncertainty: an inserted pickup that is not ready delays every later stop. This
     is exactly what Meituan's reassignment and Ulmer's buffer address.

### 2.2 Bundling heuristics (pairing orders by pickup proximity, ready time and direction)
* **Reyes Procedure 1 ("parallel insertion").** Per restaurant, it sorts upcoming orders by ready
  time and creates `m_r = max(k_r, ⌈|U_r|/Z_t⌉)` empty routes. It inserts each order where the
  route cost `Σ travel + β·Σ service-delay` grows least, then does one remove-reinsert pass.
  * The **dynamic target bundle size** is `Z_t = ⌈ #orders ready by t+Δ1 / #couriers free by t+Δ2 ⌉`,
    so bundles grow only when orders outnumber couriers [read].
  * Limitation: bundles in the default model are **same-restaurant only**. FoodMatch criticises
    this [read].
* **FoodMatch Algorithm 1 (agglomerative clustering on an "order graph").**
  * The edge weight is `w_ij = Cost(v_ij, π_i ∪ π_j) − Cost(v_i, π_i) − Cost(v_j, π_j)`, the
    marginal extra delivery time of merging. Lower is better.
  * It merges the minimum-weight edge, respects MAXO/MAXI, and stops when the average batch cost
    exceeds η (η = 60 s in their experiments).
  * Complexity is `O(n²·q·MAXO·MAXO!)`, where q is the shortest-path query cost [read].
* **Potential-based greedy pooling (Ma, Ma, Romero, 2025)** [abstract], https://arxiv.org/abs/2502.16862.
  * When a job must depart, pair it with the available job maximising **distance savings minus
    half that job's own delivery distance** (its "potential").
  * Regret vanishes as density grows, whereas naive greedy keeps a constant regret. It needs no
    forecasts, and the potential also improves batching heuristics. The data comes from Meituan.
  * This is a very cheap, theoretically motivated pairing score. It is a strong candidate for the
    "should these two orders share a courier" test.
* **Meituan.** Expert rules ("only orders that have near pickup points can be grouped") plus an
  XGBoost classifier trained on offline branch-and-bound solutions prune candidate groups. A GNN
  learns order-combination patterns from experienced couriers [read]. The KDD'24 version
  reports a **5.3% MD-score improvement** and a **3.7% courier-efficiency (orders/h) gain** in an
  online A/B test [read via fetch].
* **Uber Eats (consumer-facing description)** [read], https://www.uber.com/en-AU/blog/triple-batching-for-restaurants.
  Batching weighs "the risk of failing to ever find a Delivery Person against the time a
  customer waits". It uses merchant–eater distance, prep times, predicted delivery times and
  courier availability, and batching is avoided when delays would be long.
* **DoorDash.** Batching is described as getting one Dasher to pick up several orders at the same
  or nearby stores [secondary], https://careersatdoordash.com/?p=5342. A 2026 post treats
  **batch rate** as a lever that helps on a busy downtown Friday but can hurt delivery duration
  [secondary, search excerpt].
* **Pitfalls.**
  1. Batching **always trades the first order's CtD for throughput**. Reyes find that forbidding
     bundling **almost triples undelivered orders** (0.25% → 0.69%) and worsens ready-to-pickup
     by ~30%, for "minuscule gains of less than 1% in click-to-door" [read, Table 15].
  2. Orders per bundle on Grubhub data were only **1.06–1.12** on average [read, Tables 5–8]. US
     instances rarely bundle, and the value lies in absorbing peaks.
  3. In low-pressure periods, bundling should switch itself off; the dynamic Z_t does this.

### 2.3 Assignment by min-cost matching over (bundle, courier) pairs
* **Reyes LP.** The default model is a bipartite matching that maximises
  `N_s / (max_o δ_o − e_d) − θ·(π_{s,d} − max_o e_o)`, i.e. throughput (orders per unit time of
  the trip) minus a pickup-delay (freshness) penalty. A dummy courier absorbs unassigned bundles.
  * **More complex models** (overlapping bundles, two consecutive bundles per courier) changed
    the mean CtD by **−0.02 to −0.09 min**. The authors call it "rather surprising" that the
    simple matching "goes a really long way" [read, Table 16].
  * The two-consecutive-bundles extension also **hurt poorly staffed instances**: a courier near
    shift end got a follow-on bundle it could not serve [read].
* **FoodMatch.** It is a min-weight matching (Kuhn–Munkres) on a **sparsified** bipartite graph,
  where best-first search keeps only each vehicle's top-k batches (k = 200·|O|/|V|). On Swiggy
  data it reports **~30% lower XDT than greedy**, **~20% more orders per km**, and **~2,000 fewer
  courier-hours/day waiting** at restaurants in the two big cities [read]. Greedy here is
  global-greedy batch assignment, not the event-driven greedy this repo uses.
* **DoorDash 2020.** A MIP solved with Gurobi. Per the post, commercial solvers were "**up to 10
  times faster** at solving the matching problem than the Hungarian algorithm" [secondary],
  https://careersatdoordash.com/?p=1350.
* **Uber Eats.** The move from greedy to **global matching** "depends on accurate time
  predictions". No measured improvement is published [read],
  https://www.infoq.com/articles/uber-eats-time-predictions/.
* **This repo's own evidence.** One order per courier with event-triggered dispatch gives
  matching = greedy. The literature's matching gains appear when **many orders and couriers
  accumulate per round**, as with windowed batching, bundles and high density. Expect the gap to
  open only in scenarios that have those features.

### 2.4 Priority groups and urgency (deadline prioritisation)
Reyes solve the matching **sequentially by urgency group**:
* Group I: target drop-off is already impossible.
* Group II: the order can no longer be picked up at its ready time.
* Group III: the rest.

This keeps already-late orders from losing their courier, and the paper finds the scheme
"critical … in the most overwhelming scenarios" [read]. It is cheap to replicate: run `plan()`
three times on shrinking courier sets, or add a large urgency bonus to the costs.

### 2.5 Rolling horizon with postponement ("assign late, commit late")
* **Reyes two-stage additive commitment.** A tentative (bundle, courier) assignment is
  **committed** only if the courier must leave now to pick up on time (it cannot arrive at the
  ready time if it waits until the next optimisation at t + f). Otherwise the courier gets a
  *partial* commitment ("drive to the restaurant and wait for the final assignment"), and the
  bundle may still grow or change.
  * Compared with single-stage commitment, single-stage **doubles undelivered orders** (0.25% →
    0.50%) and **worsens ready-to-pickup by ~28%** [read, Table 13].
  * The assignment horizon only considers orders with ready time ≤ t + Δu.
* **Optimisation frequency.** Re-optimising every 5 min beat every 2 min on most metrics
  (undelivered 0.23% vs 0.28%, RtP 2.0 vs 2.5 min), because the longer interval builds a larger
  pool for bundling. The advantage **evaporates as urgency increases** [read, Table 10].
* **Uber Eats.** Dispatch relative to *predicted food-ready time*. In their example, a 30-min
  prep prediction leads to dispatching 10 min before food is ready, so that the courier "arrives
  as food is ready" [read, InfoQ].
* **DoorDash 2023 (Auto Order Release).** The aim is to "time the Dasher's arrival at the store
  with the food ready time" [secondary], https://careersatdoordash.com/?p=9157.
* **Auad et al. (Meituan data).** Adding a *postpone* action to a simple insertion policy
  (n-step SARSA) cut total cost by **~12%**, and average delivery time from 1,685 s to 1,427 s
  [read, Table 4].
* **Pitfalls.**
  1. Postponement needs **ready-time estimates**. Under imperfect prep estimates (sd of the error
     ≈ 8.19 min), Reyes's undelivered orders **more than double** and RtP rises ~50% [read,
     Table 17].
  2. In this repo, `JIT` already showed a small effect in scenario C, and `batch T=30s` was
     slightly worse. Postponement pays off only when there is **something to wait for**: a
     bundle partner or a ready time far in the future.
  3. Always add an override: never postpone an order whose slack is below a threshold. This is
     Reyes's "Exception 1/2: ready for more than x minutes".

### 2.6 Delayed-delivery reassignment
* **Meituan** [read, Interfaces 2024]:
  * Every minute, it runs route planning with and without each candidate order to find orders
    whose removal most helps a courier.
  * It re-matches them one-to-one with the **Hungarian algorithm** using the same objective,
    then asks both couriers.
  * The decline rate is ~30%, and "about 1% of all orders" are completed through reassignment.
    In an A/B test (10 cities, ~5% of national volume), reassigned orders' delivery intervals
    were **shortened by over one minute**.
  * An order that was declined is never re-triggered.
* **Implication.** Reassignment is a low-volume safety valve, not a primary optimiser. Only
  **not-yet-picked-up** orders are eligible, and churn needs a cap (once per order) because each
  reassignment is a visible event for couriers.

### 2.7 Local search, LNS and ALNS improvements
* **ALNS for the PDPTW (Ropke & Pisinger, Transportation Science 40(4), 2006)** [abstract],
  https://doi.org/10.1287/trsc.1050.0135. Competing destroy/repair sub-heuristics are chosen with
  frequency proportional to past success. It was tested on > 350 instances with up to 500
  requests. This is the standard offline benchmark method, built for minutes of runtime, not
  sub-second.
* **Meituan.** Variable neighbourhood search on constrained subproblems converges in "three to
  five stages", with total time within 10 s. **MNDS** (a metaheuristic) beat their online method
  by 6.5% vs 5.3% but took "over 20 seconds", so it was **not used online** [read].
* **Recommendation.** In Python, cap improvement at **one remove-reinsert sweep** over
  uncommitted orders (Reyes do exactly this in Procedure 1), plus optional 2-courier exchange
  (Auad h5). Treat full ALNS as an offline benchmark: the "how far from good" yardstick in the
  simulator, not the online algorithm.

### 2.8 Lookahead and anticipation
* Reyes: "information about the distant future tends to be of little value", based on a 4% CtD
  gap to clairvoyant optimal on small instances [read, Table 4].
* Ulmer: anticipation via a buffer, i.e. a cost function approximation, is what works [abstract
  plus the review].
* Meituan: online weight adaptation (exponential smoothing of the gap to an "ideal point" per
  period) plus a CVaR risk score over sampled prep times. The risk aversion is tuned every 30 min
  with Bayesian optimisation and gave **+0.27 pp on-time rate and −1.20% distance** in an A/B
  test [read].
* **Recommendation.** Use a **slack buffer** (inflate predicted travel and prep by a quantile, or
  add a constant b minutes) rather than learned value functions. The buffer b is a single knob
  the simulator can sweep.

### 2.9 Rebalancing idle couriers toward forecast demand
* Reyes give each courier a single **randomised pre-positioning move to a nearby restaurant** at
  shift start. They list "relocation decisions … completely decoupled from the order commitment
  logic" as an open question [read].
* Courier availability is the dominant lever. Optimised shift schedules reduced undelivered
  orders by **60%** and ready-to-pickup by **40%** [read, Table 5 discussion]. In Auad et al., a
  **+10% courier-connection probability** cut total cost from 1,001 to 556, **beating every
  algorithmic improvement** [read, Table 5].
* **Implication.** Rebalancing and supply-side forecasting may matter more than dispatch
  cleverness at peak. The rebalancing itself is a *soft* signal: couriers are independent
  contractors (Auad et al.) and can ignore it. Simulate compliance < 100%.

---

## 3. Libraries

| library | license | install weight | Python wheels | what it solves | fit for sub-second re-optimisation of 2–4-order routes |
|---|---|---|---|---|---|
| **OR-Tools** 9.15 (Jan 2026) | Apache-2.0 | **~30 MB** wheel (cp311/312/313 manylinux x86_64) | 3.9–3.14 classifiers | routing (VRP, **pickup-delivery pairs via `AddPickupAndDelivery` + same-vehicle + precedence constraints**), CP-SAT, min-cost flow, linear assignment | Capable, but model-building overhead per call is high relative to an 8-stop problem. Better suited to an **offline benchmark / oracle** in the simulator |
| **PyVRP** 0.14.1 (Oct 2026) | MIT | **~1.2 MB** wheel | ≥ 3.11 (3.11–3.15) | HGS/ILS-based VRP solver: time windows + release times, multi-depot, heterogeneous fleet, prize-collecting, reloading, **"shipments" (paired pickup → delivery; "pickup of a shipment always precedes its delivery")** | Strong offline/batch solver. **Not verified:** whether shipments combine with time windows/deadlines in 0.14, and per-call latency for tiny instances. Iterated local search is designed for runs of seconds or more |
| **scipy** `linear_sum_assignment` 1.18.1 (Aug 2026) | BSD-3 | **~35 MB** wheel (cp312) | latest requires **Python ≥ 3.12**, but the project declares ≥ 3.11 (needs a version pin or marker) | rectangular min/max-cost assignment, modified Jonker–Volgenant (Crouse 2016) | Drop-in, much faster replacement for the repo's pure-Python Hungarian *if* matching becomes the hot path |
| **h3** 4.5.1 (Nov 2026) | Apache-2.0 | ~1 MB wheel | ≥ 3.10 | hexagonal geo index | For zone keys, forecast cells and k-ring neighbour lookups (Section 6) |

Sources: https://pypi.org/project/ortools/, https://developers.google.com/optimization/routing/pickup_delivery,
https://pypi.org/project/pyvrp/, https://pyvrp.org/stable/, https://pyvrp.org/stable/notebooks/shipments.html,
https://pypi.org/project/scipy/, https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.linear_sum_assignment.html,
https://pypi.org/project/h3/ (all [read]). Wheel sizes and versions are as listed on PyPI on the
fetch date.

**Recommendation: implement the online heuristic in pure Python. Add no solver dependency yet.**
1. The per-courier routing subproblem is tiny: ≤ 4 orders, ≤ 8 stops, at most 2,520
   precedence-feasible sequences, and far fewer once picked-up orders are fixed. Insertion
   measured locally at tens of µs. Meituan solves the same subproblem with a hand-written greedy
   insertion plus local search, not a general solver [read].
2. A general VRP solver re-optimises *all* routes jointly. The service, however, needs stable
   per-courier plans: committed stops are immutable, and reassignments are rare and visible.
   Wrapping solvers to respect commitment is more work than the heuristic.
3. Matching is already in-repo (pure-Python Hungarian). If profiling ever shows it is hot,
   switch to `scipy.optimize.linear_sum_assignment` (C implementation). Note the Python ≥ 3.12
   floor of the latest scipy.
4. **Do use OR-Tools or PyVRP in the simulator only**, as an optional `[research]` extra. Use them
   to compute an offline "hindsight/oracle" route for a finished episode, or a periodic full
   re-optimisation. This gives a quality yardstick ("the heuristic is within X% of a strong
   solver"), as Reyes did against Yildiz–Savelsbergh's exact solutions (4% CtD gap) [read].

---

## 4. ETA prediction and forecasting with little data

### 4.1 ETA / prep-time ladder (do the cheapest thing that the simulator shows helps)
1. **Physics baseline + per-segment correction (now).** The current ETA is `distance / speed`.
   Uber's production pattern is a **routing-engine ETA plus an ML residual** ("ETA
   post-processing"). Their DeepETA model predicts the gap between the routing ETA and the
   observed one [read], https://www.uber.com/en-US/blog/deepeta-how-uber-predicts-arrival-times/;
   paper https://arxiv.org/abs/2206.02127.
   * The no-ML version of the same idea: keep the haversine ETA and learn a **multiplicative
     correction per (zone, hour-of-week)** as an exponentially smoothed ratio of actual to
     predicted leg time.
   * This needs only (predicted, actual) pairs, which the service can log from courier status
     transitions.
2. **Prep time.** Use historical **per-merchant** averages, then per merchant × hour-of-week
   buckets, smoothed toward the zone mean when the count is small (shrinkage). This mirrors Uber
   Eats' three feature families: historical (e.g. last week's average), near-real-time (last
   10 min), and real-time (time of day, order size). Uber Eats uses **gradient-boosted trees
   (XGBoost)** [read, InfoQ 2019].
   * **Censoring pitfall.** The observed pickup time is often *after* the food was ready because
     the courier arrived late (left-censoring). DoorDash keeps censored records and adjusts their
     targets toward a prior model's estimate rather than dropping them. Dropping them biases the
     data [secondary], https://careersatdoordash.com/?p=2929.
   * Uber Eats likewise **infers** ground-truth prep times because restaurants don't report
     readiness [read, InfoQ].
   * Practical rule here: only use `ready_at` observations when the courier was **already
     waiting** at the restaurant (uncensored). Otherwise treat the observation as an upper bound.
3. **Quantile ETAs.** For deadline feasibility, use a high quantile (p80–p90) of leg time rather
   than the mean. This is the "time buffer" of Ulmer et al. Meituan instead scores **CVaR** of
   lateness over sampled prep times [read]. Without ML, store **empirical residual quantiles per
   bucket** and add them to the point estimate.
4. **When ML is justified.** Move to gradient-boosted trees once three conditions hold. (a) There
   are thousands of completed legs per zone. (b) The bucketed estimator's error is measurably
   worse than a GBT on a held-out week. (c) A simulator run shows that reducing ETA error (sweep
   the noise σ) moves the KPIs. On Meituan challenge data, boosted trees reached **R² 0.51 vs 0.29
   for linear regression** and WMAPE 35.5% vs 39.4% for completion times [read, Auad et al.
   Table 1]. That is a real but modest gain, and courier-leg times stay noisy even with ML.

### 4.2 Demand forecasting
* **Baseline.** Model arrivals per (H3 cell or zone, 15-min slot) as **Poisson with a rate given
  by a seasonal profile** (hour-of-week mean), updated by **exponential smoothing**. For textbook
  ETS and seasonal methods see Hyndman & Athanasopoulos, *Forecasting: Principles and Practice*
  (3rd ed.), https://otexts.com/fpp3/ [secondary; I did not re-read the chapter].
* Combine levels hierarchically. Cell counts are sparse, so forecast at the zone level and
  disaggregate by historical cell shares (H3's hierarchy makes this natural).
* **Use in dispatch.** (a) Choose Reyes's target bundle size Z_t from predicted orders/couriers
  over the next Δ minutes instead of only currently known orders. (b) Rebalancing targets.
  (c) Courier-supply planning, which Reyes and Auad show is the largest lever (Section 2.9).
* **Evaluate** the forecast in the simulator by its effect on dispatch KPIs, not by MAPE alone.

### 4.3 Courier availability prediction
* Auad et al. reconstruct courier **working blocks** from activity: a gap over 1 h ends a block.
  They simulate connections by replaying each courier's historical connection times with
  probability `p_conn` [read]. This is a concrete, data-light recipe for both prediction and
  simulation.
* Baseline predictor: per hour-of-week, the expected online couriers = smoothed historical count.
  Per courier, the probability of going offline within the next T minutes = an empirical hazard
  by time-since-login and hour.
* Dispatch-relevant use: **do not assign a long route to a courier likely to log off**. Reyes's
  "follow-on bundle near shift end" failure mode [read] and Auad's "offer rejected if completion
  exceeds block end" [read] are the same issue.

---

## 5. Fairness

### 5.1 Metrics
* **Gini of income per active hour (not raw deliveries).** FairFoody defines it as
  `Gini = Σ_i Σ_j |x_i − x_j| / (2n Σ_j x_j)`, with `x_i` = income per hour of available time
  [read], https://arxiv.org/abs/2203.08849. Normalising by *active* time matters: raw deliveries
  per courier conflates working longer with being treated unfairly.
* **Max-min / bottom-decile** income rate. Lesmana, Zhang and Bei study the efficiency–fairness
  trade-off among drivers and give a "simple reassigning algorithm that can achieve any selected
  trade-off" [abstract],
  https://www3.ntu.edu.sg/home/xhbei/papers/ridesharing_fair_NeurIPS19.pdf.
* **Guaranteed minimum wage gap.** Reyes's instances promise $15/h minimum compensation [read].
  WORK4FOOD (same group as FairFoody) argues FairFoody "makes agents work significantly more" and
  proposes income guarantees instead [secondary], https://arxiv.org/abs/2205.03530. Yildiz &
  Savelsbergh find "the minimum payment to couriers can be guaranteed without a significant
  increase in cost" (as summarised by Li et al. [read], https://arxiv.org/abs/2405.05620).
* Also useful: share of active time idle, and **variance of wait-at-restaurant** (a hidden unpaid
  cost).

### 5.2 Mechanisms
* **FairFoody.** Kuhn–Munkres over (vehicle, order batch) with an edge weight equal to the
  courier's *projected* income rate after taking the batch minus the current minimum income rate,
  so low earners are preferred. Only near vehicles get finite edges [read].
  * **Reported trade-off** vs FoodMatch on Swiggy data: Gini **0.035–0.047 vs 0.51–0.56**, delivery
    time per order **15.4–16.2 vs 15.2–16.0 min**, SLA violations essentially equal [read, Table 2].
  * WORK4FOOD's criticism is that the cost reappears as extra courier working time [secondary].
* **This repo's measurement.** Gini of deliveries is 0.03–0.18. That is low because every
  simulated courier is online for the whole run with identical speed, which is **unrealistic**.
  FoodMatch's ~0.5 Gini on real data suggests heterogeneity in login patterns and position
  matters. **Fairness differences will only become visible after the simulator adds shifts and
  courier heterogeneity.**
* **Recommended mechanism (cheap, tunable).** Add `+ φ · (r_c − r̄)/r̄` to the (bundle, courier)
  cost, where r_c is the courier's income or deliveries per active hour over a trailing window
  (e.g. 2 h) and r̄ is the zone mean. φ = 0 recovers efficiency-only.
  * Sweep φ in the simulator and plot the **Pareto frontier** of throughput / p95 CtD against
    Gini(per active hour).
  * Gate the term to apply only when cost differences are within a tolerance (tie-breaking
    fairness), which bounds the efficiency loss.

---

## 6. Geographic partitioning

* **What practitioners report.**
  * **Meituan's evolution** [read, Interfaces 2024]: manual → area-level one-by-one greedy →
    **area-level batch with constructive heuristics** (met < 10 s but "failed to ensure the
    assignment quality") → **citywide** optimisation with ML-guided decomposition. The
    decomposition clusters orders into groups (GNN embeddings) to split the assignment, rather
    than using fixed borders.
  * Their KDD'24 paper notes that 3,000 orders per cycle refers to "several adjacent areas, not
    the whole city" [read via fetch].
  * **DoorDash (2026)**: a stateful coordinator splits the problem into **geographic clusters and
    delivery trajectories** (pre-clustering refined by centroids). Stateless workers solve the
    partitions in parallel, and a **global reconciliation and scoring** layer merges candidates
    so that "orders near partition boundaries are still handled well". The cost of sharding is
    that nearby orders that could share a trip may land on different workers [secondary: InfoQ +
    ByteByteGo; original https://careersatdoordash.com/blog/how-doordash-built-a-next-generation-real-time-dispatch-platform/].
  * **Uber H3.** Hexagons have one neighbour distance and "minimize the quantization error
    introduced when users move through a city". H3 is used for surge pricing (supply and demand
    per hexagon) and "dispatch" [read], https://www.uber.com/blog/h3/.
  * H3 average areas [read], https://h3geo.org/docs/core-library/restable/: **res 6 ≈ 36.1 km²**
    (edge 3.7 km), **res 7 ≈ 5.16 km²** (edge 1.4 km), **res 8 ≈ 0.74 km²** (edge 0.53 km).
* **Design implications for this service.**
  1. **Partition = unit of locking and planning, not of eligibility.** Shard dispatch by zone
     (e.g. an H3 res-6 parent or a hand-drawn market), keyed by the **order's pickup cell**.
     Candidate couriers for an order come from its zone **plus a k-ring halo** (for res 6,
     k = 1 covers roughly the 3.7–7 km first-mile radius, which needs checking against
     `radius_km`).
  2. **Border conflicts.** Two zone planners may both want a halo courier. Options: (a) a
     courier is *owned* by the zone of its current position and halo use goes through an atomic
     claim (compare-and-set on the courier row; this fits the existing row-lock design). (b) A
     DoorDash-style reconciliation step that resolves duplicate claims by best score.
     (a) is simpler and sufficient at this scale.
  3. **Courier migration.** Ownership moves when a courier's reported position crosses a zone
     boundary. A courier with an active route stays owned by the zone of its *next pickup* until
     its route empties.
  4. **Measure the cost of partitioning** in the simulator. Run the same workload with
     1, 4 and 16 zones (with and without halo) and compare KPIs. Meituan's history says
     quality loss from fixed areas is real.

---

## 7. Simulation realism

### 7.1 Parameters with sources (use as ranges, not truths)

| quantity | value / range | source |
|---|---|---|
| Click-to-door target / hard max | 40 min / 90 min | Reyes [read] |
| Max delivery time / unassigned rejection | 45 min / 30 min | FoodMatch, Swiggy constraints [read, secondary] |
| Promise and freshness (ghost-kitchen study) | 30 min promise; ready-to-door ≤ 20 min | Neria et al. [read via fetch] |
| Pickup and drop-off service times | 4 min each | Reyes instances [read] |
| Mean prep time (order placed → ready) | Grubhub 19.55 min; Swiggy cities 8.45 / 9.34 / 10.22 min | FoodMatch Table II [read] |
| Prep-time **estimate error** (restaurant-mean predictor) | sd ≈ 8.19 min, mean bias ≈ 0.25 min | Reyes §4.5.5 [read] |
| Max concurrent orders per courier | 3 (Swiggy); 4 (Meituan data: 98.2% of couriers ≤ 4) | FoodMatch [read]; Auad et al. [read] |
| Orders per bundle (US) | 1.06–1.12 average | Reyes Tables 5–8 [read] |
| Courier utilisation (Grubhub instances) | mean ≈ 0.60–0.68 | Reyes Tables 5–8 [read] |
| Instance scale (Grubhub) | 242–3,213 orders/day, 53–457 couriers | Reyes [read] |
| Instance scale (Swiggy) | up to 159,160 orders/day, 13,429 vehicles (city B) | FoodMatch Table II [read] |
| Dispatch cadence | 30 s (Meituan); 1–3 min (FoodMatch); 2–5 min (Reyes) | see Section 2 |
| Courier offer decline rate | ~30% decline rate on *reassignment* offers (Meituan); a general acceptance model exists for Meituan data (logistic / boosted) | Interfaces [read]; Auad [read] |
| Travel-time noise | Lognormal fits urban GPS link/trip times best among seven unimodal distributions (Athens, ~56k trips) | Adnan et al. 2020 [secondary], https://documentserver.uhasselt.be/handle/1942/30669 |
| Demand shape | Pronounced lunch and dinner peaks (Meituan hourly profile, Auad Fig. 1; Swiggy order/vehicle ratio per slot, FoodMatch Fig. 6a) | [read; the figures' numeric values are not extractable] |

**Not verified (no primary source found):**
* Failed or undeliverable delivery rates for meal delivery.
* A published fitted distribution family for restaurant prep times. One Meituan-based paper
  models service time as a Gaussian mixture because simple forms fit poorly [secondary],
  https://link.springer.com/10.1007/s40747-022-00719-4.
* Peak-to-trough demand ratios.

Treat these as *assumptions* and sweep them.

### 7.2 Recommended workload generator changes (all *assumptions* unless cited)
1. **Time-varying arrivals.** Use a non-homogeneous Poisson process with a two-peak daily profile
   (lunch and dinner). *Assumption:* a peak/off-peak ratio swept over {1.5, 2.5, 4}. Generate
   with thinning.
2. **Spatial clustering.** Keep merchants Gaussian-clustered (scenario A), and add 2–3 hotspot
   clusters with per-merchant popularity drawn from a heavy-tailed (Zipf-like) distribution.
   Many same-restaurant pairs are what make bundling possible (Reyes's o50 vs r50 analysis:
   "o50 instances make less use of bundling … because it is difficult") [read].
3. **Prep times.** Use a positive skewed distribution (lognormal *assumption*) with means
   **8–20 min** (sourced range above). Separate **true** ready time from the **estimated**
   ready time given to the dispatcher, with the estimate error sd swept over {0, 4, 8} min
   (8 ≈ Reyes).
4. **Travel noise.** actual = planned × LogNormal(μ = −σ²/2, σ). This is mean-preserving, with
   σ swept over {0, 0.15, 0.3} (*assumption*). Also keep the road factor.
5. **Courier shifts and heterogeneity.** Draw login times and block lengths (*assumption:* 2–6 h
   blocks, logins concentrated before peaks), following Auad's block-replay idea [read]. Vary
   speed by vehicle type (bike vs car). Model offer acceptance with probability *p* (sweep
   0.7–1.0) and **no re-offer to a decliner**.
6. **Deadlines.** Each order gets `deadline = created + promise` (promise 30–45 min) and a hard
   max (60–90 min).
7. **Event model.** Couriers need a **route** (list of stops) and per-stop events (arrive_pickup,
   picked, arrive_drop, delivered). Assignment must be able to *append to a busy courier*. The
   current single `free` event cannot express batching.
8. **Validation data.** Replay instances where licences allow:
   * **Grubhub MDRP instances**: 240 instances plus an evaluator, https://github.com/grubhub/mdrplib.
     **The repository shows no LICENSE file** [read]. Treat it as research use only and do not
     vendor it into the repo without clarifying rights.
   * **Meituan INFORMS TSL data**: 8 days, one city, Oct 2022 [read via Auad et al.],
     https://github.com/meituan/meituan_informs_data. Licensed **CC BY-NC 4.0**, with the
     statement "without permission, the distribution of this dataset to third parties is not
     allowed". The INFORMS page says "solely for academic and research purposes" [read].
     *Do not commit it to the repo; do not use it commercially.*
   * **Amazon Last Mile Routing Research Challenge**: 9,184 parcel routes (2018, five US metros),
     **CC BY-NC 4.0** [read], https://registry.opendata.aws/amazon-last-mile-challenges/. This is
     parcel TSP-style data, relevant to travel-time and route-sequence realism but **not** to
     on-demand pickup-delivery.
   * **FoodMatch code and Swiggy-derived data** are released via https://github.com/idea-iitd/FoodMatch
     (the paper says "Our code and datasets are available"). The licence is not verified.
   * Prefer **fitting parameter distributions** from these datasets over shipping them.

---

## 8. Recommendation

### 8.1 Ranked strategies to implement and compare first

Each one is a `Strategy` in the extended simulator, compared on identical workloads (the
project's existing discipline).

1. **R1: Rolling-horizon insertion + matching with deadline urgency and two-stage commitment**
   (Reyes structure + FoodMatch merge weights + Ulmer buffer). This is the expected best
   all-rounder at peak, and the main candidate. Pseudo-code is in 8.2.
2. **R0: Event-driven greedy cheapest insertion (multi-order baseline).** This is the current
   `cost` policy generalised to "insert into any courier with spare capacity". It is the minimal
   change and the control for R1. If R1 cannot beat R0 on the scenarios below, R1's complexity is
   not justified. Pseudo-code is in 8.3.
3. **R1 + delayed-order reassignment** (Meituan-style, once per order, only for orders not yet
   picked up). Expected value: small average gain and a tail (p99 / max lateness) gain. Meituan
   reports about 1% of orders affected and > 1 min saved on those [read].
4. **R1 + fairness term φ** (FairFoody-style income-rate penalty, gated as a tie-breaker). It
   produces a Pareto curve rather than a single winner.
5. **R1 with potential-based pairing score** (Ma–Ma–Romero) in place of FoodMatch merge weights.
   It is cheaper and needs no forecast, and the theory says it is better at high density
   [abstract].
6. **Idle-courier rebalancing to forecast demand** (Poisson × seasonal profile per H3 res-7
   cell, with compliance probability). Evaluate last: it depends on shifts and peaks being
   modelled, and the literature shows supply levels dominate it (Section 2.9).

Keep in every comparison: the current `cost α=0.25` (single-order) and `legacy`, plus an
**offline OR-Tools or PyVRP oracle** on small instances as the quality ceiling.

### 8.2 Pseudo-code: R1, rolling-horizon insertion + matching with postponement

```text
PARAMETERS (initial values; all swept in the simulator)
  Δ          = 30 s       planning period per zone        (Meituan 30 s; Reyes 2-5 min)
  H_u        = 10 min     assignment horizon: consider orders with est_ready ≤ now + H_u (Reyes Δu)
  Q          = 3          max orders on a courier's uncompleted route (Swiggy 3; Meituan 4)
  K          = 15         candidate couriers per order (nearest by ETA to pickup, incl. busy ones)
  b          = 3 min      time buffer added to predicted arrival times (Ulmer-style)  [sweep 0..6]
  W_commit   = Δ + 1 min  commit only if the courier must leave within this window
  S_urgent   = 5 min      never postpone an order whose slack < S_urgent
  η          = 2 min      max acceptable extra delay per order caused by bundling
  w_late, w_dist, w_fresh, w_wait, φ   cost weights

STATE per courier c: route_c = [stops], committed prefix (picked-up orders' drop-offs and the
  stop it is driving to are immutable), shift_end_estimate_c, income_rate_c.
STATE per order o: created, pickup, drop, est_ready (point + quantile), deadline, hard_max,
  status ∈ {waiting, tentative(c), committed(c), picked, delivered}.

function ROUTE_COST(c, route):                 # simulate route with buffered ETAs
    t, pos, cost = now, pos_c, 0
    for stop in route:
        t += travel(pos, stop.loc) * (1 + noise_quantile) ; pos = stop.loc
        if stop is pickup(o):  wait = max(0, est_ready_q(o) - t); t += wait + dwell_p
                               cost += w_wait*wait + w_fresh*max(0, t - est_ready(o))
        if stop is drop(o):    t += dwell_d
                               if t + b > created(o) + hard_max: return INFEASIBLE
                               cost += w_late * max(0, t + b - deadline(o))
    if t > shift_end_estimate_c: return INFEASIBLE        # Reyes shift-end failure mode
    return cost + w_dist * route_time(route)

function BEST_INSERT(c, orders_seq):          # insert 1..Q orders, keep committed prefix fixed
    r = route_c
    for o in orders_seq (by est_ready):
        r = argmin over (i<j) positions after committed prefix of ROUTE_COST(c, r ⊕ (pick_o@i, drop_o@j))
        if none feasible: return INFEASIBLE
    if |bundle| ≥ 2: r = REMOVE_REINSERT_ONCE(c, r)       # one improvement sweep, Reyes Proc. 1
    return (r, ROUTE_COST(c, r) - ROUTE_COST(c, route_c))  # marginal cost

every Δ, for each zone Z (independently, holding zone's dispatch lock):
  1. U  = waiting ∪ tentative orders of Z with est_ready ≤ now + H_u        # re-plan tentative
     C  = couriers owned by Z or in its halo, on shift, |uncompleted orders| < Q
  2. URGENCY: slack(o) = deadline(o) - (now + best single-courier ETA to drop) ;
     group I = slack < 0 ; group II = can't be picked at ready ; group III = rest   (Reyes §3.2)
  3. BUNDLES (only if pressure: Z_t = ceil(#U_ready_soon / #C_free_soon) ≥ 2, Reyes §3.1):
       pairs = {(o,p) in U×U : same/near pickup (≤ r_b km) and |est_ready_o - est_ready_p| ≤ τ}
       w(o,p) = COST_alone(o)+COST_alone(p) - COST_together(o,p)  # FoodMatch eq. 5 / or PB potential
       greedily merge best positive-savings pairs up to size Q while each member's added delay ≤ η
       B = singletons ∪ merged bundles  (disjoint)
  4. CANDIDATES: for each bundle β in B: for each c in K nearest couriers to β.pickup:
          (r, Δ) = BEST_INSERT(c, β)
          score(β,c) = Δ / |β|  +  φ * fairness(c)  -  α * Σ age(o∈β)   # keep anti-starvation
     sparse cost matrix, missing = INFEASIBLE
  5. MATCH by urgency groups I → II → III:
        M_g = min-cost assignment (Hungarian / scipy LSA) of group-g bundles to still-unused couriers
        (each courier takes at most one new bundle per round; the bundle may be appended behind
         its current route)
  6. COMMIT (two-stage, Reyes §3.3; Uber ready-time timing):
     for (β,c) in M:
        leave_by = latest time c can depart and still reach β.pickup by est_ready(β) - small_margin
        if  min slack(o∈β) < S_urgent  or  leave_by ≤ now + W_commit  or  c is already
            driving through β.pickup:
              route_c ← r ; mark β committed(c) ; notify courier        # final
        else:
              mark β tentative(c)   # not sent; re-planned next round; may grow or switch courier
  7. Unmatched orders stay waiting; if age > hard limit → alert/escalate (FoodMatch Ω rejection).

every 60 s, REASSIGNMENT (Meituan §Reassignment):
  for committed, not-picked-up orders o with predicted lateness(o) increased by > L_trigger
      and not reassigned before:
        gain(o) = ROUTE_COST(c, route_c) - ROUTE_COST(c, route_c \ o) - best BEST_INSERT(c', o)
  one-to-one Hungarian on positive-gain (o, c') pairs; apply if courier accepts (model p_accept).
```

**Complexity per zone round.** Bundling is O(|U|²) pair evaluations restricted by the r_b grid
lookup. Candidates are |B|·K·(insert cost). At |U| ≤ 100, K = 15 and ≤ 6-stop routes, the
measured ~63 µs/insert gives ≈ 100 ms. Matching is O(n³) on ≤ 100×100. Partitioning keeps |U|
in that range.

**Pitfalls to test explicitly.**
1. Tentative assignments must be *invisible* to the courier and the API. Otherwise
   re-planning churns notifications.
2. A tentative order must still count toward an `unassigned` age alarm.
3. Two-stage commitment interacts with shift end (Reyes's failure mode).
4. With estimate error, postponement can wait too long. This is why b and S_urgent exist.

### 8.3 Pseudo-code: R0, event-driven greedy insertion (baseline)

```text
on order_created(o) or courier_freed(c) or every 15 s tick:
   P = []
   for o in waiting (oldest first):
       for c in K nearest couriers with |uncompleted| < Q and on shift:
           (r, Δ) = BEST_INSERT(c, [o])                      # same function as R1
           if feasible: P.append((Δ - α*age(o) + w_late*max(0, -slack(o)), o, c, r))
   sort P ascending
   for (cost, o, c, r) in P:                                  # greedy, as the current `cost` policy
       if o unassigned and c's route unchanged since evaluation: assign o→c with route r
       (else re-evaluate c lazily and re-push)
```

This is literally today's `cost` policy with "travel_min" replaced by "marginal route cost", and
"free courier" replaced by "courier with spare capacity". It commits immediately: no
postponement, no bundles formed among waiting orders.

### 8.4 Metrics and scenarios that will expose the trade-offs

**Metrics.** Keep the existing set and add:
* **Click-to-door** p50/p95/p99 and max.
* **Lateness vs promise** (% late, mean overage), and % over the hard max.
* **Ready-to-pickup** (food waiting) and **courier wait at restaurant**.
* **Orders per bundle** and % of orders bundled.
* **Orders per km** (FoodMatch O/Km) and km per order.
* **Deliveries and earnings per *active* courier-hour.**
* **Gini of earnings per active hour** (FairFoody definition) and bottom-decile rate.
* Courier utilisation split into loaded, deadhead and waiting.
* Reassignments per 100 orders, and notifications per order (churn).
* `plan_ms` p50/p99 per zone round.

**Scenarios** (each crossed with 5+ seeds, as now):

| scenario | what it isolates | expected outcome per literature |
|---|---|---|
| S1 low load, short prep (≈ current A at ρ 0.5–0.8) | the no-harm check | R1 ≈ R0 ≈ cost α=0.25; bundling should self-disable (Z_t = 1). Reyes: no-bundling only helps in "less congested … most dispersed" settings |
| S2 peak surge (NHPP 2.5× peak for 60–90 min) with prep 8–20 min | value of bundling + commitment | R1 > R0 > single-order on undelivered / p95; Reyes: bundling cuts undelivered by ~3× |
| S3 S2 + prep-estimate error sd 0/4/8 min | robustness of postponement and buffer | gains shrink with error; Reyes Table 17; Ulmer's buffer matters |
| S4 courier shifts + heterogeneity + acceptance p < 1 | fairness and shift-end failures | Gini rises toward real-data levels; φ frontier becomes visible |
| S5 hotspot density sweep (orders/km²/h) | when pooling pays | Ma et al.: PB regret vanishes with density; FoodMatch: gains largest in dense cities |
| S6 1 / 4 / 16 zones ± halo | cost of partitioning | quantify the KPI loss vs monolithic; Meituan moved away from fixed areas for quality |
| S7 travel noise σ 0 / 0.15 / 0.3 | need for quantile ETAs | buffer b > 0 should help lateness at a small throughput cost |

**Decision rule** (proposed). Adopt R1 over R0 only if, on S2–S4, it improves p95 CtD or %
undelivered beyond seed noise (non-overlapping 95% CI across seeds), with no S1 regression and
`plan_ms` p99 ≤ 500 ms per zone. Otherwise ship R0. Under these constraints the literature's
simpler-model results (Reyes Table 16; the repo's own matching = greedy finding) make that a
live possibility.

---

## 9. Gap analysis: the implemented `app/routing.py`, `app/planner.py` and `tools/audit/sim3/` vs the literature

> **Status update (2026-12-21, after this section was written).** Gaps 1-3 and
> the metric bug were confirmed in the code and fixed, each with a regression
> test that fails without the fix:
> * shift ends: `RouteState.available_until`;
> * Reyes-style two-stage commitment: the `_2stage` strategies;
> * regret under scarcity: `regret_cap_min` plus the new `cost` method;
> * `reassigned` counter.
>
> Two-stage commitment turned out to be the largest single improvement
> measured: late deliveries -10 to -27 points vs production, 5 seeds, paired
> CIs excluding zero. The fairness trade-off (gap 7) was swept. The numbers
> in this section predate those fixes. Current results are in
> `tools/audit/sim3/results_v3.md`.

I read all three without modifying them. I then ran sim3 as-is to ground this section:
`python -m tools.audit.sim3 --scenarios normal high undersupply …` and
`--scenarios scale messy spike …`, 3 seeds each, with output in the session scratchpad only.
I also ran two diagnostic scripts that import sim3 read-only and monkeypatch counters in their
own process. These are **3-seed, ~220–300 measured orders per metro run**. Differences of a few
percent are within noise. Treat the numbers as directional, not as results for the roadmap.

### 9.1 What already matches the literature
| feature in code | literature counterpart | status |
|---|---|---|
| `best_insertion`: all (pickup i ≤ dropoff j) positions after an immutable *anchor*, ready-time waiting, precedence, capacity | Meituan greedy-insertion route planning [read]; Campbell & Savelsbergh insertion | ✔ equivalent. O(n²) positions × O(n) evaluation, as in my Appendix A |
| Objective = Σ click-to-door + `lateness_weight`·lateness over the *whole route* (detours charged to existing orders) | Reyes CtD + overage; Meituan "time score"; FoodMatch XDT (marginal extra delivery time) | ✔ conceptually matches XDT / marginal MD time score |
| `max_added_delay_min` (10) and `max_ride_min` (45) | Reyes's "bundle grows only if efficiency improves"; freshness limit (Neria: 20 min ready-to-door) | ✔ mechanism present; 45 min is lax for food (see 9.3-7) |
| `regret` (regret-2), `matching` (Hungarian rounds, ≤ 1 new order per courier per round) | Ropke & Pisinger regret insertion; Reyes / FoodMatch matching | ✔ |
| `postpone_slack_min`: hold if best arrival ≪ ready | Uber "dispatch relative to predicted ready time"; Reyes commitment | ◐ partial (only the "too early" half; see 9.2-2) |
| `age_weight` credit when choosing which order goes next | repo's α = 0.25 anti-starvation | ✔ |
| `fairness_weight` × (deliveries − fleet rate × active hours) | FairFoody income-rate penalty | ✔ same family. Uses deliveries, not income |
| sim3 reassignment of predicted-late un-picked orders, margin 5 min, ≤ 20 per tick | Meituan reassignment (each minute; Hungarian; once per order) | ◐ no once-per-order cap, no courier acceptance model |
| sim3 square zones + border halo | DoorDash geographic clusters; Meituan areas | ✔ for experiments |
| sim3 workload: NHPP lunch peak, hotspots + Zipf merchants, lognormal prep / travel noise / speed, shifts, disconnects, failed deliveries | Section 7 recommendations | ✔ largely already done |
| Separate idle/busy candidate grids (avoids busy anchors hiding idle couriers) | FoodMatch best-first candidate pruning | ✔ a sensible variant |

### 9.2 What is missing or different, with evidence from the sim3 run

1. **Shift-end-unaware planning is the largest measured problem.**
   * `RouteState` has no shift-end or availability horizon, so the planner queues orders behind
     couriers who are about to log off. On logout, `_release_unpicked` requeues them.
   * Requeues caused by **logout**, summed over 3 seeds: spike: production 45, `batch2_regret`
     **192**, `batch3_regret` 110. High: production 52, `batch2_regret` **159**.
   * Undelivered orders in `batch2_regret` (spike) had been assigned **at once** (time to
     assignment 0) and requeued **2–6 times**.
   * This is exactly Reyes's reported failure mode ("a courier about to finish her shift is
     assigned a follow-up … the second element … has no courier") [read]. It matches Auad et
     al.'s simulator rule that an offer is rejected if completion would pass the block end [read].
   * **Fix:** add `available_until` to `RouteState`, and make `evaluate` infeasible when
     `finish_time > available_until` (or penalise it with the predicted logout probability,
     Section 4.3). In the service, the value comes from declared shift end or a predicted block
     end.
   * **Expected effect:** fewer requeues. Batch-2 undelivered orders (spike 6.9% vs production
     1.6%) should fall. *Hypothesis, not measured.*
   * **Caveat:** some of the "undelivered" orders are an end-of-horizon artefact. Courier supply
     target drops to 0 at `end` while orders still drain, so undelivered % partly measures who
     is left holding orders when shifts end. Report undelivered both with and without the last
     60 min of orders.
2. **Commitment is immediate and permanent.** Assignments happen at arrival: mean time to
   assignment is ≈ 0 in batch modes vs ≈ 19 min in production. They are never re-planned unless
   they become late (reassign option) or the courier disconnects.
   * Reyes's two-stage commitment exists precisely to keep **not-yet-started pickups re-plannable**.
     Single-stage commitment doubled undelivered orders and worsened RtP by 28% [read, Table 13].
   * Meituan assigns orders "over 30 minutes on average before a courier's arrival" and then
     relies on reassignment [read].
   * **Next step:** a *tentative tail*. Every tick, pull all pickups that are not the committed
     target and not yet announced (or announced less than X min ago) back into the pool, and
     re-plan them together with new orders, through regret or matching, with a churn penalty for
     moving an order off its current courier.
   * Compare against the existing `reassign_margin_min` variant. In `messy`, reassign was the
     best batch variant: p95 80.4 vs 97–∞ min, undelivered 0.64% vs 3.57% for plain
     `batch2_regret`. That suggests re-planning has real value here.
3. **No bundle formation among waiting orders.** Bundles arise only by *sequential insertion*:
   order 1 picks a courier, and order 2 may join it later. FoodMatch's order graph (merge
   weight = marginal XDT) and Reyes's per-restaurant parallel insertion form bundles *before*
   choosing couriers.
   * Because sim3 assigns orders on arrival, there are rarely two waiting orders to bundle.
     Bundle formation only matters **after** 9.2-2 (tentative tails) or with postponement.
   * Implement it as a pre-pass inside `plan_routes`: pairs from the same or nearby pickup,
     |Δready| ≤ τ, savings > 0. Use the potential-based score (Ma et al.) as the cheap
     alternative.
4. **Deadline handling is soft only.** It uses no hard max CtD and no urgency groups.
   `lateness_weight = 2` puts lateness and CtD on similar scales.
   * Add Reyes's priority groups: orders that are already late or cannot be picked up at ready
     are planned first, with exclusive access to couriers.
   * Optionally add a hard max (e.g. 90 min, Reyes) that turns into "assign to anyone feasible,
     ignoring `max_added_delay`".
5. **`regret` misbehaves when supply is scarce and capacity = 1.** `single_regret` vs
   production: undersupply undelivered **29.4% vs 2.7%**, km/delivery 9.03 vs 6.51, empty-km
   share 0.61 vs 0.46. High: 20.6% vs 3.5%.
   * Regret ranks orders with one feasible courier (regret = ∞ capped at 1e9) first. With few
     idle couriers this serves the *hardest, most remote* orders first and burns capacity.
   * Regret insertion was designed for static problems in which every request must be inserted
     (Ropke & Pisinger). In dynamic scarce-supply dispatch, *which* orders to serve now is the
     decision.
   * The batch modes hide this because capacity makes almost everything insertable.
   * **Fix options:**
     (a) Cap regret at a finite R_max (e.g. 10–15 min), so age and cost dominate.
     (b) Use regret only among orders whose best cost is within the cheapest-pair band.
     (c) Fall back to cost-greedy or matching when orders/couriers > 1.
     Sweep in sim3.
6. **No ETA buffer or quantile.** The planner uses expected travel (`planner_travel`) and point
   `ready_at`, while the engine adds lognormal noise (σ 0.15–0.3) and prep-estimate error.
   * Add Ulmer's buffer `b` (a constant or a per-leg quantile multiplier) to `evaluate` when it
     is used for *feasibility and lateness*.
   * Sweep b ∈ {0, 2, 4} in `messy`, where late% is 45–54% for every strategy.
7. **Freshness trade-off is visible but not reported against a food standard.** `ride_p95`
   rises from 24–27 (production) to 28–38 min with batching.
   * For food, a 20-min ready-to-door limit is used in the ghost-kitchen literature (Neria et al.).
   * Sim3 has no ready-to-pickup (food waiting) or courier-wait-at-restaurant metric. Add
     **ready-to-door p95, ready-to-pickup mean, courier wait at restaurant, orders per bundle /
     % bundled, orders per km**. FoodMatch and Reyes use these to show what batching costs.
8. **No distance or courier-efficiency term in the objective.** The cost is purely
   customer-facing time, whereas Meituan's MD score has a distance score [read] and Reyes's
   matching weight has a throughput term [read].
   * Under low load a pure CtD objective accepts any detour that saves a minute.
   * Add a small `w_dist`·Δroute_minutes term, swept from 0 up, and watch km/delivery vs p50.
9. **Fairness.** Batching **makes fairness a real differentiator**, unlike v2.
   * In the `scale` scenario, `gini_rate` (per active hour) rises from **0.16 (production) to
     0.26–0.27** for every batch variant. `rate_p10_p90` falls from **0.46 to 0.21–0.24**.
     Work concentrates on couriers sitting near hotspots.
   * Sweep `fairness_weight` (`batch2_regret_fair` uses 3.0) and plot the Pareto curve
     (Section 5). Consider gating it as a tie-breaker.
10. **Courier-speed knowledge is optimistic.** `route_state` passes the courier's true
    `speed_factor` to the planner. A real dispatcher would have to *estimate* it (e.g. a smoothed
    ratio of actual to predicted leg times, Section 4.1). Pass a noisy or learned estimate to
    avoid flattering the planner.
11. **Metric bug (sim3).** The `reassigned` column is 0 even for `batch2_regret_reassign`.
    `World.unassign` clears `so.courier` before `assign` runs, so the
    `so.courier is not None → reassigned += 1` branch never fires. Fix: count in `unassign` or
    in `_reassign`. Churn per 100 orders is a required metric (Section 8.4).
12. **Statistical power.** Metro scenarios measure ~220–300 orders per seed. p99 and max rest on
    a handful of orders, and several cells are `inf` because of one or two undelivered orders.
    Use ≥ 10 seeds or full-day horizons, and report seed-level CIs before drawing conclusions,
    especially for postponement, which looked worse in `normal` (late 12% vs 9%) but better in
    `high` (undelivered 1.4% vs 5.0%).
13. **Performance headroom.** `plan_ms_p99` was ≤ 15 ms in every run, including `scale` (~600
    couriers at peak, 3 cities). There is ample budget (vs ≲ 100–500 ms) for remove-reinsert
    improvement, tentative-tail re-planning (9.2-2) and bundle pre-pass (9.2-3) before
    partitioning or a compiled solver becomes necessary.

### 9.3 Revised "what to try next" (replaces the generic ranking in 8.1 for this codebase)
1. **`available_until` in `RouteState` + feasibility check.** Smallest change, largest measured
   problem (9.2-1). Re-run spike/high/undersupply with ≥ 10 seeds.
2. **Tentative tails with re-planning each tick**, plus a churn penalty and a once-per-order
   move cap (9.2-2). Compare with the existing `reassign_margin_min`.
3. **Urgency groups and a regret cap** (9.2-4, 9.2-5). Cheap, and they directly target
   undelivered and p99.
4. **ETA buffer `b`** in feasibility and lateness (9.2-6), swept in `messy`.
5. **Bundle pre-pass** among waiting and tentative orders (FoodMatch merge weight or
   potential-based score). It becomes meaningful only after step 2.
6. **Fairness sweep** on `scale` and **distance-term sweep** (9.2-8, 9.2-9), reported as Pareto
   curves.
7. **Metrics:** fix `reassigned`, and add ready-to-door, ready-to-pickup, restaurant wait,
   orders per bundle, orders/km, requeues by cause, and undelivered excluding the last hour.

The R1 pseudo-code in Section 8.2 still describes the target design. Most of its building blocks
(`best_insertion`, the regret and matching drivers, postponement, fairness) now exist. The
missing pieces are steps 1–5 above.

---

## Appendix A: micro-benchmark used in Section 2.1 (reproducible)

Run on 2026-12-21 (Intel i7-10700KF, CPython 3.14.4, one run, no warm-up control). It shows
magnitudes only. Per the project's tooling convention, it should move into `tools/audit/` if it
is kept.

```python
import math, random, time, itertools

random.seed(1)
SPEED = 30 / 60


def tt(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1]) * 1.3 / SPEED


def eval_route(start, t0, stops):
    t, pos, late = t0, start, 0.0
    for loc, kind, ready, dl in stops:
        t += tt(pos, loc)
        pos = loc
        if kind == "P":
            t = max(t, ready) + 2
        else:
            t += 2
            late += max(0.0, t - dl)
    return t, late


def best_insert(start, t0, route, o):
    p = (o[0], "P", o[2], 0)
    d = (o[1], "D", 0, o[3])
    best = None
    n = len(route)
    for i in range(n + 1):
        r1 = route[:i] + [p] + route[i:]
        for j in range(i + 1, n + 2):
            end, late = eval_route(start, t0, r1[:j] + [d] + r1[j:])
            c = end + 5 * late
            if best is None or c < best[0]:
                best = (c, i, j)
    return best


# 50 couriers x 40 orders, routes of 0/2/4/6 stops in a 10x10 km area
```

Result: 2,000 evaluations took 4.6 / 32.0 / 79.8 / 125.2 ms for 0 / 2 / 4 / 6-stop routes
(≈ 2.3 / 16 / 40 / 63 µs each). Precedence-feasible permutations: 6 (k = 2), 90 (k = 3),
2,520 (k = 4).

## Appendix B: source list
- Reyes et al. 2018, MDRP: https://optimization-online.org/?p=15139; instances https://github.com/grubhub/mdrplib; https://www2.isye.gatech.edu/faculty/Alan_Erera/research/2018/04/02/mdrp-grubhub-instances.html
- Ulmer et al. 2021, RMDP: https://doi.org/10.1287/trsc.2020.1000
- Li, Archetti, Ljubić, SDD review: https://arxiv.org/abs/2405.05620
- Joshi et al., FoodMatch: https://arxiv.org/abs/2008.12905; code https://github.com/idea-iitd/FoodMatch
- Liang et al. 2024, Meituan dispatch (Interfaces): https://doi.org/10.1287/inte.2023.0084
- Liang et al. 2024, Meituan SCDN (KDD): https://arxiv.org/abs/2406.14635
- Auad, Lagos, Lagos 2025 (Meituan challenge): https://optimization-online.org/wp-content/uploads/2025/10/Meituan_INFORMS_TSL_OO.pdf
- Meituan data: https://github.com/meituan/meituan_informs_data; https://connect.informs.org/tsl/tslresources/datachallenge
- Amazon LMRC data: https://registry.opendata.aws/amazon-last-mile-challenges/
- Ma, Ma, Romero, potential-based pooling: https://arxiv.org/abs/2502.16862
- Neria et al. 2024, ghost kitchens: https://arxiv.org/abs/2408.07417
- Campbell & Savelsbergh 2004: https://doi.org/10.1287/trsc.1030.0046
- Ropke & Pisinger 2006: https://doi.org/10.1287/trsc.1050.0135
- DoorDash: https://careersatdoordash.com/?p=1350 (2020 MIP/Gurobi), https://careersatdoordash.com/?p=5342 (2021 ML + optimisation), https://careersatdoordash.com/?p=2929 (censored prep time), https://careersatdoordash.com/?p=9157 (wait times / AOR), https://careersatdoordash.com/blog/how-doordash-built-a-next-generation-real-time-dispatch-platform/ (2026); InfoQ https://www.infoq.com/news/2026/11/doordash-dispatch-redesign/; ByteByteGo https://blog.bytebytego.com/p/doordash-dispatch-building-a-lightning
- Uber: https://www.infoq.com/articles/uber-eats-time-predictions/, https://www.uber.com/en-AU/blog/triple-batching-for-restaurants, https://www.uber.com/en-US/blog/deepeta-how-uber-predicts-arrival-times/, https://arxiv.org/abs/2206.02127, https://www.uber.com/blog/h3/, https://h3geo.org/docs/core-library/restable/
- Swiggy: https://akka.io/blog/2x-latency-improvement-in-swiggy-ml-and-ai-platform
- Fairness: https://arxiv.org/abs/2203.08849 (FairFoody), https://arxiv.org/abs/2205.03530 (WORK4FOOD), https://www3.ntu.edu.sg/home/xhbei/papers/ridesharing_fair_NeurIPS19.pdf (Lesmana et al.)
- Travel-time distribution: https://documentserver.uhasselt.be/handle/1942/30669 (Adnan et al. 2020)
- Forecasting textbook: https://otexts.com/fpp3/
- Libraries: https://pypi.org/project/ortools/, https://developers.google.com/optimization/routing/pickup_delivery, https://pypi.org/project/pyvrp/, https://pyvrp.org/stable/notebooks/shipments.html, https://pypi.org/project/scipy/, https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.linear_sum_assignment.html, https://pypi.org/project/h3/
