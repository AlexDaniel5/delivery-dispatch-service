"""ASGI entry point for the commit-order prototype: ``tools.audit.events.patched_app:app``."""

from tools.audit.events.commit_order import install

install()

from app.main import app  # noqa: E402

__all__ = ["app"]
