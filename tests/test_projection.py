"""Seam 2 — pure projections over plain slab data.

`bench.projection` takes the plain dicts the store holds and returns derived
views. These tests build that data by hand. Later tickets append sections
(frontier/spine, as-of-lane, pair diff, Pareto, stratigraphy, cut reach) below,
under a `# --- NN: ... ---` header, and may reuse the builders here.
"""

from __future__ import annotations

from bench import projection as p


# --- builders --------------------------------------------------------------


def lane_rec(lane_id, entry, parents=(), family=None, claim=None, seal=None, wave=None):
    return {"type": "lane", "id": lane_id, "entry_index": entry, "parents": list(parents),
            "family": family, "claim": claim, "wave": wave, "complexity": None,
            "commit": None, "seal": seal, "ts": float(entry)}


def obs_rec(lane_id, index, score=None, kind="eval", slices=None, guards=None):
    return {"type": "observation", "lane_id": lane_id, "obs_index": index, "kind": kind,
            "score": score, "slices": slices or {}, "guards": guards or {}, "meta": {},
            "request_hash": f"{lane_id}-{index}", "ts": 0.0}


def logged(*lanes):
    """`logged(("a", 0.5), ("diag", None), ...)` -> lane_records, one obs each."""
    records = []
    for entry, spec in enumerate(lanes, start=1):
        lane_id, score, *rest = spec
        family = rest[0] if rest else None
        records.append(lane_rec(lane_id, entry, family=family))
        records.append(obs_rec(lane_id, 1, score=score))
    return records


def slab(lane_records, direction="max", budget=None, seals=(), tiers=None, directives=()):
    order = list(tiers or [])
    return {
        "meta": {"slug": "demo", "dir": None, "direction": direction, "epsilon": 0.0,
                 "budget": budget, "guards": [], "contract": None},
        "seals": list(seals),
        "lane_records": lane_records,
        "chapters": [],
        "tickets": [],
        "directives": list(directives),
        "tiers": {"order": order + ["unsorted"], "family_tier": {}},
    }


# --- 01: walking skeleton -------------------------------------------------


def test_fold_lanes_orders_by_entry_index_and_attaches_observations():
    records = [lane_rec("b", 2), lane_rec("a", 1), obs_rec("a", 1, 0.3), obs_rec("b", 1, 0.9),
               obs_rec("a", 2, 0.4)]

    lanes = p.fold_lanes(records)

    assert [lane["id"] for lane in lanes] == ["a", "b"]
    assert [o["score"] for o in lanes[0]["observations"]] == [0.3, 0.4]
    assert "request_hash" not in lanes[0]["observations"][0]


def test_entry_index_counts_every_lane_but_eval_count_only_scored_evals():
    lanes = p.fold_lanes(logged(("a", 0.5), ("autopsy", None), ("b", 0.7), ("diag", None)))

    assert p.entry_count(lanes) == 4
    assert p.eval_count(lanes) == 2
    assert [lane["scored"] for lane in lanes] == [True, False, True, False]


def test_eval_count_counts_scored_lanes_not_observations():
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.5), obs_rec("a", 2, 0.6),
               lane_rec("diag", 2), obs_rec("diag", 1, None),
               lane_rec("late", 3), obs_rec("late", 1, None), obs_rec("late", 2, 0.4)]

    assert p.eval_count(p.fold_lanes(records)) == 2


def test_best_lane_respects_direction_and_breaks_ties_by_earliest_entry():
    lanes = p.fold_lanes(logged(("a", 0.5), ("b", 0.9), ("c", 0.2), ("d", 0.9)))

    assert p.best_lane(lanes, "max")["id"] == "b"
    assert p.best_lane(lanes, "min")["id"] == "c"
    assert p.best_lane(p.fold_lanes(logged(("x", None))), "max") is None


def test_lanes_group_into_declared_tiers_with_emergent_families_in_unsorted():
    lanes = p.fold_lanes(logged(("a", 1, "kernel"), ("b", 2, "new"), ("c", 3), ("d", 4, "baseline")))

    groups = p.group_by_tier(lanes, {"order": ["baseline", "kernel", "unsorted"], "family_tier": {}})

    assert groups == [
        {"name": "baseline", "lane_ids": ["d"], "inbox": False, "families": ["baseline"]},  # 06: + families
        {"name": "kernel", "lane_ids": ["a"], "inbox": False, "families": ["kernel"]},
        {"name": "unsorted", "lane_ids": ["b", "c"], "inbox": True, "families": ["new"]},
    ]


def test_tier_placement_is_display_only_and_never_touches_family():
    lanes = p.fold_lanes(logged(("a", 1, "new")))
    layout = {"order": ["kernel", "unsorted"], "family_tier": {"new": "kernel"}}

    assert p.tier_of(lanes[0], layout) == "kernel"
    assert lanes[0]["family"] == "new"


def test_unsorted_always_comes_last_and_always_exists():
    assert p.tier_order({"order": ["unsorted", "b", "a"]}) == ["b", "a", "unsorted"]
    assert p.tier_order({}) == ["unsorted"]


def test_multiplicity_header_reads_best_evals_steers_seal():
    data = slab(logged(("a", 0.5), ("diag", None), ("b", 0.75)), budget=50,
                seals=[{"seal": 1, "hash": "h", "manifest": [], "started_at_entry": 1}],
                directives=[{"type": "send"}, {"type": "send"}, {"type": "resolve"}])
    lanes = p.fold_lanes(data["lane_records"])

    header = p.multiplicity(data["meta"], data["seals"], lanes, data["directives"])

    assert header["text"] == "best 0.75 · evals 2/50 · 2 steers · seal 1"
    assert (header["eval_count"], header["entry_count"], header["best_lane"]) == (2, 3, "b")


def test_multiplicity_header_for_an_empty_unbudgeted_unsealed_slab():
    data = slab([])

    header = p.multiplicity(data["meta"], data["seals"], [], data["directives"])

    assert header["text"] == "best — · evals 0 · 0 steers · unsealed"


def test_project_slab_assembles_header_tiers_and_lanes():
    view = p.project_slab(slab(logged(("a", 0.5, "kernel"), ("b", None)), tiers=["kernel"], direction="min"))

    assert view["slab"]["direction"] == "min"
    assert [t["name"] for t in view["tiers"]] == ["kernel", "unsorted"]
    assert {lane["id"]: lane["tier"] for lane in view["lanes"]} == {"a": "kernel", "b": "unsorted"}
    assert view["header"]["best"] == 0.5
    assert view["directives"] == []


# --- 03: observations, guards, Frontier & Spine -----------------------------

import pytest  # noqa: E402  (kept inside this section so other sections' headers stay untouched)

GUARDS = [{"name": "partial_r", "op": ">=", "value": 0.15}, {"name": "leak", "op": "==", "value": False}]
OK = {"partial_r": 0.2, "leak": False}


def contract(records, guards=(), epsilon=0.0, direction="max", seals=()):
    data = slab(records, direction=direction, seals=seals)
    data["meta"]["guards"] = list(guards)
    data["meta"]["epsilon"] = epsilon
    return data


def standing(data, exclusions=None):
    lanes = p.fold_lanes(data["lane_records"])
    return p.frontier_and_spine(lanes, data["seals"], data["meta"], exclusions)


def chain(*specs):
    """`chain(("a", 0.5), ("b", 0.7, "a"), ...)` -> records; third item is the primary parent."""
    records = []
    for entry, (lane_id, score, *rest) in enumerate(specs, start=1):
        records.append(lane_rec(lane_id, entry, parents=rest[:1]))
        records.append(obs_rec(lane_id, 1, score=score, guards=dict(OK)))
    return records


def seal(n, start):
    return {"seal": n, "hash": f"h{n}", "manifest": [], "started_at_entry": start}


# aggregation


def test_eval_observations_aggregate_mean_min_max_and_count_for_score_and_each_slice():
    records = [lane_rec("a", 1),
               obs_rec("a", 1, 0.5, slices={"m1": 0.4, "m2": 0.6}),
               obs_rec("a", 2, 0.7, slices={"m1": 0.8}),
               obs_rec("a", 3, 0.6, slices={"m1": 0.6, "m2": 0.9})]

    lane = p.fold_lanes(records)[0]

    score = lane["estimate"]["score"]
    assert score["mean"] == pytest.approx(0.6)
    assert (score["min"], score["max"], score["n_obs"], score["source"]) == (0.5, 0.7, 3, "eval")
    assert lane["score"] == pytest.approx(0.6)
    m1, m2 = lane["estimate"]["slices"]["m1"], lane["estimate"]["slices"]["m2"]
    assert (m1["mean"], m1["min"], m1["max"], m1["n_obs"]) == (pytest.approx(0.6), 0.4, 0.8, 3)
    assert (m2["mean"], m2["min"], m2["max"], m2["n_obs"]) == (pytest.approx(0.75), 0.6, 0.9, 2)
    assert lane["slices"] == {"m1": pytest.approx(0.6), "m2": pytest.approx(0.75)}


def test_missing_slices_stay_missing_and_are_never_imputed_as_zero():
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.5, slices={"m1": 0.4}), obs_rec("a", 2, 0.7)]

    lane = p.fold_lanes(records)[0]

    assert set(lane["estimate"]["slices"]) == {"m1"}
    assert lane["estimate"]["slices"]["m1"]["n_obs"] == 1
    assert lane["slices"] == {"m1": 0.4}


def test_a_recheck_supersedes_the_eval_estimate_and_keeps_the_history():
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.9, slices={"m1": 0.9}), obs_rec("a", 2, 0.8),
               obs_rec("a", 3, 0.6, kind="recheck", slices={"m1": 0.5})]

    lane = p.fold_lanes(records)[0]

    assert lane["score"] == 0.6
    assert lane["estimate"]["score"]["source"] == "recheck"
    assert lane["estimate"]["score"]["n_obs"] == 1
    assert lane["slices"] == {"m1": 0.5}
    assert [o["kind"] for o in lane["observations"]] == ["eval", "eval", "recheck"]


def test_evals_after_a_recheck_join_the_new_basis_and_the_latest_recheck_wins():
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.9), obs_rec("a", 2, 0.5, kind="recheck"),
               obs_rec("a", 3, 0.4, kind="recheck"), obs_rec("a", 4, 0.6)]

    score = p.fold_lanes(records)[0]["estimate"]["score"]

    assert score["mean"] == pytest.approx(0.5)
    assert (score["n_obs"], score["source"], score["obs_indexes"]) == (2, "recheck", [3, 4])


def test_holdout_scores_never_enter_the_primary_estimate():
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.9), obs_rec("a", 2, 0.1, kind="holdout")]

    lane = p.assess_lanes(p.fold_lanes(records), [], [])[0]

    assert lane["score"] == 0.9
    assert lane["holdout"]["score"] == 0.1
    assert lane["holdout"]["n_obs"] == 1


def test_eval_count_still_counts_scored_lanes_not_observations():
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.5), obs_rec("a", 2, 0.6), obs_rec("a", 3, 0.7, kind="recheck"),
               lane_rec("h", 2), obs_rec("h", 1, 0.4, kind="holdout")]

    assert p.eval_count(p.fold_lanes(records)) == 1


# guards


@pytest.mark.parametrize("guard, value, expected", [
    ({"name": "r", "op": ">=", "value": 0.15}, 0.2, "pass"),
    ({"name": "r", "op": ">=", "value": 0.15}, 0.1, "fail"),
    ({"name": "r", "op": "<", "value": 3}, 3, "fail"),
    ({"name": "leak", "op": "==", "value": False}, False, "pass"),
    ({"name": "leak", "op": "==", "value": False}, True, "fail"),
    ({"name": "leak", "op": "!=", "value": True}, False, "pass"),
    ({"name": "r", "op": ">=", "value": 0.15}, True, "fail"),   # bool where a number is due
    ({"name": "leak", "op": "==", "value": False}, 0, "fail"),  # number where a bool is due
    ({"name": "leak", "op": ">=", "value": False}, True, "fail"),
    ({"name": "r", "op": ">=", "value": 0.15}, "pass", "fail"),  # an agent-typed verdict string
    ({"name": "r", "op": ">=", "value": 0.15}, None, "missing"),
])
def test_guard_thresholds_are_checked_deterministically(guard, value, expected):
    assert p.guard_check(guard, value) == expected


def test_a_failing_or_unreported_guard_keeps_a_lane_off_the_frontier():
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.5, guards=OK),
               lane_rec("b", 2), obs_rec("b", 1, 0.9, guards={"partial_r": 0.1, "leak": False}),
               lane_rec("c", 3), obs_rec("c", 1, 0.8, guards={"partial_r": 0.3})]

    result = standing(contract(records, GUARDS))
    lanes = {lane["id"]: lane for lane in result["lanes"]}

    assert result["frontier"] == ["a"]
    assert lanes["b"]["guard_status"] == "fail" and lanes["b"]["ineligible_reasons"] == ["guard_fail"]
    assert lanes["c"]["guard_status"] == "missing" and lanes["c"]["ineligible_reasons"] == ["guard_missing"]
    assert [r["status"] for r in lanes["b"]["guard_results"]] == ["fail", "pass"]


def test_an_agent_typed_verdict_in_meta_is_ignored():
    obs = obs_rec("b", 1, 0.9, guards={"partial_r": 0.1, "leak": False})
    obs["meta"] = {"verdict": "pass", "guards": "all green"}
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.5, guards=OK), lane_rec("b", 2), obs]

    assert standing(contract(records, GUARDS))["leader"] == "a"


def test_a_slab_without_contract_guards_reports_none_and_does_not_block():
    result = standing(contract(logged(("a", 0.5))))

    assert result["lanes"][0]["guard_status"] == "none"
    assert result["leader"] == "a"


def test_a_passing_recheck_clears_an_earlier_failing_eval_guard():
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.5, guards={"partial_r": 0.1, "leak": False}),
               obs_rec("a", 2, 0.5, kind="recheck", guards=OK)]

    assert standing(contract(records, GUARDS))["frontier"] == ["a"]


# frontier: direction, epsilon, ties, unscored


def test_frontier_keeps_lanes_that_improve_by_at_least_epsilon_when_maximising():
    records = chain(("a", 0.50), ("b", 0.503), ("c", 0.52), ("d", 0.51), ("e", 0.60))

    result = standing(contract(records, GUARDS, epsilon=0.01))

    assert result["frontier"] == ["a", "c", "e"]
    assert result["leader"] == "e"


def test_frontier_respects_min_direction_and_epsilon():
    records = chain(("a", 3.0), ("b", 2.99), ("c", 2.5), ("d", 2.6), ("e", 1.0))

    result = standing(contract(records, GUARDS, epsilon=0.1, direction="min"))

    assert result["frontier"] == ["a", "c", "e"]


def test_a_tie_never_improves_even_with_zero_epsilon():
    result = standing(contract(chain(("a", 0.5), ("b", 0.5)), GUARDS))

    assert result["frontier"] == ["a"]


def test_unscored_lanes_are_never_on_the_frontier():
    records = [lane_rec("diag", 1), obs_rec("diag", 1, None, guards=OK),
               lane_rec("a", 2), obs_rec("a", 1, 0.5, guards=OK)]

    result = standing(contract(records, GUARDS))
    diag = next(lane for lane in result["lanes"] if lane["id"] == "diag")

    assert result["frontier"] == ["a"]
    assert diag["ineligible_reasons"] == ["unscored"] and diag["frontier"] is False


# seals


def test_frontier_comparisons_never_cross_a_seal_seam_while_the_spine_may():
    records = chain(("a", 0.5), ("b", 0.9, "a"), ("c", 0.7, "b"), ("d", 0.6, "c"), ("e", 0.65, "d"))
    seals = [seal(1, 1), seal(2, 3)]

    result = standing(contract(records, GUARDS, seals=seals))

    assert result["frontiers"] == [
        {"seal": 1, "lane_ids": ["a", "b"], "leader": "b"},
        {"seal": 2, "lane_ids": ["c"], "leader": "c"},
    ]
    assert result["active_seal"] == 2
    assert result["leader"] == "c"
    assert result["spine"]["lane_ids"] == ["a", "b", "c"]  # ancestry crosses the seam
    assert {lane["id"]: lane["seal_scope"] for lane in result["lanes"]} == {"a": 1, "b": 1, "c": 2, "d": 2, "e": 2}


def test_a_fresh_seal_has_an_empty_frontier_until_lanes_land_under_it():
    result = standing(contract(chain(("a", 0.5)), GUARDS, seals=[seal(1, 1), seal(2, 2)]))

    assert result["active_seal"] == 2
    assert result["leader"] is None
    assert result["spine"]["lane_ids"] == []
    assert result["frontiers"][0]["leader"] == "a"


def test_an_unsealed_slab_is_one_frontier_scope():
    result = standing(contract(chain(("a", 0.5), ("b", 0.6))))

    assert result["active_seal"] is None
    assert result["frontiers"] == [{"seal": None, "lane_ids": ["a", "b"], "leader": "b"}]


# spine


def test_the_spine_follows_primary_parents_and_lists_the_full_declared_closure():
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.5), lane_rec("x", 2), obs_rec("x", 1, 0.4),
               lane_rec("b", 3, parents=["a", "x"]), obs_rec("b", 1, 0.7),
               lane_rec("c", 4, parents=["b", "ghost"]), obs_rec("c", 1, 0.9)]

    trace = p.spine("c", p.fold_lanes(records))

    assert trace["lane_ids"] == ["a", "b", "c"]
    assert trace["closure"] == ["a", "x", "b", "c"]
    assert trace["unknown_parents"] == ["ghost"]


def test_the_spine_stops_at_unlogged_parents_and_survives_cycles():
    records = [lane_rec("a", 1, parents=["b"]), obs_rec("a", 1, 0.5),
               lane_rec("b", 2, parents=["a"]), obs_rec("b", 1, 0.6),
               lane_rec("c", 3, parents=["root"]), obs_rec("c", 1, 0.1)]
    lanes = p.fold_lanes(records)

    assert p.spine("b", lanes)["lane_ids"] == ["a", "b"]
    assert p.spine("c", lanes)["lane_ids"] == ["c"]
    assert p.spine("c", lanes)["unknown_parents"] == ["root"]
    assert p.spine(None, lanes)["lane_ids"] == []


# overturning


def overturn_records():
    """a=0.5, b<-a=0.7, c<-b=0.9, d<-a=0.8, then a holdout on c that leaks."""
    records = chain(("a", 0.5), ("b", 0.7, "a"), ("c", 0.9, "b"), ("d", 0.8, "a"))
    before = len(records)
    records.append(obs_rec("c", 2, 0.85, kind="holdout", guards={"partial_r": 0.3, "leak": True}))
    return records, before


def test_a_failing_holdout_overturns_the_frontier_and_reroutes_the_spine():
    records, before = overturn_records()

    old = standing(contract(records[:before], GUARDS))
    new = standing(contract(records, GUARDS))

    assert old["frontier"] == ["a", "b", "c"] and old["spine"]["lane_ids"] == ["a", "b", "c"]
    assert old["spine"]["overturned_from"] is None
    assert new["frontier"] == ["a", "b", "d"]
    assert new["leader"] == "d"
    assert new["spine"]["lane_ids"] == ["a", "d"]
    assert new["spine"]["overturned_from"] == "c"
    c = next(lane for lane in new["lanes"] if lane["id"] == "c")
    assert c["holdout_failed"] is True and c["overturned"] is True
    assert c["holdout"]["failed_guards"] == ["leak"]
    assert c["ineligible_reasons"] == ["holdout_failed"]
    assert c["score"] == 0.9  # the eval estimate is untouched
    assert [o["kind"] for o in c["observations"]] == ["eval", "holdout"]


def test_as_of_a_prefix_of_the_record_stream_reconstructs_the_old_spine_without_special_casing():
    records, before = overturn_records()

    prefixes = [standing(contract(records[:n], GUARDS))["leader"] for n in range(2, len(records) + 1, 2)]

    assert prefixes == ["a", "b", "c", "c"]  # a, b, c, d logged; then the holdout lands
    assert standing(contract(records, GUARDS))["leader"] == "d"


def test_a_failed_holdout_is_sticky_and_an_unreported_holdout_guard_is_not_a_failure():
    base = chain(("a", 0.5), ("b", 0.7, "a"))
    unreported = base + [obs_rec("b", 2, 0.6, kind="holdout", guards={"partial_r": 0.2})]
    sticky = base + [obs_rec("b", 2, 0.6, kind="holdout", guards={"partial_r": 0.01, "leak": False}),
                     obs_rec("b", 3, 0.7, kind="holdout", guards=OK)]

    assert standing(contract(unreported, GUARDS))["leader"] == "b"
    result = standing(contract(sticky, GUARDS))
    assert result["leader"] == "a"
    b = next(lane for lane in result["lanes"] if lane["id"] == "b")
    assert b["holdout"]["n_obs"] == 2 and b["holdout"]["failed_guards"] == ["partial_r"]


def test_a_holdout_on_a_lane_that_never_led_overturns_nothing():
    records = chain(("a", 0.5), ("b", 0.4, "a"))
    records.append(obs_rec("b", 2, 0.3, kind="holdout", guards={"partial_r": 0.0, "leak": False}))

    result = standing(contract(records, GUARDS))

    assert result["spine"]["overturned_from"] is None
    b = next(lane for lane in result["lanes"] if lane["id"] == "b")
    assert b["holdout_failed"] is True and b["overturned"] is False


# eligibility hook


def test_verdict_stale_seal_and_caller_exclusions_remove_lanes_from_the_frontier():
    lanes = p.fold_lanes(chain(("a", 0.5), ("b", 0.6, "a"), ("c", 0.7, "b"), ("d", 0.8, "c")))
    lanes[1]["verdict"] = "violated"
    lanes[2]["stale_seal"] = True
    data = contract([], GUARDS)

    result = p.frontier_and_spine(lanes, [], data["meta"], exclusions={"d": ["cut_reach"]})
    reasons = {lane["id"]: lane["ineligible_reasons"] for lane in result["lanes"]}

    assert result["frontier"] == ["a"]
    assert reasons == {"a": [], "b": ["violated"], "c": ["stale_seal"], "d": ["cut_reach"]}


def test_frontier_functions_do_not_mutate_their_input():
    lanes = p.fold_lanes(chain(("a", 0.5)))

    p.frontier_and_spine(lanes, [], contract([], GUARDS)["meta"])

    assert "eligible" not in lanes[0] and "frontier" not in lanes[0]


# the assembled view


def test_project_slab_carries_frontier_spine_and_per_lane_flags():
    records, _ = overturn_records()

    view = p.project_slab(contract(records, GUARDS))
    lanes = {lane["id"]: lane for lane in view["lanes"]}

    assert view["frontier"]["lane_ids"] == ["a", "b", "d"]
    assert view["frontier"]["leader"] == "d"
    assert view["frontier"]["seals"] == [{"seal": None, "lane_ids": ["a", "b", "d"], "leader": "d"}]
    assert view["spine"]["lane_ids"] == ["a", "d"] and view["spine"]["overturned_from"] == "c"
    assert (lanes["d"]["frontier"], lanes["d"]["leader"], lanes["d"]["spine"]) == (True, True, True)
    assert (lanes["b"]["frontier"], lanes["b"]["leader"], lanes["b"]["spine"]) == (True, False, False)
    assert lanes["c"]["overturned"] is True
    assert view["header"]["best_lane"] == "d" and view["header"]["best"] == 0.8


def test_as_of_across_a_seal_seam_uses_the_seals_started_by_then():
    """Ticket 07's call: a prefix of `lane_records` plus seals with `started_at_entry <= k`."""
    records = chain(("a", 0.5), ("b", 0.9, "a"), ("c", 0.6, "b"), ("d", 0.7, "c"))
    seals = [seal(1, 1), seal(2, 3)]

    def as_of(k):
        prefix = records[:2 * k]  # chain() writes one lane record and one observation per entry
        return standing(contract(prefix, GUARDS, seals=[s for s in seals if s["started_at_entry"] <= k]))

    assert (as_of(2)["active_seal"], as_of(2)["leader"], as_of(2)["spine"]["lane_ids"]) == (1, "b", ["a", "b"])
    assert (as_of(3)["active_seal"], as_of(3)["leader"], as_of(3)["spine"]["lane_ids"]) == (2, "c", ["a", "b", "c"])
    assert as_of(4)["frontier"] == ["c", "d"]


# --- 02: Seals & Seal Seams -------------------------------------------------


def seal_rec(n, started_at_entry, digest=None, changed=()):
    return {"seal": n, "hash": digest or f"h{n}", "manifest": [{"path": "/p/EVAL.md", "sha256": "0" * 64}],
            "started_at_entry": started_at_entry, "changed": list(changed), "ts": 0.0}


def test_seams_fall_before_the_first_entry_of_every_later_seal():
    seals = [seal_rec(1, 1), seal_rec(2, 4, changed=["/p/eval.py"]), seal_rec(3, 9)]

    assert p.seal_seams(seals) == [
        {"seal": 2, "at_entry": 4, "hash": "h2", "changed": ["/p/eval.py"]},
        {"seal": 3, "at_entry": 9, "hash": "h3", "changed": []},
    ]


def test_a_first_seal_opened_late_draws_a_seam_and_an_unsealed_slab_draws_none():
    assert p.seal_seams([seal_rec(1, 3)])[0]["at_entry"] == 3
    assert p.seal_seams([]) == []


def test_a_lane_is_stale_when_any_observation_was_logged_against_a_drifted_contract():
    clean, drifted = obs_rec("a", 1, score=0.5), obs_rec("a", 2, score=0.9)
    drifted["stale_seal"] = {"seal": 1, "seal_hash": "h1", "changed": ["/p/eval.py"], "missing": []}
    lanes = p.fold_lanes([lane_rec("a", 1, seal=1), clean, drifted, lane_rec("b", 2, seal=1),
                          obs_rec("b", 1, score=0.1)])

    assert [lane["stale_seal"] for lane in lanes] == [True, False]


def test_stale_seal_lanes_stay_off_the_frontier_of_their_seal():
    records = [lane_rec("a", 1, seal=1), obs_rec("a", 1, score=0.5),
               lane_rec("cheat", 2, seal=1), obs_rec("cheat", 1, score=0.99)]
    records[-1]["stale_seal"] = {"seal": 1, "seal_hash": "h1", "changed": ["/p/eval.py"], "missing": []}
    data = slab(records, seals=[seal_rec(1, 1)])

    view = p.project_slab(data)
    lanes = {lane["id"]: lane for lane in view["lanes"]}

    assert view["header"]["best_lane"] == "a"
    assert "stale_seal" in lanes["cheat"]["ineligible_reasons"]
    assert view["frontier"]["lane_ids"] == ["a"]


def test_ancestry_may_cross_a_seam_but_each_seal_keeps_its_own_frontier():
    records = [lane_rec("old", 1, seal=1), obs_rec("old", 1, score=0.9),
               lane_rec("new", 2, parents=["old"], seal=2), obs_rec("new", 1, score=0.4)]
    view = p.project_slab(slab(records, seals=[seal_rec(1, 1), seal_rec(2, 2)]))

    assert {f["seal"]: f["leader"] for f in view["frontier"]["seals"]} == {1: "old", 2: "new"}
    assert view["header"]["best"] == 0.4
    assert view["spine"]["lane_ids"] == ["old", "new"]  # the Spine follows ancestry across the seam
    assert view["seams"] == [{"seal": 2, "at_entry": 2, "hash": "h2", "changed": []}]


def test_the_projected_contract_is_the_active_seals_manifest():
    seals = [seal_rec(1, 1), seal_rec(2, 3)]
    meta = {"contract": {"manifest": [{"path": "/old", "sha256": "1" * 64}]}}

    assert p.current_contract(meta, seals) == {"manifest": seals[1]["manifest"], "seal": 2, "hash": "h2"}
    assert p.current_contract({"contract": None}, []) is None


# --- 04: snapshotted sources, derived Complexity, unified diffs -------------

import zlib as _zlib


def src_desc(name, role="src"):
    return {"role": role, "name": name, "sha256": "0" * 64, "size": 1, "media_type": "text/plain"}


def test_zlib_bytes_compresses_sources_concatenated_in_name_order():
    sources = {"b.py": b"second\n", "a.py": b"first\n"}

    assert p.concat_sources(sources) == b"first\nsecond\n"
    assert p.zlib_bytes(sources) == len(_zlib.compress(b"first\nsecond\n", 9))
    # Insertion order never matters, and names are not part of the measure.
    assert p.zlib_bytes(dict(reversed(list(sources.items())))) == p.zlib_bytes(sources)
    assert p.zlib_bytes({"x.py": b"first\n", "y.py": b"second\n"}) == p.zlib_bytes(sources)


def test_diff_lines_counts_added_and_removed_non_blank_lines():
    parent = {"m.py": b"a = 1\nb = 2\n\nc = 3\n"}
    child = {"m.py": b"a = 1\nb = 20\n\n\n\nd = 4\nc = 3\n"}

    derived = p.derive_complexity(child, parent, {"parent": "p", "status": "ok"})

    # removed `b = 2`; added `b = 20`, `d = 4` (the two new blank lines do not count)
    assert (derived["diff_added"], derived["diff_removed"], derived["diff_lines"]) == (2, 1, 3)
    assert derived["src_files"] == 1 and derived["src_bytes"] == len(child["m.py"])
    assert derived["diff_basis"] == {"parent": "p", "status": "ok"}


def test_lines_that_look_like_diff_headers_are_counted_as_content():
    diff = p.unified_src_diff({"m.lua": b"-- comment\nx\n"}, {"m.lua": b"++i\nx\n"})

    assert (diff["added"], diff["removed"]) == (1, 1)
    assert "--- comment" in diff["text"] and "+++i" in diff["text"]


def test_multi_file_snapshots_match_files_by_name():
    old = {"keep.py": b"same\n", "gone.py": b"x\n\ny\n", "edit.py": b"1\n"}
    new = {"keep.py": b"same\n", "edit.py": b"2\n", "new/mod.py": b"q\nr\n"}

    diff = p.unified_src_diff(old, new, "par", "kid")

    files = {f["name"]: (f["status"], f["added"], f["removed"]) for f in diff["files"]}
    assert files == {"edit.py": ("modified", 1, 1), "gone.py": ("removed", 0, 2),
                     "keep.py": ("unchanged", 0, 0), "new/mod.py": ("added", 2, 0)}
    assert diff["diff_lines"] == 6
    assert [f["name"] for f in diff["files"]] == sorted(files)
    assert "--- par/edit.py\n+++ kid/edit.py\n" in diff["text"]
    assert "--- /dev/null\n+++ kid/new/mod.py\n" in diff["text"]
    assert "--- par/gone.py\n+++ /dev/null\n" in diff["text"]
    assert "keep.py" not in diff["text"]


def test_line_ending_changes_are_not_changed_lines():
    diff = p.unified_src_diff({"m.py": b"a\r\nb\r\n"}, {"m.py": b"a\nb\n"})

    assert diff["diff_lines"] == 0
    assert diff["files"][0]["status"] == "unchanged"
    assert diff["text"] == ""


def test_binary_sources_are_stored_and_compressed_but_never_line_diffed():
    old = {"w.bin": b"\x00\x01\x02", "m.py": b"a\n"}
    new = {"w.bin": b"\x00\x01\x03", "m.py": b"b\n", "img.dat": b"\xff\xfe\xfa"}

    diff = p.unified_src_diff(old, new)

    files = {f["name"]: f for f in diff["files"]}
    assert files["w.bin"]["binary"] is True and files["w.bin"]["status"] == "modified"
    assert files["img.dat"]["binary"] is True and files["img.dat"]["status"] == "added"
    assert diff["diff_lines"] == 2  # only the text file's lines count
    assert "Binary file w.bin modified" in diff["text"]
    assert p.derive_complexity(new)["zlib_bytes"] == p.zlib_bytes(new)


def test_a_missing_snapshot_on_either_side_is_no_diff_rather_than_everything_changed():
    assert p.unified_src_diff(None, {"m.py": b"a\n"}) == {
        "status": "old_has_no_src", "text": "", "files": [], "added": 0, "removed": 0, "diff_lines": None}
    assert p.unified_src_diff({"m.py": b"a\n"}, None)["status"] == "new_has_no_src"


def test_the_diff_basis_is_the_primary_parents_snapshot_with_named_edge_cases():
    records = {
        "root": {**lane_rec("root", 1), "artifacts": [src_desc("m.py")]},
        "bare": lane_rec("bare", 2),
        "figonly": {**lane_rec("figonly", 3), "artifacts": [src_desc("f.svg", role="fig")]},
    }

    assert p.primary_parent_basis([], records) == {"parent": None, "status": "no_parent"}
    assert p.primary_parent_basis(["root", "bare"], records) == {"parent": "root", "status": "ok"}
    # Only the *first* declared parent is the basis, even if a later one has a snapshot.
    assert p.primary_parent_basis(["bare", "root"], records) == {"parent": "bare", "status": "parent_has_no_src"}
    assert p.primary_parent_basis(["figonly"], records)["status"] == "parent_has_no_src"
    assert p.primary_parent_basis(["ghost"], records) == {"parent": "ghost", "status": "parent_not_logged"}


def test_derived_complexity_without_a_parent_snapshot_has_zlib_bytes_but_no_diff_lines():
    for status in ("no_parent", "parent_not_logged", "parent_has_no_src"):
        derived = p.derive_complexity({"m.py": b"a\n"}, None, {"parent": "x", "status": status})
        assert derived["zlib_bytes"] > 0
        assert derived["diff_lines"] is None and derived["diff_added"] is None
        assert derived["diff_basis"]["status"] == status


def test_a_parent_in_an_earlier_seal_is_still_the_diff_basis():
    records = [{**lane_rec("p", 1, seal=1), "artifacts": [src_desc("m.py")]},
               obs_rec("p", 1, 0.5),
               lane_rec("c", 2, parents=["p"], seal=2), obs_rec("c", 1, 0.6)]
    seals = [seal(1, 1), seal(2, 2)]
    by_id = {r["id"]: r for r in records if r["type"] == "lane"}

    assert p.primary_parent_basis(["p"], by_id) == {"parent": "p", "status": "ok"}
    # ...while the Frontier still never compares across the seam.
    lanes = p.frontier_and_spine(p.fold_lanes(records), seals, {"direction": "max"})["lanes"]
    assert {lane["id"]: lane["seal_scope"] for lane in lanes} == {"p": 1, "c": 2}


def test_the_ui_projection_carries_artifacts_and_complexity_but_never_bytes():
    derived = p.derive_complexity({"m.py": b"a\n"}, {"m.py": b"b\n"}, {"parent": "p", "status": "ok"})
    records = [{**lane_rec("p", 1), "artifacts": [src_desc("m.py")]}, obs_rec("p", 1, 0.5),
               {**lane_rec("c", 2, parents=["p"]), "artifacts": [src_desc("m.py"), src_desc("f.png", "fig")],
                "derived_complexity": derived}, obs_rec("c", 1, 0.6),
               {**lane_rec("e", 3), "complexity": 12.0}, obs_rec("e", 1, 0.1),
               lane_rec("old", 4), obs_rec("old", 1, 0.2)]

    lanes = {lane["id"]: lane for lane in p.project_slab(slab(records))["lanes"]}

    assert lanes["c"]["derived_complexity"]["diff_lines"] == 2
    assert lanes["c"]["complexity_view"] == {"source": "derived", "value": derived["zlib_bytes"],
                                             "zlib_bytes": derived["zlib_bytes"], "diff_lines": 2,
                                             "diff_parent": "p"}
    assert [a["role"] for a in lanes["c"]["artifacts"]] == ["src", "fig"]
    assert lanes["e"]["complexity_view"]["source"] == "logged" and lanes["e"]["complexity_view"]["value"] == 12.0
    # A lane logged before ticket 04 still projects cleanly.
    assert lanes["old"]["artifacts"] == [] and lanes["old"]["derived_complexity"] is None
    assert lanes["old"]["complexity_view"]["source"] is None
    assert "data" not in str(lanes["c"]["artifacts"])


# --- 05: ancestry as declared (import & tail) --------------------------------


def test_ancestry_keeps_a_declared_root_apart_from_unknown_ancestry():
    records = [{**lane_rec("B0", 1), "declared_root": True}, obs_rec("B0", 1, 0.1),
               lane_rec("X", 2), obs_rec("X", 1, 0.2),                        # no parents, no declaration
               lane_rec("F1", 3, parents=["B0"]), obs_rec("F1", 1, 0.3),
               lane_rec("F2", 4, parents=["F1", "gone"]), obs_rec("F2", 1, 0.4)]

    lanes = {lane["id"]: lane for lane in p.project_slab(slab(records))["lanes"]}

    assert [lanes[i]["ancestry"] for i in ("B0", "X", "F1", "F2")] == ["root", "orphan", "declared", "unknown_parent"]
    assert lanes["B0"]["declared_root"] is True and lanes["X"]["declared_root"] is False
    assert lanes["F2"]["parents"] == ["F1", "gone"]  # an unknown parent is kept, never dropped
    assert lanes["F2"]["unknown_parents"] == ["gone"] and lanes["F1"]["unknown_parents"] == []


def test_ancestry_is_lane_local_and_a_parent_logged_later_counts_as_known():
    assert p.ancestry({"parents": ["a"]}, {"a"}) == "declared"
    assert p.ancestry({"parents": ["a"]}, set()) == "unknown_parent"
    assert p.ancestry({"parents": [], "declared_root": True}, set()) == "root"
    assert p.ancestry({"parents": []}, set()) == "orphan"


# --- cross-Seal observations -------------------------------------------------
#
# A lane belongs to the Seal open at its entry (`seal_scope`). An Observation
# logged under any other Seal is kept in its history, marked `cross_seal`, and
# never enters its estimate, guards or holdout judgement.


def obs_under(seal_n, lane_id, index, score=None, kind="eval", slices=None, guards=None):
    return {**obs_rec(lane_id, index, score, kind, slices, guards), "seal": seal_n}


def relogged_after_reseal(*later):
    """Lane `a` logged under Seal 1 (entry 1); Seal 2 opens at entry 2; `later` re-logs it."""
    records = [lane_rec("a", 1, seal=1), obs_under(1, "a", 1, 0.5, slices={"m1": 0.5}, guards=dict(OK))]
    return contract(records + list(later), GUARDS, seals=[seal(1, 1), seal(2, 2)])


def test_a_cross_seal_observation_stays_in_history_but_never_enters_the_estimate():
    data = relogged_after_reseal(obs_under(2, "a", 2, 0.9, slices={"m1": 0.9, "m2": 0.3}, guards=dict(OK)))

    view = p.project_slab(data)
    lane = view["lanes"][0]

    assert [o["obs_index"] for o in lane["observations"]] == [1, 2]
    assert [o["cross_seal"] for o in lane["observations"]] == [False, True]
    assert lane["cross_seal_count"] == 1
    assert lane["seal_scope"] == 1
    assert lane["score"] == 0.5 and lane["estimate"]["score"]["n_obs"] == 1
    assert lane["estimate"]["score"]["obs_indexes"] == [1]
    assert lane["slices"] == {"m1": 0.5}  # a slice reported only cross-Seal is absent
    assert view["frontier"]["seals"][0] == {"seal": 1, "lane_ids": ["a"], "leader": "a"}
    # Seal 2 holds no lane yet: the cross-Seal 0.9 does not make `a` its best.
    assert view["header"]["best"] is None and view["header"]["eval_count"] == 1


def test_a_cross_seal_recheck_does_not_supersede_the_estimate():
    lane = standing(relogged_after_reseal(obs_under(2, "a", 2, 0.1, kind="recheck", guards=dict(OK))))["lanes"][0]

    assert lane["score"] == 0.5
    assert lane["estimate"]["score"]["source"] == "eval"


def test_cross_seal_guard_failures_and_holdouts_judge_nothing():
    bad = {"partial_r": 0.01, "leak": True}
    result = standing(relogged_after_reseal(obs_under(2, "a", 2, 0.9, guards=bad),
                                            obs_under(2, "a", 3, 0.2, kind="holdout", guards=bad)))
    lane = result["lanes"][0]

    assert lane["guard_status"] == "pass" and lane["guards"] == OK
    assert all(r["n_obs"] == 1 for r in lane["guard_results"])
    assert lane["holdout"]["n_obs"] == 0 and not lane["holdout_failed"]
    assert not lane["overturned"]
    assert result["frontiers"][0]["leader"] == "a"
    assert lane["cross_seal_count"] == 2


def test_a_lane_whose_only_scored_observations_are_cross_seal_is_unscored_in_its_own_seal():
    records = [lane_rec("diag", 1, seal=1), obs_under(1, "diag", 1, None),
               lane_rec("b", 2, seal=2), obs_under(2, "b", 1, 0.4, guards=dict(OK)),
               obs_under(2, "diag", 2, 0.9, guards=dict(OK))]
    data = contract(records, GUARDS, seals=[seal(1, 1), seal(2, 2)])

    result = standing(data)
    lanes = {lane["id"]: lane for lane in result["lanes"]}

    assert lanes["diag"]["score"] is None and lanes["diag"]["scored"] is False
    assert "unscored" in lanes["diag"]["ineligible_reasons"]
    assert [f["lane_ids"] for f in result["frontiers"]] == [[], ["b"]]  # neither Seal's Frontier
    # Every look is counted: the cross-Seal eval still ran, so eval_count keeps it.
    assert p.eval_count(p.fold_lanes(records)) == 2


def test_a_cross_seal_eval_on_an_already_scored_lane_adds_no_eval_count():
    before = relogged_after_reseal()
    after = relogged_after_reseal(obs_under(2, "a", 2, 0.9, guards=dict(OK)))

    assert p.eval_count(p.fold_lanes(before["lane_records"])) == 1
    assert p.eval_count(p.fold_lanes(after["lane_records"])) == 1


def test_an_unsealed_lane_relogged_after_a_first_seal_opens_is_cross_seal():
    records = [lane_rec("early", 1, seal=None), obs_under(None, "early", 1, 0.3),
               obs_under(1, "early", 2, 0.9)]

    lane = standing(contract(records, seals=[seal(1, 2)]))["lanes"][0]

    assert lane["seal_scope"] is None
    assert [o["cross_seal"] for o in lane["observations"]] == [False, True]
    assert lane["score"] == 0.3


def test_an_observation_without_a_seal_field_belongs_to_its_lanes_own_seal():
    legacy = obs_rec("a", 2, 0.7)  # logged before ticket 02: no `seal` key
    lane = standing(relogged_after_reseal(legacy))["lanes"][0]

    assert lane["observations"][1]["cross_seal"] is False
    assert lane["score"] == 0.6 and lane["cross_seal_count"] == 0


def test_folding_without_seal_boundaries_scopes_to_the_lanes_logged_seal():
    data = relogged_after_reseal(obs_under(2, "a", 2, 0.9))

    lane = p.fold_lanes(data["lane_records"])[0]

    assert lane["score"] == 0.5 and lane["cross_seal_count"] == 1


def test_cross_seal_marking_does_not_mutate_the_input_and_replays_over_a_prefix():
    records = relogged_after_reseal(obs_under(2, "a", 2, 0.9))["lane_records"]
    lanes = p.fold_lanes(records)
    snapshot = [dict(o) for o in lanes[0]["observations"]]

    p.frontier_and_spine(lanes, [seal(1, 1), seal(2, 2)], {"direction": "max"})

    assert lanes[0]["observations"] == snapshot
    prefix = p.frontier_and_spine(p.fold_lanes(records[:2]), [seal(1, 1)], {"direction": "max"})
    assert prefix["lanes"][0]["score"] == 0.5 and prefix["lanes"][0]["cross_seal_count"] == 0


def test_a_single_file_snapshot_renamed_between_lanes_is_paired_and_diffed():
    diff = p.unified_src_diff({"cand_k1.py": b"a\nb\n"}, {"cand_k2.py": b"a\nc\n"}, "k1", "k2")

    assert diff["files"] == [{"name": "cand_k2.py", "old_name": "cand_k1.py", "status": "renamed",
                              "added": 1, "removed": 1}]
    assert diff["text"].startswith("--- k1/cand_k1.py\n+++ k2/cand_k2.py\n@@")
    same = p.unified_src_diff({"x.py": b"a\n"}, {"y.py": b"a\n"})
    assert same["diff_lines"] == 0 and same["files"][0]["status"] == "renamed"
    # With more than one file on either side, files pair by name only.
    multi = p.unified_src_diff({"x.py": b"a\n"}, {"y.py": b"a\n", "z.py": b"b\n"})
    assert {f["name"]: f["status"] for f in multi["files"]} == {"x.py": "removed", "y.py": "added", "z.py": "added"}


# --- 06: Waves, permanent addresses, Budget, score scales, Tiers ------------
#
# Rule 6, "nothing moves once drawn", is tested as one property: every address
# (Wave segment, slot, eval ordinal, Budget line) computed over any prefix of
# the record stream equals the one computed over the whole stream.

from bench import tiers as t  # noqa: E402


def addresses(records, chapters=()):
    """`{lane_id: (segment index, segment key, slot)}` and the eval ordinals."""
    lanes = p.fold_lanes(records)
    timeline = p.eval_timeline(records)
    segments = p.wave_segments(lanes, timeline, chapters)
    placed = {lane_id: (s["index"], s["key"], slot) for s in segments for slot, lane_id in enumerate(s["lane_ids"])}
    return placed, timeline["ordinal"]


def assert_prefix_stable(records, chapters=()):
    full, full_ordinals = addresses(records, chapters)
    for k in range(len(records) + 1):
        placed, ordinals = addresses(records[:k], chapters)
        assert {i: full[i] for i in placed} == placed, f"an address moved at record {k}"
        assert {i: full_ordinals[i] for i in ordinals} == ordinals, f"an eval ordinal moved at record {k}"


def waved(*specs, seal=None):
    """`waved(("a", 0.5, 1), ("b", None, None), ...)`: id, score, wave -> records."""
    records = []
    for entry, (lane_id, score, wave) in enumerate(specs, start=1):
        records.append(lane_rec(lane_id, entry, wave=wave, seal=seal))
        records.append(obs_rec(lane_id, 1, score=score))
    return records


def segs(records, chapters=()):
    lanes = p.fold_lanes(records)
    return [(s["label"], s["lane_ids"], s["continued"])
            for s in p.wave_segments(lanes, p.eval_timeline(records), chapters)]


# eval ordinals


def test_evals_are_counted_in_record_order_so_a_late_score_never_renumbers_anyone():
    records = waved(("a", 0.1, None), ("diag", None, None), ("b", 0.2, None))
    records.append(obs_rec("diag", 2, score=0.3))  # the diagnostic lane is scored later

    timeline = p.eval_timeline(records)

    assert timeline["ordinal"] == {"a": 1, "b": 2, "diag": 3}
    assert timeline["evals_before"] == {"a": 0, "diag": 1, "b": 1}
    assert max(timeline["ordinal"].values()) == p.eval_count(p.fold_lanes(records))
    assert timeline["after_entry"] == [1, 3, 3]  # eval 3 landed when entry 3 was the latest


def test_recheck_holdout_and_unscored_observations_are_not_evals():
    records = waved(("a", None, None))
    records.append(obs_rec("a", 2, score=0.9, kind="holdout"))
    records.append(obs_rec("a", 3, score=0.9, kind="recheck"))

    assert p.eval_timeline(records)["ordinal"] == {}


# Wave segments


def test_explicit_waves_become_one_segment_each_in_arrival_order():
    records = waved(("a", 0.1, 1), ("b", 0.2, 1), ("c", 0.3, 2), ("d", 0.4, 3))

    assert segs(records) == [("W1", ["a", "b"], False), ("W2", ["c"], False), ("W3", ["d"], False)]


def test_without_waves_lanes_fall_into_chunks_of_ten_evals_and_unscored_lanes_take_no_eval():
    specs = [(f"s{i}", 0.1 * i, None) for i in range(1, 11)]          # evals 1-10
    specs[3:3] = [("diag1", None, None)]                               # an unscored lane mid-chunk
    specs += [("diag2", None, None)] + [(f"t{i}", 0.5, None) for i in range(1, 4)]

    out = segs(waved(*specs))

    assert out == [
        ("e1–10", ["s1", "s2", "s3", "diag1", "s4", "s5", "s6", "s7", "s8", "s9", "s10"], False),
        ("e11–20", ["diag2", "t1", "t2", "t3"], False),  # after 10 evals, the next chunk is open
    ]


def test_a_lane_without_a_wave_joins_the_wave_in_progress_and_chunks_apply_only_before_any_wave():
    records = waved(("pre1", 0.1, None), ("pre2", None, None), ("a", 0.2, 1), ("diag", None, None),
                    ("b", 0.3, 2), ("c", 0.4, None))

    out = segs(records)
    seg = p.wave_segments(p.fold_lanes(records), p.eval_timeline(records))

    assert out == [("e1–10", ["pre1", "pre2"], False), ("W1", ["a", "diag"], False), ("W2", ["b", "c"], False)]
    assert seg[1]["inherited_ids"] == ["diag"] and seg[2]["inherited_ids"] == ["c"]


def test_a_chapter_stamped_mid_wave_ends_the_inheritance_of_wave_less_lanes():
    records = waved(("a", 0.2, 1), ("diag", None, None), ("b", 0.3, None), ("c", 0.4, 2))

    assert segs(records, chapters=[3]) == [("W1", ["a", "diag"], False), ("Ch1", ["b"], False), ("W2", ["c"], False)]
    assert_prefix_stable(records, chapters=[3])


def test_a_late_lane_for_a_closed_wave_opens_a_continuation_segment_at_the_right_edge():
    records = waved(("a", 0.1, 1), ("b", 0.2, 2), ("late", 0.3, 1), ("c", 0.4, 2))

    assert segs(records) == [("W1", ["a"], False), ("W2", ["b"], False), ("W1", ["late"], True),
                             ("W2", ["c"], True)]
    assert_prefix_stable(records)


def test_lanes_arriving_out_of_wave_order_keep_their_arrival_order():
    records = waved(("x", 0.1, 3), ("y", 0.2, 1), ("z", 0.3, 2))

    assert [label for label, _, _ in segs(records)] == ["W3", "W1", "W2"]


def test_a_wave_spanning_a_seal_seam_splits_into_one_segment_per_seal():
    records = waved(("a", 0.1, 1), ("b", 0.2, 1))
    records += [lane_rec("c", 3, wave=1, seal=2), obs_rec("c", 1, 0.3), lane_rec("d", 4, wave=1, seal=2),
                obs_rec("d", 1, 0.4)]
    for rec in records[:4]:
        if rec["type"] == "lane":
            rec["seal"] = 1

    lanes = p.fold_lanes(records)
    out = p.wave_segments(lanes, p.eval_timeline(records))

    assert [(s["label"], s["seal"], s["lane_ids"], s["continued"]) for s in out] == [
        ("W1", 1, ["a", "b"], False), ("W1", 2, ["c", "d"], True)]


def test_the_seal_scope_wins_over_the_logged_seal_when_lanes_are_assessed():
    seals = [{"seal": 1, "started_at_entry": 1, "hash": "h1"}, {"seal": 2, "started_at_entry": 2, "hash": "h2"}]
    lanes = p.assess_lanes(p.fold_lanes(waved(("a", 0.1, 1), ("b", 0.2, 1))), seals, [])

    assert [s["seal"] for s in p.wave_segments(lanes)] == [1, 2]


def test_chapters_bucket_wave_less_lanes_from_their_first_entry_on_and_never_regroup_earlier_lanes():
    records = waved(*[(f"a{i}", 0.1, None) for i in range(1, 13)], ("b1", 0.2, None), ("b2", None, None),
                    ("c1", 0.3, None))
    chapters = [13, 15]  # chapters stamped before entries 13 and 15

    assert segs(records, chapters) == [
        ("e1–10", [f"a{i}" for i in range(1, 11)], False),
        ("e11–20", ["a11", "a12"], False),
        ("Ch1", ["b1", "b2"], False),
        ("Ch2", ["c1"], False),
    ]
    assert p.chapter_starts([{"at_entry": 15}, {"at_entry": 13}, {"at_entry": 9, "wave": 2}, {}]) == [13, 15]


def test_every_address_is_fixed_when_first_drawn_over_every_prefix_of_a_messy_stream():
    records = []
    entry = 0

    def lane(lane_id, score, wave=None, seal=None):
        nonlocal entry
        entry += 1
        records.append(lane_rec(lane_id, entry, wave=wave, seal=seal))
        records.append(obs_rec(lane_id, 1, score=score))

    for i in range(9):
        lane(f"c{i}", 0.1 * i)
    lane("diag", None)
    lane("c9", 0.5)
    lane("c10", 0.6)
    records.append(obs_rec("diag", 2, score=0.7))  # scored late: must not shift chunk c10 sits in
    lane("w1a", 0.2, wave=1)
    lane("nowave", None)
    lane("w2a", 0.3, wave=2)
    lane("w1late", 0.4, wave=1)
    lane("w2b", 0.5, wave=2, seal=2)  # the Seal changed: a new segment of W2

    assert_prefix_stable(records)
    assert_prefix_stable(records, chapters=[14])


def test_the_real_shape_of_an_imported_ledger_is_prefix_stable():
    # 29 waves of 4-14 lanes in file order, like the VMHvl ledger, plus late re-runs.
    records, entry = [], 0
    for wave in range(1, 30):
        for j in range(4 + wave % 11):
            entry += 1
            records.append(lane_rec(f"w{wave}_{j}", entry, wave=wave))
            records.append(obs_rec(f"w{wave}_{j}", 1, score=None if j == 0 and wave < 3 else 0.01 * entry))
    records.append(obs_rec("w1_0", 2, score=0.5))

    assert_prefix_stable(records)
    assert len(segs(records)) == 29


# segment stats (one overview column)


def test_segment_stats_report_best_eligible_score_ranges_counts_and_violation_pips():
    lanes = [
        {"id": "a", "entry_index": 1, "score": 0.5, "eligible": True, "slices": {"s1": 0.2, "s2": 0.8}},
        {"id": "b", "entry_index": 2, "score": 0.9, "eligible": False, "ineligible_reasons": ["guard_fail"],
         "slices": {"s1": -0.4}},
        {"id": "c", "entry_index": 3, "score": 0.6, "eligible": True, "frontier": True, "slices": {}},
        {"id": "d", "entry_index": 4, "score": None, "eligible": False, "ineligible_reasons": ["unscored"]},
    ]

    stats = p.segment_stats(lanes, "max")

    assert (stats["best"], stats["best_lane"]) == (0.6, "c")  # b is higher but off the Frontier
    assert stats["score_range"] == {"min": 0.5, "max": 0.9}
    assert stats["slice_spread"] == {"min": -0.4, "max": 0.8}
    assert stats["by_slice"] == {"s1": {"min": -0.4, "max": 0.2}, "s2": {"min": 0.8, "max": 0.8}}
    assert (stats["lane_count"], stats["scored_count"]) == (4, 3)
    assert stats["violations"] == [{"lane_id": "b", "reasons": ["guard_fail"]}]  # unscored is no violation
    assert stats["frontier_ids"] == ["c"]
    assert p.segment_stats(lanes, "min")["best_lane"] == "a"


# Budget


def test_budget_overflow_counts_evals_not_entries():
    records = waved(("a", 0.1, None), ("diag", None, None), ("b", 0.2, None), ("c", 0.3, None),
                    ("diag2", None, None), ("d", 0.4, None))

    acct = p.budget_accounting(p.eval_timeline(records), 3)

    assert acct["reached"] is True
    assert acct["line_after_entry"] == 4         # eval 3 (c) landed with entry 4 the latest
    assert (acct["within"], acct["over"], acct["remaining"]) == (3, 1, 0)
    assert acct["over_lane_ids"] == ["d"]         # diag2 sits past the line but consumes nothing
    assert acct["markers"] == []


def test_budget_not_yet_reached_and_an_old_lane_scored_late_is_over_budget_where_it_stands():
    records = waved(("diag", None, None), ("a", 0.1, None), ("b", 0.2, None))
    under = p.budget_accounting(p.eval_timeline(records), 3)
    records.append(obs_rec("diag", 2, score=0.5))
    records += [lane_rec("c", 4), obs_rec("c", 1, 0.3)]
    over = p.budget_accounting(p.eval_timeline(records), 2)

    assert (under["reached"], under["line_after_entry"], under["remaining"]) == (False, None, 1)
    assert over["line_after_entry"] == 3
    assert over["over_lane_ids"] == ["diag", "c"]  # by ordinal: diag's 3rd eval, then c's 4th


def test_unbudgeted_slabs_get_a_soft_marker_after_every_hundred_evals():
    specs = [(f"l{i}", 0.1, None) for i in range(1, 251)]
    specs[50:50] = [("diag", None, None)]

    acct = p.budget_accounting(p.eval_timeline(waved(*specs)), None)

    assert acct["budget"] is None and acct["eval_count"] == 250
    assert acct["markers"] == [{"evals": 100, "after_entry": 101}, {"evals": 200, "after_entry": 201}]


def test_the_budget_line_never_moves_as_lanes_append():
    records = waved(*[(f"l{i}", 0.1, None) for i in range(1, 8)])
    full = p.budget_accounting(p.eval_timeline(records), 4)["line_after_entry"]

    for k in range(len(records) + 1):
        line = p.budget_accounting(p.eval_timeline(records[:k]), 4)["line_after_entry"]
        assert line in (None, full)


# score scales


def test_each_seal_gets_its_own_nice_score_scale_over_scores_and_slices():
    records = waved(("a", 0.31, None), ("b", 0.72, None), seal=1)
    records[1]["slices"] = {"s1": -0.12}
    records += [lane_rec("c", 3, seal=2), obs_rec("c", 1, score=12.0)]

    scales = {s["seal"]: s for s in p.score_scales(p.fold_lanes(records))}

    assert (scales[1]["lo"], scales[1]["hi"], scales[1]["step"]) == (-0.15, 0.75, 0.05)
    assert (scales[1]["min"], scales[1]["max"]) == (-0.12, 0.72)
    assert scales[2]["lo"] <= 12.0 < scales[2]["hi"]


def test_a_seal_scale_only_ever_widens_as_observations_append():
    import random

    rng = random.Random(6)
    records = []
    for entry in range(1, 80):
        records.append(lane_rec(f"l{entry}", entry))
        records.append(obs_rec(f"l{entry}", 1, score=rng.uniform(-1, 1) * entry ** 0.5,
                               slices={"s": rng.uniform(-2, 2)}))
    previous = None
    for k in range(1, len(records) + 1):
        scales = p.score_scales(p.fold_lanes(records[:k]))
        if not scales:
            continue
        lo, hi = scales[0]["lo"], scales[0]["hi"]
        if previous:
            assert lo <= previous[0] and hi >= previous[1]
        previous = (lo, hi)


# Tiers: display only


def doc():
    return {"order": ["baseline", "kernel", "unsorted"], "family_tier": {}}


def test_the_older_tiers_json_shape_reads_as_tiers_holding_family_sets():
    layout = t.normalize({"order": ["kernel", "unsorted"], "family_tier": {"new": "kernel", "ghost": "gone"}})

    assert layout == {"version": 2, "rev": 0, "tiers": [{"name": "kernel", "families": ["kernel", "new"]}]}
    assert t.normalize(layout) == layout
    assert t.normalize({}) == {"version": 2, "rev": 0, "tiers": []}


def test_promote_moves_an_inbox_family_into_a_new_or_existing_tier():
    layout = t.normalize(doc())

    new = t.apply_op(layout, {"op": "promote", "family": "rbf"}, logged_families={"rbf", "poly"})
    into = t.apply_op(new, {"op": "promote", "family": "poly", "into": "kernel"}, logged_families={"rbf", "poly"})

    assert [x["name"] for x in new["tiers"]] == ["baseline", "kernel", "rbf"] and new["rev"] == 1
    assert into["tiers"][1] == {"name": "kernel", "families": ["kernel", "poly"]} and into["rev"] == 2
    assert layout["tiers"][1]["families"] == ["kernel"]  # the input is untouched


def test_merge_split_reorder_rename_assign_and_dissolve():
    layout = t.normalize({"version": 2, "tiers": [{"name": "a", "families": ["f1", "f2"]},
                                                 {"name": "b", "families": ["f3"]},
                                                 {"name": "c", "families": ["f4"]}]})

    upward = t.apply_op(layout, {"op": "merge", "tiers": ["b", "a"]})  # lands where b stood
    assert upward["tiers"] == [{"name": "b", "families": ["f3", "f1", "f2"]}, {"name": "c", "families": ["f4"]}]
    merged = t.apply_op(layout, {"op": "merge", "tiers": ["c", "a"], "name": "ac"})
    assert merged["tiers"] == [{"name": "b", "families": ["f3"]}, {"name": "ac", "families": ["f4", "f1", "f2"]}]
    split = t.apply_op(merged, {"op": "split", "tier": "ac", "families": ["f1"], "name": "one"})
    assert [x["name"] for x in split["tiers"]] == ["b", "ac", "one"]
    assert t.families_of(split, "one") == ["f1"] and t.families_of(split, "ac") == ["f2", "f4"]
    reordered = t.apply_op(split, {"op": "reorder", "order": ["one", "b", "ac", "unsorted"]})
    assert t.names(reordered) == ["one", "b", "ac", "unsorted"]
    renamed = t.apply_op(reordered, {"op": "rename", "tier": "one", "name": "solo"})
    assert t.families_of(renamed, "solo") == ["f1"]
    assigned = t.apply_op(renamed, {"op": "assign", "family": "f2", "tier": "solo"})
    assert t.families_of(assigned, "solo") == ["f1", "f2"] and t.families_of(assigned, "ac") == ["f4"]
    back = t.apply_op(assigned, {"op": "assign", "family": "f4", "tier": "unsorted"})
    assert t.tier_of_family("f4", back) == "unsorted"
    gone = t.apply_op(back, {"op": "dissolve", "tier": "solo"})
    assert t.names(gone) == ["b", "ac", "unsorted"] and t.tier_of_family("f1", gone) == "unsorted"
    assert gone["rev"] == 7


def test_invalid_tier_edits_are_refused_with_a_reason():
    layout = t.normalize(doc())
    cases = [
        ({"op": "explode"}, "op must be one of"),
        ({"op": "create", "name": "unsorted"}, "reserved"),
        ({"op": "create", "name": "kernel"}, "already exists"),
        ({"op": "create", "name": " "}, "non-empty"),
        ({"op": "create", "name": "x\ny"}, "one line"),
        ({"op": "promote", "family": "never"}, "no lane has logged"),
        ({"op": "promote", "family": "kernel"}, "already in tier"),
        ({"op": "reorder", "order": ["kernel"]}, "every tier exactly once"),
        ({"op": "merge", "tiers": ["kernel"]}, "two or more"),
        ({"op": "merge", "tiers": ["kernel", "nope"]}, "no tier 'nope'"),
        ({"op": "split", "tier": "kernel", "families": ["baseline"], "name": "k2"}, "does not hold"),
        ({"op": "split", "tier": "kernel", "families": [], "name": "k2"}, "one or more"),
        ({"op": "rename", "tier": "unsorted", "name": "inbox"}, "inbox cannot be edited"),
        ({"op": "assign", "family": "", "tier": "kernel"}, "non-empty"),
    ]
    for op, needle in cases:
        try:
            t.apply_op(layout, op, logged_families={"kernel"})
        except t.TierError as exc:
            assert needle in str(exc), (op, str(exc))
        else:
            raise AssertionError(f"{op} was accepted")


def test_tier_edits_never_touch_a_lanes_logged_family_and_tier_family_sets_follow_the_layout():
    records = logged(("a", 0.1, "kernel"), ("b", 0.2, "rbf"), ("c", 0.3, "poly"), ("d", 0.4))
    lanes = p.fold_lanes(records)
    before = [dict(lane) for lane in lanes]
    layout = t.normalize(doc())
    for op in ({"op": "promote", "family": "rbf", "into": "kernel"},
               {"op": "merge", "tiers": ["kernel", "baseline"], "name": "all"},
               {"op": "split", "tier": "all", "families": ["rbf"], "name": "rbf-only"},
               {"op": "reorder", "order": ["rbf-only", "all"]}):
        layout = t.apply_op(layout, op, logged_families={"kernel", "rbf", "poly"})

    view = p.project_slab({**slab(records), "tiers": layout})

    assert [lane["family"] for lane in lanes] == [lane["family"] for lane in before]
    assert {lane["id"]: (lane["family"], lane["tier"]) for lane in view["lanes"]} == {
        "a": ("kernel", "all"), "b": ("rbf", "rbf-only"), "c": ("poly", "unsorted"), "d": (None, "unsorted")}
    assert [(g["name"], g["families"]) for g in view["tiers"]] == [
        ("rbf-only", ["rbf"]), ("all", ["baseline", "kernel"]), ("unsorted", ["poly"])]
    assert p.tier_families(layout, "all") == ["baseline", "kernel"]
    assert p.tier_families(layout, "unsorted", lanes) == ["poly"]


# the assembled view


def test_project_slab_carries_waves_budget_scales_and_each_lanes_address():
    records = waved(("a", 0.5, 1), ("diag", None, 1), ("b", 0.7, 2), ("c", 0.9, 2))
    view = p.project_slab(slab(records, budget=2))

    lanes = {lane["id"]: lane for lane in view["lanes"]}
    assert [(w["label"], w["lane_ids"], w["best"]) for w in view["waves"]] == [
        ("W1", ["a", "diag"], 0.5), ("W2", ["b", "c"], 0.9)]
    assert view["waves"][1]["by_tier"] == {"unsorted": {**view["waves"][1]["by_tier"]["unsorted"],
                                                        "lane_ids": ["b", "c"]}}
    assert (lanes["c"]["wave_segment"], lanes["c"]["wave_slot"], lanes["c"]["wave_label"]) == (1, 1, "W2")
    assert (lanes["diag"]["eval_ordinal"], lanes["c"]["eval_ordinal"]) == (None, 3)
    assert [i for i, lane in lanes.items() if lane["over_budget"]] == ["c"]
    assert view["budget"]["line_after_entry"] == 3 and view["budget"]["over"] == 1
    assert view["waves"][1]["over_budget"] == 1
    assert view["scales"][0]["seal"] is None and view["scales"][0]["lo"] <= 0.5
    assert view["tier_layout"]["tiers"] == []
