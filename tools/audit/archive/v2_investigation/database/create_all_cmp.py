import os
from sqlalchemy import create_engine, text
from app.models import Base
url = os.environ["DISPATCH_DATABASE_URL"]
eng = create_engine(url)
with eng.begin() as c:
    c.execute(text("DROP SCHEMA IF EXISTS ca CASCADE; CREATE SCHEMA ca"))
eng2 = create_engine(url, connect_args={"options": "-csearch_path=ca"})
Base.metadata.create_all(eng2)
print("ok")
