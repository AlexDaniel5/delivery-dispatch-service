"""authorization: database API keys, audit log, order ownership, event attribution

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-21 00:00:00.000000

What this does
--------------
* ``api_keys``: scoped, hashed, revocable keys (``app.auth``, ``app.keys``).
* ``audit_log``: administrative actions (key issued / revoked).
* ``orders.merchant_id`` (nullable): the merchant that owns an order. Existing
  orders get NULL, so they are visible to staff keys only (merchant keys see
  orders created with them).
* ``orders.idempotency_key`` widened from 255 to 400 characters: keys of
  scoped principals are stored as ``<scope>|<key>``. Existing values (staff
  namespace) are unchanged, so retries that span the upgrade still replay.
* ``order_events.actor_principal`` (nullable): which key made an API change.

Operational notes
-----------------
* PostgreSQL: adding nullable columns without a default and widening a
  ``varchar`` are catalogue-only changes (no table rewrite). DDL runs with
  ``lock_timeout = 5s``; the merchant index is built ``CONCURRENTLY``.
* Downgrade drops the new tables and columns (keys and audit log are lost:
  back them up first) and refuses to narrow ``idempotency_key`` while any
  stored key is longer than 255 characters.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.DateTime(timezone=True)
_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _is_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    pg = _is_postgres()
    if pg:
        op.execute(sa.text("SET lock_timeout = '5s'"))

    with op.batch_alter_table("orders") as batch:
        batch.add_column(sa.Column("merchant_id", sa.String(length=64), nullable=True))
        batch.alter_column(
            "idempotency_key",
            existing_type=sa.String(length=255),
            type_=sa.String(length=400),
            existing_nullable=True,
        )
    with op.batch_alter_table("order_events") as batch:
        batch.add_column(sa.Column("actor_principal", sa.String(length=64), nullable=True))

    op.create_table(
        "api_keys",
        sa.Column("key_id", sa.String(length=32), nullable=False),
        sa.Column("secret_hash", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("subject_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=True),
        sa.Column("expires_at", _TS, nullable=True),
        sa.Column("revoked_at", _TS, nullable=True),
        sa.Column("last_used_at", _TS, nullable=True),
        sa.PrimaryKeyConstraint("key_id"),
    )
    op.create_index("ix_api_keys_role_subject", "api_keys", ["role", "subject_id"])
    op.create_table(
        "audit_log",
        sa.Column("id", _ID, autoincrement=True, nullable=False),
        sa.Column("occurred_at", _TS, nullable=False),
        sa.Column("actor_principal", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target", sa.String(length=64), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_log_occurred", "audit_log", ["occurred_at"])

    if pg:
        with op.get_context().autocommit_block():
            # Re-runnable: an interrupted CONCURRENTLY build leaves an INVALID index.
            valid = (
                op.get_bind()
                .execute(
                    sa.text(
                        "SELECT i.indisvalid FROM pg_class c"
                        " JOIN pg_index i ON i.indexrelid = c.oid"
                        " WHERE c.relname = 'ix_orders_merchant_created'"
                    )
                )
                .scalar()
            )
            if valid is False:
                op.execute(sa.text("DROP INDEX CONCURRENTLY ix_orders_merchant_created"))
            if valid is not True:
                op.execute(
                    sa.text(
                        "CREATE INDEX CONCURRENTLY ix_orders_merchant_created"
                        ' ON orders ("merchant_id", "created_at", "id")'
                    )
                )
    else:
        op.create_index("ix_orders_merchant_created", "orders", ["merchant_id", "created_at", "id"])


def downgrade() -> None:
    too_long = (
        op.get_bind()
        .execute(sa.text("SELECT count(*) FROM orders WHERE length(idempotency_key) > 255"))
        .scalar()
    )
    if too_long:
        raise RuntimeError(
            f"{too_long} orders have idempotency keys longer than 255 characters "
            "(merchant-scoped keys); clear or shorten them before downgrading"
        )
    op.drop_index("ix_orders_merchant_created", table_name="orders")
    op.drop_index("ix_audit_log_occurred", table_name="audit_log")
    op.drop_table("audit_log")
    op.drop_index("ix_api_keys_role_subject", table_name="api_keys")
    op.drop_table("api_keys")
    with op.batch_alter_table("order_events") as batch:
        batch.drop_column("actor_principal")
    with op.batch_alter_table("orders") as batch:
        batch.alter_column(
            "idempotency_key",
            existing_type=sa.String(length=400),
            type_=sa.String(length=255),
            existing_nullable=True,
        )
        batch.drop_column("merchant_id")
