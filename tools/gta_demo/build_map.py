"""Build ``map.js`` (road graph and shoreline for the GTA demo) from OpenStreetMap extracts.

Standard library only. Usage (see README.md for the Overpass queries):

    python -I tools/gta_demo/build_map.py RAW_DIR tools/gta_demo/map.js

RAW_DIR holds ``roads.json``, ``secondary.json``, ``lake.json`` and
``places.json``. The data is (c) OpenStreetMap contributors, ODbL.

Steps: directed graph from the ways -> largest strongly connected component (so
every address can reach every other) -> merge chains of shape points into single
edges -> simplify geometry. Travel time is length / (speed limit x a factor per
road class): an assumption standing in for traffic and signals, not measured.
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

BBOX = (43.42, -79.86, 43.98, -79.02)  # south, west, north, east
CLASSES = {"motorway": 0, "trunk": 0, "primary": 1, "secondary": 2}
DEFAULT_KMH = {0: 100.0, 1: 60.0, 2: 50.0}
LINK_KMH = 50.0
# Share of the speed limit actually achieved (assumption: ordinary daytime traffic).
ACHIEVED = {0: 0.80, 1: 0.60, 2: 0.55}
ROAD_TOLERANCE_KM = 0.025
SHORE_TOLERANCE_KM = 0.03

KM_LAT = 111.195
KM_LON = KM_LAT * math.cos(math.radians((BBOX[0] + BBOX[2]) / 2))

Point = tuple[float, float]  # lat, lon


def km(a: Point, b: Point) -> float:
    return math.hypot((a[0] - b[0]) * KM_LAT, (a[1] - b[1]) * KM_LON)


def simplify(pts: list[Point], tol: float) -> list[Point]:
    """Douglas-Peucker, iterative."""
    keep = {0, len(pts) - 1}
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = pts[a][1] * KM_LON, pts[a][0] * KM_LAT
        dx, dy = pts[b][1] * KM_LON - ax, pts[b][0] * KM_LAT - ay
        length2 = dx * dx + dy * dy
        worst, at = tol, -1
        for i in range(a + 1, b):
            px, py = pts[i][1] * KM_LON - ax, pts[i][0] * KM_LAT - ay
            t = max(0.0, min(1.0, (px * dx + py * dy) / length2)) if length2 else 0.0
            d = math.hypot(px - t * dx, py - t * dy)
            if d > worst:
                worst, at = d, i
        if at >= 0:
            keep.add(at)
            stack += [(a, at), (at, b)]
    return [pts[i] for i in sorted(keep)]


def speed_limit(tags: dict[str, str], cls: int, link: bool) -> float:
    m = re.match(r"^(\d+)(?:\s*km/h)?$", tags.get("maxspeed", ""))
    if m:
        return float(m.group(1))
    return LINK_KMH if link else DEFAULT_KMH[cls]


def load(raw: Path) -> tuple[dict[int, Point], dict[int, dict[int, tuple[float, float, int]]]]:
    """Node positions and directed segments ``u -> v -> (minutes, km, class)``."""
    pos: dict[int, Point] = {}
    ways: dict[int, dict] = {}
    for name in ("roads.json", "secondary.json"):
        for el in json.loads((raw / name).read_text())["elements"]:
            if el["type"] == "node":
                pos[el["id"]] = (el["lat"], el["lon"])
            elif el["type"] == "way":
                ways[el["id"]] = el
    south, west, north, east = BBOX
    seg: dict[int, dict[int, tuple[float, float, int]]] = defaultdict(dict)
    for w in ways.values():
        tags = w["tags"]
        kind = tags["highway"]
        link = kind.endswith("_link")
        cls = CLASSES[kind.removesuffix("_link")]
        if tags.get("access") in ("no", "private"):
            continue
        kmh = speed_limit(tags, cls, link) * ACHIEVED[cls]
        oneway = tags.get("oneway", "yes" if kind.startswith("motorway") else "no")
        if tags.get("junction") in ("roundabout", "circular"):
            oneway = "yes"
        for u, v in zip(w["nodes"], w["nodes"][1:], strict=False):
            if u == v or u not in pos or v not in pos:
                continue
            if not all(south <= pos[n][0] <= north and west <= pos[n][1] <= east for n in (u, v)):
                continue
            d = km(pos[u], pos[v])
            cost = (d / kmh * 60.0, d, cls)
            if oneway != "-1":
                seg[u][v] = min(cost, seg[u].get(v, cost))
            if oneway not in ("yes", "1", "true"):
                seg[v][u] = min(cost, seg[v].get(u, cost))
    return pos, seg


def largest_scc(seg: dict[int, dict[int, tuple[float, float, int]]]) -> set[int]:
    """Kosaraju, iterative."""
    back: dict[int, list[int]] = defaultdict(list)
    for u, out in seg.items():
        for v in out:
            back[v].append(u)
    order: list[int] = []
    seen: set[int] = set()
    for root in list(seg):
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(seg[root]))]
        while stack:
            u, it = stack[-1]
            for v in it:
                if v not in seen:
                    seen.add(v)
                    stack.append((v, iter(seg.get(v, ()))))
                    break
            else:
                order.append(u)
                stack.pop()
    best: set[int] = set()
    done: set[int] = set()
    for root in reversed(order):
        if root in done:
            continue
        done.add(root)
        comp, todo = {root}, [root]
        while todo:
            for v in back[todo.pop()]:
                if v not in done:
                    done.add(v)
                    comp.add(v)
                    todo.append(v)
        if len(comp) > len(best):
            best = comp
    return best


def contract(
    pos: dict[int, Point], seg: dict[int, dict[int, tuple[float, float, int]]], keep: set[int]
) -> list[tuple[int, int, float, float, int, list[Point], bool]]:
    """Merge pass-through nodes: (u, v, minutes, km, class, geometry, two_way)."""
    out = {u: {v: c for v, c in seg[u].items() if v in keep} for u in keep}
    inn: dict[int, set[int]] = defaultdict(set)
    for u in out:
        for v in out[u]:
            inn[v].add(u)

    def through(n: int) -> bool:
        nb = set(out[n]) | inn[n]
        if len(nb) != 2:
            return False
        a, b = nb
        one = (inn[n], set(out[n])) in (({a}, {b}), ({b}, {a}))
        two = inn[n] == nb and set(out[n]) == nb
        if not (one or two):
            return False
        return len({c[2] for c in out[n].values()} | {out[m][n][2] for m in inn[n]}) == 1

    joint = {n for n in keep if not through(n)}
    chains: dict[tuple[int, ...], tuple[float, float, int]] = {}
    for u in joint:
        for first in out[u]:
            path, prev, cur = [u, first], u, first
            minutes, length, cls = out[u][first]
            while cur not in joint:
                nxt = next(v for v in out[cur] if v != prev)
                m, d, _ = out[cur][nxt]
                minutes, length = minutes + m, length + d
                path.append(nxt)
                prev, cur = cur, nxt
            if path[0] != path[-1]:
                chains[tuple(path)] = (minutes, length, cls)
    edges = []
    for path, (minutes, length, cls) in chains.items():
        twin = chains.get(path[::-1])
        if twin is not None and path > path[::-1] and abs(twin[0] - minutes) < 1e-9:
            continue  # stored once, as a two-way edge
        two_way = twin is not None and abs(twin[0] - minutes) < 1e-9
        geom = simplify([pos[n] for n in path], ROAD_TOLERANCE_KM)
        edges.append((path[0], path[-1], minutes, length, cls, geom, two_way))
    return edges


def shoreline(raw: Path) -> list[list[Point]]:
    """Lake Ontario's boundary near the map: joined chains, longest first."""
    ways = [
        [(p["lat"], p["lon"]) for p in el["geometry"] if p]
        for el in json.loads((raw / "lake.json").read_text())["elements"]
        if el["type"] == "way"
    ]
    chains = [w for w in ways if len(w) > 1]
    joined = True
    while joined:
        joined = False
        by_end: dict[Point, int] = {}
        for i, c in enumerate(chains):
            if c[0] == c[-1]:
                continue
            for end in (c[0], c[-1]):
                j = by_end.get(end)
                if j is None:
                    by_end[end] = i
                    continue
                a, b = chains[j], c
                if a[-1] != end:
                    a = a[::-1]
                if b[0] != end:
                    b = b[::-1]
                chains = [x for k, x in enumerate(chains) if k not in (i, j)] + [a + b[1:]]
                joined = True
                break
            if joined:
                break
    chains = [simplify(c, SHORE_TOLERANCE_KM) if c[0] != c[-1] else ring(c) for c in chains]
    chains = [c for c in chains if len(c) > 3 or c[0] != c[-1]]
    return sorted(chains, key=lambda c: -sum(km(a, b) for a, b in zip(c, c[1:], strict=False)))


def ring(c: list[Point]) -> list[Point]:
    half = len(c) // 2
    return simplify(c[: half + 1], SHORE_TOLERANCE_KM)[:-1] + simplify(c[half:], SHORE_TOLERANCE_KM)


def names(raw: Path) -> list[tuple[str, str, Point]]:
    """(name, kind, position) of cities and neighbourhoods; repeated names dropped."""
    found: dict[str, tuple[str, str, Point]] = {}
    for el in json.loads((raw / "places.json").read_text())["elements"]:
        tags = el["tags"]
        kind = "city" if tags["place"] in ("city", "town") else "area"
        found.setdefault(tags["name"], (tags["name"], kind, (el["lat"], el["lon"])))
    return sorted(found.values())


def signs(raw: Path, pos: dict[int, Point]) -> list[tuple[str, Point]]:
    """Highway names with points on the road itself, spread along its length."""
    along: dict[str, list[Point]] = defaultdict(list)
    south, west, north, east = BBOX
    for el in json.loads((raw / "roads.json").read_text())["elements"]:
        if el["type"] != "way" or el["tags"]["highway"] != "motorway":
            continue
        ref = el["tags"].get("ref", "").split(";")[0].removeprefix("ON ")
        name = el["tags"].get("name", "")
        label = ref.split()[0] if ref else ""
        label = {"Gardiner Expressway": "Gardiner", "Don Valley Parkway": "DVP"}.get(name, label)
        if not re.fullmatch(r"4\d\d|QEW|Gardiner|DVP", label):
            continue
        along[label] += [pos[n] for n in el["nodes"][::4] if n in pos]
    out = []
    for label, pts in sorted(along.items()):
        pts = [p for p in pts if south <= p[0] <= north and west <= p[1] <= east]
        if not pts:
            continue
        wide = max(p[1] for p in pts) - min(p[1] for p in pts)
        tall = max(p[0] for p in pts) - min(p[0] for p in pts)
        pts.sort(key=lambda p: p[1] if wide > tall else p[0])
        count = max(1, min(4, round((wide * KM_LON + tall * KM_LAT) / 14)))
        out += [(label, pts[int(len(pts) * (i + 0.5) / count)]) for i in range(count)]
    return out


def pack(pts: list[Point]) -> list[int]:
    """Delta-encoded 1e-5 degree offsets from the map's south-west corner."""
    flat, px, py = [], 0, 0
    for lat, lon in pts:
        x, y = round((lon - BBOX[1]) * 1e5), round((lat - BBOX[0]) * 1e5)
        flat += [x - px, y - py]
        px, py = x, y
    return flat


def main() -> None:
    raw, target = Path(sys.argv[1]), Path(sys.argv[2])
    pos, seg = load(raw)
    keep = largest_scc(seg)
    edges = contract(pos, seg, keep)
    index = {n: i for i, n in enumerate(sorted({n for e in edges for n in e[:2]}))}
    rows = [
        # from, to, two-way, class, travel seconds, metres, geometry
        [index[u], index[v], int(two), cls, round(m * 60, 1), round(d * 1000), pack(g)]
        for u, v, m, d, cls, g, two in edges
    ]
    shore = shoreline(raw)
    dump = json.JSONEncoder(separators=(",", ":"), ensure_ascii=False).encode
    towns, shields = names(raw), signs(raw, pos)
    lines = [
        "// Generated by build_map.py. Map data (c) OpenStreetMap contributors, ODbL.",
        "globalThis.GTA_MAP = {",
        f"bbox:{dump(BBOX)},",
        f"nodeCount:{len(index)},",
        "places:[",  # name, kind, lat, lon
        ",\n".join(dump([n, k, round(p[0], 4), round(p[1], 4)]) for n, k, p in towns),
        "],",
        "signs:[",  # label, lat, lon
        ",\n".join(dump([n, round(p[0], 4), round(p[1], 4)]) for n, p in shields),
        "],",
        "shore:[",
        ",\n".join(dump(pack(c)) for c in shore),
        "],",
        "edges:[",
        ",\n".join(dump(r) for r in rows),
        "]};",
    ]
    target.write_text("\n".join(lines) + "\n")
    print(
        f"segments {sum(map(len, seg.values()))}, connected nodes {len(keep)}/{len(seg)}, "
        f"graph {len(index)} nodes {len(rows)} edges, shore chains {[len(c) for c in shore][:12]}, "
        f"{len(towns)} places, signs {sorted({n for n, _ in shields})}, "
        f"{target.stat().st_size / 1e6:.2f} MB"
    )


if __name__ == "__main__":
    main()
