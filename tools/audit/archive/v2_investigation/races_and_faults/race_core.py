"""D1/D2/D3 races on Postgres with real threads and a barrier."""
import threading, collections, sys, traceback
from common import *
svc = DispatchService()
N = int(sys.argv[1]) if len(sys.argv) > 1 else 200

def run(n, setup, workers):
    stats = collections.Counter(); errs = collections.Counter()
    for i in range(n):
        wipe()
        ctx = setup()
        b = threading.Barrier(len(workers)); res = [None]*len(workers)
        def go(k):
            s = SessionLocal()
            try:
                res[k] = workers[k](s, ctx, b)
            except Exception as ex:
                res[k] = "EXC:" + type(ex).__name__
                errs[type(ex).__name__ + ":" + str(ex)[:80]] += 1
            finally:
                s.close()
        ts = [threading.Thread(target=go, args=(k,)) for k in range(len(workers))]
        [t.start() for t in ts]; [t.join() for t in ts]
        inv = invariants()
        bad = tuple(k for k, v in inv.items() if v)
        stats[bad or "clean"] += 1
        stats["res:" + "|".join(map(str, res))] += 1
        ctx_final = ctx.get("final")
        if ctx_final: stats["final:" + ctx_final()] += 1
    return stats, errs

# D1: two dispatchers racing on one queued order with two couriers.
def d1_setup():
    s = SessionLocal(); add_courier(s, 0, 0); add_courier(s, 0, 0.001)
    o = add_order(s); s.close(); return {"oid": o.id}
def d1_worker(s, ctx, b):
    o = s.get(Order, ctx["oid"]); _ = o.status
    b.wait()
    return svc.try_assign(s, o)
# D1 variant through the public path: two process_queue calls (e.g. 2 courier registrations)
def d1q_worker(s, ctx, b):
    b.wait(); return svc.process_queue(s)

# D2: cancel vs assignment
def d2_setup():
    s = SessionLocal(); add_courier(s, 0, 0)
    o = add_order(s); s.close()
    def final():
        s2 = SessionLocal(); oo = s2.get(Order, o.id); r = oo.status.value; s2.close(); return r
    return {"oid": o.id, "final": final}
def d2_assign(s, ctx, b):
    o = s.get(Order, ctx["oid"]); _ = o.status; b.wait(); return svc.try_assign(s, o)
def d2_cancel(s, ctx, b):
    o = s.get(Order, ctx["oid"]); _ = o.status; b.wait(); return svc.advance_order(s, o, OrderStatus.CANCELLED).status.value
# D2 public path: process_queue (fresh read) vs cancel
def d2_pq(s, ctx, b):
    b.wait(); return svc.process_queue(s)

# D3: delivered vs cancelled on a picked_up order
def d3_setup():
    s = SessionLocal(); c = add_courier(s, 0, 0)
    o = add_order(s, status=OrderStatus.PICKED_UP, courier_id=c.id)
    s.execute(text("UPDATE couriers SET status='busy', current_order_id=:o WHERE id=:c"), {"o": o.id, "c": c.id}); s.commit(); s.close()
    def final():
        s2 = SessionLocal(); oo = s2.get(Order, o.id); r = oo.status.value; s2.close(); return r
    return {"oid": o.id, "final": final}
def d3_mk(target):
    def w(s, ctx, b):
        o = s.get(Order, ctx["oid"]); _ = o.status; b.wait()
        return svc.advance_order(s, o, target).status.value
    return w

if __name__ == "__main__":
    reset()
    for name, setup, ws in [
        ("D1 try_assign x2 (order preloaded)", d1_setup, [d1_worker, d1_worker]),
        ("D1 process_queue x2 (fresh read)", d1_setup, [d1q_worker, d1q_worker]),
        ("D2 try_assign(preloaded) vs cancel", d2_setup, [d2_assign, d2_cancel]),
        ("D2 process_queue vs cancel", d2_setup, [d2_pq, d2_cancel]),
        ("D3 delivered vs cancelled", d3_setup, [d3_mk(OrderStatus.DELIVERED), d3_mk(OrderStatus.CANCELLED)]),
    ]:
        st, er = run(N, setup, ws)
        print("==", name, "N=", N)
        for k, v in sorted(st.items(), key=lambda x: -x[1]): print("  ", v, k)
        for k, v in er.items(): print("   ERR", v, k)
