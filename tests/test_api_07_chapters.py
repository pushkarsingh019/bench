"""Seam 1, ticket 07: `bench chapter`, `chapter_added`, `?as_of=k` and the
Stratigraphy, driven through the real server over HTTP and the CLI only."""

from __future__ import annotations

import json
from pathlib import Path

from test_api import VMHVL_351, VMHVL_FLAGS, EventStream, bench_import, put, subscribed

AS_OF_KEYS = ("as_of", "as_of_lane", "live_entry_count")


def chapter(bench, *args, cwd=None):
    return bench.cli("chapter", *args, cwd=cwd)


def chapters_file(bench, slug):
    path = bench.home / "slabs" / slug / "chapters.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def log(bench, slug, *args, cwd=None):
    out = bench.cli("log", "--slab", slug, *args, cwd=cwd)
    assert out.returncode == 0, out.stderr
    return out


# --- bench chapter ----------------------------------------------------------------


def test_bench_chapter_appends_a_chapter_that_heads_the_next_entry(bench):
    bench.open(name="demo")
    for lane_id, score in (("a", 0.5), ("b", 0.6)):
        bench.log("demo", id=lane_id, score=score)
    before = {lane["id"]: lane["wave_key"] for lane in bench.slab("demo")["lanes"]}

    out = chapter(bench, "Wave 5: O(k) invariance", "--summary", "Trying invariant readouts.", "--slab", "demo")

    assert out.returncode == 0, out.stderr
    assert "demo chapter 1 stamped (from entry 3): Wave 5: O(k) invariance" in out.stdout
    view = bench.slab("demo")
    [stamped] = view["chapters"]
    assert (stamped["chapter"], stamped["title"], stamped["summary"]) == (1, "Wave 5: O(k) invariance",
                                                                          "Trying invariant readouts.")
    assert (stamped["at_entry"], stamped["entry_count"], stamped["wave"]) == (3, 2, None)
    # Nothing already drawn regroups; the next lane opens the Chapter's bucket.
    assert {lane["id"]: lane["wave_key"] for lane in view["lanes"]} == before
    bench.log("demo", id="c", score=0.7)
    lanes = {lane["id"]: lane for lane in bench.slab("demo")["lanes"]}
    assert lanes["c"]["wave_key"] == "chapter:1" and lanes["a"]["wave_key"] == before["a"]


def test_an_exact_retry_stamps_nothing_but_a_b_a_stamps_three(bench):
    bench.open(name="demo")
    first = chapter(bench, "Explore", "--summary", "s", "--slab", "demo")
    retry = chapter(bench, "Explore", "--summary", "s", "--slab", "demo")

    assert first.returncode == 0 and retry.returncode == 0, retry.stderr
    assert "identical retry, nothing stamped" in retry.stdout
    assert len(chapters_file(bench, "demo")) == 1
    chapter(bench, "Exploit", "--slab", "demo")
    chapter(bench, "Explore", "--summary", "s", "--slab", "demo")
    assert [c["title"] for c in chapters_file(bench, "demo")] == ["Explore", "Exploit", "Explore"]
    assert [c["chapter"] for c in chapters_file(bench, "demo")] == [1, 2, 3]


def test_a_wave_chapter_labels_that_wave_and_splits_nothing(bench):
    bench.open(name="demo")
    bench.log("demo", id="a", score=0.5, wave=1)
    out = chapter(bench, "Recombination", "--wave", "2", "--slab", "demo")
    bench.log("demo", id="b", score=0.6)

    assert "chapter 1 stamped (wave 2)" in out.stdout
    view = bench.slab("demo")
    assert view["chapters"][0]["wave"] == 2
    assert [lane["wave_key"] for lane in view["lanes"]] == ["wave:1", "wave:1"]  # b inherits wave 1


def test_chapter_requests_are_validated(bench):
    bench.open(name="demo")

    assert bench.post("/api/agent/slabs/demo/chapters", {"title": "  "}).status == 400
    assert bench.post("/api/agent/slabs/demo/chapters", {"title": "a\nb"}).status == 400
    assert bench.post("/api/agent/slabs/demo/chapters", {"title": "t", "wave": "2"}).status == 400
    assert bench.post("/api/agent/slabs/demo/chapters", {"title": "t", "mood": "x"}).status == 400
    assert bench.post("/api/agent/slabs/nope/chapters", {"title": "t"}).status == 404
    bad = chapter(bench, "", "--slab", "demo")
    assert bad.returncode == 1 and "non-empty title" in bad.stderr
    assert chapters_file(bench, "demo") == []


def test_a_chapter_broadcasts_chapter_added_once_and_a_retry_broadcasts_nothing(bench):
    bench.open(name="demo")
    bench.log("demo", id="a", score=0.5)
    s = EventStream(bench.port)
    try:
        s.next_event("hello")
        chapter(bench, "Phase two", "--summary", "<b>not html</b>", "--slab", "demo")
        chapter(bench, "Phase two", "--summary", "<b>not html</b>", "--slab", "demo")
        bench.log("demo", id="b", score=0.6)
        event, data = s.next_event()
        following, _ = s.next_event()
    finally:
        s.close()

    assert event == "chapter_added"
    assert data["slug"] == "demo" and data["chapter"]["title"] == "Phase two"
    assert data["chapter"]["summary"] == "<b>not html</b>" and "request_hash" not in data["chapter"]
    assert data["summary"]["header"]["entry_count"] == 1
    assert following == "lane_logged"  # the retry published nothing


# --- ?as_of=k ----------------------------------------------------------------------


def test_the_live_view_says_as_of_null_and_bad_as_of_values_are_rejected(bench):
    bench.open(name="demo")
    bench.log("demo", id="a", score=0.5)

    assert bench.slab("demo")["as_of"] is None
    for bad in ("x", "0", "2", "-1", "1.5"):
        resp = bench.get(f"/api/ui/slabs/demo?as_of={bad}")
        assert resp.status == 400, (bad, resp.text)
    view = bench.get("/api/ui/slabs/demo?as_of=1").json()
    assert (view["as_of"], view["as_of_lane"], view["live_entry_count"]) == (1, "a", 1)


def test_as_of_k_equals_the_live_view_captured_just_before_entry_k_plus_one(bench, project):
    """Build a slab through the CLI (Chapters, Waves, --src lanes, a re-seal, a
    late holdout overturn); capture the live projection before every next
    entry; every `?as_of=k` must equal its capture."""
    put(project, "EVAL.md", "metric v1")
    out = bench.cli("open", "EVAL.md", "--name", "vm", "--guard", "leak==false", cwd=project)
    assert out.returncode == 0, out.stderr
    put(project, "m.py", "def readout(x):\n    return pca(x)\n")
    captured = {}

    def capture():
        view = bench.slab("vm")
        captured[view["header"]["entry_count"]] = view

    chapter(bench, "Baselines", "--summary", "PCA readouts first.", "--slab", "vm")
    log(bench, "vm", "--id", "base", "--score", "0.5", "--wave", "1", "--guard", "leak=false",
        "--claim", "pca baseline", "--src", "m.py", cwd=project)
    put(project, "m.py", "def readout(x):\n    return relu_gate(pca(x))\n")
    log(bench, "vm", "--id", "gate", "--score", "0.7", "--wave", "1", "--parent", "base", "--guard", "leak=false",
        "--claim", "relu gate on the pca readout", "--src", "m.py", cwd=project)
    capture()
    chapter(bench, "Saturation", "--slab", "vm")
    put(project, "m.py", "def readout(x):\n    return hill(relu_gate(pca(x)), kappa)\n")
    log(bench, "vm", "--id", "hill", "--score", "0.9", "--parent", "gate", "--guard", "leak=false",
        "--claim", "hill saturation", "--src", "m.py", cwd=project)
    log(bench, "vm", "--id", "diag", cwd=project)  # unscored diagnostic entry
    capture()
    put(project, "EVAL.md", "metric v2")
    log(bench, "vm", "--id", "quad", "--score", "0.6", "--parent", "hill", "--guard", "leak=false",
        "--re-seal", cwd=project)
    capture()
    log(bench, "vm", "--id", "quad2", "--score", "0.8", "--parent", "quad", "--guard", "leak=false", cwd=project)
    capture()
    log(bench, "vm", "--id", "quad3", "--score", "0.7", "--parent", "quad", "--guard", "leak=false", cwd=project)
    # The late holdout: quad2 leaks, after quad3 was logged, overturning the Spine.
    log(bench, "vm", "--id", "quad2", "--kind", "holdout", "--score", "0.75", "--guard", "leak=true", cwd=project)
    log(bench, "vm", "--id", "quad", "--kind", "recheck", "--score", "0.61", "--guard", "leak=false", cwd=project)
    capture()

    live = bench.slab("vm")
    assert live["header"]["entry_count"] == 7 and [x["seal"] for x in live["seals"]] == [1, 2]
    assert sorted(captured) == [2, 4, 5, 6, 7]
    for k, expected in captured.items():
        view = bench.get(f"/api/ui/slabs/vm?as_of={k}").json()
        assert view["as_of"] == k
        assert {key: v for key, v in view.items() if key not in AS_OF_KEYS} == \
            {key: v for key, v in expected.items() if key not in AS_OF_KEYS}, k
    # The headline facts, spelled out.
    at2, at4, at6, at7 = (bench.get(f"/api/ui/slabs/vm?as_of={k}").json() for k in (2, 4, 6, 7))
    assert (at2["frontier"]["leader"], at2["header"]["seal"], len(at2["chapters"])) == ("gate", 1, 1)
    assert (at4["frontier"]["leader"], at4["header"]["eval_count"], at4["header"]["entry_count"]) == ("hill", 3, 4)
    assert at4["spine"]["lane_ids"] == ["base", "gate", "hill"]
    assert at4["as_of_lane"] == "diag" and at4["live_entry_count"] == 7
    # Before the overturn (entry 6) and after it (entry 7, across the Seal Seam).
    assert (at6["header"]["seal"], at6["frontier"]["leader"], at6["spine"]["overturned_from"]) == (2, "quad2", None)
    assert at6["spine"]["lane_ids"] == ["base", "gate", "hill", "quad", "quad2"]
    assert (at7["frontier"]["leader"], at7["spine"]["overturned_from"]) == ("quad3", "quad2")
    assert at7["spine"]["lane_ids"] == ["base", "gate", "hill", "quad", "quad3"]
    quad2_at6 = next(lane for lane in at6["lanes"] if lane["id"] == "quad2")
    assert quad2_at6["holdout"]["n_obs"] == 0 and quad2_at6["overturned"] is False
    # Stratigraphy from ids, claims and --src added lines only.
    strata = at4["stratigraphy"]
    assert strata["lane_tokens"]["gate"]["src"] == []  # relu, gate already in its id/claim
    # hill's edited line re-mentions relu/gate/pca (in its parent's snapshot): only kappa is new.
    assert strata["lane_tokens"]["hill"] == {"id": ["hill"], "claim": ["saturation"], "src": ["kappa"]}
    assert [[t["token"] for t in st["tokens"]] for st in strata["spine"]] == [
        ["base", "pca", "baseline", "readout"], ["gate", "relu"], ["hill", "saturation", "kappa"]]


def test_the_351_row_ledger_has_a_stratigraphy_and_an_as_of_view(bench):
    bench.open(name="max", tiers=["baseline", "Track1", "Track2"],
               guards=[{"name": "leak_gate_pass", "op": "==", "value": True}])
    code, _ = bench_import(bench, "max", VMHVL_351, *VMHVL_FLAGS)
    assert code == 0

    live = bench.slab("max")
    strata = live["stratigraphy"]
    rows = {r["token"]: r for r in strata["timeline"]}

    assert len(strata["lane_tokens"]) == 351
    assert rows["pca"]["first_entry"] == 1 and rows["pca"]["on_spine"] is True
    assert rows["quad"]["first_lane"] == "F38j_f32a_ridge_damped_quad_pc6_delay_pca10"
    assert strata["spine"][-1]["lane_id"] == live["frontier"]["leader"]
    assert [st["lane_id"] for st in strata["spine"]] == live["spine"]["lane_ids"]
    mid = bench.get("/api/ui/slabs/max?as_of=120").json()
    assert mid["header"]["entry_count"] == 120 and len(mid["lanes"]) == 120
    assert all(r["first_entry"] <= 120 for r in mid["stratigraphy"]["timeline"])
    assert {r["token"]: r["first_entry"] for r in mid["stratigraphy"]["timeline"]}.items() <= \
        {t: r["first_entry"] for t, r in rows.items()}.items()


# --- as of k with ticket 10's real Directives --------------------------------------


def test_as_of_k_shows_the_directives_standing_then_through_the_real_send_and_resolve_routes(bench):
    bench.open(name="demo")
    captured = {}

    def capture():
        view = bench.slab("demo")
        captured[view["header"]["entry_count"]] = view

    bench.log("demo", id="a", score=0.5, family="fa")
    capture()
    bench.log("demo", id="b", score=0.6, parents=["a"], family="fb")
    sent = bench.post("/api/ui/slabs/demo/directives/send", {"drafts": [{"type": "cut", "lanes": ["a"]}]})
    assert sent.status == 200, sent.text
    [cut] = sent.json()["directives"]
    capture()
    bench.log("demo", id="c", score=0.7, parents=["b"], family="fb")  # descends from the Cut lane
    resolved = bench.post(f"/api/ui/slabs/demo/directives/{cut['id']}/resolve", {})
    assert resolved.status == 200, resolved.text
    capture()
    bench.log("demo", id="d", score=0.8, parents=["b"], family="fb")
    capture()

    for k, expected in captured.items():
        view = bench.get(f"/api/ui/slabs/demo?as_of={k}").json()
        assert {key: v for key, v in view.items() if key not in AS_OF_KEYS} == \
            {key: v for key, v in expected.items() if key not in AS_OF_KEYS}, k
    standing = {k: [d["id"] for d in bench.get(f"/api/ui/slabs/demo?as_of={k}").json()["directives"]]
                for k in range(1, 5)}
    assert standing == {1: [], 2: [cut["id"]], 3: [], 4: []}
    at2 = bench.get("/api/ui/slabs/demo?as_of=2").json()
    assert at2["header"]["steers"] == 1 and at2["directives"][0]["type"] == "cut"
    assert bench.get("/api/ui/slabs/demo?as_of=1").json()["header"]["steers"] == 0
    c = next(lane for lane in bench.get("/api/ui/slabs/demo?as_of=3").json()["lanes"] if lane["id"] == "c")
    assert c["verdict"] == "violated"  # stamped at log time, so the prefix carries it
