"""FastAPI application wiring: routes, middleware, WebSocket, background tasks."""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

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
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect, WebSocketState

from app import __version__
from app.auth import require_api_key, websocket_is_authorized
from app.config import get_settings
from app.database import SessionLocal, get_engine, get_session, init_db, libpq_conninfo, ping
from app.dispatch import (
    ConcurrentUpdateError,
    CourierBusyError,
    CourierNotFoundError,
    DispatchService,
    IdempotencyKeyReuseError,
    LocationWhileOfflineError,
    OrderNotFoundError,
    event_message,
    get_order_or_raise,
)
from app.events import PostgresEventListener, event_bus, is_control
from app.logging_config import configure_logging, get_logger, request_id_var
from app.metrics import ACTIVE_GAUGE_STATES, install_orders_by_status, registry
from app.models import Courier, Order, OrderEvent
from app.schemas import (
    CourierCreate,
    CourierRead,
    CourierUpdate,
    OrderCreate,
    OrderEventRead,
    OrderRead,
    OrderStatusUpdate,
    Page,
)
from app.state_machine import CourierStatus, InvalidTransitionError, OrderStatus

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
def metrics() -> Response:
    """Prometheus metrics endpoint (serve on an internal network only)."""
    return Response(content=generate_latest(registry), media_type=CONTENT_TYPE_LATEST)


# -- couriers ------------------------------------------------------------------

_auth = [Depends(require_api_key)]


@app.post("/couriers", response_model=CourierRead, status_code=201, dependencies=_auth)
def create_courier(
    payload: CourierCreate,
    session: Session = Depends(get_session),
    dispatch: DispatchService = Depends(get_dispatch),
) -> Courier:
    """Register a courier (available) and drain the queue."""
    return dispatch.register_courier(session, payload)


@app.get("/couriers", response_model=Page[CourierRead], dependencies=_auth)
def list_couriers(
    session: Session = Depends(get_session),
    status: CourierStatus | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=MAX_OFFSET),
) -> Page[CourierRead]:
    """List couriers (authenticated: includes live locations)."""
    filters = [Courier.status == status] if status is not None else []
    total = session.scalar(select(func.count()).select_from(Courier).where(*filters)) or 0
    rows = (
        session.execute(
            select(Courier)
            .where(*filters)
            .order_by(Courier.created_at.asc(), Courier.id.asc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return Page[CourierRead](
        items=[CourierRead.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@app.get("/couriers/{courier_id}", response_model=CourierRead, dependencies=_auth)
def get_courier(courier_id: str, session: Session = Depends(get_session)) -> Courier:
    courier = session.get(Courier, courier_id)
    if courier is None:
        raise HTTPException(status_code=404, detail="courier not found")
    return courier


@app.patch("/couriers/{courier_id}", response_model=CourierRead, dependencies=_auth)
def update_courier(
    courier_id: str,
    payload: CourierUpdate,
    session: Session = Depends(get_session),
    dispatch: DispatchService = Depends(get_dispatch),
) -> Courier:
    """Update a courier's location and/or availability (drains the queue)."""
    return dispatch.update_courier(
        session, courier_id, lat=payload.lat, lon=payload.lon, status=payload.status
    )


# -- orders ----------------------------------------------------------------------


@app.post("/orders", response_model=OrderRead, dependencies=_auth)
def create_order(
    payload: OrderCreate,
    response: Response,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", min_length=1, max_length=255
    ),
    session: Session = Depends(get_session),
    dispatch: DispatchService = Depends(get_dispatch),
) -> OrderRead:
    """Create and dispatch an order (201), or replay an earlier one (200).

    Supply an ``Idempotency-Key`` so a retried POST returns the original order.
    """
    order, created = dispatch.create_order(session, payload, idempotency_key)
    response.status_code = 201 if created else 200
    return OrderRead.model_validate(order)


@app.get("/orders", response_model=Page[OrderRead], dependencies=_auth)
def list_orders(
    session: Session = Depends(get_session),
    status: OrderStatus | None = Query(default=None),
    courier_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=MAX_OFFSET),
) -> Page[OrderRead]:
    """List orders, newest first, optionally filtered by status and/or courier."""
    filters = []
    if status is not None:
        filters.append(Order.status == status)
    if courier_id is not None:
        filters.append(Order.courier_id == courier_id)
    total = session.scalar(select(func.count()).select_from(Order).where(*filters)) or 0
    rows = (
        session.execute(
            select(Order)
            .where(*filters)
            # Uniform direction so the (created_at, id) indexes serve the sort.
            .order_by(Order.created_at.desc(), Order.id.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return Page[OrderRead](
        items=[OrderRead.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@app.get("/orders/{order_id}", response_model=OrderRead, dependencies=_auth)
def get_order(order_id: str, session: Session = Depends(get_session)) -> OrderRead:
    return OrderRead.model_validate(get_order_or_raise(session, order_id))


@app.get("/orders/{order_id}/events", response_model=list[OrderEventRead], dependencies=_auth)
def get_order_events(order_id: str, session: Session = Depends(get_session)) -> list[OrderEvent]:
    """The order's full history, oldest first."""
    get_order_or_raise(session, order_id)
    return list(
        session.execute(
            select(OrderEvent).where(OrderEvent.order_id == order_id).order_by(OrderEvent.id)
        ).scalars()
    )


@app.post("/orders/{order_id}/status", response_model=OrderRead, dependencies=_auth)
def update_order_status(
    order_id: str,
    payload: OrderStatusUpdate,
    session: Session = Depends(get_session),
    dispatch: DispatchService = Depends(get_dispatch),
) -> OrderRead:
    """Advance an order to ``picked_up``, ``delivered`` or ``cancelled``."""
    return OrderRead.model_validate(dispatch.advance_order(session, order_id, payload.status))


# -- websocket --------------------------------------------------------------------


def _events_after(since: int, limit: int) -> list[dict[str, Any]]:
    with SessionLocal() as session:
        rows = session.execute(
            select(OrderEvent).where(OrderEvent.id > since).order_by(OrderEvent.id).limit(limit)
        ).scalars()
        return [event_message(row) for row in rows]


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

    Each event carries an increasing ``id``. A client that reconnects with
    ``?since=<last id it processed>`` first receives everything it missed (from
    ``order_events``), then live events. A client that can't keep up is closed
    with code 1013 and should reconnect with ``since``.
    """
    if not websocket_is_authorized(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    # Subscribe before replaying, so nothing falls in between.
    sub = event_bus.subscribe(maxsize=get_settings().ws_max_buffered_events)
    watcher = asyncio.create_task(_wait_for_disconnect(websocket))
    try:
        replayed: set[int] = set()
        if since is not None:
            cursor = since
            while True:
                batch = await anyio.to_thread.run_sync(_events_after, cursor, WS_REPLAY_BATCH)
                for ev in batch:
                    await websocket.send_json(ev)
                    replayed.add(ev["id"])
                    cursor = ev["id"]
                if len(batch) < WS_REPLAY_BATCH:
                    break
        while True:
            getter = asyncio.ensure_future(sub.queue.get())
            done, _ = await asyncio.wait({getter, watcher}, return_when=asyncio.FIRST_COMPLETED)
            if watcher in done:
                getter.cancel()
                return
            ev = getter.result()
            if is_control(ev):
                if ev["type"] == "_overflow":
                    await websocket.close(code=1013, reason="slow consumer; resume with ?since=")
                else:  # shutdown
                    await websocket.close(code=1001)
                return
            if ev.get("id") in replayed:
                continue
            await websocket.send_json(ev)
    except (WebSocketDisconnect, RuntimeError):
        # RuntimeError: the socket was closed underneath us (e.g. ping timeout),
        # previously logged as a traceback per client (D42).
        pass
    finally:
        event_bus.unsubscribe(sub)
        watcher.cancel()
        if websocket.client_state == WebSocketState.CONNECTED:
            with contextlib.suppress(Exception):
                await websocket.close()


__all__ = ["app", "get_engine"]
