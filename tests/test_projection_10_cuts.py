"""Seam 2 — ticket 10: Directives, Cut Reach Preview, Tickets and Verdicts as
pure functions over plain records (`bench.directives`, re-exported pieces in
`bench.projection`)."""

from __future__ import annotations

import time

import pytest

from bench import directives as dm
from bench import projection as p
from test_projection import lane_rec, obs_rec


# --- builders -------------------------------------------------------------------


def lanes(*specs):
    """`lanes(("a",), ("b", ["a"]), ("c", ["a", "b"], "fam"))` -> lane records."""
    out = []
    for entry, spec in enumerate(specs, start=1):
        lane_id, parents, family = (list(spec) + [[], None][len(spec) - 1:])[:3]
        out.append(lane_rec(lane_id, entry, parents=parents, family=family))
    return out


def send(rev, *cuts, at_entry=0, did=None):
    items = []
    for i, cut in enumerate(cuts):
        items.append({"id": did or f"D{rev}{i}", "type": "cut",
                      "targets": {"lanes": cut.get("lanes", []), "families": cut.get("families", [])},
                      "source": {"kind": "lane"}, "note": None})
    return {"type": "send", "rev": rev, "at_entry": at_entry, "ts": float(rev), "directives": items}


def resolve(rev, did, at_entry=0):
    return {"type": "resolve", "directive_id": did, "rev": rev, "at_entry": at_entry, "ts": float(rev)}


def reopen(rev, did, at_entry=0):
    return {"type": "reopen", "directive_id": did, "rev": rev, "at_entry": at_entry, "ts": float(rev)}


def ticket(tid, lane_id, parents=(), family=None, rev=0, seal=None):
    return {"type": "ticket", "ticket": tid, "id": lane_id, "parents": list(parents), "family": family,
            "seal": seal, "directive_rev": rev, "at_entry": 0}


def cand(lane_id, parents=(), family=None, baseline=False):
    return {"id": lane_id, "parents": list(parents), "family": family, "baseline": baseline}


def judged(candidate, records, directive_records, tickets=(), ticket_id=None, **kw):
    by_id = dm.lane_index(records)
    t = dm.find_ticket(list(tickets), ticket_id) if ticket_id else None
    return dm.judge(candidate, by_id, dm.fold_directives(directive_records), ticket_id=ticket_id, ticket=t, **kw)


# --- folding the directive stream ---------------------------------------------------


def test_fold_tracks_send_resolve_reopen_and_first_delivery_only():
    records = [
        send(1, {"lanes": ["x"]}, did="D1"),
        {"type": "delivery", "directive_ids": ["D1"], "via": "check", "rev": 1, "at_entry": 4, "ts": 2.0},
        {"type": "delivery", "directive_ids": ["D1"], "via": "log", "rev": 1, "at_entry": 6, "ts": 3.0},
        resolve(2, "D1", at_entry=7),
        reopen(3, "D1", at_entry=9),
    ]
    [d] = p.fold_directives(records)
    assert d["status"] == "active" and d["rev"] == 1 and d["active_since_rev"] == 3
    assert d["delivered"] == {"at_entry": 4, "via": "check", "rev": 1, "ts": 2.0}
    assert [h["action"] for h in d["history"]] == ["send", "resolve", "reopen"]
    assert dm.directive_rev(records) == 3
    # A prefix of the stream folds to the state at that point (ticket 07's as-of).
    assert p.fold_directives(records[:4])[0]["status"] == "resolved"
    assert p.fold_directives(records[:1])[0]["delivered"] is None


def test_fold_ignores_records_it_cannot_place_and_bare_sends_still_count_as_steers():
    records = [{"type": "send"}, {"type": "resolve"}, resolve(5, "nope"), {"type": "delivery"}]
    assert p.fold_directives(records) == []
    assert p.steer_count(records) == 1


def test_a_send_is_one_steer_however_many_directives_it_carries_and_only_sends_count():
    records = [send(1, {"lanes": ["a"]}, {"families": ["f"]}), resolve(2, "D10"), reopen(3, "D10")]
    assert p.steer_count(records) == 1
    assert [d["id"] for d in p.fold_directives(records)] == ["D10", "D11"]
    assert len(p.standing_directives(records)) == 2


def test_resolving_twice_or_reopening_an_active_directive_is_ignored_by_the_fold():
    records = [send(1, {"lanes": ["x"]}, did="D1"), resolve(2, "D1"), resolve(3, "D1"), reopen(4, "D1"),
               reopen(5, "D1")]
    [d] = p.fold_directives(records)
    assert [h["action"] for h in d["history"]] == ["send", "resolve", "reopen"]
    assert d["active_since_rev"] == 4


def test_standing_directives_are_the_active_ones_with_plain_text():
    records = [send(1, {"lanes": ["x"], "families": ["fam"]}, did="D1"), send(2, {"lanes": ["y"]}, did="D2"),
               resolve(3, "D1")]
    [d] = p.standing_directives(records)
    assert d["id"] == "D2" and d["text"] == "Cut D2: no new lanes descending from y"
    assert "history" not in d


# --- drafts -> a Send batch --------------------------------------------------------------


def test_a_tier_draft_freezes_the_exact_families_the_tier_holds_at_send():
    layout = {"version": 2, "rev": 1, "tiers": [{"name": "dense", "families": ["mlp", "cnn"]}]}
    from bench import tiers

    def fams(name):
        return tiers.families_of(layout, name, {"mlp", "cnn"})

    [item] = dm.normalize_batch([{"type": "cut", "tier": "dense"}], {"a"}, fams, 7)
    assert item == {"id": "D7", "type": "cut", "targets": {"lanes": [], "families": ["cnn", "mlp"]},
                    "source": {"kind": "tier", "tier": "dense"}, "note": None}
    # Later layout edits never touch the item already frozen.
    layout["tiers"][0]["families"].append("rnn")
    assert item["targets"]["families"] == ["cnn", "mlp"]


@pytest.mark.parametrize("draft,message", [
    ({"type": "cut", "lanes": ["ghost"]}, "never logged"),
    ({"type": "cut"}, "needs lanes"),
    ({"type": "cut", "tier": "empty"}, "holds no families"),
    ({"type": "wish", "lanes": ["a"]}, "type must be one of"),  # ticket 11 made "pin" a real type
    ({"type": "cut", "lanes": ["a"], "note": "two\nlines"}, "one line"),
    ({"type": "cut", "lanes": ["a"], "colour": "red"}, "unknown cut draft field"),
])
def test_an_unsendable_draft_fails_the_whole_batch(draft, message):
    with pytest.raises(dm.DraftError, match=message):
        dm.normalize_batch([{"type": "cut", "lanes": ["a"]}, draft], {"a"}, lambda name: [], 1)


# --- Cut Reach Preview -----------------------------------------------------------------


GRAPH = lanes(
    ("root", [], "base"),
    ("x", ["root"], "mlp"),
    ("y", ["root"], "cnn"),
    ("x1", ["x"], "mlp"),
    ("mix", ["y", "x1"], "hybrid"),   # multi-parent: reaches x only through its second parent
    ("mix2", ["mix"], "hybrid"),
    ("z", ["y"], "cnn"),
)


def test_reach_is_every_recorded_descendant_through_any_parent():
    reach = dm.cut_reach({"lanes": ["x"]}, GRAPH)
    assert reach["cut_lanes"] == ["x"]
    assert reach["descendants"] == ["x1", "mix", "mix2"]
    assert reach["lane_ids"] == ["x", "x1", "mix", "mix2"]


def test_reach_of_a_family_cut_is_its_lanes_and_their_descendants():
    reach = dm.cut_reach({"families": ["cnn"]}, GRAPH)
    assert reach["family_lanes"] == ["y", "z"]
    assert reach["lane_ids"] == ["y", "mix", "mix2", "z"]


def test_reach_matches_the_enforcement_predicate_lane_for_lane():
    by_id = dm.lane_index(GRAPH)
    for targets in ({"lanes": ["x"]}, {"families": ["cnn"]}, {"lanes": ["y"], "families": ["mlp"]}):
        reached = set(dm.cut_reach(targets, GRAPH)["lane_ids"])
        cut = {"targets": targets}
        hit = {i for i, r in by_id.items() if dm.cut_hits(r, cut, by_id)} | set(targets.get("lanes", []))
        assert reached == hit, targets


def test_reach_lists_outstanding_tickets_the_cut_would_hit_and_skips_logged_ones():
    tickets = [
        ticket("t1", "next", parents=["mix"]),          # descends from x through mix
        ticket("t2", "fresh", parents=["z"]),           # unaffected
        ticket("t3", "x1", parents=["x"]),              # already logged: not outstanding
        ticket("t4", "famcand", parents=["root"], family="mlp"),
    ]
    reach = dm.cut_reach({"lanes": ["x"]}, GRAPH, tickets)
    assert [t["ticket"] for t in reach["tickets"]] == ["t1"]
    assert reach["tickets"][0]["hits"] == [{"kind": "lane", "via": "x"}]
    fam = dm.cut_reach({"families": ["mlp"]}, GRAPH, tickets)
    assert [t["ticket"] for t in fam["tickets"]] == ["t1", "t4"]


def test_batch_reach_unions_the_drafts():
    reach = dm.batch_reach([{"targets": {"lanes": ["x1"]}}, {"targets": {"lanes": ["z"]}}], GRAPH)
    assert reach["lane_ids"] == ["x1", "mix", "mix2", "z"]
    assert [r["lane_ids"] for r in reach["drafts"]] == [["x1", "mix", "mix2"], ["z"]]


def test_ancestry_walks_are_cycle_safe():
    cyclic = lanes(("a", ["b"]), ("b", ["a"]))
    assert dm.closure(["a"], dm.lane_index(cyclic)) == (["a", "b"], [])
    assert dm.cut_reach({"lanes": ["a"]}, cyclic)["lane_ids"] == ["a", "b"]


# --- verdicts ---------------------------------------------------------------------------


CUT_X = [send(2, {"lanes": ["x"]}, did="D1")]


def test_a_descendant_of_a_cut_lane_without_a_ticket_is_violated():
    out = judged(cand("new", ["x1"]), GRAPH, CUT_X)
    assert out["verdict"] == "violated"
    [reason] = out["reasons"]
    assert reason["code"] == "POLICY_VIOLATION" and reason["directive_id"] == "D1"
    assert reason["hits"] == [{"kind": "lane", "via": "x"}]


def test_a_lane_in_a_cut_family_or_descending_from_one_is_violated():
    cut = [send(1, {"families": ["cnn"]}, did="D1")]
    assert judged(cand("n1", ["root"], "cnn"), GRAPH, cut)["reasons"][0]["hits"] == [{"kind": "family", "family": "cnn"}]
    hits = judged(cand("n2", ["z"], "other"), GRAPH, cut)["reasons"][0]["hits"]
    assert {"kind": "family_ancestor", "via": "z", "family": "cnn"} in hits


def test_a_ticket_issued_before_the_cut_grandfathers_and_its_children_are_still_blocked():
    tks = [ticket("tkt-1-aaaaaaaa", "new", ["x1"], rev=1)]
    out = judged(cand("new", ["x1"]), GRAPH, CUT_X, tks, "tkt-1-aaaaaaaa")
    assert out["verdict"] == "verified" and out["pre_cut_ticket"] == ["D1"]
    assert [r["code"] for r in out["reasons"]] == ["PRE_CUT_TICKET"]
    grown = GRAPH + [lane_rec("new", 8, parents=["x1"])]
    assert judged(cand("child", ["new"]), grown, CUT_X)["verdict"] == "violated"


def test_a_ticket_issued_at_or_after_the_cut_does_not_grandfather():
    tks = [ticket("tkt-1-aaaaaaaa", "new", ["x1"], rev=2)]
    assert judged(cand("new", ["x1"]), GRAPH, CUT_X, tks, "tkt-1-aaaaaaaa")["verdict"] == "violated"


@pytest.mark.parametrize("bound,problem", [
    (ticket("tkt-1-aaaaaaaa", "other", ["x1"], rev=1), "issued for id 'other'"),
    (ticket("tkt-1-aaaaaaaa", "new", ["x"], rev=1), "issued for parents"),
    (ticket("tkt-1-aaaaaaaa", "new", ["x1"], family="mlp", rev=1), "issued for family"),
    (ticket("tkt-1-aaaaaaaa", "new", ["x1"], rev=1, seal=1), "issued under seal 1"),
])
def test_a_ticket_reused_for_another_binding_or_seal_is_invalid(bound, problem):
    out = judged(cand("new", ["x1"]), GRAPH, CUT_X, [bound], "tkt-1-aaaaaaaa", seal=None)
    assert out["verdict"] == "violated" and out["ticket_valid"] is False
    invalid = next(r for r in out["reasons"] if r["code"] == "TICKET_INVALID")
    assert any(problem in x for x in invalid["problems"])


def test_an_unknown_ticket_on_an_unaffected_lane_is_reported_but_harmless():
    out = judged(cand("new", ["z"]), GRAPH, CUT_X, [], "tkt-9-bbbbbbbb")
    assert out["verdict"] == "verified" and out["ticket_valid"] is False
    assert out["reasons"][0]["code"] == "TICKET_INVALID"


def test_a_cut_resolved_before_the_log_lands_blocks_nothing():
    records = CUT_X + [resolve(3, "D1")]
    assert judged(cand("new", ["x1"]), GRAPH, records)["verdict"] == "verified"
    assert judged(cand("orphan"), GRAPH, records)["verdict"] == "verified"


def test_reopen_counts_from_the_rev_it_became_active_again():
    records = CUT_X + [resolve(3, "D1"), reopen(5, "D1")]
    during = [ticket("tkt-1-aaaaaaaa", "new", ["x1"], rev=4)]   # issued while D1 was resolved
    out = judged(cand("new", ["x1"]), GRAPH, records, during, "tkt-1-aaaaaaaa")
    assert out["verdict"] == "verified" and out["pre_cut_ticket"] == ["D1"]
    after = [ticket("tkt-1-aaaaaaaa", "new", ["x1"], rev=5)]
    assert judged(cand("new", ["x1"]), GRAPH, records, after, "tkt-1-aaaaaaaa")["verdict"] == "violated"


def test_orphans_and_unknown_parents_are_unverifiable_only_under_an_active_cut():
    assert judged(cand("o"), GRAPH, [])["verdict"] == "verified"
    out = judged(cand("o"), GRAPH, CUT_X)
    assert out["verdict"] == "unverifiable" and out["reasons"][0]["code"] == "ORPHAN_UNDER_CUT"
    deep = GRAPH + [lane_rec("w", 8, parents=["ghost"])]
    out = judged(cand("u", ["w"]), deep, CUT_X)
    assert out["verdict"] == "unverifiable"
    assert out["reasons"][0]["code"] == "UNKNOWN_PARENT_UNDER_CUT" and out["reasons"][0]["unknown"] == ["ghost"]


def test_a_declared_baseline_stays_verified_under_a_cut():
    assert judged(cand("b0", baseline=True), GRAPH, CUT_X)["verdict"] == "verified"


def test_a_valid_pre_cut_ticket_also_lifts_the_orphan_rule_for_cuts_it_predates():
    tks = [ticket("tkt-1-aaaaaaaa", "o", rev=1)]
    out = judged(cand("o"), GRAPH, CUT_X, tks, "tkt-1-aaaaaaaa")
    assert out["verdict"] == "verified" and out["applicable"] == []


def test_a_stale_seal_is_violated_with_seal_drift():
    out = judged(cand("n", ["z"]), GRAPH, [], stale_seal={"seal": 1, "changed": ["eval.py"], "missing": []})
    assert out["verdict"] == "violated" and out["reasons"][0]["code"] == "SEAL_DRIFT"


def test_kin_is_consulted_only_for_cuts_that_apply_and_makes_the_lane_unverifiable():
    asked = []

    def kin(cut):
        asked.append(cut["id"])
        return {"lane_id": "x", "similarity": 0.93}

    out = judged(cand("n", ["z"]), GRAPH, CUT_X, kin=kin)
    assert out["verdict"] == "unverifiable" and out["undeclared_kin_of"] == {
        "directive_id": "D1", "lane_id": "x", "similarity": 0.93}
    assert asked == ["D1"]
    asked.clear()
    tks = [ticket("tkt-1-aaaaaaaa", "n", ["z"], rev=1)]
    assert judged(cand("n", ["z"]), GRAPH, CUT_X, tks, "tkt-1-aaaaaaaa", kin=kin)["verdict"] == "verified"
    assert asked == []


def test_preflight_blocks_violations_and_lets_unverifiable_candidates_go():
    by_id = dm.lane_index(GRAPH)
    folded = dm.fold_directives(CUT_X)
    blocked = dm.preflight(cand("n", ["mix"]), by_id, folded)
    assert blocked["allowed"] is False and blocked["verdict"] == "violated"
    orphan = dm.preflight(cand("o"), by_id, folded)
    assert orphan["allowed"] is True and orphan["verdict"] == "unverifiable"
    drift = dm.preflight(cand("n", ["z"]), by_id, folded, seal_drift={"seal": 1, "changed": [], "missing": []})
    assert drift["allowed"] is False and drift["reasons"][0]["code"] == "SEAL_DRIFT"
    relog = dm.preflight(cand("x1", ["x"]), by_id, folded)
    assert relog["allowed"] is True and relog["relog"] is True


def test_a_mid_wave_race_is_decided_by_record_order_alone():
    """Three agents check against rev 1, the user sends a Cut (rev 2), then the
    logs land in mixed order, one without its Ticket and one after a fourth
    check under the Cut was refused."""
    records = list(GRAPH)
    directive_records = [send(1, {"lanes": ["y"]}, did="D0")]        # an unrelated earlier Cut
    by_id = dm.lane_index(records)
    folded = dm.fold_directives(directive_records)
    tks = []
    for n, (cid, parents) in enumerate([("a1", ["x1"]), ("a2", ["x"]), ("a3", ["root"])], start=1):
        assert dm.preflight(cand(cid, parents), by_id, folded)["allowed"]
        tks.append(ticket(f"tkt-{n}-0000000{n}", cid, parents, rev=dm.directive_rev(directive_records)))
    directive_records.append(send(2, {"lanes": ["x"]}, did="D1"))
    assert not dm.preflight(cand("a4", ["x1"]), dm.lane_index(records), dm.fold_directives(directive_records))["allowed"]
    verdicts = {}
    for cid, tid in (("a2", "tkt-2-00000002"), ("a3", "tkt-3-00000003"), ("a1", None)):
        out = judged(cand(cid, next(t["parents"] for t in tks if t["id"] == cid)), records, directive_records,
                     tks, tid)
        verdicts[cid] = (out["verdict"], out["pre_cut_ticket"])
        records = records + [lane_rec(cid, len(records) + 1, parents=next(t["parents"] for t in tks if t["id"] == cid))]
    assert verdicts == {"a2": ("verified", ["D1"]), "a3": ("verified", []), "a1": ("violated", [])}


# --- verdicts on folded lanes and the Frontier ---------------------------------------------


def test_folded_lanes_default_to_verified_and_a_stale_observation_makes_them_violated():
    records = lanes(("a",), ("b", ["a"]))
    records.append(obs_rec("a", 1, score=0.5))
    stale = obs_rec("b", 1, score=0.9)
    stale["stale_seal"] = {"seal": 1, "seal_hash": "h", "changed": ["eval.py"], "missing": []}
    records.append(stale)
    folded = {lane["id"]: lane for lane in p.fold_lanes(records)}
    assert folded["a"]["verdict"] == "verified" and folded["a"]["verdict_reasons"] == []
    assert folded["b"]["verdict"] == "violated" and folded["b"]["verdict_reasons"][0]["code"] == "SEAL_DRIFT"
    standing = p.frontier_and_spine(list(folded.values()), [], {"direction": "max"})
    reasons = {lane["id"]: lane["ineligible_reasons"] for lane in standing["lanes"]}
    assert reasons["b"] == ["stale_seal"]       # one reason, not two


def test_a_stamped_violated_lane_is_off_the_frontier_and_an_unverifiable_one_stays_eligible():
    records = lanes(("a",), ("b", ["a"]), ("c", ["a"]))
    records[1]["verdict"] = "violated"
    records[1]["verdict_reasons"] = [{"code": "POLICY_VIOLATION", "directive_id": "D1"}]
    records[2]["verdict"] = "unverifiable"
    records += [obs_rec("a", 1, 0.5), obs_rec("b", 1, 0.9), obs_rec("c", 1, 0.8)]
    standing = p.frontier_and_spine(p.fold_lanes(records), [], {"direction": "max"})
    reasons = {lane["id"]: lane["ineligible_reasons"] for lane in standing["lanes"]}
    assert reasons == {"a": [], "b": ["violated"], "c": []}
    assert standing["leader"] == "c"


def test_project_slab_carries_all_directives_rev_and_outstanding_tickets():
    from test_projection import slab

    data = slab(lanes(("a",), ("b", ["a"])), directives=[send(1, {"lanes": ["a"]}, did="D1"), resolve(2, "D1")])
    data["tickets"] = [ticket("tkt-1-aaaaaaaa", "c", ["b"], rev=0), ticket("tkt-2-bbbbbbbb", "b", ["a"])]
    view = p.project_slab(data)
    assert view["directives"] == [] and view["directive_rev"] == 2
    assert [d["status"] for d in view["directives_all"]] == ["resolved"]
    assert [t["ticket"] for t in view["tickets"]] == ["tkt-1-aaaaaaaa"]
    assert view["header"]["steers"] == 1


# --- `--src` kinship -----------------------------------------------------------------------


SRC = b"""def score(x, w):
    total = 0
    for i, v in enumerate(x):
        total += w[i] * v
    return total / len(x)

def clip(v, lo, hi):
    return max(lo, min(hi, v))
"""


def test_normalization_ignores_layout_case_and_binary_files():
    a = dm.kin_tokens({"m.py": SRC})
    b = dm.kin_tokens({"renamed.py": SRC.replace(b"    ", b"\t").upper(), "blob.bin": b"\x00\x01\x02"})
    assert a == b and a[:6] == ["def", "score", "(", "x", ",", "w"]
    assert dm.kin_tokens(None) == [] and dm.kin_tokens({"x.bin": b"\xff\xfe"}) == []


def test_similarity_is_one_for_copies_high_for_near_copies_and_low_for_strangers():
    base = dm.kin_tokens({"m.py": SRC})
    near = dm.kin_tokens({"m.py": SRC.replace(b"total", b"acc") + b"\n# tweak\n"})
    other = dm.kin_tokens({"o.py": b"import json\nprint(json.dumps({'k': [1, 2, 3]}))\nclass A:\n    pass\n"})
    assert dm.similarity(base, base) == 1.0
    assert dm.similarity(base, near) > dm.KIN_THRESHOLD
    assert dm.similarity(base, other) < 0.3
    assert dm.similarity(base, []) == 0.0
    assert dm.similarity(base, near) == dm.similarity(near, base)


def test_kin_needs_to_beat_the_threshold_and_every_declared_parent():
    cut_lane = dm.kin_tokens({"m.py": SRC})
    copy = dm.kin_tokens({"m.py": SRC + b"\n"})
    sibling = dm.kin_tokens({"m.py": SRC.replace(b"min(hi, v)", b"min(hi, v + 1)")})
    parent = dm.kin_tokens({"m.py": SRC.replace(b"min(hi, v)", b"min(hi, v + 2)")})
    assert dm.best_kin(copy, [("x", cut_lane)], []) == {"lane_id": "x", "similarity": 1.0}
    # A lane that is closer to its own declared parent than to the Cut lane is not kin.
    assert dm.best_kin(sibling, [("x", cut_lane)], [parent]) is None
    assert dm.best_kin(copy, [("x", cut_lane)], [], threshold=1.0) is None   # strictly above


def test_kin_candidates_are_cut_lanes_with_src_minus_declared_ancestors():
    src = [{"role": "src", "name": "m.py", "sha256": "0" * 64}]
    recs = lanes(("x", [], "mlp"), ("y", [], "mlp"), ("z", [], "mlp"))
    recs[0]["artifacts"] = src
    recs[2]["artifacts"] = src
    by_id = dm.lane_index(recs)
    cut = {"targets": {"lanes": ["y"], "families": ["mlp"]}}
    assert dm.kin_candidates(cut, by_id) == ["x", "z"]
    assert dm.kin_candidates(cut, by_id, exclude=["x"]) == ["z"]


def test_kinship_cost_is_bounded_on_large_sources():
    big = ("\n".join(f"v{i} = f(v{i - 1}, {i})" for i in range(60_000))).encode()
    started = time.perf_counter()
    a = dm.kin_tokens({"big.py": big})
    b = dm.kin_tokens({"big.py": big.replace(b"f(", b"g(")})
    assert len(a) == dm.MAX_KIN_TOKENS
    dm.similarity(a, b)
    assert time.perf_counter() - started < 5.0
