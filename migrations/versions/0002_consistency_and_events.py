"""consistency constraints, order event log, dispatch indexes

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-21 00:00:00.000000

What this does
--------------
* ``order_events``: append-only order history; its id is the WebSocket resume
  cursor (``/ws/orders?since=``).
* ``couriers.location_updated_at`` / ``couriers.updated_at``: nullable, no
  default, so on PostgreSQL adding them is a catalogue-only change.
* ``uq_orders_active_courier``: partial UNIQUE index, at most one
  assigned/picked-up order per courier. **Pre-checked**: if existing data
  violates it (possible after the race conditions fixed in this release), the
  migration stops *without changing anything* and lists the offending rows.
  Nothing is deleted automatically; see "If the pre-check fails" below.
* Dispatch/listing indexes (partial where useful); the redundant single-column
  ``ix_orders_status`` is dropped.

Operational notes
-----------------
* PostgreSQL: indexes are built ``CONCURRENTLY`` (outside a transaction), so
  writes keep flowing during the build. DDL that needs a table lock runs with
  ``lock_timeout = 5s`` so a long-running query makes the migration fail
  (safe to re-run) instead of stalling all traffic behind the lock queue.
* Re-runnable: a ``CONCURRENTLY`` build that failed half-way leaves an
  INVALID index; it is detected, dropped and rebuilt on the next run.
* Existing orders get no back-filled history: ``order_events`` starts at
  the upgrade. Orders delivered/cancelled before the upgrade have
  ``courier_id = NULL`` (the old code erased it); that history can't be
  recovered.

If the pre-check fails
----------------------
1. Stop the old application, so no new writes race the repair.
2. For each listed courier, decide which order they really carry (ask them).
3. Return each of the other orders to the queue, after taking a backup:
   ``UPDATE orders SET status='queued', courier_id=NULL, distance_km=NULL,
   eta_minutes=NULL WHERE id = '<order id>';``
   and make sure the courier row points at the order they carry
   (``status='busy', current_order_id='<that order>'``).
4. Re-run ``alembic upgrade head``. After the upgrade, ``python -m
   app.invariants`` checks the remaining consistency rules, and the new
   release's background sweep repairs couriers left stuck ``busy``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTIVE = "status IN ('assigned', 'picked_up')"
DISPATCHABLE = "status IN ('pending', 'queued')"

# name, table, columns, unique, partial predicate
INDEXES: list[tuple[str, str, list[str], bool, str | None]] = [
    ("uq_orders_active_courier", "orders", ["courier_id"], True, ACTIVE),
    ("ix_orders_dispatchable_created", "orders", ["created_at", "id"], False, DISPATCHABLE),
    ("ix_orders_dispatchable_pickup", "orders", ["pickup_lat", "pickup_lon"], False, DISPATCHABLE),
    ("ix_orders_courier_created", "orders", ["courier_id", "created_at", "id"], False, None),
    ("ix_orders_status_created", "orders", ["status", "created_at", "id"], False, None),
    ("ix_orders_created_id", "orders", ["created_at", "id"], False, None),
    ("ix_couriers_status_created", "couriers", ["status", "created_at", "id"], False, None),
    (
        "ix_couriers_available_lat_lon",
        "couriers",
        ["lat", "lon"],
        False,
        "status = 'available'",
    ),
]


class ActiveOrderConflict(RuntimeError):
    """Existing data violates the one-active-order-per-courier rule."""


def _is_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _precheck_active_orders() -> None:
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT courier_id, COUNT(*) AS n FROM orders WHERE {ACTIVE} "
                "AND courier_id IS NOT NULL GROUP BY courier_id HAVING COUNT(*) > 1 "
                "ORDER BY courier_id LIMIT 50"
            )
        )
        .all()
    )
    if rows:
        listing = ", ".join(f"{r.courier_id} ({r.n} active orders)" for r in rows)
        raise ActiveOrderConflict(
            "Cannot add uq_orders_active_courier: these couriers hold more than one "
            f"assigned/picked_up order: {listing}. Nothing was changed by this step. "
            "Resolve the duplicates (see this migration's docstring), then re-run."
        )


def _create_index_pg(
    name: str, table: str, cols: list[str], unique: bool, where: str | None
) -> None:
    bind = op.get_bind()
    state = bind.execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid "
            "WHERE c.relname = :n"
        ),
        {"n": name},
    ).scalar()
    if state is True:
        return
    if state is False:  # left INVALID by an interrupted CONCURRENTLY build
        op.execute(sa.text(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"'))
    cols_sql = ", ".join(f'"{c}"' for c in cols)
    sql = (
        f'CREATE {"UNIQUE " if unique else ""}INDEX CONCURRENTLY "{name}" ON "{table}" ({cols_sql})'
    )
    if where:
        sql += f" WHERE {where}"
    op.execute(sa.text(sql))


def upgrade() -> None:
    pg = _is_postgres()
    if pg:
        op.execute(sa.text("SET lock_timeout = '5s'"))

    _precheck_active_orders()

    with op.batch_alter_table("couriers") as batch:
        batch.add_column(
            sa.Column("location_updated_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "order_events",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("order_id", sa.String(length=36), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("from_status", sa.String(length=32), nullable=True),
        sa.Column("to_status", sa.String(length=32), nullable=False),
        sa.Column("courier_id", sa.String(length=36), nullable=True),
        sa.Column("actor", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_order_events_order_id", "order_events", ["order_id"])

    if pg:
        # CONCURRENTLY can't run inside a transaction block.
        with op.get_context().autocommit_block():
            for name, table, cols, unique, where in INDEXES:
                _create_index_pg(name, table, cols, unique, where)
            op.execute(sa.text("DROP INDEX CONCURRENTLY IF EXISTS ix_orders_status"))
    else:
        for name, table, cols, unique, where in INDEXES:
            kw = {"sqlite_where": sa.text(where)} if where else {}
            op.create_index(name, table, cols, unique=unique, **kw)
        op.drop_index("ix_orders_status", table_name="orders")


def downgrade() -> None:
    # Drops only what 0002 added. order_events (history) is lost on downgrade;
    # take a backup first if you need it.
    pg = _is_postgres()
    if pg:
        with op.get_context().autocommit_block():
            for name, *_ in INDEXES:
                op.execute(sa.text(f'DROP INDEX CONCURRENTLY IF EXISTS "{name}"'))
            op.execute(
                sa.text(
                    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_orders_status ON orders (status)"
                )
            )
    else:
        for name, table, *_ in INDEXES:
            op.drop_index(name, table_name=table)
        op.create_index("ix_orders_status", "orders", ["status"])
    op.drop_index("ix_order_events_order_id", table_name="order_events")
    op.drop_table("order_events")
    with op.batch_alter_table("couriers") as batch:
        batch.drop_column("updated_at")
        batch.drop_column("location_updated_at")
