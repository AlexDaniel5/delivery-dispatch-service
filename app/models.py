"""SQLAlchemy ORM models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Generic, TypeVar

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    Dialect,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    TypeDecorator,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.state_machine import ACTIVE_STATES, CourierStatus, OrderStatus

E = TypeVar("E", OrderStatus, CourierStatus)


class _StrEnumType(TypeDecorator[E], Generic[E]):
    """Persist a str-based ``Enum`` by value and restore it as the enum member."""

    impl = String(32)
    cache_ok = True

    def __init__(self, enum_cls: type[E]) -> None:
        self._enum_cls: type[E] = enum_cls
        super().__init__()

    def process_bind_param(self, value: E | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return str(self._enum_cls(value).value)

    def process_result_value(self, value: str | None, dialect: Dialect) -> E | None:
        if value is None:
            return None
        return self._enum_cls(value)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware datetime that always round-trips as UTC.

    SQLite drops tzinfo and PostgreSQL returns values in the *session* time zone,
    so the API used to emit naive timestamps on SQLite and server-dependent
    offsets on PostgreSQL (D12, D43). Values are normalised to UTC both ways.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime; use timezone-aware UTC values")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:  # SQLite
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)


# Integer on SQLite so the column is a ROWID alias and autoincrements.
_EventId = BigInteger().with_variant(Integer(), "sqlite")

_ACTIVE_SQL = "status IN (" + ", ".join(f"'{s.value}'" for s in sorted(ACTIVE_STATES)) + ")"


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


class Courier(Base):
    """A courier that can be assigned orders."""

    __tablename__ = "couriers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    status: Mapped[CourierStatus] = mapped_column(
        _StrEnumType(CourierStatus), default=CourierStatus.AVAILABLE
    )
    current_order_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # When lat/lon were last reported. Used to avoid dispatching to couriers whose
    # position is stale (see Settings.courier_location_max_age_seconds).
    location_updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # End of the courier's declared availability (shift end). The planner
    # won't plan a pickup after it. NULL: open-ended.
    available_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow, nullable=True
    )

    __table_args__ = (
        Index("ix_couriers_status_created", "status", "created_at", "id"),
        # Spatial prefilter for candidate search among available couriers.
        Index(
            "ix_couriers_available_lat_lon",
            "lat",
            "lon",
            postgresql_where=text("status = 'available'"),
            sqlite_where=text("status = 'available'"),
        ),
        # The same for busy couriers: the ``planned`` policy waits for nearby
        # busy couriers (migration 0004).
        Index(
            "ix_couriers_busy_lat_lon",
            "lat",
            "lon",
            postgresql_where=text("status = 'busy'"),
            sqlite_where=text("status = 'busy'"),
        ),
    )


class Order(Base):
    """A delivery order and its dispatch state."""

    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # Status lookups use ix_orders_status_created (status, created_at, id); the
    # former single-column ix_orders_status was redundant (dropped in 0002).
    status: Mapped[OrderStatus] = mapped_column(
        _StrEnumType(OrderStatus), default=OrderStatus.PENDING
    )

    pickup_lat: Mapped[float] = mapped_column(Float)
    pickup_lon: Mapped[float] = mapped_column(Float)
    dropoff_lat: Mapped[float] = mapped_column(Float)
    dropoff_lon: Mapped[float] = mapped_column(Float)

    # Kept after delivery/cancellation so history shows who handled the order.
    courier_id: Mapped[str | None] = mapped_column(ForeignKey("couriers.id"), nullable=True)

    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    eta_minutes: Mapped[float | None] = mapped_column(Float, nullable=True)

    # "<key>" for staff keys (one shared namespace, as before) or
    # "<scope>|<key>" for a scoped principal (e.g. "merchant:m1|abc"), so one
    # tenant can't replay -- or probe for -- another's key. Never returned.
    idempotency_key: Mapped[str | None] = mapped_column(String(400), unique=True, nullable=True)
    # The merchant that owns the order (merchant-scoped keys see only theirs).
    merchant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # -- timing (migration 0004) -------------------------------------------
    # Earliest pickup: food is ready / parcel pickup window opens. NULL means
    # ready at creation. A courier arriving earlier waits.
    ready_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # Promised latest delivery. NULL: no promise (the planner still minimises
    # click-to-door time, it just can't be "late").
    deliver_by: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # 0 normal, 1 high: a high-priority order's lateness weighs more.
    priority: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Actual times, denormalised from order_events for lateness queries.
    assigned_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    picked_up_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # Predicted delivery time from the last plan or assignment.
    estimated_delivery_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # ``planned`` policy: the courier this waiting order is tentatively planned
    # on (re-planned every pass; advisory, never a claim on the courier).
    planned_courier_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # Queue scan: oldest dispatchable orders first.
        Index(
            "ix_orders_dispatchable_created",
            "created_at",
            "id",
            postgresql_where=text("status IN ('pending', 'queued')"),
            sqlite_where=text("status IN ('pending', 'queued')"),
        ),
        # Tentative plans of a courier (planned policy).
        Index(
            "ix_orders_planned_courier",
            "planned_courier_id",
            postgresql_where=text(
                "status IN ('pending', 'queued') AND planned_courier_id IS NOT NULL"
            ),
            sqlite_where=text("status IN ('pending', 'queued') AND planned_courier_id IS NOT NULL"),
        ),
        # Local dispatch passes: waiting orders near a courier that became free.
        Index(
            "ix_orders_dispatchable_pickup",
            "pickup_lat",
            "pickup_lon",
            postgresql_where=text("status IN ('pending', 'queued')"),
            sqlite_where=text("status IN ('pending', 'queued')"),
        ),
        # Database-enforced invariant: a courier holds at most one active order.
        Index(
            "uq_orders_active_courier",
            "courier_id",
            unique=True,
            postgresql_where=text(_ACTIVE_SQL),
            sqlite_where=text(_ACTIVE_SQL),
        ),
        Index("ix_orders_courier_created", "courier_id", "created_at", "id"),
        Index("ix_orders_status_created", "status", "created_at", "id"),
        Index("ix_orders_created_id", "created_at", "id"),
        Index("ix_orders_merchant_created", "merchant_id", "created_at", "id"),
    )


class OrderEvent(Base):
    """Append-only history of order state changes.

    Written in the same transaction as the change it records, so history and
    state can't disagree. The integer id is the event sequence number used by
    WebSocket clients to resume (``/ws/orders?since=<id>``).
    """

    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(_EventId, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    type: Mapped[str] = mapped_column(String(32))
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str] = mapped_column(String(32))
    courier_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # Who caused it: "api", "dispatcher", "sweep".
    actor: Mapped[str] = mapped_column(String(32))
    # The authenticated principal behind an API-initiated change ("key:<id>",
    # "env:<fingerprint>", "anonymous"); NULL for the dispatcher and sweep.
    actor_principal: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class ApiKey(Base):
    """A database-managed API key: ``dds_<key_id>_<secret>``.

    Only an HMAC of the secret is stored. A principal may hold several active
    keys at once, so a key can be rotated without downtime (create the new one,
    deploy it, revoke the old one).
    """

    __tablename__ = "api_keys"

    key_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    secret_hash: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32))  # admin | dispatcher | merchant | courier
    # The courier or merchant the key acts as (NULL for staff roles).
    subject_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    __table_args__ = (Index("ix_api_keys_role_subject", "role", "subject_id"),)


class AuditLog(Base):
    """Administrative actions (key issued, key revoked, ...): who, what, when."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(_EventId, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    actor_principal: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    __table_args__ = (Index("ix_audit_log_occurred", "occurred_at"),)
