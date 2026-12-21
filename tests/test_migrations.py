"""Alembic migrations: schema matches the models, upgrades preserve data.

Runs against the test database (SQLite or ``TEST_DATABASE_URL``). Each test
starts from an empty schema; the autouse fixture recreates tables afterwards.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from app.database import get_engine
from app.models import Base


@pytest.fixture
def alembic_cfg() -> Iterator[Config]:
    engine = get_engine()
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    yield Config("alembic.ini")
    engine.dispose()
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    Base.metadata.drop_all(engine)


def _schema_diff() -> list[object]:
    with get_engine().connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"compare_type": False})
        return list(compare_metadata(ctx, Base.metadata))


def test_upgrade_head_matches_models(alembic_cfg: Config) -> None:
    command.upgrade(alembic_cfg, "head")
    assert _schema_diff() == []


def _seed_v1(conn: object, *, duplicate_active: bool) -> None:
    exec_ = conn.execute  # type: ignore[attr-defined]
    exec_(
        text(
            "INSERT INTO couriers (id, name, lat, lon, status, current_order_id, created_at) "
            "VALUES ('c1', 'A', 0, 0, 'busy', 'o1', CURRENT_TIMESTAMP)"
        )
    )
    rows = [("o1", "assigned", "c1"), ("o2", "delivered", None)]
    if duplicate_active:
        rows.append(("o3", "assigned", "c1"))
    for oid, status, cid in rows:
        exec_(
            text(
                "INSERT INTO orders (id, status, pickup_lat, pickup_lon, dropoff_lat, "
                "dropoff_lon, courier_id, created_at, updated_at) VALUES "
                "(:id, :st, 0, 0, 0, 0, :cid, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"id": oid, "st": status, "cid": cid},
        )


def test_upgrade_from_0001_keeps_data_and_downgrades(alembic_cfg: Config) -> None:
    command.upgrade(alembic_cfg, "0001")
    with get_engine().begin() as conn:
        _seed_v1(conn, duplicate_active=False)
    command.upgrade(alembic_cfg, "head")
    with get_engine().connect() as conn:
        orders = conn.execute(text("SELECT id, status, courier_id FROM orders ORDER BY id")).all()
        assert [tuple(r) for r in orders] == [("o1", "assigned", "c1"), ("o2", "delivered", None)]
        cols = {c["name"] for c in inspect(conn).get_columns("couriers")}
        assert {"location_updated_at", "updated_at"} <= cols
    assert _schema_diff() == []

    command.downgrade(alembic_cfg, "0001")
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM orders")).scalar() == 2
        assert "order_events" not in inspect(conn).get_table_names()


def test_precheck_refuses_duplicate_active_orders(alembic_cfg: Config) -> None:
    command.upgrade(alembic_cfg, "0001")
    with get_engine().begin() as conn:
        _seed_v1(conn, duplicate_active=True)
    with pytest.raises(Exception, match="c1 \\(2 active orders\\)"):
        command.upgrade(alembic_cfg, "head")
    get_engine().dispose()
    with get_engine().connect() as conn:
        # Nothing deleted, and the schema is still at 0001.
        assert conn.execute(text("SELECT COUNT(*) FROM orders")).scalar() == 3
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0001"
        assert "order_events" not in inspect(conn).get_table_names()
