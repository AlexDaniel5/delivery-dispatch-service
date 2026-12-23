"""order timing and tentative plans

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-22 00:00:00.000000

What this does
--------------
* ``orders``:
  * ``ready_at``: earliest pickup;
  * ``deliver_by``: promised delivery;
  * ``priority``: 0 normal, 1 high;
  * ``assigned_at``, ``picked_up_at``, ``delivered_at``: actual times;
  * ``estimated_delivery_at``;
  * ``planned_courier_id``: the tentative plan of the ``planned`` dispatch
    policy.
* ``couriers.available_until``: shift end.
* Partial indexes ``ix_orders_planned_courier`` and
  ``ix_couriers_busy_lat_lon``. The second serves the ``planned`` policy's
  search for nearby busy couriers. Without it that search scanned every busy
  courier: 5.2 ms per query with 20,000 busy couriers; with it, 0.03 ms
  (tools/audit/bench).

Every new column is nullable or has a server default, so existing rows and
clients are unaffected. Old orders have no timing data and are dispatched as
before: ready at creation, no promise, normal priority.

Operational notes
-----------------
* PostgreSQL: adding nullable columns, and a column whose default is a
  constant, are catalogue-only changes (no table rewrite, PG 11+). DDL runs
  with ``lock_timeout = 5s``. Both indexes are built ``CONCURRENTLY``, and a
  re-run rebuilds one left INVALID by an interrupted build.
* Downgrade drops the columns; the timing data is lost.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_INDEX = "ix_orders_planned_courier"
_WHERE = "status IN ('pending', 'queued') AND planned_courier_id IS NOT NULL"
_BUSY_INDEX = "ix_couriers_busy_lat_lon"
_BUSY_WHERE = "status = 'busy'"
# (name, table, columns, where)
_INDEXES = (
    (_INDEX, "orders", ("planned_courier_id",), _WHERE),
    (_BUSY_INDEX, "couriers", ("lat", "lon"), _BUSY_WHERE),
)
_ORDER_TIMESTAMPS = (
    "ready_at",
    "deliver_by",
    "assigned_at",
    "picked_up_at",
    "delivered_at",
    "estimated_delivery_at",
)


def upgrade() -> None:
    pg = op.get_bind().dialect.name == "postgresql"
    if pg:
        op.execute(sa.text("SET lock_timeout = '5s'"))
    with op.batch_alter_table("orders") as batch:
        for name in _ORDER_TIMESTAMPS:
            batch.add_column(sa.Column(name, _TS, nullable=True))
        batch.add_column(
            sa.Column("priority", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch.add_column(sa.Column("planned_courier_id", sa.String(length=36), nullable=True))
    with op.batch_alter_table("couriers") as batch:
        batch.add_column(sa.Column("available_until", _TS, nullable=True))

    if pg:
        with op.get_context().autocommit_block():
            for name, table, columns, where in _INDEXES:
                valid = (
                    op.get_bind()
                    .execute(
                        sa.text(
                            "SELECT i.indisvalid FROM pg_class c"
                            " JOIN pg_index i ON i.indexrelid = c.oid"
                            " WHERE c.relname = :name"
                        ),
                        {"name": name},
                    )
                    .scalar()
                )
                if valid is False:
                    op.execute(sa.text(f"DROP INDEX CONCURRENTLY {name}"))
                if valid is not True:
                    cols = ", ".join(f'"{c}"' for c in columns)
                    op.execute(
                        sa.text(
                            f"CREATE INDEX CONCURRENTLY {name} ON {table} ({cols}) WHERE {where}"
                        )
                    )
    else:
        for name, table, columns, where in _INDEXES:
            op.create_index(name, table, list(columns), sqlite_where=sa.text(where))


def downgrade() -> None:
    op.drop_index(_BUSY_INDEX, table_name="couriers")
    op.drop_index(_INDEX, table_name="orders")
    with op.batch_alter_table("couriers") as batch:
        batch.drop_column("available_until")
    with op.batch_alter_table("orders") as batch:
        batch.drop_column("planned_courier_id")
        batch.drop_column("priority")
        for name in reversed(_ORDER_TIMESTAMPS):
            batch.drop_column(name)
