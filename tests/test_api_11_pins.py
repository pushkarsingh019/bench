"""Seam 1 — ticket 11: Pin obligations and Anchored Comments.

Driven through HTTP and the real CLI only: the user's gestures go through
`/api/ui/*` (what the page calls), the agent's through the `bench` CLI or
`/api/agent/*`.
"""

from __future__ import annotations

import json

from test_api_10_cuts import cli_check, cli_log, cut_lanes, send, steer


def pin(*parents, **kw):
    return {"type": "pin", "parents": list(parents), **kw}


def comment(text, **anchor):
    return {"type": "comment", "text": text, **anchor}


def standing(bench, slug="demo"):
    return {d["id"]: d for d in steer(bench, slug)["directives"]}


def records(bench, slug="demo"):
    path = bench.home / "slabs" / slug / "directives.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def seeded(bench, wave=None):
    """root (baseline) -> x -> x1, root -> y (mlp / cnn in Tier `dense`); x carries slices."""
    bench.open(name="demo", tiers=["dense"])
    w = ["--wave", str(wave)] if wave is not None else []
    assert cli_log(bench, "--id", "root", "--score", "0.5", "--baseline", *w).returncode == 0
    for args in (("--id", "x", "--parent", "root", "--score", "0.6", "--family", "mlp",
                  "--slice", "easy=0.9", "--slice", "hard=0.2"),
                 ("--id", "y", "--parent", "root", "--score", "0.55", "--family", "cnn"),
                 ("--id", "x1", "--parent", "x", "--score", "0.7", "--family", "mlp")):
        out = cli_log(bench, *args, *w)
        assert out.returncode == 0, out.stderr
    assert bench.post("/api/ui/slabs/demo/tiers", {"op": "assign", "family": "mlp", "tier": "dense"}).status == 200


TEXT = "  hard slice regressed after x.\n<script>alert(1)</script> & keep it   "


# --- Send: one atomic mixed batch --------------------------------------------------------------


def test_cuts_pins_and_comments_are_sent_together_in_one_batch_and_delivered_with_their_context(bench):
    seeded(bench)
    sent = send(bench, cut_lanes("y"), pin("x1"), pin("x", "x1", note="recombine these"),
                comment(TEXT, lane="x", slice="hard"), comment("why this tier?", tier="dense"),
                comment("and this lane", lane="x1"), batch="b-mixed")
    assert sent.status == 200, sent.text
    body = sent.json()
    assert body["rev"] == 1 and [d["id"] for d in body["directives"]] == ["D1", "D2", "D3", "D4", "D5", "D6"]
    sends = [r for r in records(bench) if r["type"] == "send"]
    assert len(sends) == 1 and len(sends[0]["directives"]) == 6           # one line, the whole batch
    assert bench.slab("demo")["header"]["steers"] == 1                     # one Send, one steer

    d = standing(bench)
    assert [x["type"] for x in d.values()] == ["cut", "pin", "pin", "comment", "comment", "comment"]
    assert d["D2"]["mode"] == "prioritize" and d["D3"]["mode"] == "recombine"
    assert d["D2"]["deadline"] == {"by": "eval", "eval_count": 4, "due_eval": 9}
    assert d["D2"]["pin_status"] == "open" and d["D2"]["obligation"]["evals_left"] == 5
    assert d["D4"]["body"] == TEXT                                        # verbatim
    assert d["D4"]["anchor"] == {"kind": "slice", "slab": "demo", "seal": None, "lane": "x", "slice": "hard",
                                 "tier": None, "families": []}
    assert d["D5"]["anchor"]["tier"] == "dense" and d["D5"]["anchor"]["families"] == ["dense", "mlp"]
    assert d["D6"]["anchor"]["kind"] == "lane" and d["D6"]["anchor"]["lane"] == "x1"
    assert d["D3"]["note"] == "recombine these" and "recombine these" in d["D3"]["text"]

    out = bench.cli("steer", "--slab", "demo")
    assert out.returncode == 0, out.stderr
    assert ("Pin D2: log a lane declaring x1 as a direct parent (prioritize); due within 5 evals (by eval 9); "
            "open, 5 evals left") in out.stdout
    assert "Pin D3: log a lane declaring all of x, x1 as direct parents (recombine)" in out.stdout
    assert "Comment D4 on slice hard of lane x: hard slice regressed after x. <script>" in out.stdout
    assert "      | <script>alert(1)</script> & keep it" in out.stdout         # the full text, verbatim
    assert "Comment D5 on tier dense (families dense, mlp): why this tier?" in out.stdout
    as_json = json.loads(bench.cli("steer", "--slab", "demo", "--json").stdout)
    assert {x["id"]: x["pin_status"] for x in as_json["directives"] if x["type"] == "pin"} == \
        {"D2": "open", "D3": "open"}


def test_a_batch_with_one_bad_pin_or_comment_sends_nothing(bench):
    seeded(bench)
    for bad in (pin("ghost"), comment("x", lane="x", slice="nope"), comment("  "), comment("x" * 2001, lane="x"),
                comment("x", tier="no-such-tier"), pin()):
        resp = send(bench, cut_lanes("y"), pin("x"), bad)
        assert resp.status == 400, (bad, resp.text)
    assert records(bench) == [] and steer(bench)["directive_rev"] == 0
    preview = bench.post("/api/ui/slabs/demo/cut-preview", {"drafts": [pin("x"), pin("ghost")]}).json()
    assert preview["drafts"][0]["lane_ids"] == [] and "never logged" in preview["drafts"][1]["error"]


# --- Pin fulfilment --------------------------------------------------------------------------------


def test_a_single_parent_pin_is_satisfied_by_a_verified_child_and_the_log_reports_it(bench):
    seeded(bench)
    send(bench, pin("x1"))
    unrelated = cli_log(bench, "--id", "u", "--parent", "y", "--score", "0.4")
    assert unrelated.returncode == 0 and "D1" in unrelated.stdout and "open, 4 evals left" in unrelated.stdout
    hit = bench.log("demo", id="c", parents=["x1", "y"], score=0.8).json()
    p = next(d for d in hit["directives"] if d["id"] == "D1")
    assert p["pin_status"] == "satisfied_pending_check"
    assert p["obligation"]["satisfied_by"] == "c" and p["obligation"]["late"] is False
    assert "satisfied_pending_check by c" in p["text"]
    _, checked = cli_check(bench, "--id", "next", "--parent", "c")
    assert checked["directives"][0]["pin_status"] == "satisfied_pending_check"
    view = bench.slab("demo")
    assert view["directives_all"][0]["obligation"]["satisfied_at_entry"] == 6
    assert view["directive_rev"] == 1    # a derived status change writes nothing


def test_a_recombine_pin_needs_one_lane_declaring_every_pinned_parent(bench):
    seeded(bench)
    send(bench, pin("x1", "y"))
    bench.log("demo", id="half", parents=["x1"], score=0.6)
    bench.log("demo", id="via", parents=["half", "y"], score=0.6)   # x1 only as a grandparent
    assert standing(bench)["D1"]["pin_status"] == "open"
    out = cli_log(bench, "--id", "both", "--parent", "y", "--parent", "x1", "--parent", "root", "--score", "0.9")
    assert out.returncode == 0 and "satisfied_pending_check by both" in out.stdout
    assert standing(bench)["D1"]["obligation"]["satisfied_by"] == "both"


def test_a_violating_child_never_satisfies_a_pin_whose_parent_is_cut(bench):
    seeded(bench)
    send(bench, cut_lanes("x"), pin("x1"))
    assert standing(bench)["D2"]["obligation"]["blocked_by_cuts"] == ["D1"]
    bad = cli_log(bench, "--id", "c", "--parent", "x1", "--score", "0.9")
    assert bad.returncode == 4
    assert standing(bench)["D2"]["pin_status"] == "open"


# --- overdue ------------------------------------------------------------------------------------------


def test_a_wave_pin_goes_overdue_when_a_lane_beyond_its_due_wave_lands(bench):
    seeded(bench, wave=1)
    send(bench, pin("x1"))
    assert standing(bench)["D1"]["deadline"] == {"by": "wave", "current_wave": 1, "due_wave": 2, "eval_count": 4}
    assert cli_log(bench, "--id", "w2", "--parent", "y", "--score", "0.5", "--wave", "2").returncode == 0
    assert cli_log(bench, "--id", "w2b", "--parent", "y", "--score", "0.5").returncode == 0  # inherits W2
    assert standing(bench)["D1"]["pin_status"] == "open"
    out = cli_log(bench, "--id", "w3", "--parent", "y", "--score", "0.5", "--wave", "3")
    assert out.returncode == 0 and "overdue since entry 7" in out.stdout
    _, checked = cli_check(bench, "--id", "late", "--parent", "x1", "--wave", "3")
    assert checked["directives"][0]["pin_status"] == "overdue"
    # A satisfying lane after the deadline: satisfied, late, the overdue entry kept.
    bench.log("demo", id="late", parents=["x1"], score=0.9, wave=3)
    ob = standing(bench)["D1"]["obligation"]
    assert (ob["state"], ob["satisfied_by"], ob["late"], ob["overdue_at_entry"]) == \
        ("satisfied_pending_check", "late", True, 7)


def test_an_ungrouped_pin_is_overdue_on_the_sixth_eval_and_unscored_lanes_never_consume_it(bench):
    seeded(bench)
    send(bench, pin("x"))
    for i in range(3):
        assert bench.log("demo", id=f"diag{i}", parents=["y"]).status == 200   # unscored: no eval
    for i in range(5):
        bench.log("demo", id=f"n{i}", parents=["y"], score=0.5)
    d = standing(bench)["D1"]
    assert d["pin_status"] == "open" and d["obligation"]["evals_left"] == 0
    sixth = bench.log("demo", id="n5", parents=["y"], score=0.5).json()
    assert sixth["directives"][0]["pin_status"] == "overdue"
    assert sixth["directives"][0]["obligation"]["overdue_at_entry"] == 13


# --- as of entry k --------------------------------------------------------------------------------------


def test_the_as_of_view_shows_each_pins_status_at_entry_k(bench):
    seeded(bench)
    send(bench, pin("x1"))                                   # at entry 4
    bench.log("demo", id="a", parents=["y"], score=0.5)      # 5
    bench.log("demo", id="b", parents=["x1"], score=0.5)     # 6: satisfies
    def at(k):
        resp = bench.get(f"/api/ui/slabs/demo?as_of={k}")
        assert resp.status == 200, resp.text
        return resp.json()["directives"]
    assert at(3) == []
    assert [d["pin_status"] for d in at(4)] == ["open"] and at(4)[0]["obligation"]["evals_left"] == 5
    assert at(5)[0]["pin_status"] == "open"
    assert at(6)[0]["pin_status"] == "satisfied_pending_check"


# --- Comments ------------------------------------------------------------------------------------------------


def test_comments_stay_open_until_resolved_and_reach_steer_check_and_log_with_their_anchor(bench, project):
    seeded(bench)
    send(bench, comment(TEXT, lane="x", slice="hard"), comment("tier note", tier="dense"))
    for _ in range(3):
        bench.log("demo", id="more" + str(_), parents=["x1"], score=0.6)
    logged = bench.log("demo", id="z", parents=["x1"], score=0.6).json()
    _, checked = cli_check(bench, "--id", "q", "--parent", "z")
    for payload in (logged, checked, steer(bench)):
        got = {d["id"]: d for d in payload["directives"]}
        assert got["D1"]["body"] == TEXT and got["D1"]["anchor"]["slab"] == "demo"
        assert got["D1"]["anchor"]["lane"] == "x" and got["D1"]["anchor"]["slice"] == "hard"
        assert got["D2"]["anchor"]["families"] == ["dense", "mlp"] and got["D2"]["status"] == "active"
    out = bench.cli("check", "--slab", "demo", "--id", "q2", "--parent", "z")
    assert "Comment D1 on slice hard of lane x" in out.stdout and "| <script>alert(1)</script>" in out.stdout


def test_a_comment_records_the_seal_of_its_lane_or_the_active_seal(bench, project):
    from test_api import write_contract

    write_contract(project, **{"eval.py": "e"})
    assert bench.cli("open", "eval.py", "--name", "sealed", cwd=project).returncode == 0
    assert cli_log(bench, "--id", "a", "--baseline", "--score", "0.5", slab="sealed", cwd=project).returncode == 0
    (project / "eval.py").write_text("e, harder")
    assert bench.cli("open", "eval.py", "--name", "sealed", cwd=project).returncode == 0   # a new Seal
    view = bench.slab("sealed")
    old, new = view["lanes"][0]["seal"], view["header"]["seal"]
    assert old is not None and new != old
    sent = send(bench, comment("on a", lane="a"), comment("on the slab's slice", tier="unsorted"),
                slug="sealed").json()
    assert sent["directives"][0]["anchor"]["seal"] == old       # the anchored lane's own Seal
    assert sent["directives"][1]["anchor"]["seal"] == new       # no lane: the active Seal at Send


# --- user-only resolution ------------------------------------------------------------------------------------


def test_only_the_user_seam_resolves_or_reopens_pins_and_comments(bench):
    seeded(bench)
    send(bench, pin("x1"), comment("look here", lane="x"))
    for did in ("D1", "D2"):
        for action in ("resolve", "reopen"):
            assert bench.post(f"/api/agent/slabs/demo/directives/{did}/{action}", {}).status in (404, 405)
    for command in ("pin", "comment", "resolve", "reopen"):
        out = bench.cli(command, "--slab", "demo", "D1")
        assert out.returncode != 0 and "invalid choice" in out.stderr
    assert bench.log("demo", id="z", parents=["x1"], score=0.1, resolve="D1").status == 400
    assert set(standing(bench)) == {"D1", "D2"} and len(records(bench)) == 2   # the send + one delivery

    assert bench.post("/api/ui/slabs/demo/directives/D2/resolve", {}).status == 200
    assert bench.post("/api/ui/slabs/demo/directives/D2/resolve", {}).status == 409
    assert set(standing(bench)) == {"D1"}
    assert bench.post("/api/ui/slabs/demo/directives/D1/resolve", {}).status == 200
    assert standing(bench) == {}
    all_ = {d["id"]: d for d in bench.slab("demo")["directives_all"]}
    assert all_["D1"]["pin_status"] == "resolved" and all_["D2"]["status"] == "resolved"

    bench.log("demo", id="c", parents=["x1"], score=0.9)
    assert bench.post("/api/ui/slabs/demo/directives/D1/reopen", {}).status == 200
    d1 = standing(bench)["D1"]
    assert d1["status"] == "active" and d1["pin_status"] == "satisfied_pending_check"
    assert steer(bench)["directive_rev"] == 4 and bench.slab("demo")["header"]["steers"] == 1
