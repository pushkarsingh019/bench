"""Ticket 15 tests: Notional Machine pipeline and Structure-Mapping analogy slots.

Covers both seams:
1. Pure projection & analytics (`bench.machine`, `bench.projection`, `bench.pairs`).
2. HTTP API + CLI end-to-end (`BenchServer`, `bench log --machine`,
   `GET /api/ui/slabs/{slug}`, `GET /api/ui/slabs/{slug}/diff?a=&b=`,
   `GET /api/ui/slabs/{slug}/artifact/{lane_id}/machine/{name}`, and static assets).
"""

from __future__ import annotations

import base64
import json
from urllib.parse import quote

import pytest

from bench import axes, machine, pairs
from bench import projection as p
from test_projection import lane_rec, obs_rec, seal
from test_projection import slab as make_slab


def _wave28_source() -> str:
    return "\n".join([
        "import numpy as np",                         # 1
        "def pca_project(X, k=10):",                  # 2
        "    return X[:, :k]",                        # 3
        "def nonlin_bank(Z_pca10, w_quad=0.5):",      # 4
        "    phi = Z_pca10 ** 2",                     # 5
        "    return Z_pca10 + w_quad * phi",          # 6
        "def ridge_readout(X_bank, alpha=1.0):",      # 7
        "    return X_bank / (1.0 + alpha)",          # 8
    ]) + "\n"


def _sample_machine(*, include_bad_anchor: bool = False, analogy_mode: str = "valid") -> dict:
    if analogy_mode == "valid":
        analogy = {
            "label": "shunt",
            "maps": "one channel gates another multiplicatively",
            "breaks_at": "additive ridge features under alpha/w^2, not divisive conductance",
        }
    elif analogy_mode == "missing_breaks_at":
        analogy = {
            "label": "shunt",
            "maps": "one channel gates another multiplicatively",
        }
    elif analogy_mode == "blank_breaks_at":
        analogy = {
            "label": "shunt",
            "maps": "one channel gates another multiplicatively",
            "breaks_at": "   ",
        }
    elif analogy_mode == "missing_maps":
        analogy = {
            "label": "shunt",
            "breaks_at": "additive ridge features under alpha/w^2",
        }
    else:
        analogy = None

    stages = [
        {
            "id": "pca_proj",
            "label": "PCA(10)",
            "inputs": ["X_raw"],
            "outputs": ["Z_pca10"],
            "axes": ["k_pca"],
            "src_anchor": {"file": "wave28.py", "token": "pca_project", "line_start": 2, "line_end": 3},
            "formal_note": "linear orthogonal projection",
        },
        {
            "id": "nonlin_bank",
            "label": "+w·φ(PC6)",
            "inputs": ["Z_pca10"],
            "outputs": ["X_bank"],
            "axes": ["nonlin", "w"],
            "src_anchor": {"file": "wave28.py", "token": "w_quad", "line_start": 4, "line_end": 6},
            "formal_note": "effective ridge penalty = alpha / w^2",
            "analogy": analogy,
        },
        {
            "id": "ridge_head",
            "label": "Ridge(alpha)",
            "inputs": ["X_bank"],
            "outputs": ["y_hat"],
            "axes": ["alpha"],
            "src_anchor": (
                {"file": "wave28.py", "token": "nonexistent_symbol", "line_start": 7, "line_end": 8}
                if include_bad_anchor
                else {"file": "wave28.py", "token": "ridge_readout", "line_start": 7, "line_end": 8}
            ),
            "formal_note": "closed-form L2 readout",
        },
    ]
    return {"schema_version": 1, "stages": stages}


def _obs(lane_id, obs_index, *, meta=None, **kw):
    rec = obs_rec(lane_id, obs_index, **kw)
    if meta is not None:
        rec["meta"] = dict(meta)
    return rec


# ============================================================================
# Seam 2: Pure validation, anchor verification, analogies & pair projection
# ============================================================================


def test_validate_machine_accepts_up_to_5_stages_and_rejects_6_or_malformed():
    # Exactly 5 stages is allowed.
    five = {
        "schema_version": 1,
        "stages": [{"id": f"s{i}", "label": f"Stage {i}", "axes": [f"axis.a{i}"]} for i in range(1, 6)],
    }
    parsed = machine.validate_machine(five)
    assert len(parsed["stages"]) == 5
    # Optional `axis.` prefix is normalized away.
    assert parsed["stages"][0]["axes"] == ["a1"]

    # 6 stages must fail the strict 5-stage cap.
    six = {
        "schema_version": 1,
        "stages": [{"id": f"s{i}", "label": f"Stage {i}"} for i in range(1, 7)],
    }
    with pytest.raises(ValueError, match="at most 5 stages"):
        machine.validate_machine(six)

    # Empty stages, missing stages, duplicate IDs, missing id/label, bad version, bad JSON.
    with pytest.raises(ValueError, match="at least 1 stage"):
        machine.validate_machine({"schema_version": 1, "stages": []})
    with pytest.raises(ValueError, match="stages"):
        machine.validate_machine({"schema_version": 1})
    with pytest.raises(ValueError, match="duplicate stage id"):
        machine.validate_machine({"stages": [{"id": "s1", "label": "A"}, {"id": "s1", "label": "B"}]})
    with pytest.raises(ValueError, match="id"):
        machine.validate_machine({"stages": [{"label": "No ID"}]})
    with pytest.raises(ValueError, match="label"):
        machine.validate_machine({"stages": [{"id": "s1", "label": "  "}]})
    with pytest.raises(ValueError, match="schema_version"):
        machine.validate_machine({"schema_version": 2, "stages": [{"id": "s1", "label": "A"}]})
    with pytest.raises(ValueError, match="not valid UTF-8 JSON"):
        machine.parse_machine_bytes("bad.json", b"{not json")


def test_deterministic_src_anchor_verification():
    src = {"src/wave28.py": _wave28_source()}

    # 1. Valid file (basename match), valid line bounds, token present in range -> True
    ok = machine.verify_stage_anchor(
        {"file": "wave28.py", "token": "w_quad", "line_start": 4, "line_end": 6},
        src,
    )
    assert ok["verified"] is True
    assert ok["status"] == "verified"
    assert ok["resolved_file"] == "src/wave28.py"
    assert ok["matched_line"] == 4

    # 2. Exact path match without line bounds -> True
    ok_nolines = machine.verify_stage_anchor(
        {"file": "src/wave28.py", "token": "ridge_readout", "line_start": None, "line_end": None},
        src,
    )
    assert ok_nolines["verified"] is True
    assert ok_nolines["matched_line"] == 7

    # 3. Token exists in file, but NOT inside [line_start, line_end] -> False
    outside = machine.verify_stage_anchor(
        {"file": "wave28.py", "token": "w_quad", "line_start": 1, "line_end": 3},
        src,
    )
    assert outside["verified"] is False
    assert outside["status"] == "token_not_found"

    # 4. Missing token -> False
    missing_tok = machine.verify_stage_anchor(
        {"file": "wave28.py", "token": "does_not_exist", "line_start": 1, "line_end": 8},
        src,
    )
    assert missing_tok["verified"] is False
    assert missing_tok["status"] == "token_not_found"

    # 5. Wrong file -> False
    wrong_file = machine.verify_stage_anchor(
        {"file": "other.py", "token": "w_quad", "line_start": 4, "line_end": 6},
        src,
    )
    assert wrong_file["verified"] is False
    assert wrong_file["status"] == "file_not_found"

    # 6. Out-of-range lines / inverted lines -> False
    oob = machine.verify_stage_anchor(
        {"file": "wave28.py", "token": "w_quad", "line_start": 4, "line_end": 999},
        src,
    )
    assert oob["verified"] is False
    assert oob["status"] == "lines_out_of_range"

    inverted = machine.verify_stage_anchor(
        {"file": "wave28.py", "token": "w_quad", "line_start": 6, "line_end": 4},
        src,
    )
    assert inverted["verified"] is False
    assert inverted["status"] == "lines_out_of_range"

    # 7. No --src snapshots -> None
    no_src = machine.verify_stage_anchor(
        {"file": "wave28.py", "token": "w_quad", "line_start": 4, "line_end": 6},
        None,
    )
    assert no_src["verified"] is None
    assert no_src["status"] == "no_src"

    # 8. No src_anchor -> None
    no_anchor = machine.verify_stage_anchor(None, src)
    assert no_anchor["verified"] is None
    assert no_anchor["status"] == "no_anchor"


def test_structure_mapping_analogy_enforcement():
    # Valid: label + maps + breaks_at all non-empty -> visible
    valid_m = machine.validate_machine(_sample_machine(analogy_mode="valid"))
    proj_valid = machine.project_lane_machine(valid_m, "L1", {"L1": {"wave28.py": _wave28_source()}})
    st = proj_valid["stages"][1]
    assert st["analogy_visible"] is True
    assert st["suppressed_reason"] is None
    assert st["analogy"] == {
        "label": "shunt",
        "maps": "one channel gates another multiplicatively",
        "breaks_at": "additive ridge features under alpha/w^2, not divisive conductance",
    }
    assert proj_valid["suppressed_analogies"] == 0

    # Missing breaks_at -> stripped & suppressed
    no_breaks = machine.validate_machine(_sample_machine(analogy_mode="missing_breaks_at"))
    proj_nb = machine.project_lane_machine(no_breaks, "L1", {"L1": {"wave28.py": _wave28_source()}})
    st_nb = proj_nb["stages"][1]
    assert st_nb["analogy_visible"] is False
    assert st_nb["analogy"] is None
    assert st_nb["suppressed_reason"] == "missing_breaks_at"
    assert proj_nb["suppressed_analogies"] == 1

    # Whitespace-only breaks_at -> stripped & suppressed
    blank_breaks = machine.validate_machine(_sample_machine(analogy_mode="blank_breaks_at"))
    proj_bb = machine.project_lane_machine(blank_breaks, "L1")
    assert proj_bb["stages"][1]["analogy_visible"] is False
    assert proj_bb["stages"][1]["analogy"] is None
    assert proj_bb["stages"][1]["suppressed_reason"] == "missing_breaks_at"

    # Missing maps -> stripped & suppressed
    no_maps = machine.validate_machine(_sample_machine(analogy_mode="missing_maps"))
    proj_nm = machine.project_lane_machine(no_maps, "L1")
    assert proj_nm["stages"][1]["analogy_visible"] is False
    assert proj_nm["stages"][1]["analogy"] is None
    assert proj_nm["stages"][1]["suppressed_reason"] == "missing_maps"


def test_changed_stage_highlighting_for_arbitrary_pairs():
    src = _wave28_source()
    m_raw = machine.validate_machine(_sample_machine())
    m_b_edited = machine.validate_machine(_sample_machine())
    m_b_edited["stages"][2]["formal_note"] = "closed-form L2 readout with CV alpha"

    records = [
        lane_rec("A", 1, family="F39"),
        _obs("A", 1, score=0.50, slices={"m30": 0.50, "m36": 0.50}, meta={
            "axis.k_pca": 10,
            "axis.nonlin": "relu",
            "axis.w": 0.2,
            "axis.alpha": 1.0,
        }),
        lane_rec("B", 2, parents=["A"], family="F39"),
        _obs("B", 1, score=0.65, slices={"m30": 0.66, "m36": 0.64}, meta={
            "axis.k_pca": 10,
            "axis.nonlin": "quad",
            "axis.w": 0.5,
            "axis.alpha": 1.0,
        }),
        lane_rec("C", 3, parents=["A"], family="F39"),
        _obs("C", 1, score=0.55, slices={"m30": 0.56, "m36": 0.54}, meta={
            "axis.k_pca": 10,
            "axis.nonlin": "relu",
            "axis.w": 0.2,
            "axis.alpha": 3.0,
        }),
    ]
    slab = make_slab(records, seals=[seal(1, 1)], tiers=["F39"])
    slab["src_texts"] = {"A": {"wave28.py": src}, "B": {"wave28.py": src}, "C": {"wave28.py": src}}
    slab["machines"] = {"A": m_raw, "B": m_raw}

    # Slab projection stamps verified machine on lanes with machines.
    view = p.project_slab(slab)
    by_id = {l["id"]: l for l in view["lanes"]}
    assert by_id["A"]["has_machine"] is True
    assert by_id["A"]["machine"]["verified_count"] == 3
    assert by_id["C"]["has_machine"] is False
    assert by_id["C"]["machine"] is None

    # Pair A -> B: only `nonlin` and `w` differ -> ONLY `nonlin_bank` is highlighted!
    diff_ab = pairs.compare_lanes(
        by_id["A"], by_id["B"], "max", 0.0, by_id,
        src_texts=slab["src_texts"],
        machines=slab["machines"],
    )
    assert diff_ab["machine"]["changed_stage_ids"] == ["nonlin_bank"]
    stages_ab = {s["id"]: s for s in diff_ab["machine"]["stages"]}
    assert stages_ab["pca_proj"]["changed"] is False
    assert stages_ab["nonlin_bank"]["changed"] is True
    assert stages_ab["nonlin_bank"]["changed_axes"] == ["nonlin", "w"]
    assert stages_ab["ridge_head"]["changed"] is False

    # Pair A -> C: C has no machine -> falls back to A's machine and highlights ONLY `ridge_head` (alpha)!
    diff_ac = pairs.compare_lanes(
        by_id["A"], by_id["C"], "max", 0.0, by_id,
        src_texts=slab["src_texts"],
        machines=slab["machines"],
    )
    assert diff_ac["machine"]["source_side"] == "a"
    assert diff_ac["machine"]["source_lane"] == "A"
    assert diff_ac["machine"]["changed_stage_ids"] == ["ridge_head"]

    # When stage formal_note changes between A and B, that stage is also highlighted.
    diff_note = machine.compare_machines(
        m_raw, m_b_edited, diff_ab["axis_diff"], a_id="A", b_id="B", src_texts=slab["src_texts"]
    )
    assert diff_note["changed_stage_ids"] == ["nonlin_bank", "ridge_head"]
    assert diff_note["changed_stage_reasons"]["ridge_head"]["stage_diff"] == ["formal_note"]


# ============================================================================
# Seam 1: CLI (`bench log --machine`) & HTTP API end-to-end
# ============================================================================


def test_cli_machine_shipping_immutability_and_rejection(bench, project):
    opened = bench.cli("open", "--name", "nm-cli", "--direction", "max", cwd=project)
    assert opened.returncode == 0, opened.stderr

    src_file = project / "wave28.py"
    src_file.write_text(_wave28_source(), encoding="utf-8")

    # 1. Valid --machine with valid + broken anchor and suppressed analogy
    mach_doc = _sample_machine(include_bad_anchor=True, analogy_mode="missing_breaks_at")
    mach_file = project / "pipeline.json"
    mach_file.write_text(json.dumps(mach_doc), encoding="utf-8")

    # Log WITHOUT any `axis.*` metadata to prove anchor verification still loads --src!
    logged = bench.cli(
        "log", "--slab", "nm-cli", "--id", "L1", "--score", "0.72",
        "--family", "F39", "--src", "wave28.py", "--machine", "pipeline.json",
        cwd=project,
    )
    assert logged.returncode == 0, logged.stderr

    # Delete both source files from the project directory to prove byte-carrying immutability!
    src_file.unlink()
    mach_file.unlink()

    # Raw machine artifact is stored immutably and served via /api/ui/.../artifact/L1/machine/pipeline.json
    art = bench.get("/api/ui/slabs/nm-cli/artifact/L1/machine/pipeline.json")
    assert art.status == 200
    assert art.headers["Content-Type"].startswith("application/json")
    assert json.loads(art.text)["schema_version"] == 1

    # Verify stored under artifacts/<lane_id>/machine/<sha256>
    machine_dir = bench.home / "slabs" / "nm-cli" / "artifacts" / "L1" / "machine"
    assert machine_dir.is_dir()
    assert len(list(machine_dir.iterdir())) == 1

    # Slab projection reflects verified vs unverified anchors and suppressed analogy
    view = bench.get("/api/ui/slabs/nm-cli").json()
    l1 = view["lanes"][0]
    assert l1["has_machine"] is True
    m = l1["machine"]
    assert m["verified_count"] == 2
    assert m["unverified_count"] == 1
    assert m["suppressed_analogies"] == 1
    by_sid = {s["id"]: s for s in m["stages"]}
    assert by_sid["pca_proj"]["anchor_verified"] is True
    assert by_sid["nonlin_bank"]["anchor_verified"] is True
    assert by_sid["nonlin_bank"]["analogy_visible"] is False
    assert by_sid["nonlin_bank"]["analogy"] is None
    assert by_sid["nonlin_bank"]["suppressed_reason"] == "missing_breaks_at"
    assert by_sid["ridge_head"]["anchor_verified"] is False
    assert by_sid["ridge_head"]["anchor_status"] == "token_not_found"

    # 2. Strict 5-stage cap rejected by CLI before upload AND by HTTP API directly (400)
    six_file = project / "six.json"
    six_doc = {"schema_version": 1, "stages": [{"id": f"s{i}", "label": f"S{i}"} for i in range(6)]}
    six_file.write_text(json.dumps(six_doc), encoding="utf-8")

    bad_cli = bench.cli("log", "--slab", "nm-cli", "--id", "L_bad", "--score", "0.1", "--machine", "six.json", cwd=project)
    assert bad_cli.returncode != 0
    assert "at most 5 stages" in bad_cli.stderr

    # Direct HTTP API check: 6 stages -> 400
    b64_six = base64.b64encode(json.dumps(six_doc).encode("utf-8")).decode("ascii")
    resp_six = bench.post("/api/agent/slabs/nm-cli/lanes", {
        "id": "L_bad_api",
        "score": 0.1,
        "machine": {"name": "six.json", "data": b64_six},
    })
    assert resp_six.status == 400
    assert "at most 5 stages" in resp_six.json()["error"]

    # Direct HTTP API check: malformed JSON -> 400
    resp_mal = bench.post("/api/agent/slabs/nm-cli/lanes", {
        "id": "L_bad_json",
        "score": 0.1,
        "machine": {"name": "bad.json", "data": base64.b64encode(b"{oops").decode("ascii")},
    })
    assert resp_mal.status == 400

    # 3. Lane logged with --machine but NO --src -> anchor_verified is None (`no_src`)
    no_src_file = project / "no_src_m.json"
    no_src_file.write_text(json.dumps(_sample_machine(analogy_mode="valid")), encoding="utf-8")
    logged_nosrc = bench.cli(
        "log", "--slab", "nm-cli", "--id", "L_nosrc", "--score", "0.60",
        "--machine", "no_src_m.json",
        cwd=project,
    )
    assert logged_nosrc.returncode == 0, logged_nosrc.stderr
    view2 = bench.get("/api/ui/slabs/nm-cli").json()
    l_nosrc = next(l for l in view2["lanes"] if l["id"] == "L_nosrc")
    assert all(s["anchor_verified"] is None and s["anchor_status"] == "no_src" for s in l_nosrc["machine"]["stages"])
    assert l_nosrc["machine"]["stages"][1]["analogy_visible"] is True

    # 4. Re-logging L1 with a different --machine never overwrites L1's first snapshot
    alt_file = project / "alt_m.json"
    alt_file.write_text(json.dumps({"schema_version": 1, "stages": [{"id": "only", "label": "Only"}]}), encoding="utf-8")
    relog = bench.cli(
        "log", "--slab", "nm-cli", "--id", "L1", "--score", "0.73",
        "--machine", "alt_m.json",
        cwd=project,
    )
    assert relog.returncode == 0, relog.stderr
    view3 = bench.get("/api/ui/slabs/nm-cli").json()
    l1_after = next(l for l in view3["lanes"] if l["id"] == "L1")
    assert len(l1_after["machine"]["stages"]) == 3
    # Temporal `?as_of=1` also exposes L1's verified machine cleanly
    asof = bench.get("/api/ui/slabs/nm-cli?as_of=1").json()
    assert len(asof["lanes"]) == 1
    assert asof["lanes"][0]["machine"]["verified_count"] == 2


def test_http_pair_diff_highlights_changed_stages_and_serves_ui_assets(bench, project):
    assert bench.cli("open", "--name", "nm-pair", "--direction", "max", cwd=project).returncode == 0

    src_a = _wave28_source()
    src_b = src_a.replace("w_quad=0.5", "w_quad=1.2")

    (project / "wave28.py").write_text(src_a, encoding="utf-8")
    (project / "m_a.json").write_text(json.dumps(_sample_machine(analogy_mode="valid")), encoding="utf-8")
    r_a = bench.cli(
        "log", "--slab", "nm-pair", "--id", "A", "--score", "0.50", "--family", "F39",
        "--slice", "m30=0.50", "--slice", "m36=0.50",
        "--meta", "axis.k_pca=10", "--meta", "axis.nonlin=relu", "--meta", "axis.w=0.5", "--meta", "axis.alpha=1.0",
        "--src", "wave28.py", "--machine", "m_a.json",
        cwd=project,
    )
    assert r_a.returncode == 0, r_a.stderr

    (project / "wave28.py").write_text(src_b, encoding="utf-8")
    (project / "m_b.json").write_text(json.dumps(_sample_machine(analogy_mode="valid")), encoding="utf-8")
    r_b = bench.cli(
        "log", "--slab", "nm-pair", "--id", "B", "--parent", "A", "--score", "0.68", "--family", "F39",
        "--slice", "m30=0.70", "--slice", "m36=0.66",
        "--meta", "axis.k_pca=10", "--meta", "axis.nonlin=quad", "--meta", "axis.w=1.2", "--meta", "axis.alpha=1.0",
        "--src", "wave28.py", "--machine", "m_b.json",
        cwd=project,
    )
    assert r_b.returncode == 0, r_b.stderr

    # Lane C has NO --machine of its own and changes ONLY alpha (tests fallback to A's machine)
    r_c = bench.cli(
        "log", "--slab", "nm-pair", "--id", "C", "--parent", "A", "--score", "0.55", "--family", "F39",
        "--slice", "m30=0.56", "--slice", "m36=0.54",
        "--meta", "axis.k_pca=10", "--meta", "axis.nonlin=relu", "--meta", "axis.w=0.5", "--meta", "axis.alpha=5.0",
        "--src", "wave28.py",
        cwd=project,
    )
    assert r_c.returncode == 0, r_c.stderr

    # Diff A -> B: only `nonlin_bank` highlighted, all 3 anchors verified, analogy visible
    diff_ab = bench.get(f"/api/ui/slabs/nm-pair/diff?a={quote('A')}&b={quote('B')}").json()
    m_ab = diff_ab["machine"]
    assert m_ab["source_lane"] == "B"
    assert m_ab["changed_stage_ids"] == ["nonlin_bank"]
    assert m_ab["verified_count"] == 3
    assert m_ab["unverified_count"] == 0
    st_nb = next(s for s in m_ab["stages"] if s["id"] == "nonlin_bank")
    assert st_nb["changed"] is True
    assert st_nb["analogy_visible"] is True
    assert st_nb["analogy"]["label"] == "shunt"
    assert st_nb["analogy"]["maps"]
    assert st_nb["analogy"]["breaks_at"]

    # Diff A -> C: falls back to A's machine, highlights ONLY `ridge_head`
    diff_ac = bench.get(f"/api/ui/slabs/nm-pair/diff?a={quote('A')}&b={quote('C')}").json()
    m_ac = diff_ac["machine"]
    assert m_ac["source_lane"] == "A"
    assert m_ac["source_side"] == "a"
    assert m_ac["changed_stage_ids"] == ["ridge_head"]

    # Diff B -> C (arbitrary non-parent pair): differs on nonlin, w, alpha -> highlights `nonlin_bank` and `ridge_head`, NOT `pca_proj`
    diff_bc = bench.get(f"/api/ui/slabs/nm-pair/diff?a={quote('B')}&b={quote('C')}").json()
    assert diff_bc["machine"]["changed_stage_ids"] == ["nonlin_bank", "ridge_head"]

    # Static frontend assets serve cleanly
    js = bench.get("/static/machine.js")
    assert js.status == 200
    assert "Bench.machine" in js.text
    html = bench.get("/")
    assert html.status == 200
    assert "/static/machine.js" in html.text
