"""Test harness for seam 1: the HTTP API and the CLI.

Every server here is a real `bench serve` process, reached only over HTTP.

Isolation, so many pytest runs can share this machine (and a real daemon):
* Each server binds port 0 (the OS picks a free port, no race) and the harness
  reads the bound port from the server's log line, then checks `/api/health`
  reports this test's own temp store.
* Each server's store is a fresh temp directory (`BENCH_HOME`). Nothing ever
  touches `~/.bench` or port 7778.
* The test process's own environment is scrubbed of `BENCH_*` and pointed at a
  temp store, and every CLI call sets `BENCH_NO_AUTOSTART=1`, so a CLI that
  finds a closed port fails loudly instead of spawning a daemon. The one test
  that exercises auto-start opts in explicitly and kills its daemon.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
REAL_PORT = 7778


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Response:
    def __init__(self, status: int, headers: dict, body: bytes):
        self.status = status
        self.headers = headers
        self.body = body

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")

    def json(self):
        return json.loads(self.body)


def base_env(home: Path, log_dir: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("BENCH_")}
    env.update({
        "BENCH_HOME": str(home),
        "BENCH_HOST": "127.0.0.1",
        "BENCH_LOG_DIR": str(log_dir),
        "BENCH_NO_AUTOSTART": "1",
        "PYTHONUNBUFFERED": "1",
    })
    return env


def run_bench(*args, port: int, home: Path, log_dir: Path, cwd: Path | None = None,
              env: dict | None = None, autostart: bool = False, timeout: float = 60):
    """Run the `bench` CLI against an explicit port and store (both required,
    so a call can never fall back to the real daemon)."""
    assert port != REAL_PORT, "tests must never talk to the real daemon port"
    environ = base_env(home, log_dir)
    environ["BENCH_PORT"] = str(port)
    if cwd is not None:
        environ["BENCH_CWD"] = str(cwd)
    if autostart:
        environ.pop("BENCH_NO_AUTOSTART")
    environ.update(env or {})
    return subprocess.run(
        [sys.executable, "-m", "bench.cli", *args],
        cwd=str(REPO),
        env=environ,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


class BenchServer:
    """A `bench serve` process with its own temp store, reachable only over HTTP."""

    def __init__(self, root: Path):
        self.root = root
        self.home = root / "home"
        self.log_dir = root / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.port: int | None = None
        self.proc: subprocess.Popen | None = None
        self._starts = 0
        self.start()

    # -- process lifetime -------------------------------------------------
    def start(self) -> None:
        self._starts += 1
        # The log goes to a file, never a pipe nobody reads (a full pipe hangs the server).
        self.log_path = self.root / f"server-{self._starts}.log"
        env = base_env(self.home, self.log_dir)
        env["BENCH_PORT"] = "0"
        with open(self.log_path, "wb") as log:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "bench.cli", "serve"],
                cwd=str(REPO), env=env, stdout=log, stderr=subprocess.STDOUT,
            )
        self.port = self._await_port()
        assert self.port != REAL_PORT
        health = self.get("/api/health").json()
        assert Path(health["home"]).resolve() == self.home.resolve(), health
        assert health["pid"] == self.proc.pid

    def _await_port(self, timeout: float = 20.0) -> int:
        deadline = time.time() + timeout
        pattern = re.compile(r"listening on http://127\.0\.0\.1:(\d+)")
        while time.time() < deadline:
            text = self.log_path.read_text(errors="replace")
            match = pattern.search(text)
            if match:
                return int(match.group(1))
            if self.proc.poll() is not None:
                raise RuntimeError(f"bench server exited early:\n{text}")
            time.sleep(0.05)
        raise RuntimeError("bench server never reported its port")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def restart(self) -> None:
        self.stop()
        self.start()

    # -- HTTP -------------------------------------------------------------
    def request(self, method: str, path: str, body=None, raw: bytes | None = None,
                timeout: float = 10.0) -> Response:
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            headers = {}
            payload = raw
            if body is not None:
                payload = json.dumps(body).encode("utf-8")
            if payload is not None:
                headers["Content-Type"] = "application/json"
                headers["Content-Length"] = str(len(payload))
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            return Response(resp.status, dict(resp.getheaders()), resp.read())
        finally:
            conn.close()

    def get(self, path: str, **kw) -> Response:
        return self.request("GET", path, **kw)

    def post(self, path: str, body=None, **kw) -> Response:
        return self.request("POST", path, body=body if body is not None else {}, **kw)

    # -- bench vocabulary -------------------------------------------------
    def cli(self, *args, cwd: Path | None = None, env: dict | None = None):
        return run_bench(*args, port=self.port, home=self.home, log_dir=self.log_dir, cwd=cwd, env=env)

    def open(self, **body) -> dict:
        resp = self.post("/api/agent/slabs/open", body)
        assert resp.status == 200, resp.text
        return resp.json()

    def log(self, slug: str, **body) -> Response:
        return self.post(f"/api/agent/slabs/{slug}/lanes", body)

    def slab(self, slug: str) -> dict:
        resp = self.get(f"/api/ui/slabs/{slug}")
        assert resp.status == 200, resp.text
        return resp.json()

    def lane(self, slug: str, lane_id: str) -> dict:
        return next(lane for lane in self.slab(slug)["lanes"] if lane["id"] == lane_id)


@pytest.fixture(autouse=True)
def _isolated_environment(tmp_path_factory, monkeypatch):
    """No test process ever sees a real BENCH_* setting or the real store."""
    for key in list(os.environ):
        if key.startswith("BENCH_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("BENCH_HOME", str(tmp_path_factory.mktemp("isolated-home")))
    monkeypatch.setenv("BENCH_NO_AUTOSTART", "1")


@pytest.fixture
def bench(tmp_path):
    server = BenchServer(tmp_path / "bench")
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def project(tmp_path):
    """A project directory standing in for the user's repo."""
    d = tmp_path / "project"
    d.mkdir()
    return d
