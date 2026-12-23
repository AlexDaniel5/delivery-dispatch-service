// Shortest-time routing over map.js. Plain script: defines globalThis.gtaRoads(map).
function gtaRoads(map) {
  const [south, west, north, east] = map.bbox;
  const N = map.nodeCount, E = map.edges.length;
  const midLat = ((south + north) / 2) * Math.PI / 180;
  const KM_LAT = 111.195, KM_LON = KM_LAT * Math.cos(midLat);
  const unpack = (flat) => {
    const pts = new Float64Array(flat.length);
    for (let i = 0, x = 0, y = 0; i < flat.length; i += 2) {
      x += flat[i]; y += flat[i + 1];
      pts[i] = x / 1e5 * KM_LON;                       // km east of the west edge
      pts[i + 1] = (north - south - y / 1e5) * KM_LAT; // km south of the north edge
    }
    return pts;
  };
  const shapes = map.edges.map((e) => unpack(e[6]));
  const pos = new Float64Array(2 * N);
  const degree = new Int32Array(N + 1);
  map.edges.forEach(([u, v, two], e) => {
    const s = shapes[e];
    pos[2 * u] = s[0]; pos[2 * u + 1] = s[1];
    pos[2 * v] = s[s.length - 2]; pos[2 * v + 1] = s[s.length - 1];
    degree[u + 1]++; if (two) degree[v + 1]++;
  });
  for (let i = 0; i < N; i++) degree[i + 1] += degree[i];
  const at = degree.slice(), arcs = new Int32Array(degree[N]); // edge index, ~index when reversed
  map.edges.forEach(([u, v, two], e) => { arcs[at[u]++] = e; if (two) arcs[at[v]++] = ~e; });

  /** Fastest times (minutes) from a node to every node, with the arc used to get there. */
  function from(source) {
    const time = new Float64Array(N).fill(Infinity), came = new Int32Array(N), seen = new Uint8Array(N);
    const heap = [[0, source]];
    time[source] = 0;
    while (heap.length) {
      const [t, u] = heap[0], tail = heap.pop();
      if (heap.length) {
        let i = 0;
        for (;;) {
          let c = 2 * i + 1;
          if (c >= heap.length) break;
          if (c + 1 < heap.length && heap[c + 1][0] < heap[c][0]) c++;
          if (heap[c][0] >= tail[0]) break;
          heap[i] = heap[c]; i = c;
        }
        heap[i] = tail;
      }
      if (seen[u]) continue;
      seen[u] = 1;
      for (let a = degree[u]; a < degree[u + 1]; a++) {
        const arc = arcs[a], e = map.edges[arc < 0 ? ~arc : arc], v = arc < 0 ? e[0] : e[1];
        const nt = t + e[4] / 60;
        if (nt < time[v]) {
          time[v] = nt; came[v] = arc;
          let i = heap.push(null) - 1;
          while (i > 0) {
            const p = (i - 1) >> 1;
            if (heap[p][0] <= nt) break;
            heap[i] = heap[p]; i = p;
          }
          heap[i] = [nt, v];
        }
      }
    }
    return { source, time, came };
  }

  /** The drive to `target` as points: x, y in km and t in minutes since leaving. */
  function path(tree, target) {
    const used = [];
    for (let v = target; v !== tree.source; ) {
      const arc = tree.came[v];
      used.push(arc);
      v = arc < 0 ? map.edges[~arc][1] : map.edges[arc][0];
    }
    used.reverse();
    const x = [pos[2 * tree.source]], y = [pos[2 * tree.source + 1]], t = [0];
    let clock = 0, km = 0;
    for (const arc of used) {
      const id = arc < 0 ? ~arc : arc, s = shapes[id], m = s.length / 2, minutes = map.edges[id][4] / 60;
      const px = [], py = [];
      for (let i = 0; i < m; i++) { const j = arc < 0 ? m - 1 - i : i; px.push(s[2 * j]); py.push(s[2 * j + 1]); }
      let len = 0; const cum = [0];
      for (let i = 1; i < m; i++) cum.push((len += Math.hypot(px[i] - px[i - 1], py[i] - py[i - 1])));
      for (let i = 1; i < m; i++) { x.push(px[i]); y.push(py[i]); t.push(clock + (len ? cum[i] / len : 1) * minutes); }
      clock += minutes; km += map.edges[id][5] / 1000;
    }
    return { x, y, t, minutes: clock, km };
  }

  // Addresses sit on ordinary streets, never on a highway or its ramps.
  const street = new Uint8Array(N);
  for (const e of map.edges) if (e[3] > 0) street[e[0]] = street[e[1]] = 1;

  const project = (lat, lon) => [(lon - west) * KM_LON, (north - lat) * KM_LAT];
  function nearest(x, y) {
    let best = 0, d = Infinity;
    for (let i = 0; i < N; i++) {
      if (!street[i]) continue;
      const dx = pos[2 * i] - x, dy = pos[2 * i + 1] - y, q = dx * dx + dy * dy;
      if (q < d) { d = q; best = i; }
    }
    return { node: best, km: Math.sqrt(d) };
  }
  return {
    from, path, nearest, project, pos, shapes, nodeCount: N, edgeCount: E,
    width: (east - west) * KM_LON, height: (north - south) * KM_LAT,
    shore: map.shore.map(unpack),
  };
}
globalThis.gtaRoads = gtaRoads;
