"""Authorization: what each role may do. One place, used by every route.

* ``admin``: everything, including API keys.
* ``dispatcher``: all couriers (register, update, take offline), all orders
  (create, cancel, advance), all events.
* ``merchant``: no couriers (so no courier locations); creates orders, reads
  and cancels its own, receives its own orders' events.
* ``courier``: itself (read, location, availability); reads the orders it
  carries and picks up / delivers them; receives their events, including the
  one that takes an order away from it.

Reads of something outside the caller's scope answer 404, not 403, so ids
can't be probed. List endpoints scope in the query itself.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement

from app.auth import Principal
from app.models import Order
from app.state_machine import OrderStatus

COURIER_TARGETS = frozenset({OrderStatus.PICKED_UP, OrderStatus.DELIVERED})
MERCHANT_TARGETS = frozenset({OrderStatus.CANCELLED})


def forbidden(detail: str = "not allowed for this API key") -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def require_staff(p: Principal) -> None:
    if not p.is_staff:
        raise forbidden()


def require_admin(p: Principal) -> None:
    if p.role != "admin":
        raise forbidden()


def can_see_courier(p: Principal, courier_id: str) -> bool:
    return p.is_staff or (p.role == "courier" and p.subject_id == courier_id)


def can_see_order(p: Principal, order: Order) -> bool:
    if p.is_staff:
        return True
    if p.role == "merchant":
        return order.merchant_id is not None and order.merchant_id == p.subject_id
    if p.role == "courier":
        return order.courier_id is not None and order.courier_id == p.subject_id
    return False


def order_scope(p: Principal) -> list[ColumnElement[bool]]:
    """WHERE conditions limiting an order query to what ``p`` may see."""
    if p.is_staff:
        return []
    if p.role == "merchant":
        return [Order.merchant_id == p.subject_id]
    if p.role == "courier":
        return [Order.courier_id == p.subject_id]
    return [Order.id.is_(None)]  # unknown role: nothing


def check_order_transition(p: Principal, order: Order, target: OrderStatus) -> None:
    """Raise unless ``p`` may move ``order`` to ``target`` (visibility checked first)."""
    if p.is_staff:
        return
    if p.role == "courier" and target in COURIER_TARGETS:
        return
    if p.role == "merchant" and target in MERCHANT_TARGETS:
        return
    raise forbidden(f"a {p.role} key may not set status {target.value!r}")


class EventFilter:
    """Which live/replayed events one WebSocket subscriber may receive.

    A courier receives events for orders assigned to it, and the event that
    takes one away (re-queued, reassigned), so its app learns the order is
    gone. ``active_orders`` seeds the orders it holds at connect time.
    """

    def __init__(self, p: Principal, active_orders: set[str] | None = None) -> None:
        self.p = p
        self.orders = set(active_orders or ())

    def allows(self, ev: dict[str, Any]) -> bool:
        p = self.p
        if p.is_staff:
            return True
        if p.role == "merchant":
            return ev.get("merchant_id") is not None and ev.get("merchant_id") == p.subject_id
        if p.role == "courier":
            oid = ev.get("order_id")
            if ev.get("courier_id") == p.subject_id:
                self.orders.add(str(oid))
                return True
            if oid in self.orders:
                self.orders.discard(str(oid))
                return True
        return False
