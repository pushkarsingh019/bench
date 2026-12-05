#!/bin/sh
# Remove the service, the command, and the skill links. Leaves the store
# (~/.bench) alone, because that is where every slab, lane and directive lives.
set -e

LABEL="dev.bench"
UNIT_NAME="bench.service"
BIN_DIR="${BENCH_BIN_DIR:-$HOME/.local/bin}"

# The skills to link and the agent roots: shared with install.sh.
. "$(cd "$(dirname "$0")" && pwd)/skills.sh"

case "$(uname -s 2>/dev/null || echo unknown)" in
  Darwin)
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
    ;;
  Linux)
    if command -v systemctl >/dev/null 2>&1; then
      systemctl --user disable --now "$UNIT_NAME" 2>/dev/null || true
    fi
    rm -f "$HOME/.config/systemd/user/$UNIT_NAME"
    if command -v systemctl >/dev/null 2>&1; then
      systemctl --user daemon-reload 2>/dev/null || true
    fi
    ;;
  *)
    echo "bench: stop the daemon yourself if it is running." >&2
    ;;
esac

rm -f "$BIN_DIR/bench"
for root in $SKILL_ROOTS; do
  for skill in $SKILLS; do
    # Only ever a symlink install.sh made; never a directory someone else owns.
    if [ -L "$root/$skill" ]; then rm -f "$root/$skill"; fi
  done
done
PI_EXT="${BENCH_PI_EXTENSIONS:-$HOME/.pi/agent/extensions}/bench-steer.ts"
if [ -L "$PI_EXT" ]; then rm -f "$PI_EXT"; fi

echo "bench: removed. Your slabs are still in ${BENCH_HOME:-$HOME/.bench}."
