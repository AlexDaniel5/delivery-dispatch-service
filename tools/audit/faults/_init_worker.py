"""Worker for the ``concurrent_init`` experiment (spawned in a fresh process)."""

from __future__ import annotations

import os
from typing import Any


def init_worker(url: str, barrier: Any, results: Any) -> None:
    os.environ["DISPATCH_DATABASE_URL"] = url
    os.environ["DISPATCH_ENV_FILE"] = ""
    from app.database import init_db

    try:
        barrier.wait(timeout=60)
        init_db()
        results.put("ok")
    except Exception as exc:
        results.put(f"{type(exc).__name__}: {str(exc).splitlines()[0][:100]}")
