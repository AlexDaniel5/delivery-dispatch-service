"""API-key authentication.

When keys are configured (``DISPATCH_API_KEYS``) **every** data endpoint requires
a valid ``X-API-Key`` -- reads included. Reads used to stay open even with keys
configured, exposing customer drop-off points and every courier's live location
to anyone (audit finding D31). Only ``/``, ``/health``, ``/ready`` and
``/metrics`` stay unauthenticated; keep ``/metrics`` on an internal network.

With no keys configured, everything is open. That is only allowed with
``DISPATCH_ENVIRONMENT=development`` (the default); production refuses to start
without keys, and a key list that is set but unusable is a startup error.
"""

from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, WebSocket, status

from app.config import get_settings


def key_is_valid(candidate: str | None) -> bool:
    """True if auth is disabled, or ``candidate`` is a configured key."""
    settings = get_settings()
    if not settings.auth_enabled:
        return True
    if not candidate:
        return False
    # Compare against every key so timing doesn't depend on which one matched.
    matched = False
    for key in settings.api_key_set:
        matched |= hmac.compare_digest(candidate.encode(), key.encode())
    return matched


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """FastAPI dependency enforcing a valid ``X-API-Key`` when auth is enabled."""
    if not get_settings().auth_enabled:
        return
    if x_api_key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing API key",
            headers={"WWW-Authenticate": "X-API-Key"},
        )
    if not key_is_valid(x_api_key):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid API key")


def websocket_is_authorized(websocket: WebSocket) -> bool:
    """Check API key and Origin for a WebSocket handshake.

    Browsers can't set custom headers on WebSockets, so the key may also be sent
    as the ``api_key`` query parameter (keep such URLs out of logs; the access
    log records the path only). When ``DISPATCH_WS_ALLOWED_ORIGINS`` is set, a
    browser ``Origin`` outside it is rejected, so a web page an operator happens
    to visit can't subscribe on their behalf (D33).
    """
    settings = get_settings()
    origin = websocket.headers.get("origin")
    allowed = settings.ws_origin_set
    if origin is not None and allowed and origin not in allowed:
        return False
    key = websocket.headers.get("x-api-key") or websocket.query_params.get("api_key")
    return key_is_valid(key)
