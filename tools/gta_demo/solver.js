// Route solver for the GTA demo. Plain script: defines globalThis.gtaSolver.
// Self-contained inside one function, so the page can also run it in a Web Worker.
//
// Problem: every order must be picked up (not before it is ready) and then dropped
// off by one driver; a driver carries at most `capacity` orders at once.
// Objective, the same as app/routing.objective():
//     sum over orders of delivery time + latenessWeight * (minutes past the promise)
// plus driveWeight * (minutes driven). Times are minutes from "now".
//
// Instance: {
//   n, drivers, capacity, service, latenessWeight, driveWeight,
//   ready[i], deadline[i] (null: no promise),
//   start[k][stop]   minutes from driver k to a stop
//   travel[a][b]     minutes between stops; stop i is order i's pickup, n+i its drop-off
// }
function gtaSolverFactory() {
  const EPS = 1e-9;

  const orderCost = (inst, i, t) => {
    const due = inst.deadline[i];
    return t + (due !== null && t > due ? inst.latenessWeight * (t - due) : 0);
  };

  /** Walk one driver's stop list. Null when it breaks a rule. */
  function evaluate(inst, k, stops) {
    const { n } = inst;
    let t = 0, cost = 0, drive = 0, last = -1;
    const aboard = new Set(), legs = [];
    for (const s of stops) {
      const move = last < 0 ? inst.start[k][s] : inst.travel[last][s];
      const arrive = t + move;
      drive += move;
      let begin = arrive;
      if (s < n) {
        if (aboard.size >= inst.capacity) return null;
        aboard.add(s);
        begin = Math.max(arrive, inst.ready[s]);
      } else if (!aboard.delete(s - n)) return null;
      t = begin + inst.service;
      if (s >= n) cost += orderCost(inst, s - n, t);
      legs.push({ stop: s, depart: arrive - move, arrive, begin, leave: t });
      last = s;
    }
    if (aboard.size) return null;
    return { cost: cost + inst.driveWeight * drive, drive, finish: t, legs };
  }

  const total = (inst, routes) => {
    let sum = 0;
    for (let k = 0; k < routes.length; k++) {
      const e = evaluate(inst, k, routes[k]);
      if (!e) return Infinity;
      sum += e.cost;
    }
    return sum;
  };

  /** Cheapest place for order i in driver k's list. */
  function bestInsert(inst, k, stops, i) {
    let best = null;
    for (let a = 0; a <= stops.length; a++) {
      for (let b = a; b <= stops.length; b++) {
        const cand = [...stops.slice(0, a), i, ...stops.slice(a, b), inst.n + i, ...stops.slice(b)];
        const e = evaluate(inst, k, cand);
        if (e && (!best || e.cost < best.cost - EPS)) best = { cost: e.cost, stops: cand };
      }
    }
    return best;
  }

  /** Good, not guaranteed: cheapest insertion, then move and swap orders until stuck. */
  function heuristic(inst) {
    const { n, drivers } = inst;
    const routes = Array.from({ length: drivers }, () => []);
    const cost = new Array(drivers).fill(0);
    const left = new Set(Array.from({ length: n }, (_, i) => i));
    while (left.size) {
      let pick = null;
      for (const i of left) {
        for (let k = 0; k < drivers; k++) {
          const r = bestInsert(inst, k, routes[k], i);
          if (r && (!pick || r.cost - cost[k] < pick.gain - EPS)) pick = { i, k, r, gain: r.cost - cost[k] };
        }
      }
      routes[pick.k] = pick.r.stops;
      cost[pick.k] = pick.r.cost;
      left.delete(pick.i);
    }
    const without = (stops, i) => stops.filter((s) => s !== i && s !== n + i);
    const costOf = (k, stops) => evaluate(inst, k, stops).cost;
    const owner = (i) => routes.findIndex((r) => r.includes(i));
    for (let improved = true; improved; ) {
      improved = false;
      for (let i = 0; i < n; i++) {
        const k = owner(i), rest = without(routes[k], i), restCost = costOf(k, rest);
        let best = null;
        for (let m = 0; m < drivers; m++) {
          const base = m === k ? rest : routes[m];
          const r = bestInsert(inst, m, base, i);
          if (!r) continue;
          const delta = m === k ? r.cost - cost[k] : r.cost - cost[m] + restCost - cost[k];
          if (delta < -1e-7 && (!best || delta < best.delta)) best = { m, r, delta };
        }
        if (best) {
          if (best.m !== k) { routes[k] = rest; cost[k] = restCost; }
          routes[best.m] = best.r.stops; cost[best.m] = best.r.cost;
          improved = true;
        }
      }
      for (let i = 0; i < n; i++) {
        for (let j = i + 1; j < n; j++) {
          const a = owner(i), b = owner(j);
          if (a === b) continue;
          const x = bestInsert(inst, a, without(routes[a], i), j);
          const y = bestInsert(inst, b, without(routes[b], j), i);
          if (x && y && x.cost + y.cost < cost[a] + cost[b] - 1e-7) {
            routes[a] = x.stops; cost[a] = x.cost;
            routes[b] = y.stops; cost[b] = y.cost;
            improved = true;
          }
        }
      }
    }
    return { routes, cost: total(inst, routes) };
  }

  /**
   * Proven optimum. For each driver, find the cheapest route through every subset of
   * orders; then choose the split of orders over drivers with the lowest sum.
   *
   * Routes grow stop by stop. Of two partial routes that have delivered and carry the
   * same orders and end at the same stop, one that is no later and no costlier replaces
   * the other (costs never fall when time rises). A partial route is dropped when even
   * the best imaginable completion costs more than the heuristic plan.
   */
  function exact(inst, { maxLabels = 2e6, onProgress } = {}) {
    const { n, drivers, capacity, service } = inst;
    const upper = heuristic(inst);
    const FULL = 1 << n;

    // Floor per order: carried directly by whichever driver is best placed.
    const floor = [];
    for (let i = 0; i < n; i++) {
      let t = Infinity;
      for (let k = 0; k < drivers; k++) t = Math.min(t, Math.max(inst.start[k][i], inst.ready[i]));
      floor.push(orderCost(inst, i, t + service + inst.travel[i][n + i] + service));
    }
    const slack = upper.cost - floor.reduce((a, b) => a + b, 0) + 1e-6;

    let made = 0;
    const perDriver = [];
    for (let k = 0; k < drivers; k++) {
      const cheapest = new Float64Array(FULL).fill(Infinity);
      const via = new Array(FULL).fill(null);
      cheapest[0] = 0;
      // label: {t, c, x (cost above the floors), last, aboard, done, prev}
      let layer = [{ t: 0, c: 0, x: 0, last: -1, aboard: 0, done: 0, prev: null }];
      while (layer.length) {
        const next = new Map();
        for (const L of layer) {
          if (L.dead) continue;
          let load = 0;
          for (let m = L.aboard; m; m &= m - 1) load++;
          for (let s = 0; s < 2 * n; s++) {
            const pickup = s < n, i = pickup ? s : s - n, bit = 1 << i;
            if (pickup ? (L.aboard | L.done) & bit || load >= capacity : !(L.aboard & bit)) continue;
            const move = L.last < 0 ? inst.start[k][s] : inst.travel[L.last][s];
            let t = L.t + move, c = L.c + inst.driveWeight * move, x = L.x + inst.driveWeight * move;
            if (pickup) t = Math.max(t, inst.ready[i]);
            t += service;
            let { aboard, done } = L;
            if (pickup) aboard |= bit;
            else {
              aboard ^= bit; done |= bit;
              const paid = orderCost(inst, i, t);
              c += paid; x += paid - floor[i];
            }
            let bound = x;
            for (let m = aboard; m; m &= m - 1) {
              const j = 31 - Math.clz32(m & -m);
              bound += Math.max(0, orderCost(inst, j, t + inst.travel[s][n + j] + service) - floor[j]);
            }
            if (bound > slack) continue;
            const key = (done * FULL + aboard) * 2 * n + s;
            let peers = next.get(key);
            if (!peers) next.set(key, (peers = []));
            let beaten = false;
            for (const p of peers) if (p.t <= t + EPS && p.c <= c + EPS) { beaten = true; break; }
            if (beaten) continue;
            for (let q = peers.length - 1; q >= 0; q--) {
              if (t <= peers[q].t + EPS && c <= peers[q].c + EPS) peers.splice(q, 1);
            }
            peers.push({ t, c, x, last: s, aboard, done, prev: L });
            if (++made > maxLabels) return { ...upper, proven: false, labels: made };
          }
        }
        layer = [];
        for (const peers of next.values()) {
          for (const L of peers) {
            layer.push(L);
            if (!L.aboard && L.c < cheapest[L.done]) { cheapest[L.done] = L.c; via[L.done] = L; }
          }
        }
      }
      perDriver.push({ cheapest, via });
      onProgress?.((k + 1) / (drivers + 1));
    }

    // Split the orders: best[S] = cheapest way for the drivers so far to serve S.
    let best = new Float64Array(FULL).fill(Infinity);
    best[0] = 0;
    const choice = [];
    for (let k = 0; k < drivers; k++) {
      const { cheapest } = perDriver[k];
      const sets = [];
      for (let S = 0; S < FULL; S++) if (cheapest[S] < Infinity) sets.push(S);
      const now = new Float64Array(FULL).fill(Infinity), pick = new Int32Array(FULL);
      for (const S of sets) {
        const c = cheapest[S], rest = (FULL - 1) ^ S;
        for (let R = rest; ; R = (R - 1) & rest) {
          const v = best[R] + c;
          if (v < now[R | S]) { now[R | S] = v; pick[R | S] = S; }
          if (!R) break;
        }
      }
      best = now;
      choice.push(pick);
    }
    const routes = [];
    for (let k = drivers - 1, S = FULL - 1; k >= 0; k--) {
      const mine = choice[k][S], stops = [];
      for (let L = perDriver[k].via[mine]; L && L.last >= 0; L = L.prev) stops.unshift(L.last);
      routes[k] = stops;
      S ^= mine;
    }
    return { routes, cost: total(inst, routes), proven: true, labels: made, heuristicCost: upper.cost };
  }

  /**
   * The rule the service uses today (policy "cost" in app/dispatch_policy.py): one order
   * per driver at a time; whenever drivers are free, take the cheapest
   * (minutes to pickup - ageWeight * minutes waited) pair, repeatedly.
   */
  function oneAtATime(inst, ageWeight = 0.25) {
    const { n, drivers, service } = inst;
    const routes = Array.from({ length: drivers }, () => []);
    const free = new Array(drivers).fill(0);
    const waiting = new Set(Array.from({ length: n }, (_, i) => i));
    while (waiting.size) {
      const now = Math.min(...free);
      const pairs = [];
      for (const i of waiting) {
        for (let k = 0; k < drivers; k++) {
          if (free[k] > now + EPS) continue;
          const at = routes[k].length ? routes[k][routes[k].length - 1] : -1;
          const move = at < 0 ? inst.start[k][i] : inst.travel[at][i];
          pairs.push([move - ageWeight * now, i, k, move]);
        }
      }
      pairs.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
      const used = new Set();
      for (const [, i, k, move] of pairs) {
        if (!waiting.has(i) || used.has(k)) continue;
        used.add(k);
        waiting.delete(i);
        routes[k].push(i, n + i);
        free[k] = Math.max(now + move, inst.ready[i]) + service + inst.travel[i][n + i] + service;
      }
    }
    return { routes, cost: total(inst, routes) };
  }

  return { evaluate, total, heuristic, exact, oneAtATime };
}
globalThis.gtaSolverFactory = gtaSolverFactory;
globalThis.gtaSolver = gtaSolverFactory();
