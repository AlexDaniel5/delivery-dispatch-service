"""Prometheus metrics.

``orders_by_status`` used to be recomputed with a ``GROUP BY`` over the whole
``orders`` table after *every* state change (~77 ms at 1M rows on PostgreSQL,
on the request path, per process). It is now computed once per scrape by a
collector, and only for active states, which the partial index
``ix_orders_dispatchable_created`` / ``uq_orders_active_courier`` keep cheap.
Terminal outcomes are counted by ``order_transitions_total{to_status=...}``.

Counters are per process. Behind a load balancer, scrape each process (or run
one worker per pod) and aggregate with ``sum()`` -- see the roadmap (P2-7).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Histogram
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from app.state_machine import TERMINAL_STATES, OrderStatus

logger = logging.getLogger("metrics")

# A dedicated registry keeps metrics isolated and resettable in tests.
registry = CollectorRegistry()

dispatch_latency_seconds = Histogram(
    "dispatch_latency_seconds",
    "Time spent in one dispatch pass (planning and applying assignments).",
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
    registry=registry,
)

orders_created_total = Counter(
    "orders_created_total",
    "Total number of orders created.",
    registry=registry,
)

assignments_total = Counter(
    "assignments_total",
    "Total number of successful courier assignments.",
    registry=registry,
)

order_transitions_total = Counter(
    "order_transitions_total",
    "Order state changes, by the state entered.",
    labelnames=("to_status",),
    registry=registry,
)

deliveries_total = Counter(
    "deliveries_total",
    "Delivered orders, by punctuality against deliver_by (no_promise: none set).",
    labelnames=("outcome",),
    registry=registry,
)

delivery_duration_seconds = Histogram(
    "delivery_duration_seconds",
    "Click-to-door time of delivered orders (created_at to delivered_at).",
    buckets=(300, 600, 900, 1200, 1500, 1800, 2400, 3000, 3600, 5400, 7200, 14400),
    registry=registry,
)

assignment_wait_seconds = Histogram(
    "assignment_wait_seconds",
    "Time from order creation to (each) courier assignment.",
    buckets=(1, 5, 15, 30, 60, 120, 300, 600, 900, 1200, 1800, 3600),
    registry=registry,
)

integrity_repairs_total = Counter(
    "integrity_repairs_total",
    "Invariant violations found by the integrity sweep, by kind. Should stay at 0.",
    labelnames=("kind",),
    registry=registry,
)

ACTIVE_GAUGE_STATES = tuple(s for s in OrderStatus if s not in TERMINAL_STATES)


class OrdersByStatusCollector(Collector):
    """Scrape-time gauge of non-terminal orders per status."""

    def __init__(self, count_by_status: Callable[[], dict[OrderStatus, int]]) -> None:
        self._count = count_by_status

    def collect(self) -> Iterator[Any]:
        gauge = GaugeMetricFamily(
            "orders_by_status",
            "Current number of non-terminal orders in each status.",
            labels=["status"],
        )
        up = GaugeMetricFamily(
            "orders_by_status_scrape_success",
            "1 if orders_by_status could be read from the database.",
        )
        try:
            counts = self._count()
        except Exception:
            logger.warning("could not read order counts for /metrics", exc_info=True)
            up.add_metric([], 0)
            yield up
            return
        for status in ACTIVE_GAUGE_STATES:
            gauge.add_metric([status.value], counts.get(status, 0))
        up.add_metric([], 1)
        yield gauge
        yield up


_collector: OrdersByStatusCollector | None = None


def install_orders_by_status(count_by_status: Callable[[], dict[OrderStatus, int]]) -> None:
    """Register (or replace) the scrape-time ``orders_by_status`` collector."""
    global _collector
    if _collector is not None:
        registry.unregister(_collector)
    _collector = OrdersByStatusCollector(count_by_status)
    registry.register(_collector)
