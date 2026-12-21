import threading, time, httpx, sys, subprocess, statistics
from collections import Counter
BASE="http://127.0.0.1:18777"
N=int(sys.argv[1]) if len(sys.argv)>1 else 60
res=[]; lock=threading.Lock()
def post(i):
    t=time.perf_counter()
    try:
        r=httpx.post(BASE+"/orders", json={"pickup_lat":0.0,"pickup_lon":-30.0,"dropoff_lat":0.0,"dropoff_lon":-30.0}, timeout=120)
        code=r.status_code
    except Exception as e:
        code=type(e).__name__
    with lock: res.append((code, time.perf_counter()-t))
oid = httpx.get(BASE+"/orders?limit=1").json()["items"][0]["id"]
ts=[threading.Thread(target=post,args=(i,)) for i in range(N)]
t0=time.perf_counter()
for t in ts: t.start()
probes=[]; maxconn=Counter()
while any(t.is_alive() for t in ts):
    t=time.perf_counter()
    try: c=httpx.get(BASE+f"/orders/{oid}", timeout=120).status_code
    except Exception as e: c=type(e).__name__
    probes.append((c, time.perf_counter()-t))
    out=subprocess.run(["docker","exec","dds-audit-pg","psql","-U","audit","-d","agent_db","-AF;","-tc",
      "select state, count(*) from pg_stat_activity where datname='agent_db' and application_name='' and pid<>pg_backend_pid() group by 1"],capture_output=True,text=True).stdout
    for line in out.strip().splitlines():
        st,n=line.rsplit(";",1); maxconn[st]=max(maxconn[st],int(n))
    time.sleep(0.3)
for t in ts: t.join()
print("wall %.1fs"%(time.perf_counter()-t0))
print("POST status codes:", Counter(c for c,_ in res))
lat=sorted(d for _,d in res); print("POST latency s: min %.1f median %.1f max %.1f"%(lat[0], statistics.median(lat), lat[-1]))
pl=sorted(d for _,d in probes); print("GET /orders/{id} probe latency s during load: median %.2f max %.2f n=%d codes=%s"%(statistics.median(pl), pl[-1], len(pl), Counter(c for c,_ in probes)))
print("max server connections by state:", dict(maxconn))
