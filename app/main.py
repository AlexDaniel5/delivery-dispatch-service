"""FastAPI application wiring: routes, middleware, WebSocket, background tasks."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import hmac
import math
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any, TypeVar

import anyio
from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import func, select, tuple_
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect, WebSocketState

from app import __version__, authz, keys, ratelimit
from app.auth import Principal, get_principal, resolve, websocket_key, websocket_principal
from app.authz import EventFilter
from app.config import get_settings
from app.database import SessionLocal, get_engine, get_session, init_db, libpq_conninfo, ping
from app.dispatch import (
    KEEP,
    ConcurrentUpdateError,
    CourierBusyError,
    CourierNotFoundError,
    DispatchService,
    IdempotencyKeyReuseError,
    InvalidTimingError,
    LocationWhileOfflineError,
    OrderNotFoundError,
    event_message,
    get_order_or_raise,
)
from app.events import PostgresEventListener, event_bus, is_control
from app.geo import haversine_km
from app.logging_config import configure_logging, get_logger, request_id_var
from app.metrics import ACTIVE_GAUGE_STATES, install_orders_by_status, registry
from app.models import ApiKey, Courier, Order, OrderEvent, utcnow
from app.schemas import (
    PRIORITY_NAMES,
    ApiKeyCreate,
    ApiKeyIssued,
    ApiKeyRead,
    CourierCreate,
    CourierRead,
    CourierUpdate,
    OrderCreate,
    OrderEventRead,
    OrderRead,
    OrderStatusUpdate,
    OrderTimingUpdate,
    Page,
)
from app.state_machine import ACTIVE_STATES, CourierStatus, InvalidTransitionError, OrderStatus

logger = get_logger("api")

MAX_REQUEST_ID_LENGTH = 128
MAX_OFFSET = 1_000_000
WS_REPLAY_BATCH = 500


def get_dispatch() -> DispatchService:
    """FastAPI dependency returning a dispatch service."""
    return DispatchService()


def _count_active_orders() -> dict[OrderStatus, int]:
    with SessionLocal() as session:
        rows = session.execute(
            select(Order.status, func.count())
            .where(Order.status.in_(list(ACTIVE_GAUGE_STATES)))
            .group_by(Order.status)
        ).all()
    return dict(rows)


def _run_sweep() -> None:
    with SessionLocal() as session:
        DispatchService().sweep(session)


async def _sweep_loop(interval: float) -> None:
    """Periodic integrity sweep: repairs stranded state, retries waiting orders."""
    while True:
        await asyncio.sleep(interval)
        try:
            await anyio.to_thread.run_sync(_run_sweep)
        except Exception:
            logger.exception("integrity sweep failed")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Validate config, prepare the database, start background tasks; stop them cleanly."""
    configure_logging()
    settings = get_settings()  # invalid settings fail here, before serving traffic
    anyio.to_thread.current_default_thread_limiter().total_tokens = settings.threadpool_size
    if settings.auto_create_tables:
        await anyio.to_thread.run_sync(init_db)
    install_orders_by_status(_count_active_orders)

    listener: PostgresEventListener | None = None
    if settings.resolved_event_transport == "postgres":
        listener = PostgresEventListener(
            libpq_conninfo(),
            event_bus,
            backfill=_events_after,
            connect_timeout=settings.db_connect_timeout_seconds,
        )
        listener.start()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(listener.connected.wait(), timeout=5)
    sweeper = (
        asyncio.create_task(_sweep_loop(settings.sweep_interval_seconds), name="sweep")
        if settings.sweep_interval_seconds > 0
        else None
    )
    logger.info(
        "service started",
        extra={
            "environment": settings.environment,
            "auth_enabled": settings.auth_enabled,
            "event_transport": settings.resolved_event_transport,
            "dispatch_policy": settings.dispatch_policy,
        },
    )
    if not settings.auth_enabled:
        logger.warning("API keys are not configured: all endpoints are open (development only)")
    try:
        yield
    finally:
        # Wake WebSocket handlers so they close instead of blocking shutdown (D30).
        event_bus.close_all()
        if sweeper is not None:
            sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sweeper
        if listener is not None:
            await listener.stop()
        logger.info("service stopped")


_settings = get_settings()
app = FastAPI(
    title="Delivery Dispatch Service",
    version=__version__,
    lifespan=lifespan,
    docs_url="/docs" if _settings.docs_are_enabled else None,
    redoc_url="/redoc" if _settings.docs_are_enabled else None,
    openapi_url="/openapi.json" if _settings.docs_are_enabled else None,
)


@app.middleware("http")
async def request_context_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Attach a request ID and emit one structured access log line per request.

    The log line and the ``X-Request-ID`` header are produced for failed
    requests too (D11).
    """
    supplied = request.headers.get("X-Request-ID")
    request_id = (
        supplied if supplied and len(supplied) <= MAX_REQUEST_ID_LENGTH else str(uuid.uuid4())
    )
    token = request_id_var.set(request_id)
    start = time.perf_counter()
    status_code = 500
    try:
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("unhandled error", extra={"path": request.url.path})
            response = JSONResponse(status_code=500, content={"detail": "internal server error"})
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        if get_settings().request_logging:
            logger.info(
                "request",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": status_code,
                    "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                },
            )
        request_id_var.reset(token)


def _json_safe(value: Any) -> Any:
    """Replace values JSON can't represent (NaN, Infinity) with strings."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(v) for v in value]
    if isinstance(value, bytes | str | int | float | bool) or value is None:
        return value
    return str(value)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 with the usual body, safe for inputs such as NaN/Infinity.

    FastAPI echoes the offending input; a JSON ``NaN`` made that echo
    unserialisable and turned a validation error into a 500 (D34).
    """
    return JSONResponse(status_code=422, content={"detail": _json_safe(exc.errors())})


@app.exception_handler(OperationalError)
@app.exception_handler(SATimeoutError)
async def database_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    """503 + Retry-After when the database can't be reached or the pool is exhausted.

    A 500 told clients and load balancers "bug"; this is a transient condition
    they should retry (D24/D25).
    """
    logger.error(
        "database unavailable", extra={"path": request.url.path, "error": type(exc).__name__}
    )
    return JSONResponse(
        status_code=503, content={"detail": "database unavailable"}, headers={"Retry-After": "2"}
    )


@app.exception_handler(InvalidTransitionError)
async def invalid_transition_handler(request: Request, exc: InvalidTransitionError) -> JSONResponse:
    """409 for state-machine violations."""
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(OrderNotFoundError)
async def order_not_found_handler(request: Request, exc: OrderNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": f"order {exc} not found"})


@app.exception_handler(CourierNotFoundError)
async def courier_not_found_handler(request: Request, exc: CourierNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "courier not found"})


@app.exception_handler(CourierBusyError)
async def courier_busy_handler(request: Request, exc: CourierBusyError) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={"detail": "cannot change availability of a courier carrying a picked-up order"},
    )


@app.exception_handler(ConcurrentUpdateError)
async def concurrent_update_handler(request: Request, exc: ConcurrentUpdateError) -> JSONResponse:
    return JSONResponse(
        status_code=409, content={"detail": "resource changed concurrently; retry the request"}
    )


@app.exception_handler(IdempotencyKeyReuseError)
async def idempotency_reuse_handler(
    request: Request, exc: IdempotencyKeyReuseError
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={"detail": "Idempotency-Key was already used with a different request body"},
    )


@app.exception_handler(InvalidTimingError)
async def invalid_timing_handler(request: Request, exc: InvalidTimingError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(LocationWhileOfflineError)
async def offline_location_handler(
    request: Request, exc: LocationWhileOfflineError
) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={"detail": "location updates are not accepted while the courier is offline"},
    )


# -- service endpoints ---------------------------------------------------------


@app.get("/")
def index() -> dict[str, object]:
    """Service index with pointers to the main endpoints."""
    return {
        "service": "delivery-dispatch-service",
        "version": app.version,
        "docs": app.docs_url,
        "endpoints": {
            "health": "/health",
            "ready": "/ready",
            "metrics": "/metrics",
            "couriers": "/couriers",
            "orders": "/orders",
            "orders_ws": "/ws/orders",
        },
    }


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness: the process is up and its event loop responds.

    Deliberately ``async`` and database-free, so a saturated threadpool or a
    hung database doesn't make every pod fail liveness at once (D25).
    """
    return {"status": "ok"}


@app.get("/ready", responses={503: {"description": "database unreachable"}})
async def ready() -> JSONResponse:
    """Readiness: the database answers within a short timeout."""
    try:
        with anyio.fail_after(3):
            await anyio.to_thread.run_sync(ping, abandon_on_cancel=True)
    except Exception:
        return JSONResponse(status_code=503, content={"status": "unavailable", "database": "down"})
    return JSONResponse(content={"status": "ready", "database": "ok"})


@app.get("/metrics")
def metrics(authorization: str | None = Header(default=None)) -> Response:
    """Prometheus metrics. Protected by ``DISPATCH_METRICS_TOKEN`` when set;
    otherwise serve it on an internal network only."""
    token = get_settings().metrics_token
    if token and not hmac.compare_digest(
        (authorization or "").encode(), f"Bearer {token}".encode()
    ):
        raise HTTPException(
            status_code=401, detail="metrics token required", headers={"WWW-Authenticate": "Bearer"}
        )
    return Response(content=generate_latest(registry), media_type=CONTENT_TYPE_LATEST)


# -- couriers ------------------------------------------------------------------


T = TypeVar("T")


def _release_connection(endpoint: Callable[..., T]) -> Callable[..., T]:
    """Close the request's session as soon as the endpoint returns.

    FastAPI serializes a sync endpoint's response in a *second* threadpool hop.
    Until the session was closed (after that hop), an open transaction kept its
    pooled connection, so requests holding connections waited for threads while
    threads waited for connections: a deadlock until the pool timeout under
    load (tools/audit/scale/FINDINGS.md). Sessions use expire_on_commit=False
    and the models have no lazy relationships, so the returned objects stay
    fully loaded once detached.
    """

    @functools.wraps(endpoint)
    def wrapper(*args: Any, **kwargs: Any) -> T:
        try:
            return endpoint(*args, **kwargs)
        finally:
            session = kwargs.get("session")
            if isinstance(session, Session):
                session.close()

    return wrapper


def _encode_cursor(row: Courier | Order) -> str:
    raw = f"{row.created_at.isoformat()}|{row.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    """Opaque keyset cursor: (created_at, id) of the last row seen."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        created, row_id = raw.split("|", 1)
        return datetime.fromisoformat(created), row_id
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=422, detail="invalid cursor") from exc


# Every data route takes the caller as a Principal and asks app.authz.
_caller = Depends(get_principal)


# -- couriers ----------------------------------------------------------------------


@app.post("/couriers", response_model=CourierRead, status_code=201)
@_release_connection
def create_courier(
    payload: CourierCreate,
    principal: Principal = _caller,
    session: Session = Depends(get_session),
    dispatch: DispatchService = Depends(get_dispatch),
) -> Courier:
    """Register a courier (available) and drain the queue. Staff only."""
    authz.require_staff(principal)
    return dispatch.register_courier(session, payload)


@app.get("/couriers", response_model=Page[CourierRead])
@_release_connection
def list_couriers(
    principal: Principal = _caller,
    session: Session = Depends(get_session),
    status: CourierStatus | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=MAX_OFFSET),
    cursor: str | None = Query(default=None, max_length=200),
    include_total: bool = Query(default=True),
) -> Page[CourierRead]:
    """List couriers with live locations. Staff only."""
    authz.require_staff(principal)
    filters = [Courier.status == status] if status is not None else []
    total = (
        session.scalar(select(func.count()).select_from(Courier).where(*filters)) or 0
        if include_total
        else None
    )
    query = select(Courier).where(*filters)
    if cursor is not None:
        after = _decode_cursor(cursor)
        query = query.where(tuple_(Courier.created_at, Courier.id) > tuple_(*after))
    else:
        query = query.offset(offset)
    rows = (
        session.execute(query.order_by(Courier.created_at.asc(), Courier.id.asc()).limit(limit))
        .scalars()
        .all()
    )
    return Page[CourierRead](
        items=[CourierRead.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
        next_cursor=_encode_cursor(rows[-1]) if len(rows) == limit else None,
    )


def _check_plausible_move(courier: Courier, lat: float, lon: float) -> None:
    settings = get_settings()
    jump_km = haversine_km(courier.lat, courier.lon, lat, lon)
    if jump_km <= settings.location_jump_tolerance_km:
        return
    since = courier.location_updated_at or courier.created_at
    hours = max((utcnow() - since).total_seconds(), 1.0) / 3600
    if jump_km / hours > settings.max_courier_speed_kmh:
        raise HTTPException(
            status_code=422,
            detail=f"implausible location: {jump_km:.1f} km in {hours * 60:.1f} min",
        )


def _visible_courier(session: Session, principal: Principal, courier_id: str) -> Courier:
    courier = (
        session.get(Courier, courier_id) if authz.can_see_courier(principal, courier_id) else None
    )
    if courier is None:
        raise HTTPException(status_code=404, detail="courier not found")
    return courier


@app.get("/couriers/{courier_id}", response_model=CourierRead)
@_release_connection
def get_courier(
    courier_id: str, principal: Principal = _caller, session: Session = Depends(get_session)
) -> Courier:
    ratelimit.check(principal, "read")
    return _visible_courier(session, principal, courier_id)


@app.patch("/couriers/{courier_id}", response_model=CourierRead)
@_release_connection
def update_courier(
    courier_id: str,
    payload: CourierUpdate,
    principal: Principal = _caller,
    session: Session = Depends(get_session),
    dispatch: DispatchService = Depends(get_dispatch),
) -> Courier:
    """Update a courier's location and/or availability (drains the queue).

    Staff, or the courier itself. A courier's own location reports must be
    physically plausible (``DISPATCH_MAX_COURIER_SPEED_KMH``): 422 otherwise.
    """
    courier = _visible_courier(session, principal, courier_id)
    ratelimit.check(principal, "courier_update")
    if principal.role == "courier" and payload.lat is not None and payload.lon is not None:
        _check_plausible_move(courier, payload.lat, payload.lon)
    shift: Any = payload.available_until if "available_until" in payload.model_fields_set else KEEP
    return dispatch.update_courier(
        session,
        courier_id,
        lat=payload.lat,
        lon=payload.lon,
        status=payload.status,
        available_until=shift,
    )


# -- orders ----------------------------------------------------------------------


@app.post("/orders", response_model=OrderRead)
@_release_connection
def create_order(
    payload: OrderCreate,
    response: Response,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", min_length=1, max_length=255
    ),
    principal: Principal = _caller,
    session: Session = Depends(get_session),
    dispatch: DispatchService = Depends(get_dispatch),
) -> OrderRead:
    """Create and dispatch an order (201), or replay an earlier one (200).

    Staff and merchants. A merchant key creates orders for its own merchant.
    Supply an ``Idempotency-Key`` so a retried POST returns the original order;
    keys are scoped per merchant.
    """
    if principal.role == "merchant":
        if payload.merchant_id not in (None, principal.subject_id):
            raise authz.forbidden("a merchant key creates orders for its own merchant only")
        payload = payload.model_copy(update={"merchant_id": principal.subject_id})
    elif not principal.is_staff:
        raise authz.forbidden()
    ratelimit.check(principal, "create_order")
    order, created = dispatch.create_order(
        session, payload, idempotency_key, idempotency_scope=principal.idempotency_scope
    )
    response.status_code = 201 if created else 200
    return OrderRead.model_validate(order)


@app.get("/orders", response_model=Page[OrderRead])
@_release_connection
def list_orders(
    principal: Principal = _caller,
    session: Session = Depends(get_session),
    status: OrderStatus | None = Query(default=None),
    courier_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=MAX_OFFSET),
    cursor: str | None = Query(default=None, max_length=200),
    include_total: bool = Query(default=True),
) -> Page[OrderRead]:
    """List orders, newest first, optionally filtered by status and/or courier.

    Merchants see their own orders, couriers the ones they carry.
    """
    ratelimit.check(principal, "read")
    filters = authz.order_scope(principal)
    if status is not None:
        filters.append(Order.status == status)
    if courier_id is not None:
        filters.append(Order.courier_id == courier_id)
    total = (
        session.scalar(select(func.count()).select_from(Order).where(*filters)) or 0
        if include_total
        else None
    )
    query = select(Order).where(*filters)
    if cursor is not None:
        before = _decode_cursor(cursor)
        query = query.where(tuple_(Order.created_at, Order.id) < tuple_(*before))
    else:
        query = query.offset(offset)
    rows = (
        session.execute(
            # Uniform direction so the (created_at, id) indexes serve the sort.
            query.order_by(Order.created_at.desc(), Order.id.desc()).limit(limit)
        )
        .scalars()
        .all()
    )
    return Page[OrderRead](
        items=[OrderRead.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
        next_cursor=_encode_cursor(rows[-1]) if len(rows) == limit else None,
    )


def _visible_order(session: Session, principal: Principal, order_id: str) -> Order:
    order = get_order_or_raise(session, order_id)
    if not authz.can_see_order(principal, order):
        raise OrderNotFoundError(order_id)  # 404: don't confirm it exists
    return order


@app.get("/orders/{order_id}", response_model=OrderRead)
@_release_connection
def get_order(
    order_id: str, principal: Principal = _caller, session: Session = Depends(get_session)
) -> OrderRead:
    ratelimit.check(principal, "read")
    return OrderRead.model_validate(_visible_order(session, principal, order_id))


@app.get("/orders/{order_id}/events", response_model=list[OrderEventRead])
@_release_connection
def get_order_events(
    order_id: str, principal: Principal = _caller, session: Session = Depends(get_session)
) -> list[OrderEvent]:
    """The order's full history, oldest first."""
    ratelimit.check(principal, "read")
    _visible_order(session, principal, order_id)
    return list(
        session.execute(
            select(OrderEvent).where(OrderEvent.order_id == order_id).order_by(OrderEvent.id)
        ).scalars()
    )


@app.post("/orders/{order_id}/status", response_model=OrderRead)
@_release_connection
def update_order_status(
    order_id: str,
    payload: OrderStatusUpdate,
    principal: Principal = _caller,
    session: Session = Depends(get_session),
    dispatch: DispatchService = Depends(get_dispatch),
) -> OrderRead:
    """Advance an order to ``picked_up``, ``delivered`` or ``cancelled``.

    Staff: any. The courier carrying it: picked_up, delivered. Its merchant:
    cancelled.
    """
    order = _visible_order(session, principal, order_id)
    authz.check_order_transition(principal, order, payload.status)
    ratelimit.check(principal, "status")
    if principal.role == "courier":
        # The courier must still hold the order when the change is applied,
        # not just when it was read (a re-queue may be racing this request).
        return OrderRead.model_validate(
            dispatch.advance_order(
                session, order_id, payload.status, expected_courier_id=principal.subject_id
            )
        )
    return OrderRead.model_validate(dispatch.advance_order(session, order_id, payload.status))


@app.patch("/orders/{order_id}/timing", response_model=OrderRead)
@_release_connection
def update_order_timing(
    order_id: str,
    payload: OrderTimingUpdate,
    principal: Principal = _caller,
    session: Session = Depends(get_session),
    dispatch: DispatchService = Depends(get_dispatch),
) -> OrderRead:
    """Revise readiness, the promised delivery time or priority (staff or the
    order's merchant). ``{"ready": true}``: the order is ready now."""
    order = _visible_order(session, principal, order_id)
    if not (principal.is_staff or principal.role == "merchant"):
        raise authz.forbidden()
    ratelimit.check(principal, "status")
    priority = None if payload.priority is None else PRIORITY_NAMES.index(payload.priority)
    return OrderRead.model_validate(
        dispatch.update_timing(
            session,
            order.id,
            ready_at=payload.ready_at,
            ready_now=bool(payload.ready),
            deliver_by=payload.deliver_by,
            priority=priority,
        )
    )


# -- API keys (admin) ---------------------------------------------------------------


@app.post("/admin/api-keys", response_model=ApiKeyIssued, status_code=201)
@_release_connection
def create_api_key(
    payload: ApiKeyCreate, principal: Principal = _caller, session: Session = Depends(get_session)
) -> ApiKeyIssued:
    """Issue a key. The token is in this response only; store it securely."""
    authz.require_admin(principal)
    expires = (
        utcnow() + timedelta(days=payload.expires_in_days) if payload.expires_in_days else None
    )
    try:
        row, token = keys.issue_key(
            session,
            role=payload.role,
            subject_id=payload.subject_id,
            name=payload.name,
            created_by=principal.id,
            expires_at=expires,
        )
    except keys.KeyError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ApiKeyIssued(**ApiKeyRead.model_validate(row).model_dump(), token=token)


@app.get("/admin/api-keys", response_model=list[ApiKeyRead])
@_release_connection
def list_api_keys(
    principal: Principal = _caller,
    session: Session = Depends(get_session),
    role: str | None = Query(default=None),
    subject_id: str | None = Query(default=None),
) -> list[ApiKey]:
    authz.require_admin(principal)
    return keys.list_keys(session, role=role, subject_id=subject_id)


@app.post("/admin/api-keys/{key_id}/revoke", response_model=ApiKeyRead)
@_release_connection
def revoke_api_key(
    key_id: str, principal: Principal = _caller, session: Session = Depends(get_session)
) -> ApiKey:
    """Revoke a key: immediately on this worker, within the key cache period
    (``DISPATCH_API_KEY_CACHE_SECONDS``) everywhere, open WebSockets included."""
    authz.require_admin(principal)
    try:
        return keys.revoke_key(session, key_id, actor=principal.id)
    except keys.KeyError_ as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# -- websocket --------------------------------------------------------------------


def _events_after(since: int, limit: int) -> list[dict[str, Any]]:
    with SessionLocal() as session:
        rows = session.execute(
            select(OrderEvent).where(OrderEvent.id > since).order_by(OrderEvent.id).limit(limit)
        ).scalars()
        return [event_message(row) for row in rows]


def _courier_active_orders(courier_id: str) -> set[str]:
    with SessionLocal() as session:
        return set(
            session.scalars(
                select(Order.id).where(
                    Order.courier_id == courier_id, Order.status.in_(list(ACTIVE_STATES))
                )
            )
        )


async def _wait_for_disconnect(websocket: WebSocket) -> None:
    """Return when the client disconnects (clients aren't expected to send)."""
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return


@app.websocket("/ws/orders")
async def orders_ws(websocket: WebSocket, since: int | None = Query(default=None, ge=0)) -> None:
    """Stream order status events as JSON.

    Each event carries an increasing ``id`` (commit order). A client that
    reconnects with ``?since=<last id it processed>`` first receives everything
    it missed (from ``order_events``), then live events. A client that can't
    keep up is closed with code 1013 and should reconnect with ``since``.

    Events are filtered per caller (``app.authz.EventFilter``): staff see all,
    a merchant its own orders, a courier the orders it carries. A key revoked
    while connected is noticed within the key cache period (close 1008).
    """
    principal = await websocket_principal(websocket)
    if principal is None:
        await websocket.close(code=1008)
        return
    if not ratelimit.ws_connections.acquire(principal):
        await websocket.close(code=1008, reason="too many connections for this API key")
        return
    key = websocket_key(websocket)
    settings = get_settings()
    try:
        await websocket.accept()
    except Exception:
        ratelimit.ws_connections.release(principal)
        raise
    # Subscribe before replaying, so nothing falls in between.
    sub = event_bus.subscribe(maxsize=settings.ws_max_buffered_events)
    watcher = asyncio.create_task(_wait_for_disconnect(websocket))
    recheck = max(1.0, settings.api_key_cache_seconds)
    try:
        held = (
            await anyio.to_thread.run_sync(_courier_active_orders, principal.subject_id)
            if principal.role == "courier" and principal.subject_id
            else set()
        )
        allowed = EventFilter(principal, held)
        # Ids are commit-ordered, so "delivered up to cursor" is exact: live
        # events at or below it were already replayed.
        cursor = -1
        if since is not None:
            # While replaying, live events are dropped instead of buffered (a
            # burst during a long replay used to overflow the buffer and close
            # a client that would have received those events anyway); the
            # second pass below re-reads whatever was committed meanwhile.
            sub.paused = True
            cursor, sent = since, 0
            for final_pass in (False, True):
                if final_pass:
                    sub.paused = False
                while True:
                    batch = await anyio.to_thread.run_sync(_events_after, cursor, WS_REPLAY_BATCH)
                    for ev in batch:
                        cursor = ev["id"]
                        if allowed.allows(ev):
                            await websocket.send_json(ev)
                            sent += 1
                            if sent >= settings.ws_max_replay_events:
                                await websocket.close(
                                    code=1013, reason="replay limit; resume with ?since=<last id>"
                                )
                                return
                    if len(batch) < WS_REPLAY_BATCH:
                        break
        last_check = time.monotonic()
        while True:
            getter = asyncio.ensure_future(sub.queue.get())
            done, _ = await asyncio.wait(
                {getter, watcher}, timeout=recheck, return_when=asyncio.FIRST_COMPLETED
            )
            if watcher in done:
                getter.cancel()
                return
            if time.monotonic() - last_check >= recheck:
                last_check = time.monotonic()
                if await anyio.to_thread.run_sync(resolve, key) != principal:
                    getter.cancel()
                    await websocket.close(code=1008, reason="API key revoked or expired")
                    return
            if getter not in done:
                getter.cancel()
                continue
            ev = getter.result()
            if is_control(ev):
                if ev["type"] == "_overflow":
                    await websocket.close(code=1013, reason="slow consumer; resume with ?since=")
                else:  # shutdown
                    await websocket.close(code=1001)
                return
            if ev.get("id", 0) <= cursor or not allowed.allows(ev):
                continue
            await websocket.send_json(ev)
    except (WebSocketDisconnect, RuntimeError):
        # RuntimeError: the socket was closed underneath us (e.g. ping timeout),
        # previously logged as a traceback per client (D42).
        pass
    finally:
        event_bus.unsubscribe(sub)
        ratelimit.ws_connections.release(principal)
        watcher.cancel()
        if websocket.client_state == WebSocketState.CONNECTED:
            with contextlib.suppress(Exception):
                await websocket.close()


__all__ = ["app", "get_engine"]
