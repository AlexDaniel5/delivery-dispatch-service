"""Pydantic request/response schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Generic, Literal, TypeVar

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.state_machine import CLIENT_REQUESTABLE_TARGETS, CourierStatus, OrderStatus

T = TypeVar("T")


class CourierCreate(BaseModel):
    """Payload for registering a courier."""

    name: str = Field(min_length=1, max_length=255)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    # Shift end: no pickup is planned after it (``planned`` policy).
    available_until: AwareDatetime | None = None


class CourierRead(BaseModel):
    """Courier representation returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    lat: float
    lon: float
    status: CourierStatus
    current_order_id: str | None
    available_until: datetime | None = None


class CourierUpdate(BaseModel):
    """Partial update for a courier's location and/or availability.

    ``available_until`` (shift end) may be set, or cleared with ``null``.
    """

    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    status: CourierStatus | None = None
    available_until: AwareDatetime | None = None

    @field_validator("status")
    @classmethod
    def _status_is_manually_settable(cls, value: CourierStatus | None) -> CourierStatus | None:
        if value is not None and value not in (
            CourierStatus.AVAILABLE,
            CourierStatus.OFFLINE,
        ):
            raise ValueError("status may only be set to 'available' or 'offline'")
        return value

    @model_validator(mode="after")
    def _location_is_a_point(self) -> CourierUpdate:
        # Updating only one coordinate would store a point the courier never
        # occupied (audit finding D39).
        if (self.lat is None) != (self.lon is None):
            raise ValueError("lat and lon must be provided together")
        return self


class OrderCreate(BaseModel):
    """Payload for creating an order."""

    pickup_lat: float = Field(ge=-90, le=90)
    pickup_lon: float = Field(ge=-180, le=180)
    dropoff_lat: float = Field(ge=-90, le=90)
    dropoff_lon: float = Field(ge=-180, le=180)
    # Owner of the order. Set by staff keys; a merchant key always creates
    # orders for its own merchant (a different value is rejected).
    merchant_id: str | None = Field(default=None, min_length=1, max_length=64)

    # -- timing (all optional; see README "Order timing") ------------------
    # Earliest pickup, absolute or relative to creation (food: preparation
    # time; parcel: pickup window opening). Omitted: ready now.
    ready_at: AwareDatetime | None = None
    prep_minutes: float | None = Field(default=None, ge=0, le=24 * 60)
    # Promised delivery, absolute or relative to creation. Omitted: the
    # server default (DISPATCH_DEFAULT_DELIVERY_MINUTES), else no promise.
    deliver_by: AwareDatetime | None = None
    deliver_within_minutes: float | None = Field(default=None, gt=0, le=14 * 24 * 60)
    priority: Literal["normal", "high"] = "normal"

    @model_validator(mode="after")
    def _timing_is_consistent(self) -> OrderCreate:
        if self.ready_at is not None and self.prep_minutes is not None:
            raise ValueError("give ready_at or prep_minutes, not both")
        if self.deliver_by is not None and self.deliver_within_minutes is not None:
            raise ValueError("give deliver_by or deliver_within_minutes, not both")
        if (
            self.ready_at is not None
            and self.deliver_by is not None
            and self.deliver_by <= self.ready_at
        ):
            raise ValueError("deliver_by must be after ready_at")
        if (
            self.prep_minutes is not None
            and self.deliver_within_minutes is not None
            and self.deliver_within_minutes <= self.prep_minutes
        ):
            raise ValueError("deliver_within_minutes must exceed prep_minutes")
        return self


PRIORITY_NAMES = ("normal", "high")


class OrderTimingUpdate(BaseModel):
    """Revise an order's timing before pickup (merchant or staff).

    ``ready: true`` means "ready now" (sets ``ready_at`` to the server time).
    """

    ready_at: AwareDatetime | None = None
    ready: bool | None = None
    deliver_by: AwareDatetime | None = None
    priority: Literal["normal", "high"] | None = None

    @model_validator(mode="after")
    def _one_ready_signal(self) -> OrderTimingUpdate:
        if self.ready and self.ready_at is not None:
            raise ValueError("give ready_at or ready, not both")
        if self.ready is False:
            raise ValueError("ready may only be true; send ready_at for a new estimate")
        if not self.model_fields_set:
            raise ValueError("nothing to update")
        return self


class OrderRead(BaseModel):
    """Order representation returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    status: OrderStatus
    pickup_lat: float
    pickup_lon: float
    dropoff_lat: float
    dropoff_lon: float
    courier_id: str | None
    merchant_id: str | None = None
    distance_km: float | None
    eta_minutes: float | None
    created_at: datetime
    updated_at: datetime
    ready_at: datetime | None = None
    deliver_by: datetime | None = None
    priority: Literal["normal", "high"] = "normal"
    assigned_at: datetime | None = None
    picked_up_at: datetime | None = None
    delivered_at: datetime | None = None
    estimated_delivery_at: datetime | None = None

    @field_validator("priority", mode="before")
    @classmethod
    def _priority_name(cls, value: object) -> object:
        if isinstance(value, int):
            return PRIORITY_NAMES[min(max(value, 0), len(PRIORITY_NAMES) - 1)]
        return value


class OrderStatusUpdate(BaseModel):
    """Payload to drive an order to a new status.

    Only ``picked_up``, ``delivered`` and ``cancelled`` may be requested;
    ``pending``/``queued``/``assigned`` belong to the dispatcher.
    """

    status: OrderStatus

    @field_validator("status")
    @classmethod
    def _client_requestable(cls, value: OrderStatus) -> OrderStatus:
        if value not in CLIENT_REQUESTABLE_TARGETS:
            allowed = ", ".join(sorted(s.value for s in CLIENT_REQUESTABLE_TARGETS))
            raise ValueError(f"status {value.value!r} is set by the dispatcher; allowed: {allowed}")
        return value


class OrderEventRead(BaseModel):
    """One entry of an order's history."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: str
    type: str
    from_status: str | None
    to_status: str
    courier_id: str | None
    actor: str
    actor_principal: str | None = None
    reason: str | None
    occurred_at: datetime


class Page(BaseModel, Generic[T]):
    """A paginated list response."""

    items: list[T]
    # Exact count of matching rows; null when ``include_total=false`` (the
    # count costs 100-200 ms at millions of rows, tools/audit/scale).
    total: int | None
    limit: int
    offset: int
    # Pass as ``cursor`` to get the next page by keyset (constant cost at any
    # depth, unlike ``offset``); null on the last page.
    next_cursor: str | None = None


class ApiKeyCreate(BaseModel):
    """Request a database API key (admin only)."""

    name: str = Field(min_length=1, max_length=255)
    role: Literal["admin", "dispatcher", "merchant", "courier"]
    subject_id: str | None = Field(default=None, min_length=1, max_length=64)
    expires_in_days: float | None = Field(default=None, gt=0, le=3650)


class ApiKeyRead(BaseModel):
    """A database API key, without its secret."""

    model_config = ConfigDict(from_attributes=True)

    key_id: str
    name: str
    role: str
    subject_id: str | None
    created_at: datetime
    created_by: str | None
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None


class ApiKeyIssued(ApiKeyRead):
    """A newly issued key. ``token`` is shown once and never stored."""

    token: str
