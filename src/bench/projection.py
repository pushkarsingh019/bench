"""Pure projections: plain slab data in, derived views out.

Every function here takes plain dicts/lists (the shape `Store.read()` returns)
and returns plain data. No I/O, no clocks, no globals — so the projection seam
(`tests/test_projection.py`) can test them directly, and "as of this lane"
(ticket 07) can re-run them over a prefix of the log.

A slab, as plain data:

    {"meta": {...}, "seals": [...], "lane_records": [...], "chapters": [...],
     "tickets": [...], "directives": [...], "tiers": {"order": [...], "family_tier": {...}}}

Extension points for later tickets (add functions beside these; keep
`project_slab` the one place that assembles the UI view):

* `lane_estimate` / `guard_results` / `holdout_status` / `ineligibility` /
  `frontiers` / `spine` / `frontier_and_spine` — ticket 03 (see its section).
  `ineligibility` is the one Frontier-eligibility hook (tickets 02 and 10).
* `eval_timeline` / `wave_segments` / `segment_stats` / `budget_accounting` /
  `score_scales` — ticket 06 (see its section); Tiers live in `bench.tiers`.
  `standing_directives`, `steer_count` — tickets 10-11.
"""

from __future__ import annotations

import difflib
import math
import zlib

from bench import axes as axes_mod  # ticket 14
from bench import directives as directives_mod  # ticket 10
from bench import honesty as honesty_mod  # ticket 13
from bench import machine as machine_mod  # ticket 15
from bench import probes as probes_mod  # ticket 17
from bench import probing  # ticket 16
from bench import tiers as tiers_mod
from bench.directives import fold_directives  # noqa: F401  ticket 10: re-exported as projection.fold_directives
from bench.stratigraphy import stratigraphy  # ticket 07
from bench.temporal import slab_as_of  # noqa: F401  ticket 07: re-exported as projection.slab_as_of

UNSORTED = "unsorted"


# --- lanes -----------------------------------------------------------------


def fold_lanes(lane_records: list[dict]) -> list[dict]:
    """Fold the append-only `lanes.jsonl` records into one dict per Lane,
    ordered by `entry_index`, each carrying its Observations in order."""
    lanes: dict[str, dict] = {}
    for rec in lane_records:
        if rec.get("type") == "lane":
            lane = {k: v for k, v in rec.items() if k != "type"}
            lane["observations"] = []
            lanes[rec["id"]] = lane
    for rec in lane_records:
        if rec.get("type") == "observation" and rec.get("lane_id") in lanes:
            obs = {k: v for k, v in rec.items() if k not in ("type", "request_hash")}
            lanes[rec["lane_id"]]["observations"].append(obs)
    out = sorted(lanes.values(), key=lambda lane: lane["entry_index"])
    base_slices = probing.base_slice_names(out)
    for lane in out:
        # Ticket 03: the active estimate (eval mean, superseded by a recheck).
        # `score`/`slices`/`guards` stay flat for simple readers; the stats
        # (mean, min, max, n_obs, source) live under `estimate`. Scoped to the
        # lane's logged `seal` here; `assess_lanes` re-scopes to `seal_scope`.
        settle_estimate(lane, lane.get("seal"), base_slices)
        lane["stale_seal"] = stale_seal(lane)  # ticket 02
        directives_mod.apply_verdict(lane)  # ticket 10: stamped at log time, SEAL_DRIFT derived
    return out


def scored_evals(lane: dict) -> list[dict]:
    return [o for o in lane.get("observations", []) if o.get("kind") == "eval" and o.get("score") is not None]


def primary_score(lane: dict) -> float | None:
    """The lane's active primary estimate (ticket 03): the mean of its scored
    `eval` observations, superseded by its latest `recheck`. See `lane_estimate`."""
    score = lane_estimate(lane)["score"]
    return score["value"] if score else None


def eval_count(lanes: list[dict]) -> int:
    """How many lanes have at least one scored `eval` observation (CONTEXT.md:
    "Only lanes with scored `eval` observations increment `eval_count`").

    The one place this rule lives. Unscored (diagnostic/autopsy) lanes take an
    `entry_index` but add nothing here, and re-logging a lane that is already
    scored does not add a second look. Seal-blind on purpose: a scored `eval`
    logged under another Seal (`is_cross_seal`) is still a look, so a lane
    whose only scored evals are cross-Seal counts here while its own-Seal
    estimate stays unscored and off the Frontier.
    """
    return sum(1 for lane in lanes if scored_evals(lane))


def entry_count(lanes: list[dict]) -> int:
    return len(lanes)


def best_lane(lanes: list[dict], direction: str = "max") -> dict | None:
    """The best primary score in the Contract's direction (ties: earliest entry).

    Ticket 03's Frontier adds guards, epsilon and Seal scoping on top; this is
    the raw best that the multiplicity header shows until then.
    """
    scored = [lane for lane in lanes if lane.get("score") is not None]
    if not scored:
        return None
    sign = -1 if direction == "min" else 1
    return max(scored, key=lambda lane: (sign * lane["score"], -lane["entry_index"]))


# --- tiers -----------------------------------------------------------------


#: Ticket 06: a Tier is a named display strip holding a set of exact logged
#: family ids; the layout model and its edits live in `bench.tiers` (pure).
#: `tiers_doc` below is `tiers.json` in either stored shape.


def tier_order(tiers_doc: dict) -> list[str]:
    return tiers_mod.names(tiers_mod.normalize(tiers_doc))


def tier_of(lane: dict, tiers_doc: dict) -> str:
    """Which display Tier a lane sits in. Display only: never touches `family`."""
    return tiers_mod.tier_of_family(lane.get("family"), tiers_mod.normalize(tiers_doc))


def tier_families(tiers_doc: dict, name: str, lanes: list[dict] = ()) -> list[str]:
    """The exact family ids Tier `name` covers now (ticket 10 freezes this
    list into a Cut at Send). For `unsorted`: the logged families of `lanes`
    that no Tier holds."""
    return tiers_mod.families_of(tiers_mod.normalize(tiers_doc), name, {lane.get("family") for lane in lanes})


def group_by_tier(lanes: list[dict], tiers_doc: dict) -> list[dict]:
    """Tiers in display order, each listing its lane ids by `entry_index` and
    the family ids it covers. Every declared tier and `unsorted` appear, even
    when empty."""
    layout = tiers_mod.normalize(tiers_doc)
    groups = {name: [] for name in tiers_mod.names(layout)}
    for lane in lanes:
        groups[tiers_mod.tier_of_family(lane.get("family"), layout)].append(lane["id"])
    logged = {lane.get("family") for lane in lanes}
    return [{"name": name, "lane_ids": ids, "inbox": name == UNSORTED,
             "families": tiers_mod.families_of(layout, name, logged)} for name, ids in groups.items()]


# --- multiplicity ----------------------------------------------------------


def steer_count(directives: list[dict]) -> int:
    """How many times the user pressed Send. Tickets 10-11 write those records."""
    return sum(1 for d in directives if d.get("type") == "send")


def standing_directives(directives: list[dict]) -> list[dict]:
    """Directives an agent must heed now: the active ones, in the shape
    `bench steer` / `check` / `log` deliver (ticket 10, `bench.directives`)."""
    return directives_mod.standing(directives)


def format_score(value) -> str:
    if value is None:
        return "—"
    return f"{value:.4g}"


def multiplicity(meta: dict, seals: list[dict], lanes: list[dict], directives: list[dict],
                 slab_probes: dict | None = None) -> dict:
    """The honest multiplicity header: `best · evals k/N · m steers [· p probe-looks] · seal s`.

    `best` is the reigning Frontier leader of the active Seal (ticket 03), so
    it respects guards, `epsilon`, holdout overturns and Seal Seams.
    `probe_looks` counts unique `test`-scope probe artifacts (ticket 17)
    without altering `eval_count` or Budget enforcement."""
    leader_id = frontier_and_spine(lanes, seals, meta)["leader"]
    best = next((lane for lane in lanes if lane["id"] == leader_id), None)
    evals = eval_count(lanes)
    budget = meta.get("budget")
    steers = steer_count(directives)
    probe_looks = probes_mod.count_probe_looks(lanes, slab_probes)
    seal = seals[-1]["seal"] if seals else None
    parts = [
        f"best {format_score(best['score'] if best else None)}",
        f"evals {evals}/{budget}" if budget else f"evals {evals}",
        f"{steers} steer" + ("" if steers == 1 else "s"),
    ]
    if probe_looks > 0:
        parts.append(f"{probe_looks} probe-looks")
    parts.append(f"seal {seal}" if seal is not None else "unsealed")
    return {
        "best": best["score"] if best else None,
        "best_lane": best["id"] if best else None,
        "eval_count": evals,
        "entry_count": entry_count(lanes),
        "budget": budget,
        "steers": steers,
        "probe_looks": probe_looks,
        "seal": seal,
        "text": " · ".join(parts),
    }


# --- 03: observations, guards, Frontier & Spine ---------------------------
#
# Every function below is pure and takes plain data, so "as of entry k"
# (ticket 07) is the same call over a prefix of `lane_records` (and the seals
# with `started_at_entry <= k`); nothing here special-cases time.

#: Observation kinds that feed the active primary estimate. `holdout` never does.
PRIMARY_KINDS = ("eval", "recheck")

#: Float slack when comparing an improvement against `epsilon`.
EPSILON_SLACK = 1e-12


def aggregate(values: list[float]) -> dict | None:
    """`{mean, min, max, n_obs}` over the values actually reported (None if none)."""
    if not values:
        return None
    return {"mean": math.fsum(values) / len(values), "min": min(values), "max": max(values),
            "n_obs": len(values)}


def estimate_basis(observations: list[dict], reports) -> list[dict]:
    """The observations behind one measure's active estimate.

    Only `eval`/`recheck` observations that report the measure (`reports(obs)`)
    count. The latest `recheck` reporting it supersedes everything before it;
    `eval`s logged after that recheck join the new basis. Without a recheck,
    the basis is every reporting `eval`.
    """
    reporting = [o for o in observations if o.get("kind") in PRIMARY_KINDS and reports(o)]
    rechecks = [i for i, o in enumerate(reporting) if o.get("kind") == "recheck"]
    return reporting[rechecks[-1]:] if rechecks else reporting


def _measure(observations: list[dict], read) -> dict | None:
    basis = estimate_basis(observations, lambda o: read(o) is not None)
    stats = aggregate([read(o) for o in basis])
    if stats is None:
        return None
    stats["value"] = stats["mean"]
    stats["source"] = basis[0].get("kind")
    stats["obs_indexes"] = [o.get("obs_index") for o in basis]
    return stats


def lane_estimate(lane: dict) -> dict:
    """The lane's active estimate per measure: `{"score": stats|None, "slices": {name: stats}}`.

    `stats` is `{value, mean, min, max, n_obs, source, obs_indexes}`; `value`
    is the mean of the basis (see `estimate_basis`). Each slice keeps its own
    `n_obs`; a slice no observation reported is absent, never zero.
    Cross-Seal observations never count (see `own_observations`).
    """
    observations = own_observations(lane)
    names: list[str] = []
    for obs in observations:
        if obs.get("kind") in PRIMARY_KINDS:
            names.extend(name for name in (obs.get("slices") or {}) if name not in names)
    slices = {}
    for name in names:
        stats = _measure(observations, lambda o, n=name: (o.get("slices") or {}).get(n))
        if stats is not None:
            slices[name] = stats
    return {"score": _measure(observations, lambda o: o.get("score")), "slices": slices}


def active_guard_values(lane: dict) -> dict:
    """Each reported guard's latest value on the active basis (holdouts and
    cross-Seal observations excluded)."""
    observations = own_observations(lane)
    names: list[str] = []
    for obs in observations:
        if obs.get("kind") in PRIMARY_KINDS:
            names.extend(name for name in (obs.get("guards") or {}) if name not in names)
    values = {}
    for name in names:
        basis = estimate_basis(observations, lambda o, n=name: n in (o.get("guards") or {}))
        if basis:
            values[name] = basis[-1]["guards"][name]
    return values


_COMPARE = {
    ">=": lambda v, t: v >= t, "<=": lambda v, t: v <= t, ">": lambda v, t: v > t,
    "<": lambda v, t: v < t, "==": lambda v, t: v == t, "!=": lambda v, t: v != t,
}


def guard_check(guard: dict, value) -> str:
    """One user-owned threshold against one reported value: `pass`, `fail` or `missing`.

    Only booleans and numbers are guard values (the store rejects anything
    else, so an agent-typed verdict string never reaches here). A boolean
    threshold needs a boolean value and `==`/`!=`; a numeric threshold needs a
    number. Any type mismatch fails (Python would read `True >= 0.15` as true).
    """
    if value is None:
        return "missing"
    threshold, op = guard.get("value"), guard.get("op")
    if isinstance(threshold, bool) != isinstance(value, bool) or op not in _COMPARE:
        return "fail"
    if isinstance(threshold, bool) and op not in ("==", "!="):
        return "fail"
    if not isinstance(value, (int, float)) or not isinstance(threshold, (int, float)):
        return "fail"
    return "pass" if _COMPARE[op](value, threshold) else "fail"


def _overall(statuses: list[str]) -> str:
    if not statuses:
        return "none"
    if "fail" in statuses:
        return "fail"
    return "missing" if "missing" in statuses else "pass"


def guard_results(lane: dict, guards: list[dict]) -> dict:
    """The Contract's guards over the lane's active basis (holdouts excluded).

    Per guard, the basis is `estimate_basis` over observations reporting it;
    the guard fails if any value in that basis fails (so a later `recheck`
    reporting a passing value clears an earlier failing `eval`). Returns
    `{"status": pass|fail|missing|none, "results": [...]}`; `none` means the
    Contract declares no guards. Cross-Seal observations never count.
    """
    observations = own_observations(lane)
    results = []
    for guard in guards:
        name = guard["name"]
        basis = estimate_basis(observations, lambda o, n=name: n in (o.get("guards") or {}))
        checks = [guard_check(guard, o["guards"][name]) for o in basis]
        status = _overall(checks) if checks else "missing"
        results.append({"name": name, "op": guard["op"], "threshold": guard["value"],
                        "value": basis[-1]["guards"][name] if basis else None,
                        "status": status, "n_obs": len(basis)})
    return {"status": _overall([r["status"] for r in results]), "results": results}


def holdout_status(lane: dict, guards: list[dict]) -> dict:
    """The lane's `holdout` observations, each checked against the Contract's guards.

    A holdout that fails any guard marks the lane `failed` (`holdout_failed`)
    for good: observations append, so a later passing holdout does not erase
    the failure. A guard a holdout does not report is `missing`, not a failure.
    A holdout logged under another Seal is judged by nothing here.
    """
    entries = []
    for obs in own_observations(lane):
        if obs.get("kind") != "holdout":
            continue
        reported = obs.get("guards") or {}
        failed = [g["name"] for g in guards if guard_check(g, reported.get(g["name"])) == "fail"]
        entries.append({"obs_index": obs.get("obs_index"), "score": obs.get("score"),
                        "guards": reported, "failed_guards": failed, "failed": bool(failed)})
    failed_guards = list(dict.fromkeys(name for e in entries for name in e["failed_guards"]))
    return {"n_obs": len(entries), "failed": bool(failed_guards), "failed_guards": failed_guards,
            "score": entries[-1]["score"] if entries else None, "observations": entries}


def seal_at(entry_index: int, seals: list[dict]):
    """The Seal open at `entry_index`: the latest with `started_at_entry <= entry_index`."""
    current = None
    for seal in sorted(seals, key=lambda s: s.get("started_at_entry", 1)):
        if seal.get("started_at_entry", 1) <= entry_index:
            current = seal["seal"]
    return current


def lane_seal(lane: dict, seals: list[dict]):
    """Which Seal's comparisons a lane belongs to. Derived from the Seal
    boundaries (so it works on any prefix); falls back to the lane's logged
    `seal` when no boundaries are given. `None` means unsealed."""
    if seals:
        return seal_at(lane["entry_index"], seals)
    return lane.get("seal")


# Cross-Seal observations. A lane belongs to one Seal for good (its
# `seal_scope`). Re-logging it after the Contract changed appends an
# Observation whose `seal` differs: kept in the lane's history and marked
# `cross_seal`, but never in its estimate, guards or holdout judgement, since
# score comparisons never cross a Seal Seam. To compete under the new Seal the
# agent logs a new lane declaring the old one as a parent. Only the recorded
# `obs["seal"]` and the lane's scope are compared (never the `seals` list), so
# this is safe over any prefix of the record stream.


def is_cross_seal(obs: dict, scope) -> bool:
    """Was this Observation logged under a Seal other than `scope`? An
    Observation without a `seal` field (logged before ticket 02) belongs to
    its lane's own Seal; an explicit `seal: None` means logged unsealed."""
    return "seal" in obs and obs["seal"] != scope


def mark_cross_seal(observations: list[dict], scope) -> list[dict]:
    """New Observation dicts, each stamped `cross_seal: bool` against `scope`."""
    return [{**obs, "cross_seal": is_cross_seal(obs, scope)} for obs in observations]


def own_observations(lane: dict) -> list[dict]:
    """The lane's Observations minus those stamped `cross_seal`, in order. The
    estimate, guard and holdout functions read only these."""
    return [obs for obs in lane.get("observations", []) if not obs.get("cross_seal")]


def settle_estimate(lane: dict, scope, base_slices: set[str] | None = None) -> dict:
    """(Re)derive, in place, the lane's estimate fields scoped to Seal `scope`:
    `observations` (re-stamped copies), `cross_seal_count`, `estimate`,
    `score`, `scored`, `slices`, `sub_slices`, `guards`. Returns the lane."""
    lane["observations"] = mark_cross_seal(lane.get("observations", []), scope)
    lane["cross_seal_count"] = sum(1 for obs in lane["observations"] if obs["cross_seal"])
    est = lane_estimate(lane)
    known = base_slices if base_slices is not None else probing.base_slice_names([lane])
    top_est, sub_est = probing.split_slice_map(est["slices"], known)
    est["slices"] = top_est
    est["sub_slices"] = sub_est
    lane["estimate"] = est
    score = est["score"]
    lane["score"] = score["value"] if score else None
    lane["scored"] = lane["score"] is not None
    lane["slices"] = {name: stats["value"] for name, stats in top_est.items()}
    lane["sub_slices"] = {
        parent: {probe: stats["value"] for probe, stats in probes.items()}
        for parent, probes in sub_est.items()
    }
    lane["guards"] = active_guard_values(lane)
    return lane


def ineligibility(lane: dict, exclusions: dict | None = None) -> list[str]:
    """Why an assessed lane may not sit on the Frontier (empty list = eligible).

    The one eligibility hook. Built in: `unscored`, `guard_fail`,
    `guard_missing` (a Contract guard the active basis never reported),
    `holdout_failed`. Also honoured when present on the lane: `verdict ==
    "violated"` (ticket 10) and a truthy `stale_seal` (ticket 02). Callers may
    add more as plain data: `exclusions = {lane_id: [reason, ...]}`.
    """
    reasons = []
    if lane.get("score") is None:
        reasons.append("unscored")
    status = lane.get("guard_status")
    if status == "fail":
        reasons.append("guard_fail")
    elif status == "missing":
        reasons.append("guard_missing")
    if lane.get("holdout_failed"):
        reasons.append("holdout_failed")
    # Ticket 10: a lane `violated` only by SEAL_DRIFT is reported once, as `stale_seal`.
    if lane.get("verdict") == "violated" and (not lane.get("stale_seal") or any(
            r.get("code") != "SEAL_DRIFT" for r in lane.get("verdict_reasons") or [])):
        reasons.append("violated")
    if lane.get("stale_seal"):
        reasons.append("stale_seal")
    for reason in (exclusions or {}).get(lane["id"], []):
        if reason not in reasons:
            reasons.append(reason)
    return reasons


def assess_lanes(lanes: list[dict], seals: list[dict], guards: list[dict],
                 exclusions: dict | None = None) -> list[dict]:
    """Folded lanes plus their standing: guard results, holdout status, Seal
    scope and Frontier eligibility. Returns new dicts; the input is untouched."""
    base_slices = probing.base_slice_names(lanes)
    out = []
    for lane in lanes:
        lane = dict(lane)
        # The Seal scope first: the estimate, guards and holdouts below use
        # only the observations logged under it (see `own_observations`).
        lane["seal_scope"] = lane_seal(lane, seals)
        if "estimate" not in lane or lane.get("observations"):
            settle_estimate(lane, lane["seal_scope"], base_slices)
        checked = guard_results(lane, guards)
        lane["guard_status"] = checked["status"]
        lane["guard_results"] = checked["results"]
        lane["holdout"] = holdout_status(lane, guards)
        lane["holdout_failed"] = lane["holdout"]["failed"]
        lane["ineligible_reasons"] = ineligibility(lane, exclusions)
        lane["eligible"] = not lane["ineligible_reasons"]
        out.append(lane)
    return out


def improves(new: float, old: float, direction: str, epsilon: float) -> bool:
    """Does `new` beat `old` by at least `epsilon` in the Contract's direction?
    A tie never improves, even when `epsilon` is 0."""
    delta = new - old if direction != "min" else old - new
    return delta > 0 and delta + EPSILON_SLACK >= (epsilon or 0.0)


def frontier_walk(lanes: list[dict], direction: str = "max", epsilon: float = 0.0) -> list[str]:
    """The Frontier over already-eligible lanes of one Seal: walking in
    `entry_index` order, a lane joins when it beats the previous leader by at
    least `epsilon`. The last id is the reigning leader."""
    leaders: list[str] = []
    best = None
    for lane in sorted(lanes, key=lambda lane: lane["entry_index"]):
        if lane.get("score") is None:
            continue
        if best is None or improves(lane["score"], best, direction, epsilon):
            leaders.append(lane["id"])
            best = lane["score"]
    return leaders


def frontiers(assessed: list[dict], seals: list[dict], direction: str = "max", epsilon: float = 0.0,
              ignore: tuple = ()) -> list[dict]:
    """One Frontier per Seal (comparisons never cross a Seal Seam), in Seal order.

    Every Seal in `seals` appears, even with no lanes yet. `ignore` lists
    ineligibility reasons to disregard (used to ask "who would lead without
    holdout failures?" for the overturn).
    """
    scopes = [s["seal"] for s in sorted(seals, key=lambda s: s.get("started_at_entry", 1))]
    for lane in assessed:
        if lane["seal_scope"] not in scopes:
            scopes.append(lane["seal_scope"])
    if not scopes:
        scopes = [None]
    out = []
    for scope in scopes:
        eligible = [lane for lane in assessed if lane["seal_scope"] == scope
                    and not [r for r in lane["ineligible_reasons"] if r not in ignore]]
        ids = frontier_walk(eligible, direction, epsilon)
        out.append({"seal": scope, "lane_ids": ids, "leader": ids[-1] if ids else None})
    return out


def spine(leader_id: str | None, lanes: list[dict]) -> dict:
    """The declared ancestry chain leading to `leader_id`.

    `lane_ids` follows each lane's primary (first) declared parent from the
    root to the leader; ancestry may cross Seal Seams. `closure` is every
    logged declared ancestor (all parents, transitively) plus the leader, in
    entry order. Parents never logged are listed in `unknown_parents`; the
    chain stops there. Cycles stop the walk.
    """
    if leader_id is None:
        return {"leader": None, "lane_ids": [], "closure": [], "unknown_parents": []}
    by_id = {lane["id"]: lane for lane in lanes}
    chain, seen, unknown = [], set(), []
    current = leader_id
    while current is not None and current in by_id and current not in seen:
        seen.add(current)
        chain.append(current)
        parents = by_id[current].get("parents") or []
        current = parents[0] if parents else None
        if current is not None and current not in by_id:
            unknown.append(current)
    closure, stack = set(), [leader_id]
    while stack:
        lane_id = stack.pop()
        if lane_id in closure or lane_id not in by_id:
            if lane_id not in by_id and lane_id not in unknown:
                unknown.append(lane_id)
            continue
        closure.add(lane_id)
        stack.extend(by_id[lane_id].get("parents") or [])
    ordered = sorted(closure, key=lambda i: by_id[i]["entry_index"])
    return {"leader": leader_id, "lane_ids": list(reversed(chain)), "closure": ordered,
            "unknown_parents": unknown}


def active_seal_of(seals: list[dict]):
    """The Seal new lanes land under: the one that started last (`None` if unsealed)."""
    if not seals:
        return None
    return max(seals, key=lambda s: (s.get("started_at_entry", 1), s["seal"]))["seal"]


def frontier_and_spine(lanes: list[dict], seals: list[dict], meta: dict,
                       exclusions: dict | None = None) -> dict:
    """Frontier (per Seal) and the Spine of the active Seal's reigning leader.

    `lanes` are folded (or assessed) lanes; `meta` supplies `direction`,
    `epsilon` and the Contract `guards`. The active Seal is the latest one in
    `seals` (`None` when unsealed). Returns:

        {"lanes": [assessed lanes with frontier/leader/spine/overturned flags],
         "frontiers": [{"seal", "lane_ids", "leader"}, ...],
         "active_seal", "frontier": [ids], "leader": id | None,
         "spine": {"leader", "lane_ids", "closure", "unknown_parents",
                   "overturned_from": id | None}}

    `overturned_from` names the lane that would reign if holdout failures were
    ignored, when a holdout failure displaced it.
    """
    direction = meta.get("direction") or "max"
    epsilon = meta.get("epsilon") or 0.0
    assessed = assess_lanes(lanes, seals, meta.get("guards") or [], exclusions)
    per_seal = frontiers(assessed, seals, direction, epsilon)
    unvetoed = frontiers(assessed, seals, direction, epsilon, ignore=("holdout_failed",))
    active_seal = active_seal_of(seals)
    active = next(f for f in per_seal if f["seal"] == active_seal) if seals else per_seal[-1]
    leader = active["leader"]
    would_be = next(f for f in unvetoed if f["seal"] == active["seal"])["leader"]
    trace = spine(leader, assessed)
    trace["overturned_from"] = would_be if would_be != leader else None
    on_frontier = {i for f in per_seal for i in f["lane_ids"]}
    leaders = {f["leader"] for f in per_seal if f["leader"]}
    displaced = {i for f in unvetoed for i in f["lane_ids"]}
    on_spine = set(trace["lane_ids"])
    for lane in assessed:
        lane["frontier"] = lane["id"] in on_frontier
        lane["leader"] = lane["id"] in leaders
        lane["spine"] = lane["id"] in on_spine
        lane["overturned"] = lane["holdout_failed"] and lane["id"] in displaced
    return {"lanes": assessed, "frontiers": per_seal, "active_seal": active["seal"],
            "frontier": active["lane_ids"], "leader": leader, "spine": trace}


# --- 02: Seals & Seal Seams -------------------------------------------------
#
# A lane belongs to the Seal open at its `entry_index` (`lane_seal`, ticket
# 03; also logged on the lane record as `seal`). Every Observation records the
# Seal it was logged under (`seal`) and, when the CLI's fresh Contract hashes
# differed from that Seal, `stale_seal: {seal, seal_hash, changed, missing}`.


def stale_seal(lane: dict) -> bool:
    """Was any of this lane's Observations logged against a drifted Contract?

    The lane-level flag `ineligibility` reads (reason `stale_seal`), and the
    input ticket 10 turns into the `violated` verdict (SEAL_DRIFT)."""
    return any(obs.get("stale_seal") for obs in lane.get("observations", []))


def seal_seams(seals: list[dict]) -> list[dict]:
    """Where vertical Seal Seams fall: before the first entry of every Seal
    except a first Seal opened at entry 1. Ancestry may cross a seam; Frontier
    comparisons never do (see `frontiers`)."""
    ordered = sorted(seals, key=lambda s: (s.get("started_at_entry", 1), s["seal"]))
    return [
        {"seal": s["seal"], "at_entry": s.get("started_at_entry", 1), "hash": s["hash"],
         "changed": s.get("changed", [])}
        for i, s in enumerate(ordered) if i > 0 or s.get("started_at_entry", 1) > 1
    ]


def current_contract(meta: dict, seals: list[dict]) -> dict | None:
    """The Contract as the active Seal froze it (`meta.json` keeps the one the
    slab was opened with and is never rewritten)."""
    if seals:
        return {"manifest": seals[-1]["manifest"], "seal": seals[-1]["seal"], "hash": seals[-1]["hash"]}
    return meta.get("contract")


# --- 04: snapshotted sources, derived Complexity, unified diffs -------------
#
# Pure: bytes and strings in, numbers and strings out. A lane's *sources* are
# `{name: bytes}` (its `--src` snapshot, names as the CLI stored them); `None`
# means "no `--src` snapshot", which is different from an empty snapshot.
# Tickets 07 (stratigraphy), 08 (pair diff), 09 (Lens axes) and 10 (`--src`
# kinship) build on these; the daemon reads the bytes, these never do I/O.

#: zlib level for `zlib_bytes`. Fixed, so the number is deterministic.
ZLIB_LEVEL = 9

#: Text files larger than this (either side) are not line-diffed: difflib is
#: super-linear and a diff that size is not something a person reads.
DIFF_MAX_BYTES = 1024 * 1024


def ordered_sources(sources: dict) -> list[tuple[str, bytes]]:
    """The deterministic order of a snapshot: by name (Python string order)."""
    return sorted(sources.items(), key=lambda item: item[0])


def concat_sources(sources: dict) -> bytes:
    """The snapshot's bytes concatenated in `ordered_sources` order, with no
    separators and no names (renaming a file does not change parsimony)."""
    return b"".join(data for _, data in ordered_sources(sources))


def zlib_bytes(sources: dict) -> int:
    """Total parsimony: the zlib-compressed size (level 9) of `concat_sources`."""
    return len(zlib.compress(concat_sources(sources), ZLIB_LEVEL))


def source_text(data: bytes) -> str | None:
    """The text of a source file, or None if it is binary (a NUL byte, or not UTF-8)."""
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def source_lines(text: str) -> list[str]:
    """Lines without their endings, so a CRLF <-> LF change is not a changed line."""
    return text.splitlines()


def _nonblank(lines) -> int:
    return sum(1 for line in lines if line.strip())


def _file_diff(name: str, old: bytes | None, new: bytes | None, old_label: str, new_label: str,
               old_name: str | None = None) -> dict:
    """One file's entry in `unified_src_diff` (`old_name`: a renamed file's old name)."""
    renamed = old_name is not None and old_name != name
    old_name = old_name or name
    if old is not None and new is not None and old == new:
        if renamed:
            return {"name": name, "old_name": old_name, "status": "renamed", "added": 0, "removed": 0,
                    "text": f"--- {old_label}/{old_name}\n+++ {new_label}/{name}\n"}
        return {"name": name, "status": "unchanged", "added": 0, "removed": 0, "text": ""}
    status = "renamed" if renamed else "added" if old is None else "removed" if new is None else "modified"
    old_text = "" if old is None else source_text(old)
    new_text = "" if new is None else source_text(new)
    if old_text is None or new_text is None:
        return {"name": name, "status": status, "binary": True, "added": 0, "removed": 0,
                "text": f"Binary file {name} {status}\n"}
    if max(len(old or b""), len(new or b"")) > DIFF_MAX_BYTES:
        return {"name": name, "status": status, "skipped": "too_large", "added": 0, "removed": 0,
                "text": f"File {name} {status} (too large to diff)\n"}
    a, b = source_lines(old_text), source_lines(new_text)
    if a == b and old is not None and new is not None and not renamed:  # only line endings differ
        return {"name": name, "status": "unchanged", "added": 0, "removed": 0, "text": ""}
    added = removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if tag in ("replace", "delete"):
            removed += _nonblank(a[i1:i2])
        if tag in ("replace", "insert"):
            added += _nonblank(b[j1:j2])
    lines = difflib.unified_diff(
        a, b,
        fromfile="/dev/null" if old is None else f"{old_label}/{old_name}",
        tofile="/dev/null" if new is None else f"{new_label}/{name}",
        lineterm="",
    )
    entry = {"name": name, "status": status, "added": added, "removed": removed,
             "text": "\n".join(lines) + "\n"}
    if renamed:
        entry["old_name"] = old_name
    return entry


def unified_src_diff(old: dict | None, new: dict | None, old_label: str = "a", new_label: str = "b") -> dict:
    """The unified diff from one `--src` snapshot to another (any two lanes).

    Files are matched by name; a file only in `new` is `added`, only in `old`
    is `removed`. One exception: when each snapshot holds exactly one file and
    the names differ (`cand_k1.py` -> `cand_k2.py`), the two are paired as
    `renamed` (with `old_name`) and diffed line by line. Binary files (see `source_text`) and files over
    `DIFF_MAX_BYTES` are listed but not line-diffed and add nothing to the
    counts. `added`/`removed` count non-blank lines only; line endings are
    ignored. Returns:

        {"status": "ok" | "old_has_no_src" | "new_has_no_src",
         "text": the whole unified diff, file by file in name order,
         "files": [{"name", "status": added|removed|modified|renamed|unchanged,
                    "added", "removed", "old_name"?, "binary"?, "skipped"?}],
         "added", "removed", "diff_lines": added + removed (None unless ok)}

    Either side `None` (no snapshot) gives no diff rather than a diff against
    nothing, which would read as "everything changed".
    """
    if old is None or new is None:
        return {"status": "old_has_no_src" if old is None else "new_has_no_src", "text": "",
                "files": [], "added": 0, "removed": 0, "diff_lines": None}
    if len(old) == 1 and len(new) == 1 and set(old) != set(new):
        (old_name, old_data), (new_name, new_data) = next(iter(old.items())), next(iter(new.items()))
        files = [_file_diff(new_name, old_data, new_data, old_label, new_label, old_name=old_name)]
    else:
        files = [_file_diff(name, old.get(name), new.get(name), old_label, new_label)
                 for name in sorted(set(old) | set(new))]
    added = sum(f["added"] for f in files)
    removed = sum(f["removed"] for f in files)
    return {
        "status": "ok",
        "text": "".join(f.pop("text") for f in files),
        "files": files,
        "added": added,
        "removed": removed,
        "diff_lines": added + removed,
    }


def has_src(lane: dict) -> bool:
    """Does this lane (record or folded lane) hold a `--src` snapshot?"""
    return any(a.get("role") == "src" for a in lane.get("artifacts") or [])


def primary_parent_basis(parents: list, lanes_by_id: dict) -> dict:
    """What `diff_lines` is measured against: `{"parent", "status"}`.

    `status` is `ok` (the primary parent holds a `--src` snapshot),
    `no_parent`, `parent_not_logged` (declared but not logged, e.g. logged
    later) or `parent_has_no_src`. Seal Seams do not matter: ancestry crosses
    them. `lanes_by_id` maps id -> lane record (or folded lane).
    """
    if not parents:
        return {"parent": None, "status": "no_parent"}
    parent = parents[0]
    if parent not in lanes_by_id:
        return {"parent": parent, "status": "parent_not_logged"}
    if not has_src(lanes_by_id[parent]):
        return {"parent": parent, "status": "parent_has_no_src"}
    return {"parent": parent, "status": "ok"}


def derive_complexity(sources: dict, parent_sources: dict | None = None, basis: dict | None = None) -> dict:
    """SPEC rule 7: Complexity derived from a `--src` snapshot.

    `zlib_bytes` is `zlib_bytes(sources)`; `diff_lines` is the non-blank
    added + removed lines of `unified_src_diff(parent_sources, sources)`, or
    None when there is no parent snapshot to measure the step from (`basis`
    says why; see `primary_parent_basis`).
    """
    basis = dict(basis or {"parent": None, "status": "no_parent"})
    diff = unified_src_diff(parent_sources, sources) if parent_sources is not None else None
    return {
        "zlib_bytes": zlib_bytes(sources),
        "src_bytes": sum(len(data) for data in sources.values()),
        "src_files": len(sources),
        "diff_lines": diff["diff_lines"] if diff else None,
        "diff_added": diff["added"] if diff else None,
        "diff_removed": diff["removed"] if diff else None,
        "diff_basis": basis,
    }


def complexity_view(lane: dict) -> dict:
    """The lane's Complexity for display and the Lens: the logged `--complexity`
    wins; otherwise the derived numbers (if any)."""
    derived = lane.get("derived_complexity") or {}
    logged = lane.get("complexity")
    return {
        "source": "logged" if logged is not None else "derived" if derived else None,
        "value": logged if logged is not None else derived.get("zlib_bytes"),
        "zlib_bytes": derived.get("zlib_bytes"),
        "diff_lines": derived.get("diff_lines"),
        "diff_parent": (derived.get("diff_basis") or {}).get("parent"),
    }


# --- 06: Waves, permanent addresses, Budget, score scales -------------------
#
# Load-bearing rule 6, "nothing moves once drawn", as one invariant: every
# address below depends only on records that existed when the lane was
# created. Running these over any prefix of `lane_records` gives the same
# segment, slot and eval ordinal for every lane in that prefix. So:
#
# * Evals are counted in record order (`eval_timeline`): a lane's eval ordinal
#   is fixed when its first scored `eval` lands, so an unscored lane scored
#   later takes the next ordinal and never renumbers anyone.
# * A Wave is drawn as one or more *segments*: maximal runs of consecutive
#   entries with the same Wave key and the same Seal. Lanes sit in entry order
#   (slot = position in its segment), so only the last segment ever grows. A
#   lane arriving for a Wave whose segment already closed (a later Wave or a
#   Seal Seam came between) opens a continuation segment of that Wave at the
#   right edge (`continued: true`) instead of being squeezed into the old one.
# * A Seal Seam always ends a segment, so each column has one score scale and
#   Frontier comparisons never cross it.

#: Fallback bucket size when lanes carry no `--wave` and no Chapter applies.
CHUNK_EVALS = 10

#: Ineligibility reasons that are violations (red pips), as opposed to
#: `unscored` / `guard_missing`, which are only "not yet".
VIOLATION_REASONS = ("guard_fail", "holdout_failed", "stale_seal", "violated")

#: Unbudgeted slabs get a soft marker every this many evals.
BUDGET_MARK_EVERY = 100


def eval_timeline(lane_records: list[dict]) -> dict:
    """Replay the append-only record stream and count evals as they happened.

    Returns `{"ordinal": {lane_id: n}, "evals_before": {lane_id: k},
    "after_entry": [e1, e2, ...]}`: a lane's `ordinal` is n when its first
    scored `eval` observation was the n-th such first (same rule as
    `eval_count`, so the largest ordinal is the eval count); `evals_before`
    is how many evals had landed when the lane was created; `after_entry[n-1]`
    is the latest `entry_index` that existed when eval n landed (where the
    Budget line falls once n reaches the budget).
    """
    ordinal: dict[str, int] = {}
    evals_before: dict[str, int] = {}
    after_entry: list[int] = []
    latest = 0
    for rec in lane_records:
        if rec.get("type") == "lane":
            evals_before.setdefault(rec["id"], len(after_entry))
            latest = max(latest, rec.get("entry_index") or 0)
        elif (rec.get("type") == "observation" and rec.get("kind") == "eval" and rec.get("score") is not None
              and rec.get("lane_id") in evals_before and rec["lane_id"] not in ordinal):
            after_entry.append(latest)
            ordinal[rec["lane_id"]] = len(after_entry)
    return {"ordinal": ordinal, "evals_before": evals_before, "after_entry": after_entry}


def chapter_starts(chapters: list[dict]) -> list[int]:
    """Entry indexes where Chapters begin, for `wave_segments`.

    Ticket 07 records Chapters; a Chapter counts here when its record carries
    `at_entry`, the entry index of the first lane logged after it was stamped
    (so it never regroups lanes drawn before it). Chapters tied to an explicit
    `wave` only label that Wave and do not split anything.
    """
    return sorted({c["at_entry"] for c in chapters
                   if isinstance(c.get("at_entry"), int) and c.get("wave") is None})


def _segment_label(kind: str, number: int, chunk: int) -> str:
    if kind == "wave":
        return f"W{number}"
    if kind == "chapter":
        return f"Ch{number}"
    return f"e{number * chunk + 1}–{(number + 1) * chunk}"


def wave_segments(lanes: list[dict], timeline: dict | None = None, chapters: list[int] = (),
                  chunk: int = CHUNK_EVALS) -> list[dict]:
    """Group lanes into Wave segments, in entry order. Each lane's Wave key:

    1. its logged `wave` (`W<n>`), when it has one;
    2. else, while an explicit Wave is in progress (the last segment is one
       and no Chapter has started since it opened), that Wave: a lane logged
       without `--wave` mid-wave belongs to the wave being run (`inherited`);
    3. else its Chapter: the number of `chapters` starts at or before its
       entry (`Ch<n>`), when that is at least 1;
    4. else its 10-eval chunk: `evals_before // chunk` (`e1–10`, `e11–20`...),
       so an unscored lane takes an entry slot in the chunk being filled but
       no eval.

    A segment is a maximal run of consecutive lanes with the same key and the
    same Seal (`seal_scope`, else the logged `seal`). Returns
    `[{"index", "key", "kind", "number", "label", "seal", "continued",
    "lane_ids", "first_entry", "last_entry", "inherited_ids"}]`; `continued`
    marks a later segment of a key seen before (a late lane, or a Wave that
    spans a Seal Seam).
    """
    timeline = timeline or {"evals_before": {}}
    segments: list[dict] = []
    seen: set[str] = set()
    for lane in sorted(lanes, key=lambda lane: lane["entry_index"]):
        seal = lane["seal_scope"] if "seal_scope" in lane else lane.get("seal")
        current = segments[-1] if segments else None
        inherited = False
        if lane.get("wave") is not None:
            kind, number = "wave", lane["wave"]
        elif (current is not None and current["kind"] == "wave"
              and not any(current["first_entry"] < start <= lane["entry_index"] for start in chapters)):
            kind, number, inherited = "wave", current["number"], True
        else:
            n = sum(1 for start in chapters if start <= lane["entry_index"])
            if n:
                kind, number = "chapter", n
            else:
                kind, number = "chunk", timeline["evals_before"].get(lane["id"], 0) // chunk
        key = f"{kind}:{number}"
        if current is None or current["key"] != key or current["seal"] != seal:
            current = {"index": len(segments), "key": key, "kind": kind, "number": number,
                       "label": _segment_label(kind, number, chunk), "seal": seal,
                       "continued": key in seen, "lane_ids": [], "inherited_ids": [],
                       "first_entry": lane["entry_index"], "last_entry": lane["entry_index"]}
            segments.append(current)
            seen.add(key)
        current["lane_ids"].append(lane["id"])
        current["last_entry"] = lane["entry_index"]
        if inherited:
            current["inherited_ids"].append(lane["id"])
    return segments


def _stat_range(values: list[float]) -> dict | None:
    return {"min": min(values), "max": max(values)} if values else None


def segment_stats(lanes: list[dict], direction: str = "max") -> dict:
    """What one overview column (or one Tier's cell in it) shows.

    `best` is the best score among Frontier-eligible lanes (ties: earliest
    entry), `score_range` spans every scored lane, `slice_spread` every active
    slice value, `by_slice` each slice's own range; `violations` lists lanes
    off the Frontier for a violation (`VIOLATION_REASONS`), each with its
    reasons. Lanes without `eligible` (unassessed) count as eligible.
    """
    scored = [lane for lane in lanes if lane.get("score") is not None]
    eligible = [lane for lane in scored if lane.get("eligible", True)]
    best = best_lane(eligible, direction)
    slice_values: dict[str, list[float]] = {}
    for lane in lanes:
        for name, value in (lane.get("slices") or {}).items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                slice_values.setdefault(name, []).append(value)
    violations = []
    for lane in lanes:
        reasons = [r for r in lane.get("ineligible_reasons") or [] if r in VIOLATION_REASONS]
        if reasons:
            violations.append({"lane_id": lane["id"], "reasons": reasons})
    return {
        "lane_count": len(lanes),
        "scored_count": len(scored),
        "best": best["score"] if best else None,
        "best_lane": best["id"] if best else None,
        "score_range": _stat_range([lane["score"] for lane in scored]),
        "slice_spread": _stat_range([v for values in slice_values.values() for v in values]),
        "by_slice": {name: _stat_range(values) for name, values in sorted(slice_values.items())},
        "violations": violations,
        "frontier_ids": [lane["id"] for lane in lanes if lane.get("frontier")],
        "over_budget": sum(1 for lane in lanes if lane.get("over_budget")),
    }


def budget_accounting(timeline: dict, budget: int | None) -> dict:
    """Where the Budget line falls, in eval terms (unscored lanes consume nothing).

    With a budget N: `reached` once N evals landed; the line then falls after
    `line_after_entry` (the latest entry when eval N landed), and every eval
    with ordinal > N is `over_lane_ids` (drawn in the tinted Over-Budget
    Margin, or flagged where it stands if it was an old lane scored late).
    Without one: soft `markers` after every `BUDGET_MARK_EVERY` evals. Both
    depend only on the record order, so neither moves as lanes append.
    """
    after_entry = timeline["after_entry"]
    ordinal = timeline["ordinal"]
    count = len(after_entry)
    out = {"budget": budget or None, "eval_count": count, "reached": False, "line_after_entry": None,
           "within": count, "over": 0, "remaining": None, "over_lane_ids": [], "markers": []}
    if budget:
        out["reached"] = count >= budget
        out["line_after_entry"] = after_entry[budget - 1] if count >= budget else None
        out["within"] = min(count, budget)
        out["over"] = max(0, count - budget)
        out["remaining"] = max(0, budget - count)
        out["over_lane_ids"] = sorted((i for i, n in ordinal.items() if n > budget), key=ordinal.get)
    else:
        out["markers"] = [{"evals": n, "after_entry": after_entry[n - 1]}
                          for n in range(BUDGET_MARK_EVERY, count + 1, BUDGET_MARK_EVERY)]
    return out


def nice_step(span: float) -> float:
    """`5 * 10**k` with `10**(k+1) <= span < 10**(k+2)`... i.e. half the power
    of ten at or below `span`. Every step is ten times the one before it, so a
    coarser step's bounds always contain a finer step's (the domain only grows)."""
    return 0.5 * 10 ** math.floor(math.log10(span))


def nice_domain(lo: float, hi: float) -> dict:
    span = hi - lo
    if span <= 0:
        span = abs(lo) or 1.0
    step = nice_step(span)
    a = math.floor(round(lo / step, 9)) * step
    b = math.ceil(round(hi / step, 9)) * step
    if b <= a:
        b = a + step
    return {"lo": round(a, 12), "hi": round(b, 12), "step": step}


def score_scales(lanes: list[dict]) -> list[dict]:
    """One shared vertical score scale per Seal (comparisons never cross a Seam).

    The domain covers every score and slice value any own-Seal Observation of
    the Seal's lanes reported (eval, recheck and holdout), widened to
    multiples of `nice_step`. Observations only append, so the data range
    only grows and the domain only ever widens, in coarse steps: existing
    marks keep their place until a value lands outside, and then the whole
    Seal's scale widens at once (horizontal addresses never change).
    Returns `[{"seal", "lo", "hi", "step", "min", "max"}]` in Seal order of
    first appearance.
    """
    values: dict = {}
    base_slices = probing.base_slice_names(lanes)
    for lane in sorted(lanes, key=lambda lane: lane["entry_index"]):
        seal = lane["seal_scope"] if "seal_scope" in lane else lane.get("seal")
        bucket = values.setdefault(seal, [])
        observations = lane.get("observations")
        reports = own_observations(lane) if observations else [
            {"score": lane.get("score"), "slices": lane.get("slices") or {}}]
        for obs in reports:
            top_slice_vals = [
                v for k, v in (obs.get("slices") or {}).items()
                if probing.split_slice_key(k, base_slices) is None
            ]
            for v in [obs.get("score"), *top_slice_vals]:
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                    bucket.append(v)
    out = []
    for seal, vals in values.items():
        if not vals:
            continue
        domain = nice_domain(min(vals), max(vals))
        out.append({"seal": seal, **domain, "min": min(vals), "max": max(vals)})
    return out


# --- assembled views -------------------------------------------------------


def slab_summary(slab: dict) -> dict:
    """One row of the slab list: identity plus the multiplicity header."""
    meta = slab["meta"]
    lanes = fold_lanes(slab["lane_records"])
    return {
        "slug": meta["slug"],
        "dir": meta.get("dir"),
        "sealed": bool(slab["seals"]),
        "direction": meta.get("direction"),
        "header": multiplicity(meta, slab["seals"], lanes, slab["directives"]),
    }


def project_slab(slab: dict) -> dict:
    """The full UI projection of one slab (`GET /api/ui/slabs/{slug}`)."""
    meta = slab["meta"]
    standing = frontier_and_spine(fold_lanes(slab["lane_records"]), slab["seals"], meta)
    lanes = standing["lanes"]
    for lane in lanes:
        lane["tier"] = tier_of(lane, slab["tiers"])
        # Ticket 04: snapshot descriptors (never bytes) and Complexity.
        lane["artifacts"] = lane.get("artifacts") or []
        lane["derived_complexity"] = lane.get("derived_complexity")
        lane["complexity_view"] = complexity_view(lane)
    logged = {lane["id"] for lane in lanes}
    for lane in lanes:  # ticket 05
        lane["declared_root"] = bool(lane.get("declared_root"))
        lane["ancestry"] = ancestry(lane, logged)
        lane["unknown_parents"] = [p for p in lane.get("parents") or [] if p not in logged]
    # Ticket 06: Wave segments (permanent addresses), Budget, score scales.
    timeline = eval_timeline(slab["lane_records"])
    budget = budget_accounting(timeline, meta.get("budget"))
    over = set(budget["over_lane_ids"])
    for lane in lanes:
        lane["eval_ordinal"] = timeline["ordinal"].get(lane["id"])
        lane["over_budget"] = lane["id"] in over
    segments = wave_segments(lanes, timeline, chapter_starts(slab["chapters"]))
    by_id = {lane["id"]: lane for lane in lanes}
    direction = meta.get("direction") or "max"
    for seg in segments:
        members = [by_id[i] for i in seg["lane_ids"]]
        for slot, lane in enumerate(members):
            lane["wave_segment"], lane["wave_slot"], lane["wave_key"] = seg["index"], slot, seg["key"]
            lane["wave_label"] = seg["label"]
        seg.update(segment_stats(members, direction))
        by_tier: dict[str, list[dict]] = {}
        for lane in members:
            by_tier.setdefault(lane["tier"], []).append(lane)
        seg["by_tier"] = {name: {"lane_ids": [lane["id"] for lane in group], **segment_stats(group, direction)}
                          for name, group in by_tier.items()}
    lanes = axes_mod.annotate_lanes(lanes, slab.get("src_texts"))  # ticket 14
    # Ticket 13: Passive honesty overlays (baseline twins, wave noise band, auto-LOSO, Devil's Advocate).
    honesty_summary = honesty_mod.apply_honesty(
        lanes, segments, meta, baseline_threshold=slab.get("baseline_twin_threshold")
    )
    # Ticket 16: Behavioral Twins and honest probe coverage (non-reflowing).
    predictions = slab.get("predictions") or {}
    twins = probing.detect_behavioral_twins(lanes, predictions)
    # Ticket 15: Notional Machine verified pipelines per lane.
    machines = slab.get("machines") or {}
    # Ticket 17: Executable interventional probes & discrete family sweeps.
    slab_probes = slab.get("probes") or {}
    projected_probes: dict[str, list[dict]] = {}
    src_texts = slab.get("src_texts")
    for lane in lanes:
        pred = predictions.get(lane["id"])
        lane["has_pred"] = (pred is not None) or any(a.get("role") == "pred" for a in lane["artifacts"])
        lane["pred_slices"] = sorted((pred or {}).get("slices") or ())
        lane["behavioral_twins"] = twins["by_lane"].get(lane["id"], [])
        proj_machine = machine_mod.project_lane_machine(machines.get(lane["id"]), lane["id"], src_texts)
        lane["machine"] = proj_machine
        lane["has_machine"] = (proj_machine is not None) or any(
            a.get("role") == "machine" for a in lane["artifacts"]
        )
        raw_lane_probes = slab_probes.get(lane["id"]) or []
        lane_proj_probes = [
            pr if "paired_rows" in pr else probes_mod.project_probe(pr)
            for pr in raw_lane_probes
        ]
        projected_probes[lane["id"]] = lane_proj_probes
        lane["probes"] = lane_proj_probes
        lane["has_probes"] = bool(lane_proj_probes) or any(
            a.get("role") == "probe" for a in lane["artifacts"]
        )
    family_sweeps = probes_mod.build_family_sweeps(lanes, projected_probes)
    for lane in lanes:
        lane["probe_sweeps"] = [sw for sw in family_sweeps if lane["id"] in sw["lane_ids"]]
    probe_summary = {
        **probes_mod.probe_counts(lanes, projected_probes),
        "family_sweeps": family_sweeps,
    }
    tiers_grouped = group_by_tier(lanes, slab["tiers"])
    return {
        "waves": segments,
        "budget": budget,
        "scales": score_scales(lanes),
        "tier_layout": tiers_mod.normalize(slab["tiers"]),
        "slab": {
            "slug": meta["slug"],
            "dir": meta.get("dir"),
            "direction": meta.get("direction"),
            "epsilon": meta.get("epsilon"),
            "budget": meta.get("budget"),
            "guards": meta.get("guards", []),
            "contract": current_contract(meta, slab["seals"]),
            "sealed": bool(slab["seals"]),
        },
        "header": multiplicity(meta, slab["seals"], lanes, slab["directives"], projected_probes),
        "seals": slab["seals"],
        "seams": seal_seams(slab["seals"]),
        "tiers": tiers_grouped,
        "lanes": lanes,
        "chapters": slab["chapters"],
        "directives": directives_mod.pins.annotate(  # ticket 11: Pin status, derived
            standing_directives(slab["directives"]), slab["lane_records"]),
        # Ticket 10: every Directive (active and resolved, with `status`,
        # `delivered` and `history`), the revision, and outstanding Tickets.
        "directives_all": directives_mod.pins.annotate(  # ticket 11: Pin status, derived
            fold_directives(slab["directives"]), slab["lane_records"]),
        "directive_rev": directives_mod.directive_rev(slab["directives"]),
        "tickets": [directives_mod.ticket_view(t) for t in directives_mod.outstanding_tickets(
            slab.get("tickets") or [], directives_mod.lane_index(slab["lane_records"]))],
        "frontier": {"active_seal": standing["active_seal"], "lane_ids": standing["frontier"],
                     "leader": standing["leader"], "seals": standing["frontiers"]},
        "spine": standing["spine"],
        # Ticket 07: Mechanism Stratigraphy. `src_tokens` ({lane_id: [...]}) is
        # plain data the daemon derives from `--src` bytes (api_ui); absent, only
        # ids and claims contribute.
        "stratigraphy": stratigraphy(lanes, standing["spine"]["lane_ids"], slab.get("src_tokens")),
        # Ticket 14: Morphological Axis Sheet (varying design axes per Tier/family).
        "axis_sheet": axes_mod.build_axis_sheet(lanes, tiers=tiers_grouped),
        # Ticket 16: Passive behavioral probing (Behavioral Twins + honest coverage).
        "probing": {
            "twin_threshold": probing.DEFAULT_TWIN_THRESHOLD,
            "twin_pairs": twins["twin_pairs"],
            "coverage": probing.probe_coverage(lanes, predictions),
        },
        # Ticket 17: Interventional probes & honest probe-looks accounting.
        "probes": probe_summary,
        # Ticket 13: Passive honesty overlay summary.
        "honesty": honesty_summary,
    }


# --- 05: ancestry as declared, never guessed ------------------------------------

#: A lane's own ancestry, from what it declared (ticket 05; ticket 10 reads it):
#: `root` — declared a root/baseline (an imported parent cell holding only a
#: root sentinel): no parents, and none missing; `orphan` — declared no parents
#: and no root, so its ancestry is unknown; `unknown_parent` — declares a parent
#: id never logged on this slab; `declared` — every declared parent is logged.
ANCESTRY = ("root", "orphan", "unknown_parent", "declared")


def ancestry(lane: dict, logged_ids: set) -> str:
    parents = lane.get("parents") or []
    if not parents:
        return "root" if lane.get("declared_root") else "orphan"
    return "declared" if all(p in logged_ids for p in parents) else "unknown_parent"
