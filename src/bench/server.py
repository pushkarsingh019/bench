"""The Bench daemon: plain HTTP, standard library only.

This file is transport: parse the request, find the route, send the answer.
Routes live in `bench.api_agent` (`/api/agent/*`) and `bench.api_ui`
(`/api/ui/*`); add a route there, not here. The only routes defined here are
neutral ones that belong to neither seam:

* `GET /api/health` — liveness for `bench status` and the CLI's auto-start.
* `GET /` and `GET /static/*` — the vanilla web frontend in `bench/web/`.
* `GET /api/events` — the SSE stream (`bench.events`; publish with `app.events.publish`).
"""

from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from bench import __version__, api_agent, api_ui, events, projection
from bench.config import bench_home, bench_port
from bench.store import MAX_BODY_BYTES, Invalid, SlabNotFound, Store

WEB_DIR = Path(__file__).resolve().parent / "web"


class BadRequest(Exception):
    pass


class App:
    """Everything a handler may touch: the store and this process's identity."""

    def __init__(self, home: Path):
        self.store = Store(home)
        self.home = Path(home)
        self.boot = uuid.uuid4().hex
        self.started_at = time.time()
        self.events = events.Broadcaster()


def health(app, params, body, query):
    return 200, {
        "ok": True,
        "service": "bench",
        "version": __version__,
        "home": str(app.home),
        "pid": os.getpid(),
        "boot": app.boot,
        "sse_clients": app.events.count(),
        "slabs": [projection.slab_summary(app.store.read(s)) for s in app.store.slugs()],
    }


NEUTRAL_ROUTES = [
    ("GET", r"/api/health", health),
]


def compile_routes(*tables):
    return [(method, re.compile(pattern + r"\Z"), handler) for table in tables for method, pattern, handler in table]


ROUTES = compile_routes(NEUTRAL_ROUTES, events.ROUTES, api_agent.ROUTES, api_ui.ROUTES)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "bench"

    @property
    def app(self) -> App:
        return self.server.app

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    # -- responses --------------------------------------------------------

    def _send(self, status: int, body: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict):
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

    def _error(self, status: int, message: str):
        self._json(status, {"error": message})

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            raise BadRequest("Content-Length is not a number") from None
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:  # ticket 04: refuse before reading it
            self.close_connection = True
            raise BadRequest(f"request body is {length} bytes; the limit is {MAX_BODY_BYTES} bytes")
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise BadRequest("request body is not JSON") from None
        if not isinstance(body, dict):
            raise BadRequest("request body must be a JSON object")
        return body

    # -- routing ----------------------------------------------------------

    def _dispatch(self, method: str):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            body = self._body() if method == "POST" else {}
            if not path.startswith("/api/"):
                if method in ("GET", "HEAD"):
                    return self._static(path)
                return self._error(405, f"{method} not allowed on {path}")
            allowed = []
            for route_method, pattern, handler in ROUTES:
                match = pattern.match(path)
                if not match:
                    continue
                if route_method != ("GET" if method == "HEAD" else method):
                    allowed.append(route_method)
                    continue
                if getattr(handler, "raw", False):
                    # A raw handler (e.g. the SSE stream, ticket 02) writes its
                    # own response through the request handler.
                    return handler(self, match.groupdict(), parse_qs(parsed.query))
                status, payload = handler(self.app, match.groupdict(), body, parse_qs(parsed.query))
                return self._json(status, payload)
            if allowed:
                return self._error(405, f"{method} not allowed on {path}")
            return self._error(404, f"no such endpoint: {path}")
        except (BadRequest, Invalid) as exc:
            return self._error(400, str(exc))
        except SlabNotFound as exc:
            return self._error(404, str(exc))
        except BrokenPipeError:
            pass
        except Exception as exc:  # one bad request never takes the daemon down
            self.log_error("%s", repr(exc))
            try:
                self._error(500, str(exc))
            except Exception:
                pass

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_POST(self):
        self._dispatch("POST")

    # -- static -----------------------------------------------------------

    def _static(self, path: str):
        if path in ("/", "/index.html"):
            name = "index.html"
        elif path.startswith("/static/"):
            name = path[len("/static/"):]
        else:
            return self._error(404, f"not found: {path}")
        target = (WEB_DIR / name).resolve()
        if WEB_DIR not in target.parents or not target.is_file():
            return self._error(404, f"not found: {path}")
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)


class BenchServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # socketserver's default listen backlog is 5. Agents log in parallel waves,
    # and on macOS a burst that overflows the backlog gets its connections
    # reset (ECONNRESET), so the daemon asks for the OS maximum.
    request_queue_size = socket.SOMAXCONN

    def __init__(self, address, app: App):
        super().__init__(address, Handler)
        self.app = app

    def server_bind(self):
        # Skip the stdlib's reverse-DNS lookup, which can hang under launchd.
        socketserver.TCPServer.server_bind(self)
        self.server_name = self.server_address[0]
        self.server_port = self.server_address[1]


# --- binding: the OS-specific part, kept to these few named helpers ------

#: Not `0.0.0.0`: Bench has no TLS and no login, so the bound address is its
#: only perimeter.
LOCAL_BIND = "127.0.0.1"

#: Where the Tailscale CLI lives when it is not on PATH (launchd's PATH is bare).
TAILSCALE_CLIS = (
    "/usr/local/bin/tailscale",
    "/opt/homebrew/bin/tailscale",
    "/usr/bin/tailscale",
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
)
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


class BindError(RuntimeError):
    """There is no address Bench may bind to, so it will not start."""


def _is_tailscale_ip(value: str) -> bool:
    try:
        return ipaddress.ip_address(value) in _TAILSCALE_NET
    except ValueError:
        return False


def tailscale_cli() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for candidate in TAILSCALE_CLIS:
        if Path(candidate).exists():
            return candidate
    return None


def _interface_addresses() -> list[str]:
    """Every IPv4 address the platform will name, for when the Tailscale CLI is unreachable under launchd."""
    for command in (["/sbin/ifconfig"], ["ifconfig"], ["ip", "-4", "-o", "addr"]):
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.stdout:
            return re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", proc.stdout)
    return []


def tailscale_address() -> str | None:
    cli = tailscale_cli()
    if cli:
        try:
            proc = subprocess.run([cli, "ip", "-4"], capture_output=True, text=True, timeout=3)
            if proc.returncode == 0:
                for token in proc.stdout.split():
                    if _is_tailscale_ip(token):
                        return token
        except (OSError, subprocess.SubprocessError):
            pass
    for addr in _interface_addresses():
        if _is_tailscale_ip(addr):
            return addr
    return None


def resolve_host(bind: str | None = None) -> str:
    """The address to bind (server) or dial (CLI).

    `BENCH_HOST` wins. Otherwise `bind` (or `BENCH_BIND`): `local` is
    localhost, `tailnet` is the tailnet address or an error, `auto` is the
    tailnet when it is up and localhost when it is not.
    """
    override = os.environ.get("BENCH_HOST")
    if override:
        return override
    mode = (bind or os.environ.get("BENCH_BIND") or "auto").strip().lower()
    if mode not in ("auto", "tailnet", "local"):
        raise BindError(f"bind must be auto, tailnet or local; got {mode!r}")
    if mode == "local":
        return LOCAL_BIND
    tailnet = tailscale_address()
    if tailnet:
        return tailnet
    if mode == "tailnet":
        raise BindError("no tailscale address found; bring Tailscale up or use --bind local")
    return LOCAL_BIND


def serve(port: int | None = None, bind: str | None = None, home: Path | None = None) -> int:
    """Run the daemon in the foreground until interrupted."""
    port = bench_port() if port is None else port
    home = (home or bench_home()).expanduser()
    try:
        host = resolve_host(bind)
    except BindError as exc:
        sys.stderr.write(f"bench: {exc}\n")
        return 1
    try:
        server = BenchServer((host, port), App(home))
    except OSError as exc:
        sys.stderr.write(f"bench: cannot listen on {host}:{port}: {exc}\n")
        return 1
    bound_host, bound_port = server.server_address[:2]
    # Tests and the CLI read this line to learn the port when BENCH_PORT=0.
    sys.stderr.write(f"bench: store {home}\n")
    sys.stderr.write(f"bench: listening on http://{bound_host}:{bound_port}\n")
    sys.stderr.flush()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
