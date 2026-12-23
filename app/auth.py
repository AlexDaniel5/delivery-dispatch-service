"""Authentication: who is calling.

Every data request resolves to a :class:`Principal` -- an id (for audit), a
role, and for scoped roles the courier or merchant it acts as. What each role
may do is decided in :mod:`app.authz`.

Keys
----
* **Database keys** (``api_keys`` table): ``dds_<key_id>_<secret>``. Only an
  HMAC-SHA256 of the secret is stored (keyed with ``DISPATCH_API_KEY_PEPPER``).
  Roles ``admin``, ``dispatcher``, ``merchant`` (one merchant) or ``courier``
  (one courier). They can expire and be revoked; several can be active per
  principal, so keys rotate without downtime. Issue them with ``python -m
  app.keys`` or ``POST /admin/api-keys``.
* **Bootstrap keys** (``DISPATCH_API_KEYS``): each acts as ``admin``, as every
  key did before roles existed, so existing deployments keep working. Use them
  to issue scoped keys, then keep them for operators only.

Before roles, any key could read every courier's live location and every
customer address, take other couriers offline (and receive their orders),
cancel any order and replay another client's idempotency key
(``tools/audit/events/FINDINGS.md`` section 3).

When no key is configured and ``DISPATCH_REQUIRE_AUTH`` is off, requests
without a key run as an ``anonymous`` admin. That is only allowed with
``DISPATCH_ENVIRONMENT=development``; production refuses to start. A
database-format key is checked even then, so scoping can be tried locally.
``/``, ``/health``, ``/ready`` and ``/metrics`` need no key; keep ``/metrics``
on an internal network.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime

import anyio
from fastapi import Depends, Header, HTTPException, WebSocket, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal, get_session
from app.events import PRINCIPAL_KEY
from app.models import ApiKey, utcnow

ROLES = ("admin", "dispatcher", "merchant", "courier")
STAFF_ROLES = frozenset({"admin", "dispatcher"})
SCOPED_ROLES = frozenset({"merchant", "courier"})
KEY_PREFIX = "dds_"


@dataclass(frozen=True)
class Principal:
    id: str  # "key:<key_id>", "env:<fingerprint>" or "anonymous"
    role: str
    subject_id: str | None = None  # courier or merchant id for scoped roles

    @property
    def is_staff(self) -> bool:
        return self.role in STAFF_ROLES

    @property
    def idempotency_scope(self) -> str | None:
        """Namespace for Idempotency-Key. Staff share the legacy namespace."""
        return f"{self.role}:{self.subject_id}" if self.role in SCOPED_ROLES else None


ANONYMOUS = Principal("anonymous", "admin")


# -- key material -----------------------------------------------------------------


def hash_secret(secret: str) -> str:
    pepper = get_settings().api_key_pepper.encode()
    return hmac.new(pepper, secret.encode(), hashlib.sha256).hexdigest()


def generate_key() -> tuple[str, str, str]:
    """Return ``(key_id, secret, token)``; only the token is shown to the user."""
    key_id = secrets.token_hex(8)
    secret = secrets.token_urlsafe(32)
    return key_id, secret, f"{KEY_PREFIX}{key_id}_{secret}"


def parse_token(token: str) -> tuple[str, str] | None:
    if not token.startswith(KEY_PREFIX):
        return None
    parts = token[len(KEY_PREFIX) :].split("_", 1)  # key_id is hex: no "_"
    if len(parts) != 2 or not parts[0] or not parts[1] or len(parts[0]) > 32:
        return None
    return parts[0], parts[1]


def env_fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:12]


# -- database key cache -----------------------------------------------------------


@dataclass(frozen=True)
class _KeyRecord:
    secret_hash: str
    role: str
    subject_id: str | None
    expires_at: datetime | None
    revoked_at: datetime | None


_cache: dict[str, tuple[float, _KeyRecord | None]] = {}
_cache_lock = threading.Lock()


def invalidate_key(key_id: str | None = None) -> None:
    """Drop cached key state (one key, or all) in this process."""
    with _cache_lock:
        if key_id is None:
            _cache.clear()
        else:
            _cache.pop(key_id, None)


def _load_key(key_id: str) -> _KeyRecord | None:
    with SessionLocal() as session:
        row = session.get(ApiKey, key_id)
        if row is None:
            return None
        record = _KeyRecord(
            row.secret_hash, row.role, row.subject_id, row.expires_at, row.revoked_at
        )
        # last_used_at is refreshed at most once per cache period per process.
        row.last_used_at = utcnow()
        try:
            session.commit()
        except Exception:  # best effort: never fail a request over bookkeeping
            session.rollback()
        return record


def _lookup(key_id: str) -> _KeyRecord | None:
    ttl = get_settings().api_key_cache_seconds
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key_id)
    if hit is not None and now - hit[0] < ttl:
        return hit[1]
    record = _load_key(key_id)
    with _cache_lock:
        _cache[key_id] = (now, record)
    return record


# -- resolution -------------------------------------------------------------------


def resolve(candidate: str | None) -> Principal | None:
    """The principal for an ``X-API-Key`` value, or None if it is not accepted."""
    settings = get_settings()
    if candidate:
        parsed = parse_token(candidate)
        if parsed is not None:
            key_id, secret = parsed
            record = _lookup(key_id)
            offered = hash_secret(secret)
            if record is None or not hmac.compare_digest(offered, record.secret_hash):
                return None
            now = utcnow()
            if record.revoked_at is not None and record.revoked_at <= now:
                return None
            if record.expires_at is not None and record.expires_at <= now:
                return None
            return Principal(f"key:{key_id}", record.role, record.subject_id)
        # Compare against every bootstrap key so timing doesn't reveal which matched.
        matched: str | None = None
        for key in settings.api_key_set:
            if hmac.compare_digest(candidate.encode(), key.encode()):
                matched = key
        if matched is not None:
            return Principal(f"env:{env_fingerprint(matched)}", "admin")
    return None if settings.auth_enabled else ANONYMOUS


def get_principal(
    x_api_key: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> Principal:
    """FastAPI dependency: the authenticated caller (401/403 otherwise).

    Also tags the request's session, so events it writes record the caller.
    """
    principal = resolve(x_api_key)
    if principal is None:
        if x_api_key is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="missing API key",
                headers={"WWW-Authenticate": "X-API-Key"},
            )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid API key")
    session.info[PRINCIPAL_KEY] = principal.id
    return principal


async def websocket_principal(websocket: WebSocket) -> Principal | None:
    """Authenticate a WebSocket handshake (API key and Origin).

    Browsers can't set custom headers on WebSockets, so the key may also be sent
    as the ``api_key`` query parameter (keep such URLs out of logs; the access
    log records the path only). When ``DISPATCH_WS_ALLOWED_ORIGINS`` is set, a
    browser ``Origin`` outside it is rejected, so a web page an operator happens
    to visit can't subscribe on their behalf (D33).
    """
    origin = websocket.headers.get("origin")
    allowed = get_settings().ws_origin_set
    if origin is not None and allowed and origin not in allowed:
        return None
    key = websocket.headers.get("x-api-key") or websocket.query_params.get("api_key")
    return await anyio.to_thread.run_sync(resolve, key)


def websocket_key(websocket: WebSocket) -> str | None:
    return websocket.headers.get("x-api-key") or websocket.query_params.get("api_key")
