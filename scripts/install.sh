#!/bin/sh
# Install Bench: a supervised daemon, one `bench` command, and the agent skills.
#
# Everything here uses absolute paths on purpose. A service manager runs with a
# minimal PATH that does not include ~/.local/bin, where uv usually lives.
#
# The daemon is plain Python and runs anywhere Python does. Only the
# supervision differs, so only that part branches: launchd on macOS, a systemd
# user unit on Linux, and printed instructions anywhere else.
#
# Settings (all optional, from the environment):
#   BENCH_PORT            port (default 7778)
#   BENCH_HOME            the store (default ~/.bench); never touched by uninstall
#   BENCH_BIND            tailnet | local (default: tailnet if Tailscale is up)
#   BENCH_BIN_DIR         where the `bench` command goes (default ~/.local/bin)
#   BENCH_SKILL_ROOTS     agent skills directories (see SKILL_ROOTS below)
#   BENCH_UV              path to uv, if it lives somewhere unusual
#   BENCH_ALLOW_PROTECTED install from ~/Documents etc. anyway (macOS)
#   BENCH_WAIT_SECONDS    how long to wait for the daemon (default 60; 0 = don't check)

set -e

PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
OS="$(uname -s 2>/dev/null || echo unknown)"
PORT="${BENCH_PORT:-7778}"
DATA_DIR="${BENCH_HOME:-$HOME/.bench}"
LABEL="dev.bench"
UNIT_NAME="bench.service"
BIN_DIR="${BENCH_BIN_DIR:-$HOME/.local/bin}"
WAIT_SECONDS="${BENCH_WAIT_SECONDS:-60}"

# The skills to link and the agent roots to link them into: scripts/skills.sh.
. "$PROJECT/scripts/skills.sh"

# --- uv -------------------------------------------------------------------

find_uv() {
  if [ -n "$BENCH_UV" ]; then
    echo "$BENCH_UV"
    return
  fi
  for candidate in "$HOME/.local/bin/uv" /opt/homebrew/bin/uv /usr/local/bin/uv /usr/bin/uv; do
    if [ -x "$candidate" ]; then
      echo "$candidate"
      return
    fi
  done
  command -v uv 2>/dev/null || true
}

UV="$(find_uv)"
if [ -z "$UV" ] || [ ! -x "$UV" ]; then
  cat >&2 <<'UVEOF'
install: no uv found.

Bench pins its own Python with uv rather than borrowing the system one.
Install it, then run this script again:

    curl -LsSf https://astral.sh/uv/install.sh | sh

If uv is installed somewhere unusual, point at it: BENCH_UV=/path/to/uv
UVEOF
  exit 1
fi

# --- where the project may live -------------------------------------------

# macOS protects ~/Documents, ~/Desktop and ~/Downloads behind TCC. A process
# launchd starts has no way to answer the permission prompt, so opening a file
# under one of them blocks forever: the daemon would bind its port, never
# listen, and log nothing. Catch that here rather than at 3am after a reboot.
if [ "$OS" = "Darwin" ]; then
  case "$PROJECT/" in
    "$HOME"/Documents/*|"$HOME"/Desktop/*|"$HOME"/Downloads/*)
      if [ -z "$BENCH_ALLOW_PROTECTED" ]; then
        cat >&2 <<PROTECTEDEOF
install: the project is at
    $PROJECT
which is inside a directory macOS protects (Documents, Desktop, Downloads).

A launchd agent cannot read from there — it would start, bind the port, and
then hang before ever accepting a connection, with an empty log. Install from
a copy somewhere launchd can reach (keep developing here if you like):

    mkdir -p ~/code
    rsync -a --delete --exclude .venv "$PROJECT/" ~/code/bench/
    cd ~/code/bench && sh scripts/install.sh

If you have instead granted Full Disk Access to
    $PROJECT/.venv/bin/python
in System Settings > Privacy & Security, re-run with BENCH_ALLOW_PROTECTED=1.
PROTECTEDEOF
        exit 1
      fi
      echo "bench: WARNING — installing from a TCC-protected directory because BENCH_ALLOW_PROTECTED is set" >&2
      ;;
  esac
fi

echo "bench: project   $PROJECT"
echo "bench: platform  $OS"
echo "bench: uv        $UV"
echo "bench: port      $PORT"
echo "bench: store     $DATA_DIR"

mkdir -p "$DATA_DIR" "$BIN_DIR"

# --- the environment ------------------------------------------------------

# A venv carries absolute paths in the shebang of every console script, so one
# built somewhere else (e.g. copied from ~/Documents) is quietly broken: the
# shebang points at an interpreter that no longer exists. `uv sync` will not
# notice, because the package versions still match.
if [ -x "$PROJECT/.venv/bin/python" ]; then
  BUILT_FOR="$(sed -n '1s|^#!\(.*\)/\.venv/bin/python.*|\1|p' "$PROJECT/.venv/bin/bench" 2>/dev/null || true)"
  if [ -n "$BUILT_FOR" ] && [ "$BUILT_FOR" != "$PROJECT" ]; then
    echo "bench: the environment was built for $BUILT_FOR; rebuilding it here"
    rm -rf "$PROJECT/.venv"
  fi
fi

echo "bench: building the pinned environment"
"$UV" sync --project "$PROJECT" --quiet

PYTHON="$PROJECT/.venv/bin/python"
if [ ! -x "$PYTHON" ]; then
  echo "install: uv sync did not produce $PYTHON" >&2
  exit 1
fi

LOG_DIR="$(BENCH_HOME="$DATA_DIR" "$PYTHON" -c 'from bench.config import log_dir; print(log_dir())')"
mkdir -p "$LOG_DIR"
echo "bench: logs      $LOG_DIR"

# --- the address the daemon binds ------------------------------------------

# The address is Bench's only perimeter: there is no TLS and no login. So the
# choice is made once, here, and baked into both the service and the command,
# rather than being re-guessed at every boot.
#
#   tailnet — reachable from your other machines over Tailscale
#   local   — 127.0.0.1, this machine only
BIND_MODE="${BENCH_BIND:-}"
TAILNET_ADDR=""
if [ "$BIND_MODE" != "local" ]; then
  TAILNET_ADDR="$("$PYTHON" -c 'from bench.server import tailscale_address; print(tailscale_address() or "")' 2>/dev/null || true)"
fi
if [ -z "$BIND_MODE" ] || [ "$BIND_MODE" = "auto" ]; then
  if [ -n "$TAILNET_ADDR" ]; then BIND_MODE=tailnet; else BIND_MODE=local; fi
fi
case "$BIND_MODE" in
  tailnet|local) ;;
  *) echo "install: BENCH_BIND must be tailnet or local; got $BIND_MODE" >&2; exit 1 ;;
esac

if [ "$BIND_MODE" = "tailnet" ] && [ -z "$TAILNET_ADDR" ]; then
  echo "bench: BENCH_BIND=tailnet but Tailscale is not up; the daemon will fail until it is" >&2
fi

if [ "$BIND_MODE" = "tailnet" ]; then
  URL_HOST="${TAILNET_ADDR:-<tailnet address>}"
  echo "bench: bind      tailnet — reachable from your tailnet"
else
  URL_HOST="localhost"
  echo "bench: bind      local — this machine only"
  if [ -z "$TAILNET_ADDR" ]; then
    echo "bench:           (install Tailscale and re-run to browse it from another machine)"
  fi
fi
echo "bench: url       http://$URL_HOST:$PORT"

# --- the `bench` command ---------------------------------------------------

echo "bench: installing the bench command -> $BIN_DIR/bench"
# Generated rather than symlinked: a symlinked wrapper cannot tell where the
# project is. It also carries the bind decision and port, so the command dials
# exactly where the service listens.
cat > "$BIN_DIR/bench" <<LAUNCHEREOF
#!/bin/sh
BENCH_PROJECT="$PROJECT"
BENCH_BIND="\${BENCH_BIND:-$BIND_MODE}"
BENCH_PORT="\${BENCH_PORT:-$PORT}"
BENCH_HOME="\${BENCH_HOME:-$DATA_DIR}"
export BENCH_PROJECT BENCH_BIND BENCH_PORT BENCH_HOME
exec "$PROJECT/scripts/bench" "\$@"
LAUNCHEREOF
chmod +x "$BIN_DIR/bench"

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "bench: NOTE — $BIN_DIR is not on your PATH. Add it, or call $BIN_DIR/bench." >&2 ;;
esac

# --- the skills ------------------------------------------------------------

# The skills ship with the daemon they drive, so the repo holds the one copy
# and every agent points at it. Editing the repo updates them all.
LINKED=0
for root in $SKILL_ROOTS; do
  [ -d "$root" ] || continue
  for skill in $SKILLS; do
    target="$root/$skill"
    # A real directory there is somebody else's skill, not a stale link of
    # ours. Say so and leave it.
    if [ -e "$target" ] && [ ! -L "$target" ]; then
      echo "bench: NOTE — $target already exists and is not a link; leaving it alone." >&2
      continue
    fi
    ln -sfn "$PROJECT/skill/$skill" "$target"
    echo "bench: skill     -> $target"
    LINKED=$((LINKED + 1))
  done
done
# pi has no background commands, so its ear for `Send` is an extension that
# holds `bench steer --wait` open. Linked only where pi keeps extensions.
PI_EXTENSIONS="${BENCH_PI_EXTENSIONS:-$HOME/.pi/agent/extensions}"
if [ -d "$PI_EXTENSIONS" ]; then
  if [ -e "$PI_EXTENSIONS/bench-steer.ts" ] && [ ! -L "$PI_EXTENSIONS/bench-steer.ts" ]; then
    echo "bench: NOTE — $PI_EXTENSIONS/bench-steer.ts already exists and is not a link; leaving it alone." >&2
  else
    ln -sfn "$PROJECT/skill/pi/bench-steer.ts" "$PI_EXTENSIONS/bench-steer.ts"
    echo "bench: pi ext    -> $PI_EXTENSIONS/bench-steer.ts"
  fi
fi
if [ "$LINKED" -eq 0 ]; then
  echo "bench: no agent skills directory found. Link it by hand once you have one:" >&2
  echo "bench:   ln -sfn $PROJECT/skill/bench ~/.claude/skills/bench" >&2
fi

# --- supervision ----------------------------------------------------------

install_launchd() {
  PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
  mkdir -p "$HOME/Library/LaunchAgents"

  echo "bench: writing $PLIST"
  cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>

  <!-- The interpreter uv built and pinned for this project, run directly
       rather than through \`uv run\`: at boot the daemon must not depend on the
       network, the uv cache, or a lock held by another uv process. -->
  <key>ProgramArguments</key>
  <array>
    <string>$PROJECT/.venv/bin/python</string>
    <string>-m</string>
    <string>bench.server</string>
  </array>

  <key>WorkingDirectory</key>
  <string>$PROJECT</string>

  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>$BIN_DIR:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>HOME</key>
    <string>$HOME</string>
    <key>BENCH_PORT</key>
    <string>$PORT</string>
    <key>BENCH_HOME</key>
    <string>$DATA_DIR</string>
    <key>BENCH_BIND</key>
    <string>$BIND_MODE</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>

  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>10</integer>

  <key>StandardOutPath</key>
  <string>$LOG_DIR/bench.log</string>
  <key>StandardErrorPath</key>
  <string>$LOG_DIR/bench.log</string>
</dict>
</plist>
PLISTEOF

  echo "bench: (re)loading the launchd agent"
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  # bootout returns before the old agent is fully gone, and a bootstrap in
  # that window fails with "Input/output error" (5). Wait for the label to
  # disappear, then retry the bootstrap a few times.
  i=0
  while launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 && [ $i -lt 20 ]; do
    i=$((i + 1))
    sleep 0.5
  done
  i=0
  until launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null; do
    i=$((i + 1))
    if [ $i -ge 10 ]; then
      echo "bench: launchctl would not load the agent. Try by hand:" >&2
      echo "    launchctl bootstrap gui/$(id -u) $PLIST" >&2
      exit 1
    fi
    sleep 1
  done
  launchctl enable "gui/$(id -u)/$LABEL"
}

install_systemd() {
  UNIT_DIR="$HOME/.config/systemd/user"
  UNIT="$UNIT_DIR/$UNIT_NAME"
  mkdir -p "$UNIT_DIR"

  echo "bench: writing $UNIT"
  cat > "$UNIT" <<UNITEOF
[Unit]
Description=Bench — the steerable optimization ledger for agent loops
After=network.target

[Service]
# The interpreter uv built and pinned for this project, run directly rather
# than through \`uv run\`.
ExecStart=$PROJECT/.venv/bin/python -m bench.server
WorkingDirectory=$PROJECT
Environment=BENCH_PORT=$PORT
Environment=BENCH_HOME=$DATA_DIR
Environment=BENCH_BIND=$BIND_MODE
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=10
StandardOutput=append:$LOG_DIR/bench.log
StandardError=append:$LOG_DIR/bench.log

[Install]
WantedBy=default.target
UNITEOF

  echo "bench: (re)loading the systemd user unit"
  systemctl --user daemon-reload
  systemctl --user enable "$UNIT_NAME" >/dev/null 2>&1 || true
  systemctl --user restart "$UNIT_NAME"

  # Without lingering, the unit stops when the last session ends.
  if command -v loginctl >/dev/null 2>&1; then
    if [ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null)" != "yes" ]; then
      echo "bench: NOTE — the daemon stops when you log out. To keep it running:"
      echo "bench:   sudo loginctl enable-linger $(id -un)"
    fi
  fi
}

manual_instructions() {
  cat <<MANUALEOF

bench: $OS has no supervisor this script knows how to write, so the daemon is
       installed but not started automatically. Run it yourself:

           BENCH_PORT=$PORT BENCH_HOME=$DATA_DIR BENCH_BIND=$BIND_MODE $PYTHON -m bench.server

       Or let the command start it on demand: \`bench open\` and \`bench log\`
       bring the daemon up if the port is closed.
MANUALEOF
}

SUPERVISED=yes
case "$OS" in
  Darwin) install_launchd ;;
  Linux)
    if command -v systemctl >/dev/null 2>&1; then
      install_systemd
    else
      SUPERVISED=no
      manual_instructions
    fi
    ;;
  *)
    SUPERVISED=no
    manual_instructions
    ;;
esac

# --- did it come up -------------------------------------------------------

if [ "$SUPERVISED" = "no" ]; then
  echo
  echo "bench: installed. Start the daemon, then type /bench in your agent."
  exit 0
fi

if [ "$WAIT_SECONDS" -eq 0 ]; then
  echo
  echo "bench: installed (not waiting for the daemon; BENCH_WAIT_SECONDS=0)."
  exit 0
fi

echo "bench: waiting for the port"
i=0
while [ $i -lt "$WAIT_SECONDS" ]; do
  if BENCH_NO_AUTOSTART=1 "$BIN_DIR/bench" status >/dev/null 2>&1; then
    break
  fi
  i=$((i + 1))
  sleep 1
done

echo
BENCH_NO_AUTOSTART=1 "$BIN_DIR/bench" status || {
  echo "bench: the daemon did not come up. Check $LOG_DIR/bench.log" >&2
  exit 1
}
echo
echo "bench: installed. Open http://$URL_HOST:$PORT and type /bench in your agent."
