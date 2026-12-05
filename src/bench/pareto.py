"""Ticket 09: the 2D Lens's axes, fixed scales and Pareto frontier (pure).

Plain projected lanes in (the `lanes` of `projection.project_slab`), plain
data out. No I/O; the route (`bench.api_lens`) only wires these together.

Axis fields (`axis_fields`), each a key the browser may ask for:

* `primary_score`  the lane's active primary estimate (`lane["score"]`).
* `complexity`     `complexity_view.value`: the logged `--complexity` when the
                   lane has one, else the derived `zlib_bytes` (CONTEXT.md:
                   Complexity is either logged or derived). When a slab holds
                   both kinds, the field says so (`sources`) and the Lens
                   shows it: the axis then mixes units.
* `zlib_bytes`     derived from `--src` only.
* `diff_lines`     derived from `--src` against the primary parent; None
                   (not plotted) when there was no parent snapshot.
* `guard:<name>`   a guard's active value, only when every value any lane
                   reports for it is a finite non-boolean number. Boolean
                   guards are never numeric axes.
* `slice:<name>`   a slice's active estimate. A missing slice is missing.
* `min_slice`      the lane's worst slice: the smallest of its reported slice
                   estimates (over the slices it reported; None without any).

A lane missing a value on a chosen axis is not plotted (never drawn at
zero); `lens_view` counts it in `not_shown`.

Directions (which way is better on each axis; the user may flip either):

* `primary_score`, `slice:*` and `min_slice` follow the Contract's direction.
* `complexity`, `zlib_bytes` and `diff_lines` are minimised (parsimony).
* `guard:<name>` follows its Contract threshold: `>=`/`>` maximise,
  `<=`/`<` minimise. A guard with no numeric threshold, or with `==`/`!=`
  (which say "equal", not "more is better"), follows the Contract direction.

Default axes (`default_axes`): Y is `primary_score`. X is `complexity` when
any lane has one (logged or derived; logged wins lane by lane), else
`diff_lines`, else the first numeric guard (Contract guards in declared
order first, then others in the order lanes first report them), else
`min_slice`. With none of those there is nothing to plot against the score
and X is None (the Lens says so).

Fixed axes (`axis_domain`): an axis's scale spans every value any own-Seal
`eval`/`recheck` observation of any lane ever reported for that field (not
just the active estimates, which a recheck can pull inward), widened with
`projection.nice_domain`. Observations only append, so the domain only grows:
a live update inside the range moves nothing; a value outside it widens the
axis once, in a coarse step. Hover and selection never touch it. (One
exception, inherent to a range of zero width: while a field has a single
distinct value the axis is padded around it, and the second distinct value
sets the first real range. From then on it only grows.)

The Pareto frontier (`pareto`, `pareto_front`) is over eligible lanes of the
active Seal only; see `pareto` for the exclusions and tie rules.
"""

from __future__ import annotations

import math

from bench import projection

#: Fields every slab may offer, in picker order (guards and slices follow).
FIXED_FIELDS = ("primary_score", "complexity", "zlib_bytes", "diff_lines", "min_slice")

#: Fields that are measures of parsimony: smaller is better.
MINIMISED = ("complexity", "zlib_bytes", "diff_lines")

DIRECTIONS = ("max", "min")

_OP_DIRECTION = {">=": "max", ">": "max", "<=": "min", "<": "min"}


# --- values ------------------------------------------------------------------


def number(value) -> float | None:
    """A finite non-boolean number as float, else None (`True` is not 1)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _slice_values(lane: dict) -> list[float]:
    return [v for v in (number(x) for x in (lane.get("slices") or {}).values()) if v is not None]


def axis_value(lane: dict, key: str) -> float | None:
    """The lane's value on axis `key`, or None when it has none (never 0)."""
    if key == "primary_score":
        return number(lane.get("score"))
    view = lane.get("complexity_view") or projection.complexity_view(lane)
    if key == "complexity":
        return number(view.get("value"))
    if key == "zlib_bytes":
        return number(view.get("zlib_bytes"))
    if key == "diff_lines":
        return number(view.get("diff_lines"))
    if key == "min_slice":
        values = _slice_values(lane)
        return min(values) if values else None
    if key.startswith("guard:"):
        return number((lane.get("guards") or {}).get(key[len("guard:"):]))
    if key.startswith("slice:"):
        return number((lane.get("slices") or {}).get(key[len("slice:"):]))
    return None


# --- fields and directions -----------------------------------------------------


def guard_direction(name: str, guards: list[dict], direction: str = "max") -> str:
    """Which way is better for guard `name`: from its Contract threshold's
    operator (`>=`/`>` max, `<=`/`<` min); otherwise the Contract direction."""
    for guard in guards or []:
        if guard.get("name") == name and number(guard.get("value")) is not None:
            if guard.get("op") in _OP_DIRECTION:
                return _OP_DIRECTION[guard["op"]]
    return direction if direction in DIRECTIONS else "max"


def default_direction(key: str, guards: list[dict] = (), direction: str = "max") -> str:
    direction = direction if direction in DIRECTIONS else "max"
    if key in MINIMISED:
        return "min"
    if key.startswith("guard:"):
        return guard_direction(key[len("guard:"):], list(guards), direction)
    return direction


def _numeric_guard_names(lanes: list[dict], guards: list[dict]) -> list[str]:
    """Guards whose every reported value (on any observation) is a finite number."""
    seen: list[str] = []
    boolean: set[str] = set()
    for lane in sorted(lanes, key=lambda lane: lane.get("entry_index", 0)):
        reports = [lane.get("guards") or {}] + [o.get("guards") or {} for o in lane.get("observations") or []]
        for report in reports:
            for name, value in report.items():
                if name not in seen:
                    seen.append(name)
                if number(value) is None:
                    boolean.add(name)  # a boolean (or anything not a finite number)
    numeric = [name for name in seen if name not in boolean]
    declared = [g.get("name") for g in guards or [] if g.get("name") in numeric]
    return declared + [name for name in numeric if name not in declared]


def _label(key: str) -> str:
    if key.startswith("guard:"):
        return "guard " + key[len("guard:"):]
    if key.startswith("slice:"):
        return "slice " + key[len("slice:"):]
    return {"primary_score": "primary score", "complexity": "complexity", "zlib_bytes": "zlib bytes",
            "diff_lines": "diff lines", "min_slice": "min slice"}[key]


def axis_fields(lanes: list[dict], guards: list[dict] = (), direction: str = "max") -> list[dict]:
    """The numeric fields these lanes can be plotted on, in picker order:
    `FIXED_FIELDS`, then numeric guards, then slices (by name). A field
    appears only when at least one lane has a value for it. Each entry:

        {"key", "label", "kind": score|complexity|guard|slice|derived,
         "direction": max|min (the default), "count": lanes with a value,
         "sources": {"logged": n, "derived": m}}   (complexity only)
    """
    guard_names = _numeric_guard_names(lanes, list(guards))
    slice_names = sorted({name for lane in lanes for name in (lane.get("slices") or {})})
    keys = list(FIXED_FIELDS) + ["guard:" + n for n in guard_names] + ["slice:" + n for n in slice_names]
    out = []
    for key in keys:
        count = sum(1 for lane in lanes if axis_value(lane, key) is not None)
        if not count:
            continue
        kind = ("score" if key == "primary_score" else "complexity" if key in MINIMISED
                else "guard" if key.startswith("guard:") else "slice" if key.startswith("slice:") else "derived")
        field = {"key": key, "label": _label(key), "kind": kind,
                 "direction": default_direction(key, guards, direction), "count": count}
        if key == "complexity":
            sources = {"logged": 0, "derived": 0}
            for lane in lanes:
                if axis_value(lane, key) is not None:
                    view = lane.get("complexity_view") or projection.complexity_view(lane)
                    sources[view.get("source") or "derived"] += 1
            field["sources"] = sources
        out.append(field)
    return out


def default_axes(fields: list[dict]) -> dict:
    """`{"x", "y", "reason"}`: Y is primary score; X is complexity, else diff
    lines, else the first numeric guard, else min slice, else None."""
    keys = [f["key"] for f in fields]
    y = "primary_score" if "primary_score" in keys else None
    for key, reason in (("complexity", "complexity"), ("diff_lines", "diff size")):
        if key in keys:
            return {"x": key, "y": y, "reason": reason}
    guard = next((k for k in keys if k.startswith("guard:")), None)
    if guard:
        return {"x": guard, "y": y, "reason": "no complexity: first numeric guard"}
    if "min_slice" in keys:
        return {"x": "min_slice", "y": y, "reason": "no complexity or numeric guard: worst slice"}
    return {"x": None, "y": y, "reason": "no complexity, numeric guard or slices to plot against the score"}


def valid_key(key: str) -> bool:
    return key in FIXED_FIELDS or (key.startswith(("guard:", "slice:")) and len(key.split(":", 1)[1]) > 0)


# --- fixed scales -------------------------------------------------------------


def _reported(lane: dict, key: str) -> list[float]:
    """Every value this lane ever reported for `key` (own-Seal eval/recheck
    observations), plus its active value. Fixed per-lane facts (complexity)
    are just the one value."""
    active = axis_value(lane, key)
    values = [active] if active is not None else []
    if key in MINIMISED:
        return values
    for obs in projection.own_observations(lane):
        if obs.get("kind") not in projection.PRIMARY_KINDS:
            continue
        slices = obs.get("slices") or {}
        if key == "primary_score":
            found = [obs.get("score")]
        elif key == "min_slice":
            found = list(slices.values())
        elif key.startswith("guard:"):
            found = [(obs.get("guards") or {}).get(key[len("guard:"):])]
        elif key.startswith("slice:"):
            found = [slices.get(key[len("slice:"):])]
        else:
            found = []
        values.extend(v for v in (number(x) for x in found) if v is not None)
    return values


def axis_domain(lanes: list[dict], key: str) -> dict | None:
    """The fixed scale for axis `key`: `{lo, hi, step, min, max}` or None.

    Spans every value reported for the field by any lane (see `_reported`),
    widened by `projection.nice_domain`; grows only, as observations append."""
    values = [v for lane in lanes for v in _reported(lane, key)]
    if not values:
        return None
    return {**projection.nice_domain(min(values), max(values)), "min": min(values), "max": max(values)}


# --- the Pareto frontier --------------------------------------------------------


def pareto_front(points: list[dict], xdir: str = "max", ydir: str = "max") -> dict:
    """The non-dominated points among `points` (`[{"id", "x", "y", "entry_index"}]`).

    `a` dominates `b` when `a` is at least as good on both axes (in `xdir` /
    `ydir`) and strictly better on one. Ties and duplicates, deterministically:
    two points with exactly equal coordinates do not dominate each other, so
    the earlier entry (lower `entry_index`, then id) stays on the front and
    the later one is listed in `duplicates` ({later_id: kept_id}) instead.
    Points equal on one axis and worse on the other are dominated.

    Returns `{"lane_ids": front ids by ascending x, "trace": staircase
    vertices [[x, y], ...], "duplicates": {...}}`. The trace joins
    consecutive front points through the corner that takes the worse x and
    the worse y of the two (the boundary of the dominated region).
    """
    sx = 1 if xdir != "min" else -1
    sy = 1 if ydir != "min" else -1
    order = sorted(points, key=lambda p: (-sx * p["x"], -sy * p["y"], p.get("entry_index", 0), str(p["id"])))
    front: list[dict] = []
    duplicates: dict = {}
    best = None
    for p in order:
        if best is None or sy * p["y"] > sy * best["y"]:
            front.append(p)
            best = p
        elif p["x"] == best["x"] and p["y"] == best["y"]:
            duplicates[p["id"]] = best["id"]
    front.sort(key=lambda p: p["x"])
    trace: list[list[float]] = []
    for i, p in enumerate(front):
        if i:
            prev = front[i - 1]
            worse_x = max(prev["x"], p["x"]) if xdir == "min" else min(prev["x"], p["x"])
            worse_y = max(prev["y"], p["y"]) if ydir == "min" else min(prev["y"], p["y"])
            trace.append([worse_x, worse_y])
        trace.append([p["x"], p["y"]])
    return {"lane_ids": [p["id"] for p in front], "trace": trace, "duplicates": duplicates}


def exclusion_reasons(lane: dict, active_seal) -> list[str]:
    """Why a lane may not sit on the Pareto frontier (empty = it may):
    everything `projection.ineligibility` reports (`unscored`, `guard_fail`,
    `guard_missing`, `holdout_failed`, `violated`, `stale_seal`, ...), plus
    `other_seal` for lanes outside the active Seal."""
    reasons = list(lane.get("ineligible_reasons") or [])
    for reason in projection.ineligibility(lane):
        if reason not in reasons:
            reasons.append(reason)
    if lane.get("seal_scope", lane.get("seal")) != active_seal:
        reasons.append("other_seal")
    return reasons


def pareto(lanes: list[dict], x: str, y: str, xdir: str = "max", ydir: str = "max", active_seal=None) -> dict:
    """The Pareto frontier of `lanes` on axes `x`/`y`.

    Candidates are the lanes with a value on both axes and no
    `exclusion_reasons` (eligible, non-violating, in the active Seal). Pass
    assessed lanes (`project_slab(...)["lanes"]`) and the projection's
    `frontier.active_seal`. Returns `pareto_front`'s result plus
    `{"x", "y", "xdir", "ydir", "active_seal", "candidates": n,
    "excluded": {reason: count}, "missing": lanes without both values}`.
    """
    candidates, excluded, missing = [], {}, 0
    for lane in lanes:
        vx, vy = axis_value(lane, x), axis_value(lane, y)
        if vx is None or vy is None:
            missing += 1
            continue
        reasons = exclusion_reasons(lane, active_seal)
        for reason in reasons:
            excluded[reason] = excluded.get(reason, 0) + 1
        if not reasons:
            candidates.append({"id": lane["id"], "x": vx, "y": vy, "entry_index": lane.get("entry_index", 0)})
    front = pareto_front(candidates, xdir, ydir)
    return {"x": x, "y": y, "xdir": xdir, "ydir": ydir, "active_seal": active_seal,
            "candidates": len(candidates), "excluded": dict(sorted(excluded.items())), "missing": missing, **front}


# --- the Lens view --------------------------------------------------------------

#: `VIOLATION_REASONS` from ticket 06: reasons drawn as violations, not "not yet".
VIOLATION_REASONS = projection.VIOLATION_REASONS


def lens_view(view: dict, x: str | None = None, y: str | None = None, xdir: str | None = None,
              ydir: str | None = None, standing: dict | None = None, as_of: int | None = None) -> dict:
    """Everything the Lens draws, from one `project_slab` result `view`.

    `x`/`y` default per `default_axes`; `xdir`/`ydir` per the field's default
    direction. Points and scales always come from `view` (the live slab), so
    nothing moves when looking back in time. `standing` is the projection to
    take eligibility and the Pareto frontier from: `view` itself by default,
    or the "as of entry k" projection (ticket 07) with `as_of = k`; lanes
    that did not exist at k are `after` and never on its frontier.
    """
    lanes = view["lanes"]
    meta = view.get("slab") or {}
    direction = meta.get("direction") or "max"
    guards = meta.get("guards") or []
    fields = axis_fields(lanes, guards, direction)
    by_key = {f["key"]: f for f in fields}
    default = default_axes(fields)
    x = x or default["x"]
    y = y or default["y"]

    def axis(key, wanted):
        if key is None:
            return None
        field = by_key.get(key) or {"key": key, "label": _label(key) if valid_key(key) else key,
                                     "direction": default_direction(key, guards, direction), "count": 0}
        return {**field, "default_direction": field["direction"], "direction": wanted or field["direction"],
                "domain": axis_domain(lanes, key)}

    ax, ay = axis(x, xdir), axis(y, ydir)
    standing = standing or view
    then = {lane["id"]: lane for lane in standing["lanes"]}
    active_seal = (standing.get("frontier") or {}).get("active_seal")
    front = None
    if ax and ay:
        front = pareto(standing["lanes"], x, y, ax["direction"], ay["direction"], active_seal)
    on_front = set(front["lane_ids"]) if front else set()
    points, missing_x, missing_y = [], 0, 0
    for lane in lanes:
        vx = axis_value(lane, x) if x else None
        vy = axis_value(lane, y) if y else None
        if vx is None or vy is None:
            missing_x += vx is None
            missing_y += vy is None
            continue
        past = then.get(lane["id"])
        reasons = exclusion_reasons(past, active_seal) if past else []
        points.append({
            "id": lane["id"], "x": vx, "y": vy, "entry_index": lane["entry_index"],
            "seal_scope": lane.get("seal_scope"),
            "after": past is None,
            "pareto": lane["id"] in on_front,
            "eligible": past is not None and not reasons,
            "reasons": reasons,
            "violation": any(r in VIOLATION_REASONS for r in reasons),
            "other_seal": "other_seal" in reasons,
            "leader": bool(past and past.get("leader") and past.get("seal_scope") == active_seal),
            "overturned": bool(past and past.get("overturned")),
            "holdout_failed": bool(past and past.get("holdout_failed")),
            "verdict": lane.get("verdict"),  # ticket 10's compliance verdict, as the Slab shows it
        })
    return {
        "fields": fields,
        "default": default,
        "x": ax,
        "y": ay,
        "points": points,
        "not_shown": {"count": len(lanes) - len(points), "missing_x": missing_x, "missing_y": missing_y,
                      "total": len(lanes)},
        "pareto": front,
        "active_seal": active_seal,
        "as_of": as_of,
    }
