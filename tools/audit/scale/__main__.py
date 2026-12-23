"""Scalability experiments (PostgreSQL). See ``FINDINGS.md`` for results.

All experiments recreate the schema in the audit database (``tools.audit._db``
guards against anything else) and use fixed seeds.

    export AUDIT_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_scale

1. Dispatch-lock ceiling: ramp a mixed workload (orders, pickups, deliveries,
   location pings) until latency or throughput saturates.

       python -m tools.audit.scale load --mode inproc --threads 32 \\
           --couriers 10000 --orders-per-s 10 --steps 1,2,4,8,16
       python -m tools.audit.scale load --mode http --workers 4 \\
           --couriers 10000 --orders-per-s 10 --steps 1,2,4,8

   Per step: offered/achieved rates, latency percentiles per operation (from
   the scheduled time), lock busy fraction (sum of hold time / wall time),
   lock wait percentiles, hold time by operation, PostgreSQL wait events and
   connection count (sampled every 100 ms), CPU of app / load generator / the
   database backends serving the audit database.

2. Zone-partitioned locks (prototype, monkeypatched; see ``_instrument.py``):

       python -m tools.audit.scale load --mode inproc --lock zone --zone-km 20 ...
       python -m tools.audit.scale load --mode inproc --lock zone_naive ...

3. Location path variants:

       python -m tools.audit.scale load ... --kick precheck   # unlocked pre-check
       python -m tools.audit.scale load ... --kick never      # no dispatch on pings

4. Database at volume (EXPLAIN ANALYZE of hot queries, sizes, HOT updates):

       python -m tools.audit.scale db --orders 3000000 --couriers 10000

5. WebSocket fan-out (one uvicorn worker, N clients, R events/s):

       python -m tools.audit.scale ws --clients 100,500,1000 --rates 10,50,200

6. CPU per call, single-threaded and uncontended (``--profile`` for cProfile):

       python -m tools.audit.scale cpu

7. Phase 3 lock options (FINDINGS.md, finding 6; ``_strategies.py``):

       python -m tools.audit.scale load ... --lock {region,none,loop} \\
           [--create-split] [--no-pre-ping] [--loop-ms 100] [--event-lock none]
       python -m tools.audit.scale race --lock {global,region,region_naive,none,none_unsafe,loop}
       python -m tools.audit.scale summary results/phase3/w3_*.json

``--json FILE`` writes the full measurements. Results behind FINDINGS.md are in
``results/`` (``current/`` = app as of the commit-ordered event ids change;
``pre_commit_ordering/`` = commit 156332e).
"""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m tools.audit.scale", description=__doc__.split("\n")[0]
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    load = sub.add_parser("load", help="mixed-workload ramp (experiments 1-3)")
    load.add_argument("--mode", choices=["inproc", "http"], default="inproc")
    load.add_argument("--threads", type=int, default=32, help="inproc: service threads")
    load.add_argument("--workers", type=int, default=4, help="http: uvicorn workers")
    load.add_argument("--pool-size", type=int, default=6, help="http: per-worker DB pool")
    load.add_argument("--max-overflow", type=int, default=4, help="http: per-worker overflow")
    load.add_argument("--threadpool", type=int, default=0, help="http: 0 = pool size")
    load.add_argument("--client-conns", type=int, default=256, help="http: client connections")
    load.add_argument("--couriers", type=int, default=2000)
    load.add_argument("--cities", type=int, default=4)
    load.add_argument("--city-km", type=float, default=30.0)
    load.add_argument("--orders-per-s", type=float, default=5.0)
    load.add_argument("--ping-interval", type=float, default=7.5)
    load.add_argument("--utilization", type=float, default=0.6)
    load.add_argument("--steps", default="1,2,4")
    load.add_argument("--step-s", type=float, default=30.0)
    load.add_argument("--history", type=int, default=100_000)
    load.add_argument("--sweep-interval", type=float, default=10.0)
    load.add_argument(
        "--lock",
        choices=["global", "zone", "zone_naive", "region", "region_naive", "none", "loop"],
        default="global",
        help="dispatch serialisation (region/none/loop: phase-3 prototypes, _strategies.py)",
    )
    load.add_argument(
        "--create-split",
        action="store_true",
        help="commit the new order first, then dispatch it in a second transaction",
    )
    load.add_argument("--no-pre-ping", action="store_true", help="disable pool_pre_ping")
    load.add_argument("--loop-ms", type=float, default=100.0, help="--lock loop: tick period")
    load.add_argument(
        "--event-lock",
        choices=["app", "none"],
        default="app",
        help="none: drop the event-ordering lock (upper bound; breaks event order)",
    )
    load.add_argument("--zone-km", type=float, default=20.0)
    load.add_argument("--kick", choices=["always", "precheck", "never"], default="always")
    load.add_argument(
        "--release-conn",
        action="store_true",
        help="prototype fix: return the DB connection before the response is serialised",
    )
    load.add_argument("--events", choices=["postgres", "local"], default="postgres")
    load.add_argument("--seed", type=int, default=1)
    load.add_argument("--json")

    db = sub.add_parser("db", help="database at volume (experiment 4)")
    db.add_argument("--orders", type=int, default=3_000_000)
    db.add_argument("--couriers", type=int, default=10_000)
    db.add_argument("--pings", type=int, default=20_000, help="location updates for HOT stats")
    db.add_argument("--skip-seed", action="store_true", help="reuse the existing dataset")
    db.add_argument("--json")

    ws = sub.add_parser("ws", help="WebSocket fan-out (experiment 5)")
    ws.add_argument("--clients", default="100,500,1000")
    ws.add_argument("--rates", default="10,50,200")
    ws.add_argument("--seconds", type=float, default=15.0)
    ws.add_argument("--client-procs", type=int, default=8)
    ws.add_argument("--json")

    race = sub.add_parser("race", help="targeted race checks for the lock modes (finding 6)")
    race.add_argument(
        "--lock",
        choices=["global", "region", "region_naive", "none", "none_unsafe", "loop"],
        default="global",
    )
    race.add_argument("--create-split", action="store_true")
    race.add_argument("--rounds", type=int, default=100)
    race.add_argument("--scenarios", default="wakeup,border,hot,swarm")
    race.add_argument("--loop-ms", type=float, default=50.0)
    race.add_argument("--json")

    summ = sub.add_parser("summary", help="comparison table from load --json files")
    summ.add_argument("files", nargs="+")

    cpu = sub.add_parser("cpu", help="CPU per service call, uncontended (experiment 6)")
    cpu.add_argument("--pings", type=int, default=400)
    cpu.add_argument("--orders", type=int, default=150)
    cpu.add_argument("--profile", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "summary":
        from tools.audit.scale._summary import summarize

        print(summarize(args.files))
        return 0

    from tools.audit._db import bootstrap_app_environment

    extra = {"DISPATCH_EVENT_TRANSPORT": args.events} if args.cmd == "load" else {}
    if args.cmd in ("cpu", "race"):
        extra = {"DISPATCH_EVENT_TRANSPORT": "postgres"}
    url = bootstrap_app_environment(**extra)

    if args.cmd == "load":
        from tools.audit.scale._load import dump, run_load

        dump(run_load(args, url), args.json)
    elif args.cmd == "race":
        import json

        from tools.audit.scale._race import run_race

        res = run_race(args, url)
        if args.json:
            with open(args.json, "w") as f:
                json.dump(res, f, indent=1)
    elif args.cmd == "cpu":
        from tools.audit.scale._cpu import run_cpu

        run_cpu(args, url)
    elif args.cmd == "db":
        from tools.audit.scale._dbscale import run_db

        run_db(args, url)
    else:
        from tools.audit.scale._ws import run_ws

        run_ws(args, url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
