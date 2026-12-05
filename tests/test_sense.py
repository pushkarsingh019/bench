"""Ticket 18: Private Mechanism Map, opt-in Probe Wagers, and Deep Dive handoff
(`/bench-learn` skill) — pure unit seam + HTTP/CLI/install seam.
"""

from __future__ import annotations

import base64
import json
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

from bench import sense
from test_projection import lane_rec, obs_rec

ROOT = Path(__file__).resolve().parents[1]


# ===========================================================================
# Seam 1: Pure earned-level, spaced regression, calibration & discovery math
# ===========================================================================


def test_compute_level_progression_and_probe_requirement():
    # 0: unseen
    assert sense.compute_level([], seen=False) == {"level": 0, "needs_recheck": False, "last_wave": None}

    # 1: seen / read or skipped ("Just show me")
    assert sense.compute_level([], seen=True)["level"] == 1
    assert sense.compute_level([{"id": "s1", "wave": 1, "skipped": True, "kind": "contrast"}]) == {
        "level": 1,
        "needs_recheck": False,
        "last_wave": 1,
    }

    # 2: 1 correct wager
    c1 = {"id": "w1", "wave": 1, "entry_index": 2, "correct": True, "kind": "contrast"}
    assert sense.compute_level([c1]) == {"level": 2, "needs_recheck": False, "last_wave": 1}

    # 3: 2+ independent correct wagers on same wave
    c2 = {"id": "w2", "wave": 1, "entry_index": 3, "correct": True, "kind": "contrast"}
    assert sense.compute_level([c1, c2]) == {"level": 3, "needs_recheck": False, "last_wave": 1}

    # Duplicate check id does not inflate level
    assert sense.compute_level([c1, c1])["level"] == 2

    # 4: 2+ correct across distinct waves (spaced transfer)
    c3 = {"id": "w3", "wave": 2, "entry_index": 5, "correct": True, "kind": "contrast"}
    assert sense.compute_level([c1, c3]) == {"level": 4, "needs_recheck": False, "last_wave": 2}

    # 3 correct across distinct waves WITHOUT a probe check stays at level 4
    assert sense.compute_level([c1, c2, c3]) == {"level": 4, "needs_recheck": False, "last_wave": 2}

    # 5: 3+ correct across distinct waves INCLUDING an edge/intervention probe check
    c4_probe = {"id": "w4", "wave": 2, "entry_index": 6, "correct": True, "kind": "probe"}
    assert sense.compute_level([c1, c2, c4_probe]) == {"level": 5, "needs_recheck": False, "last_wave": 2}


def test_compute_level_spaced_regression_and_recovery():
    checks = [
        {"id": "w1", "wave": 1, "correct": True, "kind": "contrast"},
        {"id": "w2", "wave": 2, "correct": True, "kind": "contrast"},
    ]
    assert sense.compute_level(checks)["level"] == 4

    # Missed wager on a newer wave -> drops by 1 and sets needs_recheck=True
    miss_w3 = {"id": "w3", "wave": 3, "correct": False, "kind": "contrast"}
    reg = sense.compute_level(checks + [miss_w3])
    assert reg == {"level": 3, "needs_recheck": True, "last_wave": 3}

    # Floor is 1 even after repeated later misses from level 2
    low_reg = sense.compute_level([
        {"id": "a1", "wave": 1, "correct": True, "kind": "contrast"},
        {"id": "a2", "wave": 2, "correct": False, "kind": "contrast"},
        {"id": "a3", "wave": 3, "correct": False, "kind": "contrast"},
    ])
    assert low_reg == {"level": 1, "needs_recheck": True, "last_wave": 3}

    # Passing a re-check on wave >= 3 clears needs_recheck and restores earned level
    recover = {"id": "w4", "wave": 3, "correct": True, "kind": "probe"}
    rec = sense.compute_level(checks + [miss_w3, recover])
    assert rec == {"level": 5, "needs_recheck": False, "last_wave": 3}


def test_calibration_excludes_skipped_just_show_me():
    wagers = [
        {"correct": True, "skipped": False},
        {"correct": False, "skipped": False},
        {"correct": None, "skipped": True},
        {"correct": True, "skipped": False},
        {"correct": None, "skipped": True},
    ]
    assert sense.compute_calibration(wagers) == {"correct": 2, "total": 3, "skipped": 2}


def test_discover_mechanisms_and_deep_dive_command():
    slab = {
        "lane_records": [
            lane_rec("c1", entry=1, family="encoder", wave=1),
            {**obs_rec("c1", 1, score=0.5), "meta": {"axis.loss": "l2", "axis.norm": "batch"}},
            lane_rec("c2", entry=2, family="encoder", wave=2),
            {**obs_rec("c2", 1, score=0.7), "meta": {"axis.loss": "huber", "axis.norm": "batch"}},
        ],
        "chapters": [],
    }
    lane_probes = {
        "c2": [{"probe_id": "rot_inv", "stage": "intrinsic_drive", "scope": "synthetic"}],
    }
    discovered = sense.discover_mechanisms(slab, lane_probes=lane_probes)
    keys = [d["key"] for d in discovered]
    assert keys[0] == "loss"  # varying axis ranked first
    assert "intrinsic_drive" in keys  # probe stage included
    assert "norm" in keys

    pair_cmd = sense.deep_dive_command("demo", lane_a="c1", lane_b="c2", with_sense=True)
    assert pair_cmd == "bench export --slab demo --out /tmp/bench-export-demo --force --with-sense && /bench-learn /tmp/bench-export-demo --a c1 --b c2"
    mech_cmd = sense.deep_dive_command("demo", mechanism="loss", with_sense=True)
    assert mech_cmd == "bench export --slab demo --out /tmp/bench-export-demo --force --with-sense && /bench-learn /tmp/bench-export-demo --mechanism loss"


# ===========================================================================
# Seam 2: HTTP API, strict `/api/ui/*` vs `/api/agent/*` isolation, & export
# ===========================================================================


def _probe_artifact(probe_id: str = "rot_inv", stage: str = "intrinsic_drive") -> dict:
    payload = {
        "schema_version": 1,
        "probe_id": probe_id,
        "scope": "synthetic",
        "stage": stage,
        "intervention": "rotate",
        "control": "identity",
        "fixture_digest": "sha256:fix1",
        "prediction": {"rule": "max_abs_diff <= 1e-6", "preceded_outcome": True},
        "rows": [
            {"case": "b1", "condition": "identity", "x": "s", "value": 0.4, "status": "ok"},
            {"case": "b1", "condition": "rotate", "x": "s", "value": 0.4, "status": "ok"},
        ],
    }
    return {"name": f"{probe_id}.json", "data": base64.b64encode(json.dumps(payload).encode()).decode("ascii")}


def test_sense_http_crud_spaced_regression_and_agent_isolation(bench, tmp_path):
    bench.open(name="sense-demo")
    assert bench.log("sense-demo", id="c1", score=0.50, wave=1, family="enc",
                     slices={"s1": 0.4, "s2": 0.6}, meta={"axis.loss": "l2"}).status == 200
    assert bench.log("sense-demo", id="c2", parents=["c1"], score=0.65, wave=2, family="enc",
                     slices={"s1": 0.7, "s2": 0.6}, meta={"axis.loss": "huber"},
                     probe=[_probe_artifact()]).status == 200

    # 1. GET /api/ui/slabs/{slug}/sense discovers recurring axes & probes, wager_mode defaults False
    r0 = bench.get("/api/ui/slabs/sense-demo/sense")
    assert r0.status == 200, r0.text
    s0 = r0.json()
    assert s0["wager_mode"] is False
    assert s0["calibration"] == {"correct": 0, "total": 0, "skipped": 0}
    disc_keys = [d["key"] for d in s0["discovered"]]
    assert "loss" in disc_keys and "intrinsic_drive" in disc_keys

    # 2. POST settings: toggle wager_mode and save a private note
    r1 = bench.post("/api/ui/slabs/sense-demo/sense/settings", {
        "wager_mode": True,
        "mechanism": "loss",
        "note": "huber helps outlier slice s1",
    })
    assert r1.status == 200, r1.text
    s1 = r1.json()
    assert s1["wager_mode"] is True
    assert s1["mechanisms"]["loss"]["note"] == "huber helps outlier slice s1"
    assert s1["mechanisms"]["loss"]["level"] == 1
    sense_file = bench.home / "slabs" / "sense-demo" / "sense.json"
    assert sense_file.is_file()

    # 3. Record wagers: skip ("Just show me"), wave 1 correct, wave 2 correct, wave 3 miss -> regression
    r_skip = bench.post("/api/ui/slabs/sense-demo/sense/wager", {
        "mechanism": "loss", "lane_a": "c1", "lane_b": "c2", "wave": 1,
        "kind": "contrast", "prompt": "Which slice?", "skipped": True,
    })
    assert r_skip.status == 200
    assert r_skip.json()["calibration"] == {"correct": 0, "total": 0, "skipped": 1}

    assert bench.post("/api/ui/slabs/sense-demo/sense/wager", {
        "mechanism": "loss", "lane_a": "c1", "lane_b": "c2", "wave": 1,
        "kind": "contrast", "prompt": "Which slice?", "choice": "s1", "expected": "s1",
    }).status == 200
    r_w2 = bench.post("/api/ui/slabs/sense-demo/sense/wager", {
        "mechanism": "loss", "lane_a": "c1", "lane_b": "c2", "wave": 2,
        "kind": "contrast", "prompt": "Which slice?", "choice": "s1", "expected": "s1",
    })
    assert r_w2.status == 200
    assert r_w2.json()["mechanisms"]["loss"]["level"] == 4
    assert r_w2.json()["calibration"] == {"correct": 2, "total": 2, "skipped": 1}

    # Later wave miss triggers spaced regression
    r_miss = bench.post("/api/ui/slabs/sense-demo/sense/wager", {
        "mechanism": "loss", "lane_a": "c1", "lane_b": "c2", "wave": 3,
        "kind": "contrast", "prompt": "Which slice?", "choice": "s2", "expected": "s1",
    })
    assert r_miss.status == 200
    s_miss = r_miss.json()
    assert s_miss["mechanisms"]["loss"]["level"] == 3
    assert s_miss["mechanisms"]["loss"]["needs_recheck"] is True
    assert s_miss["calibration"] == {"correct": 2, "total": 3, "skipped": 1}

    # 4. Strict /api/agent/* isolation: agents can NEVER read or write sense.json
    assert bench.get("/api/agent/slabs/sense-demo/sense").status == 404
    assert bench.post("/api/agent/slabs/sense-demo/sense/wager", {"mechanism": "loss", "skipped": True}).status == 404
    assert bench.post("/api/agent/slabs/sense-demo/sense/settings", {"wager_mode": False}).status == 404
    agent_export = bench.get("/api/agent/slabs/sense-demo/export").json()
    assert "sense" not in json.dumps(agent_export) or "huber helps outlier slice s1" not in json.dumps(agent_export)
    health_text = bench.get("/api/health").text
    assert "huber helps outlier slice s1" not in health_text

    # 5. `bench export` omits sense.json by default, includes it ONLY with `--with-sense`
    out_private = tmp_path / "exp-private"
    res1 = bench.cli("export", "--slab", "sense-demo", "--out", str(out_private))
    assert res1.returncode == 0, res1.stderr
    assert not (out_private / "sense.json").exists()
    assert json.loads((out_private / "export.json").read_text())["with_sense"] is False

    out_sense = tmp_path / "exp-with-sense"
    res2 = bench.cli("export", "--slab", "sense-demo", "--out", str(out_sense), "--with-sense")
    assert res2.returncode == 0, res2.stderr
    assert (out_sense / "sense.json").is_file()
    exported_sense = json.loads((out_sense / "sense.json").read_text())
    assert exported_sense["mechanisms"]["loss"]["note"] == "huber helps outlier slice s1"
    assert exported_sense["calibration"] == {"correct": 2, "total": 3, "skipped": 1}
    assert json.loads((out_sense / "export.json").read_text())["with_sense"] is True

    # Re-exporting with --force and without --with-sense removes any stale sense.json
    res3 = bench.cli("export", "--slab", "sense-demo", "--out", str(out_sense), "--force")
    assert res3.returncode == 0, res3.stderr
    assert not (out_sense / "sense.json").exists()
    assert json.loads((out_sense / "export.json").read_text())["with_sense"] is False


# ===========================================================================
# Seam 3: `/bench-learn` skill structure & install.sh wiring (isolated HOME)
# ===========================================================================


def test_bench_learn_skill_document_structure():
    skill_md = ROOT / "skill" / "bench-learn" / "SKILL.md"
    assert skill_md.is_file()
    text = skill_md.read_text(encoding="utf-8")
    assert "name: bench-learn" in text
    assert "Intent Guard" in text
    assert "Explorable Lesson" in text
    assert "SYNTHETIC TOY" in text
    assert "maps:" in text and "breaks at:" in text
    assert "Focused Socratic Drill" in text
    assert "just tell me" in text
    assert "3/5" in text


@pytest.mark.skipif(
    platform.system() not in ("Darwin", "Linux")
    or shutil.which("sh") is None
    or not (ROOT / ".venv" / "bin" / "python").exists(),
    reason="needs macOS/Linux, sh, and project .venv",
)
def test_install_scripts_link_and_unlink_bench_learn(tmp_path):
    """Runs scripts/install.sh + uninstall.sh against a throwaway HOME only."""
    home = tmp_path / "home"
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name in ("launchctl", "systemctl", "loginctl", "tailscale", "uv"):
        stub = stubs / name
        body = 'case "$1" in print) exit 1 ;; esac\n' if name == "launchctl" else ""
        stub.write_text(f"#!/bin/sh\n{body}exit 0\n")
        stub.chmod(0o755)
    uname = stubs / "uname"
    uname.write_text("#!/bin/sh\necho Linux\n")
    uname.chmod(0o755)

    roots = (".claude/skills", ".codex/skills", ".agents/skills", ".pi/agent/skills")
    for rel in roots:
        (home / rel).mkdir(parents=True)

    env = {
        "HOME": str(home),
        "PATH": f"{stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
        "BENCH_UV": str(stubs / "uv"),
        "BENCH_BIND": "local",
        "BENCH_WAIT_SECONDS": "0",
    }
    inst = subprocess.run(["sh", str(ROOT / "scripts" / "install.sh")], env=env, capture_output=True, text=True, timeout=60)
    assert inst.returncode == 0, inst.stdout + inst.stderr
    for rel in roots:
        link = home / rel / "bench-learn"
        assert link.is_symlink() and link.resolve() == ROOT / "skill" / "bench-learn"
        assert (link / "SKILL.md").is_file()

    uninst = subprocess.run(["sh", str(ROOT / "scripts" / "uninstall.sh")], env=env, capture_output=True, text=True, timeout=60)
    assert uninst.returncode == 0, uninst.stdout + uninst.stderr
    for rel in roots:
        assert not (home / rel / "bench-learn").exists()
