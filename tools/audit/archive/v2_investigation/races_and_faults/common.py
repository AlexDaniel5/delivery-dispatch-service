import os, sys
os.environ.setdefault("DISPATCH_DATABASE_URL", "postgresql+psycopg://audit:audit@127.0.0.1:55432/agent_sec")
os.environ["DISPATCH_REQUEST_LOGGING"] = "false"
sys.path.insert(0, "/tmp/claude-1000/s/524240135651/scratchpad/repo-copy")
import logging; logging.disable(logging.CRITICAL)
from sqlalchemy import text, select
from app.database import init_db, get_engine, SessionLocal
from app.models import Base, Courier, Order
from app.dispatch import DispatchService
from app.state_machine import OrderStatus, CourierStatus
from app.schemas import OrderCreate
import uuid

def reset():
    e = get_engine()
    with e.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS orders, couriers CASCADE"))
    init_db()

def wipe():
    with get_engine().begin() as c:
        c.execute(text("DELETE FROM orders")); c.execute(text("DELETE FROM couriers"))

def add_courier(s, lat=0.0, lon=0.0, name="c"):
    c = Courier(id=str(uuid.uuid4()), name=name, lat=lat, lon=lon)
    s.add(c); s.commit(); return c

def add_order(s, status=OrderStatus.QUEUED, courier_id=None, lat=0.0, lon=0.0, key=None):
    o = Order(id=str(uuid.uuid4()), status=status, pickup_lat=lat, pickup_lon=lon,
              dropoff_lat=lat, dropoff_lon=lon, courier_id=courier_id, idempotency_key=key)
    s.add(o); s.commit(); return o

def invariants():
    """Return dict of invariant violations."""
    with get_engine().connect() as c:
        busy_no_active = c.execute(text("""
          SELECT count(*) FROM couriers c WHERE c.status='busy' AND NOT EXISTS
           (SELECT 1 FROM orders o WHERE o.courier_id=c.id AND o.status IN ('assigned','picked_up'))""")).scalar()
        active_no_busy = c.execute(text("""
          SELECT count(*) FROM orders o JOIN couriers c ON c.id=o.courier_id
           WHERE o.status IN ('assigned','picked_up') AND (c.status<>'busy' OR c.current_order_id<>o.id)""")).scalar()
        multi = c.execute(text("""
          SELECT count(*) FROM (SELECT current_order_id FROM couriers WHERE status='busy'
            GROUP BY current_order_id HAVING count(*)>1) x""")).scalar()
        assigned_nocourier = c.execute(text("SELECT count(*) FROM orders WHERE status IN ('assigned','picked_up') AND courier_id IS NULL")).scalar()
        cancelled_busy = c.execute(text("""SELECT count(*) FROM couriers c JOIN orders o ON o.id=c.current_order_id
            WHERE c.status='busy' AND o.status IN ('cancelled','delivered')""")).scalar()
    return dict(busy_without_active=busy_no_active, active_mismatch=active_no_busy,
                order_with_2_busy=multi, active_without_courier=assigned_nocourier, busy_on_terminal=cancelled_busy)
