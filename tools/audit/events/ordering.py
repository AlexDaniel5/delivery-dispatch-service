"""Deterministic reproductions of the event-ordering gap (roadmap I.4 item 1).

Event ids come from the ``order_events`` id sequence when the row is INSERTed,
not when the transaction commits. Commands that don't take the dispatch lock
(``advance_order``: pickup/deliver/cancel; ``update_courier``: offline re-queue)
can therefore commit in the opposite order to their ids. Each experiment freezes
one *real* application command just before COMMIT (see
:class:`~tools.audit.events._common.PausedCommand`), lets a second command
commit a higher id, and shows the consequence:

* ``resume_gap`` -- a WebSocket client that resumes with ``?since=<highest id
  seen>`` never receives the lower id, which committed later. Also shows the
  live stream delivering ids out of order.
* ``listener_backfill_gap`` -- the per-process LISTEN connection has the same
  bug: after a reconnect it back-fills ``id > last id published`` and skips
  the event that committed while it was down, so even a client that never
  disconnects misses it.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import websockets
from sqlalchemy import text

from tools.audit._db import child_env, wipe
from tools.audit.events._common import (
    Check,
    PausedCommand,
    http,
    last_allocated_event_id,
    max_event_id,
    near,
    order_body,
    serve,
    ws_collect,
)


def _setup(c: Any, couriers: int, orders: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cs = [c.post("/couriers", json={"name": f"c{i}", **near(i)}).json() for i in range(couriers)]
    os_ = [c.post("/orders", json=order_body(i)).json() for i in range(orders)]
    if any(o["status"] != "assigned" for o in os_):
        raise RuntimeError(f"setup: expected assigned orders, got {[o['status'] for o in os_]}")
    return cs, os_


async def _drain(ws: Any, idle: float) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []
    try:
        while True:
            got.append(json.loads(await asyncio.wait_for(ws.recv(), idle)))
    except (TimeoutError, websockets.ConnectionClosed):
        return got


def _gap_case(url: str, label: str, paused_fn: Any, second: Any) -> list[Check]:
    """Shared body: ``paused_fn`` draws id n and freezes; ``second`` commits n+1.."""
    base = max_event_id()
    out: dict[str, Any] = {}

    async def scenario() -> None:
        ws_url = url.replace("http", "ws")
        async with (
            websockets.connect(ws_url + "/ws/orders") as live,
            websockets.connect(ws_url + f"/ws/orders?since={base}") as resumer,
        ):
            held = PausedCommand(paused_fn)
            await asyncio.to_thread(held.start)
            out["held_id"] = last_allocated_event_id()
            # With a commit-ordering fix the second command may have to wait
            # for the held one; don't deadlock the experiment on it.
            second_task = asyncio.ensure_future(asyncio.to_thread(second))
            done, _ = await asyncio.wait({second_task}, timeout=3)
            out["second_blocked"] = not done
            # The resuming client processes what it got and disconnects (app
            # restart, network change...), remembering the highest id it saw.
            seen = await _drain(resumer, 1.0)
            out["seen_before_disconnect"] = [e["id"] for e in seen]
            out["cursor"] = max((e["id"] for e in seen), default=base)
            await resumer.close()
            await asyncio.to_thread(held.release)
            await second_task
            out["live"] = [e["id"] for e in await _drain(live, 1.5)]
        out["resumed"] = [
            e["id"] for e in await ws_collect(ws_url + f"/ws/orders?since={out['cursor']}")
        ]

    asyncio.run(scenario())
    committed = list(_ids_after(base))
    held = out["held_id"]
    resumed_view = set(out["seen_before_disconnect"]) | set(out["resumed"])
    missed = sorted(set(committed) - resumed_view)
    live = out["live"]
    inversions = sum(1 for a, b in zip(live, live[1:], strict=False) if b < a)
    return [
        (
            f"[{label}] held id {held} is committed and durable",
            held in committed,
            f"committed ids after {base}: {committed}",
        ),
        (
            f"[{label}] client resuming with ?since=<highest id seen> gets every event",
            not missed,
            f"second command blocked: {out['second_blocked']}; "
            f"saw {out['seen_before_disconnect']}, resumed since={out['cursor']}, "
            f"then got {out['resumed']}; permanently missed {missed}",
        ),
        (
            f"[{label}] live stream delivers ids in increasing order",
            inversions == 0,
            f"live order {live}",
        ),
    ]


def _ids_after(since: int) -> list[int]:
    from app.database import get_engine

    with get_engine().connect() as conn:
        return list(
            conn.execute(
                text("SELECT id FROM order_events WHERE id > :s ORDER BY id"), {"s": since}
            ).scalars()
        )


def resume_gap() -> list[Check]:
    from app.dispatch import DispatchService
    from app.state_machine import CourierStatus, OrderStatus

    url = _db_url()
    checks: list[Check] = []
    wipe()
    with serve(child_env(url)) as server, http(server.url) as c:
        # Case 1: two pickups (advance_order takes no dispatch lock).
        _, (a, b) = _setup(c, 2, 2)
        checks += _gap_case(
            server.url,
            "pickup vs pickup",
            lambda s: DispatchService().advance_order(s, a["id"], OrderStatus.PICKED_UP),
            lambda: c.post(f"/orders/{b['id']}/status", json={"status": "picked_up"}),
        )
        # Case 2: courier goes offline (order re-queued, no dispatch lock) while
        # a new order is created and assigned under the dispatch lock. (No wipe:
        # restarting the id sequence under a running server would collide
        # with the listener's de-duplication memory.)
        couriers, (a, _b) = _setup(c, 3, 2)
        holder = a["courier_id"]
        checks += _gap_case(
            server.url,
            "offline re-queue vs POST /orders",
            lambda s: DispatchService().update_courier(s, holder, status=CourierStatus.OFFLINE),
            lambda: c.post("/orders", json=order_body(5)),
        )
        del couriers
    return checks


def listener_backfill_gap() -> list[Check]:
    from app.database import get_engine
    from app.dispatch import DispatchService
    from app.state_machine import OrderStatus

    url = _db_url()
    wipe()

    def listen_pids() -> set[int]:
        with get_engine().connect() as conn:
            return set(
                conn.execute(
                    text(
                        "SELECT pid FROM pg_stat_activity WHERE datname = current_database() "
                        # The listener's last statement: LISTEN, or the max(id)
                        # probe it runs right after its first LISTEN.
                        "AND (query ILIKE 'LISTEN%' "
                        "OR query ILIKE 'SELECT max(id) FROM order_events%')"
                    )
                ).scalars()
            )

    out: dict[str, Any] = {}
    with serve(child_env(url)) as server, http(server.url) as c:
        _, (a, b) = _setup(c, 2, 2)
        base = max_event_id()

        async def scenario() -> None:
            async with websockets.connect(server.ws_url + "/ws/orders") as live:
                held = PausedCommand(
                    lambda s: DispatchService().advance_order(s, a["id"], OrderStatus.PICKED_UP)
                )
                await asyncio.to_thread(held.start)
                out["held_id"] = last_allocated_event_id()
                second = asyncio.ensure_future(
                    asyncio.to_thread(
                        c.post, f"/orders/{b['id']}/status", json={"status": "picked_up"}
                    )
                )
                done, _ = await asyncio.wait({second}, timeout=3)
                out["second_blocked"] = not done
                out["first"] = None
                if done:  # the listener's last published id is now n+1
                    out["first"] = json.loads(await asyncio.wait_for(live.recv(), 5))["id"]
                old = listen_pids()
                with get_engine().begin() as conn:
                    conn.execute(
                        text("SELECT pg_terminate_backend(p) FROM unnest(CAST(:p AS int[])) AS p"),
                        {"p": list(old)},
                    )
                deadline = time.monotonic() + 5
                while listen_pids() & old and time.monotonic() < deadline:
                    await asyncio.sleep(0.01)
                out["listener_down_at_commit"] = bool(old) and not listen_pids()
                await asyncio.to_thread(held.release)  # commits n while nobody LISTENs
                await second
                deadline = time.monotonic() + 15
                while not listen_pids() and time.monotonic() < deadline:
                    await asyncio.sleep(0.05)
                await asyncio.sleep(1.0)  # back-fill has run
                await asyncio.to_thread(
                    c.post, f"/orders/{b['id']}/status", json={"status": "delivered"}
                )
                rest = [e["id"] for e in await _drain(live, 2.0)]
                out["live"] = ([out["first"]] if out["first"] else []) + rest

        asyncio.run(scenario())
    committed = _ids_after(base)
    missed = sorted(set(committed) - set(out["live"]))
    return [
        (
            "listener was disconnected when the held transaction committed (setup)",
            out["listener_down_at_commit"],
            "",
        ),
        (
            "a client connected throughout receives every event across a listener reconnect",
            not missed,
            f"committed {committed}, live client got {out['live']}; missed {missed} "
            f"(second command blocked: {out['second_blocked']})",
        ),
    ]


def _db_url() -> str:
    from tools.audit._db import audit_database_url

    return audit_database_url()


def savepoint_drops_event() -> list[Check]:
    """A lost assignment claim silently drops the order's earlier events from live delivery.

    ``_apply_assignment`` claims order+courier inside a SAVEPOINT. When the
    claim loses (the planned courier went offline since the snapshot), the
    savepoint is rolled back. SQLAlchemy fires ``after_rollback`` for
    savepoint rollbacks too (``SessionTransaction.rollback``: ``if
    transaction._parent is None or transaction.nested``), and the app's
    ``_discard_after_rollback`` hook then pops *every* pending event of the
    outer transaction -- here the order's ``->pending`` creation event. The row
    still commits (replay has it); the NOTIFY / local publish never happens.

    Deterministic: the harness wraps ``_free_couriers`` so that, right after
    planning reads the fleet, the nearest courier goes offline in another
    session.
    """
    from app.database import SessionLocal
    from app.dispatch import DispatchService
    from app.schemas import OrderCreate
    from app.state_machine import CourierStatus

    url = _db_url()
    wipe()
    out: dict[str, Any] = {}
    with serve(child_env(url)) as server, http(server.url) as c:
        nearest = c.post("/couriers", json={"name": "nearest", "lat": 0.0, "lon": 0.0}).json()
        c.post("/couriers", json={"name": "far", "lat": 0.03, "lon": 0.03})
        base = max_event_id()
        svc = DispatchService()
        original = svc._free_couriers
        raced = {"done": False}

        def racing(session: Any, orders: Any) -> Any:
            candidates = original(session, orders)
            if not raced["done"]:
                raced["done"] = True
                with SessionLocal() as other:
                    DispatchService().update_courier(
                        other, nearest["id"], status=CourierStatus.OFFLINE
                    )
            return candidates

        svc._free_couriers = racing  # type: ignore[method-assign]

        async def scenario() -> None:
            async with websockets.connect(server.ws_url + "/ws/orders") as live:
                with SessionLocal() as s:
                    order, _ = await asyncio.to_thread(
                        svc.create_order, s, OrderCreate(**order_body(0))
                    )
                    out["order"] = (order.status.value, order.courier_id != nearest["id"])
                out["live"] = [(e["id"], e["status"]) for e in await _drain(live, 1.5)]

        asyncio.run(scenario())
        out["replay"] = [
            (e["id"], e["status"])
            for e in asyncio.run(ws_collect(f"{server.ws_url}/ws/orders?since={base}"))
        ]
    committed = _ids_after(base)
    live_ids = {i for i, _ in out["live"]}
    return [
        (
            "setup: the claim on the nearest courier lost and the order went to another courier",
            out["order"] == ("assigned", True),
            f"order {out['order']}",
        ),
        (
            "every committed event is published live",
            set(committed) <= live_ids,
            f"committed {committed}; live clients got {out['live']}; replay has {out['replay']}",
        ),
    ]
