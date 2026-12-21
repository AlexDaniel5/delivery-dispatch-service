#!/bin/sh
# usage: start.sh PORT WORKERS [API_KEYS]
cd /tmp/claude-1000/s/524240135651/scratchpad/repo-copy
export DISPATCH_DATABASE_URL=postgresql+psycopg://audit:audit@127.0.0.1:55432/agent_sec
export DISPATCH_API_KEYS="${3:-}"
exec /tmp/claude-1000/s/524240135651/scratchpad/venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port $1 --workers $2 > /tmp/claude-1000/s/524240135651/scratchpad/work-sec/server_$1.log 2>&1
