"""Seam 2, ticket 09: the 2D Lens's axes, fixed scales and Pareto frontier.

Pure functions over plain dicts (`bench.pareto`), built with the builders in
`test_projection` and assessed by the ordinary `projection` functions.
"""

from __future__ import annotations

import itertools
import random

import pytest

import test_projection as tp
from bench import pareto
from bench import projection as p


def pts(*specs):
    """`pts(("a", 1, 2), ...)` -> points in entry order."""
    return [{"id": i, "x": x, "y": y, "entry_index": n} for n, (i, x, y) in enumerate(specs, start=1)]


def better_or_equal(a, b, d):
    return a >= b if d == "max" else a <= b


def strictly_better(a, b, d):
    return a > b if d == "max" else a < b


def brute_front(points, xdir, ydir):
    """Reference rule: non-dominated, and no earlier point with identical coordinates."""
    out = []
    for q in points:
        dominated = any(
            better_or_equal(o["x"], q["x"], xdir) and better_or_equal(o["y"], q["y"], ydir)
            and (strictly_better(o["x"], q["x"], xdir) or strictly_better(o["y"], q["y"], ydir))
            for o in points)
        duplicate = any(o["x"] == q["x"] and o["y"] == q["y"] and o["entry_index"] < q["entry_index"] for o in points)
        if not dominated and not duplicate:
            out.append(q["id"])
    return sorted(out, key=lambda i: next(o["x"] for o in points if o["id"] == i))


# --- the front, in all four direction combinations ----------------------------

SQUARE = pts(("lo_lo", 1, 1), ("lo_hi", 1, 3), ("hi_lo", 3, 1), ("hi_hi", 3, 3), ("mid", 2, 2))


@pytest.mark.parametrize("xdir, ydir, front", [
    ("max", "max", ["hi_hi"]),
    ("min", "min", ["lo_lo"]),
    ("min", "max", ["lo_hi"]),
    ("max", "min", ["hi_lo"]),
])
def test_each_direction_combination_picks_its_own_corner(xdir, ydir, front):
    assert pareto.pareto_front(SQUARE, xdir, ydir)["lane_ids"] == front


TRADEOFF = pts(("small_weak", 1, 1), ("mid", 2, 2), ("big_strong", 4, 3), ("bloated", 5, 2.5),
               ("dominated", 3, 1.5))


@pytest.mark.parametrize("xdir, ydir, front, trace", [
    # smaller x and larger y are better: complexity vs score
    ("min", "max", ["small_weak", "mid", "big_strong"],
     [[1, 1], [2, 1], [2, 2], [4, 2], [4, 3]]),
    # both maximised: only the far corner of the trade-off survives
    ("max", "max", ["big_strong", "bloated"], [[4, 3], [4, 2.5], [5, 2.5]]),
    # both minimised
    ("min", "min", ["small_weak"], [[1, 1]]),
    # larger x, smaller y ("dominated" is only dominated in the other combinations)
    ("max", "min", ["small_weak", "dominated", "bloated"], [[1, 1], [1, 1.5], [3, 1.5], [3, 2.5], [5, 2.5]]),
])
def test_a_trade_off_front_and_its_staircase_per_direction(xdir, ydir, front, trace):
    out = pareto.pareto_front(TRADEOFF, xdir, ydir)
    assert out["lane_ids"] == front
    assert out["trace"] == trace


def test_the_staircase_corner_takes_the_worse_x_and_the_worse_y():
    two = pts(("a", 1, 1), ("b", 3, 4))
    assert pareto.pareto_front(two, "min", "max")["trace"] == [[1, 1], [3, 1], [3, 4]]
    two = pts(("a", 1, 4), ("b", 3, 1))
    assert pareto.pareto_front(two, "max", "max")["trace"] == [[1, 4], [1, 1], [3, 1]]
    assert pareto.pareto_front(two, "min", "min")["trace"] == [[1, 4], [3, 4], [3, 1]]


def test_exact_duplicates_keep_the_earliest_entry_on_the_front():
    points = pts(("first", 2, 2), ("twin", 2, 2), ("other", 1, 3))
    out = pareto.pareto_front(points, "max", "max")
    assert out["lane_ids"] == ["other", "first"]
    assert out["duplicates"] == {"twin": "first"}
    # the order the points arrive in does not matter, only entry order does
    assert pareto.pareto_front(list(reversed(points)), "max", "max") == out


def test_equal_on_one_axis_and_worse_on_the_other_is_dominated():
    points = pts(("a", 2, 5), ("same_x_worse_y", 2, 4), ("same_y_worse_x", 1, 5))
    assert pareto.pareto_front(points, "max", "max")["lane_ids"] == ["a"]
    assert pareto.pareto_front(points, "max", "max")["duplicates"] == {}


def test_an_empty_candidate_set_has_an_empty_front():
    assert pareto.pareto_front([], "max", "max") == {"lane_ids": [], "trace": [], "duplicates": {}}


@pytest.mark.parametrize("xdir, ydir", list(itertools.product(("max", "min"), repeat=2)))
def test_the_front_matches_brute_force_dominance_on_a_grid_with_ties(xdir, ydir):
    rng = random.Random(9)
    for _ in range(40):
        points = pts(*[(f"l{i}", rng.randint(0, 4), rng.randint(0, 4)) for i in range(rng.randint(1, 18))])
        out = pareto.pareto_front(points, xdir, ydir)
        assert out["lane_ids"] == brute_front(points, xdir, ydir)
        # every trace vertex that is not a front point is a corner of two neighbours
        front = {(q["x"], q["y"]) for q in points if q["id"] in out["lane_ids"]}
        assert {tuple(v) for v in out["trace"][::2]} == front


# --- the candidates: eligible, non-violating, active Seal only ------------------


def assessed(records, guards=(), seals=(), direction="max", exclusions=None):
    data = tp.contract(records, guards, direction=direction, seals=seals)
    return p.frontier_and_spine(p.fold_lanes(data["lane_records"]), data["seals"], data["meta"], exclusions)


def with_complexity(records, values):
    for rec in records:
        if rec.get("type") == "lane" and rec["id"] in values:
            rec["complexity"] = values[rec["id"]]
    return records


def test_violated_and_holdout_failed_lanes_never_join_the_front():
    records = tp.chain(("a", 0.5), ("b", 0.7, "a"), ("c", 0.9, "b"), ("d", 0.8, "a"), ("v", 0.95, "a"))
    records.append(tp.obs_rec("c", 2, 0.85, kind="holdout", guards={"partial_r": 0.3, "leak": True}))
    with_complexity(records, {"a": 10, "b": 20, "c": 30, "d": 25, "v": 5})
    standing = assessed(records, tp.GUARDS)
    lanes = [dict(lane, complexity_view=p.complexity_view(lane)) for lane in standing["lanes"]]
    next(lane for lane in lanes if lane["id"] == "v")["verdict"] = "violated"  # ticket 10's verdict

    out = pareto.pareto(lanes, "complexity", "primary_score", "min", "max", standing["active_seal"])

    # without the exclusions, v (simplest and best) would be the whole front, and c would sit on it
    assert out["lane_ids"] == ["a", "b", "d"]
    assert out["excluded"] == {"holdout_failed": 1, "violated": 1}
    assert out["candidates"] == 3


def test_guard_failures_unscored_lanes_and_caller_exclusions_are_excluded():
    records = tp.chain(("a", 0.5), ("b", 0.9, "a"), ("c", 0.7, "a"))
    records[3]["guards"] = {"partial_r": 0.01, "leak": False}  # b's eval fails partial_r >= 0.15
    standing = assessed(records, tp.GUARDS, exclusions={"c": ["policy"]})
    for lane in standing["lanes"]:
        lane["guards"]["size"] = {"a": 3.0, "b": 1.0, "c": 2.0}[lane["id"]]

    out = pareto.pareto(standing["lanes"], "guard:size", "primary_score", "min", "max", standing["active_seal"])

    assert out["lane_ids"] == ["a"]
    assert out["excluded"] == {"guard_fail": 1, "policy": 1}


def test_lanes_outside_the_active_seal_never_join_the_front():
    records = tp.chain(("old", 0.99), ("new", 0.5, "old"))
    with_complexity(records, {"old": 1, "new": 9})
    standing = assessed(records, tp.GUARDS, seals=[tp.seal(1, 1), tp.seal(2, 2)])
    lanes = [dict(lane, complexity_view=p.complexity_view(lane)) for lane in standing["lanes"]]

    out = pareto.pareto(lanes, "complexity", "primary_score", "min", "max", standing["active_seal"])

    assert standing["active_seal"] == 2
    assert out["lane_ids"] == ["new"]
    assert out["excluded"] == {"other_seal": 1}


def test_stale_seal_lanes_are_excluded_through_the_one_eligibility_hook():
    records = tp.chain(("a", 0.5), ("b", 0.9, "a"))
    records[3]["stale_seal"] = {"seal": None}
    standing = assessed(records, tp.GUARDS)
    for lane in standing["lanes"]:
        lane["slices"] = {"m1": lane["score"]}

    out = pareto.pareto(standing["lanes"], "slice:m1", "primary_score", "max", "max", standing["active_seal"])

    assert out["lane_ids"] == ["a"] and out["excluded"] == {"stale_seal": 1}


def test_lanes_missing_a_value_on_either_axis_are_not_candidates_and_are_counted():
    records = tp.chain(("a", 0.5), ("b", 0.7, "a"), ("diag", None, "a"))
    with_complexity(records, {"b": 5})
    standing = assessed(records, tp.GUARDS)
    lanes = [dict(lane, complexity_view=p.complexity_view(lane)) for lane in standing["lanes"]]

    out = pareto.pareto(lanes, "complexity", "primary_score", "min", "max", standing["active_seal"])

    assert out["lane_ids"] == ["b"]
    assert out["missing"] == 2  # a has no complexity, diag neither score nor complexity


def test_a_minimised_contract_flips_the_score_axis():
    records = tp.chain(("a", 0.5), ("b", 0.3, "a"), ("c", 0.4, "a"))
    with_complexity(records, {"a": 1, "b": 3, "c": 2})
    standing = assessed(records, tp.GUARDS, direction="min")
    lanes = [dict(lane, complexity_view=p.complexity_view(lane)) for lane in standing["lanes"]]
    ydir = pareto.default_direction("primary_score", tp.GUARDS, "min")

    out = pareto.pareto(lanes, "complexity", "primary_score", "min", ydir, standing["active_seal"])

    assert ydir == "min"
    assert out["lane_ids"] == ["a", "c", "b"]


# --- axis fields, values and directions ---------------------------------------


def lane(lane_id, entry=1, score=None, slices=None, guards=None, complexity=None, derived=None, observations=()):
    out = {"id": lane_id, "entry_index": entry, "score": score, "slices": slices or {}, "guards": guards or {},
           "complexity": complexity, "derived_complexity": derived, "observations": list(observations)}
    out["complexity_view"] = p.complexity_view(out)
    return out


def test_axis_values_never_turn_a_missing_value_into_zero():
    bare = lane("bare")
    assert all(pareto.axis_value(bare, key) is None for key in pareto.FIXED_FIELDS)
    assert pareto.axis_value(bare, "slice:m1") is None and pareto.axis_value(bare, "guard:g") is None
    full = lane("full", score=0.4, slices={"m1": 0.2, "m2": -0.1}, guards={"g": 3, "ok": True},
                derived={"zlib_bytes": 120, "diff_lines": 0, "diff_basis": {"parent": "p"}})
    assert pareto.axis_value(full, "complexity") == 120.0  # derived zlib when nothing was logged
    assert pareto.axis_value(full, "diff_lines") == 0.0     # a real zero stays zero
    assert pareto.axis_value(full, "min_slice") == -0.1
    assert pareto.axis_value(full, "guard:ok") is None      # a boolean is not a number
    assert pareto.axis_value(lane("nan", score=float("nan")), "primary_score") is None


def test_the_field_list_offers_every_numeric_field_and_never_boolean_guards():
    lanes = [
        lane("a", 1, 0.5, {"m2": 0.1, "m1": 0.3}, {"partial_r": 0.2, "leak_gate_pass": True},
             derived={"zlib_bytes": 100, "diff_lines": None, "diff_basis": {}}),
        lane("b", 2, 0.6, {"m1": 0.4}, {"partial_r": 0.1, "leak_gate_pass": False, "mixed": 2},
             derived={"zlib_bytes": 90, "diff_lines": 12, "diff_basis": {"parent": "a"}}),
        lane("c", 3, None, {}, {"mixed": True}, complexity=7),
    ]
    guards = [{"name": "leak_gate_pass", "op": "==", "value": True}]

    fields = pareto.axis_fields(lanes, guards, "max")

    assert [f["key"] for f in fields] == ["primary_score", "complexity", "zlib_bytes", "diff_lines", "min_slice",
                                          "guard:partial_r", "slice:m1", "slice:m2"]
    by = {f["key"]: f for f in fields}
    assert by["primary_score"]["count"] == 2 and by["diff_lines"]["count"] == 1
    assert by["complexity"]["count"] == 3
    assert by["complexity"]["sources"] == {"logged": 1, "derived": 2}  # the Lens warns: mixed units
    assert by["slice:m2"]["count"] == 1


def test_guards_reported_on_any_observation_as_a_boolean_are_not_numeric():
    obs = [{"kind": "eval", "guards": {"g": False}}, {"kind": "recheck", "guards": {"g": 0.4}}]
    fields = pareto.axis_fields([lane("a", 1, 0.5, guards={"g": 0.4}, observations=obs)])
    assert [f["key"] for f in fields] == ["primary_score"]


@pytest.mark.parametrize("key, guards, direction, expected", [
    ("primary_score", [], "max", "max"),
    ("primary_score", [], "min", "min"),
    ("complexity", [], "max", "min"),
    ("zlib_bytes", [], "max", "min"),
    ("diff_lines", [], "max", "min"),
    ("slice:m1", [], "min", "min"),
    ("min_slice", [], "max", "max"),
    ("guard:r", [{"name": "r", "op": ">=", "value": 0.15}], "min", "max"),
    ("guard:r", [{"name": "r", "op": ">", "value": 0}], "min", "max"),
    ("guard:r", [{"name": "r", "op": "<=", "value": 3}], "max", "min"),
    ("guard:r", [{"name": "r", "op": "<", "value": 3}], "max", "min"),
    ("guard:r", [{"name": "r", "op": "==", "value": 1}], "min", "min"),   # equality: Contract direction
    ("guard:r", [{"name": "r", "op": "!=", "value": 1}], "max", "max"),
    ("guard:r", [], "min", "min"),                                         # no threshold: Contract direction
    ("guard:r", [{"name": "other", "op": "<=", "value": 3}], "max", "max"),
])
def test_default_axis_directions(key, guards, direction, expected):
    assert pareto.default_direction(key, guards, direction) == expected


def test_default_axes_prefer_complexity_then_diff_size_then_a_numeric_guard_then_min_slice():
    def keys(*ks):
        return [{"key": k} for k in ks]
    assert pareto.default_axes(keys("primary_score", "complexity", "zlib_bytes", "diff_lines", "guard:g"))[
        "x"] == "complexity"
    assert pareto.default_axes(keys("primary_score", "diff_lines", "guard:g"))["x"] == "diff_lines"
    assert pareto.default_axes(keys("primary_score", "min_slice", "guard:g", "slice:m"))["x"] == "guard:g"
    assert pareto.default_axes(keys("primary_score", "min_slice", "slice:m"))["x"] == "min_slice"
    none = pareto.default_axes(keys("primary_score"))
    assert none["x"] is None and none["y"] == "primary_score"


def test_the_first_numeric_guard_is_the_first_declared_then_the_first_reported():
    lanes = [lane("a", 1, 0.5, guards={"later": 1.0, "declared": 2.0, "flag": True})]
    declared = [{"name": "flag", "op": "==", "value": True}, {"name": "declared", "op": ">=", "value": 0}]
    fields = pareto.axis_fields(lanes, declared)
    assert [f["key"] for f in fields if f["kind"] == "guard"] == ["guard:declared", "guard:later"]
    assert pareto.default_axes(fields)["x"] == "guard:declared"


# --- fixed scales ---------------------------------------------------------------


def test_the_scale_spans_every_reported_value_so_a_recheck_never_shrinks_it():
    records = [tp.lane_rec("a", 1), tp.obs_rec("a", 1, 0.9, slices={"m": 0.9}),
               tp.obs_rec("a", 2, 0.5, kind="recheck", slices={"m": 0.5}),
               tp.lane_rec("b", 2), tp.obs_rec("b", 1, 0.2, slices={"m": 0.1})]
    lanes = p.fold_lanes(records)
    assert [lane["score"] for lane in lanes] == [0.5, 0.2]  # the recheck pulled a inward

    for key in ("primary_score", "slice:m", "min_slice"):
        domain = pareto.axis_domain(lanes, key)
        assert domain["max"] == 0.9 and domain["lo"] <= domain["min"] and domain["hi"] >= 0.9


def test_holdout_values_do_not_stretch_the_score_scale():
    records = [tp.lane_rec("a", 1), tp.obs_rec("a", 1, 0.5), tp.obs_rec("a", 2, 7.0, kind="holdout")]
    assert pareto.axis_domain(p.fold_lanes(records), "primary_score")["max"] == 0.5


def test_a_missing_field_has_no_scale():
    assert pareto.axis_domain(p.fold_lanes(tp.logged(("a", 0.5))), "slice:nope") is None


def test_the_scale_only_grows_as_records_append():
    rng = random.Random(4)
    records = []
    for entry in range(1, 40):
        lane_id = f"l{entry}"
        records.append(tp.lane_rec(lane_id, entry))
        records.append(tp.obs_rec(lane_id, 1, rng.uniform(-1, 3), slices={"m": rng.uniform(-2, 2)},
                                  guards={"g": rng.uniform(0, 50)}))
        if entry % 5 == 0:  # a recheck on an earlier lane
            records.append(tp.obs_rec(f"l{entry - 3}", 2, rng.uniform(0, 1), kind="recheck"))
    for key in ("primary_score", "slice:m", "min_slice", "guard:g"):
        previous = None
        for n in range(2, len(records) + 1):
            domain = pareto.axis_domain(p.fold_lanes(records[:n]), key)
            # one distinct value is a degenerate range: the axis only pads around it
            if previous and domain and previous["min"] < previous["max"]:
                assert domain["lo"] <= previous["lo"] and domain["hi"] >= previous["hi"], (key, n)
            previous = domain or previous


# --- the assembled Lens view ------------------------------------------------------


def projected(records, guards=tp.GUARDS, seals=()):
    data = tp.contract(records, guards, seals=seals)
    data["meta"]["guards"] = list(guards)
    return p.project_slab(data)


def test_the_lens_view_defaults_plots_and_counts_what_it_cannot_show():
    records = tp.chain(("a", 0.5), ("b", 0.7, "a"), ("c", 0.9, "b"), ("diag", None, "a"))
    with_complexity(records, {"a": 10, "b": 20, "c": 30})

    view = pareto.lens_view(projected(records))

    assert view["x"]["key"] == "complexity" and view["y"]["key"] == "primary_score"
    assert view["x"]["direction"] == "min" and view["y"]["direction"] == "max"
    assert [pt["id"] for pt in view["points"]] == ["a", "b", "c"]
    assert view["not_shown"] == {"count": 1, "missing_x": 1, "missing_y": 1, "total": 4}
    assert view["pareto"]["lane_ids"] == ["a", "b", "c"]
    assert all(pt["pareto"] for pt in view["points"])
    assert view["x"]["domain"]["lo"] <= 10 and view["x"]["domain"]["hi"] >= 30


def test_a_flipped_direction_changes_the_front_but_never_the_points_or_the_scale():
    records = tp.chain(("a", 0.5), ("b", 0.7, "a"), ("c", 0.9, "b"))
    with_complexity(records, {"a": 10, "b": 20, "c": 30})
    view = projected(records)

    default = pareto.lens_view(view)
    flipped = pareto.lens_view(view, xdir="max")

    assert flipped["pareto"]["lane_ids"] == ["c"]
    assert [(q["x"], q["y"]) for q in flipped["points"]] == [(q["x"], q["y"]) for q in default["points"]]
    assert flipped["x"]["domain"] == default["x"]["domain"]
    assert flipped["x"]["default_direction"] == "min" and flipped["x"]["direction"] == "max"


def test_as_of_k_takes_standing_from_the_past_but_keeps_every_point_where_it_is():
    records, before = tp.overturn_records()
    with_complexity(records, {"a": 10, "b": 20, "c": 30, "d": 25})
    data = tp.contract(records, tp.GUARDS)
    live = p.project_slab(data)
    # c's holdout failure was logged after d, so as of entry 3 c still stands
    then = p.project_slab(p.slab_as_of(data, 3))

    now = pareto.lens_view(live)
    past = pareto.lens_view(live, standing=then, as_of=3)

    assert now["pareto"]["lane_ids"] == ["a", "b", "d"]
    assert past["pareto"]["lane_ids"] == ["a", "b", "c"]
    assert [(q["id"], q["x"], q["y"]) for q in past["points"]] == [(q["id"], q["x"], q["y"]) for q in now["points"]]
    assert {q["id"]: q["after"] for q in past["points"]} == {"a": False, "b": False, "c": False, "d": True}
    assert past["x"]["domain"] == now["x"]["domain"]
    assert past["as_of"] == 3


def test_the_351_row_ledger_has_no_complexity_so_x_falls_back_to_its_numeric_guard():
    import csv

    path = tp.__file__.rsplit("/", 1)[0] + "/fixtures/vmhvl_heldout_max_351.csv"
    records = []
    with open(path, newline="") as handle:
        for entry, row in enumerate(csv.DictReader(handle), start=1):
            records.append(tp.lane_rec(row["candidate"], entry))
            score = float(row["bio_signed_r_6"]) if row["bio_signed_r_6"] else None
            guards = {"partial_r_bio_6": float(row["partial_r_bio_6"]) if row["partial_r_bio_6"] else None,
                      "leak_gate_pass": row["leak_gate_pass"] == "True"}
            guards = {k: v for k, v in guards.items() if v is not None}
            slices = {k: float(v) for k, v in row.items() if k.startswith("bio_m") and v}
            records.append(tp.obs_rec(row["candidate"], 1, score, slices=slices, guards=guards))
    leak = [{"name": "leak_gate_pass", "op": "==", "value": True}]

    view = pareto.lens_view(projected(records, guards=leak))

    assert view["x"]["key"] == "guard:partial_r_bio_6" and view["x"]["direction"] == "max"
    assert view["default"]["reason"].startswith("no complexity")
    assert "guard:leak_gate_pass" not in {f["key"] for f in view["fields"]}
    assert len(view["points"]) + view["not_shown"]["count"] == 351
    front = set(view["pareto"]["lane_ids"])
    assert front and all(q["eligible"] for q in view["points"] if q["id"] in front)
    leaked = {q["id"] for q in view["points"] if "guard_fail" in q["reasons"]}
    assert leaked and not leaked & front
