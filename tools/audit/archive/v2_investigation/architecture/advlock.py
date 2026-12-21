import os, sys, threading
os.environ["DISPATCH_DATABASE_URL"]="postgresql+psycopg://audit:audit@127.0.0.1:55432/agent_arch"
sys.path.insert(0, "/tmp/claude-1000/s/524240135651/scratchpad/repo-copy")
from sqlalchemy import text, select, func
from app.database import SessionLocal, get_engine
from app.models import Base, Courier, Order
from app.dispatch import DispatchService
from app.events import EventBus
from app.config import Settings
from app.state_machine import CourierStatus, OrderStatus
eng=get_engine(); svc=DispatchService(settings=Settings(), bus=EventBus())
orig=svc._nearest_available_courier
def slow(sess, order):
    r=orig(sess, order); import time; time.sleep(0.05); return r
svc._nearest_available_courier=slow  # widen the race window equally in both modes
def run(locked):
    bad=0
    for _ in range(20):
        Base.metadata.drop_all(eng); Base.metadata.create_all(eng)
        s=SessionLocal(); s.add_all([Courier(id="c1",name="a",lat=0,lon=0),Courier(id="c2",name="b",lat=0,lon=0.001),
            Order(id="o1",status=OrderStatus.QUEUED,pickup_lat=0,pickup_lon=0,dropoff_lat=0,dropoff_lon=0)]); s.commit(); s.close()
        b=threading.Barrier(2)
        def w():
            s=SessionLocal(); b.wait()
            if locked:
                with eng.connect() as lc:
                    lc.execute(text("select pg_advisory_lock(42)"))
                    try: svc.process_queue(s)
                    finally: lc.execute(text("select pg_advisory_unlock(42)")); lc.commit()
            else: svc.process_queue(s)
            s.close()
        ts=[threading.Thread(target=w) for _ in range(2)]; [t.start() for t in ts]; [t.join() for t in ts]
        s=SessionLocal(); busy=s.scalar(select(func.count()).select_from(Courier).where(Courier.status==CourierStatus.BUSY)); s.close()
        bad+= busy!=1
    return bad
print("no lock: runs with !=1 busy courier:", run(False), "/20")
print("advisory lock: runs with !=1 busy courier:", run(True), "/20")
