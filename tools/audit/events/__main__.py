"""Event-delivery correctness, authorization and abuse experiments.

    export AUDIT_DATABASE_URL=postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_events
    python -m tools.audit.events                          # regression set (see below)
    python -m tools.audit.events --only resume_gap listener_backfill_gap
    python -m tools.audit.events --only workload --workers 4 --seconds 30
    python -m tools.audit.events --only fix_cost --seconds 8

Each experiment prints PASS/FAIL lines with what it measured. The process exits
non-zero if any check fails, so the default set doubles as a regression check:
today it FAILS (the gaps are reproduced); after a fix it should pass.

With ``--patch commit-order`` the harness and the servers it starts run the
prototype fix B2 (tools/audit/events/commit_order.py); the ordering
experiments are then expected to pass.

Regression set (default, ~30 s):

resume_gap             Deterministic. A real command is frozen just before
                       COMMIT holding event id n; a second command commits n+1.
                       A WebSocket client resuming with ?since=<highest id
                       seen> never receives n. Two cases: pickup vs pickup, and
                       courier-offline re-queue vs POST /orders (dispatch lock).
listener_backfill_gap  Deterministic. Same setup, but the server's LISTEN
                       connection is killed before n commits: its back-fill
                       (id > last published) skips n, so a client that never
                       disconnects misses it too.
savepoint_drops_event  Deterministic. A lost assignment claim rolls back a
                       SAVEPOINT; SQLAlchemy fires after_rollback for it and
                       the app discards *all* pending events of the outer
                       transaction, so the order's creation event commits but
                       is never published live (replay still has it).
fix_correctness        Deterministic. The same frozen-transaction interleaving
                       against the two prototype cursors (xid-horizon and
                       commit sequence, tools/audit/events/outbox.py): neither
                       may expose n+1 before n, nor skip n.
authz_surface          What a key issued to one courier's app can do today
                       (every check FAILS until authorization exists).

Measurements (run explicitly with --only):

workload               Real server (--workers uvicorn workers), concurrent
                       order lifecycle traffic, WebSocket clients that
                       reconnect with ?since=, and database pollers using the
                       naive id cursor and the prototype cursors. Counts gaps
                       and out-of-order deliveries. --variant commitseq installs
                       the commit-sequence trigger instead of the xid column.
fix_cost               Write throughput / latency of event-producing
                       transactions: baseline vs xid column vs commit-sequence
                       trigger, at several concurrency levels; reader cost and
                       horizon stall from a long-running writer.
replay                 ?since=0 replay of --events events: time, server RSS,
                       concurrent replays, and a live burst during replay.
ws_flood               --connections idle WebSocket connections from one key:
                       acceptance, server RSS, fan-out latency of one event.
create_flood           POST /orders flood from one key: throughput, status
                       codes, and latency seen by another client meanwhile.
sqlite_order           On SQLite, can event ids commit out of order? (no)
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable

from tools.audit._db import bootstrap_app_environment, reset_schema

URL = bootstrap_app_environment()

from tools.audit.events import abuse, authz, commit_order, ordering, outbox  # noqa: E402
from tools.audit.events._common import APP, Check  # noqa: E402

DEFAULT = [
    "resume_gap",
    "listener_backfill_gap",
    "savepoint_drops_event",
    "fix_correctness",
    "authz_surface",
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--workers", type=int, default=4, help="uvicorn workers (workload)")
    parser.add_argument("--seconds", type=float, default=20, help="duration (workload, fix_cost)")
    parser.add_argument("--variant", choices=["xid", "commitseq"], default="xid")
    parser.add_argument("--events", type=int, default=100_000, help="events to seed (replay)")
    parser.add_argument("--connections", type=int, default=1000, help="sockets (ws_flood)")
    parser.add_argument(
        "--patch",
        choices=["commit-order"],
        help="run against the prototype fix B2 (ids drawn at commit; commit_order.py)",
    )
    args = parser.parse_args(argv)
    if args.patch == "commit-order":
        commit_order.install()
        APP["module"] = "tools.audit.events.patched_app:app"

    experiments: dict[str, Callable[[], list[Check]]] = {
        "resume_gap": ordering.resume_gap,
        "listener_backfill_gap": ordering.listener_backfill_gap,
        "savepoint_drops_event": ordering.savepoint_drops_event,
        "fix_correctness": outbox.fix_correctness,
        "authz_surface": authz.authz_surface,
        "workload": lambda: outbox.workload(args.workers, args.seconds, args.variant),
        "fix_cost": lambda: outbox.fix_cost(args.seconds),
        "replay": lambda: abuse.replay(args.events),
        "ws_flood": lambda: abuse.ws_flood(args.connections),
        "create_flood": lambda: abuse.create_flood(args.workers, args.seconds),
        "sqlite_order": outbox.sqlite_order,
    }
    selected = args.only or DEFAULT
    unknown = sorted(set(selected) - set(experiments))
    if unknown:
        parser.error(f"unknown experiments {unknown}; choose from {sorted(experiments)}")
    reset_schema()
    failed = False
    for name in selected:
        start = time.monotonic()
        try:
            checks = experiments[name]()
        except Exception as exc:
            checks = [("experiment ran", False, f"{type(exc).__name__}: {exc}")]
        finally:
            outbox.drop_prototype_schema()
        print(f"== {name} ({time.monotonic() - start:.1f}s)", flush=True)
        for desc, ok, detail in checks:
            failed |= not ok
            print(f"  {'PASS' if ok else 'FAIL'} {desc}" + (f"  [{detail}]" if detail else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
