from common import *
from app.config import Settings
import app.dispatch as d
reset()
# F1: exception after courier UPDATE, before commit (eta_minutes raises with speed 0)
svc = DispatchService(settings=Settings(courier_speed_kmh=0))
s = SessionLocal(); add_courier(s)
try:
    svc.create_order(s, OrderCreate(pickup_lat=0, pickup_lon=0, dropoff_lat=0, dropoff_lon=0))
except Exception as e: print("F1 raised:", type(e).__name__, e)
s.close()
with get_engine().connect() as c:
    print("F1 orders:", c.execute(text("select status, courier_id from orders")).all(),
          "couriers:", c.execute(text("select status, current_order_id from couriers")).all())
# does the pending order ever get picked up by the queue drain?
s = SessionLocal(); print("F1 process_queue assigned:", DispatchService().process_queue(s)); s.close()
with get_engine().connect() as c: print("F1 after drain:", c.execute(text("select status from orders")).all())

# F2: exception AFTER the assignment commit (e.g. metrics/event publish failure)
wipe(); s = SessionLocal(); add_courier(s)
orig = DispatchService.refresh_metrics; calls = [0]
def boom(self, sess):
    calls[0] += 1
    if calls[0] == 2: raise RuntimeError("metrics backend failure")
    return orig(self, sess)
DispatchService.refresh_metrics = boom
try:
    DispatchService().create_order(s, OrderCreate(pickup_lat=0, pickup_lon=0, dropoff_lat=0, dropoff_lon=0))
except Exception as e: print("F2 raised (client sees 500):", e)
DispatchService.refresh_metrics = orig; s.close()
with get_engine().connect() as c:
    print("F2 orders:", c.execute(text("select status, courier_id is not null from orders")).all())

# F3: retry loop - can it spin? courier row claimed by someone else while still "available" in snapshot? 
# Count loop iterations under heavy contention: 20 threads, 20 queued orders, 1 courier.
import threading
wipe(); s = SessionLocal(); add_courier(s); ids = [add_order(s).id for _ in range(12)]; s.close()
it = collections = __import__("collections").Counter()
orig_near = DispatchService._nearest_available_courier
def counting(self, sess, order):
    it[threading.get_ident()] += 1; return orig_near(self, sess, order)
DispatchService._nearest_available_courier = counting
b = threading.Barrier(12); res = []
def go(oid):
    ss = SessionLocal(); o = ss.get(Order, oid); _ = o.status; b.wait()
    res.append(DispatchService().try_assign(ss, o)); ss.close()
ts = [threading.Thread(target=go, args=(i,)) for i in ids]; [t.start() for t in ts]; [t.join() for t in ts]
print("F3 assigned:", sum(res), "max iterations per thread:", max(it.values()), "total:", sum(it.values()))
