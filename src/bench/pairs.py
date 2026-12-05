"""Ticket 08: pair attribution, "What did this branch buy?" (SPEC rule 6).

Pure: two *assessed* lanes (the dicts `projection.assess_lanes` returns, which
carry `estimate`, `guard_results` and `seal_scope`) plus the Contract's
`direction` and `epsilon` in, one plain comparison dict out. No I/O.

`a` is the comparison lane (by default `b`'s primary parent), `b` the lane
being explained: every number answers "what did `b` buy over `a`?".

Definitions (each one is exact; the tests pin them):

* **gain** — a difference oriented by `direction`: `b - a` when maximising,
  `a - b` when minimising. Positive gain always means `b` is better, so the
  reader can tell "better" from "bigger". `delta` is the raw `b - a`.
* **outcome** of one comparison (`judge`): `win` when
  `projection.improves(b, a, direction, epsilon)`, `loss` when
  `improves(a, b, ...)`, otherwise `tie`. So a gain of exactly `epsilon` is a
  win (not a tie), a gain below `epsilon` is a tie, and with `epsilon = 0`
  only an exact equality ties. The same rule the Frontier uses.
* **shared slices** — slices both lanes' active estimates report (a slice no
  observation reported is absent, never zero). Slices on one side only are
  listed as `only_a` / `only_b` and take part in nothing paired.
* **aggregate** — the mean, over the shared slices only, of each lane's slice
  estimates (`math.fsum`). It is *not* the logged primary score, which may be
  any number the agent's evaluator produced; both verdicts are returned
  (`score.outcome` and `paired.aggregate.outcome`) with `agrees` saying
  whether they match.
* **leave-one-slice-out stability** — for each of the `m` shared slices,
  drop it and re-judge the aggregate over the remaining `m - 1` (recomputed,
  not subtracted from a total). `k` counts the drops after which `b` still
  wins. Stability is only defined when `b` wins on the full aggregate
  (`stability.status == "ok"`); when it ties or loses, the status is
  `no_aggregate_win` and `k` is None (a bare `0/m` would read as a fragile
  win), but `flips` still lists the slices whose drop would change the
  aggregate outcome.
* **fewer than 2 shared slices** — `paired.status` is
  `not_enough_shared_slices`; wins/ties/losses, movers, aggregate and
  stability are None. Per-slice rows (real numbers) are still listed.
* **across a Seal Seam** — ancestry may cross a Seam, comparisons never do.
  When the two lanes' `seal_scope` differ, each lane's own facts (score,
  slices present, guard statuses) are shown but every delta, gain, outcome,
  guard `change` and paired statistic is None, with status `cross_seal`.
* **ordering** — slice lists and rows by slice name; gainers by gain
  descending, losers by gain ascending, ties broken by name; guards in the
  Contract's order.
"""

from __future__ import annotations

import math

from bench import axes as axes_mod  # ticket 14
from bench import honesty as honesty_mod  # ticket 13
from bench import machine as machine_mod  # ticket 15
from bench import probing  # ticket 16
from bench.projection import improves

#: How many slices each of `top_movers.gains` / `top_movers.losses` lists.
TOP_MOVERS = 3

#: Paired statistics need at least this many shared slices.
MIN_SHARED = 2


def gain(b: float, a: float, direction: str) -> float:
    """`b`'s advantage over `a` in the Contract's direction (positive = better)."""
    return a - b if direction == "min" else b - a


def judge(b: float, a: float, direction: str, epsilon: float) -> str:
    """`win` / `tie` / `loss` for `b` against `a` (see the module docstring)."""
    if improves(b, a, direction, epsilon):
        return "win"
    if improves(a, b, direction, epsilon):
        return "loss"
    return "tie"


def _slice_values(lane: dict, base_slices: set[str] | None = None) -> dict:
    est = (lane.get("estimate") or {}).get("slices")
    if est is None:  # a plain lane dict: flat `slices`
        raw = {k: v for k, v in (lane.get("slices") or {}).items() if v is not None}
    else:
        raw = {name: stats["value"] for name, stats in est.items()}
    top, _ = probing.split_slice_map(raw, base_slices)
    return top


def _sub_slice_values(lane: dict, base_slices: set[str] | None = None) -> dict:
    if lane is None:
        return {}
    merged: dict[str, dict] = {}
    for parent, probes in (lane.get("sub_slices") or {}).items():
        if isinstance(probes, dict):
            merged.setdefault(parent, {}).update(probes)
    est = (lane.get("estimate") or {}).get("slices")
    raw = {k: v for k, v in (lane.get("slices") or {}).items() if v is not None} if est is None else {
        name: stats["value"] for name, stats in est.items()
    }
    _, extra = probing.split_slice_map(raw, base_slices)
    for parent, probes in extra.items():
        merged.setdefault(parent, {}).update(probes)
    return merged


def _score(lane: dict):
    return lane.get("score")


def lane_facts(lane: dict) -> dict:
    """What the card shows about one lane on its own (no comparison)."""
    return {
        "id": lane["id"],
        "entry_index": lane.get("entry_index"),
        "family": lane.get("family"),
        "parents": list(lane.get("parents") or []),
        "claim": lane.get("claim"),
        "score": _score(lane),
        "seal_scope": lane.get("seal_scope"),
        "guard_status": lane.get("guard_status"),
        "n_slices": len(_slice_values(lane)),
    }


def relation(a_id: str, b_id: str, lanes_by_id: dict) -> dict:
    """How `a` sits in `b`'s declared ancestry (all parents, transitively):
    `{"kind": same|primary_parent|parent|ancestor|descendant|unrelated,
    "generations": n|None}` (shortest declared path)."""
    if a_id == b_id:
        return {"kind": "same", "generations": 0}

    def depth(start, target):
        seen, frontier, n = {start}, [start], 0
        while frontier:
            n += 1
            nxt = []
            for lane_id in frontier:
                for parent in (lanes_by_id.get(lane_id) or {}).get("parents") or []:
                    if parent == target:
                        return n
                    if parent not in seen and parent in lanes_by_id:
                        seen.add(parent)
                        nxt.append(parent)
            frontier = nxt
        return None

    parents = (lanes_by_id.get(b_id) or {}).get("parents") or []
    if parents and parents[0] == a_id:
        return {"kind": "primary_parent", "generations": 1}
    if a_id in parents:
        return {"kind": "parent", "generations": 1}
    up = depth(b_id, a_id)
    if up is not None:
        return {"kind": "ancestor", "generations": up}
    down = depth(a_id, b_id)
    if down is not None:
        return {"kind": "descendant", "generations": down}
    return {"kind": "unrelated", "generations": None}


def compare_scores(a: dict, b: dict, direction: str, epsilon: float, comparable: bool) -> dict:
    sa, sb = _score(a), _score(b)
    out = {"a": sa, "b": sb, "delta": None, "gain": None, "outcome": None}
    if not comparable:
        out["status"] = "cross_seal"
    elif sa is None or sb is None:
        out["status"] = "a_unscored" if sa is None else "b_unscored"
    else:
        out.update(status="ok", delta=sb - sa, gain=gain(sb, sa, direction),
                   outcome=judge(sb, sa, direction, epsilon))
    return out


def guard_transitions(a: dict, b: dict, comparable: bool) -> list[dict]:
    """Per Contract guard: each lane's status and value, and the `change`
    (`same`, `fixed` fail->pass, `broke` pass->fail, `changed` otherwise,
    e.g. to or from `missing`; None across a Seal Seam)."""
    by_name_a = {g["name"]: g for g in a.get("guard_results") or []}
    names = [g["name"] for g in b.get("guard_results") or []]
    names += [n for n in by_name_a if n not in names]
    by_name_b = {g["name"]: g for g in b.get("guard_results") or []}
    out = []
    for name in names:
        ga, gb = by_name_a.get(name) or {}, by_name_b.get(name) or {}
        sa, sb = ga.get("status", "missing"), gb.get("status", "missing")
        change = None
        if comparable:
            change = ("same" if sa == sb else "fixed" if (sa, sb) == ("fail", "pass")
                      else "broke" if (sa, sb) == ("pass", "fail") else "changed")
        ref = gb or ga
        out.append({"name": name, "op": ref.get("op"), "threshold": ref.get("threshold"),
                    "a": {"status": sa, "value": ga.get("value")},
                    "b": {"status": sb, "value": gb.get("value")}, "change": change})
    return out


def _mean(values: list[float]) -> float:
    return math.fsum(values) / len(values)


def paired_stats(rows: list[dict], direction: str, epsilon: float) -> dict:
    """Win/tie/loss, movers, the shared-slice aggregate and leave-one-slice-out
    stability over per-slice `rows` (`{name, a, b, ...}`, sorted by name),
    `len(rows) >= MIN_SHARED`."""
    m = len(rows)
    counts = {"win": 0, "tie": 0, "loss": 0}
    for r in rows:
        counts[r["outcome"]] += 1
    gainers = sorted((r for r in rows if r["gain"] > 0), key=lambda r: (-r["gain"], r["name"]))
    losers = sorted((r for r in rows if r["gain"] < 0), key=lambda r: (r["gain"], r["name"]))
    mean_a, mean_b = _mean([r["a"] for r in rows]), _mean([r["b"] for r in rows])
    outcome = judge(mean_b, mean_a, direction, epsilon)
    held, flips = [], []
    for i, r in enumerate(rows):
        rest = rows[:i] + rows[i + 1:]
        drop = judge(_mean([x["b"] for x in rest]), _mean([x["a"] for x in rest]), direction, epsilon)
        if drop == "win":
            held.append(r["name"])
        if drop != outcome:
            flips.append(r["name"])
    if outcome == "win":
        stability = {"status": "ok", "k": len(held), "m": m, "held": held, "flips": flips}
    else:
        stability = {"status": "no_aggregate_win", "k": None, "m": m, "held": [], "flips": flips}
    pick = lambda r: {"name": r["name"], "a": r["a"], "b": r["b"], "delta": r["delta"], "gain": r["gain"]}  # noqa: E731
    return {
        "status": "ok",
        "m": m,
        "wins": counts["win"], "ties": counts["tie"], "losses": counts["loss"],
        "top_movers": {"gains": [pick(r) for r in gainers[:TOP_MOVERS]],
                       "losses": [pick(r) for r in losers[:TOP_MOVERS]]},
        "aggregate": {"of": "mean_of_shared_slices", "a": mean_a, "b": mean_b,
                      "delta": mean_b - mean_a, "gain": gain(mean_b, mean_a, direction), "outcome": outcome},
        "stability": stability,
    }


def _no_paired(status: str, m: int) -> dict:
    return {"status": status, "m": m, "wins": None, "ties": None, "losses": None,
            "top_movers": None, "aggregate": None, "stability": None}


def compare_lanes(a: dict | None, b: dict, direction: str = "max", epsilon: float = 0.0,
                  lanes_by_id: dict | None = None, missing_a_status: str = "no_parent",
                  src_texts: dict | None = None, guards: list[dict] = (),
                  machines: dict | None = None) -> dict:
    """The pair comparison: what did `b` buy over `a`?

    `a` may be None (no comparison lane: `b` has no parent, or its parent was
    never logged); `missing_a_status` names why. Returns:

        {"status": ok | cross_seal | same_lane | no_parent | parent_not_logged,
         "comparable": bool, "direction", "epsilon",
         "relation": {kind, generations} | None,
         "lanes": {"a": facts | None, "b": facts},
         "seal": {"a", "b", "same"},
         "score": {status, a, b, delta, gain, outcome},
         "guards": [{name, op, threshold, a: {status, value}, b: {...}, change}],
         "slices": {"shared": [...], "only_a": [...], "only_b": [...],
                    "n_shared", "rows": [{name, a, b, delta, gain, outcome}]},
         "paired": {status, m, wins, ties, losses, top_movers: {gains, losses},
                    aggregate: {of, a, b, delta, gain, outcome},
                    stability: {status, k, m, held, flips}},
         "agrees": bool | None}

    `agrees` says whether the logged-score outcome matches the shared-slice
    aggregate outcome (None unless both exist).
    """
    direction = direction or "max"
    epsilon = epsilon or 0.0
    lanes_by_id = lanes_by_id or {}
    base_slices = probing.base_slice_names([*(lanes_by_id.values()), b, *([a] if a else [])])
    vb = _slice_values(b, base_slices)
    sub_b = _sub_slice_values(b, base_slices)
    if a is None:
        empty = {"a": None, "b": _score(b), "delta": None, "gain": None, "outcome": None,
                 "status": missing_a_status}
        axis_diff = axes_mod.compare_axes(None, b, list(lanes_by_id.values()), src_texts=src_texts)
        mach_b = (machines or {}).get(b["id"]) if machines is not None else b.get("machine")
        return {"status": missing_a_status, "comparable": False, "direction": direction, "epsilon": epsilon,
                "relation": None, "lanes": {"a": None, "b": lane_facts(b)},
                "seal": {"a": None, "b": b.get("seal_scope"), "same": None},
                "score": empty, "guards": guard_transitions({}, b, False),
                "slices": {"shared": [], "only_a": [], "only_b": sorted(vb), "n_shared": 0, "rows": []},
                "sub_slices": probing.compare_sub_slices({}, sub_b, False),
                "paired": _no_paired(missing_a_status, 0), "agrees": None,
                "single_slice_alarm": None,
                "axis_diff": axis_diff,
                "machine": machine_mod.compare_machines(
                    None, mach_b, axis_diff, a_id=None, b_id=b["id"], src_texts=src_texts
                ) if mach_b is not None else None}
    va = _slice_values(a, base_slices)
    sub_a = _sub_slice_values(a, base_slices)
    same_lane = a["id"] == b["id"]
    same_seal = a.get("seal_scope") == b.get("seal_scope")
    comparable = same_seal and not same_lane
    status = "same_lane" if same_lane else "ok" if same_seal else "cross_seal"
    shared = sorted(set(va) & set(vb))
    rows = []
    if comparable:
        for name in shared:
            rows.append({"name": name, "a": va[name], "b": vb[name], "delta": vb[name] - va[name],
                         "gain": gain(vb[name], va[name], direction),
                         "outcome": judge(vb[name], va[name], direction, epsilon)})
    if not comparable:
        paired = _no_paired(status, len(shared))
    elif len(shared) < MIN_SHARED:
        paired = _no_paired("not_enough_shared_slices", len(shared))
    else:
        paired = paired_stats(rows, direction, epsilon)
    score = compare_scores(a, b, direction, epsilon, comparable)
    if same_lane:
        score["status"] = "same_lane"
    agg = paired.get("aggregate")
    agrees = (score["outcome"] == agg["outcome"]) if agg and score["outcome"] else None
    axis_diff = axes_mod.compare_axes(a, b, list(lanes_by_id.values()), src_texts=src_texts)
    mach_a = (machines or {}).get(a["id"]) if machines is not None else a.get("machine")
    mach_b = (machines or {}).get(b["id"]) if machines is not None else b.get("machine")
    return {
        "status": status,
        "comparable": comparable,
        "direction": direction,
        "epsilon": epsilon,
        "relation": relation(a["id"], b["id"], lanes_by_id),
        "lanes": {"a": lane_facts(a), "b": lane_facts(b)},
        "seal": {"a": a.get("seal_scope"), "b": b.get("seal_scope"), "same": same_seal},
        "score": score,
        "guards": guard_transitions(a, b, comparable),
        "slices": {"shared": shared, "only_a": sorted(set(va) - set(vb)), "only_b": sorted(set(vb) - set(va)),
                   "n_shared": len(shared), "rows": rows},
        "sub_slices": probing.compare_sub_slices(sub_a, sub_b, comparable),
        "paired": paired,
        "agrees": agrees,
        "single_slice_alarm": honesty_mod.single_slice_alarm_for_pair(
            a, b, direction=direction, epsilon=epsilon, guards=guards
        ) if comparable else None,
        "axis_diff": axis_diff,
        "machine": machine_mod.compare_machines(
            mach_a, mach_b, axis_diff, a_id=a["id"], b_id=b["id"], src_texts=src_texts
        ) if (mach_a is not None or mach_b is not None) else None,
    }
