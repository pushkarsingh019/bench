"""Seam 1, ticket 08: `GET /api/ui/slabs/{slug}/diff?a=&b=` as the pair
comparison ("What did this branch buy?"), driven over HTTP and the CLI only."""

from __future__ import annotations

import csv
import math
from urllib.parse import quote

from test_api import VMHVL_351, VMHVL_FLAGS, bench_import, logcli, put


def diff(bench, slug, b, a=None):
    query = f"b={quote(b, safe='')}" + (f"&a={quote(a, safe='')}" if a is not None else "")
    resp = bench.get(f"/api/ui/slabs/{slug}/diff?{query}")
    assert resp.status == 200, resp.text
    return resp.json()


def log_ok(bench, slug, **body):
    resp = bench.log(slug, **body)
    assert resp.status == 200, resp.text
    return resp.json()


# --- the real N=6 ledger ---------------------------------------------------

EPS_351 = 0.01
SLICES_351 = ["bio_m30", "bio_m36", "bio_m37", "bio_m38", "bio_m835", "bio_m836"]


def csv_rows():
    with open(VMHVL_351, newline="") as f:
        return {row["candidate"]: row for row in csv.DictReader(f)}


def expected_from_csv(row_a, row_b, eps):
    """Win/tie/loss and leave-one-out stability straight from the ledger's cells."""
    def judge(gain):
        return "win" if gain > 0 and gain + 1e-12 >= eps else "loss" if gain < 0 and -gain + 1e-12 >= eps else "tie"

    a = {s: float(row_a[s]) for s in SLICES_351 if row_a[s] != ""}
    b = {s: float(row_b[s]) for s in SLICES_351 if row_b[s] != ""}
    shared = sorted(set(a) & set(b))
    outcomes = [judge(b[s] - a[s]) for s in shared]
    mean = lambda xs: math.fsum(xs) / len(xs)  # noqa: E731
    overall = judge(mean([b[s] for s in shared]) - mean([a[s] for s in shared]))
    held = [s for s in shared
            if judge(mean([b[t] for t in shared if t != s]) - mean([a[t] for t in shared if t != s])) == "win"]
    score = judge(float(row_b["bio_signed_r_6"]) - float(row_a["bio_signed_r_6"]))
    return {"wtl": (outcomes.count("win"), outcomes.count("tie"), outcomes.count("loss")),
            "overall": overall, "held": held, "m": len(shared), "score": score}


def test_the_real_351_row_ledger_attributes_the_leader_against_its_parent_and_a_stepping_stone(bench):
    bench.open(name="max", epsilon=EPS_351, guards=[{"name": "leak_gate_pass", "op": "==", "value": True}])
    code, _ = bench_import(bench, "max", VMHVL_351, *VMHVL_FLAGS)
    assert code == 0
    rows = csv_rows()
    leader = bench.slab("max")["frontier"]["leader"]
    parent = rows[leader]["parent"]
    spine = bench.slab("max")["spine"]["lane_ids"]

    for a, b, kind in ((parent, leader, "primary_parent"), (spine[0], leader, "ancestor")):
        out = diff(bench, "max", b, a=a if kind == "ancestor" else None)
        want = expected_from_csv(rows[a], rows[b], EPS_351)

        assert (out["a"], out["b"], out["status"]) == (a, b, "ok")
        assert out["relation"]["kind"] == kind
        assert out["slices"]["shared"] == sorted(SLICES_351) and out["slices"]["only_a"] == []
        paired = out["paired"]
        assert paired["m"] == want["m"] == 6
        assert (paired["wins"], paired["ties"], paired["losses"]) == want["wtl"], (a, b)
        assert paired["aggregate"]["outcome"] == want["overall"]
        if want["overall"] == "win":
            assert paired["stability"]["k"] == len(want["held"]) and paired["stability"]["held"] == want["held"]
        else:
            assert paired["stability"]["k"] is None
        assert out["score"]["outcome"] == want["score"]
        assert out["score"]["delta"] == float(rows[b]["bio_signed_r_6"]) - float(rows[a]["bio_signed_r_6"])
        assert out["agrees"] == (want["score"] == want["overall"])
        assert [g["name"] for g in out["guards"]] == ["leak_gate_pass"]
        assert out["src_diff"]["status"] in ("parent_has_no_src", "old_has_no_src")  # an import ships no --src


def test_the_real_ledger_shows_a_leak_guard_breaking_across_an_arbitrary_pair(bench):
    bench.open(name="max", epsilon=EPS_351, guards=[{"name": "leak_gate_pass", "op": "==", "value": True}])
    bench_import(bench, "max", VMHVL_351, *VMHVL_FLAGS)
    leaked = "F21h_siglip_raw_plus_xclip_raw_ok"

    out = diff(bench, "max", leaked, a="B0_direct_pca10_ols")

    leak = out["guards"][0]
    assert (leak["a"]["status"], leak["b"]["status"], leak["change"]) == ("pass", "fail", "broke")
    assert out["relation"]["kind"] in ("ancestor", "unrelated")


# --- small slabs logged by CLI ---------------------------------------------


def test_a_recombination_can_be_compared_with_either_parent_and_keeps_the_src_diff(bench, project):
    assert bench.cli("open", "--name", "art", "--epsilon", "0.05", "--guard", "leak==false", cwd=project).returncode == 0
    put(project, "m.py", "a\nb\n")
    logcli(bench, project, "--id", "p1", "--score", "0.5", "--slice", "x=0.5", "--slice", "y=0.5",
           "--slice", "z=0.5", "--guard", "leak=false", "--src", "m.py")
    put(project, "m.py", "a\nc\n")
    logcli(bench, project, "--id", "p2", "--score", "0.6", "--slice", "x=0.7", "--slice", "y=0.5",
           "--guard", "leak=true", "--src", "m.py")
    put(project, "m.py", "a\nb\nc\n")
    logcli(bench, project, "--id", "mix", "--parent", "p1", "--parent", "p2", "--score", "0.7",
           "--slice", "x=0.8", "--slice", "y=0.52", "--slice", "w=0.1", "--guard", "leak=false", "--src", "m.py")

    first = diff(bench, "art", "mix")
    second = diff(bench, "art", "mix", a="p2")

    assert first["a"] == "p1" and first["basis"] == {"parent": "p1", "status": "ok"}
    assert first["relation"] == {"kind": "primary_parent", "generations": 1}
    assert first["src_diff"]["status"] == "ok" and first["src_diff"]["added"] == 1
    assert first["slices"] == {"shared": ["x", "y"], "only_a": ["z"], "only_b": ["w"], "n_shared": 2,
                               "rows": first["slices"]["rows"]}
    assert (first["paired"]["wins"], first["paired"]["ties"], first["paired"]["losses"]) == (1, 1, 0)
    assert first["paired"]["stability"]["status"] == "ok"
    assert first["guards"][0]["change"] == "same"
    assert second["a"] == "p2" and second["basis"] is None
    assert second["relation"] == {"kind": "parent", "generations": 1}
    assert (second["paired"]["wins"], second["paired"]["ties"], second["paired"]["losses"]) == (1, 1, 0)
    assert second["slices"]["only_a"] == [] and second["slices"]["only_b"] == ["w"]
    assert second["guards"][0]["change"] == "fixed"  # p2 leaked, mix does not
    assert second["src_diff"]["status"] == "ok"
    # Missing stays missing: z (only on p1) and w (only on mix) never enter a row as zero.
    assert {r["name"] for r in first["slices"]["rows"]} == {"x", "y"}


def test_the_diff_route_handles_roots_self_pairs_unlogged_parents_and_unknown_ids(bench, project):
    bench.open(name="art")
    log_ok(bench, "art", id="root", score=1.0, slices={"x": 1.0, "y": 2.0})
    log_ok(bench, "art", id="orphan", score=1.0, parents=["later"])

    root = diff(bench, "art", "root")
    same = diff(bench, "art", "root", a="root")
    orphan = diff(bench, "art", "orphan")

    assert root["a"] is None and root["status"] == "no_parent" and root["paired"]["status"] == "no_parent"
    assert root["lanes"]["a"] is None and root["lanes"]["b"]["id"] == "root"
    assert root["score"] == {"a": None, "b": 1.0, "delta": None, "gain": None, "outcome": None, "status": "no_parent"}
    assert same["status"] == "same_lane" and same["paired"]["wins"] is None
    assert orphan["a"] == "later" and orphan["status"] == "parent_not_logged"
    assert orphan["src_diff"]["status"] == "parent_not_logged"
    assert bench.get("/api/ui/slabs/art/diff?a=ghost&b=root").status == 404
    assert bench.get("/api/ui/slabs/art/diff?a=root&b=ghost").status == 404
    assert bench.get("/api/ui/slabs/nope/diff?b=root").status == 404


def test_a_pair_across_a_seal_seam_is_marked_not_comparable(bench, project):
    put(project, "EVAL.md", "v1")
    assert bench.cli("open", "EVAL.md", "--name", "art", cwd=project).returncode == 0
    logcli(bench, project, "--id", "p", "--score", "0.5", "--slice", "x=0.5", "--slice", "y=0.5")
    put(project, "EVAL.md", "v2")
    assert bench.cli("open", "EVAL.md", "--name", "art", cwd=project).returncode == 0
    logcli(bench, project, "--id", "c", "--score", "0.4", "--parent", "p", "--slice", "x=0.9", "--slice", "y=0.1")

    out = diff(bench, "art", "c")

    assert out["status"] == "cross_seal" and out["comparable"] is False
    assert out["seal"] == {"a": 1, "b": 2, "same": False}
    assert out["relation"]["kind"] == "primary_parent"
    assert (out["score"]["a"], out["score"]["b"], out["score"]["delta"]) == (0.5, 0.4, None)
    assert out["paired"]["status"] == "cross_seal" and out["paired"]["stability"] is None
    assert out["slices"]["shared"] == ["x", "y"] and out["slices"]["rows"] == []


# --- N = 200, both directions, non-zero epsilon ------------------------------


def test_two_hundred_slices_over_http_in_both_directions(bench):
    for direction in ("max", "min"):
        slug = f"big-{direction}"
        bench.open(name=slug, direction=direction, epsilon=0.125)
        sign = -1 if direction == "min" else 1
        a = {f"s{i:03d}": i * 0.25 for i in range(200)}
        gains = {k: 0.25 if i < 120 else -0.125 if i < 170 else 0.0625 for i, k in enumerate(a)}
        b = {k: a[k] + sign * gains[k] for k in a}
        del b["s199"]  # a slice the child never reported
        log_ok(bench, slug, id="anc", score=1.0, slices=a)
        log_ok(bench, slug, id="mid", score=1.0, parents=["anc"])
        log_ok(bench, slug, id="kid", score=1.0 + sign * 0.5, parents=["mid"], slices=b)

        out = diff(bench, slug, "kid", a="anc")

        assert out["relation"] == {"kind": "ancestor", "generations": 2}
        assert out["slices"]["n_shared"] == 199 and out["slices"]["only_a"] == ["s199"]
        paired = out["paired"]
        assert (paired["wins"], paired["ties"], paired["losses"]) == (120, 29, 50), direction
        assert paired["aggregate"]["outcome"] == "win" and paired["aggregate"]["gain"] > 0
        assert (paired["stability"]["k"], paired["stability"]["m"]) == (199, 199)
        assert out["score"]["outcome"] == "win" and out["score"]["gain"] == 0.5
        assert [r["name"] for r in paired["top_movers"]["gains"]] == ["s000", "s001", "s002"]
        assert [r["name"] for r in paired["top_movers"]["losses"]] == ["s120", "s121", "s122"]
        # The lane's slices arrive later: a new Observation changes the comparison.
        log_ok(bench, slug, id="kid", score=1.0 + sign * 0.5, slices={"s199": a["s199"] + sign * 0.0625})
        again = diff(bench, slug, "kid", a="anc")
        assert again["slices"]["n_shared"] == 200 and again["paired"]["ties"] == 30
