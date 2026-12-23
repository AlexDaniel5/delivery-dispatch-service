"""Mutation testing: does the test suite notice when a safety mechanism breaks?

Each mutant disables or alters one specific behaviour (a guard, a lock, a
validation). The suite runs against a *copy* of the repository with the mutant
applied -- the working tree is never modified. A mutant is KILLED when at least
one test fails, SURVIVED when the suite still passes.

    python -m tools.audit.mutation                     # SQLite, all mutants
    python -m tools.audit.mutation M01 M07             # selected mutants
    TEST_DATABASE_URL=postgresql+psycopg://.../dispatch_test \\
        python -m tools.audit.mutation --postgres      # include PG-only tests

Mutants marked ``layered`` disable one of several independent defences (for
example the dispatch advisory lock, which is backed by guarded writes and a
unique index). Surviving them is expected; killing them would need a test that
disables the other layers too. Every other survivor is a gap in the tests.

Exit status 1 if a non-layered mutant survives or a pattern no longer matches
(the catalogue must be kept in step with the code).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
COPY = ["app", "tests", "migrations", "alembic.ini", "pyproject.toml"]


@dataclass(frozen=True)
class Mutant:
    id: str
    description: str
    path: str
    old: str
    new: str
    layered: bool = False


M = Mutant
CATALOGUE: list[Mutant] = [
    # -- assignment safety ---------------------------------------------------------
    M(
        "M01",
        "claim ignores courier availability",
        "app/dispatch.py",
        ".where(Courier.id == courier_id, Courier.status == CourierStatus.AVAILABLE)",
        ".where(Courier.id == courier_id)",
        layered=True,
    ),
    M(
        "M02",
        "order writes ignore the status they read (no compare-and-set)",
        "app/dispatch.py",
        ".where(Order.id == order_id, Order.status.in_(list(expected)))",
        ".where(Order.id == order_id)",
    ),
    M(
        "M03",
        "no re-plan after a lost claim",
        "app/dispatch.py",
        "if not remaining or not (won or lost):",
        "if True:",
    ),
    M(
        "M04",
        "unassigned new orders stay pending (never queued)",
        "app/dispatch.py",
        "            if queue_leftovers:",
        "            if False:",
    ),
    M(
        "M05",
        "dispatch lock not taken by process_queue",
        "app/dispatch.py",
        '        with transaction(session, dispatch_lock=True):\n            assigned = self._dispatch_pass(session, actor="dispatcher", near=near)',
        '        with transaction(session):\n            assigned = self._dispatch_pass(session, actor="dispatcher", near=near)',
        layered=True,
    ),
    M(
        "M06",
        "one-active-order-per-courier unique index dropped",
        "app/models.py",
        '            "courier_id",\n            unique=True,',
        '            "courier_id",\n            unique=False,',
        layered=True,
    ),
    # -- lifecycle -------------------------------------------------------------------
    M(
        "M07",
        "terminal transitions don't free the courier",
        "app/dispatch.py",
        "if target in TERMINAL_STATES and current.courier_id is not None:",
        "if False:",
    ),
    M(
        "M08",
        "delivery doesn't move the courier to the drop-off",
        "app/dispatch.py",
        "                    if target == OrderStatus.DELIVERED:",
        "                    if False:",
    ),
    M(
        "M09",
        "no queue drain after a courier is freed",
        "app/dispatch.py",
        "        if freed and result.courier_id is not None:\n",
        "        if False:\n",
    ),
    M(
        "M10",
        "going offline before pickup is refused instead of re-queueing",
        "app/dispatch.py",
        "requeued = self._unassign_for_offline(session, current)",
        "raise CourierBusyError(courier_id)",
    ),
    M(
        "M11",
        "location accepted from offline couriers",
        "app/dispatch.py",
        "if lat is not None and final_status == CourierStatus.OFFLINE:",
        "if False:",
    ),
    M(
        "M12",
        "events record no previous status",
        "app/dispatch.py",
        "self._record(session, current, previous, actor=actor)",
        "self._record(session, current, None, actor=actor)",
    ),
    M(
        "M13",
        "client may request any status",
        "app/schemas.py",
        "if value not in CLIENT_REQUESTABLE_TARGETS:",
        "if False:",
    ),
    M(
        "M14",
        "illegal PICKED_UP -> QUEUED allowed",
        "app/state_machine.py",
        "OrderStatus.PICKED_UP: frozenset({OrderStatus.DELIVERED, OrderStatus.CANCELLED})",
        "OrderStatus.PICKED_UP: frozenset({OrderStatus.DELIVERED, OrderStatus.CANCELLED, OrderStatus.QUEUED})",
    ),
    # -- idempotency -------------------------------------------------------------------
    # Without the pre-check the unique constraint + IntegrityError path returns
    # the same order: a performance shortcut backed by a second layer.
    M(
        "M15",
        "idempotency pre-check removed",
        "app/dispatch.py",
        "            if existing is not None:\n                return self._replay(existing, data), False\n",
        "            pass\n",
        layered=True,
    ),
    M(
        "M16",
        "idempotency race re-raises instead of returning the winner",
        "app/dispatch.py",
        "            if idempotency_key is None:\n                raise\n",
        "            raise\n",
    ),
    # -- policy ---------------------------------------------------------------------------
    M(
        "M17",
        "radius ignored by the cost/matching planner",
        "app/dispatch_policy.py",
        "            if d > radius_km:\n                continue\n            travel",
        "            travel",
    ),
    M(
        "M18",
        "age bonus has the wrong sign",
        "app/dispatch_policy.py",
        "pairs.append((travel - bonus, o.id, c.id, d))",
        "pairs.append((travel + bonus, o.id, c.id, d))",
    ),
    M(
        "M35",
        "ring search stops before its answer is proven",
        "app/dispatch.py",
        "math.sqrt(rows[-1].rank) * _KM_PER_DEG_LAT <= half:",
        "math.sqrt(rows[-1].rank) * _KM_PER_DEG_LAT <= half * 3:",
    ),
    M(
        "M36",
        "new orders don't trigger dispatch",
        "app/dispatch.py",
        'self._dispatch_pass(session, actor="dispatcher", order_ids={order.id})',
        "pass",
    ),
    M(
        "M37",
        "post-delivery pass searches around the courier's old position",
        "app/dispatch.py",
        "self._kick_dispatch(session, near=(courier.lat, courier.lon))",
        "self._kick_dispatch(session, near=(courier.lat - 0.18, courier.lon))",
    ),
    M(
        "M38",
        "idempotency replay ignores a different body",
        "app/dispatch.py",
        "        if stored != requested:\n            raise IdempotencyKeyReuseError(existing.id)\n",
        "",
    ),
    # -- self-repair ----------------------------------------------------------------------
    M(
        "M19",
        "sweep doesn't detect stranded couriers",
        "app/dispatch.py",
        "Courier.status == CourierStatus.BUSY, ~holds_matching_order",
        "Courier.status == CourierStatus.BUSY, holds_matching_order",
    ),
    M(
        "M20",
        "sweep re-queues picked-up orders",
        "app/dispatch.py",
        "            if order.status == OrderStatus.PICKED_UP:",
        "            if False:",
    ),
    # -- events ------------------------------------------------------------------------------
    M(
        "M21",
        "rollback doesn't discard recorded events",
        "app/events.py",
        "        if transaction.parent is None and not transaction.nested:\n            session.info.pop(_PENDING_KEY, None)\n",
        "        if transaction.parent is None and not transaction.nested:\n            pass\n",
    ),
    M(
        "M21b",
        "savepoint rollback discards the outer transaction's events",
        "app/events.py",
        "                if t is None:  # not recorded inside the rolled-back savepoint\n",
        "                if False:\n",
    ),
    M(
        "M21c",
        "savepoint rollback keeps events recorded inside it",
        "app/events.py",
        "                if t is None:  # not recorded inside the rolled-back savepoint\n",
        "                if True:\n",
    ),
    M(
        "M21d",
        "event ids drawn at commit without the event-order lock (PostgreSQL)",
        "app/events.py",
        '    if session.get_bind().dialect.name == "postgresql":\n        session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": EVENT_ORDER_LOCK_KEY})\n',
        "",
    ),
    # -- authorization ---------------------------------------------------------------------
    M(
        "A1",
        "merchant/courier keys see every order",
        "app/authz.py",
        '    if p.is_staff:\n        return True\n    if p.role == "merchant":\n        return order.merchant_id',
        '    if True:\n        return True\n    if p.role == "merchant":\n        return order.merchant_id',
    ),
    M(
        "A2",
        "order lists not scoped to the caller",
        "app/authz.py",
        "    if p.is_staff:\n        return []",
        "    if True:\n        return []",
    ),
    M(
        "A3",
        "courier key reads/updates any courier",
        "app/authz.py",
        '    return p.is_staff or (p.role == "courier" and p.subject_id == courier_id)',
        "    return True",
    ),
    M(
        "A4",
        "WebSocket events not filtered per caller",
        "app/authz.py",
        "        p = self.p\n        if p.is_staff:",
        "        p = self.p\n        if True:",
    ),
    M(
        "A5",
        "revoked keys still accepted",
        "app/auth.py",
        "            if record.revoked_at is not None and record.revoked_at <= now:\n                return None\n",
        "",
    ),
    M(
        "A6",
        "idempotency keys shared across merchants",
        "app/auth.py",
        '        return f"{self.role}:{self.subject_id}" if self.role in SCOPED_ROLES else None',
        "        return None",
    ),
    M(
        "A7",
        "courier may advance an order taken away meanwhile",
        "app/dispatch.py",
        "                if expected_courier_id is not None and current.courier_id != expected_courier_id:",
        "                if False:",
    ),
    M(
        "R1",
        "request keeps its pooled connection while the response is serialized",
        "app/main.py",
        "            if isinstance(session, Session):\n                session.close()\n",
        "            pass\n",
    ),
    M(
        "L1",
        "every GPS ping runs a dispatch pass under the global lock",
        "app/dispatch.py",
        "            became_available or moved_km >= min_move\n",
        "            True\n",
    ),
    M(
        "Q1",
        "scoped keys are never rate limited",
        "app/ratelimit.py",
        '    if principal.is_staff or principal.role not in ("merchant", "courier"):\n        return\n',
        "    return\n",
    ),
    M(
        "Q2",
        "rate limits shared by all keys",
        "app/ratelimit.py",
        "    wait = _buckets.take((principal.id, action), rate, max(burst, 1.0))\n",
        '    wait = _buckets.take(("all", action), rate, max(burst, 1.0))\n',
    ),
    M(
        "Q3",
        "WebSocket slot never released",
        "app/main.py",
        "        event_bus.unsubscribe(sub)\n        ratelimit.ws_connections.release(principal)\n",
        "        event_bus.unsubscribe(sub)\n",
    ),
    M(
        "Q4",
        "WebSocket connections not capped",
        "app/main.py",
        "    if not ratelimit.ws_connections.acquire(principal):\n",
        "    if not (ratelimit.ws_connections.acquire(principal) or True):\n",
    ),
    M(
        "Q5",
        "replay not bounded",
        "app/main.py",
        "                            if sent >= settings.ws_max_replay_events:\n",
        "                            if False:\n",
    ),
    M(
        "Q6",
        "no final replay pass after unpausing",
        "app/main.py",
        "            for final_pass in (False, True):\n",
        "            for final_pass in (True,):\n",
    ),
    M(
        "Q7",
        "subscription never unpaused after replay",
        "app/main.py",
        "                if final_pass:\n                    sub.paused = False\n",
        "                if final_pass:\n                    pass\n",
    ),
    M(
        "Q8",
        "live events at or below the replay cursor re-sent",
        "app/main.py",
        '            if ev.get("id", 0) <= cursor or not allowed.allows(ev):\n',
        "            if not allowed.allows(ev):\n",
    ),
    M(
        "Q9",
        "live events buffered (not dropped) during replay",
        "app/main.py",
        "            sub.paused = True\n",
        "            sub.paused = False\n",
    ),
    # -- order timing (R2) and the planned policy (R1) ---------------------------
    M(
        "P1",
        "starvation guard counts from creation, not readiness",
        "app/planner.py",
        "    urgent = {o.id for o in waiting if now - max(o.created_at, o.ready_at) >= cfg.max_hold_min}\n",
        "    urgent = {o.id for o in waiting if now - o.created_at >= cfg.max_hold_min}\n",
    ),
    M(
        "P2",
        "starvation guard gives no precedence",
        "app/planner.py",
        '            if cfg.starvation_guard == "precedence"\n            else None\n',
        "            if False\n            else None\n",
    ),
    M(
        "P3",
        "commit slack ignored (idle couriers always committed)",
        "app/planner.py",
        "                c.idle and first and due,\n",
        "                c.idle and first,\n",
    ),
    M(
        "P4",
        "tentative plans committed on busy couriers",
        "app/planner.py",
        "                c.idle and first and due,\n",
        "                first and due,\n",
    ),
    M(
        "P5",
        "lookahead not applied to busy couriers",
        "app/planner.py",
        "        if not c.idle and c.free_at - now > cfg.lookahead_min:\n",
        "        if False:\n",
    ),
    M(
        "P6",
        "no switch penalty (tentative plans churn)",
        "app/planner.py",
        "            if current.get(o.id) not in (None, cid):\n",
        "            if False:\n",
    ),
    M(
        "P7",
        "priority gives no selection credit",
        "app/planner.py",
        "        credit = cfg.priority_credit_min * max(o.weight - 1.0, 0.0) + first.get(o.id, 0.0)\n",
        "        credit = first.get(o.id, 0.0)\n",
    ),
    M(
        "P8",
        "other orders' tentative plans ignored (double-planned couriers)",
        "app/dispatch.py",
        "                fixed.setdefault(o.planned_courier_id, []).append(self._order_spec(o))\n",
        "                pass\n",
    ),
    M(
        "P9",
        "service ignores readiness when planning",
        "app/dispatch.py",
        "            ready_at=max(ready, created),\n",
        "            ready_at=created,\n",
    ),
    M(
        "P10",
        "invariant exempts waiting orders without a plan",
        "app/invariants.py",
        '            if settings.dispatch_policy == "planned" and o.planned_courier_id is not None:\n',
        '            if settings.dispatch_policy == "planned":\n',
    ),
    M(
        "P11",
        "starvation credit not graded by waiting time (absolute at once)",
        "app/planner.py",
        "                    if cfg.starvation_credit_per_min is None\n",
        "                    if True\n",
    ),
    M(
        "P13",
        "service treats picked-up orders as still to be picked up",
        "app/dispatch.py",
        "                held.status == OrderStatus.PICKED_UP,\n",
        "                False,\n",
    ),
    M(
        "L2",
        "going offline locks the courier before its order (deadlocks with cancel)",
        "app/dispatch.py",
        "                        self._load_order(session, held, lock=True)\n",
        "                        pass\n",
    ),
    M(
        "T1",
        "default promise counts from creation, not readiness",
        "app/dispatch.py",
        "            start = max(now, ready_at) if ready_at is not None else now\n",
        "            start = now\n",
    ),
    M(
        "T2",
        "delivery time not recorded",
        "app/dispatch.py",
        '                    stamps["delivered_at"] = now\n',
        "                    pass\n",
    ),
    M(
        "T3",
        "cancelling keeps the tentative plan",
        "app/dispatch.py",
        '                    stamps["planned_courier_id"] = None\n',
        "                    pass\n",
    ),
    M(
        "M22",
        "slow subscribers never flagged",
        "app/events.py",
        "            self.overflowed = True\n",
        "            pass\n",
    ),
    M(
        "M23",
        "listener doesn't de-duplicate",
        "app/events.py",
        "            if event_id in self._recent:\n                return\n",
        "",
    ),
    M(
        "M24",
        "shutdown doesn't wake WebSocket handlers",
        "app/main.py",
        "        event_bus.close_all()\n",
        "        pass\n",
    ),
    M(
        "M25",
        "WebSocket ignores ?since=",
        "app/main.py",
        "        if since is not None:",
        "        if False:",
    ),
    M(
        "M26",
        "WebSocket re-sends the last replayed event live (off by one)",
        "app/main.py",
        '            if ev.get("id", 0) <= cursor or not allowed.allows(ev):\n',
        '            if ev.get("id", 0) < cursor or not allowed.allows(ev):\n',
    ),
    # -- security / API ---------------------------------------------------------------------
    M(
        "M27",
        "unknown or missing keys fall back to anonymous admin",
        "app/auth.py",
        "    principal = resolve(x_api_key)\n    if principal is None:\n",
        "    principal = resolve(x_api_key) or ANONYMOUS\n    if principal is None:\n",
    ),
    M(
        "M28",
        "any non-empty API key accepted",
        "app/auth.py",
        "            if hmac.compare_digest(candidate.encode(), key.encode()):\n",
        "            if True:\n",
    ),
    M(
        "M29",
        "WebSocket Origin not checked",
        "app/auth.py",
        "if origin is not None and allowed and origin not in allowed:",
        "if False:",
    ),
    M(
        "M30",
        "production starts without API keys",
        "app/config.py",
        '                problems.append("DISPATCH_API_KEYS or DISPATCH_REQUIRE_AUTH must be set")\n',
        "                pass\n",
    ),
    M(
        "M31",
        "validation errors echo NaN (500)",
        "app/main.py",
        "_json_safe(exc.errors())",
        "exc.errors()",
    ),
    M(
        "M32",
        "client-supplied X-Request-ID not length-capped",
        "app/main.py",
        "supplied if supplied and len(supplied) <= MAX_REQUEST_ID_LENGTH",
        "supplied if supplied",
    ),
    M(
        "M33",
        "partial location update accepted",
        "app/schemas.py",
        '            raise ValueError("lat and lon must be provided together")',
        "            pass",
    ),
    M(
        "M34",
        "naive datetimes stored",
        "app/models.py",
        '            raise ValueError("naive datetime; use timezone-aware UTC values")',
        "            pass",
    ),
]


def run_suite(root: Path, env: dict[str, str], timeout: float) -> tuple[str, str]:
    cmd = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "--timeout=60"]
    try:
        r = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "KILLED", "suite timed out (hang)"
    failed = re.findall(r"^(?:FAILED|ERROR) (\S+)", r.stdout, re.M)
    last = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-200:]
    if r.returncode == 0:
        return "SURVIVED", last
    if r.returncode in (1, 2) and failed:
        return "KILLED", f"{last} | {failed[0].split('::')[-1]}"
    return "KILLED", f"rc={r.returncode} {last[:150]}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Mutation testing for the dispatch service")
    ap.add_argument("ids", nargs="*", help="mutant ids (default: all)")
    ap.add_argument("--postgres", action="store_true", help="pass TEST_DATABASE_URL through")
    ap.add_argument("--timeout", type=float, default=600)
    args = ap.parse_args(argv)

    env = {k: v for k, v in os.environ.items() if not k.startswith("DISPATCH_")}
    if not args.postgres:
        env.pop("TEST_DATABASE_URL", None)
    elif "TEST_DATABASE_URL" not in env:
        ap.error("--postgres needs TEST_DATABASE_URL")

    selected = [m for m in CATALOGUE if not args.ids or m.id in args.ids]
    bad = 0
    killed = 0
    with tempfile.TemporaryDirectory(prefix="dds-mutation-") as tmp:
        root = Path(tmp)
        for name in COPY:
            src = REPO / name
            (shutil.copytree if src.is_dir() else shutil.copy2)(src, root / name)
        env["PYTHONPATH"] = str(root)
        status, info = run_suite(root, env, args.timeout)
        if status != "SURVIVED":
            print(f"unmutated suite fails, aborting: {info}")
            return 1
        print(f"baseline suite passes ({info})")
        for m in selected:
            target = root / m.path
            original = target.read_text()
            count = original.count(m.old)
            if count != 1:
                print(f"{m.id} STALE   pattern found {count}x in {m.path}: {m.description}")
                bad += 1
                continue
            target.write_text(original.replace(m.old, m.new))
            start = time.monotonic()
            try:
                status, info = run_suite(root, env, args.timeout)
            finally:
                target.write_text(original)
            killed += status == "KILLED"
            tag = status
            if status == "SURVIVED":
                tag = "SURVIVED (layered, expected)" if m.layered else "SURVIVED  <-- test gap"
                bad += not m.layered
            print(
                f"{m.id} {tag:<28} {m.description}  [{time.monotonic() - start:.0f}s; {info}]",
                flush=True,
            )
    total = len(selected)
    print(f"\nmutation score: {killed}/{total} killed ({100 * killed / max(1, total):.0f}%)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
