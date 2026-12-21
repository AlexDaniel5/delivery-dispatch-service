"""Start and stop real uvicorn servers for the audit tools.

The servers run the application from this checkout, on a free local port, with
the environment from :func:`tools.audit._db.child_env`. Only processes started
here are ever signalled.
"""

from __future__ import annotations

import contextlib
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[2]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class Server:
    proc: subprocess.Popen[bytes]
    port: int
    log_path: Path

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}"

    def log_tail(self, lines: int = 30) -> str:
        return "\n".join(self.log_path.read_text(errors="replace").splitlines()[-lines:])

    def terminate(self, timeout: float = 20.0) -> float:
        """SIGTERM and wait; returns seconds until exit (kills after ``timeout``)."""
        start = time.monotonic()
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
                return float("inf")
        return time.monotonic() - start


def start_server(env: dict[str, str], *, workers: int = 1, wait_ready: bool = True) -> Server:
    port = free_port()
    fd, log = tempfile.mkstemp(prefix="dds-audit-uvicorn-", suffix=".log")
    os.close(fd)
    cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1"]
    cmd += ["--port", str(port), "--workers", str(workers), "--no-access-log"]
    with open(log, "wb") as out:
        proc = subprocess.Popen(cmd, cwd=REPO, env=env, stdout=out, stderr=subprocess.STDOUT)
    server = Server(proc, port, Path(log))
    if wait_ready:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"server exited early:\n{server.log_tail()}")
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(server.url + "/ready", timeout=2).status_code == 200:
                    return server
            time.sleep(0.2)
        server.terminate()
        raise RuntimeError(f"server not ready after 30s:\n{server.log_tail()}")
    return server


@contextlib.contextmanager
def running_server(env: dict[str, str], *, workers: int = 1) -> Iterator[Server]:
    server = start_server(env, workers=workers)
    try:
        yield server
    finally:
        server.terminate()
        with contextlib.suppress(OSError):
            server.log_path.unlink()
