"""Ticket 13: Passive honesty overlays — baseline twins, wave sibling noise band,
auto-LOSO single-slice alarm, and Devil's Advocate counter-evidence strip.

Pure: plain assessed lanes, wave segments, and Contract metadata in; plain
deterministic dicts out. No I/O, no clocks, no LLM calls, no circular imports.

Every overlay is computed strictly from existing v1 ledger and slice data:
* **Baseline / Shortcut Twin:** For every non-baseline lane sharing >= 3 finite
  numeric Slices with a declared baseline lane under the same Seal, computes
  deterministic Pearson `r` (missing/NaN slices ignored, never imputed as 0;
  zero-variance yields `None`). Flags `baseline_twin` when `r >= threshold`
  (default `0.85`).
* **Wave Sibling Noise Band:** Within each Wave, grouped by
  `(seal_scope, wave_key, tier_or_family)` when >= 3 scored siblings exist
  (falling back to `(seal_scope, wave_key)` when >= 3 scored lanes exist),
  computes deterministic sibling spread (`range`, `half_range`, `iqr`, `mad`,
  `n_siblings`). Uses `iqr` as the noise band radius (identical to `half_range`
  for `n == 3` and robust to single crashed variants for larger waves), and
  judges every lane/pair `Δ` against both Contract `epsilon` and `band`.
* **Auto-LOSO Single-Slice Alarm:** When a lane improves over its comparison
  lane (`a -> b`) across >= 2 shared slices in the same Seal, checks whether a
  single slice contributes > 50% of the aggregate `Δ` or removing that single
  slice drops the gain below `epsilon`, <= 0, or fails a numeric aggregate/score
  Contract guard.
* **Devil's Advocate Strip:** Deterministic severity-ordered counter-evidence
  list (`baseline_twin`, `single_slice_alarm`, `within_noise_band`,
  `worst_slice`) rendered before agent-voice `--claim` prose.
"""

from __future__ import annotations

import math

#: Default Pearson `r` threshold for Baseline / Shortcut Twin detection.
BASELINE_TWIN_THRESHOLD = 0.85

#: Minimum shared finite numeric slices required to compute a baseline twin `r`.
MIN_TWIN_SLICES = 3

#: Minimum scored sibling lanes in a Wave (or tier-within-wave) for a noise band.
MIN_NOISE_SIBLINGS = 3

#: Minimum shared finite numeric slices required for Auto-LOSO single-slice alarm.
MIN_LOSO_SLICES = 2

#: Single-slice dominance threshold: strictly greater than 50% of aggregate gain.
SINGLE_SLICE_SHARE_THRESHOLD = 0.5

#: Float slack matching `bench.projection.EPSILON_SLACK`.
EPSILON_SLACK = 1e-12

_COMPARE = {
    ">=": lambda v, t: v >= t,
    "<=": lambda v, t: v <= t,
    ">": lambda v, t: v > t,
    "<": lambda v, t: v < t,
    "==": lambda v, t: v == t,
    "!=": lambda v, t: v != t,
}


# --- numeric & formatting helpers ------------------------------------------


def _finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _mean(values: list[float]) -> float:
    return math.fsum(values) / len(values)


def _gain(b: float, a: float, direction: str) -> float:
    return a - b if direction == "min" else b - a


def _improves(new: float, old: float, direction: str, epsilon: float) -> bool:
    delta = old - new if direction == "min" else new - old
    return delta > 0 and delta + EPSILON_SLACK >= (epsilon or 0.0)


def _judge(b: float, a: float, direction: str, epsilon: float) -> str:
    if _improves(b, a, direction, epsilon):
        return "win"
    if _improves(a, b, direction, epsilon):
        return "loss"
    return "tie"


def _guard_check(guard: dict, value) -> str:
    if value is None:
        return "missing"
    threshold, op = guard.get("value"), guard.get("op")
    if isinstance(threshold, bool) != isinstance(value, bool) or op not in _COMPARE:
        return "fail"
    if isinstance(threshold, bool) and op not in ("==", "!="):
        return "fail"
    if not _finite_number(value) or not _finite_number(threshold):
        return "fail"
    return "pass" if _COMPARE[op](value, threshold) else "fail"


def _seal_of(lane: dict):
    return lane["seal_scope"] if "seal_scope" in lane else lane.get("seal")


def _slice_values(lane: dict) -> dict[str, float]:
    """Active finite numeric slice estimates for `lane`. Missing/NaN slices are
    omitted and never imputed as zero; dot-namespaced sub-slice diagnostics
    (`<slice>.<probe>`) whose parent slice is present are excluded."""
    est = (lane.get("estimate") or {}).get("slices")
    if isinstance(est, dict):
        raw = {name: stats.get("value") for name, stats in est.items() if isinstance(stats, dict)}
    else:
        raw = lane.get("slices") or {}
    base = {k for k in raw if "." not in k}
    return {
        name: float(val)
        for name, val in raw.items()
        if _finite_number(val) and not ("." in name and name.split(".", 1)[0] in base)
    }


def _fmt(v: float | None) -> str:
    if v is None or not _finite_number(v):
        return "—"
    return f"{v:.4g}"


def _signed(v: float | None) -> str:
    if v is None or not _finite_number(v):
        return "—"
    if v > 0:
        return f"+{v:.4g}"
    if v < 0:
        return f"−{abs(v):.4g}"
    return "±0"


# --- 1. Baseline / Shortcut Twin detection ---------------------------------


def _truthy_flag(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return False


def is_baseline_lane(lane: dict) -> bool:
    """Is `lane` a declared baseline?

    True when its logged `family` is `"baseline"` (case-insensitive) OR when
    `meta.baseline` is truthy (`True`, `"true"`, `"1"`) on the lane itself or
    on any of its own-Seal observations.
    """
    family = lane.get("family")
    if isinstance(family, str) and family.strip().lower() == "baseline":
        return True
    lane_meta = lane.get("meta")
    if isinstance(lane_meta, dict) and _truthy_flag(lane_meta.get("baseline")):
        return True
    for obs in lane.get("observations") or []:
        if obs.get("cross_seal"):
            continue
        obs_meta = obs.get("meta")
        if isinstance(obs_meta, dict) and _truthy_flag(obs_meta.get("baseline")):
            return True
    return False


def pearson_r(xs: list[float], ys: list[float]) -> float | None:
    """Deterministic Pearson correlation over equal-length sequences of finite
    numbers. Returns `None` if fewer than 2 points, any non-finite value, or
    either side has zero variance."""
    n = len(xs)
    if n < 2 or n != len(ys):
        return None
    if not all(_finite_number(x) for x in xs) or not all(_finite_number(y) for y in ys):
        return None
    mx = math.fsum(xs) / n
    my = math.fsum(ys) / n
    dx = [x - mx for x in xs]
    dy = [y - my for y in ys]
    vx = math.fsum(a * a for a in dx)
    vy = math.fsum(b * b for b in dy)
    if vx <= 0.0 or vy <= 0.0:
        return None
    r = math.fsum(a * b for a, b in zip(dx, dy)) / math.sqrt(vx * vy)
    if not math.isfinite(r):
        return None
    return max(-1.0, min(1.0, r))


def baseline_twin_for(
    lane: dict,
    baselines: list[dict],
    threshold: float = BASELINE_TWIN_THRESHOLD,
) -> dict | None:
    """Find the strongest same-Seal baseline twin for a non-baseline `lane`.

    Returns `{"baseline_id", "r", "shared_slices", "threshold", "slices"}`
    when `r >= threshold` across `>= MIN_TWIN_SLICES` shared numeric slices,
    else `None`.
    """
    if is_baseline_lane(lane):
        return None
    lane_seal = _seal_of(lane)
    lane_slices = _slice_values(lane)
    if len(lane_slices) < MIN_TWIN_SLICES:
        return None

    best = None
    best_key = None
    for base in baselines:
        if base["id"] == lane["id"]:
            continue
        if _seal_of(base) != lane_seal:
            continue
        base_slices = _slice_values(base)
        shared = sorted(set(lane_slices) & set(base_slices))
        if len(shared) < MIN_TWIN_SLICES:
            continue
        r = pearson_r([lane_slices[s] for s in shared], [base_slices[s] for s in shared])
        if r is None or r + EPSILON_SLACK < threshold:
            continue
        # Maximize r, then shared slice count; tie-break by earliest entry_index, then baseline id.
        key = (-r, -len(shared), base.get("entry_index") or 0, base["id"])
        if best_key is None or key < best_key:
            best_key = key
            best = {
                "baseline_id": base["id"],
                "r": r,
                "shared_slices": len(shared),
                "threshold": threshold,
                "slices": shared,
            }
    return best


def baseline_twins(
    lanes: list[dict],
    threshold: float = BASELINE_TWIN_THRESHOLD,
) -> dict[str, dict | None]:
    """Compute `baseline_twin_for` across all lanes in a slab."""
    baselines = [lane for lane in lanes if is_baseline_lane(lane)]
    return {lane["id"]: baseline_twin_for(lane, baselines, threshold=threshold) for lane in lanes}


# --- 2. Wave Sibling Noise Band --------------------------------------------


def _percentile(xs: list[float], p: float) -> float:
    """Linear-interpolated percentile over a non-empty sorted list `xs`."""
    n = len(xs)
    if n == 1:
        return xs[0]
    idx = (n - 1) * p
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (idx - lo)


def spread_stats(scores: list[float]) -> dict | None:
    """Deterministic sibling score spread for `>= MIN_NOISE_SIBLINGS` finite scores.

    Computes `range = max - min`, `half_range = range / 2`, `median`, `q25`,
    `q75`, `iqr = q75 - q25`, and `mad = median(|x - median|)`. Uses `iqr` as
    the noise band radius (`band`): for `n == 3` it equals `half_range`
    identically, and for larger waves it resists single crashed variants.
    """
    valid = sorted(float(x) for x in scores if _finite_number(x))
    n = len(valid)
    if n < MIN_NOISE_SIBLINGS:
        return None
    lo, hi = valid[0], valid[-1]
    rng = hi - lo
    half_range = rng / 2.0
    q25 = _percentile(valid, 0.25)
    median = _percentile(valid, 0.50)
    q75 = _percentile(valid, 0.75)
    iqr = q75 - q25
    devs = sorted(abs(x - median) for x in valid)
    mad = _percentile(devs, 0.50)
    return {
        "n_siblings": n,
        "min": lo,
        "max": hi,
        "range": rng,
        "half_range": half_range,
        "median": median,
        "q25": q25,
        "q75": q75,
        "iqr": iqr,
        "mad": mad,
        "band": iqr,
        "metric": "iqr",
    }


def _wave_key(lane: dict) -> str | None:
    if lane.get("wave_key") is not None:
        return lane["wave_key"]
    if lane.get("wave") is not None:
        return f"wave:{lane['wave']}"
    return None


def _wave_label(lane: dict, wave_key: str | None) -> str | None:
    if lane.get("wave_label") is not None:
        return lane["wave_label"]
    if lane.get("wave") is not None:
        return f"W{lane['wave']}"
    return wave_key


def _group_of(lane: dict) -> tuple[str | None, str]:
    """`(group_name, scope_kind)` for tier-or-family grouping within a wave."""
    if lane.get("tier") is not None:
        return lane["tier"], "tier_wave"
    if lane.get("family") is not None:
        return lane["family"], "family_wave"
    return None, "wave"


def wave_noise_bands(lanes: list[dict]) -> dict:
    """Compute sibling noise bands per Wave and per `(seal, wave, tier_or_family)`.

    Returns `{"by_wave": {(seal, wave_key): stats}, "by_group": {(seal, wave_key, group): stats},
    "by_lane": {lane_id: band_dict | None}}`. Each lane prefers its
    `(seal, wave, tier_or_family)` sibling group when `>= 3` scored siblings
    exist, falling back to `(seal, wave)` when `>= 3` scored lanes exist.
    """
    wave_scores: dict[tuple, list[float]] = {}
    group_scores: dict[tuple, list[float]] = {}
    for lane in lanes:
        score = lane.get("score")
        if not _finite_number(score):
            continue
        wkey = _wave_key(lane)
        if wkey is None:
            continue
        seal = _seal_of(lane)
        wave_scores.setdefault((seal, wkey), []).append(float(score))
        group, _ = _group_of(lane)
        if group is not None:
            group_scores.setdefault((seal, wkey, group), []).append(float(score))

    by_wave = {k: stats for k, vals in wave_scores.items() if (stats := spread_stats(vals)) is not None}
    by_group = {k: stats for k, vals in group_scores.items() if (stats := spread_stats(vals)) is not None}

    by_lane: dict[str, dict | None] = {}
    for lane in lanes:
        wkey = _wave_key(lane)
        if wkey is None:
            by_lane[lane["id"]] = None
            continue
        seal = _seal_of(lane)
        group, scope_kind = _group_of(lane)
        label = _wave_label(lane, wkey)
        g_stats = by_group.get((seal, wkey, group)) if group is not None else None
        if g_stats is not None:
            by_lane[lane["id"]] = {
                **g_stats,
                "scope": scope_kind,
                "group": group,
                "wave_key": wkey,
                "wave_label": label,
            }
        else:
            w_stats = by_wave.get((seal, wkey))
            if w_stats is not None:
                by_lane[lane["id"]] = {
                    **w_stats,
                    "scope": "wave",
                    "group": None,
                    "wave_key": wkey,
                    "wave_label": label,
                }
            else:
                by_lane[lane["id"]] = None

    return {"by_wave": by_wave, "by_group": by_group, "by_lane": by_lane}


def judge_noise_band(
    delta: float | None,
    gain: float | None,
    noise_band: dict | None,
    epsilon: float = 0.0,
    reference_id: str | None = None,
) -> dict | None:
    """Compare a lane/pair `delta` against both Contract `epsilon` and `noise_band`."""
    if noise_band is None:
        return None
    eps = float(epsilon or 0.0)
    band = float(noise_band["band"])
    effective_band = max(eps, band)
    if delta is None or not _finite_number(delta):
        return {
            **noise_band,
            "reference_id": reference_id,
            "delta": None,
            "gain": None,
            "epsilon": eps,
            "effective_band": effective_band,
            "within_noise_band": None,
            "beats_epsilon": None,
            "beats_noise": None,
            "sub_noise_gain": False,
        }
    abs_d = abs(float(delta))
    beats_epsilon = abs_d > 0.0 and abs_d + EPSILON_SLACK >= eps
    beats_noise = abs_d > band + EPSILON_SLACK
    within_noise_band = (not beats_noise) or (eps > 0.0 and not beats_epsilon)
    sub_noise_gain = bool(gain is not None and _finite_number(gain) and gain > 0.0 and within_noise_band)
    return {
        **noise_band,
        "reference_id": reference_id,
        "delta": float(delta),
        "gain": float(gain) if gain is not None and _finite_number(gain) else None,
        "epsilon": eps,
        "effective_band": effective_band,
        "within_noise_band": within_noise_band,
        "beats_epsilon": beats_epsilon,
        "beats_noise": beats_noise,
        "sub_noise_gain": sub_noise_gain,
    }


# --- 3. Auto-LOSO Single-Slice Alarm ---------------------------------------


def _guards_broken_by_drop(
    b: dict,
    guards: list[dict],
    agg_b: float,
    dropped_b: float,
    shared_vals_b: list[float],
    rest_vals_b: list[float],
    direction: str,
) -> list[str]:
    """Numeric Contract guards on aggregate/score or min_slice that pass on `b`
    with all shared slices but fail when the dominant slice is dropped."""
    if not guards:
        return []
    b_guards = b.get("guards") or {}
    b_score = b.get("score")
    broken: list[str] = []
    for g in guards:
        threshold = g.get("value")
        if isinstance(threshold, bool) or not _finite_number(threshold):
            continue
        name = g.get("name") or ""
        lname = name.lower()
        if lname in ("score", "aggregate", "mean_slice"):
            if _guard_check(g, agg_b) == "pass" and _guard_check(g, dropped_b) == "fail":
                broken.append(name)
            continue
        if lname in ("min_slice", "worst_slice"):
            orig_worst = max(shared_vals_b) if direction == "min" else min(shared_vals_b)
            rest_worst = max(rest_vals_b) if direction == "min" else min(rest_vals_b)
            if _guard_check(g, orig_worst) == "pass" and _guard_check(g, rest_worst) == "fail":
                broken.append(name)
            continue
        # Guard whose reported value tracks the lane's score/aggregate directly.
        rep = b_guards.get(name)
        if _finite_number(rep) and (
            abs(float(rep) - agg_b) <= 1e-6
            or (_finite_number(b_score) and abs(float(rep) - float(b_score)) <= 1e-6)
        ):
            if _guard_check(g, agg_b) == "pass" and _guard_check(g, dropped_b) == "fail":
                broken.append(name)
    return broken


def single_slice_alarm_for_pair(
    a: dict | None,
    b: dict,
    direction: str = "max",
    epsilon: float = 0.0,
    guards: list[dict] = (),
) -> dict | None:
    """Detect whether `b`'s improvement over `a` is dominated by a single Slice.

    Triggers when `b` improves over `a` across `>= 2` shared numeric slices in
    the same Seal AND either:
      1. one slice accounts for strictly more than 50% of the aggregate `Δ`, OR
      2. removing that single slice drops the aggregate gain below `epsilon`,
         to `<= 0`, or breaks a numeric aggregate/score Contract guard.
    """
    direction = direction or "max"
    eps = float(epsilon or 0.0)
    if a is None or a["id"] == b["id"]:
        return None
    if _seal_of(a) != _seal_of(b):
        return None
    va, vb = _slice_values(a), _slice_values(b)
    shared = sorted(set(va) & set(vb))
    m = len(shared)
    if m < MIN_LOSO_SLICES:
        return None

    agg_a = _mean([va[s] for s in shared])
    agg_b = _mean([vb[s] for s in shared])
    agg_delta = agg_b - agg_a
    agg_gain = _gain(agg_b, agg_a, direction)
    if agg_gain <= 0.0:
        return None

    agg_outcome = _judge(agg_b, agg_a, direction, eps)
    sa, sb = a.get("score"), b.get("score")
    score_outcome = _judge(float(sb), float(sa), direction, eps) if (_finite_number(sa) and _finite_number(sb)) else None
    if agg_outcome != "win" and score_outcome != "win":
        return None

    slice_gains = {s: _gain(vb[s], va[s], direction) for s in shared}
    total_gain = math.fsum(slice_gains.values())
    if total_gain <= 0.0:
        return None

    shared_vals_b = [vb[s] for s in shared]
    candidates = []
    for s in shared:
        rest = [t for t in shared if t != s]
        dropped_a = _mean([va[t] for t in rest])
        dropped_b = _mean([vb[t] for t in rest])
        dropped_delta = dropped_b - dropped_a
        dropped_gain = _gain(dropped_b, dropped_a, direction)
        dropped_outcome = _judge(dropped_b, dropped_a, direction, eps)
        share = slice_gains[s] / total_gain
        drops_below_epsilon = agg_outcome == "win" and dropped_outcome != "win"
        failed_guards = _guards_broken_by_drop(
            b, list(guards), agg_b, dropped_b, shared_vals_b, [vb[t] for t in rest], direction
        )
        drops_below_guard = bool(failed_guards)
        kills_gain = bool(drops_below_epsilon or drops_below_guard or dropped_gain <= 0.0)
        candidates.append({
            "dominant_slice": s,
            "share": share,
            "slice_gain": slice_gains[s],
            "slice_delta": vb[s] - va[s],
            "aggregate_delta": agg_delta,
            "aggregate_gain": agg_gain,
            "dropped_delta": dropped_delta,
            "dropped_gain": dropped_gain,
            "dropped_score": dropped_b,
            "dropped_a": dropped_a,
            "dropped_outcome": dropped_outcome,
            "kills_gain": kills_gain,
            "drops_below_epsilon": drops_below_epsilon,
            "drops_below_guard": drops_below_guard,
            "failed_guards": failed_guards,
            "reference_id": a["id"],
            "n_shared": m,
        })

    # Pick the slice with highest positive share (tie-break: lowest dropped_gain, then name).
    dominant = min(candidates, key=lambda c: (-c["share"], c["dropped_gain"], c["dominant_slice"]))
    if dominant["share"] > SINGLE_SLICE_SHARE_THRESHOLD + EPSILON_SLACK or dominant["kills_gain"]:
        return dominant
    # Fallback: if any other slice triggers kills_gain (e.g., guard failure), report the most damaging.
    killers = [c for c in candidates if c["kills_gain"]]
    if killers:
        return min(killers, key=lambda c: (c["dropped_gain"], -c["share"], c["dominant_slice"]))
    return None


# --- 4. Devil's Advocate Strip ---------------------------------------------


def _worst_slice_item(
    lane: dict,
    comparison_lane: dict | None,
    direction: str,
    has_stronger_catch: bool,
) -> dict | None:
    """Deterministic worst-moving (or weakest) Slice item for Devil's Advocate."""
    vb = _slice_values(lane)
    if comparison_lane is not None and comparison_lane["id"] != lane["id"] and _seal_of(comparison_lane) == _seal_of(lane):
        va = _slice_values(comparison_lane)
        shared = sorted(set(va) & set(vb))
        if shared:
            rows = [
                {"name": s, "a": va[s], "b": vb[s], "delta": vb[s] - va[s], "gain": _gain(vb[s], va[s], direction)}
                for s in shared
            ]
            worst = min(rows, key=lambda r: (r["gain"], r["name"]))
            ref = comparison_lane["id"]
            if worst["gain"] < 0.0:
                return {
                    "kind": "worst_slice",
                    "severity": "low",
                    "title": "Worst-moving slice",
                    "summary": (
                        f"{worst['name']} moved {_signed(worst['delta'])} "
                        f"({_fmt(worst['a'])} → {_fmt(worst['b'])}) vs {ref}"
                    ),
                    "detail": {
                        "slice": worst["name"],
                        "a": worst["a"],
                        "b": worst["b"],
                        "delta": worst["delta"],
                        "gain": worst["gain"],
                        "reference_id": ref,
                    },
                }
            if not has_stronger_catch:
                return {
                    "kind": "worst_slice",
                    "severity": "low",
                    "title": "Weakest-moving slice",
                    "summary": (
                        f"{worst['name']} moved least ({_signed(worst['delta'])}, "
                        f"{_fmt(worst['a'])} → {_fmt(worst['b'])}) vs {ref}"
                    ),
                    "detail": {
                        "slice": worst["name"],
                        "a": worst["a"],
                        "b": worst["b"],
                        "delta": worst["delta"],
                        "gain": worst["gain"],
                        "reference_id": ref,
                    },
                }
            return None

    # No same-Seal comparison lane with shared slices: name the lane's weakest slice if no stronger catch.
    if vb and not has_stronger_catch:
        if direction == "min":
            name, val = max(sorted(vb.items()), key=lambda kv: kv[1])
        else:
            name, val = min(sorted(vb.items()), key=lambda kv: kv[1])
        return {
            "kind": "worst_slice",
            "severity": "low",
            "title": "Weakest slice",
            "summary": f"{name} is the weakest slice ({_fmt(val)})",
            "detail": {"slice": name, "b": val, "reference_id": None},
        }
    return None


def devils_advocate_items(
    lane: dict,
    *,
    comparison_lane: dict | None = None,
    baseline_twin: dict | None = None,
    single_slice_alarm: dict | None = None,
    noise_band: dict | None = None,
    direction: str = "max",
    epsilon: float = 0.0,
) -> list[dict]:
    """Assemble deterministic counter-evidence ordered by severity:
    1. Closest baseline twin (`r >= threshold`)
    2. Single-slice LOSO collapse / dominance
    3. Sub-noise delta (inside wave sibling noise band)
    4. Worst-moving (or weakest) slice
    """
    items: list[dict] = []

    if baseline_twin is not None:
        items.append({
            "kind": "baseline_twin",
            "severity": "high",
            "title": "Baseline twin",
            "summary": (
                f"≈ {baseline_twin['baseline_id']} (r={baseline_twin['r']:.2f} "
                f"across {baseline_twin['shared_slices']} slices)"
            ),
            "detail": {
                "baseline_id": baseline_twin["baseline_id"],
                "r": baseline_twin["r"],
                "shared_slices": baseline_twin["shared_slices"],
                "threshold": baseline_twin["threshold"],
            },
        })

    if single_slice_alarm is not None:
        pct = round(single_slice_alarm["share"] * 100)
        ref = single_slice_alarm["reference_id"]
        if single_slice_alarm["kills_gain"]:
            title = "Single-slice LOSO collapse"
            summary = (
                f"{single_slice_alarm['dominant_slice']} drives {pct}% of Δ vs {ref}; "
                f"dropping it leaves Δ {_signed(single_slice_alarm['dropped_delta'])} "
                f"(mean {_fmt(single_slice_alarm['dropped_score'])})"
            )
            severity = "high"
        else:
            title = "Single-slice dominated"
            summary = (
                f"{single_slice_alarm['dominant_slice']} contributes {pct}% of Δ vs {ref}; "
                f"dropping it leaves Δ {_signed(single_slice_alarm['dropped_delta'])} "
                f"(mean {_fmt(single_slice_alarm['dropped_score'])})"
            )
            severity = "medium"
        items.append({
            "kind": "single_slice_alarm",
            "severity": severity,
            "title": title,
            "summary": summary,
            "detail": {
                "dominant_slice": single_slice_alarm["dominant_slice"],
                "share": single_slice_alarm["share"],
                "dropped_delta": single_slice_alarm["dropped_delta"],
                "dropped_score": single_slice_alarm["dropped_score"],
                "kills_gain": single_slice_alarm["kills_gain"],
                "reference_id": ref,
            },
        })

    if noise_band is not None and noise_band.get("within_noise_band") is True and noise_band.get("delta") is not None:
        ref = noise_band.get("reference_id") or "parent"
        wlabel = noise_band.get("wave_label") or "wave"
        is_gain = bool(noise_band.get("sub_noise_gain"))
        title = "Inside wave noise band" if is_gain else "Within wave noise band"
        eps_part = f", ε={_fmt(epsilon)}" if epsilon else ""
        summary = (
            f"Δ {_signed(noise_band['delta'])} vs {ref} sits within {wlabel} sibling spread "
            f"(band {_fmt(noise_band['band'])}, n={noise_band['n_siblings']}{eps_part})"
        )
        items.append({
            "kind": "within_noise_band",
            "severity": "medium",
            "title": title,
            "summary": summary,
            "detail": {
                "delta": noise_band["delta"],
                "gain": noise_band.get("gain"),
                "band": noise_band["band"],
                "range": noise_band["range"],
                "half_range": noise_band["half_range"],
                "iqr": noise_band["iqr"],
                "mad": noise_band["mad"],
                "epsilon": noise_band["epsilon"],
                "n_siblings": noise_band["n_siblings"],
                "scope": noise_band["scope"],
                "wave_label": wlabel,
                "reference_id": noise_band.get("reference_id"),
                "sub_noise_gain": is_gain,
            },
        })

    worst = _worst_slice_item(lane, comparison_lane, direction, has_stronger_catch=bool(items))
    if worst is not None:
        items.append(worst)

    return items


# --- 5. Slab & Pair integration hooks --------------------------------------


def resolve_threshold(meta: dict | None, override: float | None = None) -> float:
    if override is not None:
        return float(override)
    if meta and _finite_number(meta.get("baseline_twin_threshold")):
        return float(meta["baseline_twin_threshold"])
    return BASELINE_TWIN_THRESHOLD


def parse_threshold_param(query: dict) -> float | None:
    """Parse optional `?baseline_twin_threshold=...` query parameter (in (0, 1])."""
    values = query.get("baseline_twin_threshold") or []
    if not values or values[0] == "":
        return None
    raw = values[0]
    try:
        val = float(raw)
    except ValueError:
        raise ValueError(f"baseline_twin_threshold must be a number in (0, 1]; got {raw!r}") from None
    if not math.isfinite(val) or not (0.0 < val <= 1.0):
        raise ValueError(f"baseline_twin_threshold must be in (0, 1]; got {raw!r}")
    return val


def apply_honesty(
    lanes: list[dict],
    segments: list[dict],
    meta: dict,
    baseline_threshold: float | None = None,
) -> dict:
    """Attach passive honesty overlays to freshly projected `lanes` and `segments`.

    Sets on each lane:
      * `is_baseline`: bool
      * `baseline_twin`: dict | None
      * `noise_band`: dict | None
      * `single_slice_alarm`: dict | None (against same-Seal primary parent)
      * `devils_advocate`: list[dict]
    Sets on each wave segment (and each `by_tier` entry):
      * `noise_band`: dict | None
    Returns a summary dict for `projection["honesty"]`.
    """
    direction = meta.get("direction") or "max"
    epsilon = float(meta.get("epsilon") or 0.0)
    guards = list(meta.get("guards") or [])
    threshold = resolve_threshold(meta, baseline_threshold)

    twins = baseline_twins(lanes, threshold=threshold)
    bands = wave_noise_bands(lanes)

    for seg in segments:
        seg_band = bands["by_wave"].get((seg["seal"], seg["key"]))
        seg["noise_band"] = seg_band
        for tier_name, stats in (seg.get("by_tier") or {}).items():
            stats["noise_band"] = bands["by_group"].get((seg["seal"], seg["key"], tier_name)) or seg_band

    by_id = {lane["id"]: lane for lane in lanes}
    prev_frontier_by_seal: dict = {}
    baseline_ids: list[str] = []
    twin_count = 0
    alarm_count = 0
    sub_noise_count = 0

    for lane in lanes:
        seal = _seal_of(lane)
        is_base = is_baseline_lane(lane)
        lane["is_baseline"] = is_base
        if is_base:
            baseline_ids.append(lane["id"])

        twin = twins.get(lane["id"])
        lane["baseline_twin"] = twin
        if twin is not None:
            twin_count += 1

        parents = lane.get("parents") or []
        parent = by_id.get(parents[0]) if parents else None
        same_seal_parent = parent if (parent is not None and _seal_of(parent) == seal) else None

        # Reference lane for noise band delta: primary parent in same Seal,
        # else previous Frontier leader in same Seal if this lane is on the Frontier.
        ref = same_seal_parent if (same_seal_parent is not None and _finite_number(same_seal_parent.get("score"))) else None
        if ref is None and lane.get("frontier"):
            prev_leader = prev_frontier_by_seal.get(seal)
            if prev_leader is not None and _finite_number(prev_leader.get("score")):
                ref = prev_leader

        delta = gain_val = None
        if ref is not None and _finite_number(lane.get("score")) and _finite_number(ref.get("score")):
            delta = float(lane["score"]) - float(ref["score"])
            gain_val = _gain(float(lane["score"]), float(ref["score"]), direction)

        nb = judge_noise_band(
            delta,
            gain_val,
            bands["by_lane"].get(lane["id"]),
            epsilon=epsilon,
            reference_id=ref["id"] if ref is not None else None,
        )
        lane["noise_band"] = nb
        if nb is not None and nb.get("sub_noise_gain"):
            sub_noise_count += 1

        alarm = single_slice_alarm_for_pair(
            same_seal_parent, lane, direction=direction, epsilon=epsilon, guards=guards
        )
        lane["single_slice_alarm"] = alarm
        if alarm is not None:
            alarm_count += 1

        lane["devils_advocate"] = devils_advocate_items(
            lane,
            comparison_lane=same_seal_parent,
            baseline_twin=twin,
            single_slice_alarm=alarm,
            noise_band=nb,
            direction=direction,
            epsilon=epsilon,
        )

        if lane.get("frontier"):
            prev_frontier_by_seal[seal] = lane

    return {
        "baseline_twin_threshold": threshold,
        "baseline_ids": baseline_ids,
        "twin_count": twin_count,
        "alarm_count": alarm_count,
        "sub_noise_count": sub_noise_count,
    }


def enrich_pair(
    pair: dict,
    a: dict | None,
    b: dict,
    all_lanes: list[dict],
    meta: dict,
    baseline_threshold: float | None = None,
) -> dict:
    """Attach passive honesty overlays to a pair comparison response (`GET .../diff`)."""
    direction = meta.get("direction") or "max"
    epsilon = float(meta.get("epsilon") or 0.0)
    guards = list(meta.get("guards") or [])
    threshold = resolve_threshold(meta, baseline_threshold)

    baselines = [lane for lane in all_lanes if is_baseline_lane(lane)]
    twin_b = baseline_twin_for(b, baselines, threshold=threshold)

    bands = wave_noise_bands(all_lanes)
    raw_band = bands["by_lane"].get(b["id"])
    score_info = pair.get("score") or {}
    agg_info = (pair.get("paired") or {}).get("aggregate") or {}
    if pair.get("comparable"):
        if score_info.get("delta") is not None:
            delta, gain_val = score_info.get("delta"), score_info.get("gain")
        else:
            delta, gain_val = agg_info.get("delta"), agg_info.get("gain")
        nb = judge_noise_band(
            delta,
            gain_val,
            raw_band,
            epsilon=epsilon,
            reference_id=a["id"] if a is not None else None,
        )
    else:
        nb = judge_noise_band(None, None, raw_band, epsilon=epsilon, reference_id=None)

    alarm = single_slice_alarm_for_pair(a, b, direction=direction, epsilon=epsilon, guards=guards)
    da = devils_advocate_items(
        b,
        comparison_lane=a if pair.get("comparable") else None,
        baseline_twin=twin_b,
        single_slice_alarm=alarm,
        noise_band=nb,
        direction=direction,
        epsilon=epsilon,
    )
    return {
        **pair,
        "baseline_twin": twin_b,
        "noise_band": nb,
        "single_slice_alarm": alarm,
        "devils_advocate": da,
    }
