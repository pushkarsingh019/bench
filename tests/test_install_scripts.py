"""install.sh / uninstall.sh against a throwaway HOME.

Never touches the real home, launchd or systemd: HOME is a temp directory and
`launchctl`, `systemctl`, `loginctl`, `tailscale` and `uv` are stubs first on
PATH that only record their arguments.
"""

from __future__ import annotations

import os
import platform
import plistlib
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SYSTEM = platform.system()

pytestmark = pytest.mark.skipif(
    SYSTEM not in ("Darwin", "Linux")
    or shutil.which("sh") is None
    or not (ROOT / ".venv" / "bin" / "python").exists(),
    reason="needs macOS or Linux, sh, and the project's .venv",
)

STUBS = ("launchctl", "systemctl", "loginctl", "tailscale", "uv")
# Both supervisor branches run on either OS: a stub `uname` picks the branch.
SYSTEMS = ("Darwin", "Linux")
AGENT_ROOTS = (".claude/skills", ".codex/skills", ".agents/skills", ".pi/agent/skills")


def _env(tmp_path: Path, system: str) -> dict[str, str]:
    home = tmp_path / "home"
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir()
    for name in STUBS:
        stub = stub_dir / name
        # `launchctl print` must fail so the bootout wait loop ends at once.
        body = 'case "$1" in print) exit 1 ;; esac\n' if name == "launchctl" else ""
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{tmp_path}/calls.log"\n{body}exit 0\n')
        stub.chmod(0o755)
    uname = stub_dir / "uname"
    uname.write_text(f"#!/bin/sh\necho {system}\n")
    uname.chmod(0o755)
    for rel in AGENT_ROOTS:
        (home / rel).mkdir(parents=True)
    return {
        "HOME": str(home),
        "PATH": f"{stub_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "BENCH_UV": str(stub_dir / "uv"),
        "BENCH_BIND": "local",
        "BENCH_WAIT_SECONDS": "0",
    }


def _run(script: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", str(ROOT / "scripts" / script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("system", SYSTEMS)
def test_install_then_uninstall_round_trip(tmp_path, system):
    env = _env(tmp_path, system)
    home = Path(env["HOME"])
    service = (
        home / "Library/LaunchAgents/dev.bench.plist"
        if system == "Darwin"
        else home / ".config/systemd/user/bench.service"
    )

    done = _run("install.sh", env)
    assert done.returncode == 0, done.stdout + done.stderr

    for rel in AGENT_ROOTS:
        link = home / rel / "bench"
        assert link.is_symlink() and link.resolve() == ROOT / "skill" / "bench"
        assert (link / "SKILL.md").exists()
    launcher = home / ".local/bin/bench"
    assert os.access(launcher, os.X_OK)
    assert f'BENCH_PROJECT="{ROOT}"' in launcher.read_text()
    if system == "Darwin":
        plist = plistlib.loads(service.read_bytes())
        assert plist["ProgramArguments"][-1] == "bench.server"
        assert plist["EnvironmentVariables"]["BENCH_BIND"] == "local"
        assert plist["EnvironmentVariables"]["BENCH_PORT"] == "7778"
    else:
        text = service.read_text()
        assert "-m bench.server" in text
        assert "Environment=BENCH_BIND=local" in text and "Environment=BENCH_PORT=7778" in text
    assert (home / ".bench").is_dir()
    calls = (tmp_path / "calls.log").read_text()
    assert ("launchctl bootstrap" in calls) if system == "Darwin" else ("systemctl --user restart bench.service" in calls)

    (home / ".bench" / "keep.txt").write_text("slab data")
    done = _run("uninstall.sh", env)
    assert done.returncode == 0, done.stdout + done.stderr

    for rel in AGENT_ROOTS:
        assert not (home / rel / "bench").exists()
        assert (home / rel).is_dir()
    assert not launcher.exists()
    assert not service.exists()
    assert (home / ".bench" / "keep.txt").read_text() == "slab data"
