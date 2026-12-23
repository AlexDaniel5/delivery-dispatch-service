"""Shared pytest fixtures.

Database selection happens *before* any application module is imported, so the
process-wide engine binds to the test database:

* default: a throwaway SQLite file, deleted at the end of the run;
* ``TEST_DATABASE_URL=postgresql+psycopg://.../<name>_test``: PostgreSQL. The
  database name must end in ``_test`` because tables are dropped and recreated
  for every test. Concurrency tests only run here: SQLite serialises writers,
  so it can't exhibit the races they guard against.

The developer's environment is isolated: ``DISPATCH_*`` variables and the
``.env`` file are ignored (a ``DISPATCH_API_KEYS`` in ``.env`` used to fail 28
tests and hang the WebSocket ones -- audit finding D48).
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Iterator
from urllib.parse import urlparse

for _var in [v for v in os.environ if v.startswith("DISPATCH_")]:
    del os.environ[_var]
os.environ["DISPATCH_ENV_FILE"] = ""
os.environ["DISPATCH_SWEEP_INTERVAL_SECONDS"] = "0"  # tests run sweeps explicitly

_TEST_URL = os.environ.get("TEST_DATABASE_URL")
_SQLITE_PATH: str | None = None
if _TEST_URL:
    _name = urlparse(_TEST_URL).path.lstrip("/")
    if not _name.endswith("_test"):
        raise SystemExit(
            f"TEST_DATABASE_URL database {_name!r} must end with '_test': tests drop all tables"
        )
    os.environ["DISPATCH_DATABASE_URL"] = _TEST_URL
else:
    _fd, _SQLITE_PATH = tempfile.mkstemp(suffix=".db", prefix="dispatch-test-")
    os.close(_fd)
    os.environ["DISPATCH_DATABASE_URL"] = f"sqlite:///{_SQLITE_PATH}"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app import ratelimit  # noqa: E402
from app.config import Settings, get_settings  # noqa: E402
from app.database import SessionLocal, get_engine  # noqa: E402
from app.dispatch import DispatchService  # noqa: E402
from app.events import EventBus  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base, Courier, Order, utcnow  # noqa: E402
from app.state_machine import CourierStatus, OrderStatus  # noqa: E402

IS_POSTGRES = get_engine().dialect.name == "postgresql"
requires_postgres = pytest.mark.skipif(
    not IS_POSTGRES, reason="needs TEST_DATABASE_URL (PostgreSQL) for real concurrency"
)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    get_engine().dispose()
    if _SQLITE_PATH and os.path.exists(_SQLITE_PATH):
        os.remove(_SQLITE_PATH)


@pytest.fixture(autouse=True)
def _clean_db() -> Iterator[None]:
    """Reset all tables, cached settings and rate-limit state before each test."""
    get_settings.cache_clear()
    ratelimit.reset()
    engine = get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
    get_settings.cache_clear()


@pytest.fixture
def session() -> Iterator[Session]:
    """A database session bound to the test engine."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def bus() -> EventBus:
    """A fresh, unbound event bus (delivers inline for sync tests)."""
    return EventBus()


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": os.environ["DISPATCH_DATABASE_URL"],
        "assignment_radius_km": 10.0,
        "courier_speed_kmh": 30.0,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


ServiceFactory = Callable[..., DispatchService]


@pytest.fixture
def make_service(bus: EventBus) -> ServiceFactory:
    """Factory: ``make_service(radius_km=.., speed_kmh=.., **settings)``."""

    def _factory(
        radius_km: float = 10.0, speed_kmh: float = 30.0, **overrides: object
    ) -> DispatchService:
        settings = _settings(
            assignment_radius_km=radius_km, courier_speed_kmh=speed_kmh, **overrides
        )
        return DispatchService(settings=settings, bus=bus)

    return _factory


@pytest.fixture
def service(make_service: ServiceFactory) -> DispatchService:
    """A dispatch service with a 10 km radius and 30 km/h speed."""
    return make_service()


@pytest.fixture
def client() -> Iterator[TestClient]:
    """A FastAPI TestClient (runs lifespan)."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def set_env(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Set ``DISPATCH_*`` variables for one test and refresh cached settings."""

    def _set(**values: str) -> None:
        for key, value in values.items():
            monkeypatch.setenv(f"DISPATCH_{key.upper()}", value)
        get_settings.cache_clear()

    return _set


# -- helpers -----------------------------------------------------------------


def add_courier(
    session: Session,
    *,
    courier_id: str = "c1",
    name: str = "Courier",
    lat: float = 0.0,
    lon: float = 0.0,
    status: CourierStatus = CourierStatus.AVAILABLE,
) -> Courier:
    """Insert a courier directly for test setup."""
    courier = Courier(
        id=courier_id, name=name, lat=lat, lon=lon, status=status, location_updated_at=utcnow()
    )
    session.add(courier)
    session.commit()
    session.refresh(courier)
    return courier


def add_order(
    session: Session,
    *,
    order_id: str = "o1",
    status: OrderStatus = OrderStatus.PENDING,
    pickup: tuple[float, float] = (0.0, 0.0),
    dropoff: tuple[float, float] = (0.05, 0.05),
    created_at: object = None,
    courier_id: str | None = None,
) -> Order:
    """Insert an order directly for test setup."""
    order = Order(
        id=order_id,
        status=status,
        pickup_lat=pickup[0],
        pickup_lon=pickup[1],
        dropoff_lat=dropoff[0],
        dropoff_lon=dropoff[1],
        courier_id=courier_id,
    )
    if created_at is not None:
        order.created_at = created_at  # type: ignore[assignment]
    session.add(order)
    session.commit()
    session.refresh(order)
    return order
