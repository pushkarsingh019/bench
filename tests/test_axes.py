"""Ticket 14 tests: Structured design axes, literal `--src` anchor verification,
Morphological Axis Sheet, Strip Names labels, and Confounded-Pair Guard.

Covers both seams:
1. Pure projection & analytics (`bench.axes`, `bench.projection`, `bench.pairs`).
2. HTTP API + CLI end-to-end (`BenchServer`, `GET /api/ui/slabs/{slug}`,
   `GET /api/ui/slabs/{slug}/diff?a=&b=`, and static assets).
"""

from __future__ import annotations

import copy
from urllib.parse import quote

import pytest

from bench import axes, pairs
from bench import projection as p
from test_api import put
from test_projection import contract, lane_rec, obs_rec, seal


def _obs(lane_id, obs_index, *, meta=None, **kw):
    rec = obs_rec(lane_id, obs_index, **kw)
    if meta is not None:
        rec["meta"] = dict(meta)
    return rec


def _cli_log(bench, project, slug, *args):
    out = bench.cli("log", "--slab", slug, *args, cwd=project)
    assert out.returncode == 0, out.stderr
    return out


def _assessed(data, src_texts=None):
    lanes = p.fold_lanes(data["lane_records"])
    assessed = p.assess_lanes(lanes, data["seals"], data["meta"]["guards"])
    for lane in assessed:
        lane["tier"] = p.tier_of(lane, data["tiers"])
    if src_texts is not None:
        assessed = axes.annotate_lanes(assessed, src_texts)
    return assessed


def _wave28_records():
    """Wave-28-style F39 family:
      - F39a vs F39f differs on 4 axes (w, nonlin, pool, norm) while sharing backbone=resnet
      - F39b differs from F39f ONLY on w (16 -> 32)
      - F39c differs from F39f ONLY on w (8 -> 32) -> forms w bracket [F39c, F39b, F39f]
      - F39d differs from F39f ONLY on nonlin (relu -> gelu)
    """
    return [
        lane_rec("F39a", 1, family="F39", claim="baseline relu mean l2"),
        _obs("F39a", 1, score=0.40, slices={"m30": 0.40, "m36": 0.40}, meta={
            "axis.backbone": "resnet",
            "axis.w": 16,
            "axis.nonlin": "relu@fixed",
            "axis.pool": "mean@eligible",
            "axis.norm": "l2@fixed",
        }),
        lane_rec("F39b", 2, parents=["F39a"], family="F39", claim="gelu max rms at w=16"),
        _obs("F39b", 1, score=0.58, slices={"m30": 0.60, "m36": 0.56}, meta={
            "axis.backbone": "resnet",
            "axis.w": "16@selected",
            "axis.nonlin": "gelu@selected",
            "axis.pool": "max@selected",
            "axis.norm": "rms@selected",
        }),
        lane_rec("F39c", 3, parents=["F39b"], family="F39", claim="narrow w=8"),
        _obs("F39c", 1, score=0.50, slices={"m30": 0.52, "m36": 0.48}, meta={
            "axis.backbone": "resnet",
            "axis.w": "8@selected",
            "axis.nonlin": "gelu@fixed",
            "axis.pool": "max@fixed",
            "axis.norm": "rms@fixed",
        }),
        lane_rec("F39d", 4, parents=["F39b"], family="F39", claim="relu at w=32"),
        _obs("F39d", 1, score=0.55, slices={"m30": 0.54, "m36": 0.56}, meta={
            "axis.backbone": "resnet",
            "axis.w": "32@selected",
            "axis.nonlin": "relu@selected",
            "axis.pool": "max@fixed",
            "axis.norm": "rms@fixed",
        }),
        lane_rec("F39f", 5, parents=["F39b"], family="F39", claim="wide w=32 gelu max rms"),
        _obs("F39f", 1, score=0.68, slices={"m30": 0.70, "m36": 0.66}, meta={
            "axis.backbone": "resnet",
            "axis.w": "32@selected",
            "axis.nonlin": "gelu@selected",
            "axis.pool": "max@selected",
            "axis.norm": "rms@selected",
        }),
    ]


# ============================================================================
# Seam 2: Pure projection & analytics tests
# ============================================================================


def test_parse_axis_value_handles_statuses_scalars_and_unknowns():
    assert axes.parse_axis_value("relu") == ("relu", "fixed")
    assert axes.parse_axis_value("relu@fixed") == ("relu", "fixed")
    assert axes.parse_axis_value("16@eligible") == ("16", "eligible")
    assert axes.parse_axis_value("32@selected") == ("32", "selected")
    assert axes.parse_axis_value("gelu@unknown") == ("gelu", "unknown")
    assert axes.parse_axis_value("@unknown") == (None, "unknown")
    assert axes.parse_axis_value("unknown") == (None, "unknown")
    assert axes.parse_axis_value("—") == (None, "unknown")
    assert axes.parse_axis_value("") == (None, "unknown")
    assert axes.parse_axis_value(None) == (None, "unknown")
    # Scalars from CLI parse_scalar converge with string forms:
    assert axes.parse_axis_value(16) == ("16", "fixed")
    assert axes.parse_axis_value(0.25) == ("0.25", "fixed")
    assert axes.parse_axis_value(True) == ("true", "fixed")
    assert axes.parse_axis_value(False) == ("false", "fixed")
    # Literal "none" is a real scientific design choice (e.g. no normalization):
    assert axes.parse_axis_value("none") == ("none", "fixed")
    # Non-status `@` inside a value is preserved:
    assert axes.parse_axis_value("attn@layer2") == ("attn@layer2", "fixed")


def test_source_anchor_verification_solid_hollow_no_src_and_override():
    lane = {
        "id": "cand1",
        "entry_index": 1,
        "observations": [
            {
                "obs_index": 1,
                "meta": {
                    "axis.nonlin": "relu@fixed",
                    "axis.pool": "max@eligible",
                    "axis.norm": "rms@selected",
                    "axis_anchor.norm": "RMSNorm",
                    "axis.extra": "unknown",
                },
            }
        ],
    }

    # No --src snapshot -> anchored is None for all axes.
    no_src = axes.extract_lane_axes(lane, src_texts=None)
    assert no_src["nonlin"] == {"value": "relu", "status": "fixed", "anchored": None, "anchor": "relu"}
    assert no_src["norm"] == {"value": "rms", "status": "selected", "anchored": None, "anchor": "RMSNorm"}
    assert no_src["extra"] == {"value": None, "status": "unknown", "anchored": None, "anchor": None}

    # With --src: "relu" and "RMSNorm" exist, "max" is absent -> hollow!
    src_texts = {
        "cand1": {
            "model.py": "class Net:\n    def f(self, x):\n        x = RMSNorm(x)\n        return F.relu(x)\n"
        }
    }
    verified = axes.extract_lane_axes(lane, src_texts=src_texts)
    assert verified["nonlin"]["anchored"] is True
    assert verified["pool"]["anchored"] is False      # hollow ◯
    assert verified["norm"]["anchored"] is True       # verified via axis_anchor.norm=RMSNorm
    assert verified["extra"]["anchored"] is None      # unknown stays None

    # Override token absent -> hollow even if raw value would match:
    lane_bad_override = {
        "id": "cand2",
        "entry_index": 2,
        "meta": {"axis.norm": "rms", "axis_anchor.norm": "LayerNorm"},
    }
    bad = axes.extract_lane_axes(lane_bad_override, src_texts={"cand2": {"m.py": "def rms(x): return x"}})
    assert bad["norm"]["anchored"] is False

    # Binary-only --src snapshot -> treated as no text -> anchored is None:
    bin_only = axes.extract_lane_axes(lane, src_texts={"cand1": {"weights.bin": b"\x00\x01\x02"}})
    assert bin_only["nonlin"]["anchored"] is None


def test_axis_sheet_filters_constants_keeps_missing_unknown_and_caps_at_six():
    # Create a family with 8 varying axes + 2 constant axes + 1 lane missing an axis.
    records = [
        lane_rec("L1", 1, family="F1"),
        _obs("L1", 1, score=0.5, slices={"s1": 0.4, "s2": 0.6}, meta={
            "axis.const_a": "same", "axis.const_b": 42,
            "axis.v1": "a", "axis.v2": "a", "axis.v3": "a", "axis.v4": "a",
            "axis.v5": "a", "axis.v6": "a", "axis.v7": "a", "axis.v8": "a",
        }),
        lane_rec("L2", 2, family="F1"),
        _obs("L2", 1, score=0.7, slices={"s1": 0.8, "s2": 0.6}, meta={
            "axis.const_a": "same", "axis.const_b": 42,
            "axis.v1": "b", "axis.v2": "b", "axis.v3": "b", "axis.v4": "b",
            "axis.v5": "b", "axis.v6": "b", "axis.v7": "b",
            # v8 omitted on L2 -> stays visibly unknown (`None`)!
        }),
        lane_rec("L3", 3, family="F1"),
        _obs("L3", 1, score=0.8, slices={"s1": 0.9, "s2": 0.7}, meta={
            "axis.const_a": "same", "axis.const_b": 42,
            "axis.v1": "c", "axis.v2": "c", "axis.v3": "b", "axis.v4": "a",
            "axis.v5": "b", "axis.v6": "a", "axis.v7": "b", "axis.v8": "c",
        }),
        lane_rec("L4_no_axes", 4, family="F2"),
        _obs("L4_no_axes", 1, score=0.3),
    ]
    slab = contract(records)
    view = p.project_slab(slab)

    sheet = view["axis_sheet"]
    f1 = sheet["by_family"]["F1"]
    assert f1["constant_axes"] == {"const_a": "same", "const_b": "42"}
    assert "const_a" not in f1["varying_axes"]
    assert "const_b" not in f1["varying_axes"]
    assert len(f1["varying_axes"]) == 8
    assert len(f1["columns"]) == 6
    assert f1["has_more_axes"] is True
    assert len(f1["hidden_varying_axes"]) == 2
    # v1 and v2 have coverage=3, cardinality=3 so they rank first; v8 has coverage=2 so it ranks last.
    assert f1["columns"][:2] == ["v1", "v2"]
    assert f1["varying_axes"][-1] == "v8"
    # L2 is missing v8 -> explicitly present with value=None, status="unknown":
    row_l2 = next(r for r in f1["rows"] if r["id"] == "L2")
    assert row_l2["cells"]["v8"] == {"value": None, "status": "unknown", "anchored": None, "anchor": None}
    assert row_l2["score"] == 0.7
    assert row_l2["slices"]["s1"] == 0.8

    # Strip Names payload readiness:
    l1 = next(l for l in view["lanes"] if l["id"] == "L1")
    l4 = next(l for l in view["lanes"] if l["id"] == "L4_no_axes")
    assert "v1=a" in l1["stripped_label"]
    assert l4["stripped_label"] == "#4"


def test_wave28_confounded_pair_redirects_to_isolating_pairs_and_w_bracket():
    slab = contract(_wave28_records())
    lanes = _assessed(slab)
    by_id = {l["id"]: l for l in lanes}
    before = copy.deepcopy(by_id)

    # F39f vs F39a: 4 axes differ (nonlin, norm, pool, w); backbone=resnet is shared.
    cmp = pairs.compare_lanes(by_id["F39a"], by_id["F39f"], "max", 0.0, by_id)
    ad = cmp["axis_diff"]
    assert ad["status"] == "ok"
    assert ad["n_diff"] == 4
    assert ad["confounded"] is True
    assert [d["axis"] for d in ad["differing"]] == ["nonlin", "norm", "pool", "w"]
    assert [s["axis"] for s in ad["shared_fixed"]] == ["backbone"]

    # Isolating pairs:
    # - w: F39b (w=16) -> F39f (w=32) matches exact endpoints (16 vs 32), beating F39c (w=8)!
    # - nonlin: F39d (relu) -> F39f (gelu) matches exact endpoints!
    iso_by_axis = {ip["axis"]: ip for ip in ad["isolating_pairs"]}
    assert set(iso_by_axis) == {"w", "nonlin"}
    assert (iso_by_axis["w"]["a"], iso_by_axis["w"]["b"]) == ("F39b", "F39f")
    assert iso_by_axis["w"]["matches_endpoints"] is True
    assert (iso_by_axis["nonlin"]["a"], iso_by_axis["nonlin"]["b"]) == ("F39d", "F39f")

    # Sibling brackets: w sweep [F39c (8), F39b (16), F39f (32)] sorted numerically!
    w_bracket = next(br for br in ad["sibling_brackets"] if br["axis"] == "w")
    assert [l["id"] for l in w_bracket["lanes"]] == ["F39c", "F39b", "F39f"]
    assert [l["value"] for l in w_bracket["lanes"]] == ["8", "16", "32"]
    assert w_bracket["held_fixed"] == {"backbone": "resnet", "nonlin": "gelu", "norm": "rms", "pool": "max"}

    # Clean 1-axis pair (F39b vs F39f) is NOT confounded:
    clean = pairs.compare_lanes(by_id["F39b"], by_id["F39f"], "max", 0.0, by_id)
    assert clean["axis_diff"]["n_diff"] == 1
    assert clean["axis_diff"]["confounded"] is False
    assert clean["axis_diff"]["isolating_pairs"] == []
    assert clean["axis_diff"]["sibling_brackets"] == []

    # Pure: input untouched and deterministic.
    assert by_id == before
    assert pairs.compare_lanes(by_id["F39a"], by_id["F39f"], "max", 0.0, by_id) == cmp


def test_isolating_search_never_crosses_a_seal_seam():
    records = [
        # Seal 1 has a 1-axis match for B (w=16, nonlin=gelu), which must NOT leak into Seal 2!
        lane_rec("S1_match", 1, family="F", seal=1),
        _obs("S1_match", 1, score=0.6, meta={"axis.w": 16, "axis.nonlin": "gelu"}),
        # Seal 2 has confounded pair A2 vs B2 (both w and nonlin differ).
        lane_rec("A2", 2, family="F", seal=2),
        _obs("A2", 1, score=0.4, meta={"axis.w": 16, "axis.nonlin": "relu"}),
        lane_rec("B2", 3, parents=["A2"], family="F", seal=2),
        _obs("B2", 1, score=0.7, meta={"axis.w": 32, "axis.nonlin": "gelu"}),
    ]
    slab = contract(records, seals=(seal(1, 1), seal(2, 2)))
    by_id = {l["id"]: l for l in _assessed(slab)}

    cmp = pairs.compare_lanes(by_id["A2"], by_id["B2"], "max", 0.0, by_id)
    assert cmp["axis_diff"]["confounded"] is True
    assert cmp["axis_diff"]["isolating_pairs"] == []
    assert cmp["axis_diff"]["sibling_brackets"] == []


def test_missing_axis_on_one_side_counts_as_differing_never_assumed_equal():
    records = [
        lane_rec("A", 1, family="F"),
        _obs("A", 1, score=0.5, meta={"axis.w": 16, "axis.norm": "l2"}),
        lane_rec("B", 2, parents=["A"], family="F"),
        _obs("B", 1, score=0.6, meta={"axis.w": 32}),  # norm missing -> unknown!
    ]
    slab = contract(records)
    by_id = {l["id"]: l for l in _assessed(slab)}

    cmp = pairs.compare_lanes(by_id["A"], by_id["B"], "max", 0.0, by_id)
    assert cmp["axis_diff"]["n_diff"] == 2
    assert cmp["axis_diff"]["confounded"] is True
    norm_diff = next(d for d in cmp["axis_diff"]["differing"] if d["axis"] == "norm")
    assert norm_diff["a"]["value"] == "l2"
    assert norm_diff["b"]["value"] is None and norm_diff["b"]["status"] == "unknown"


# ============================================================================
# Seam 1: HTTP API & CLI end-to-end tests
# ============================================================================


def _diff_http(bench, slug, b, a=None):
    query = f"b={quote(b, safe='')}" + (f"&a={quote(a, safe='')}" if a is not None else "")
    resp = bench.get(f"/api/ui/slabs/{slug}/diff?{query}")
    assert resp.status == 200, resp.text
    return resp.json()


def test_http_end_to_end_axis_sheet_source_anchors_and_wave28_confound(bench, project):
    assert bench.cli("open", "--name", "w28", "--tiers", "F39", cwd=project).returncode == 0

    # F39a: --src has relu, mean, l2, W=16; anchor override axis_anchor.w=W=16 -> all solid!
    put(project, "m.py", "BACKBONE = 'resnet'\nW = 16\nact = relu\npool = mean\nnorm = l2\n")
    _cli_log(
        bench, project, "w28",
        "--id", "F39a", "--family", "F39", "--score", "0.40",
        "--slice", "m30=0.40", "--slice", "m36=0.40",
        "--claim", "baseline relu mean l2",
        "--meta", "axis.backbone=resnet",
        "--meta", "axis.w=16@fixed", "--meta", "axis_anchor.w=W = 16",
        "--meta", "axis.nonlin=relu@fixed",
        "--meta", "axis.pool=mean@eligible",
        "--meta", "axis.norm=l2@fixed",
        "--src", "m.py",
    )

    # F39b: --src has gelu, max, rms, W = 16 (all anchored).
    put(project, "m.py", "BACKBONE = 'resnet'\nW = 16\nact = gelu\npool = max\nnorm = rms\n")
    _cli_log(
        bench, project, "w28",
        "--id", "F39b", "--parent", "F39a", "--family", "F39", "--score", "0.58",
        "--slice", "m30=0.60", "--slice", "m36=0.56",
        "--claim", "gelu max rms at w=16",
        "--meta", "axis.backbone=resnet",
        "--meta", "axis.w=16@selected", "--meta", "axis_anchor.w=W = 16",
        "--meta", "axis.nonlin=gelu@selected",
        "--meta", "axis.pool=max@selected",
        "--meta", "axis.norm=rms@selected",
        "--src", "m.py",
    )

    # F39c: w=8 without --src -> anchored must be None.
    _cli_log(
        bench, project, "w28",
        "--id", "F39c", "--parent", "F39b", "--family", "F39", "--score", "0.50",
        "--slice", "m30=0.52", "--slice", "m36=0.48",
        "--meta", "axis.backbone=resnet",
        "--meta", "axis.w=8@selected",
        "--meta", "axis.nonlin=gelu@fixed",
        "--meta", "axis.pool=max@fixed",
        "--meta", "axis.norm=rms@fixed",
    )

    # F39f: --src has gelu, max, W = 32, but says "layernorm" instead of "rms" -> norm is HOLLOW!
    put(project, "m.py", "BACKBONE = 'resnet'\nW = 32\nact = gelu\npool = max\nnorm = layernorm\n")
    _cli_log(
        bench, project, "w28",
        "--id", "F39f", "--parent", "F39b", "--family", "F39", "--score", "0.68",
        "--slice", "m30=0.70", "--slice", "m36=0.66",
        "--claim", "wide width 32 explains the jump",
        "--meta", "axis.backbone=resnet",
        "--meta", "axis.w=32@selected", "--meta", "axis_anchor.w=W = 32",
        "--meta", "axis.nonlin=gelu@selected",
        "--meta", "axis.pool=max@selected",
        "--meta", "axis.norm=rms@selected",
        "--src", "m.py",
    )

    # 1. Verify GET /api/ui/slabs/w28 projection has axis_sheet + verified anchors + stripped_label.
    slab = bench.slab("w28")
    sheet = slab["axis_sheet"]
    f39 = sheet["by_tier"]["F39"]
    assert f39["constant_axes"] == {"backbone": "resnet"}
    assert set(f39["columns"]) == {"w", "nonlin", "pool", "norm"}
    assert "backbone" not in f39["columns"]

    rows = {r["id"]: r for r in f39["rows"]}
    assert rows["F39a"]["cells"]["w"]["anchored"] is True
    assert rows["F39c"]["cells"]["w"]["anchored"] is None       # no --src
    assert rows["F39f"]["cells"]["w"]["anchored"] is True       # verified via axis_anchor.w="W = 32"
    assert rows["F39f"]["cells"]["norm"]["anchored"] is False   # "rms" absent in m.py -> hollow ◯!
    assert "w=32" in rows["F39f"]["stripped_label"]

    # As-of entry 2 still projects axis_sheet cleanly with only F39a and F39b.
    as_of_2 = bench.get("/api/ui/slabs/w28?as_of=2").json()
    as_of_f39 = as_of_2["axis_sheet"]["by_tier"]["F39"]
    assert [r["id"] for r in as_of_f39["rows"]] == ["F39a", "F39b"]
    # Between F39a and F39b, w is constant (both 16), only nonlin/pool/norm vary!
    assert as_of_f39["constant_axes"]["w"] == "16"
    assert set(as_of_f39["columns"]) == {"nonlin", "pool", "norm"}

    # 2. Verify GET /api/ui/slabs/w28/diff?a=F39a&b=F39f detects 4-axis confound & redirects.
    conf = _diff_http(bench, "w28", "F39f", a="F39a")
    ad = conf["axis_diff"]
    assert ad["confounded"] is True
    assert ad["n_diff"] == 4
    assert [ip["axis"] for ip in ad["isolating_pairs"]] == ["w"]
    assert (ad["isolating_pairs"][0]["a"], ad["isolating_pairs"][0]["b"]) == ("F39b", "F39f")
    assert len(ad["sibling_brackets"]) == 1
    assert ad["sibling_brackets"][0]["axis"] == "w"
    assert [l["id"] for l in ad["sibling_brackets"][0]["lanes"]] == ["F39c", "F39b", "F39f"]
    # Anchor check also flows into diff response:
    norm_diff = next(d for d in ad["differing"] if d["axis"] == "norm")
    assert norm_diff["a"]["anchored"] is True
    assert norm_diff["b"]["anchored"] is False

    # 3. Verify clicking the isolating pair F39b -> F39f gives a clean 1-axis comparison.
    iso = _diff_http(bench, "w28", "F39f", a="F39b")
    assert iso["axis_diff"]["confounded"] is False
    assert iso["axis_diff"]["n_diff"] == 1
    assert iso["axis_diff"]["differing"][0]["axis"] == "w"

    # 4. Static assets served cleanly.
    assert bench.get("/").status == 200
    js = bench.get("/static/axis_sheet.js")
    assert js.status == 200 and "axis-sheet" in js.text


def test_multi_obs_meta_merging_and_multi_file_src_anchoring():
    records = [
        lane_rec("L1", 1, family="F1"),
        _obs("L1", 1, score=0.4, meta={"axis.nonlin": "gelu@eligible", "axis.w": 16}),
        _obs("L1", 2, kind="recheck", score=0.45, meta={"seed": 7}),
        _obs("L1", 3, kind="eval", score=0.46, meta={"axis.pool": "max@selected"}),
    ]
    slab = contract(records)
    slab["src_texts"] = {
        "L1": {
            "a.py": "W = 16\n",
            "b.py": "def f(x): return gelu(x)\n",
        }
    }
    view = p.project_slab(slab)
    l1 = view["lanes"][0]
    assert l1["axes"]["nonlin"]["value"] == "gelu" and l1["axes"]["nonlin"]["anchored"] is True
    assert l1["axes"]["w"]["value"] == "16" and l1["axes"]["w"]["anchored"] is True
    assert l1["axes"]["pool"]["value"] == "max" and l1["axes"]["pool"]["anchored"] is False
    assert l1["axes"]["pool"]["status"] == "selected"


def test_unsorted_inbox_splits_axis_sheet_groups_by_logged_family():
    records = [
        lane_rec("A1", 1, family="FamA"),
        _obs("A1", 1, score=0.4, meta={"axis.lr": "1e-3", "axis.shared": "x"}),
        lane_rec("A2", 2, family="FamA"),
        _obs("A2", 1, score=0.5, meta={"axis.lr": "3e-4", "axis.shared": "x"}),
        lane_rec("B1", 3, family="FamB"),
        _obs("B1", 1, score=0.6, meta={"axis.depth": 4}),
        lane_rec("B2", 4, family="FamB"),
        _obs("B2", 1, score=0.7, meta={"axis.depth": 8}),
    ]
    slab = contract(records)  # no pre-declared tiers -> all in unsorted inbox
    view = p.project_slab(slab)
    groups = {g["label"]: g for g in view["axis_sheet"]["groups"]}
    assert set(groups) == {"FamA", "FamB"}
    assert groups["FamA"]["columns"] == ["lr"]
    assert groups["FamA"]["constant_axes"] == {"shared": "x"}
    assert groups["FamB"]["columns"] == ["depth"]


def test_axis_diff_edge_cases_root_self_no_axes_and_cross_seal():
    records = [
        lane_rec("R", 1, family="F", seal=1),
        _obs("R", 1, score=0.5, meta={"axis.w": 8, "axis.nonlin": "relu"}),
        lane_rec("C", 2, parents=["R"], family="F", seal=2),
        _obs("C", 1, score=0.6, meta={"axis.w": 16, "axis.nonlin": "gelu"}),
        lane_rec("N1", 3, family="Plain", seal=2),
        _obs("N1", 1, score=0.4),
        lane_rec("N2", 4, parents=["N1"], family="Plain", seal=2),
        _obs("N2", 1, score=0.5),
    ]
    slab = contract(records, seals=(seal(1, 1), seal(2, 2)))
    by_id = {l["id"]: l for l in _assessed(slab)}

    root = pairs.compare_lanes(None, by_id["R"], "max", 0.0, by_id)
    assert root["axis_diff"]["status"] == "missing_lane" and root["axis_diff"]["confounded"] is False

    same = pairs.compare_lanes(by_id["R"], by_id["R"], "max", 0.0, by_id)
    assert same["axis_diff"]["status"] == "same_lane" and same["axis_diff"]["confounded"] is False

    no_ax = pairs.compare_lanes(by_id["N1"], by_id["N2"], "max", 0.0, by_id)
    assert no_ax["axis_diff"]["status"] == "no_axes" and no_ax["axis_diff"]["confounded"] is False

    cross = pairs.compare_lanes(by_id["R"], by_id["C"], "max", 0.0, by_id)
    assert cross["axis_diff"]["status"] == "cross_seal"
    assert cross["axis_diff"]["n_diff"] == 2
    assert cross["axis_diff"]["isolating_pairs"] == []
    assert cross["axis_diff"]["sibling_brackets"] == []

