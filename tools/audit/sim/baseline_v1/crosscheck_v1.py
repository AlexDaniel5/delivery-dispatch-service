"""FROZEN BASELINE (v1) fidelity check -- historical record, do not modify.

Drove the real DispatchService *as of commit a554fef* (SQLite, temp file) with the
same event trace as ``sim_v1``'s 'current' policy and compared every assignment
decision (result at the time: 1,181/1,181 identical). The dispatch code has since
changed, so this script is only expected to pass against that commit:
    git worktree add /tmp/dds-a554fef a554fef && cd /tmp/dds-a554fef && \
      PYTHONPATH=<this repo> python -m tools.audit.sim.baseline_v1.crosscheck_v1
The live equivalent is ``tools/audit/sim/crosscheck.py``.
"""

from __future__ import annotations

import heapq
import os
import tempfile

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["DISPATCH_DATABASE_URL"] = f"sqlite:///{path}"
os.environ["DISPATCH_REQUEST_LOGGING"] = "false"

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal, get_engine  # noqa: E402
from app.dispatch import DispatchService  # noqa: E402
from app.events import EventBus  # noqa: E402
from app.models import Base, Courier, Order  # noqa: E402
from app.schemas import OrderCreate  # noqa: E402
from app.state_machine import OrderStatus  # noqa: E402
from tools.audit.sim.baseline_v1.sim_v1 import Scenario, Sim, dist, nominal_rate  # noqa: E402


def real_run(sc, rate, seed):
    ref = Sim(sc, rate, seed, "current")  # only used for its generated world
    Base.metadata.drop_all(get_engine())
    Base.metadata.create_all(get_engine())
    s = SessionLocal()
    svc = DispatchService(bus=EventBus())
    cid = {}
    for c in ref.couriers:
        row = Courier(id=f"c{c.id:04d}", name=str(c.id), lat=c.pos[0], lon=c.pos[1])
        s.add(row)
        cid[row.id] = c
    s.commit()
    ev, seq = [], 0
    for o in ref.orders:
        ev.append((o.created, seq := seq + 1, "arrive", o))
    heapq.heapify(ev)
    byid = {o.id: o for o in ref.orders}
    log, scheduled = {}, set()

    def schedule_new(now):
        nonlocal seq
        rows = s.execute(select(Order).where(Order.status == OrderStatus.ASSIGNED)).scalars().all()
        for r in rows:
            if r.id in scheduled:
                continue
            scheduled.add(r.id)
            o = byid[int(r.idempotency_key)]
            c = cid[r.courier_id]
            log[o.id] = c.id
            d1, d2 = dist(c.pos, o.p), dist(o.p, o.d)
            t = max(now + d1 / sc.speed * 60, o.ready) + sc.dwell_pick + d2 / sc.speed * 60 + sc.dwell_drop
            heapq.heappush(ev, (t, seq := seq + 1, "free", r.id))

    end = sc.horizon + sc.drain
    while ev:
        t, _, kind, obj = heapq.heappop(ev)
        if t > end:
            break
        if kind == "arrive":
            data = OrderCreate(pickup_lat=obj.p[0], pickup_lon=obj.p[1], dropoff_lat=obj.d[0], dropoff_lon=obj.d[1])
            svc.create_order(s, data, idempotency_key=str(obj.id))
        else:
            r = s.get(Order, obj)
            o = byid[int(r.idempotency_key)]
            courier = s.get(Courier, r.courier_id)
            cid[courier.id].pos = o.d
            svc.update_courier(s, courier, lat=o.d[0], lon=o.d[1])  # app reports position at dropoff
            svc.advance_order(s, r, OrderStatus.PICKED_UP)
            svc.advance_order(s, r, OrderStatus.DELIVERED)
        schedule_new(t)
    s.close()
    return log


def main():
    sc = Scenario(horizon=120, n_couriers=25)
    for rho, seed in [(0.5, 0), (0.95, 1), (1.05, 2)]:
        rate = nominal_rate(sc, rho)
        sim = Sim(sc, rate, seed, "current")
        sim.run()
        simlog = sim.assign_log
        real = real_run(sc, rate, seed)
        same = sum(1 for k in simlog if real.get(k) == simlog[k])
        print(f"rho={rho} seed={seed}: sim assigned {len(simlog)}, real assigned {len(real)}, identical decisions {same}")


if __name__ == "__main__":
    main()
