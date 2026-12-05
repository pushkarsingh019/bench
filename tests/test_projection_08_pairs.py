"""Seam 2, ticket 08: "What did this branch buy?" as pure functions.

Pair attribution (SPEC rule 6) over plain slab data: lanes are folded and
assessed by `bench.projection`, then compared by `bench.pairs.compare_lanes`.
Builders come from `test_projection` (the seam's shared helpers).
"""

from __future__ import annotations

import pytest

from bench import pairs
from bench import projection as p
from test_projection import GUARDS, contract, lane_rec, obs_rec, seal


def assessed(data):
    lanes = p.fold_lanes(data["lane_records"])
    return {lane["id"]: lane for lane in p.assess_lanes(lanes, data["seals"], data["meta"]["guards"])}


def compare(data, a, b):
    lanes = assessed(data)
    meta = data["meta"]
    return pairs.compare_lanes(lanes.get(a) if a else None, lanes[b], meta["direction"], meta["epsilon"], lanes)


def two_lanes(a_slices, b_slices, *, a_score=None, b_score=None, direction="max", epsilon=0.0,
              guards=(), a_guards=None, b_guards=None, seals=(), b_parents=("a",)):
    records = [lane_rec("a", 1), obs_rec("a", 1, score=a_score, slices=a_slices, guards=a_guards),
               lane_rec("b", 2, parents=b_parents), obs_rec("b", 1, score=b_score, slices=b_slices, guards=b_guards)]
    return contract(records, guards=guards, epsilon=epsilon, direction=direction, seals=seals)


# N = 6, exactly representable values. Gains of b over a, per slice:
#   s1 +0.5 (win)  s2 +0.0625 (= epsilon: win)  s3 +0.03125 (tie)
#   s4 -0.03125 (tie)  s5 -0.125 (loss)  s6 0 (tie)
# aggregate gain = 0.4375 / 6 = 0.0729 >= 0.0625: win.
# Leave one out: dropping s1 leaves -0.0625/5 (a loss); every other drop still wins.
EPS = 0.0625
A6 = {"s1": 0.25, "s2": 0.5, "s3": 0.75, "s4": 1.0, "s5": 1.25, "s6": 1.5}
GAINS6 = {"s1": 0.5, "s2": 0.0625, "s3": 0.03125, "s4": -0.03125, "s5": -0.125, "s6": 0.0}


def oriented(base, gains, direction):
    sign = -1 if direction == "min" else 1
    return {k: base[k] + sign * gains[k] for k in base}


def test_paired_win_tie_loss_movers_and_stability_on_six_slices_when_maximising():
    data = two_lanes(A6, oriented(A6, GAINS6, "max"), a_score=0.5, b_score=0.6, epsilon=EPS)

    out = compare(data, "a", "b")

    assert out["status"] == "ok" and out["comparable"] is True
    assert out["relation"] == {"kind": "primary_parent", "generations": 1}
    paired = out["paired"]
    assert (paired["status"], paired["m"]) == ("ok", 6)
    assert (paired["wins"], paired["ties"], paired["losses"]) == (2, 3, 1)
    assert [r["name"] for r in paired["top_movers"]["gains"]] == ["s1", "s2", "s3"]
    assert [r["name"] for r in paired["top_movers"]["losses"]] == ["s5", "s4"]
    assert paired["aggregate"]["of"] == "mean_of_shared_slices"
    assert paired["aggregate"]["gain"] == pytest.approx(0.4375 / 6) and paired["aggregate"]["outcome"] == "win"
    assert paired["stability"] == {"status": "ok", "k": 5, "m": 6,
                                   "held": ["s2", "s3", "s4", "s5", "s6"], "flips": ["s1"]}
    assert out["score"]["status"] == "ok" and out["score"]["outcome"] == "win"
    assert out["agrees"] is True


def test_min_direction_orients_every_gain_so_positive_always_means_better():
    data = two_lanes(A6, oriented(A6, GAINS6, "min"), a_score=0.6, b_score=0.5, direction="min", epsilon=EPS)

    out = compare(data, "a", "b")

    paired = out["paired"]
    assert (paired["wins"], paired["ties"], paired["losses"]) == (2, 3, 1)
    assert paired["stability"]["k"] == 5 and paired["stability"]["flips"] == ["s1"]
    s1 = next(r for r in out["slices"]["rows"] if r["name"] == "s1")
    assert s1["delta"] == -0.5 and s1["gain"] == 0.5 and s1["outcome"] == "win"  # smaller is better
    assert out["score"]["delta"] < 0 and out["score"]["gain"] > 0 and out["score"]["outcome"] == "win"
    assert [r["name"] for r in paired["top_movers"]["gains"]] == ["s1", "s2", "s3"]


def test_a_difference_of_exactly_epsilon_wins_or_loses_and_less_than_epsilon_ties():
    for direction in ("max", "min"):
        sign = -1 if direction == "min" else 1
        a = {"x": 1.0, "y": 1.0, "z": 1.0, "w": 1.0}
        b = {"x": 1.0 + sign * 0.25, "y": 1.0 - sign * 0.25, "z": 1.0 + sign * 0.125, "w": 1.0 - sign * 0.125}
        out = compare(two_lanes(a, b, direction=direction, epsilon=0.25), "a", "b")
        outcomes = {r["name"]: r["outcome"] for r in out["slices"]["rows"]}
        assert outcomes == {"x": "win", "y": "loss", "z": "tie", "w": "tie"}, direction
        assert pairs.judge(1.0 + sign * 0.25, 1.0, direction, 0.25) == "win"
        assert pairs.judge(1.0, 1.0, direction, 0.0) == "tie"  # a tie never improves, even at epsilon 0


def test_missing_slices_stay_missing_and_paired_statistics_use_only_shared_slices():
    a = {"s1": 9.0, "s2": 1.0, "s3": 1.0, "s4": 1.0}
    b = {"s2": 2.0, "s3": 2.0, "s4": 0.5, "s5": -9.0}

    out = compare(two_lanes(a, b), "a", "b")

    assert out["slices"]["shared"] == ["s2", "s3", "s4"] and out["slices"]["n_shared"] == 3
    assert out["slices"]["only_a"] == ["s1"] and out["slices"]["only_b"] == ["s5"]
    assert [r["name"] for r in out["slices"]["rows"]] == ["s2", "s3", "s4"]
    paired = out["paired"]
    assert (paired["wins"], paired["ties"], paired["losses"]) == (2, 0, 1)
    # Imputing s5 as 0 on a (or s1 as 0 on b) would change these; they use s2..s4 only.
    assert paired["aggregate"]["a"] == 1.0 and paired["aggregate"]["b"] == 1.5


def test_fewer_than_two_shared_slices_gives_a_status_and_no_numbers():
    out = compare(two_lanes({"s1": 1.0, "s2": 1.0}, {"s2": 2.0, "s3": 2.0}), "a", "b")

    paired = out["paired"]
    assert paired["status"] == "not_enough_shared_slices" and paired["m"] == 1
    assert all(paired[k] is None for k in ("wins", "ties", "losses", "top_movers", "aggregate", "stability"))
    assert [r["name"] for r in out["slices"]["rows"]] == ["s2"]  # the one real per-slice delta is still shown
    none = compare(two_lanes({}, {}, a_score=1.0, b_score=2.0), "a", "b")
    assert none["paired"]["status"] == "not_enough_shared_slices" and none["paired"]["m"] == 0
    assert none["score"]["outcome"] == "win" and none["agrees"] is None


def test_stability_is_only_defined_for_an_aggregate_win():
    a = {"s1": 1.0, "s2": 1.0, "s3": 1.0}
    lose = compare(two_lanes(a, {"s1": 0.5, "s2": 0.5, "s3": 4.0}, epsilon=0.0), "a", "b")
    tie = compare(two_lanes(a, {"s1": 2.0, "s2": 0.0, "s3": 1.0}), "a", "b")

    assert lose["paired"]["aggregate"]["outcome"] == "win"  # (0.5 + 0.5 + 4) / 3 > 1
    assert lose["paired"]["stability"]["k"] == 2 and lose["paired"]["stability"]["flips"] == ["s3"]
    loss = compare(two_lanes(a, {"s1": 0.5, "s2": 0.5, "s3": 1.5}), "a", "b")
    assert loss["paired"]["aggregate"]["outcome"] == "loss"
    assert loss["paired"]["stability"] == {"status": "no_aggregate_win", "k": None, "m": 3, "held": [],
                                           "flips": ["s1", "s2"]}
    assert tie["paired"]["aggregate"]["outcome"] == "tie"
    assert tie["paired"]["stability"]["status"] == "no_aggregate_win" and tie["paired"]["stability"]["k"] is None


def test_the_logged_score_and_the_shared_slice_mean_are_both_reported_when_they_disagree():
    out = compare(two_lanes({"s1": 1.0, "s2": 1.0}, {"s1": 0.5, "s2": 0.5}, a_score=0.1, b_score=0.9), "a", "b")

    assert out["score"]["outcome"] == "win"
    assert out["paired"]["aggregate"]["outcome"] == "loss"
    assert out["agrees"] is False


def test_guard_transitions_say_fixed_broke_same_and_changed():
    guards = GUARDS + [{"name": "extra", "op": ">", "value": 0}]
    data = two_lanes({}, {}, a_score=1.0, b_score=1.0, guards=guards,
                     a_guards={"partial_r": 0.1, "leak": False, "extra": 1},
                     b_guards={"partial_r": 0.2, "leak": True})

    out = compare(data, "a", "b")

    assert [(g["name"], g["a"]["status"], g["b"]["status"], g["change"]) for g in out["guards"]] == [
        ("partial_r", "fail", "pass", "fixed"),
        ("leak", "pass", "fail", "broke"),
        ("extra", "pass", "missing", "changed"),
    ]
    assert out["guards"][0]["a"]["value"] == 0.1 and out["guards"][0]["threshold"] == 0.15
    assert out["score"]["outcome"] == "tie"


def test_a_pair_across_a_seal_seam_shows_each_lanes_facts_but_no_comparison():
    data = two_lanes(A6, oriented(A6, GAINS6, "max"), a_score=0.5, b_score=0.9, guards=GUARDS,
                     a_guards={"partial_r": 0.1, "leak": False}, b_guards={"partial_r": 0.2, "leak": False},
                     seals=(seal(1, 1), seal(2, 2)))

    out = compare(data, "a", "b")

    assert out["status"] == "cross_seal" and out["comparable"] is False
    assert out["seal"] == {"a": 1, "b": 2, "same": False}
    assert out["relation"]["kind"] == "primary_parent"  # ancestry crosses the seam
    assert (out["score"]["a"], out["score"]["b"]) == (0.5, 0.9)
    assert out["score"]["status"] == "cross_seal"
    assert out["score"]["delta"] is None and out["score"]["outcome"] is None
    assert out["paired"]["status"] == "cross_seal" and out["paired"]["wins"] is None
    assert out["slices"]["n_shared"] == 6 and out["slices"]["rows"] == []
    assert [(g["a"]["status"], g["b"]["status"], g["change"]) for g in out["guards"]] == [
        ("fail", "pass", None), ("pass", "pass", None)]
    assert out["agrees"] is None


def test_no_parent_same_lane_and_unscored_lanes_are_statuses_not_numbers():
    data = two_lanes(A6, A6, a_score=None, b_score=1.0, b_parents=())

    root = compare(data, None, "b")
    same = compare(data, "b", "b")
    unscored = compare(data, "a", "b")

    assert root["status"] == "no_parent" and root["lanes"]["a"] is None
    assert root["score"]["b"] == 1.0 and root["score"]["delta"] is None
    assert root["paired"]["status"] == "no_parent" and root["slices"]["only_b"] == sorted(A6)
    assert same["status"] == "same_lane" and same["paired"]["status"] == "same_lane"
    assert same["score"]["status"] == "same_lane" and same["score"]["delta"] is None
    assert unscored["score"]["status"] == "a_unscored" and unscored["score"]["delta"] is None
    assert unscored["relation"] == {"kind": "unrelated", "generations": None}
    assert unscored["paired"]["status"] == "ok" and unscored["paired"]["ties"] == 6


def test_relation_finds_ancestors_descendants_and_secondary_parents():
    records = [lane_rec("root", 1), lane_rec("x", 2, parents=["root"]), lane_rec("y", 3, parents=["root"]),
               lane_rec("mix", 4, parents=["x", "y"]), lane_rec("kid", 5, parents=["mix"])]
    lanes = assessed(contract(records))

    assert pairs.relation("x", "mix", lanes) == {"kind": "primary_parent", "generations": 1}
    assert pairs.relation("y", "mix", lanes) == {"kind": "parent", "generations": 1}
    assert pairs.relation("root", "kid", lanes) == {"kind": "ancestor", "generations": 3}
    assert pairs.relation("kid", "y", lanes) == {"kind": "descendant", "generations": 2}
    assert pairs.relation("x", "y", lanes)["kind"] == "unrelated"


# N = 200, exactly representable values (multiples of 1/8 on a quarter grid).


def big(direction, gains):
    sign = -1 if direction == "min" else 1
    a = {f"s{i:03d}": i * 0.25 for i in range(200)}
    b = {k: a[k] + sign * gains[k] for k in a}
    return a, b


def test_two_hundred_slices_one_dominant_slice_makes_a_fragile_win():
    for direction in ("max", "min"):
        gains = {f"s{i:03d}": -0.125 for i in range(200)}
        gains["s150"] = 30.0  # mean gain (30 - 199 * 0.125) / 200 = 0.0256 >= 0.015625
        a, b = big(direction, gains)
        out = compare(two_lanes(a, b, direction=direction, epsilon=0.015625), "a", "b")

        paired = out["paired"]
        assert (paired["m"], paired["wins"], paired["ties"], paired["losses"]) == (200, 1, 0, 199), direction
        assert paired["aggregate"]["outcome"] == "win"
        assert paired["stability"]["k"] == 199 and paired["stability"]["flips"] == ["s150"]
        assert [r["name"] for r in paired["top_movers"]["gains"]] == ["s150"]
        assert [r["name"] for r in paired["top_movers"]["losses"]] == ["s000", "s001", "s002"]  # ties by name


def test_two_hundred_slices_a_broad_win_survives_every_leave_one_out_and_ties_respect_epsilon():
    for direction in ("max", "min"):
        gains = {}
        for i in range(200):
            gains[f"s{i:03d}"] = 0.25 if i < 120 else -0.125 if i < 170 else 0.0625  # 0.0625 < eps: tie
        a, b = big(direction, gains)
        out = compare(two_lanes(a, b, direction=direction, epsilon=0.125), "a", "b")

        paired = out["paired"]
        assert (paired["wins"], paired["ties"], paired["losses"]) == (120, 30, 50), direction
        assert paired["stability"]["status"] == "ok" and (paired["stability"]["k"], paired["stability"]["m"]) == (200, 200)
        assert paired["stability"]["flips"] == []
        assert [r["name"] for r in paired["top_movers"]["gains"]] == ["s000", "s001", "s002"]


def test_the_comparison_is_deterministic_and_does_not_mutate_its_input():
    import copy

    data = two_lanes(A6, oriented(A6, GAINS6, "max"), epsilon=EPS)
    lanes = assessed(data)
    before = copy.deepcopy(lanes)

    first = pairs.compare_lanes(lanes["a"], lanes["b"], "max", EPS, lanes)
    second = pairs.compare_lanes(lanes["a"], lanes["b"], "max", EPS, lanes)

    assert first == second and lanes == before
