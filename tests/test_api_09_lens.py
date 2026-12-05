"""Seam 1, ticket 09: the 2D Lens route, driven over HTTP and the CLI only.

`GET /api/ui/slabs/{slug}/lens?x=&y=&xdir=&ydir=&as_of=k`
"""

from __future__ import annotations

from test_api import VMHVL_351, VMHVL_FLAGS, bench_import


def lens(bench, slug, **query):
    from urllib.parse import urlencode

    resp = bench.get(f"/api/ui/slabs/{slug}/lens" + ("?" + urlencode(query) if query else ""))
    assert resp.status == 200, resp.text
    return resp.json()


def log(bench, *args, cwd=None):
    out = bench.cli("log", "--slab", "lab", *args, cwd=cwd)
    return out


def small_slab(bench, project):
    """Four lanes with `--src` (derived complexity), a guard failure and a failed holdout."""
    assert bench.cli("open", "--name", "lab", "--guard", "partial_r>=0.15").returncode == 0
    sources = {
        "base": "def f(x):\n    return x\n",
        "grow": "def f(x):\n    y = x * 2\n    return y + 1\n",
        "big": "def f(x):\n" + "".join(f"    x = x + {i}\n" for i in range(40)) + "    return x\n",
        "leaky": "def f(x):\n    return x * 3\n",
    }
    for name, text in sources.items():
        (project / f"{name}.py").write_text(text)
    assert log(bench, "--id", "base", "--score", "0.40", "--guard", "partial_r=0.3",
               "--src", str(project / "base.py")).returncode == 0
    assert log(bench, "--id", "grow", "--score", "0.55", "--guard", "partial_r=0.3", "--parent", "base",
               "--src", str(project / "grow.py")).returncode == 0
    assert log(bench, "--id", "big", "--score", "0.70", "--guard", "partial_r=0.3", "--parent", "grow",
               "--src", str(project / "big.py")).returncode == 0
    assert log(bench, "--id", "leaky", "--score", "0.90", "--guard", "partial_r=0.01", "--parent", "base",
               "--src", str(project / "leaky.py")).returncode == 0
    # a holdout on `big` fails the guard: it leaves the frontier
    assert log(bench, "--id", "big", "--kind", "holdout", "--score", "0.6", "--guard", "partial_r=0.0").returncode == 0


def test_the_lens_defaults_to_complexity_against_score_and_excludes_failed_lanes(bench, project):
    small_slab(bench, project)

    view = lens(bench, "lab")

    assert view["x"]["key"] == "complexity" and view["x"]["direction"] == "min"
    assert view["y"]["key"] == "primary_score" and view["y"]["direction"] == "max"
    assert view["x"]["sources"] == {"logged": 0, "derived": 4}
    assert {q["id"] for q in view["points"]} == {"base", "grow", "big", "leaky"}
    assert view["not_shown"]["count"] == 0
    front = view["pareto"]["lane_ids"]
    assert "leaky" not in front and "big" not in front  # guard failure, failed holdout
    assert front[0] == "base"
    assert view["pareto"]["excluded"] == {"guard_fail": 1, "holdout_failed": 1}
    keys = [f["key"] for f in view["fields"]]
    assert keys[:4] == ["primary_score", "complexity", "zlib_bytes", "diff_lines"]
    assert "guard:partial_r" in keys
    by = {q["id"]: q for q in view["points"]}
    assert by["leaky"]["violation"] and by["big"]["holdout_failed"]


def test_axes_and_directions_come_from_the_query_and_bad_ones_are_refused(bench, project):
    small_slab(bench, project)

    view = lens(bench, "lab", x="diff_lines", y="guard:partial_r", ydir="min")

    assert view["x"]["key"] == "diff_lines" and view["y"]["direction"] == "min"
    assert view["y"]["default_direction"] == "max"  # from the `>=` threshold
    # base has no parent snapshot to diff against: not plotted, and counted
    assert "base" not in {q["id"] for q in view["points"]}
    assert view["not_shown"]["missing_x"] == 1
    assert bench.get("/api/ui/slabs/lab/lens?x=nonsense").status == 400
    assert bench.get("/api/ui/slabs/lab/lens?xdir=up").status == 400
    assert bench.get("/api/ui/slabs/lab/lens?as_of=-1").status == 400
    assert bench.get("/api/ui/slabs/nope/lens").status == 404


def test_as_of_takes_standing_from_the_past_and_moves_no_point(bench, project):
    small_slab(bench, project)

    now = lens(bench, "lab")
    then = lens(bench, "lab", as_of=2)

    assert then["as_of"] == 2
    assert [(q["id"], q["x"], q["y"]) for q in then["points"]] == [(q["id"], q["x"], q["y"]) for q in now["points"]]
    assert {q["id"] for q in then["points"] if q["after"]} == {"big", "leaky"}
    assert set(then["pareto"]["lane_ids"]) <= {"base", "grow"}
    assert then["x"]["domain"] == now["x"]["domain"]


def test_a_live_log_inside_the_range_moves_no_existing_point(bench, project):
    small_slab(bench, project)
    before = lens(bench, "lab", x="guard:partial_r")

    assert log(bench, "--id", "mid", "--score", "0.5", "--guard", "partial_r=0.2", "--parent", "base").returncode == 0
    after = lens(bench, "lab", x="guard:partial_r")

    assert after["x"]["domain"] == before["x"]["domain"] and after["y"]["domain"] == before["y"]["domain"]
    old = {q["id"]: (q["x"], q["y"]) for q in before["points"]}
    assert {q["id"]: (q["x"], q["y"]) for q in after["points"] if q["id"] in old} == old
    assert "mid" in {q["id"] for q in after["points"]}


def test_the_imported_351_row_ledger_falls_back_to_its_numeric_guard(bench):
    bench.open(name="max", tiers=["baseline", "Track1", "Track2"],
               guards=[{"name": "leak_gate_pass", "op": "==", "value": True}])
    code, _ = bench_import(bench, "max", VMHVL_351, *VMHVL_FLAGS)
    assert code == 0

    view = lens(bench, "max")

    assert view["x"]["key"] == "guard:partial_r_bio_6" and view["y"]["key"] == "primary_score"
    assert "guard:leak_gate_pass" not in {f["key"] for f in view["fields"]}
    assert {"slice:bio_m30", "min_slice"} <= {f["key"] for f in view["fields"]}
    assert len(view["points"]) + view["not_shown"]["count"] == 351
    assert view["not_shown"]["count"] >= 4  # the unscored baselines are not drawn at zero
    leaked = {"F21h_siglip_raw_plus_xclip_raw_ok", "F21l_cross_encoder_geodesic_consensus"}
    assert not leaked & set(view["pareto"]["lane_ids"])
    assert view["pareto"]["lane_ids"]
