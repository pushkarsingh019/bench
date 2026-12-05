"""Ticket 16: Passive behavioral probing — pure projection seam + CLI/HTTP seam.

Covers:
1. `--pred` snapshot parsing (`.json` and stdlib zero-dep `.npz`/`.npy`),
   byte-carrying CLI shipping, immutable storage under `artifacts/<id>/pred/`,
   and size/malformed-input 400 errors.
2. Deterministic Behavioral Twins (`r >= 0.998`) within a Seal, non-reflowing
   projection, NaN handling, Seal-Seam isolation, and `pred_r` in pair diffs.
3. Concrete Trace Rung (`GET /api/ui/slabs/{slug}/trace`), extrema-preserving
   downsampling (`<= 400` pts), divergence peaks, and honest `"no trace logged"`.
4. Dot-namespaced sub-slice diagnostics (`--slice m37.mse_early=1.133`) keeping
   top-level Slab Bands & score scales clean while grouping paired `A -> B`
   deltas under `m37`.
5. Honest probe coverage counts (`traces: k/N`, `sub-probes: m/N`).
"""

from __future__ import annotations

import base64
import io
import json
import math
import struct
import zipfile

import pytest

from bench import pairs, probing
from bench import projection as p
from test_projection import contract, lane_rec, obs_rec, seal


def make_npy(values: list[float | int], descr: str = "<f8", version: tuple[int, int] = (1, 0)) -> bytes:
    """Build a valid 1D `.npy` buffer using only the Python standard library."""
    kind = descr[1]
    size = int(descr[2:])
    fmt_map = {
        ("f", 2): "e", ("f", 4): "f", ("f", 8): "d",
        ("i", 1): "b", ("i", 2): "h", ("i", 4): "i", ("i", 8): "q",
        ("u", 1): "B", ("u", 2): "H", ("u", 4): "I", ("u", 8): "Q",
    }
    endian = descr[0] if descr[0] in ("<", ">", "=") else "="
    fmt = fmt_map[(kind, size)]
    header_dict = f"{{'descr': {descr!r}, 'fortran_order': False, 'shape': ({len(values)},), }}"
    major, minor = version
    prefix_len = 10 if major == 1 else 12
    raw_header = header_dict.encode("utf-8" if major >= 3 else "latin1")
    pad = (64 - ((prefix_len + len(raw_header) + 1) % 64)) % 64
    header = raw_header + b" " * pad + b"\n"
    if major == 1:
        preamble = b"\x93NUMPY" + bytes([major, minor]) + struct.pack("<H", len(header))
    else:
        preamble = b"\x93NUMPY" + bytes([major, minor]) + struct.pack("<I", len(header))
    payload = struct.pack(f"{endian}{len(values)}{fmt}", *values)
    return preamble + header + payload


def make_npz(entries: dict[str, bytes]) -> bytes:
    """Pack `.npy` buffers into an in-memory `.npz` ZIP archive."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


# ===========================================================================
# Seam 2: Pure parsing, correlation, Behavioral Twins, Trace Rung, sub-slices
# ===========================================================================


def test_parse_pred_json_structured_and_flat_with_nulls_and_targets():
    structured = json.dumps({
        "slices": {"m30": [1.0, 2.0, None, 4.0], "m37": [0.1, 0.2, 0.3]},
        "targets": {"m30": [1.1, 1.9, 3.0, 4.1]},
    }).encode()
    parsed = probing.parse_prediction_bytes("pred.json", structured)
    assert list(parsed["slices"]) == ["m30", "m37"]
    assert math.isnan(parsed["slices"]["m30"][2])
    assert parsed["targets"]["m30"] == [1.1, 1.9, 3.0, 4.1]

    flat = json.dumps({"m30": [1, 2, 3], "m37": [4.5, 5.5]}).encode()
    parsed_flat = probing.parse_prediction_bytes("flat.json", flat)
    assert parsed_flat == {"slices": {"m30": [1.0, 2.0, 3.0], "m37": [4.5, 5.5]}, "targets": {}}


def test_parse_pred_npz_multiple_dtypes_and_versions_zero_dep():
    npz = make_npz({
        "m30.npy": make_npy([1.0, 2.5, float("nan"), 4.0], descr="<f8", version=(1, 0)),
        "m37.npy": make_npy([10, 20, 30], descr="<i4", version=(2, 0)),
        "m38.npy": make_npy([0.5, 1.5, 2.5], descr=">f4", version=(1, 0)),
        "targets/m30.npy": make_npy([1.0, 2.0, 3.0, 4.0], descr="<f4", version=(1, 0)),
        "target__m37.npy": make_npy([11, 19, 31], descr="<u2", version=(1, 0)),
    })
    parsed = probing.parse_prediction_bytes("preds.npz", npz)
    assert list(parsed["slices"]) == ["m30", "m37", "m38"]
    assert math.isnan(parsed["slices"]["m30"][2])
    assert parsed["slices"]["m37"] == [10.0, 20.0, 30.0]
    assert parsed["slices"]["m38"] == pytest.approx([0.5, 1.5, 2.5])
    assert parsed["targets"]["m30"] == pytest.approx([1.0, 2.0, 3.0, 4.0])
    assert parsed["targets"]["m37"] == [11.0, 19.0, 31.0]


def test_parse_prediction_rejects_malformed_and_oversized_inputs():
    with pytest.raises(ValueError):
        probing.parse_prediction_bytes("bad.json", b"{not json")
    with pytest.raises(ValueError):
        probing.parse_prediction_bytes("empty.json", b"{}")
    with pytest.raises(ValueError):
        probing.parse_prediction_bytes("bool.json", json.dumps({"m30": [True, False]}).encode())
    with pytest.raises(ValueError):
        probing.parse_prediction_bytes("mismatch.json", json.dumps({
            "slices": {"m30": [1.0, 2.0]}, "targets": {"m30": [1.0]},
        }).encode())
    # 2D .npy is rejected.
    header_2d = b"{'descr': '<f8', 'fortran_order': False, 'shape': (2, 2), }"
    pad = (64 - ((10 + len(header_2d) + 1) % 64)) % 64
    h = header_2d + b" " * pad + b"\n"
    npy_2d = b"\x93NUMPY\x01\x00" + struct.pack("<H", len(h)) + h + struct.pack("<4d", 1, 2, 3, 4)
    with pytest.raises(ValueError, match="1D"):
        probing.parse_prediction_bytes("two_d.npz", make_npz({"m30.npy": npy_2d}))
    # Over MAX_PRED_BYTES is rejected.
    with pytest.raises(ValueError, match="limit"):
        probing.parse_prediction_bytes("huge.json", b"{" + b" " * probing.MAX_PRED_BYTES + b"}")


def test_behavioral_twin_detection_respects_threshold_nan_and_seals_without_reflow():
    # Base signal of 100 points.
    xs = [math.sin(i * 0.17) + 0.3 * math.cos(i * 0.41) for i in range(100)]
    # Twin: tiny perturbation giving r ~ 0.9994 >= 0.998.
    twin_xs = [v + 0.025 * math.sin(i * 1.3) for i, v in enumerate(xs)]
    # Non-twin: larger perturbation giving r ~ 0.95 < 0.998.
    other_xs = [v + 0.35 * math.cos(i * 0.9) for i, v in enumerate(xs)]

    r_twin, n_twin = probing.pearson_r(xs, twin_xs)
    r_other, _ = probing.pearson_r(xs, other_xs)
    assert n_twin == 100
    assert r_twin is not None and 0.9985 < r_twin < 0.9999
    assert r_other is not None and 0.85 < r_other < 0.98

    # Inject a NaN pair to confirm NaNs are ignored cleanly.
    xs_nan = list(xs)
    xs_nan[10] = float("nan")

    records = [
        lane_rec("a", 1, family="ridge"),
        obs_rec("a", 1, score=0.50, slices={"m30": 0.50}),
        lane_rec("b", 2, family="mlp", parents=["a"]),
        obs_rec("b", 1, score=0.51, slices={"m30": 0.51}),
        lane_rec("c", 3, family="cnn", parents=["a"]),
        obs_rec("c", 1, score=0.52, slices={"m30": 0.52}),
        lane_rec("d_seal2", 4, family="ridge", seal=2),
        obs_rec("d_seal2", 1, score=0.50, slices={"m30": 0.50}),
    ]
    base_slab = contract(records, seals=(seal(1, 1), seal(2, 4)))
    without_pred = p.project_slab(base_slab)

    preds = {
        "a": {"slices": {"m30": xs_nan}, "targets": {}},
        "b": {"slices": {"m30": twin_xs}, "targets": {}},
        "c": {"slices": {"m30": other_xs}, "targets": {}},
        "d_seal2": {"slices": {"m30": xs}, "targets": {}},  # identical to `a`, but in Seal 2!
    }
    with_pred = p.project_slab({**base_slab, "predictions": preds})

    by_id = {l["id"]: l for l in with_pred["lanes"]}
    # `a` and `b` are symmetric Behavioral Twins across different families.
    assert len(by_id["a"]["behavioral_twins"]) == 1
    assert by_id["a"]["behavioral_twins"][0]["twin_id"] == "b"
    assert by_id["a"]["behavioral_twins"][0]["r"] >= 0.998
    assert by_id["a"]["behavioral_twins"][0]["shared_points"] == 99  # 1 NaN skipped
    assert by_id["a"]["behavioral_twins"][0]["same_family"] is False
    assert by_id["b"]["behavioral_twins"][0]["twin_id"] == "a"
    # `c` (r ~ 0.95) is NOT a twin.
    assert by_id["c"]["behavioral_twins"] == []
    # `d_seal2` is in Seal 2 so it is NEVER twinned with `a` in Seal 1.
    assert by_id["d_seal2"]["behavioral_twins"] == []
    assert len(with_pred["probing"]["twin_pairs"]) == 1
    assert with_pred["probing"]["coverage"]["traces"] == 4
    assert with_pred["probing"]["coverage"]["traces_text"] == "traces: 4/4"

    # Non-reflowing guarantee: permanent horizontal addresses are identical.
    pos_before = [(l["id"], l["entry_index"], l["wave_segment"], l["wave_slot"]) for l in without_pred["lanes"]]
    pos_after = [(l["id"], l["entry_index"], l["wave_segment"], l["wave_slot"]) for l in with_pred["lanes"]]
    assert pos_before == pos_after


def test_dot_namespaced_sub_slices_keep_bands_and_scales_clean_and_group_paired_deltas():
    records = [
        lane_rec("a", 1),
        obs_rec("a", 1, score=0.50, slices={
            "m30": 0.60, "m37": 0.40,
            "m37.mse_early": 1.250, "m37.peak_lag": 48.0,
        }),
        lane_rec("b", 2, parents=["a"]),
        obs_rec("b", 1, score=0.58, slices={
            "m30": 0.66, "m37": 0.50,
            "m37.mse_early": 1.133, "m37.peak_lag": 44.0, "m37.phase_err": 0.12,
        }),
        # Also verify dotted keys without a matching top-level slice (e.g. JSONL nested
        # `m.x`/`m.y` or versioned `v1.0`) stay regular top-level slices.
        lane_rec("c", 3),
        obs_rec("c", 1, score=0.45, slices={"v1.0": 0.45, "m.x": 0.1, "m.y": 0.2}),
    ]
    slab = contract(records)
    view = p.project_slab(slab)
    by_id = {l["id"]: l for l in view["lanes"]}

    # Top-level `slices` (Slab Bands) contain ONLY base slices — never `m37.mse_early` or `m37.peak_lag`.
    assert set(by_id["a"]["slices"]) == {"m30", "m37"}
    assert set(by_id["b"]["slices"]) == {"m30", "m37"}
    assert by_id["c"]["slices"] == {"v1.0": 0.45, "m.x": 0.1, "m.y": 0.2}
    assert by_id["c"]["sub_slices"] == {}

    # Grouped diagnostics live cleanly under `sub_slices["m37"]`.
    assert by_id["a"]["sub_slices"] == {"m37": {"mse_early": 1.25, "peak_lag": 48.0}}
    assert by_id["b"]["sub_slices"] == {"m37": {"mse_early": 1.133, "peak_lag": 44.0, "phase_err": 0.12}}

    # Score scale is NOT blown up by `peak_lag=48.0`!
    scale = view["scales"][0]
    assert scale["max"] == pytest.approx(0.66)
    assert scale["hi"] <= 1.0

    # Coverage counts sub-probes honestly (2 of 3 lanes).
    assert view["probing"]["coverage"]["sub_probes"] == 2
    assert view["probing"]["coverage"]["sub_probes_text"] == "sub-probes: 2/3"

    # Pair comparison computes paired win/tie/loss strictly over top-level slices (`m30`, `m37`)
    # and groups `m37.*` deltas cleanly under `sub_slices["m37"]`.
    pair = pairs.compare_lanes(by_id["a"], by_id["b"], "max", 0.01, by_id)
    assert pair["slices"]["shared"] == ["m30", "m37"]
    assert pair["paired"]["m"] == 2
    assert pair["paired"]["wins"] == 2
    assert "m37" in pair["sub_slices"]
    sub_by_probe = {row["probe"]: row for row in pair["sub_slices"]["m37"]}
    assert sub_by_probe["mse_early"]["a"] == pytest.approx(1.25)
    assert sub_by_probe["mse_early"]["b"] == pytest.approx(1.133)
    assert sub_by_probe["mse_early"]["delta"] == pytest.approx(1.133 - 1.25)
    assert sub_by_probe["peak_lag"]["delta"] == pytest.approx(-4.0)
    assert sub_by_probe["phase_err"]["a"] is None and sub_by_probe["phase_err"]["b"] == pytest.approx(0.12)
    assert sub_by_probe["phase_err"]["delta"] is None


def test_trace_rung_downsampling_preserves_divergence_peaks_and_handles_missing_traces():
    n = 1500
    a_vec = [math.sin(i * 0.02) for i in range(n)]
    b_vec = list(a_vec)
    b_vec[731] += 2.5  # sharpest divergence peak
    b_vec[205] -= 1.8  # second divergence peak
    t_vec = [math.sin(i * 0.02) + 0.1 for i in range(n)]

    trace = probing.build_slice_trace(
        "m37", "a", "b",
        {"slices": {"m37": a_vec}, "targets": {}},
        {"slices": {"m37": b_vec}, "targets": {"m37": t_vec}},
        comparable=True,
        max_points=400,
    )
    assert trace["status"] == "ok"
    assert trace["n_points"] == 1500
    assert trace["downsampled"] is True
    assert len(trace["indices"]) <= 400
    assert len(trace["a"]) == len(trace["b"]) == len(trace["target"]) == len(trace["residual"]) == len(trace["indices"])
    assert trace["max_abs_diff"] == pytest.approx(2.5)
    peak_indices = [pk["index"] for pk in trace["divergence_peaks"]]
    assert 731 in peak_indices and 205 in peak_indices
    assert 731 in trace["indices"] and 205 in trace["indices"]
    # JSON serializable cleanly (no NaN literals).
    json.dumps(trace, allow_nan=False)

    # Missing traces report honestly, never fabricated.
    missing = probing.build_slice_trace("m37", "a", "b", None, None)
    assert missing["status"] == "no_trace"
    assert missing["message"] == "no trace logged"
    assert missing["a"] is None and missing["b"] is None

    # One-sided trace reports honestly.
    b_only = probing.build_slice_trace("m37", "a", "b", None, {"slices": {"m37": [1.0, 2.0]}, "targets": {}})
    assert b_only["status"] == "b_only"
    assert b_only["a"] is None and b_only["a_message"] == "no trace logged"
    assert b_only["b"] == [1.0, 2.0]


# ===========================================================================
# Seam 1: Real CLI + HTTP API + immutable Store
# ===========================================================================


def test_cli_pred_json_and_npz_shipping_immutable_store_and_twins_over_http(bench, project):
    assert bench.cli("open", "--name", "probe", cwd=project).returncode == 0

    xs = [math.sin(i * 0.2) for i in range(80)]
    twin_xs = [v + 0.015 * math.cos(i * 1.1) for i, v in enumerate(xs)]
    diff_xs = [v + 0.5 * math.cos(i * 0.7) for i, v in enumerate(xs)]
    target_xs = [v + 0.05 for v in xs]

    pred_a = project / "pred_a.json"
    pred_a.write_text(json.dumps({"slices": {"m30": xs, "m37": xs}, "targets": {"m37": target_xs}}))
    pred_b = project / "pred_b.npz"
    pred_b.write_bytes(make_npz({
        "m30.npy": make_npy(twin_xs, "<f4"),
        "m37.npy": make_npy(twin_xs, "<f4"),
        "targets/m37.npy": make_npy(target_xs, "<f4"),
    }))
    pred_c = project / "pred_c.json"
    pred_c.write_text(json.dumps({"m30": diff_xs, "m37": diff_xs}))

    r1 = bench.cli(
        "log", "--id", "lane_a", "--family", "fam_ridge", "--score", "0.60",
        "--slice", "m30=0.62", "--slice", "m37=0.58",
        "--slice", "m37.mse_early=1.25", "--slice", "m37.peak_lag=48",
        "--pred", "pred_a.json", cwd=project,
    )
    assert r1.returncode == 0, r1.stderr

    r2 = bench.cli(
        "log", "--id", "lane_b", "--parent", "lane_a", "--family", "fam_mlp", "--score", "0.61",
        "--slice", "m30=0.63", "--slice", "m37=0.59",
        "--slice", "m37.mse_early=1.13", "--slice", "m37.peak_lag=44",
        "--pred", "pred_b.npz", cwd=project,
    )
    assert r2.returncode == 0, r2.stderr

    r3 = bench.cli(
        "log", "--id", "lane_c", "--parent", "lane_a", "--family", "fam_cnn", "--score", "0.65",
        "--slice", "m30=0.68", "--slice", "m37=0.62",
        "--pred", "pred_c.json", cwd=project,
    )
    assert r3.returncode == 0, r3.stderr

    # Lane without `--pred` for partial coverage test.
    r4 = bench.cli(
        "log", "--id", "lane_d", "--parent", "lane_a", "--family", "fam_bare", "--score", "0.55",
        "--slice", "m30=0.55", "--slice", "m37=0.55", cwd=project,
    )
    assert r4.returncode == 0, r4.stderr

    # Delete original project files to prove the daemon stored immutable bytes under artifacts/<id>/pred/.
    pred_a.unlink()
    pred_b.unlink()
    pred_c.unlink()

    pred_dir_a = bench.home / "slabs" / "probe" / "artifacts" / "lane_a" / "pred"
    pred_dir_b = bench.home / "slabs" / "probe" / "artifacts" / "lane_b" / "pred"
    assert pred_dir_a.is_dir() and len(list(pred_dir_a.iterdir())) == 1
    assert pred_dir_b.is_dir() and len(list(pred_dir_b.iterdir())) == 1

    # Slab projection: Behavioral Twins, clean Bands, honest partial coverage.
    slab = bench.slab("probe")
    by_id = {l["id"]: l for l in slab["lanes"]}
    assert slab["probing"]["coverage"]["total_lanes"] == 4
    assert slab["probing"]["coverage"]["traces"] == 3
    assert slab["probing"]["coverage"]["sub_probes"] == 2
    assert slab["probing"]["coverage"]["traces_text"] == "traces: 3/4"
    assert slab["probing"]["coverage"]["sub_probes_text"] == "sub-probes: 2/4"

    assert set(by_id["lane_a"]["slices"]) == {"m30", "m37"}
    assert by_id["lane_a"]["sub_slices"] == {"m37": {"mse_early": 1.25, "peak_lag": 48.0}}
    assert by_id["lane_b"]["behavioral_twins"][0]["twin_id"] == "lane_a"
    assert by_id["lane_b"]["behavioral_twins"][0]["r"] >= 0.998
    assert by_id["lane_c"]["behavioral_twins"] == []
    assert by_id["lane_d"]["has_pred"] is False

    # Pair diff: twin pair exposes `pred_r >= 0.998`, `behavioral_twin`, and grouped `sub_slices`.
    diff_ab = bench.get("/api/ui/slabs/probe/diff?a=lane_a&b=lane_b")
    assert diff_ab.status == 200, diff_ab.text
    dab = diff_ab.json()
    assert dab["pred_status"] == "ok"
    assert dab["pred_r"] >= 0.998
    assert dab["behavioral_twin"]["twin_id"] == "lane_a"
    assert dab["slices"]["shared"] == ["m30", "m37"]
    sub_m37 = {r["probe"]: r for r in dab["sub_slices"]["m37"]}
    assert sub_m37["mse_early"]["delta"] == pytest.approx(-0.12)
    assert sub_m37["peak_lag"]["delta"] == pytest.approx(-4.0)

    # Non-twin pair still exposes `pred_r` directly even when below 0.998!
    diff_ac = bench.get("/api/ui/slabs/probe/diff?a=lane_a&b=lane_c")
    assert diff_ac.status == 200
    dac = diff_ac.json()
    assert dac["pred_status"] == "ok"
    assert dac["pred_r"] is not None and dac["pred_r"] < 0.998
    assert dac["behavioral_twin"] is None

    # Pair with missing trace reports honestly.
    diff_ad = bench.get("/api/ui/slabs/probe/diff?a=lane_a&b=lane_d").json()
    assert diff_ad["pred_status"] == "b_no_trace"
    assert diff_ad["pred_r"] is None

    # Concrete Trace Rung endpoint (`GET /api/ui/slabs/{slug}/trace`).
    tr_ab = bench.get("/api/ui/slabs/probe/trace?a=lane_a&b=lane_b&slice=m37")
    assert tr_ab.status == 200, tr_ab.text
    tab = tr_ab.json()
    assert tab["status"] == "ok"
    assert tab["n_points"] == 80 and tab["downsampled"] is False
    assert tab["r"] >= 0.998
    assert len(tab["a"]) == 80 and len(tab["b"]) == 80 and len(tab["target"]) == 80
    assert len(tab["divergence_peaks"]) >= 1

    # Missing trace endpoint reports `"no trace logged"`.
    tr_dd = bench.get("/api/ui/slabs/probe/trace?a=lane_d&b=lane_d&slice=m37")
    assert tr_dd.status == 200
    assert tr_dd.json()["status"] == "no_trace"
    assert tr_dd.json()["message"] == "no trace logged"

    # Bad trace requests return clean 400 / 404.
    assert bench.get("/api/ui/slabs/probe/trace?b=lane_a").status == 400
    assert bench.get("/api/ui/slabs/probe/trace?b=ghost&slice=m37").status == 404

    # Artifact download route serves stored pred snapshot.
    art_resp = bench.get("/api/ui/slabs/probe/artifact/lane_a/pred/pred_a.json")
    assert art_resp.status == 200
    assert json.loads(art_resp.body)["slices"]["m30"] == xs

    # Frontend asset serving sanity check.
    assert bench.get("/static/probing.js").status == 200
    assert "/static/probing.js" in bench.get("/").text


def test_pred_size_limit_and_malformed_payloads_return_clean_400_and_cli_error(bench, project):
    bench.open(name="limits")

    # Direct HTTP: malformed pred JSON -> 400.
    bad_json = bench.log("limits", id="bad1", pred={"name": "p.json", "data": b64(b"{broken")})
    assert bad_json.status == 400
    assert "malformed" in bad_json.json()["error"]

    # Direct HTTP: bad .npz -> 400.
    bad_npz = bench.log("limits", id="bad2", pred={"name": "p.npz", "data": b64(b"not a zip")})
    assert bad_npz.status == 400

    # Direct HTTP: > MAX_PRED_BYTES (8 MiB) -> 400.
    too_big = bench.log(
        "limits", id="big1",
        pred={"name": "huge.json", "data": b64(b"x" * (probing.MAX_PRED_BYTES + 1))},
    )
    assert too_big.status == 400
    assert "limit" in too_big.json()["error"]

    # CLI: malformed pred file fails cleanly before shipping.
    bad_file = project / "bad.json"
    bad_file.write_text('{"slices": "not-an-object"}')
    res = bench.cli("log", "--slab", "limits", "--id", "cli_bad", "--pred", "bad.json", cwd=project)
    assert res.returncode == 1
    assert "bench:" in res.stderr

    # Immutable snapshot: re-logging with a different pred keeps the first snapshot.
    good1 = project / "g1.json"
    good1.write_text(json.dumps({"m30": [1.0, 2.0, 3.0]}))
    good2 = project / "g2.json"
    good2.write_text(json.dumps({"m30": [9.0, 8.0, 7.0]}))
    assert bench.cli("log", "--slab", "limits", "--id", "imm", "--score", "0.5", "--pred", "g1.json", cwd=project).returncode == 0
    # Identical retry is idempotent.
    retry = bench.cli("log", "--slab", "limits", "--id", "imm", "--score", "0.5", "--pred", "g1.json", cwd=project)
    assert retry.returncode == 0 and "identical retry" in retry.stdout
    # Different pred on re-log appends observation but keeps first snapshot.
    relog = bench.cli("log", "--slab", "limits", "--id", "imm", "--score", "0.6", "--pred", "g2.json", cwd=project)
    assert relog.returncode == 0 and "keeps the snapshot of its first log" in relog.stderr
    tr = bench.get("/api/ui/slabs/limits/trace?b=imm&slice=m30").json()
    assert tr["b"] == [1.0, 2.0, 3.0]


def test_cross_seal_isolation_and_as_of_temporal_twins_and_recheck_sub_slices(bench, project):
    eval_md = project / "EVAL.md"
    eval_md.write_text("v1\n")
    assert bench.cli("open", "EVAL.md", "--name", "sealed", cwd=project).returncode == 0

    vec = [math.sin(i * 0.25) for i in range(60)]
    p1 = project / "p1.json"
    p1.write_text(json.dumps({"slices": {"m37": vec}}))

    assert bench.cli(
        "log", "--id", "s1_a", "--score", "0.5",
        "--slice", "m37=0.5", "--slice", "m37.mse_early=1.40",
        "--pred", "p1.json", cwd=project,
    ).returncode == 0
    # Append second eval and then recheck on sub-slice diagnostic.
    assert bench.cli(
        "log", "--id", "s1_a", "--score", "0.6",
        "--slice", "m37=0.6", "--slice", "m37.mse_early=1.20", cwd=project,
    ).returncode == 0
    assert bench.cli(
        "log", "--id", "s1_a", "--kind", "recheck", "--score", "0.55",
        "--slice", "m37=0.55", "--slice", "m37.mse_early=1.10", cwd=project,
    ).returncode == 0
    assert bench.cli(
        "log", "--id", "s1_b", "--parent", "s1_a", "--score", "0.56",
        "--slice", "m37=0.56", "--slice", "m37.mse_early=1.05",
        "--pred", "p1.json", cwd=project,
    ).returncode == 0

    # Open Seal 2 and log identical predictions.
    eval_md.write_text("v2\n")
    assert bench.cli(
        "log", "--id", "s2_c", "--parent", "s1_a", "--re-seal", "--score", "0.55",
        "--slice", "m37=0.55", "--slice", "m37.mse_early=1.00",
        "--pred", "p1.json", cwd=project,
    ).returncode == 0

    # Recheck superseded sub-slice diagnostic cleanly.
    live = bench.slab("sealed")
    by_id = {l["id"]: l for l in live["lanes"]}
    assert by_id["s1_a"]["sub_slices"] == {"m37": {"mse_early": pytest.approx(1.10)}}
    # s1_a and s1_b are twins in Seal 1; s2_c in Seal 2 is NEVER twinned with Seal 1.
    assert [t["twin_id"] for t in by_id["s1_a"]["behavioral_twins"]] == ["s1_b"]
    assert by_id["s2_c"]["behavioral_twins"] == []

    # Cross-seal diff & trace respect the Seal Seam.
    cross_diff = bench.get("/api/ui/slabs/sealed/diff?a=s1_a&b=s2_c").json()
    assert cross_diff["status"] == "cross_seal"
    assert cross_diff["pred_status"] == "cross_seal" and cross_diff["pred_r"] is None
    assert cross_diff["sub_slices"]["m37"][0]["delta"] is None
    cross_trace = bench.get("/api/ui/slabs/sealed/trace?a=s1_a&b=s2_c&slice=m37").json()
    assert cross_trace["status"] == "cross_seal" and cross_trace["comparable"] is False

    # As-of entry 1: s1_b didn't exist yet, so s1_a has no twins and coverage is 1/1.
    as_of_1 = bench.get("/api/ui/slabs/sealed?as_of=1").json()
    assert as_of_1["probing"]["coverage"]["traces_text"] == "traces: 1/1"
    assert as_of_1["lanes"][0]["behavioral_twins"] == []

