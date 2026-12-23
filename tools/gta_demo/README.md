# GTA dispatch map (frontend prototype)

A dispatcher's screen for this service, on a real road map of the Greater Toronto
Area. Orders have a pickup, a ready time and a promised delivery time. The page finds
the best routes for all drivers, animates them, and compares them with the rule the
service uses today. Orders and drivers are made up, and the page does **not** talk to
the API.

Open `index.html` in a browser; there is no build step or server.

| File | Purpose |
|---|---|
| `index.html` | The page |
| `solver.js` | Exact solver, heuristic, and the service's one-order-at-a-time rule |
| `roads.js` | Fastest routes over the road graph (Dijkstra) |
| `map.js` | Generated: roads, shoreline, place names |
| `build_map.py` | Builds `map.js` from OpenStreetMap extracts |
| `verify.py`, `solve_cli.mjs` | Check the solver against `app/routing.py`, `app/planner.py`, `app/dispatch_policy.py` |
| `browser_check.mjs` | Uses the page in headless Chrome and checks the plans it shows |

## What "best" means

The lowest value of the objective in `app/routing.py`: total delivery time, plus two
more minutes for each minute past the promise. Driving time is added with weight 0.01
(a tie-breaker), or 1 for "a balance with less driving". One consequence of minimising
a total: when drivers are short, the best plan can leave one order very late to speed
up several others.

"Proven best" is a guarantee for that objective and these travel times. The solver
finds each driver's cheapest route through every useful set of orders, then the best
split of orders over drivers (`exact` in `solver.js`). It stops after 2 million partial
routes. With 16 orders and one to three drivers it hits that limit; the page then shows
the heuristic plan and says it is not proven.

## Assumptions

* All orders are known at 11:00. The live service sees them arrive one by one, so real
  gains over the current rule would differ from the ones shown.
* Drive times are length / (speed limit x 0.80 on highways, 0.60 on primary and 0.55 on
  secondary roads). These factors are assumptions, not measurements. No live traffic,
  turn restrictions or tolls (routes use the 407).
* Three orders on board at most; two minutes per stop. The 45-minute ride limit in
  `app/routing.py` is not enforced.
* "One at a time" is policy `cost` with road travel times in place of straight-line
  ones, and without the 10 km pickup radius.

Using these routes in the service needs multi-stop routes in the data model: R9 in
`PHASE2_ROADMAP.md`.

## Checks

```bash
python -m tools.gta_demo.verify             # solver vs exhaustive search and app.planner
python -m tools.gta_demo.verify --mutants   # nine deliberate faults must all be caught
node tools/gta_demo/browser_check.mjs OUT   # the page itself; OUT gets screenshots
python -m tools.gta_demo.verify --plan OUT/page_plan.json
```

They need Node 22+ and Chrome, and are not part of CI.

## Rebuilding the map

Save these [Overpass](https://overpass-api.de/) results in one folder, then run
`python -I tools/gta_demo/build_map.py FOLDER tools/gta_demo/map.js`. `BOX` is
`(43.42,-79.86,43.98,-79.02)`.

* `roads.json`: `[out:json];way["highway"~"^(motorway|trunk|primary|motorway_link|trunk_link|primary_link)$"]BOX;out body;>;out skel qt;`
* `secondary.json`: `[out:json];way["highway"~"^(secondary|secondary_link)$"]BOX;out body;>;out skel qt;`
* `lake.json`: `[out:json];rel(1206310);way(r)(43.2,-80.0,44.0,-78.9);out geom;`
* `places.json`: `[out:json];node["place"~"^(city|town|suburb|village|neighbourhood|quarter)$"]["name"]BOX;out;`

Map data (c) OpenStreetMap contributors, available under the
[ODbL](https://www.openstreetmap.org/copyright). `map.js` was built from data of
2026-12-23.
