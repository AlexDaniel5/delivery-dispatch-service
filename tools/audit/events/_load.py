"""Concurrent order-lifecycle traffic against a running server (for ``workload``)."""

from __future__ import annotations

import random
import threading
import time
from collections import Counter
from typing import Any

import httpx

from tools.audit.events._common import near, order_body


class Load:
    """Order intake, pickups, deliveries, cancellations and courier shifts.

    * ``actors`` threads: create an order; if it is assigned, pick it up and
      deliver it (10 % are cancelled instead).
    * one janitor: advances orders assigned later by queue drains.
    * one shifter: sends random available couriers offline and back, which
      re-queues orders not yet picked up (a write without the dispatch lock).
    """

    def __init__(self, base_url: str, *, actors: int = 16, couriers: int = 40) -> None:
        self.base_url = base_url
        self.actors = actors
        self.couriers = couriers
        self.stop = threading.Event()
        self.codes: Counter[str] = Counter()
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self.courier_ids: list[str] = []

    def _count(self, kind: str, r: httpx.Response | Exception) -> Any:
        code = r.status_code if isinstance(r, httpx.Response) else type(r).__name__
        with self._lock:
            self.codes[f"{kind} {code}"] += 1
        return r

    def _call(self, c: httpx.Client, kind: str, method: str, path: str, **kw: Any) -> Any:
        try:
            r = c.request(method, path, **kw)
        except httpx.HTTPError as exc:
            self._count(kind, exc)
            return None
        self._count(kind, r)
        return r

    def seed(self) -> None:
        with httpx.Client(base_url=self.base_url, timeout=30) as c:
            for i in range(self.couriers):
                r = c.post("/couriers", json={"name": f"w{i}", **near(i, 0.003)})
                self.courier_ids.append(r.json()["id"])

    def _advance(self, c: httpx.Client, rnd: random.Random, order_id: str) -> None:
        if rnd.random() < 0.1:
            self._call(
                c, "cancel", "POST", f"/orders/{order_id}/status", json={"status": "cancelled"}
            )
            return
        r = self._call(
            c, "pickup", "POST", f"/orders/{order_id}/status", json={"status": "picked_up"}
        )
        if r is not None and r.status_code == 200:
            time.sleep(rnd.uniform(0, 0.01))
            self._call(
                c, "deliver", "POST", f"/orders/{order_id}/status", json={"status": "delivered"}
            )

    def _actor(self, i: int) -> None:
        rnd = random.Random(i)
        with httpx.Client(base_url=self.base_url, timeout=30) as c:
            while not self.stop.is_set():
                r = self._call(c, "create", "POST", "/orders", json=order_body(rnd.randrange(77)))
                if r is not None and r.status_code == 201 and r.json()["status"] == "assigned":
                    self._advance(c, rnd, r.json()["id"])

    def _janitor(self) -> None:
        rnd = random.Random(-1)
        with httpx.Client(base_url=self.base_url, timeout=30) as c:
            while not self.stop.is_set():
                r = self._call(c, "list", "GET", "/orders", params={"status": "assigned"})
                for o in r.json()["items"] if r is not None and r.status_code == 200 else []:
                    self._advance(c, rnd, o["id"])
                time.sleep(0.05)

    def _shifter(self) -> None:
        rnd = random.Random(-2)
        with httpx.Client(base_url=self.base_url, timeout=30) as c:
            while not self.stop.is_set():
                cid = rnd.choice(self.courier_ids)
                r = self._call(
                    c, "offline", "PATCH", f"/couriers/{cid}", json={"status": "offline"}
                )
                time.sleep(rnd.uniform(0.005, 0.05))
                if r is not None and r.status_code == 200:
                    self._call(
                        c, "online", "PATCH", f"/couriers/{cid}", json={"status": "available"}
                    )

    def start(self) -> None:
        targets = [lambda i=i: self._actor(i) for i in range(self.actors)]
        targets += [self._janitor, self._shifter, self._shifter]
        for fn in targets:
            t = threading.Thread(target=fn, daemon=True)
            t.start()
            self._threads.append(t)

    def finish(self) -> None:
        self.stop.set()
        for t in self._threads:
            t.join(60)
