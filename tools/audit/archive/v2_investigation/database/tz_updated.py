import time, uuid
from sqlalchemy import update, create_engine, select, text
from sqlalchemy.orm import Session
from app.database import SessionLocal, get_engine
from app.models import Order
from app.schemas import OrderRead
from app.state_machine import OrderStatus
s = SessionLocal()
o = Order(id=str(uuid.uuid4()), status=OrderStatus.QUEUED, pickup_lat=0, pickup_lon=0, dropoff_lat=0, dropoff_lon=0)
s.add(o); s.commit(); s.refresh(o)
print("server TimeZone:", s.execute(text("show timezone")).scalar())
print("created_at repr:", repr(o.created_at))
print("API json created_at:", OrderRead.model_validate(o).model_dump_json()[:0] or OrderRead.model_validate(o).model_dump(mode="json")["created_at"])
u0 = o.updated_at; time.sleep(0.05)
s.execute(update(Order).where(Order.id == o.id).values(eta_minutes=1.0)); s.commit(); s.refresh(o)
print("Core update() bumps orders.updated_at:", o.updated_at > u0)
u1 = o.updated_at; time.sleep(0.05)
s.execute(text("UPDATE orders SET eta_minutes=2 WHERE id=:i"), {"i": o.id}); s.commit(); s.refresh(o)
print("raw SQL UPDATE bumps orders.updated_at:", o.updated_at > u1)
print("created_at vs DB now() skew source: python-side default (no server_default):",
      s.execute(text("select column_default from information_schema.columns where table_name='orders' and column_name='created_at'")).scalar())
s.close()
eng = create_engine(str(get_engine().url.render_as_string(hide_password=False)), connect_args={"options": "-c timezone=America/New_York"})
with Session(eng) as s2:
    o2 = s2.get(Order, o.id)
    print("with server timezone=America/New_York, API created_at:", OrderRead.model_validate(o2).model_dump(mode="json")["created_at"])
    s2.delete(o2); s2.commit()
