"""Ticket 14: Structured design axes, source-anchor verification, Morphological
Axis Sheet, Strip Names labels, and Confounded-Pair Guard.

Pure projection functions take plain slab/lane dicts plus optional `src_texts`
(`{lane_id: {filename: text_or_bytes}}`) and never perform I/O or mutate input.
`load_src_texts(store, slug, lane_records)` is the single daemon-side helper
that reads immutable `--src` snapshots from `Store` and caches decoded text.
"""

from __future__ import annotations

import math
import threading

AXIS_PREFIX = "axis."
ANCHOR_PREFIX = "axis_anchor."
AXIS_STATUSES = ("fixed", "eligible", "selected", "unknown")

DEFAULT_MAX_AXES = 6
DEFAULT_MAX_SLICES = 4
UNSORTED = "unsorted"

_UNKNOWN_TOKENS = frozenset({"", "—", "?", "unknown"})


# --- pure helpers -----------------------------------------------------------


def _decode_text(data) -> str | None:
    if isinstance(data, str):
        return data
    if isinstance(data, (bytes, bytearray)):
        if b"\x00" in data:
            return None
        try:
            return bytes(data).decode("utf-8")
        except UnicodeDecodeError:
            return None
    return None


def _scalar_to_str(raw) -> str:
    if isinstance(raw, bool):
        return "true" if raw else "false"
    return str(raw)


def lane_meta(lane: dict) -> dict:
    """Merged `meta` mapping for a lane across `lane["meta"]` and its
    observations in chronological order."""
    merged: dict = {}
    if isinstance(lane.get("meta"), dict):
        merged.update(lane["meta"])
    for obs in lane.get("observations") or []:
        m = obs.get("meta")
        if isinstance(m, dict):
            merged.update(m)
    return merged


def parse_axis_value(raw) -> tuple[str | None, str]:
    """Parse one `axis.<dim>` value into `(value, status)`.

    Optional trailing `@fixed`, `@eligible`, `@selected`, or `@unknown` sets
    `status` (default `fixed`). Missing/blank/`—`/`?`/`unknown` values stay
    visibly `(None, "unknown")` rather than being omitted or coerced.
    """
    if raw is None:
        return None, "unknown"
    if isinstance(raw, bool):
        return ("true" if raw else "false"), "fixed"
    if isinstance(raw, (int, float)):
        if isinstance(raw, float) and not math.isfinite(raw):
            return None, "unknown"
        return str(raw), "fixed"
    text = str(raw).strip()
    status = "fixed"
    if "@" in text:
        head, tail = text.rsplit("@", 1)
        tail_l = tail.strip().lower()
        if tail_l in AXIS_STATUSES:
            text = head.strip()
            status = tail_l
    if text.lower() in _UNKNOWN_TOKENS:
        return None, "unknown"
    return text, status


def _lane_source_texts(lane_id: str, src_texts: dict | None) -> list[str] | None:
    """Decoded text contents of a lane's `--src` snapshot, or None if absent."""
    if not src_texts or lane_id not in src_texts:
        return None
    files = src_texts[lane_id]
    if not files:
        return None
    texts = []
    for raw in files.values():
        txt = _decode_text(raw)
        if txt is not None:
            texts.append(txt)
    return texts if texts else None


def verify_anchor(anchor: str | None, texts: list[str] | None) -> bool | None:
    """Check whether literal `anchor` appears in at least one `--src` text.

    Returns:
      - `None` when `anchor` is None or the lane has no text `--src` snapshot.
      - `True` when `anchor` appears literally in any `--src` file.
      - `False` when `--src` exists and `anchor` is absent (renders hollow `◯`).
    """
    if anchor is None or texts is None:
        return None
    return any(anchor in txt for txt in texts)


def missing_cell() -> dict:
    return {"value": None, "status": "unknown", "anchored": None, "anchor": None}


def extract_lane_axes(lane: dict, src_texts: dict | None = None) -> dict[str, dict]:
    """Extract all `axis.<dim>` entries on `lane`, verifying literal `--src`
    anchors when `src_texts` contains text snapshots for `lane["id"]`."""
    meta = lane_meta(lane)
    anchors: dict[str, str] = {}
    raw_axes: dict[str, object] = {}
    for key, val in meta.items():
        if not isinstance(key, str):
            continue
        if key.startswith(AXIS_PREFIX):
            dim = key[len(AXIS_PREFIX):].strip()
            if dim:
                raw_axes[dim] = val
        elif key.startswith(ANCHOR_PREFIX):
            dim = key[len(ANCHOR_PREFIX):].strip()
            if dim and val is not None:
                tok = _scalar_to_str(val).strip()
                if tok:
                    anchors[dim] = tok

    if not raw_axes:
        return {}

    texts = _lane_source_texts(lane["id"], src_texts)
    out: dict[str, dict] = {}
    for dim in sorted(raw_axes):
        value, status = parse_axis_value(raw_axes[dim])
        if value is None:
            anchor = None
            anchored = None
        else:
            anchor = anchors.get(dim, value)
            anchored = verify_anchor(anchor, texts)
        out[dim] = {
            "value": value,
            "status": status,
            "anchored": anchored,
            "anchor": anchor,
        }
    return out


def format_stripped_label(axes_map: dict[str, dict], entry_index: int | None = None,
                          dims: list[str] | None = None) -> str:
    """Bare axis tuple for Strip Names mode, falling back to `#<entry_index>`
    when no axes are logged."""
    if not axes_map:
        return f"#{entry_index}" if entry_index is not None else "#?"
    ordered = list(dims) if dims is not None else sorted(axes_map)
    if not ordered:
        return f"#{entry_index}" if entry_index is not None else "#?"
    parts = []
    for dim in ordered:
        cell = axes_map.get(dim)
        val = cell["value"] if cell and cell.get("value") is not None else "—"
        parts.append(f"{dim}={val}")
    return " · ".join(parts)


def annotate_lanes(lanes: list[dict], src_texts: dict | None = None) -> list[dict]:
    """Return shallow copies of `lanes` stamped with `axes` and `stripped_label`."""
    out = []
    for lane in lanes:
        copy = dict(lane)
        ax = extract_lane_axes(lane, src_texts)
        copy["axes"] = ax
        copy["stripped_label"] = format_stripped_label(ax, lane.get("entry_index"))
        out.append(copy)
    return out


# --- Morphological Axis Sheet -----------------------------------------------


def _numeric_slice_val(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if math.isfinite(v) else None


def _rank_slices(lanes: list[dict], max_slices: int) -> tuple[list[str], list[str]]:
    by_name: dict[str, list[float]] = {}
    for lane in lanes:
        for name, raw in (lane.get("slices") or {}).items():
            v = _numeric_slice_val(raw)
            if v is not None:
                by_name.setdefault(name, []).append(v)
    ranked = sorted(
        by_name,
        key=lambda n: (-len(by_name[n]), -(max(by_name[n]) - min(by_name[n])), n),
    )
    return ranked[:max_slices], sorted(by_name)


def build_group_sheet(
    *,
    key: str,
    label: str,
    kind: str,
    tier: str,
    families: list[str],
    lanes: list[dict],
    max_columns: int = DEFAULT_MAX_AXES,
    max_slices: int = DEFAULT_MAX_SLICES,
) -> dict:
    """Build one Morphological Matrix group for a Tier or family."""
    ordered_lanes = sorted(lanes, key=lambda l: (l.get("entry_index") or 0, l["id"]))
    all_axes = sorted({dim for lane in ordered_lanes for dim in (lane.get("axes") or {})})

    varying_stats: list[tuple[int, int, str]] = []
    constant_axes: dict[str, str] = {}
    unknown_axes: list[str] = []

    for dim in all_axes:
        non_null = []
        for lane in ordered_lanes:
            cell = (lane.get("axes") or {}).get(dim)
            if cell and cell.get("value") is not None:
                non_null.append(cell["value"])
        distinct = sorted(set(non_null))
        if len(distinct) >= 2:
            varying_stats.append((-len(non_null), -len(distinct), dim))
        elif len(distinct) == 1:
            constant_axes[dim] = distinct[0]
        else:
            unknown_axes.append(dim)

    varying_stats.sort()
    varying_axes = [dim for _, _, dim in varying_stats]
    columns = varying_axes[:max_columns]
    hidden_varying_axes = varying_axes[max_columns:]
    has_more_axes = len(varying_axes) > len(columns)

    slice_columns, all_slices = _rank_slices(ordered_lanes, max_slices)

    rows = []
    for lane in ordered_lanes:
        lane_axes = lane.get("axes") or {}
        cells = {}
        for dim in all_axes:
            cell = lane_axes.get(dim)
            cells[dim] = dict(cell) if cell is not None else missing_cell()
        lane_slices = lane.get("slices") or {}
        row_slices = {s: _numeric_slice_val(lane_slices.get(s)) for s in slice_columns}
        rows.append({
            "id": lane["id"],
            "entry_index": lane.get("entry_index"),
            "family": lane.get("family"),
            "tier": lane.get("tier") or tier,
            "score": lane.get("score"),
            "scored": lane.get("score") is not None,
            "seal_scope": lane.get("seal_scope"),
            "frontier": bool(lane.get("frontier")),
            "leader": bool(lane.get("leader")),
            "spine": bool(lane.get("spine")),
            "guard_status": lane.get("guard_status"),
            "stripped_label": lane.get("stripped_label") or format_stripped_label(
                lane_axes, lane.get("entry_index")
            ),
            "cells": cells,
            "slices": row_slices,
        })

    return {
        "key": key,
        "label": label,
        "kind": kind,
        "tier": tier,
        "families": list(families),
        "lane_count": len(rows),
        "all_axes": all_axes,
        "varying_axes": varying_axes,
        "columns": columns,
        "has_more_axes": has_more_axes,
        "hidden_varying_axes": hidden_varying_axes,
        "constant_axes": constant_axes,
        "unknown_axes": unknown_axes,
        "slice_columns": slice_columns,
        "all_slices": all_slices,
        "rows": rows,
    }


def build_axis_sheet(
    lanes: list[dict],
    tiers: list[dict] | None = None,
    src_texts: dict | None = None,
    max_columns: int = DEFAULT_MAX_AXES,
    max_slices: int = DEFAULT_MAX_SLICES,
) -> dict:
    """Build the slab-level Morphological Axis Sheet grouped by Tier / family."""
    annotated = (
        lanes
        if src_texts is None and all("axes" in lane and "stripped_label" in lane for lane in lanes)
        else annotate_lanes(lanes, src_texts)
    )
    by_id = {lane["id"]: lane for lane in annotated}

    # Group by family (preserving first-appearance order).
    fam_buckets: dict[str, list[dict]] = {}
    for lane in annotated:
        fam = lane.get("family") or UNSORTED
        fam_buckets.setdefault(fam, []).append(lane)
    by_family = {
        fam: build_group_sheet(
            key=f"family:{fam}",
            label=fam,
            kind="family",
            tier=members[0].get("tier") or UNSORTED,
            families=[fam] if fam != UNSORTED else [],
            lanes=members,
            max_columns=max_columns,
            max_slices=max_slices,
        )
        for fam, members in fam_buckets.items()
    }

    # Group by Tier (using explicit `tiers` layout when provided).
    by_tier: dict[str, dict] = {}
    groups: list[dict] = []
    if tiers is not None:
        for t in tiers:
            t_name = t["name"]
            members = [by_id[i] for i in t.get("lane_ids") or [] if i in by_id]
            t_fams = list(t.get("families") or [])
            sheet = build_group_sheet(
                key=f"tier:{t_name}",
                label=t_name,
                kind="tier",
                tier=t_name,
                families=t_fams,
                lanes=members,
                max_columns=max_columns,
                max_slices=max_slices,
            )
            by_tier[t_name] = sheet
            if not members:
                continue
            if t.get("inbox"):
                # Split unsorted inbox by logged family so un-promoted families
                # each get a clean family-scoped Morphological Matrix.
                inbox_fams: dict[str, list[dict]] = {}
                for lane in members:
                    fam = lane.get("family") or UNSORTED
                    inbox_fams.setdefault(fam, []).append(lane)
                for fam, f_members in inbox_fams.items():
                    if fam == UNSORTED:
                        groups.append(build_group_sheet(
                            key=f"tier:{UNSORTED}",
                            label=UNSORTED,
                            kind="tier",
                            tier=UNSORTED,
                            families=[],
                            lanes=f_members,
                            max_columns=max_columns,
                            max_slices=max_slices,
                        ))
                    else:
                        groups.append(build_group_sheet(
                            key=f"family:{fam}",
                            label=fam,
                            kind="family",
                            tier=UNSORTED,
                            families=[fam],
                            lanes=f_members,
                            max_columns=max_columns,
                            max_slices=max_slices,
                        ))
            else:
                groups.append(sheet)
    else:
        tier_buckets: dict[str, list[dict]] = {}
        for lane in annotated:
            t_name = lane.get("tier") or lane.get("family") or UNSORTED
            tier_buckets.setdefault(t_name, []).append(lane)
        for t_name, members in tier_buckets.items():
            t_fams = sorted({l["family"] for l in members if l.get("family")})
            sheet = build_group_sheet(
                key=f"tier:{t_name}",
                label=t_name,
                kind="tier",
                tier=t_name,
                families=t_fams,
                lanes=members,
                max_columns=max_columns,
                max_slices=max_slices,
            )
            by_tier[t_name] = sheet
            groups.append(sheet)

    return {
        "max_columns": max_columns,
        "groups": groups,
        "by_family": by_family,
        "by_tier": by_tier,
    }


# --- Confounded-Pair Guard & Isolating-Pair Redirect ------------------------


def _axes_for(lane: dict, src_texts: dict | None) -> dict[str, dict]:
    if src_texts is None and isinstance(lane.get("axes"), dict):
        return lane["axes"]
    return extract_lane_axes(lane, src_texts)


def _diff_dims(axes_a: dict[str, dict], axes_b: dict[str, dict]) -> list[str]:
    dims = sorted(set(axes_a) | set(axes_b))
    out = []
    for dim in dims:
        va = (axes_a.get(dim) or missing_cell())["value"]
        vb = (axes_b.get(dim) or missing_cell())["value"]
        if va != vb:
            out.append(dim)
    return out


def _bracket_sort_key(item: dict) -> tuple:
    val = item["value"]
    entry = item.get("entry_index") or 0
    if val is None:
        return (2, 0.0, "", entry, item["id"])
    try:
        num = float(val)
        if math.isfinite(num):
            return (0, num, val, entry, item["id"])
    except ValueError:
        pass
    return (1, 0.0, val, entry, item["id"])


def _find_isolating_pairs(
    a: dict,
    b: dict,
    axes_a: dict[str, dict],
    axes_b: dict[str, dict],
    differing_dims: list[str],
    pool: list[dict],
    axes_by_id: dict[str, dict[str, dict]],
    stripped_by_id: dict[str, str],
) -> list[dict]:
    """For each differing axis between `a` and `b`, pick the nearest candidate
    pair involving `a` or `b` that differs on *exactly* that one axis."""
    suggestions: list[dict] = []
    fam_a, fam_b = a.get("family"), b.get("family")
    tier_a, tier_b = a.get("tier"), b.get("tier")

    for dim in differing_dims:
        val_a = (axes_a.get(dim) or missing_cell())["value"]
        val_b = (axes_b.get(dim) or missing_cell())["value"]
        endpoints = {val_a, val_b}
        candidates = []

        for cand in pool:
            cid = cand["id"]
            if cid == a["id"] or cid == b["id"]:
                continue
            axes_c = axes_by_id[cid]

            # Option 1: (cand -> b) isolates `dim` while explaining `b`.
            if _diff_dims(axes_c, axes_b) == [dim]:
                vc = (axes_c.get(dim) or missing_cell())["value"]
                same_fam = bool(fam_b and cand.get("family") == fam_b) or bool(
                    fam_a and cand.get("family") == fam_a
                )
                same_tier = bool(tier_b and cand.get("tier") == tier_b) or bool(
                    tier_a and cand.get("tier") == tier_a
                )
                fam_rank = 0 if same_fam else (1 if same_tier else 2)
                matches_end = {vc, val_b} == endpoints
                scored_rank = 0 if (cand.get("score") is not None and cand.get("eligible", True)) else (
                    1 if cand.get("score") is not None else 2
                )
                dist = abs((cand.get("entry_index") or 0) - (b.get("entry_index") or 0))
                rank = (fam_rank, 0 if matches_end else 1, 0, scored_rank, dist, cand.get("entry_index") or 0, cid)
                candidates.append((rank, {
                    "axis": dim,
                    "a": cid,
                    "b": b["id"],
                    "a_value": vc,
                    "b_value": val_b,
                    "a_score": cand.get("score"),
                    "b_score": b.get("score"),
                    "a_stripped": stripped_by_id[cid],
                    "b_stripped": stripped_by_id[b["id"]],
                    "matches_endpoints": matches_end,
                    "same_family": same_fam,
                }))

            # Option 2: (a -> cand) isolates `dim` starting from `a`.
            if _diff_dims(axes_a, axes_c) == [dim]:
                vc = (axes_c.get(dim) or missing_cell())["value"]
                same_fam = bool(fam_a and cand.get("family") == fam_a) or bool(
                    fam_b and cand.get("family") == fam_b
                )
                same_tier = bool(tier_a and cand.get("tier") == tier_a) or bool(
                    tier_b and cand.get("tier") == tier_b
                )
                fam_rank = 0 if same_fam else (1 if same_tier else 2)
                matches_end = {val_a, vc} == endpoints
                scored_rank = 0 if (cand.get("score") is not None and cand.get("eligible", True)) else (
                    1 if cand.get("score") is not None else 2
                )
                dist = abs((cand.get("entry_index") or 0) - (a.get("entry_index") or 0))
                rank = (fam_rank, 0 if matches_end else 1, 1, scored_rank, dist, cand.get("entry_index") or 0, cid)
                candidates.append((rank, {
                    "axis": dim,
                    "a": a["id"],
                    "b": cid,
                    "a_value": val_a,
                    "b_value": vc,
                    "a_score": a.get("score"),
                    "b_score": cand.get("score"),
                    "a_stripped": stripped_by_id[a["id"]],
                    "b_stripped": stripped_by_id[cid],
                    "matches_endpoints": matches_end,
                    "same_family": same_fam,
                }))

        if candidates:
            candidates.sort(key=lambda item: item[0])
            suggestions.append(candidates[0][1])

    suggestions.sort(key=lambda s: (0 if s["matches_endpoints"] else 1, 0 if s["same_family"] else 1, s["axis"]))
    return suggestions


def _find_sibling_brackets(
    a: dict,
    b: dict,
    differing_dims: list[str],
    pool: list[dict],
    axes_by_id: dict[str, dict[str, dict]],
    stripped_by_id: dict[str, str],
) -> list[dict]:
    """Find single-axis sibling sets holding all other axes equal while sweeping
    one differing axis (for Small Multiples rendering)."""
    brackets: list[dict] = []
    seen_keys: set[tuple] = set()

    for dim in differing_dims:
        for anchor in (b, a):
            anchor_id = anchor["id"]
            anchor_axes = axes_by_id[anchor_id]
            anchor_fam = anchor.get("family")

            def collect(candidates: list[dict]) -> list[dict]:
                members = []
                for lane in candidates:
                    lid = lane["id"]
                    l_axes = axes_by_id[lid]
                    diffs = _diff_dims(anchor_axes, l_axes)
                    if all(d == dim for d in diffs):
                        cell = l_axes.get(dim) or missing_cell()
                        members.append({
                            "id": lid,
                            "entry_index": lane.get("entry_index"),
                            "value": cell["value"],
                            "status": cell["status"],
                            "anchored": cell["anchored"],
                            "score": lane.get("score"),
                            "scored": lane.get("score") is not None,
                            "slices": dict(lane.get("slices") or {}),
                            "stripped_label": stripped_by_id[lid],
                            "is_a": lid == a["id"],
                            "is_b": lid == b["id"],
                        })
                return members

            # Prefer same-family siblings when anchor declares a family.
            members: list[dict] = []
            if anchor_fam:
                same_fam_pool = [l for l in pool if l.get("family") == anchor_fam]
                fam_members = collect(same_fam_pool)
                if len({m["value"] for m in fam_members}) >= 2:
                    members = fam_members
            if not members:
                all_members = collect(pool)
                if len({m["value"] for m in all_members}) >= 2:
                    members = all_members

            if len(members) < 2:
                continue

            members.sort(key=_bracket_sort_key)
            dedup_key = (dim, tuple(m["id"] for m in members))
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            held_fixed = {
                k: cell["value"]
                for k, cell in sorted(anchor_axes.items())
                if k != dim and cell.get("value") is not None
            }
            brackets.append({
                "axis": dim,
                "anchor_id": anchor_id,
                "held_fixed": held_fixed,
                "lanes": members,
            })

    brackets.sort(key=lambda br: (-len(br["lanes"]), br["axis"], br["anchor_id"]))
    return brackets


def compare_axes(
    a: dict | None,
    b: dict,
    all_lanes: list[dict] | None = None,
    src_texts: dict | None = None,
) -> dict:
    """Compare structured design axes between `a` and `b`, detect confounds
    (`n_diff > 1`), and deterministically locate 1-axis isolating pairs and
    single-axis sibling brackets in the same Seal."""
    empty = {
        "n_diff": 0,
        "confounded": False,
        "differing": [],
        "shared_fixed": [],
        "isolating_pairs": [],
        "sibling_brackets": [],
    }
    if a is None:
        return {"status": "missing_lane", **empty}
    if a["id"] == b["id"]:
        return {"status": "same_lane", **empty}

    axes_a = _axes_for(a, src_texts)
    axes_b = _axes_for(b, src_texts)
    dims = sorted(set(axes_a) | set(axes_b))
    if not dims:
        return {"status": "no_axes", **empty}

    differing = []
    shared_fixed = []
    for dim in dims:
        ca = dict(axes_a.get(dim) or missing_cell())
        cb = dict(axes_b.get(dim) or missing_cell())
        if ca["value"] != cb["value"]:
            differing.append({"axis": dim, "a": ca, "b": cb})
        else:
            shared_fixed.append({"axis": dim, "value": ca["value"], "a": ca, "b": cb})

    same_seal = a.get("seal_scope") == b.get("seal_scope")
    n_diff = len(differing)
    confounded = n_diff > 1

    isolating_pairs: list[dict] = []
    sibling_brackets: list[dict] = []

    if confounded and same_seal and all_lanes:
        seal = b.get("seal_scope")
        pool = [lane for lane in all_lanes if lane.get("seal_scope") == seal]
        # Ensure a and b are in pool maps even if caller passed a subset.
        by_id = {lane["id"]: lane for lane in pool}
        by_id.setdefault(a["id"], a)
        by_id.setdefault(b["id"], b)
        pool = list(by_id.values())

        axes_by_id = {lid: _axes_for(lane, src_texts) for lid, lane in by_id.items()}
        stripped_by_id = {
            lid: (
                lane.get("stripped_label")
                if src_texts is None and lane.get("stripped_label")
                else format_stripped_label(axes_by_id[lid], lane.get("entry_index"))
            )
            for lid, lane in by_id.items()
        }
        diff_dims = [d["axis"] for d in differing]
        isolating_pairs = _find_isolating_pairs(
            a, b, axes_a, axes_b, diff_dims, pool, axes_by_id, stripped_by_id
        )
        sibling_brackets = _find_sibling_brackets(
            a, b, diff_dims, pool, axes_by_id, stripped_by_id
        )

    return {
        "status": "ok" if same_seal else "cross_seal",
        "n_diff": n_diff,
        "confounded": confounded,
        "differing": differing,
        "shared_fixed": shared_fixed,
        "isolating_pairs": isolating_pairs,
        "sibling_brackets": sibling_brackets,
    }


# --- daemon-side cached `--src` text loader ---------------------------------

_src_cache: dict = {}
_src_cache_lock = threading.Lock()


def _src_shas(record: dict) -> tuple:
    return tuple(
        sorted(
            (a["name"], a["sha256"])
            for a in record.get("artifacts") or []
            if a.get("role") == "src"
        )
    )


def load_src_texts(store, slug: str, lane_records: list[dict]) -> dict[str, dict[str, str]]:
    """Read and decode immutable `--src` text snapshots for lanes on `slug`
    that declare any `axis.*` metadata. Cached by `(slug, lane_id, src_shas)`."""
    axis_lanes: set[str] = set()
    for rec in lane_records:
        if rec.get("type") == "observation":
            m = rec.get("meta")
            if isinstance(m, dict) and any(
                isinstance(k, str) and k.startswith(AXIS_PREFIX) for k in m
            ):
                axis_lanes.add(rec["lane_id"])

    if not axis_lanes:
        return {}

    out: dict[str, dict[str, str]] = {}
    for rec in lane_records:
        if rec.get("type") != "lane":
            continue
        lane_id = rec["id"]
        if lane_id not in axis_lanes:
            continue
        shas = _src_shas(rec)
        if not shas:
            continue
        key = (slug, lane_id, shas)
        with _src_cache_lock:
            cached = _src_cache.get(key)
        if cached is None:
            raw_sources = store.sources(slug, lane_id) or {}
            decoded: dict[str, str] = {}
            for name, data in raw_sources.items():
                txt = _decode_text(data)
                if txt is not None:
                    decoded[name] = txt
            cached = decoded
            with _src_cache_lock:
                _src_cache[key] = cached
        if cached:
            out[lane_id] = cached
    return out
