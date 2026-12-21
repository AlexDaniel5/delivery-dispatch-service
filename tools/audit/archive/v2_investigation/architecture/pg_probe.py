import os, sys
os.environ["DISPATCH_DATABASE_URL"]="postgresql+psycopg://audit:audit@127.0.0.1:55432/agent_arch"
os.environ["DISPATCH_REQUEST_LOGGING"]="false"
sys.path.insert(0, "/tmp/claude-1000/s/524240135651/scratchpad/repo-copy")
from sqlalchemy import select, text, update
from app.database import SessionLocal, get_engine
from app.models import Base, Courier, Order
from app.dispatch import DispatchService
from app.events import EventBus
from app.config import Settings
from app.state_machine import CourierStatus, OrderStatus
eng=get_engine()
def reset():
    Base.metadata.drop_all(eng); Base.metadata.create_all(eng)
svc=DispatchService(settings=Settings(), bus=EventBus())

# (a) courier lost update: PATCH status=offline vs concurrent assignment
reset()
s=SessionLocal(); s.add(Courier(id="c1",name="a",lat=0,lon=0)); s.add(Order(id="o1",status=OrderStatus.QUEUED,pickup_lat=0,pickup_lon=0,dropoff_lat=0,dropoff_lon=0)); s.commit(); s.close()
A=SessionLocal(); courierA=A.get(Courier,"c1")   # PATCH handler loaded courier (available)
A.commit()
B=SessionLocal(); print("assigned:", svc.process_queue(B)); B.close()
try:
    svc.update_courier(A, courierA, status=CourierStatus.OFFLINE)
    Q=SessionLocal(); r=Q.execute(text("select c.status,c.current_order_id,o.status,o.courier_id from couriers c, orders o")).all(); Q.close()
    print("(a) PATCH offline accepted; final courier/order:", r)
except Exception as e: print("(a) raised", type(e).__name__)
A.close()

# (b) identity-map staleness with expire_on_commit=False
reset()
s=SessionLocal(); s.add(Courier(id="c1",name="a",lat=0,lon=0)); s.commit(); s.close()
S1=SessionLocal(); c=S1.execute(select(Courier)).scalars().one(); S1.commit()
S2=SessionLocal(); S2.execute(update(Courier).values(lat=45.0)); S2.commit(); S2.close()
c2=S1.execute(select(Courier).where(Courier.status==CourierStatus.AVAILABLE)).scalars().one()
print("(b) DB lat=45.0, re-SELECT in long-lived session sees lat=", c2.lat)
S1.close()

# (g) try_assign's rollback wipes caller's uncommitted work
reset()
s=SessionLocal(); s.add(Courier(id="c1",name="a",lat=0,lon=0)); s.add(Order(id="o1",status=OrderStatus.PENDING,pickup_lat=0,pickup_lon=0,dropoff_lat=0,dropoff_lon=0)); s.commit(); s.close()
S=SessionLocal(); o=S.get(Order,"o1")
S.add(Order(id="o2",status=OrderStatus.PENDING,pickup_lat=9,pickup_lon=9,dropoff_lat=0,dropoff_lon=0))  # caller's uncommitted work
# make the first claim lose: courier becomes busy between SELECT and UPDATE
orig=svc._nearest_available_courier
calls={"n":0}
def nearest(sess, order):
    r=orig(sess, order)
    if calls["n"]==0 and r:
        X=SessionLocal(); X.execute(update(Courier).values(status=CourierStatus.BUSY)); X.commit(); X.close()
    calls["n"]+=1; return r
svc._nearest_available_courier=nearest
print("(g) try_assign:", svc.try_assign(S,o))
S.commit()
Q=SessionLocal(); print("(g) caller's o2 persisted?", Q.get(Order,"o2") is not None); Q.close()
S.close()
