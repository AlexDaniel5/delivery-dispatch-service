import sys; sys.argv=["x","none"]
exec(open("../work-db/spatial.py").read().split("s = SessionLocal()")[0])
s=SessionLocal(); same=diff=0; maxrel=0
for lat,lon in pts:
    c=current(s,lat,lon); e=earth(s,lat,lon); b=bbox_sql(s,lat,lon)
    cid=c and c[0].id; eid=e and e[0]; bid=b and b[0]
    same += (cid==eid); diff += (cid!=eid)
    if c and e: maxrel=max(maxrel, abs(e[1]-c[1])/c[1])
    assert cid==bid, (cid,bid)
print("earth same courier:",same,"different:",diff,"max rel dist diff %.4f"%maxrel)
