import sys, threading, collections, uuid, httpx
from common import wipe, invariants
BASE = sys.argv[1]; N = int(sys.argv[2])
def par(fns):
    b = threading.Barrier(len(fns)); out = [None]*len(fns)
    def go(i):
        with httpx.Client(base_url=BASE, timeout=30) as c:
            b.wait()
            try: out[i] = fns[i](c)
            except Exception as e: out[i] = ("EXC", repr(e)[:100])
    ts = [threading.Thread(target=go, args=(i,)) for i in range(len(fns))]
    [t.start() for t in ts]; [t.join() for t in ts]; return out

body = dict(pickup_lat=0, pickup_lon=0, dropoff_lat=0, dropoff_lon=0.01)
# (d) concurrent same Idempotency-Key, 8 parallel posts
st = collections.Counter()
for i in range(N):
    wipe()
    with httpx.Client(base_url=BASE) as c: c.post("/couriers", json=dict(name="a", lat=0, lon=0))
    key = str(uuid.uuid4())
    res = par([lambda c: c.post("/orders", json=body, headers={"Idempotency-Key": key})]*8)
    codes = tuple(sorted(r.status_code for r in res))
    ids = {r.json().get("id") for r in res if r.status_code < 300}
    statuses = tuple(sorted(r.json().get("status") for r in res if r.status_code < 300))
    st[("codes", codes)] += 1; st[("distinct_ids", len(ids))] += 1; st[("statuses", statuses)] += 1
    with httpx.Client(base_url=BASE) as c: st[("orders_in_db", c.get("/orders").json()["total"])] += 1
print("== (d) idempotency x8 concurrent, N=", N)
for k, v in sorted(st.items(), key=str): print("  ", v, k)

# (e) 5 queued orders, 5 couriers register concurrently
st = collections.Counter()
for i in range(N):
    wipe()
    with httpx.Client(base_url=BASE) as c:
        for _ in range(5): c.post("/orders", json=body)
    res = par([lambda c: c.post("/couriers", json=dict(name="x", lat=0, lon=0))]*5)
    with httpx.Client(base_url=BASE) as c:
        o = c.get("/orders", params=dict(limit=200)).json()["items"]
        cs = c.get("/couriers", params=dict(limit=200)).json()["items"]
    inv = invariants()
    st[("codes", tuple(sorted(r.status_code for r in res)))] += 1
    st[("orders_assigned", sum(x["status"] == "assigned" for x in o))] += 1
    st[("couriers_busy", sum(x["status"] == "busy" for x in cs))] += 1
    st[("busy_without_active", inv["busy_without_active"])] += 1
print("== (e) 5 concurrent courier registrations vs 5 queued orders, N=", N)
for k, v in sorted(st.items(), key=str): print("  ", v, k)
