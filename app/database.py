"""Database engine, sessions, transactions and the dispatch lock."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.events import event_bus, install_session_hooks
from app.models import Base

# Arbitrary, stable keys for PostgreSQL advisory locks.
DISPATCH_LOCK_KEY = 7_142_001
SCHEMA_LOCK_KEY = 7_142_002


def create_db_engine(database_url: str | None = None, settings: Settings | None = None) -> Engine:
    """Create an :class:`Engine` with pool limits and timeouts from settings."""
    settings = settings or get_settings()
    url = database_url or settings.database_url
    if url.startswith("sqlite"):
        # Allow use across FastAPI's threadpool workers and wait on write locks
        # instead of failing immediately.
        return create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

    connect_args: dict[str, object] = {}
    if url.startswith("postgresql"):
        options = ["-c TimeZone=UTC"]
        if settings.db_statement_timeout_ms:
            options.append(f"-c statement_timeout={settings.db_statement_timeout_ms}")
        if settings.db_idle_in_transaction_timeout_ms:
            options.append(
                "-c idle_in_transaction_session_timeout="
                f"{settings.db_idle_in_transaction_timeout_ms}"
            )
        connect_args = {
            "connect_timeout": settings.db_connect_timeout_seconds,
            "options": " ".join(options),
        }
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        connect_args=connect_args,
    )


_engine: Engine = create_db_engine()
SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
install_session_hooks(
    SessionLocal,
    transport=lambda: get_settings().resolved_event_transport,
    bus=lambda: event_bus,
)


def get_engine() -> Engine:
    """Return the process-wide engine."""
    return _engine


def libpq_conninfo(engine: Engine | None = None) -> str:
    """The engine's URL in plain libpq form (for psycopg's async LISTEN connection)."""
    url = (engine or _engine).url.set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


def init_db(engine: Engine | None = None) -> None:
    """Create all tables (development/test convenience; production uses Alembic).

    On PostgreSQL this runs under an advisory lock: several workers starting at
    once on a fresh database used to race and crash in ``create_all`` (D27).
    """
    engine = engine or _engine
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SCHEMA_LOCK_KEY})
            Base.metadata.create_all(conn)
    else:
        Base.metadata.create_all(engine)


def get_session() -> Iterator[Session]:
    """FastAPI dependency that yields a session and always closes it."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


# In-process stand-in for the advisory lock on databases without one (SQLite,
# single process only -- SQLite is a development database).
_local_dispatch_lock = threading.RLock()


@contextmanager
def transaction(session: Session, *, dispatch_lock: bool = False) -> Iterator[Session]:
    """Run one unit of work: commit on success, roll back on error.

    With ``dispatch_lock=True`` the transaction first takes the cluster-wide
    dispatch lock (``pg_advisory_xact_lock``), held until commit/rollback. All
    assignment decisions run under it, so concurrent requests, workers and
    replicas can't make conflicting decisions from the same snapshot -- the root
    cause of double-claimed couriers and the fleet deadlock (D1, D17).
    """
    if session.in_transaction():
        # Start from a clean transaction so the lock covers every read.
        session.commit()
    local = None
    try:
        if dispatch_lock:
            if session.get_bind().dialect.name == "postgresql":
                session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": DISPATCH_LOCK_KEY})
            else:
                local = _local_dispatch_lock
                local.acquire()
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        if local is not None:
            local.release()


def ping(engine: Engine | None = None) -> None:
    """Round-trip to the database; raises on failure."""
    with (engine or _engine).connect() as conn:
        conn.execute(text("SELECT 1"))
