"""Where Bench keeps its store and which address it serves on.

Every location and address is overridable from the environment, so a test (or
a second Bench) never touches the real store `~/.bench` or port `7778`:

* `BENCH_HOME` — the store directory (default `~/.bench`).
* `BENCH_PORT` — the port (default `7778`). `0` asks the OS for a free port;
  the server logs the port it actually bound.
* `BENCH_HOST` — bind exactly this address (and have the CLI dial it). Wins
  over everything else.
* `BENCH_BIND` — `auto` (tailnet if up, else localhost), `tailnet`, `local`.
* `BENCH_LOG_DIR` — where an auto-started daemon writes its log (default
  `$BENCH_HOME/logs`).
* `BENCH_NO_AUTOSTART` — when set, the CLI never starts a daemon; a closed port
  is an error instead.
* `BENCH_SLAB` — the slab `bench log` writes to when `--slab` is omitted.
* `BENCH_CWD` — the directory the user is standing in, when the CLI is run
  through `uv run --directory` (which moves the process into Bench's repo).
* `BENCH_SSE_BACKLOG` — how many unread live events one browser tab may have
  queued before the daemon drops it (default 512; it reconnects and re-syncs).
"""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_PORT = 7778
DEFAULT_HOME = "~/.bench"


def bench_home() -> Path:
    return Path(os.environ.get("BENCH_HOME") or DEFAULT_HOME).expanduser()


def bench_port() -> int:
    raw = os.environ.get("BENCH_PORT")
    return int(raw) if raw not in (None, "") else DEFAULT_PORT


def log_dir() -> Path:
    override = os.environ.get("BENCH_LOG_DIR")
    return Path(override).expanduser() if override else bench_home() / "logs"


def autostart_allowed() -> bool:
    return not os.environ.get("BENCH_NO_AUTOSTART")


def user_cwd() -> Path:
    from_env = os.environ.get("BENCH_CWD")
    return Path(from_env).expanduser().resolve() if from_env else Path.cwd()


def sse_backlog() -> int:
    raw = os.environ.get("BENCH_SSE_BACKLOG")
    return max(1, int(raw)) if raw not in (None, "") else 512
