import os, time
from sqlalchemy import event
from app.database import get_engine, SessionLocal
from app.dispatch import DispatchService
from app.models import Order, Courier
from app.schemas import OrderCreate
from app.state_machine import OrderStatus
eng = get_engine()
log = []
@event.listens_for(eng, "before_cursor_execute")
def b(conn, cur, stmt, params, ctx, many):
    conn.info["t"] = time.perf_counter()
@event.listens_for(eng, "after_cursor_execute")
def a(conn, cur, stmt, params, ctx, many):
    log.append(((time.perf_counter()-conn.info["t"])*1000, " ".join(stmt.split())[:160], cur.rowcount))
svc = DispatchService()
s = SessionLocal()
# warm
s.execute(__import__("sqlalchemy").text("select 1"))
log.clear()
t=time.perf_counter()
svc.refresh_metrics(s)
print("refresh_metrics total ms %.1f" % ((time.perf_counter()-t)*1000))
log.clear()
t=time.perf_counter()
o = svc._pop_next_queued(s)
print("pop total ms %.1f" % ((time.perf_counter()-t)*1000))
for l in log: print(" %.1fms rows=%s %s" % l)
log.clear()
t=time.perf_counter()
r = svc._nearest_available_courier(s, o)
print("nearest total ms %.1f -> %s" % ((time.perf_counter()-t)*1000, r and round(r[1],3)))
for l in log: print(" %.1fms rows=%s %s" % l)
s.rollback()
# end-to-end create_order with a pickup in the middle of the ocean (no courier in range) and one in a city
for name, lat, lon in [("ocean", 0.0, -30.0), ("city", 51.51, -0.13)]:
    log.clear()
    t=time.perf_counter()
    order, _ = svc.create_order(s, OrderCreate(pickup_lat=lat, pickup_lon=lon, dropoff_lat=lat, dropoff_lon=lon))
    tot=(time.perf_counter()-t)*1000
    print(f"create_order[{name}] total {tot:.1f} ms, status={order.status.value}, statements={len(log)}")
    for l in log: print(" %.1fms rows=%s %s" % l)
s.close()
