"""Ticket 13: Passive honesty overlays — baseline twins, wave sibling noise band,
auto-LOSO single-slice alarm, and Devil's Advocate strip.

Covers both seams:
1. Pure projection seam (`bench.honesty`, `bench.projection.project_slab`, `bench.pairs.compare_lanes`).
2. HTTP API + CLI seam (`GET /api/ui/slabs/{slug}`, `GET /api/ui/slabs/{slug}/diff`,
   including the real imported 351-row VMHvl ledger).
"""

from __future__ import annotations

import math
from urllib.parse import quote

import pytest

from bench import honesty, pairs
from bench import projection as p
from test_api import VMHVL_351, VMHVL_FLAGS, bench_import
from test_projection import contract, lane_rec, obs_rec, seal, slab


def _make_slab(records, *, direction="max", epsilon=0.0, guards=(), seals=(), tiers=None, meta_extra=None):
    data = contract(records, guards=guards, epsilon=epsilon, direction=direction, seals=seals)
    if tiers is not None:
        data["tiers"] = {"order": list(tiers) + ["unsorted"], "family_tier": {t: t for t in tiers}}
    if meta_extra:
        data["meta"].update(meta_extra)
    return data


def _lane_by_id(proj, lane_id):
    return next(l for l in proj["lanes"] if l["id"] == lane_id)


# --- Seam 2: Baseline / Shortcut Twin detection ----------------------------


def test_pearson_r_handles_exact_correlation_zero_variance_and_nan():
    assert honesty.pearson_r([1.0, 2.0, 3.0], [2.0, 4.0, 6.0]) == pytest.approx(1.0)
    assert honesty.pearson_r([1.0, 2.0, 3.0], [6.0, 4.0, 2.0]) == pytest.approx(-1.0)
    assert honesty.pearson_r([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) is None
    assert honesty.pearson_r([1.0, 2.0, 3.0], [5.0, 5.0, 5.0]) is None
    assert honesty.pearson_r([1.0], [1.0]) is None
    assert honesty.pearson_r([1.0, float("nan"), 3.0], [1.0, 2.0, 3.0]) is None


def test_baseline_identification_checks_family_and_meta_never_non_baseline_roots():
    b_fam = {"id": "b1", "family": "baseline", "parents": [], "observations": []}
    b_fam_case = {"id": "b2", "family": "Baseline", "parents": ["root"], "observations": []}
    b_lane_meta = {"id": "b3", "family": "Track1", "meta": {"baseline": True}, "observations": []}
    b_obs_meta_str = {
        "id": "b4", "family": "Track1",
        "observations": [{"obs_index": 1, "kind": "eval", "meta": {"baseline": "true"}}],
    }
    b_obs_meta_one = {
        "id": "b5", "family": "Track1",
        "observations": [{"obs_index": 1, "kind": "eval", "meta": {"baseline": "1"}}],
    }
    non_base_root = {"id": "f1", "family": "Track1", "parents": [], "declared_root": True, "observations": []}
    cross_seal_meta = {
        "id": "f2", "family": "Track1",
        "observations": [{"obs_index": 1, "kind": "eval", "cross_seal": True, "meta": {"baseline": True}}],
    }

    for lane in (b_fam, b_fam_case, b_lane_meta, b_obs_meta_str, b_obs_meta_one):
        assert honesty.is_baseline_lane(lane) is True, lane["id"]
    for lane in (non_base_root, cross_seal_meta):
        assert honesty.is_baseline_lane(lane) is False, lane["id"]


def test_baseline_twin_detects_high_correlation_ignores_missing_slices_and_respects_threshold():
    base_slices = {"s1": 0.10, "s2": 0.30, "s3": 0.60, "s4": 0.90}
    # Linearly shifted + scaled version -> r == 1.0, with one extra slice only on cand
    twin_slices = {"s1": 0.20, "s2": 0.40, "s3": 0.70, "s4": 1.00, "s5": 0.50}
    # Only 2 shared slices -> must NOT trigger (needs >= 3)
    too_few = {"s1": 0.20, "s2": 0.40, "s9": 0.99}
    # Missing s1 and s2 would look correlated only if imputed as 0! Real shared = s2,s3,s4 has negative corr.
    anti = {"s2": 0.90, "s3": 0.60, "s4": 0.10}
    # Zero variance candidate -> r is None, never crashes
    flat = {"s1": 0.5, "s2": 0.5, "s3": 0.5, "s4": 0.5}

    records = [
        lane_rec("B0", 1, family="baseline"),
        obs_rec("B0", 1, score=0.475, slices=base_slices),
        lane_rec("C_twin", 2, parents=["B0"], family="model"),
        obs_rec("C_twin", 1, score=0.56, slices=twin_slices),
        lane_rec("C_few", 3, parents=["B0"], family="model"),
        obs_rec("C_few", 1, score=0.53, slices=too_few),
        lane_rec("C_anti", 4, parents=["B0"], family="model"),
        obs_rec("C_anti", 1, score=0.53, slices=anti),
        lane_rec("C_flat", 5, parents=["B0"], family="model"),
        obs_rec("C_flat", 1, score=0.50, slices=flat),
    ]
    proj = p.project_slab(_make_slab(records))

    assert _lane_by_id(proj, "B0")["baseline_twin"] is None
    assert _lane_by_id(proj, "B0")["is_baseline"] is True
    twin = _lane_by_id(proj, "C_twin")["baseline_twin"]
    assert twin is not None
    assert twin["baseline_id"] == "B0"
    assert twin["r"] == pytest.approx(1.0)
    assert twin["shared_slices"] == 4
    assert twin["threshold"] == pytest.approx(0.85)
    assert _lane_by_id(proj, "C_few")["baseline_twin"] is None
    assert _lane_by_id(proj, "C_anti")["baseline_twin"] is None
    assert _lane_by_id(proj, "C_flat")["baseline_twin"] is None


def test_baseline_twin_respects_seal_boundary_and_picks_strongest_baseline():
    s_b1 = {"s1": 0.1, "s2": 0.4, "s3": 0.5, "s4": 0.9}
    s_b2 = {"s1": 0.1, "s2": 0.2, "s3": 0.8, "s4": 0.9}
    s_c = {"s1": 0.15, "s2": 0.25, "s3": 0.85, "s4": 0.95}  # r=1.0 with B2, ~0.92 with B1
    records = [
        lane_rec("B1", 1, family="baseline", seal=1),
        obs_rec("B1", 1, score=0.475, slices=s_b1),
        lane_rec("B2", 2, family="baseline", seal=1),
        obs_rec("B2", 1, score=0.50, slices=s_b2),
        lane_rec("C1", 3, parents=["B1"], family="model", seal=1),
        obs_rec("C1", 1, score=0.55, slices=s_c),
        # Seal 2 has NO baseline; C2 shares identical slices with B2 from Seal 1 -> must NOT match across Seal!
        lane_rec("C2", 4, parents=["C1"], family="model", seal=2),
        obs_rec("C2", 1, score=0.55, slices=s_c),
    ]
    proj = p.project_slab(_make_slab(records, seals=[seal(1, 1), seal(2, 4)]))

    assert _lane_by_id(proj, "C1")["baseline_twin"]["baseline_id"] == "B2"
    assert _lane_by_id(proj, "C1")["baseline_twin"]["r"] == pytest.approx(1.0)
    assert _lane_by_id(proj, "C2")["baseline_twin"] is None

    # Configurable threshold via slab meta: raising threshold above ~0.95 filters out B1-only match
    records_one = [
        lane_rec("B1", 1, family="baseline"),
        obs_rec("B1", 1, score=0.475, slices=s_b1),
        lane_rec("C1", 2, parents=["B1"], family="model"),
        obs_rec("C1", 1, score=0.55, slices=s_c),
    ]
    proj_default = p.project_slab(_make_slab(records_one))
    r_val = _lane_by_id(proj_default, "C1")["baseline_twin"]["r"]
    assert 0.85 < r_val < 0.98
    proj_strict = p.project_slab(_make_slab(records_one, meta_extra={"baseline_twin_threshold": 0.99}))
    assert _lane_by_id(proj_strict, "C1")["baseline_twin"] is None


# --- Seam 2: Wave Sibling Noise Band ---------------------------------------


def test_wave_sibling_noise_band_groups_tier_within_wave_and_falls_back_to_wave():
    records = [
        # Wave 1: parent
        lane_rec("P", 1, family="Track1", wave=1),
        obs_rec("P", 1, score=0.50),
        # Wave 2: 3 siblings in Track1 (scores 0.50, 0.52, 0.54 -> range=0.04, half_range=0.02, iqr=0.02)
        # plus 1 sibling in Track2 (score 0.90) -> Track2 has < 3 siblings so falls back to whole Wave 2!
        lane_rec("A1", 2, parents=["P"], family="Track1", wave=2),
        obs_rec("A1", 1, score=0.50),
        lane_rec("A2", 3, parents=["P"], family="Track1", wave=2),
        obs_rec("A2", 1, score=0.52),
        lane_rec("A3", 4, parents=["P"], family="Track1", wave=2),
        obs_rec("A3", 1, score=0.54),
        lane_rec("B1", 5, parents=["P"], family="Track2", wave=2),
        obs_rec("B1", 1, score=0.90),
        # Wave 3: only 2 scored siblings -> no noise band
        lane_rec("D1", 6, parents=["A3"], family="Track1", wave=3),
        obs_rec("D1", 1, score=0.60),
        lane_rec("D2", 7, parents=["A3"], family="Track1", wave=3),
        obs_rec("D2", 1, score=0.62),
    ]
    proj = p.project_slab(_make_slab(records, epsilon=0.01, tiers=["Track1", "Track2"]))

    # A2: delta = +0.02 vs P; Track1 Wave 2 band = 0.02 -> within noise band, sub_noise_gain=True!
    nb_a2 = _lane_by_id(proj, "A2")["noise_band"]
    assert nb_a2["scope"] == "tier_wave"
    assert nb_a2["n_siblings"] == 3
    assert nb_a2["range"] == pytest.approx(0.04)
    assert nb_a2["half_range"] == pytest.approx(0.02)
    assert nb_a2["iqr"] == pytest.approx(0.02)
    assert nb_a2["within_noise_band"] is True
    assert nb_a2["beats_epsilon"] is True
    assert nb_a2["sub_noise_gain"] is True

    # A3: delta = +0.04 vs P; beats both epsilon (0.01) and band (0.02) -> NOT within noise band!
    nb_a3 = _lane_by_id(proj, "A3")["noise_band"]
    assert nb_a3["within_noise_band"] is False
    assert nb_a3["beats_epsilon"] is True
    assert nb_a3["beats_noise"] is True
    assert nb_a3["sub_noise_gain"] is False

    # B1: Track2 has only 1 sibling in Wave 2 -> falls back to wave-level (4 scored lanes)
    nb_b1 = _lane_by_id(proj, "B1")["noise_band"]
    assert nb_b1["scope"] == "wave"
    assert nb_b1["n_siblings"] == 4
    assert nb_b1["within_noise_band"] is False

    # Wave 3 has only 2 scored lanes -> None
    assert _lane_by_id(proj, "D1")["noise_band"] is None

    # Wave segment also carries noise_band metadata
    w2 = next(w for w in proj["waves"] if w["key"] == "wave:2")
    assert w2["noise_band"]["n_siblings"] == 4
    assert w2["by_tier"]["Track1"]["noise_band"]["n_siblings"] == 3


def test_wave_noise_band_handles_min_direction():
    records = [
        lane_rec("P", 1, family="opt", wave=1),
        obs_rec("P", 1, score=1.00),
        lane_rec("C1", 2, parents=["P"], family="opt", wave=2),
        obs_rec("C1", 1, score=0.98),
        lane_rec("C2", 3, parents=["P"], family="opt", wave=2),
        obs_rec("C2", 1, score=0.94),
        lane_rec("C3", 4, parents=["P"], family="opt", wave=2),
        obs_rec("C3", 1, score=0.90),
    ]
    proj = p.project_slab(_make_slab(records, direction="min", epsilon=0.01, tiers=["opt"]))
    # band = 0.04; C1 gain = +0.02 (within band), C3 gain = +0.10 (clears band)
    assert _lane_by_id(proj, "C1")["noise_band"]["sub_noise_gain"] is True
    assert _lane_by_id(proj, "C3")["noise_band"]["sub_noise_gain"] is False


# --- Seam 2: Auto-LOSO single-slice alarm ----------------------------------


def test_single_slice_alarm_triggers_on_share_over_50_percent_and_loso_collapse():
    # A -> B: 4 slices; s3 carries +0.20 while s1,s2,s4 move +0.01, -0.01, +0.00 -> share = 1.0 (100%)
    # agg_delta = +0.05; dropping s3 -> dropped_delta = 0.00 < epsilon (0.01) -> kills_gain=True!
    records = [
        lane_rec("A", 1, family="m"),
        obs_rec("A", 1, score=0.50, slices={"s1": 0.50, "s2": 0.50, "s3": 0.50, "s4": 0.50}),
        lane_rec("B", 2, parents=["A"], family="m"),
        obs_rec("B", 1, score=0.55, slices={"s1": 0.51, "s2": 0.49, "s3": 0.70, "s4": 0.50}),
        # Uniform gain across all 4 slices (+0.05 each): share = 0.25, dropping any leaves +0.05 -> NO alarm
        lane_rec("C", 3, parents=["A"], family="m"),
        obs_rec("C", 1, score=0.55, slices={"s1": 0.55, "s2": 0.55, "s3": 0.55, "s4": 0.55}),
    ]
    proj = p.project_slab(_make_slab(records, epsilon=0.01))

    alarm_b = _lane_by_id(proj, "B")["single_slice_alarm"]
    assert alarm_b is not None
    assert alarm_b["dominant_slice"] == "s3"
    assert alarm_b["share"] == pytest.approx(1.0)
    assert alarm_b["dropped_delta"] == pytest.approx(0.0)
    assert alarm_b["dropped_score"] == pytest.approx(0.50)
    assert alarm_b["kills_gain"] is True
    assert _lane_by_id(proj, "C")["single_slice_alarm"] is None

    # Also exposed directly via pairs.compare_lanes
    by_id = {l["id"]: l for l in proj["lanes"]}
    pair_out = pairs.compare_lanes(by_id["A"], by_id["B"], "max", 0.01, by_id)
    assert pair_out["single_slice_alarm"]["dominant_slice"] == "s3"
    assert pair_out["single_slice_alarm"]["kills_gain"] is True


def test_single_slice_alarm_triggers_when_drop_kills_epsilon_even_below_50_percent_share():
    # 3 slices with gains +0.0135, +0.009, +0.0075 -> sum=0.030, agg=0.010 == epsilon.
    # Top slice share = 0.45 (<= 0.50), BUT dropping s1 leaves (0.009 + 0.0075)/2 = 0.00825 < 0.01!
    records = [
        lane_rec("A", 1),
        obs_rec("A", 1, score=0.50, slices={"s1": 0.50, "s2": 0.50, "s3": 0.50}),
        lane_rec("B", 2, parents=["A"]),
        obs_rec("B", 1, score=0.51, slices={"s1": 0.5135, "s2": 0.509, "s3": 0.5075}),
    ]
    proj = p.project_slab(_make_slab(records, epsilon=0.01))
    alarm = _lane_by_id(proj, "B")["single_slice_alarm"]
    assert alarm is not None
    assert alarm["dominant_slice"] == "s1"
    assert alarm["share"] == pytest.approx(0.45)
    assert alarm["dropped_delta"] == pytest.approx(0.00825)
    assert alarm["kills_gain"] is True
    assert alarm["drops_below_epsilon"] is True


def test_single_slice_alarm_triggers_when_drop_breaks_score_guard_and_never_imputes_missing():
    # Dropping s1 drops mean score from 0.72 (>= 0.70) to 0.65 (< 0.70) -> fails score guard
    records = [
        lane_rec("A", 1),
        obs_rec("A", 1, score=0.60, slices={"s1": 0.60, "s2": 0.60, "s3": 0.60, "only_a": 0.99}),
        lane_rec("B", 2, parents=["A"]),
        obs_rec("B", 1, score=0.72, slices={"s1": 0.86, "s2": 0.65, "s3": 0.65, "only_b": 0.99},
                guards={"score": 0.72}),
    ]
    guards = [{"name": "score", "op": ">=", "value": 0.70}]
    proj = p.project_slab(_make_slab(records, epsilon=0.01, guards=guards))
    alarm = _lane_by_id(proj, "B")["single_slice_alarm"]
    assert alarm is not None
    assert alarm["dominant_slice"] == "s1"
    assert alarm["n_shared"] == 3  # only_a and only_b are ignored, never imputed as 0
    assert alarm["dropped_score"] == pytest.approx(0.65)
    assert alarm["drops_below_guard"] is True
    assert alarm["failed_guards"] == ["score"]
    assert alarm["kills_gain"] is True


def test_single_slice_alarm_supports_min_direction():
    records = [
        lane_rec("A", 1),
        obs_rec("A", 1, score=1.0, slices={"s1": 1.0, "s2": 1.0, "s3": 1.0}),
        lane_rec("B", 2, parents=["A"]),
        obs_rec("B", 1, score=0.90, slices={"s1": 0.70, "s2": 1.0, "s3": 1.0}),
    ]
    proj = p.project_slab(_make_slab(records, direction="min", epsilon=0.05))
    alarm = _lane_by_id(proj, "B")["single_slice_alarm"]
    assert alarm is not None
    assert alarm["dominant_slice"] == "s1"
    assert alarm["share"] == pytest.approx(1.0)
    assert alarm["dropped_delta"] == pytest.approx(0.0)
    assert alarm["kills_gain"] is True


# --- Seam 2: Devil's Advocate ordering & temporal as_of --------------------


def test_devils_advocate_orders_catches_by_severity_and_works_as_of():
    # Lane C triggers ALL FOUR catches: baseline twin, single-slice LOSO collapse,
    # within wave noise band, and a regressing worst slice!
    records = [
        lane_rec("B0", 1, family="baseline", wave=1),
        obs_rec("B0", 1, score=0.40, slices={"s1": 0.10, "s2": 0.30, "s3": 0.80, "s4": 0.40}),
        lane_rec("P", 2, parents=["B0"], family="m", wave=1),
        obs_rec("P", 1, score=0.50, slices={"s1": 0.30, "s2": 0.50, "s3": 0.60, "s4": 0.60}),
        # Wave 2: 3 siblings with range 0.10 -> band = 0.05
        lane_rec("S1", 3, parents=["P"], family="m", wave=2),
        obs_rec("S1", 1, score=0.46, slices={"s1": 0.46, "s2": 0.46, "s3": 0.46, "s4": 0.46}),
        lane_rec("S2", 4, parents=["P"], family="m", wave=2),
        obs_rec("S2", 1, score=0.56, slices={"s1": 0.56, "s2": 0.56, "s3": 0.56, "s4": 0.56}),
        # C: score 0.525 (delta +0.025 vs P, inside band 0.05); slices track B0 (r > 0.90);
        # s3 jumps +0.35 while s1 drops -0.10 -> single-slice dominated & s1 regressed!
        lane_rec("C", 5, parents=["P"], family="m", wave=2),
        obs_rec("C", 1, score=0.525, slices={"s1": 0.20, "s2": 0.45, "s3": 0.95, "s4": 0.50}),
    ]
    data = _make_slab(records, epsilon=0.01, tiers=["baseline", "m"])
    proj = p.project_slab(data)
    c = _lane_by_id(proj, "C")

    assert c["baseline_twin"]["baseline_id"] == "B0"
    assert c["single_slice_alarm"]["dominant_slice"] == "s3"
    assert c["noise_band"]["within_noise_band"] is True
    kinds = [item["kind"] for item in c["devils_advocate"]]
    assert kinds == ["baseline_twin", "single_slice_alarm", "within_noise_band", "worst_slice"]
    assert c["devils_advocate"][-1]["detail"]["slice"] == "s1"

    # As-of entry 3 (before S2 and C): Wave 2 has only 1 lane -> no noise band yet
    past = p.project_slab(p.slab_as_of(data, 3))
    assert _lane_by_id(past, "S1")["noise_band"] is None


# --- Seam 1: HTTP API & real 351-row VMHvl fixture -------------------------


def test_http_api_surfaces_honesty_overlays_and_threshold_override(bench):
    bench.open(name="hon", epsilon=0.01, tiers=["baseline", "m"])
    bench.log("hon", id="B0", family="baseline", wave=1, score=0.40,
              slices={"s1": 0.1, "s2": 0.3, "s3": 0.6, "s4": 0.9})
    bench.log("hon", id="P", family="m", wave=1, parents=["B0"], score=0.50,
              slices={"s1": 0.4, "s2": 0.5, "s3": 0.55, "s4": 0.55})
    # Wave 2: 3 siblings so noise band = 0.05
    bench.log("hon", id="W2a", family="m", wave=2, parents=["P"], score=0.48,
              slices={"s1": 0.48, "s2": 0.48, "s3": 0.48, "s4": 0.48})
    bench.log("hon", id="W2b", family="m", wave=2, parents=["P"], score=0.58,
              slices={"s1": 0.58, "s2": 0.58, "s3": 0.58, "s4": 0.58})
    bench.log("hon", id="W2c", family="m", wave=2, parents=["P"], score=0.53,
              slices={"s1": 0.25, "s2": 0.45, "s3": 0.60, "s4": 0.82},
              claim="Novel mechanism")

    slab_view = bench.slab("hon")
    w2c = _lane_by_id(slab_view, "W2c")
    assert w2c["baseline_twin"]["baseline_id"] == "B0"
    assert w2c["baseline_twin"]["r"] >= 0.85
    assert w2c["noise_band"]["within_noise_band"] is True
    assert w2c["single_slice_alarm"]["dominant_slice"] == "s4"
    assert w2c["devils_advocate"][0]["kind"] == "baseline_twin"

    # Query-param threshold override: 0.999 excludes W2c's twin match
    strict = bench.get("/api/ui/slabs/hon?baseline_twin_threshold=0.999")
    assert strict.status == 200, strict.text
    assert _lane_by_id(strict.json(), "W2c")["baseline_twin"] is None
    assert bench.get("/api/ui/slabs/hon?baseline_twin_threshold=2.0").status == 400

    # Pair diff endpoint carries single_slice_alarm, baseline_twin, noise_band, devils_advocate
    diff_resp = bench.get("/api/ui/slabs/hon/diff?a=P&b=W2c")
    assert diff_resp.status == 200, diff_resp.text
    diff_data = diff_resp.json()
    assert diff_data["baseline_twin"]["baseline_id"] == "B0"
    assert diff_data["single_slice_alarm"]["dominant_slice"] == "s4"
    assert diff_data["noise_band"]["within_noise_band"] is True
    assert diff_data["devils_advocate"][0]["kind"] == "baseline_twin"

    # Static assets serve honesty.js and index.html wires it in
    assert bench.get("/static/honesty.js").status == 200
    assert "/static/honesty.js" in bench.get("/").text


def test_real_351_row_vmhvl_ledger_flags_f15a_time_twin_and_f39a_m37_loso_alarm(bench):
    bench.open(
        name="vmhvl-honesty",
        epsilon=0.01,
        tiers=["baseline", "Track1", "Track2"],
        guards=[{"name": "leak_gate_pass", "op": "==", "value": True}],
    )
    code, report = bench_import(bench, "vmhvl-honesty", VMHVL_351, *VMHVL_FLAGS)
    assert code == 0, report
    assert report["counts"]["lane"] == 351

    view = bench.slab("vmhvl-honesty")

    # 1. F15a "line attractor" mimics B2_time_only baseline (r ~ 0.922 >= 0.85)
    f15a_id = "F15a_ok_invariant_line_attractor_pca10"
    f15a = _lane_by_id(view, f15a_id)
    assert f15a["baseline_twin"] is not None
    assert f15a["baseline_twin"]["baseline_id"] == "B2_time_only"
    assert f15a["baseline_twin"]["r"] == pytest.approx(0.922159, abs=1e-4)
    assert f15a["baseline_twin"]["shared_slices"] == 6
    assert f15a["devils_advocate"][0]["kind"] == "baseline_twin"
    assert "B2_time_only" in f15a["devils_advocate"][0]["summary"]

    # 2. F39a vs F37a (late wave win) collapses when bio_m37 is dropped (~85.7% share, dropped Δ ~ 0.0024 < 0.01)
    f39a_id = "F39a_f31e_quad_pc6_w012_q2080_wc_pca10"
    f37a_id = "F37a_f31e_q2080_wc_logistic_bma_pca10"
    f39a = _lane_by_id(view, f39a_id)
    alarm = f39a["single_slice_alarm"]
    assert alarm is not None
    assert alarm["dominant_slice"] == "bio_m37"
    assert alarm["share"] == pytest.approx(0.857138, abs=1e-4)
    assert alarm["dropped_delta"] == pytest.approx(0.002441, abs=1e-4)
    assert alarm["kills_gain"] is True
    assert any(item["kind"] == "single_slice_alarm" for item in f39a["devils_advocate"])

    # Same alarm and noise band over HTTP pair diff endpoint
    diff_resp = bench.get(f"/api/ui/slabs/vmhvl-honesty/diff?a={quote(f37a_id)}&b={quote(f39a_id)}")
    assert diff_resp.status == 200, diff_resp.text
    pair_data = diff_resp.json()
    assert pair_data["single_slice_alarm"]["dominant_slice"] == "bio_m37"
    assert pair_data["single_slice_alarm"]["kills_gain"] is True
    assert pair_data["noise_band"] is not None
    assert pair_data["noise_band"]["n_siblings"] >= 3
    assert any(item["kind"] == "single_slice_alarm" for item in pair_data["devils_advocate"])

    # 3. Wave 25 best gain (+0.0057) sits inside its sibling noise band (iqr ~ 0.0071)
    f35g = _lane_by_id(view, "F35g_f33f_coupled_circuit_gcamp6s_hill_sat_pca10")
    assert f35g["noise_band"] is not None
    assert f35g["noise_band"]["within_noise_band"] is True
    assert f35g["noise_band"]["sub_noise_gain"] is True


def test_missing_and_nan_slices_and_sub_slice_diagnostics_never_distort_honesty():
    # Direct pure-function check with NaN and sub-slice diagnostic keys
    base = {
        "id": "B0", "family": "baseline", "seal_scope": 1, "entry_index": 1,
        "slices": {"m1": 0.1, "m2": 0.5, "m3": 0.9, "m4": float("nan"), "m1.attack": 0.99},
    }
    cand = {
        "id": "C1", "family": "Track1", "seal_scope": 1, "entry_index": 2, "parents": ["B0"],
        "slices": {"m1": 0.2, "m2": 0.6, "m3": 1.0, "m4": 0.0, "m1.attack": 0.01},
    }
    twin = honesty.baseline_twin_for(cand, [base])
    assert twin is not None
    assert twin["shared_slices"] == 3  # m4 (NaN on B0) and m1.attack (sub-slice) excluded
    assert twin["slices"] == ["m1", "m2", "m3"]
    assert twin["r"] == pytest.approx(1.0)

    # Zero-variance baseline never crashes
    flat_base = {"id": "B_flat", "family": "baseline", "seal_scope": 1, "entry_index": 1,
                 "slices": {"m1": 0.5, "m2": 0.5, "m3": 0.5}}
    assert honesty.baseline_twin_for(cand, [flat_base]) is None

