"""Shared database plumbing for the audit tools.

Every tool that writes to a database goes through :func:`audit_database_url`,
which refuses to run unless the target is clearly a throwaway database. The
tools TRUNCATE the ``orders``/``couriers``/``order_events`` tables between
iterations, so pointing them at a real database would destroy data.

Rules enforced here:

* The URL comes from ``AUDIT_DATABASE_URL`` (never from ``DISPATCH_DATABASE_URL``,
  so an application environment can't be picked up by accident).
* It must be PostgreSQL: the races these tools study only exist with real
  concurrent writers.
* The database name must start with ``audit`` or end with ``_test``.

Importing this module also sets ``DISPATCH_DATABASE_URL`` for the ``app``
package *before* ``app.database`` is imported, so the application engine points
at the same throwaway database.
"""

from __future__ import annotations

import os
import sys
from urllib.parse import urlparse

ENV_VAR = "AUDIT_DATABASE_URL"
EXAMPLE = "postgresql+psycopg://dispatch:dispatch@127.0.0.1:55432/audit_scratch"


class UnsafeDatabaseError(SystemExit):
    """Raised (as SystemExit) when the target database is not a throwaway one."""


def audit_database_url() -> str:
    url = os.environ.get(ENV_VAR)
    if not url:
        raise UnsafeDatabaseError(
            f"{ENV_VAR} is not set. Point it at a throwaway PostgreSQL database, e.g.\n"
            f"  export {ENV_VAR}={EXAMPLE}\n"
            "See tools/audit/README.md for a one-line docker command."
        )
    parsed = urlparse(url)
    if not parsed.scheme.startswith("postgresql"):
        raise UnsafeDatabaseError(
            f"{ENV_VAR} must be a PostgreSQL URL, got scheme {parsed.scheme!r}"
        )
    name = parsed.path.lstrip("/")
    if not (name.startswith("audit") or name.endswith("_test")):
        raise UnsafeDatabaseError(
            f"Refusing to use database {name!r}: audit tools truncate tables, so the "
            "database name must start with 'audit' or end with '_test'."
        )
    return url


def bootstrap_app_environment(**overrides: str) -> str:
    """Point the ``app`` package at the audit database. Call before importing ``app``."""
    if "app.database" in sys.modules:
        raise RuntimeError("bootstrap_app_environment() must run before app.database is imported")
    url = audit_database_url()
    os.environ["DISPATCH_DATABASE_URL"] = url
    os.environ.setdefault("DISPATCH_REQUEST_LOGGING", "false")
    # Background sweeps would interfere with deterministic race experiments.
    os.environ.setdefault("DISPATCH_SWEEP_INTERVAL_SECONDS", "0")
    for key, value in overrides.items():
        os.environ[key] = value
    return url


def child_env(url: str, **extra: str) -> dict[str, str]:
    """Environment for an app subprocess (uvicorn) on the audit database.

    ``DISPATCH_*`` variables from the caller's shell and the ``.env`` file are
    dropped so experiments are reproducible.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("DISPATCH_")}
    env.update(
        DISPATCH_DATABASE_URL=url,
        DISPATCH_ENV_FILE="",
        DISPATCH_REQUEST_LOGGING="false",
        DISPATCH_SWEEP_INTERVAL_SECONDS="0",
    )
    env.update(extra)
    return env


def reset_schema() -> None:
    """Recreate the application tables in the (already validated) audit database."""
    from sqlalchemy import text

    from app.database import get_engine, init_db
    from app.models import Base

    engine = get_engine()
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    init_db()


def wipe() -> None:
    """Delete all rows (fast; keeps the schema)."""
    from sqlalchemy import text

    from app.database import get_engine

    with get_engine().begin() as conn:
        conn.execute(text("TRUNCATE order_events, orders, couriers RESTART IDENTITY CASCADE"))
