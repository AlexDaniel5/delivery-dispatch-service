"""What a key issued to *one courier's app* can do (authorization surface).

The server starts with a bootstrap admin key (``ops-console-key``), which
issues a courier-scoped database key for courier "self" (``POST
/admin/api-keys``). Every check is phrased as the property a courier-scoped
credential should have.

History: before roles existed (``app.authz``) the courier's key was simply a
second entry in ``DISPATCH_API_KEYS`` and every check FAILED, because any valid
key was a full-access principal (FINDINGS.md section 3.1). The checks now act
as the regression test, against a live server.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import httpx
import websockets

from tools.audit._db import audit_database_url, child_env, wipe
from tools.audit.events._common import Check, http, near, order_body, serve

OPS_KEY = "ops-console-key"


def _ok(r: httpx.Response) -> bool:
    return 200 <= r.status_code < 300


def authz_surface() -> list[Check]:
    wipe()
    # The deployment hardening the checks assume: a metrics token is set.
    env = child_env(
        audit_database_url(), DISPATCH_API_KEYS=OPS_KEY, DISPATCH_METRICS_TOKEN="scrape-token"
    )
    checks: list[Check] = []
    with (
        serve(env) as server,
        http(server.url, OPS_KEY) as ops,
        contextlib.ExitStack() as stack,
    ):
        # Fleet: "other" gets the merchant's order; then "self" and "spare" join.
        other = ops.post("/couriers", json={"name": "other", **near(1)}).json()
        merchant_order = ops.post(
            "/orders", json=order_body(1), headers={"Idempotency-Key": "merchant-order-1001"}
        ).json()
        me_c = ops.post("/couriers", json={"name": "self", **near(0)}).json()
        issued = ops.post(
            "/admin/api-keys",
            json={"name": "self's phone", "role": "courier", "subject_id": me_c["id"]},
        )
        courier_key = issued.json()["token"]
        me = stack.enter_context(http(server.url, courier_key))
        ops.post("/couriers", json={"name": "spare", **near(3)})

        def add(desc: str, allowed: bool, detail: str) -> None:
            checks.append((f"courier-scoped key cannot {desc}", not allowed, detail))

        r = me.get("/couriers")
        others = [c for c in r.json().get("items", []) if c["id"] != me_c["id"]] if _ok(r) else []
        add(
            "list other couriers' live locations",
            bool(others),
            f"GET /couriers -> {r.status_code}, {len(others)} other couriers with lat/lon, "
            f"e.g. {others[0]['name']} at ({others[0]['lat']}, {others[0]['lon']})"
            if others
            else "",
        )
        r = me.get(f"/couriers/{other['id']}")
        add("read another courier by id", _ok(r), f"GET /couriers/{{other}} -> {r.status_code}")
        r = me.get("/orders")
        foreign = (
            [o for o in r.json().get("items", []) if o["courier_id"] != me_c["id"]]
            if _ok(r)
            else []
        )
        add(
            "read customer drop-off points of orders it does not carry",
            bool(foreign),
            f"GET /orders -> {r.status_code}, {len(foreign)} foreign orders with pickup/dropoff",
        )
        r = me.get(f"/orders/{merchant_order['id']}/events")
        add("read another order's history", _ok(r), f"-> {r.status_code}, {len(r.json())} events")

        # Idempotency keys are global, not per principal: a key from another
        # client can be replayed (returns their order) or probed (422 = exists).
        r = me.post(
            "/orders", json=order_body(1), headers={"Idempotency-Key": "merchant-order-1001"}
        )
        add(
            "obtain another client's order by replaying its Idempotency-Key",
            r.status_code == 200 and r.json().get("id") == merchant_order["id"],
            f"-> {r.status_code}, same order id: {r.json().get('id') == merchant_order['id']}",
        )
        r2 = me.post(
            "/orders", json=order_body(2), headers={"Idempotency-Key": "merchant-order-1001"}
        )
        add(
            "probe whether an Idempotency-Key exists",
            r2.status_code == 422,
            f"different body -> {r2.status_code} (an unknown key would give 201)",
        )

        # Firehose: every order's events reached any subscriber. A courier key
        # must get its own order's events and nothing else (both checked, so
        # receiving nothing at all doesn't pass).
        async def firehose() -> list[dict[str, Any]]:
            url = server.ws_url + f"/ws/orders?api_key={courier_key}"
            async with websockets.connect(url) as ws:
                await asyncio.to_thread(ops.post, "/orders", json=order_body(0))  # self's
                await asyncio.to_thread(ops.post, "/orders", json=order_body(4))
                got = []
                try:
                    while True:
                        got.append(json.loads(await asyncio.wait_for(ws.recv(), 1.5)))
                except TimeoutError:
                    return got

        got = asyncio.run(firehose())
        own_ev = [e for e in got if e.get("courier_id") == me_c["id"]]
        foreign_ev = [e for e in got if e.get("courier_id") != me_c["id"]]
        add(
            "receive events of orders that are not its own over /ws/orders",
            bool(foreign_ev) or not own_ev,
            f"{len(foreign_ev)}/{len(got)} events were for other couriers' or unassigned "
            f"orders; {len(own_ev)} for its own",
        )
        # Free "self" again for the checks below.
        for e in own_ev:
            ops.post(f"/orders/{e['order_id']}/status", json={"status": "cancelled"})

        # Writes against other principals' resources.
        r = me.patch(f"/couriers/{other['id']}", json={"status": "offline"})
        stolen = ops.get(f"/orders/{merchant_order['id']}").json()
        add(
            "take another courier offline (their assigned order is re-dispatched)",
            _ok(r),
            f"PATCH /couriers/{{other}} offline -> {r.status_code}; merchant order now "
            f"{stolen['status']}, now carried by self: {stolen['courier_id'] == me_c['id']}",
        )
        r = me.patch(f"/couriers/{me_c['id']}", json={"lat": 45.0, "lon": 7.0})
        add(
            "report an arbitrary (spoofed) location for itself without plausibility checks",
            _ok(r),
            f"teleport to (45, 7) -> {r.status_code}",
        )
        victim = ops.post("/orders", json=order_body(6)).json()
        r = me.post(f"/orders/{victim['id']}/status", json={"status": "cancelled"})
        add("cancel an order it does not carry", _ok(r), f"-> {r.status_code}")
        r = me.post("/couriers", json={"name": "sybil", **near(0)})
        add("register new couriers", _ok(r), f"POST /couriers -> {r.status_code}")
        r = me.post("/orders", json=order_body(9))
        add("create orders (customer/merchant action)", _ok(r), f"POST /orders -> {r.status_code}")

        hist = ops.get(f"/orders/{victim['id']}/events").json()
        created = next(e for e in hist if e["to_status"] == "pending")
        checks.append(
            (
                "the event log records which principal made an API change",
                bool(created.get("actor_principal")),
                f"creation event actor {created['actor']!r}, "
                f"principal {created.get('actor_principal')!r}",
            )
        )
        r = httpx.get(server.url + "/metrics")
        checks.append(
            (
                "/metrics requires authentication (or is not on the public listener)",
                not _ok(r),
                f"unauthenticated GET /metrics -> {r.status_code}, {len(r.text)} bytes",
            )
        )
    return checks
