FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install dependencies first (better layer caching).
COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install --no-cache-dir ".[postgres]"

# Migration tooling (run as a separate step: see docker-compose.yml).
COPY alembic.ini ./
COPY migrations ./migrations

# Run as a non-root user. The SQLite fallback (local trials only) needs a
# writable directory; production must set DISPATCH_DATABASE_URL to PostgreSQL
# (DISPATCH_ENVIRONMENT=production refuses SQLite).
RUN useradd --create-home --uid 10001 appuser \
    && mkdir /data && chown appuser /data
ENV DISPATCH_DATABASE_URL=sqlite:////data/dispatch.db
USER appuser

EXPOSE 8000

# Liveness only (/health never touches the database); orchestrators should use
# /ready for readiness. No curl in the slim image, so use Python.
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status != 200)"]

# Exec form: uvicorn is PID 1 and receives SIGTERM directly. On shutdown it
# stops accepting, closes WebSockets (1001) and waits up to 10 s for requests.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--timeout-graceful-shutdown", "10", "--no-access-log"]
