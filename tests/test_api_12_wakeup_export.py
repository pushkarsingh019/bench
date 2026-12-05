"""Seam 1, ticket 12: `bench steer --wait/--then` and `bench export`."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time

from conftest import REPO, base_env


def send(bench, *drafts, slug="demo"):
    resp = bench.post(f"/api/ui/slabs/{slug}/directives/send", {"drafts": list(drafts)})
    assert resp.status == 200, resp.text
    return resp.json()


def start_cli(bench, *args):
    env = base_env(bench.home, bench.log_dir)
    env["BENCH_PORT"] = str(bench.port)
    return subprocess.Popen([sys.executable, "-m", "bench.cli", *args], cwd=str(REPO), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_steer_wait_wakes_on_send_and_runs_then_with_the_payload(bench, tmp_path):
    bench.open(name="demo")
    assert bench.cli("log", "--slab", "demo", "--id", "root", "--score", "0.5").returncode == 0
    out_file = tmp_path / "payload.json"
    env_file = tmp_path / "slab.txt"
    proc = start_cli(bench, "steer", "--slab", "demo", "--wait", "--timeout", "1",
                     "--then", f"cat > {out_file}; printf %s \"$BENCH_SLAB\" > {env_file}; exit 7")
    time.sleep(1.5)  # let it settle into the long poll
    assert proc.poll() is None, proc.communicate()
    sent_at = time.monotonic()
    send(bench, {"type": "cut", "lanes": ["root"], "note": "stop root"})
    proc.wait(timeout=10)
    woke = time.monotonic() - sent_at
    assert proc.returncode == 7, proc.communicate()  # exits with CMD's status
    assert woke < 2.5, woke
    payload = json.loads(out_file.read_text())
    assert payload["slab"] == "demo"
    assert payload["changed"] is True
    assert payload["directives"] and payload["directives"][0]["type"] == "cut"
    assert env_file.read_text() == "demo"


def test_steer_wait_reports_undelivered_directives_at_once(bench):
    bench.open(name="demo")
    send(bench, {"type": "cut", "families": ["mlp"]})
    out = bench.cli("steer", "--slab", "demo", "--wait", "--timeout", "1", "--json")
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["directives"][0]["type"] == "cut"


def test_steer_wait_times_out_with_exit_0_and_skips_then(bench, tmp_path):
    bench.open(name="demo")
    marker = tmp_path / "ran"
    started = time.monotonic()
    out = bench.cli("steer", "--slab", "demo", "--wait", "--timeout", "0.03", "--then", f"touch {marker}")
    assert out.returncode == 0, out.stderr
    assert 1.0 < time.monotonic() - started < 15
    assert "no directive arrived" in out.stdout
    assert not marker.exists()


def test_export_writes_a_self_contained_directory(bench, project, tmp_path):
    bench.open(name="demo")
    (project / "model.py").write_text("def f(x):\n    return x * 2\n")
    for args in (("--id", "root", "--score", "0.5", "--src", "model.py"),
                 ("--id", "a", "--parent", "root", "--score", "0.6", "--src", "model.py"),
                 ("--id", "b", "--parent", "root", "--score", "0.4")):
        out = bench.cli("log", "--slab", "demo", *args, cwd=project)
        assert out.returncode == 0, out.stderr
    assert bench.cli("chapter", "Wave 2", "--summary", "next idea", "--slab", "demo").returncode == 0
    send(bench, {"type": "cut", "lanes": ["b"], "note": "dead end"})

    dest = tmp_path / "exp"
    out = bench.cli("export", "--slab", "demo", "--out", str(dest))
    assert out.returncode == 0, out.stderr

    meta = json.loads((dest / "export.json").read_text())
    assert meta["format_version"] == 1 and meta["slab"] == "demo" and meta["counts"]["lanes"] == 3
    for rel in ("ledger/lanes.jsonl", "ledger/seals.jsonl", "ledger/chapters.jsonl", "ledger/directives.jsonl",
                "ledger/tickets.jsonl", "ledger/meta.json", "ledger/tiers.json", "derived/projection.json",
                "derived/directives.json", "derived/stratigraphy.json", "artifacts/manifest.json", "README.md"):
        assert (dest / rel).is_file(), rel
    lanes = [json.loads(line) for line in (dest / "ledger/lanes.jsonl").read_text().splitlines()]
    assert sum(1 for r in lanes if r["type"] == "lane") == 3
    assert len(json.loads((dest / "derived/projection.json").read_text())["lanes"]) == 3
    assert json.loads((dest / "derived/directives.json").read_text())[0]["type"] == "cut"
    assert len((dest / "ledger/chapters.jsonl").read_text().splitlines()) == 1

    manifest = json.loads((dest / "artifacts/manifest.json").read_text())
    entry = manifest["a"][0]
    assert entry["role"] == "src" and entry["name"] == "model.py"
    data = (dest / "artifacts" / entry["path"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == entry["sha256"]
    assert data == (project / "model.py").read_bytes()
    assert "demo" in (dest / "README.md").read_text()

    again = bench.cli("export", "--slab", "demo", "--out", str(dest))
    assert again.returncode == 1 and "not empty" in again.stderr
    assert bench.cli("export", "--slab", "demo", "--out", str(dest), "--force").returncode == 0
