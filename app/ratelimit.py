"""Per-principal rate limits (token buckets) and WebSocket connection caps.

Measured without limits (tools/audit/events/FINDINGS.md section 5):
* one key's order flood got no 429 and raised another key's p50 from 17 ms
  to 506 ms;
* one key opened 1000 WebSockets.

Scope and limits:
* Limits apply to the scoped roles (``merchant``, ``courier``). Staff keys
  (``admin``, ``dispatcher`` and bootstrap keys) are not limited, so existing
  integrations behave as before. Set a rate to 0 to disable that limit.
* Buckets are per worker process. With N workers a principal can get up to N
  times the configured rate; a shared limiter (gateway, Redis) is the
  multi-replica answer (PHASE2_ROADMAP.md).
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict

from fastapi import HTTPException, status

from app.auth import Principal
from app.config import get_settings

_MAX_BUCKETS = 100_000  # LRU bound on memory


class _Buckets:
    def __init__(self) -> None:
        self._state: OrderedDict[tuple[str, str], tuple[float, float]] = OrderedDict()
        self._lock = threading.Lock()

    def take(self, key: tuple[str, str], rate: float, burst: float) -> float:
        """Take one token; return 0 if allowed, else seconds until one is free."""
        now = time.monotonic()
        with self._lock:
            tokens, last = self._state.pop(key, (burst, now))
            tokens = min(burst, tokens + (now - last) * rate)
            if tokens >= 1:
                self._state[key] = (tokens - 1, now)
                wait = 0.0
            else:
                self._state[key] = (tokens, now)
                wait = (1 - tokens) / rate
            while len(self._state) > _MAX_BUCKETS:
                self._state.popitem(last=False)
        return wait

    def clear(self) -> None:
        with self._lock:
            self._state.clear()


_buckets = _Buckets()


def _limits(action: str) -> tuple[float, float]:
    s = get_settings()
    return {
        "create_order": (s.rate_orders_per_s, s.rate_orders_burst),
        "courier_update": (s.rate_courier_updates_per_s, s.rate_courier_updates_burst),
        "status": (s.rate_status_per_s, s.rate_status_burst),
        "read": (s.rate_reads_per_s, s.rate_reads_burst),
    }[action]


def check(principal: Principal, action: str) -> None:
    """Raise 429 (with Retry-After) if ``principal`` is over its ``action`` rate."""
    if principal.is_staff or principal.role not in ("merchant", "courier"):
        return
    rate, burst = _limits(action)
    if rate <= 0:
        return
    wait = _buckets.take((principal.id, action), rate, max(burst, 1.0))
    if wait > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"rate limit exceeded for {action}",
            headers={"Retry-After": str(max(1, math.ceil(wait)))},
        )


class _Connections:
    def __init__(self) -> None:
        self._open: dict[str, int] = {}
        self._lock = threading.Lock()

    def acquire(self, principal: Principal) -> bool:
        cap = get_settings().ws_max_connections_per_key
        if principal.is_staff or cap <= 0:
            return True
        with self._lock:
            n = self._open.get(principal.id, 0)
            if n >= cap:
                return False
            self._open[principal.id] = n + 1
            return True

    def release(self, principal: Principal) -> None:
        if principal.is_staff:
            return
        with self._lock:
            n = self._open.get(principal.id, 0) - 1
            if n <= 0:
                self._open.pop(principal.id, None)
            else:
                self._open[principal.id] = n


ws_connections = _Connections()


def reset() -> None:
    """Forget all buckets and counters (tests)."""
    _buckets.clear()
    with ws_connections._lock:
        ws_connections._open.clear()
