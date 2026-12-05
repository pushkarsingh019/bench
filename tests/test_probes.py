"""Ticket 17: Executable interventional probes (`--probe`), discrete scrubber,
and honest `probe-looks` multiplicity accounting — pure projection seam +
CLI/HTTP API seam.

Covers:
1. Project-agnostic `--probe FILE` envelope validation, repeatable CLI byte
   shipping, immutable storage under `artifacts/<id>/probe/<sha256>`, survival
   after local file deletion, and 400 rejections on malformed payloads/scopes.
2. Deterministic pairing and visible failed/missing condition rows (never
   silently dropped).
3. Deterministic predicate evaluation (`max_abs_diff <= tol`, `max_abs_diff < tol`,
   `delta > 0`, `delta >= 0`, `delta < 0`, `delta <= 0`, `monotone`,
   `monotone_increasing`, `monotone_decreasing`, `unsupported`, and honest
   `incomplete` when failed/missing rows prevent a full check).
4. Cross-lane pairing (`pair_probes` & `/api/ui/slabs/{slug}/diff`): pairs ONLY
   when `probe_id` AND `fixture_digest` match (same Seal); explicitly reports
   `status: "incompatible_fixture"` when `fixture_digest` differs or is missing.
5. Discrete condition grouping & scrubber payload (strictly logged points,
   never interpolated), both inside one multi-condition probe and across a
   single-axis family bracket.
6. Honest `probe-looks` multiplicity accounting: `synthetic` and `train` incur
   zero look cost; `test` increments `probe_looks` in `multiplicity` and
   `header.text` (`· <p> probe-looks`) without altering `eval_count` or Budget
   enforcement, including under `?as_of=k`.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from bench import probes
from bench import projection as p
from test_projection import contract, lane_rec, obs_rec, seal


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def make_probe(
    probe_id: str = "ok_rotation_invariance_v1",
    scope: str = "synthetic",
    stage: str = "intrinsic_drive",
    intervention: str = "random_O(10)_rotation",
    control: str = "identity",
    held_fixed: list[str] | None = None,
    fixture_digest: str | None = "sha256:fixture_abc123",
    prediction: dict | None = None,
    rows: list[dict] | None = None,
    schema_version: int = 1,
) -> dict:
    payload = {
        "schema_version": schema_version,
        "probe_id": probe_id,
        "scope": scope,
        "stage": stage,
        "intervention": intervention,
        "control": control,
        "held_fixed": ["frames", "window_w0"] if held_fixed is None else held_fixed,
        "fixture_digest": fixture_digest,
        "prediction": (
            {"rule": "max_abs_diff <= 1e-6", "preceded_outcome": True}
            if prediction is None
            else prediction
        ),
        "rows": (
            [
                {"case": "bout_01", "condition": "control", "x": "speed", "value": 0.412, "status": "ok"},
                {"case": "bout_01", "condition": "rotated", "x": "speed", "value": 0.412, "status": "ok"},
                {"case": "bout_02", "condition": "control", "x": "speed", "value": 0.855, "status": "ok"},
                {"case": "bout_02", "condition": "rotated", "x": "speed", "value": 0.855, "status": "ok"},
            ]
            if rows is None
            else rows
        ),
    }
    if fixture_digest is None:
        payload.pop("fixture_digest")
    return payload


def write_probe_file(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


# ===========================================================================
# Seam 2: Pure validation, pairing, predicate evaluation, scrubber, accounting
# ===========================================================================


def test_validate_probe_envelope_accepts_valid_and_rejects_malformed():
    raw = json.dumps(make_probe()).encode("utf-8")
    parsed = probes.parse_probe_bytes("rot.json", raw)
    assert parsed["schema_version"] == 1
    assert parsed["probe_id"] == "ok_rotation_invariance_v1"
    assert parsed["scope"] == "synthetic"
    assert len(parsed["rows"]) == 4

    # Invalid JSON
    with pytest.raises(ValueError, match="malformed"):
        probes.parse_probe_bytes("bad.json", b"{not json")

    # Wrong schema_version
    bad_ver = make_probe(schema_version=2)
    with pytest.raises(ValueError, match="schema_version"):
        probes.validate_probe_payload(bad_ver)

    # Missing probe_id
    no_id = make_probe()
    no_id.pop("probe_id")
    with pytest.raises(ValueError, match="probe_id"):
        probes.validate_probe_payload(no_id)

    # Invalid scope
    bad_scope = make_probe(scope="validation")
    with pytest.raises(ValueError, match="scope"):
        probes.validate_probe_payload(bad_scope)

    # Missing rows list
    no_rows = make_probe()
    no_rows.pop("rows")
    with pytest.raises(ValueError, match="rows"):
        probes.validate_probe_payload(no_rows)

    # Malformed row (non-object, missing case, non-numeric value)
    with pytest.raises(ValueError, match=r"rows\[0\]"):
        probes.validate_probe_payload(make_probe(rows=["not-an-object"]))
    with pytest.raises(ValueError, match="case"):
        probes.validate_probe_payload(make_probe(rows=[{"condition": "control", "value": 1.0}]))
    with pytest.raises(ValueError, match="value"):
        probes.validate_probe_payload(
            make_probe(rows=[{"case": "c1", "condition": "control", "value": "oops", "status": "ok"}])
        )
    with pytest.raises(ValueError, match="value"):
        probes.validate_probe_payload(
            make_probe(rows=[{"case": "c1", "condition": "control", "value": True, "status": "ok"}])
        )

    # Oversized bytes
    with pytest.raises(ValueError, match="limit"):
        probes.parse_probe_bytes("huge.json", b"{" + b" " * probes.MAX_PROBE_BYTES + b"}")


def test_project_probe_preserves_failed_and_missing_rows_and_marks_incomplete():
    payload = make_probe(
        prediction={"rule": "max_abs_diff <= 1e-6", "preceded_outcome": True},
        rows=[
            {"case": "bout_01", "condition": "control", "x": "speed", "value": 0.412, "status": "ok"},
            {"case": "bout_01", "condition": "rotated", "x": "speed", "value": 0.412, "status": "ok"},
            # Failed intervention row (explicit error status, null value)
            {"case": "bout_02", "condition": "control", "x": "speed", "value": 0.500, "status": "ok"},
            {"case": "bout_02", "condition": "rotated", "x": "speed", "value": None, "status": "timeout", "error": "exceeded 5s"},
            # Missing condition row (rotated never logged for bout_03)
            {"case": "bout_03", "condition": "control", "x": "speed", "value": 0.700, "status": "ok"},
        ],
    )
    parsed = probes.validate_probe_payload(payload)
    proj = probes.project_probe(parsed)

    # Every case stays visibly present — never silently dropped.
    assert [r["case"] for r in proj["paired_rows"]] == ["bout_01", "bout_02", "bout_03"]
    assert proj["paired_rows"][0]["pair_status"] == "ok"
    assert proj["paired_rows"][1]["pair_status"] == "failed"
    assert proj["paired_rows"][1]["conditions"]["rotated"]["status"] == "timeout"
    assert proj["paired_rows"][1]["conditions"]["rotated"]["error"] == "exceeded 5s"
    assert proj["paired_rows"][2]["pair_status"] == "missing"
    assert proj["paired_rows"][2]["conditions"]["rotated"]["status"] == "missing"

    assert len(proj["failed_rows"]) == 1
    assert len(proj["missing_pairs"]) == 1
    # Must NOT silently pass when rows failed/went missing!
    pr = proj["predicate_result"]
    assert pr["status"] == "incomplete"
    assert pr["n_paired"] == 1
    assert pr["n_failed"] == 1
    assert pr["n_missing"] == 1


def test_deterministic_predicate_evaluation_all_rules():
    # 1. max_abs_diff <= tol (pass and fail)
    p_pass = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "max_abs_diff <= 1e-6", "preceded_outcome": True},
        rows=[
            {"case": "c1", "condition": "control", "x": "y", "value": 1.0, "status": "ok"},
            {"case": "c1", "condition": "rotated", "x": "y", "value": 1.0 + 1e-7, "status": "ok"},
        ],
    )))
    assert p_pass["predicate_result"]["status"] == "pass"

    p_fail = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "max_abs_diff <= 1e-6", "preceded_outcome": True},
        rows=[
            {"case": "c1", "condition": "control", "x": "y", "value": 1.0, "status": "ok"},
            {"case": "c1", "condition": "rotated", "x": "y", "value": 1.05, "status": "ok"},
        ],
    )))
    assert p_fail["predicate_result"]["status"] == "fail"
    assert p_fail["predicate_result"]["observed"]["max_abs_diff"] == pytest.approx(0.05)

    # Even if another row failed, an observed violation is still a hard "fail" (not hidden as incomplete).
    p_fail_with_err = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "max_abs_diff <= 1e-6", "preceded_outcome": True},
        rows=[
            {"case": "c1", "condition": "control", "x": "y", "value": 1.0, "status": "ok"},
            {"case": "c1", "condition": "rotated", "x": "y", "value": 1.05, "status": "ok"},
            {"case": "c2", "condition": "control", "x": "y", "value": 2.0, "status": "ok"},
            {"case": "c2", "condition": "rotated", "x": "y", "value": None, "status": "error"},
        ],
    )))
    assert p_fail_with_err["predicate_result"]["status"] == "fail"

    # 2. delta > 0 and delta < 0
    d_pos = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "delta > 0", "preceded_outcome": True},
        rows=[
            {"case": "c1", "condition": "control", "x": "score", "value": 0.4, "status": "ok"},
            {"case": "c1", "condition": "ablated", "x": "score", "value": 0.6, "status": "ok"},
            {"case": "c2", "condition": "control", "x": "score", "value": 0.5, "status": "ok"},
            {"case": "c2", "condition": "ablated", "x": "score", "value": 0.7, "status": "ok"},
        ],
    )))
    assert d_pos["predicate_result"]["status"] == "pass"
    assert d_pos["predicate_result"]["observed"]["mean_delta"] == pytest.approx(0.2)

    d_neg_fail = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "delta < 0", "preceded_outcome": True},
        rows=[
            {"case": "c1", "condition": "control", "x": "score", "value": 0.4, "status": "ok"},
            {"case": "c1", "condition": "ablated", "x": "score", "value": 0.6, "status": "ok"},
        ],
    )))
    assert d_neg_fail["predicate_result"]["status"] == "fail"

    d_neg_pass = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "delta < 0", "preceded_outcome": False},
        rows=[
            {"case": "c1", "condition": "control", "x": "loss", "value": 0.8, "status": "ok"},
            {"case": "c1", "condition": "tuned", "x": "loss", "value": 0.5, "status": "ok"},
        ],
    )))
    assert d_neg_pass["predicate_result"]["status"] == "pass"

    # 3. monotone / monotone_increasing / monotone_decreasing over discrete numeric conditions
    ws = [0, 0.006, 0.012, 0.018, 0.025]
    mono_rows = [
        {"case": "m30", "condition": w, "x": "gain", "value": 0.2 + 10.0 * w, "status": "ok"}
        for w in reversed(ws)  # intentionally out of order to verify numeric sorting
    ]
    p_mono = probes.project_probe(probes.validate_probe_payload(make_probe(
        probe_id="w_sweep_v1",
        control="0",
        intervention="w_sweep",
        prediction={"rule": "monotone_increasing", "preceded_outcome": True},
        rows=mono_rows,
    )))
    assert p_mono["is_numeric_sweep"] is True
    assert p_mono["has_scrubber"] is True
    assert [c["label"] for c in p_mono["conditions"]] == ["0", "0.006", "0.012", "0.018", "0.025"]
    assert p_mono["predicate_result"]["status"] == "pass"
    assert p_mono["predicate_result"]["observed"]["direction"] == "increasing"

    # Non-monotone bump fails `monotone`
    non_mono_rows = [
        {"case": "m30", "condition": 0, "x": "gain", "value": 0.2, "status": "ok"},
        {"case": "m30", "condition": 0.012, "x": "gain", "value": 0.5, "status": "ok"},
        {"case": "m30", "condition": 0.025, "x": "gain", "value": 0.3, "status": "ok"},
    ]
    p_non_mono = probes.project_probe(probes.validate_probe_payload(make_probe(
        probe_id="w_sweep_nonmono",
        prediction={"rule": "monotone", "preceded_outcome": True},
        rows=non_mono_rows,
    )))
    assert p_non_mono["predicate_result"]["status"] == "fail"
    assert p_non_mono["predicate_result"]["observed"]["direction"] == "non_monotone"

    # Unsupported rule reported cleanly
    p_unsup = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "custom_regex_rule == 42", "preceded_outcome": True},
    )))
    assert p_unsup["predicate_result"]["status"] == "unsupported"


def test_cross_lane_pair_probes_rejects_incompatible_fixture_and_cross_seal():
    a = {"id": "lane_a", "seal_scope": 1}
    b = {"id": "lane_b", "seal_scope": 1}

    probe_a_ok = probes.validate_probe_payload(make_probe(
        probe_id="rot_v1", fixture_digest="sha256:same_fix",
        rows=[
            {"case": "b1", "condition": "control", "x": "s", "value": 1.0, "status": "ok"},
            {"case": "b1", "condition": "rotated", "x": "s", "value": 1.2, "status": "ok"},
        ],
    ))
    probe_b_ok = probes.validate_probe_payload(make_probe(
        probe_id="rot_v1", fixture_digest="sha256:same_fix",
        rows=[
            {"case": "b1", "condition": "control", "x": "s", "value": 1.0, "status": "ok"},
            {"case": "b1", "condition": "rotated", "x": "s", "value": 1.0, "status": "ok"},
        ],
    ))
    probe_b_diff_fix = probes.validate_probe_payload(make_probe(
        probe_id="rot_v1", fixture_digest="sha256:different_fix",
        rows=[
            {"case": "b1", "condition": "control", "x": "s", "value": 1.0, "status": "ok"},
            {"case": "b1", "condition": "rotated", "x": "s", "value": 1.0, "status": "ok"},
        ],
    ))

    # Matching probe_id + matching fixture_digest -> compatible paired comparison
    paired = probes.pair_probes(a, b, [probe_a_ok], [probe_b_ok], comparable=True)
    assert paired["status"] == "ok"
    assert len(paired["items"]) == 1
    item = paired["items"][0]
    assert item["status"] == "ok"
    assert item["compatible"] is True
    assert item["predicate_transition"] == "fixed"
    assert item["paired_rows"][0]["a_delta"] == pytest.approx(0.2)
    assert item["paired_rows"][0]["b_delta"] == pytest.approx(0.0)
    assert item["paired_rows"][0]["delta_diff"] == pytest.approx(-0.2)

    # Matching probe_id + DIFFERENT fixture_digest -> explicit incompatible_fixture
    incompat = probes.pair_probes(a, b, [probe_a_ok], [probe_b_diff_fix], comparable=True)
    assert len(incompat["items"]) == 1
    bad_item = incompat["items"][0]
    assert bad_item["status"] == "incompatible_fixture"
    assert bad_item["compatible"] is False
    assert bad_item["paired_rows"] == []
    assert "mismatch" in bad_item["message"]

    # Cross-seal -> never compared
    cross = probes.pair_probes(a, b, [probe_a_ok], [probe_b_ok], comparable=False)
    assert cross["status"] == "cross_seal"
    assert cross["items"][0]["status"] == "cross_seal"
    assert cross["items"][0]["compatible"] is False


def test_family_discrete_probe_sweep_and_probe_looks_accounting_with_as_of():
    ws = ["0", "0.006", "0.012", "0.018", "0.025"]
    records = []
    slab_probes = {}
    for idx, w in enumerate(ws, start=1):
        lid = f"fam_w_{idx}"
        records.append(lane_rec(lid, idx, family="ok_ridge"))
        rec_obs = obs_rec(lid, 1, score=0.50 + 0.01 * idx)
        rec_obs["meta"] = {"axis.w": w, "axis.norm": "zscore"}
        records.append(rec_obs)
        scope = "test" if idx in (4, 5) else ("train" if idx == 3 else "synthetic")
        pr = probes.project_probe(probes.validate_probe_payload(make_probe(
            probe_id="rot_invariance",
            scope=scope,
            fixture_digest="sha256:fix_shared",
            rows=[
                {"case": "b1", "condition": "control", "x": "v", "value": 1.0, "status": "ok"},
                {"case": "b1", "condition": "rotated", "x": "v", "value": 1.0 + 0.001 * idx, "status": "ok"},
            ],
        )))
        slab_probes[lid] = [pr]

    # Add an unscored diagnostic lane with a test probe — must NOT bump eval_count!
    records.append(lane_rec("diag_test", 6, family="ok_ridge"))
    records.append(obs_rec("diag_test", 1, score=None))
    slab_probes["diag_test"] = [
        probes.project_probe(probes.validate_probe_payload(make_probe(
            probe_id="test_holdout_probe",
            scope="test",
            fixture_digest="sha256:fix_test",
        )))
    ]

    slab = contract(records, seals=(seal(1, 1),))
    slab["meta"]["budget"] = 5
    slab["probes"] = slab_probes

    view = p.project_slab(slab)
    # 5 scored evals (diag_test is unscored), 3 test-scope probes (idx 4, 5, diag_test)
    assert view["header"]["eval_count"] == 5
    assert view["budget"]["eval_count"] == 5
    assert view["budget"]["over"] == 0
    assert view["header"]["probe_looks"] == 3
    assert "3 probe-looks" in view["header"]["text"]
    assert view["probes"]["by_scope"] == {"synthetic": 2, "train": 1, "test": 3}

    # Single-axis family sweep groups strictly the 5 discrete logged w values (never interpolated).
    sweeps = view["probes"]["family_sweeps"]
    assert len(sweeps) == 1
    sw = sweeps[0]
    assert sw["axis"] == "w"
    assert sw["family"] == "ok_ridge"
    assert sw["held_fixed"] == {"norm": "zscore"}
    assert [pt["axis_value"] for pt in sw["points"]] == ws
    assert [pt["lane_id"] for pt in sw["points"]] == [f"fam_w_{i}" for i in range(1, 6)]

    # Temporal `as_of`: at entry 3, only synthetic (2) and train (1) probes exist -> 0 probe_looks!
    view_at_3 = p.project_slab(p.slab_as_of(slab, 3))
    assert view_at_3["header"]["probe_looks"] == 0
    assert "probe-looks" not in view_at_3["header"]["text"]

    # At entry 4, 1 test probe exists -> 1 probe-looks
    view_at_4 = p.project_slab(p.slab_as_of(slab, 4))
    assert view_at_4["header"]["probe_looks"] == 1
    assert "1 probe-looks" in view_at_4["header"]["text"]


# ===========================================================================
# Seam 1: CLI (`bench log --probe`) & real HTTP API tests
# ===========================================================================


def test_cli_probe_byte_shipping_multiple_probes_and_deletion_survival(bench, project):
    eval_file = project / "EVAL.md"
    eval_file.write_text("# eval v1\n", encoding="utf-8")
    r = bench.cli("open", str(eval_file), "--name", "probes-cli", "--budget", "3", cwd=project)
    assert r.returncode == 0, r.stderr

    p1 = write_probe_file(project / "rot_probe.json", make_probe(
        probe_id="rot_inv",
        scope="synthetic",
        fixture_digest="sha256:fix1",
        prediction={"rule": "max_abs_diff <= 1e-6", "preceded_outcome": True},
        rows=[
            {"case": "b1", "condition": "control", "x": "speed", "value": 0.412, "status": "ok"},
            {"case": "b1", "condition": "rotated", "x": "speed", "value": 0.412, "status": "ok"},
        ],
    ))
    p2 = write_probe_file(project / "sweep_probe.json", make_probe(
        probe_id="w_sweep",
        scope="train",
        stage="regularization",
        intervention="weight_sweep",
        control="0",
        fixture_digest="sha256:fix2",
        prediction={"rule": "monotone_increasing", "preceded_outcome": True},
        rows=[
            {"case": "b1", "condition": 0, "x": "r", "value": 0.1, "status": "ok"},
            {"case": "b1", "condition": 0.006, "x": "r", "value": 0.2, "status": "ok"},
            {"case": "b1", "condition": 0.012, "x": "r", "value": 0.3, "status": "ok"},
        ],
    ))

    log_res = bench.cli(
        "log", "--slab", "probes-cli", "--id", "c1", "--score", "0.75",
        "--family", "ridge", "--probe", str(p1), "--probe", str(p2),
        cwd=project,
    )
    assert log_res.returncode == 0, log_res.stderr

    # Delete local probe files — Bench's immutable snapshot must survive intact.
    p1.unlink()
    p2.unlink()

    view = bench.slab("probes-cli")
    # synthetic + train -> 0 probe-looks, omitted from masthead text
    assert view["header"]["probe_looks"] == 0
    assert "probe-looks" not in view["header"]["text"]
    assert view["header"]["eval_count"] == 1

    lane = view["lanes"][0]
    probe_artifacts = [a for a in lane["artifacts"] if a["role"] == "probe"]
    assert len(probe_artifacts) == 2
    assert {a["name"] for a in probe_artifacts} == {"rot_probe.json", "sweep_probe.json"}

    # Stored immutably under artifacts/<lane_id>/probe/<sha256> and served over /api/ui/.../artifact/...
    for desc in probe_artifacts:
        blob_path = bench.home / "slabs" / "probes-cli" / "artifacts" / "c1" / "probe" / desc["sha256"]
        assert blob_path.is_file()
        art_resp = bench.get(f"/api/ui/slabs/probes-cli/artifact/c1/probe/{desc['name']}")
        assert art_resp.status == 200
        assert art_resp.json()["schema_version"] == 1

    # Projected probes attached on lane
    assert len(lane["probes"]) == 2
    by_pid = {pr["probe_id"]: pr for pr in lane["probes"]}
    assert by_pid["rot_inv"]["predicate_result"]["status"] == "pass"
    assert by_pid["w_sweep"]["has_scrubber"] is True
    assert [c["label"] for c in by_pid["w_sweep"]["conditions"]] == ["0", "0.006", "0.012"]
    assert by_pid["w_sweep"]["predicate_result"]["status"] == "pass"


def test_http_api_rejects_invalid_probe_envelopes_with_400(bench):
    bench.open(name="probe-err", direction="max")

    # Invalid JSON bytes
    resp = bench.log("probe-err", id="bad1", score=0.5, probe=[{"name": "p.json", "data": b64(b"{bad")}])
    assert resp.status == 400

    # Invalid scope
    bad_scope = json.dumps(make_probe(scope="holdout")).encode()
    resp = bench.log("probe-err", id="bad2", score=0.5, probe=[{"name": "p.json", "data": b64(bad_scope)}])
    assert resp.status == 400
    assert "scope" in resp.json()["error"]

    # Missing probe_id
    no_id = make_probe()
    no_id.pop("probe_id")
    resp = bench.log("probe-err", id="bad3", score=0.5, probe=[{"name": "p.json", "data": b64(json.dumps(no_id).encode())}])
    assert resp.status == 400
    assert "probe_id" in resp.json()["error"]

    # Missing rows
    no_rows = make_probe()
    no_rows.pop("rows")
    resp = bench.log("probe-err", id="bad4", score=0.5, probe=[{"name": "p.json", "data": b64(json.dumps(no_rows).encode())}])
    assert resp.status == 400
    assert "rows" in resp.json()["error"]

    # Nothing was appended on rejected logs
    assert bench.slab("probe-err")["lanes"] == []


def test_http_api_diff_probe_pairing_incompatible_fixture_and_test_probe_looks(bench, project):
    bench.open(name="probe-diff", direction="max", budget=2)

    p_a_match = make_probe(
        probe_id="rot_v1", scope="synthetic", fixture_digest="sha256:same",
        rows=[
            {"case": "b1", "condition": "control", "x": "s", "value": 1.0, "status": "ok"},
            {"case": "b1", "condition": "rotated", "x": "s", "value": 1.15, "status": "ok"},
        ],
    )
    p_a_mismatch = make_probe(
        probe_id="abl_v1", scope="train", fixture_digest="sha256:old_fix",
        prediction={"rule": "delta > 0", "preceded_outcome": True},
        rows=[
            {"case": "b1", "condition": "control", "x": "s", "value": 0.5, "status": "ok"},
            {"case": "b1", "condition": "ablated", "x": "s", "value": 0.7, "status": "ok"},
        ],
    )
    resp_a = bench.log(
        "probe-diff", id="a", score=0.60, family="ridge",
        probe=[
            {"name": "rot.json", "data": b64(json.dumps(p_a_match).encode())},
            {"name": "abl.json", "data": b64(json.dumps(p_a_mismatch).encode())},
        ],
    )
    assert resp_a.status == 200, resp_a.text
    assert resp_a.json()["header"]["probe_looks"] == 0
    assert "probe-looks" not in resp_a.json()["header"]["text"]

    p_b_match = make_probe(
        probe_id="rot_v1", scope="synthetic", fixture_digest="sha256:same",
        rows=[
            {"case": "b1", "condition": "control", "x": "s", "value": 1.0, "status": "ok"},
            {"case": "b1", "condition": "rotated", "x": "s", "value": 1.0, "status": "ok"},
        ],
    )
    p_b_mismatch = make_probe(
        probe_id="abl_v1", scope="test", fixture_digest="sha256:new_fix",
        prediction={"rule": "delta > 0", "preceded_outcome": True},
        rows=[
            {"case": "b1", "condition": "control", "x": "s", "value": 0.5, "status": "ok"},
            {"case": "b1", "condition": "ablated", "x": "s", "value": 0.9, "status": "ok"},
        ],
    )
    resp_b = bench.log(
        "probe-diff", id="b", parents=["a"], score=0.72, family="ridge",
        probe=[
            {"name": "rot.json", "data": b64(json.dumps(p_b_match).encode())},
            {"name": "abl.json", "data": b64(json.dumps(p_b_mismatch).encode())},
        ],
    )
    assert resp_b.status == 200, resp_b.text
    assert resp_b.json()["header"]["probe_looks"] == 1
    assert "1 probe-looks" in resp_b.json()["header"]["text"]
    assert resp_b.json()["eval_count"] == 2

    # Unscored lane with a test-scope probe increments probe_looks to 2 WITHOUT pushing over budget=2!
    p_c_test = make_probe(probe_id="test_check", scope="test", fixture_digest="sha256:t1")
    resp_c = bench.log(
        "probe-diff", id="c_diag", parents=["b"], family="ridge",
        probe=[{"name": "test_check.json", "data": b64(json.dumps(p_c_test).encode())}],
    )
    assert resp_c.status == 200, resp_c.text
    assert resp_c.json()["header"]["probe_looks"] == 2
    assert "2 probe-looks" in resp_c.json()["header"]["text"]
    assert resp_c.json()["eval_count"] == 2

    view = bench.slab("probe-diff")
    assert view["budget"]["eval_count"] == 2
    assert view["budget"]["over"] == 0
    assert view["header"]["probe_looks"] == 2

    # Check `?as_of=1` vs `?as_of=2` vs `?as_of=3`
    v1 = bench.get("/api/ui/slabs/probe-diff?as_of=1").json()
    assert v1["header"]["probe_looks"] == 0
    assert "probe-looks" not in v1["header"]["text"]
    v2 = bench.get("/api/ui/slabs/probe-diff?as_of=2").json()
    assert v2["header"]["probe_looks"] == 1
    assert "1 probe-looks" in v2["header"]["text"]

    # Check /diff?a=a&b=b
    diff = bench.get("/api/ui/slabs/probe-diff/diff?a=a&b=b").json()
    items = {it["probe_id"]: it for it in diff["probes"]["items"]}
    assert items["rot_v1"]["status"] == "ok"
    assert items["rot_v1"]["compatible"] is True
    assert items["rot_v1"]["predicate_transition"] == "fixed"
    assert items["abl_v1"]["status"] == "incompatible_fixture"
    assert items["abl_v1"]["compatible"] is False
    assert items["abl_v1"]["paired_rows"] == []

    # List slabs summary also reports probe_looks accurately
    slabs = bench.get("/api/ui/slabs").json()["slabs"]
    mine = next(s for s in slabs if s["slug"] == "probe-diff")
    assert mine["header"]["probe_looks"] == 2
    assert "2 probe-looks" in mine["header"]["text"]


def test_predicate_edge_cases_and_cross_lane_missing_fixture_and_rows():
    # Strict < tolerance, delta >= 0 / <= 0, monotone_decreasing, and null value on status='ok'
    strict_fail = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "max_abs_diff < 1e-6", "preceded_outcome": True},
        rows=[
            {"case": "c1", "condition": "control", "x": "v", "value": 0.0, "status": "ok"},
            {"case": "c1", "condition": "rotated", "x": "v", "value": 1e-6, "status": "ok"},
        ],
    )))
    assert strict_fail["predicate_result"]["status"] == "fail"

    dec_pass = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "monotone_decreasing", "preceded_outcome": True},
        rows=[
            {"case": "c1", "condition": 0, "x": "err", "value": 0.9, "status": "ok"},
            {"case": "c1", "condition": 1, "x": "err", "value": 0.6, "status": "ok"},
            {"case": "c1", "condition": 2, "x": "err", "value": 0.4, "status": "ok"},
        ],
    )))
    assert dec_pass["predicate_result"]["status"] == "pass"
    assert dec_pass["predicate_result"]["observed"]["direction"] == "decreasing"

    null_ok_row = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "delta >= 0", "preceded_outcome": True},
        rows=[
            {"case": "c1", "condition": "control", "x": "v", "value": 0.5, "status": "ok"},
            {"case": "c1", "condition": "int", "x": "v", "value": 0.7, "status": "ok"},
            {"case": "c2", "condition": "control", "x": "v", "value": 0.5, "status": "ok"},
            {"case": "c2", "condition": "int", "x": "v", "value": None, "status": "ok"},
        ],
    )))
    assert null_ok_row["predicate_result"]["status"] == "incomplete"
    assert null_ok_row["paired_rows"][1]["conditions"]["int"]["status"] == "missing_value"

    # Single-condition probe: no scrubber and incomplete predicate
    single = probes.project_probe(probes.validate_probe_payload(make_probe(
        prediction={"rule": "delta > 0", "preceded_outcome": True},
        rows=[{"case": "c1", "condition": "control", "x": "v", "value": 0.5, "status": "ok"}],
    )))
    assert single["has_scrubber"] is False
    assert single["predicate_result"]["status"] == "incomplete"

    # Cross-lane: missing fixture_digest is explicitly incompatible_fixture
    a = {"id": "a", "seal_scope": 1}
    b = {"id": "b", "seal_scope": 1}
    p_no_dig_a = probes.validate_probe_payload(make_probe(probe_id="p1", fixture_digest=None))
    p_no_dig_b = probes.validate_probe_payload(make_probe(probe_id="p1", fixture_digest=None))
    res = probes.pair_probes(a, b, [p_no_dig_a], [p_no_dig_b], comparable=True)
    assert res["items"][0]["status"] == "incompatible_fixture"

    # Cross-lane: mismatched condition keys -> incompatible_conditions
    p_cond_a = probes.validate_probe_payload(make_probe(
        probe_id="p2", fixture_digest="sha256:same",
        rows=[{"case": "c1", "condition": "alpha", "x": "v", "value": 1.0, "status": "ok"}],
    ))
    p_cond_b = probes.validate_probe_payload(make_probe(
        probe_id="p2", fixture_digest="sha256:same",
        rows=[{"case": "c1", "condition": "beta", "x": "v", "value": 1.0, "status": "ok"}],
    ))
    res_cond = probes.pair_probes(a, b, [p_cond_a], [p_cond_b], comparable=True)
    assert res_cond["items"][0]["status"] == "incompatible_conditions"


def test_cli_probe_idempotency_errors_and_static_ui_asset(bench, project):
    r = bench.cli("open", "--name", "probe-idem", cwd=project)
    assert r.returncode == 0, r.stderr

    test_file = write_probe_file(project / "test_probe.json", make_probe(
        probe_id="t1", scope="test", fixture_digest="sha256:t1"
    ))

    # Passing the same probe twice on one CLI call deduplicates cleanly
    r1 = bench.cli(
        "log", "--slab", "probe-idem", "--id", "l1", "--score", "0.5",
        "--probe", str(test_file), "--probe", str(test_file),
        cwd=project,
    )
    assert r1.returncode == 0, r1.stderr
    assert "1 probe-looks" in r1.stdout

    # Identical retry is idempotent and does NOT double-count probe_looks
    r2 = bench.cli(
        "log", "--slab", "probe-idem", "--id", "l1", "--score", "0.5",
        "--probe", str(test_file),
        cwd=project,
    )
    assert r2.returncode == 0, r2.stderr
    assert "identical retry" in r2.stdout
    assert bench.slab("probe-idem")["header"]["probe_looks"] == 1

    # Second observation on l1 without probe keeps probe_looks at 1
    r3 = bench.cli("log", "--slab", "probe-idem", "--id", "l1", "--score", "0.55", cwd=project)
    assert r3.returncode == 0, r3.stderr
    assert bench.slab("probe-idem")["header"]["probe_looks"] == 1

    # Second distinct lane logging the same test probe bytes counts as a second look (+1 -> 2)
    r4 = bench.cli(
        "log", "--slab", "probe-idem", "--id", "l2", "--parent", "l1", "--score", "0.52",
        "--probe", str(test_file),
        cwd=project,
    )
    assert r4.returncode == 0, r4.stderr
    assert bench.slab("probe-idem")["header"]["probe_looks"] == 2

    # CLI rejects missing file and invalid scope before hitting server
    missing = bench.cli("log", "--slab", "probe-idem", "--id", "l3", "--probe", "does_not_exist.json", cwd=project)
    assert missing.returncode != 0
    assert "cannot read --probe" in missing.stderr

    bad_file = write_probe_file(project / "bad.json", make_probe(scope="bogus"))
    bad_res = bench.cli("log", "--slab", "probe-idem", "--id", "l3", "--probe", str(bad_file), cwd=project)
    assert bad_res.returncode != 0
    assert "scope" in bad_res.stderr

    # Static assets serve probes.js and index.html loads it
    assert bench.get("/static/probes.js").status == 200
    assert "/static/probes.js" in bench.get("/").text

