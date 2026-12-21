import math, random, statistics, time, os, sys
from sqlalchemy import select, text, and_
from app.database import SessionLocal, get_engine
from app.dispatch import DispatchService
from app.models import Courier, Order
from app.geo import haversine_km
from app.state_machine import CourierStatus
R = 10.0
svc = DispatchService()
cities = [(40.71,-74.00),(51.51,-0.13),(35.68,139.69),(-33.87,151.21),(55.76,37.62),(1.35,103.82)]
random.seed(1)
pts = [(c[0]+(random.random()-.5)*0.3, c[1]+(random.random()-.5)*0.4) for c in cities for _ in range(10)]
pts += [(0.0,-30.0)]*5  # ocean, no candidates

class O:  # minimal stand-in with pickup coords
    def __init__(s, lat, lon): s.pickup_lat, s.pickup_lon = lat, lon

def bbox(lat, lon, r=R):
    dlat = r / 111.195
    dlon = r / (111.195 * max(math.cos(math.radians(lat)), 1e-6))
    return lat-dlat, lat+dlat, lon-dlon, lon+dlon

def current(s, lat, lon):
    return svc._nearest_available_courier(s, O(lat, lon))

def bbox_orm(s, lat, lon):
    a,b,c,d = bbox(lat, lon)
    rows = s.execute(select(Courier).where(Courier.status==CourierStatus.AVAILABLE,
        Courier.lat.between(a,b), Courier.lon.between(c,d))).scalars().all()
    best=None
    for co in rows:
        dd = haversine_km(co.lat, co.lon, lat, lon)
        if dd <= R and (best is None or dd < best[1]): best=(co,dd)
    return best

SQL_HAV = text("""
SELECT id, dist FROM (
 SELECT id, 2*6371.0088*asin(sqrt(power(sin(radians(lat-:lat)/2),2)+cos(radians(:lat))*cos(radians(lat))*power(sin(radians(lon-:lon)/2),2))) dist
 FROM couriers WHERE status='available' AND lat BETWEEN :a AND :b AND lon BETWEEN :c AND :d) x
WHERE dist <= :r ORDER BY dist, id LIMIT 1""")
def bbox_sql(s, lat, lon):
    a,b,c,d = bbox(lat, lon)
    return s.execute(SQL_HAV, dict(lat=lat, lon=lon, a=a,b=b,c=c,d=d,r=R)).first()

SQL_EARTH = text("""
SELECT id, earth_distance(ll_to_earth(lat,lon), ll_to_earth(:lat,:lon))/1000 dist FROM couriers
WHERE status='available' AND earth_box(ll_to_earth(:lat,:lon), :rm) @> ll_to_earth(lat,lon)
  AND earth_distance(ll_to_earth(lat,lon), ll_to_earth(:lat,:lon)) <= :rm
ORDER BY ll_to_earth(lat,lon) <-> ll_to_earth(:lat,:lon) LIMIT 1""")
def earth(s, lat, lon):
    return s.execute(SQL_EARTH, dict(lat=lat, lon=lon, rm=R*1000)).first()

def bench(fn, s, n=3):
    ts=[]; res=[]
    for _ in range(n):
        for (lat,lon) in pts:
            t=time.perf_counter(); r=fn(s,lat,lon); ts.append((time.perf_counter()-t)*1000); res.append(r)
    ts.sort()
    return statistics.median(ts), ts[int(len(ts)*0.99)-1], res

s = SessionLocal()
which = sys.argv[1:] or ["current","bbox_orm","bbox_sql","earth"]
results={}
for name in which:
    fn = globals()[name]
    fn(s, *pts[0])
    med, p99, res = bench(fn, s, 1 if name=="current" else 3)
    results[name]=res
    print(f"{name:10s} median {med:7.2f} ms  p99 {p99:7.2f} ms")
    s.rollback()
# agreement check vs current (distance)
if "current" in results:
    base = results["current"]
    for name in results:
        if name=="current": continue
        mism=0
        for i in range(len(base)):
            b = base[i]; r = results[name][i]
            bd = None if b is None else round(b[1],4)
            rd = None if r is None else round(r[1],4)
            if bd != rd: mism+=1
        print(f"{name}: {mism} distance mismatches vs current over {len(base)} queries")
