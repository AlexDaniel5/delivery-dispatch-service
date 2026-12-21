#!/bin/sh
cd /tmp/claude-1000/s/524240135651/scratchpad/repo-copy
export DISPATCH_DATABASE_URL=postgresql+psycopg://audit:audit@127.0.0.1:55999/agent_sec
exec /tmp/claude-1000/s/524240135651/scratchpad/venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 58734 > /tmp/claude-1000/s/524240135651/scratchpad/work-sec/server_58734.log 2>&1
