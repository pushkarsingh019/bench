"""Ticket 17: Executable interventional probes (`--probe`), deterministic pairing
and predicate evaluation, discrete snapping scrubber data, and honest
`probe-looks` multiplicity accounting.

Pure functions first (no I/O, no clocks, no globals), followed by thin
store/CLI/HTTP helpers that keep the daemon's byte-carrying invariant intact.
Bench NEVER executes project code: `--probe FILE` ships immutable JSON bytes
produced by the user's own project harness.
"""

from __future__ import annotations

import base64
import json
import math
import re
import threading
from pathlib import Path

#: Supported probe envelope schema version.
SCHEMA_VERSION = 1

#: Allowed probe scopes. Only `"test"` increments `probe-looks` multiplicity.
PROBE_SCOPES = ("synthetic", "train", "test")

#: Size limit for one `--probe` JSON artifact (4 MiB).
MAX_PROBE_BYTES = 4 * 1024 * 1024

#: Maximum number of `--probe` files on a single `bench log`.
MAX_PROBE_FILES = 64

_EPS = 1e-12
_CTRL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

_MAX_ABS_DIFF_RE = re.compile(
    r"^max_abs_diff\s*(<=|<)\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)$",
    re.IGNORECASE,
)
_DELTA_RE = re.compile(
    r"^(all_)?delta\s*(>=|<=|>|<)\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)$",
    re.IGNORECASE,
)
_MONOTONE_RE = re.compile(
    r"^(?:monotone|monotonic)(?:[_\s]+(increasing|decreasing|nondecreasing|nonincreasing))?$",
    re.IGNORECASE,
)


# --- 1. Envelope validation & parsing (pure) --------------------------------


def _is_finite_num(value) -> bool:
    return (
        value is not None
        and not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _try_float(text: str) -> float | None:
    try:
        val = float(text)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _clean_str(value, what: str, required: bool = False, max_len: int = 200) -> str | None:
    if value is None:
        if required:
            raise ValueError(f"{what} is required and must be a non-empty string")
        return None
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a string; got {type(value).__name__}")
    trimmed = value.strip()
    if not trimmed:
        if required:
            raise ValueError(f"{what} must be a non-empty string")
        return None
    if len(trimmed) > max_len or _CTRL_CHARS.search(trimmed):
        raise ValueError(f"{what} contains invalid characters or exceeds {max_len} chars")
    return trimmed


def _clean_condition(value, what: str) -> tuple[str, float | None]:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{what} must be a non-empty string or finite number")
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError(f"{what} must be finite")
        # Keep clean canonical string ("0" for 0, "0.006" for 0.006).
        label = str(value)
        return label, float(value)
    if isinstance(value, str):
        trimmed = value.strip()
        if not trimmed or len(trimmed) > 200 or _CTRL_CHARS.search(trimmed):
            raise ValueError(f"{what} must be a non-empty printable string")
        return trimmed, _try_float(trimmed)
    raise ValueError(f"{what} must be a string or finite number; got {type(value).__name__}")


def _clean_x(value, what: str) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        raise ValueError(f"{what} must be a string or finite number; got bool")
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError(f"{what} must be finite")
        return str(value)
    if isinstance(value, str):
        trimmed = value.strip()
        if len(trimmed) > 200 or _CTRL_CHARS.search(trimmed):
            raise ValueError(f"{what} contains invalid characters or exceeds 200 chars")
        return trimmed
    raise ValueError(f"{what} must be a string or finite number; got {type(value).__name__}")


def validate_probe_payload(obj, name: str = "probe") -> dict:
    """Validate and normalize one versioned `--probe` JSON envelope.

    Raises `ValueError` with an actionable message on any schema violation.
    """
    if not isinstance(obj, dict):
        raise ValueError(f"probe {name!r} must be a JSON object")

    sv = obj.get("schema_version")
    if isinstance(sv, bool) or sv != SCHEMA_VERSION:
        raise ValueError(f"probe {name!r} schema_version must be {SCHEMA_VERSION}; got {sv!r}")

    probe_id = _clean_str(obj.get("probe_id"), f"probe {name!r} probe_id", required=True)

    scope = obj.get("scope")
    if not isinstance(scope, str) or scope not in PROBE_SCOPES:
        raise ValueError(
            f"probe {name!r} scope must be one of {', '.join(PROBE_SCOPES)}; got {scope!r}"
        )

    stage = _clean_str(obj.get("stage"), f"probe {name!r} stage", required=False)
    intervention = _clean_str(obj.get("intervention"), f"probe {name!r} intervention", required=False, max_len=400)
    control = _clean_str(obj.get("control"), f"probe {name!r} control", required=False, max_len=400)
    fixture_digest = _clean_str(
        obj.get("fixture_digest"), f"probe {name!r} fixture_digest", required=False, max_len=200
    )
    unit = _clean_str(obj.get("unit"), f"probe {name!r} unit", required=False, max_len=80)
    notes = _clean_str(obj.get("notes"), f"probe {name!r} notes", required=False, max_len=1000)

    raw_held = obj.get("held_fixed")
    held_fixed: list[str] = []
    if raw_held is not None:
        if not isinstance(raw_held, list):
            raise ValueError(f"probe {name!r} held_fixed must be a list of strings")
        for i, item in enumerate(raw_held):
            held_fixed.append(_clean_str(item, f"probe {name!r} held_fixed[{i}]", required=True))

    raw_pred = obj.get("prediction")
    prediction: dict | None = None
    if raw_pred is not None:
        if not isinstance(raw_pred, dict):
            raise ValueError(f"probe {name!r} prediction must be an object with 'rule'")
        rule = _clean_str(raw_pred.get("rule"), f"probe {name!r} prediction.rule", required=True, max_len=200)
        prec = raw_pred.get("preceded_outcome")
        if prec is not None and not isinstance(prec, bool):
            raise ValueError(f"probe {name!r} prediction.preceded_outcome must be a boolean")
        pnote = _clean_str(raw_pred.get("note"), f"probe {name!r} prediction.note", required=False, max_len=400)
        prediction = {"rule": rule, "preceded_outcome": prec}
        if pnote is not None:
            prediction["note"] = pnote

    raw_rows = obj.get("rows")
    if not isinstance(raw_rows, list):
        raise ValueError(f"probe {name!r} rows must be a list of row objects")

    rows: list[dict] = []
    for i, raw_row in enumerate(raw_rows):
        if not isinstance(raw_row, dict):
            raise ValueError(f"probe {name!r} rows[{i}] must be an object")
        case = _clean_str(raw_row.get("case"), f"probe {name!r} rows[{i}].case", required=True)
        cond_label, cond_num = _clean_condition(raw_row.get("condition"), f"probe {name!r} rows[{i}].condition")
        x_val = _clean_x(raw_row.get("x"), f"probe {name!r} rows[{i}].x")
        status_raw = raw_row.get("status", "ok")
        status = _clean_str(status_raw, f"probe {name!r} rows[{i}].status", required=True, max_len=80)
        val = raw_row.get("value")
        if val is not None:
            if not _is_finite_num(val):
                raise ValueError(
                    f"probe {name!r} rows[{i}].value must be a finite number or null; got {val!r}"
                )
            val = float(val)
        err_msg = _clean_str(raw_row.get("error"), f"probe {name!r} rows[{i}].error", required=False, max_len=400)
        row_out = {
            "case": case,
            "condition": cond_label,
            "condition_num": cond_num,
            "x": x_val,
            "value": val,
            "status": status,
        }
        if err_msg is not None:
            row_out["error"] = err_msg
        rows.append(row_out)

    return {
        "schema_version": SCHEMA_VERSION,
        "probe_id": probe_id,
        "scope": scope,
        "stage": stage,
        "intervention": intervention,
        "control": control,
        "held_fixed": held_fixed,
        "fixture_digest": fixture_digest,
        "prediction": prediction,
        "unit": unit,
        "notes": notes,
        "rows": rows,
    }


def parse_probe_bytes(name: str, data: bytes) -> dict:
    """Validate and parse `--probe` JSON bytes. Raises `ValueError`."""
    if not data:
        raise ValueError(f"probe {name!r} is empty")
    if len(data) > MAX_PROBE_BYTES:
        raise ValueError(
            f"probe {name!r} is {len(data)} bytes; the limit is {MAX_PROBE_BYTES} bytes "
            f"({MAX_PROBE_BYTES // (1024 * 1024)} MiB)"
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"probe {name!r} is not valid UTF-8: {exc}") from None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"probe {name!r} JSON is malformed: {exc}") from None
    return validate_probe_payload(obj, name=name)


# --- 2. Condition ordering, pairing & predicate evaluation (pure) -----------


def _resolve_conditions(probe: dict) -> tuple[list[str], dict[str, float | None], bool, str | None]:
    """Return `(ordered_conditions, num_map, is_numeric_sweep, control_condition)`."""
    seen: list[str] = []
    num_map: dict[str, float | None] = {}
    for row in probe.get("rows") or []:
        c = row["condition"]
        if c not in num_map:
            seen.append(c)
            num_map[c] = row.get("condition_num") if "condition_num" in row else _try_float(c)

    if not seen:
        return [], {}, False, None

    all_numeric = all(num_map[c] is not None for c in seen)
    declared_control = probe.get("control")

    control_cond: str | None = None
    if declared_control is not None:
        dc_low = declared_control.strip().lower()
        dc_num = _try_float(declared_control)
        for c in seen:
            if c == declared_control or c.lower() == dc_low:
                control_cond = c
                break
        if control_cond is None and all_numeric and dc_num is not None:
            for c in seen:
                if abs(num_map[c] - dc_num) <= _EPS:
                    control_cond = c
                    break
    if control_cond is None:
        for candidate in ("control", "baseline", "identity"):
            for c in seen:
                if c.lower() == candidate:
                    control_cond = c
                    break
            if control_cond is not None:
                break
    if control_cond is None:
        if all_numeric:
            control_cond = min(seen, key=lambda c: (num_map[c], seen.index(c)))
        else:
            control_cond = seen[0]

    if all_numeric:
        ordered = sorted(seen, key=lambda c: (num_map[c], seen.index(c)))
    else:
        ordered = [control_cond] + [c for c in seen if c != control_cond]

    return ordered, num_map, all_numeric, control_cond


def evaluate_predicate(
    prediction: dict | None,
    ordered_conditions: list[str],
    control_cond: str | None,
    primary_int: str | None,
    paired_rows: list[dict],
    n_failed: int,
    n_missing: int,
) -> dict:
    """Deterministically evaluate a probe's `prediction.rule` from stored rows.

    Never silently passes when failed or missing rows prevented a full check:
    - If an observed finite value violates the rule -> `"fail"`.
    - Else if no valid pairs exist or any row failed/missed -> `"incomplete"`.
    - Else -> `"pass"`.
    """
    if not prediction or not prediction.get("rule"):
        return {
            "rule": None,
            "preceded_outcome": None,
            "status": "none",
            "observed": None,
            "n_paired": sum(1 for r in paired_rows if r["delta"] is not None),
            "n_failed": n_failed,
            "n_missing": n_missing,
        }

    rule = prediction["rule"].strip()
    prec = prediction.get("preceded_outcome")
    intervention_conds = [c for c in ordered_conditions if c != control_cond]

    # 1. max_abs_diff <= tol  (or < tol)
    m = _MAX_ABS_DIFF_RE.match(rule)
    if m:
        op, raw_tol = m.group(1), m.group(2)
        tol = float(raw_tol)
        abs_diffs: list[float] = []
        for row in paired_rows:
            ctrl_cell = row["conditions"].get(control_cond) if control_cond is not None else None
            if not ctrl_cell or ctrl_cell["status"] != "ok" or ctrl_cell["value"] is None:
                continue
            c_val = ctrl_cell["value"]
            for ic in intervention_conds:
                ic_cell = row["conditions"].get(ic)
                if ic_cell and ic_cell["status"] == "ok" and ic_cell["value"] is not None:
                    abs_diffs.append(abs(ic_cell["value"] - c_val))
        n_paired = len(abs_diffs)
        max_d = max(abs_diffs) if abs_diffs else None
        if n_paired == 0:
            status = "incomplete"
        else:
            slack = abs(tol) * 1e-12
            ok = (max_d <= tol + slack) if op == "<=" else (max_d < tol)
            if not ok:
                status = "fail"
            elif n_failed > 0 or n_missing > 0:
                status = "incomplete"
            else:
                status = "pass"
        return {
            "rule": rule,
            "preceded_outcome": prec,
            "status": status,
            "observed": {"max_abs_diff": max_d, "op": op, "threshold": tol},
            "n_paired": n_paired,
            "n_failed": n_failed,
            "n_missing": n_missing,
        }

    # 2. delta (>|>=|<|<=) thresh  (or all_delta)
    m = _DELTA_RE.match(rule)
    if m:
        require_all = bool(m.group(1))
        op, raw_thresh = m.group(2), m.group(3)
        thresh = float(raw_thresh)
        deltas = [r["delta"] for r in paired_rows if r["delta"] is not None]
        n_paired = len(deltas)

        def _cmp(val: float) -> bool:
            if op == ">":
                return val > thresh
            if op == ">=":
                return val >= thresh - _EPS
            if op == "<":
                return val < thresh
            return val <= thresh + _EPS

        mean_d = (math.fsum(deltas) / n_paired) if n_paired else None
        min_d = min(deltas) if deltas else None
        max_d = max(deltas) if deltas else None
        all_match = all(_cmp(d) for d in deltas) if deltas else None
        if n_paired == 0:
            status = "incomplete"
        else:
            ok = all_match if require_all else _cmp(mean_d)
            if not ok:
                status = "fail"
            elif n_failed > 0 or n_missing > 0:
                status = "incomplete"
            else:
                status = "pass"
        return {
            "rule": rule,
            "preceded_outcome": prec,
            "status": status,
            "observed": {
                "mean_delta": mean_d,
                "min_delta": min_d,
                "max_delta": max_d,
                "all_match": all_match,
                "op": op,
                "threshold": thresh,
                "control": control_cond,
                "intervention": primary_int,
            },
            "n_paired": n_paired,
            "n_failed": n_failed,
            "n_missing": n_missing,
        }

    # 3. monotone / monotone_increasing / monotone_decreasing
    m = _MONOTONE_RE.match(rule)
    if m:
        want = (m.group(1) or "").lower()
        if want in ("increasing", "nondecreasing"):
            want_dir = "increasing"
        elif want in ("decreasing", "nonincreasing"):
            want_dir = "decreasing"
        else:
            want_dir = "either"

        trajectories: list[list[float]] = []
        for row in paired_rows:
            seq = []
            for cond in ordered_conditions:
                cell = row["conditions"].get(cond)
                if cell and cell["status"] == "ok" and cell["value"] is not None:
                    seq.append(cell["value"])
            if len(seq) >= 2:
                trajectories.append(seq)

        n_paired = len(trajectories)
        cond_means: list[float | None] = []
        for cond in ordered_conditions:
            vals = [
                row["conditions"][cond]["value"]
                for row in paired_rows
                if cond in row["conditions"]
                and row["conditions"][cond]["status"] == "ok"
                and row["conditions"][cond]["value"] is not None
            ]
            cond_means.append((math.fsum(vals) / len(vals)) if vals else None)

        if len(ordered_conditions) < 2 or n_paired == 0:
            return {
                "rule": rule,
                "preceded_outcome": prec,
                "status": "incomplete",
                "observed": {
                    "direction": None,
                    "condition_means": cond_means,
                    "n_trajectories": n_paired,
                    "n_violations": 0,
                },
                "n_paired": n_paired,
                "n_failed": n_failed,
                "n_missing": n_missing,
            }

        inc_violations = 0
        dec_violations = 0
        for seq in trajectories:
            for a_v, b_v in zip(seq, seq[1:]):
                if b_v < a_v - _EPS:
                    inc_violations += 1
                if b_v > a_v + _EPS:
                    dec_violations += 1

        if want_dir == "increasing":
            violations = inc_violations
            observed_dir = "increasing" if inc_violations == 0 else "non_monotone"
        elif want_dir == "decreasing":
            violations = dec_violations
            observed_dir = "decreasing" if dec_violations == 0 else "non_monotone"
        else:
            if inc_violations == 0 and dec_violations == 0:
                violations = 0
                observed_dir = "flat"
            elif inc_violations == 0:
                violations = 0
                observed_dir = "increasing"
            elif dec_violations == 0:
                violations = 0
                observed_dir = "decreasing"
            else:
                violations = min(inc_violations, dec_violations)
                observed_dir = "non_monotone"

        if violations > 0:
            status = "fail"
        elif n_failed > 0 or n_missing > 0:
            status = "incomplete"
        else:
            status = "pass"
        return {
            "rule": rule,
            "preceded_outcome": prec,
            "status": status,
            "observed": {
                "direction": observed_dir,
                "condition_means": cond_means,
                "n_trajectories": n_paired,
                "n_violations": violations,
            },
            "n_paired": n_paired,
            "n_failed": n_failed,
            "n_missing": n_missing,
        }

    # 4. Unsupported rule string
    return {
        "rule": rule,
        "preceded_outcome": prec,
        "status": "unsupported",
        "observed": None,
        "n_paired": sum(1 for r in paired_rows if r["delta"] is not None),
        "n_failed": n_failed,
        "n_missing": n_missing,
    }


def project_probe(probe: dict, descriptor: dict | None = None) -> dict:
    """Project one validated probe envelope into paired rows, discrete condition
    slices, shared scale domain, failed/missing visibility, and deterministic
    predicate evaluation. Pure function (never mutates `probe`)."""
    ordered_conds, num_map, is_numeric_sweep, control_cond = _resolve_conditions(probe)
    intervention_conds = [c for c in ordered_conds if c != control_cond]
    primary_int = (
        intervention_conds[-1]
        if (is_numeric_sweep and intervention_conds)
        else (intervention_conds[0] if intervention_conds else None)
    )

    rows = probe.get("rows") or []
    case_x_keys: list[tuple[str, str]] = []
    seen_kx: set[tuple[str, str]] = set()
    grouped: dict[tuple[str, str, str], list[dict]] = {}
    for row in rows:
        kx = (row["case"], row.get("x", ""))
        if kx not in seen_kx:
            seen_kx.add(kx)
            case_x_keys.append(kx)
        grouped.setdefault((kx[0], kx[1], row["condition"]), []).append(row)

    paired_rows: list[dict] = []
    failed_rows: list[dict] = []
    missing_pairs: list[dict] = []
    all_finite_vals: list[float] = []

    for case, x_val in case_x_keys:
        cond_cells: dict[str, dict] = {}
        row_has_failed = False
        row_has_missing = False
        for cond in ordered_conds:
            bucket = grouped.get((case, x_val, cond))
            if not bucket:
                cond_cells[cond] = {"status": "missing", "value": None, "error": None}
                missing_pairs.append({
                    "case": case,
                    "x": x_val,
                    "condition": cond,
                    "reason": "missing_condition",
                })
                row_has_missing = True
                continue

            bad = [r for r in bucket if r.get("status", "ok") != "ok"]
            if bad:
                first_bad = bad[0]
                cond_cells[cond] = {
                    "status": first_bad["status"],
                    "value": first_bad.get("value"),
                    "error": first_bad.get("error"),
                }
                for r in bad:
                    failed_rows.append({
                        "case": case,
                        "x": x_val,
                        "condition": cond,
                        "status": r["status"],
                        "value": r.get("value"),
                        "error": r.get("error"),
                    })
                row_has_failed = True
                continue

            vals = [r["value"] for r in bucket if _is_finite_num(r.get("value"))]
            if not vals or len(vals) < len(bucket):
                # At least one 'ok' row carried a null/missing value.
                cond_cells[cond] = {"status": "missing_value", "value": None, "error": None}
                missing_pairs.append({
                    "case": case,
                    "x": x_val,
                    "condition": cond,
                    "reason": "null_value",
                })
                row_has_missing = True
                continue

            val = math.fsum(vals) / len(vals)
            all_finite_vals.append(val)
            cond_cells[cond] = {"status": "ok", "value": val, "error": None}

        c_cell = cond_cells.get(control_cond) if control_cond is not None else None
        i_cell = cond_cells.get(primary_int) if primary_int is not None else None
        c_val = c_cell["value"] if (c_cell and c_cell["status"] == "ok") else None
        i_val = i_cell["value"] if (i_cell and i_cell["status"] == "ok") else None
        delta = (i_val - c_val) if (c_val is not None and i_val is not None) else None
        abs_diff = abs(delta) if delta is not None else None
        pair_status = "failed" if row_has_failed else ("missing" if row_has_missing else "ok")
        paired_rows.append({
            "case": case,
            "x": x_val,
            "conditions": cond_cells,
            "control_value": c_val,
            "intervention_value": i_val,
            "delta": delta,
            "abs_diff": abs_diff,
            "pair_status": pair_status,
        })

    # Per-condition slices for discrete scrubber & Small Multiples (strictly logged points).
    condition_views: list[dict] = []
    for idx, cond in enumerate(ordered_conds):
        c_rows = []
        ok_vals: list[float] = []
        c_failed = 0
        c_missing = 0
        for pr in paired_rows:
            cell = pr["conditions"][cond]
            c_rows.append({
                "case": pr["case"],
                "x": pr["x"],
                "value": cell["value"],
                "status": cell["status"],
                "error": cell["error"],
            })
            if cell["status"] == "ok" and cell["value"] is not None:
                ok_vals.append(cell["value"])
            elif cell["status"] in ("missing", "missing_value"):
                c_missing += 1
            else:
                c_failed += 1
        condition_views.append({
            "index": idx,
            "label": cond,
            "numeric": num_map.get(cond),
            "is_control": cond == control_cond,
            "n_ok": len(ok_vals),
            "n_failed": c_failed,
            "n_missing": c_missing,
            "mean_value": (math.fsum(ok_vals) / len(ok_vals)) if ok_vals else None,
            "min_value": min(ok_vals) if ok_vals else None,
            "max_value": max(ok_vals) if ok_vals else None,
            "rows": c_rows,
        })

    n_failed = len(failed_rows)
    n_missing = len(missing_pairs)
    pred_result = evaluate_predicate(
        probe.get("prediction"),
        ordered_conds,
        control_cond,
        primary_int,
        paired_rows,
        n_failed,
        n_missing,
    )

    deltas = [r["delta"] for r in paired_rows if r["delta"] is not None]
    abs_diffs = [r["abs_diff"] for r in paired_rows if r["abs_diff"] is not None]
    y_domain = {"min": min(all_finite_vals), "max": max(all_finite_vals)} if all_finite_vals else None

    out = {
        "schema_version": probe.get("schema_version", SCHEMA_VERSION),
        "probe_id": probe["probe_id"],
        "scope": probe["scope"],
        "stage": probe.get("stage"),
        "intervention": probe.get("intervention"),
        "control": probe.get("control"),
        "control_condition": control_cond,
        "primary_intervention": primary_int,
        "held_fixed": list(probe.get("held_fixed") or []),
        "fixture_digest": probe.get("fixture_digest"),
        "unit": probe.get("unit"),
        "notes": probe.get("notes"),
        "prediction": probe.get("prediction"),
        "predicate_result": pred_result,
        "conditions": condition_views,
        "condition_labels": ordered_conds,
        "is_numeric_sweep": is_numeric_sweep,
        "has_scrubber": len(condition_views) >= 2,
        "scrubber_kind": "numeric_sweep" if is_numeric_sweep else "discrete_conditions",
        "paired_rows": paired_rows,
        "failed_rows": failed_rows,
        "missing_pairs": missing_pairs,
        "n_rows": len(rows),
        "n_cases": len(paired_rows),
        "n_failed": n_failed,
        "n_missing": n_missing,
        "mean_delta": (math.fsum(deltas) / len(deltas)) if deltas else None,
        "max_abs_diff": max(abs_diffs) if abs_diffs else None,
        "y_domain": y_domain,
    }
    if descriptor:
        out["artifact"] = {
            "name": descriptor.get("name"),
            "sha256": descriptor.get("sha256"),
            "size": descriptor.get("size"),
        }
    return out


# --- 3. Cross-lane pairing (`pair_probes`, pure) ----------------------------


def _probe_key_index(projected_list: list[dict]) -> dict[str, dict]:
    """Index projected probes on one lane by `probe_id` (first seen wins if duplicated)."""
    out: dict[str, dict] = {}
    for p in projected_list:
        out.setdefault(p["probe_id"], p)
    return out


def _predicate_transition(status_a: str | None, status_b: str | None) -> str | None:
    if not status_a or not status_b or status_a == "none" or status_b == "none":
        return None
    if status_a == status_b:
        return "same"
    if status_a == "fail" and status_b == "pass":
        return "fixed"
    if status_a == "pass" and status_b == "fail":
        return "broke"
    return "changed"


def pair_probes(
    a: dict | None,
    b: dict,
    probes_a: list[dict] | None,
    probes_b: list[dict] | None,
    comparable: bool = True,
) -> dict:
    """Pair interventional probes across lanes `a` and `b` for `/diff`.

    Rules:
    - Never compares across a Seal Seam (`comparable=False` -> `cross_seal`).
    - Pairs across `a` and `b` ONLY when `probe_id` AND non-empty `fixture_digest`
      match exactly. A matching `probe_id` with a different (or missing)
      `fixture_digest` explicitly reports `status: "incompatible_fixture"`.
    - Preserves all failed/missing condition rows on both sides visibly.
    """
    proj_a = [project_probe(p) if "paired_rows" not in p else p for p in (probes_a or [])]
    proj_b = [project_probe(p) if "paired_rows" not in p else p for p in (probes_b or [])]

    if not proj_a and not proj_b:
        return {
            "status": "no_probes",
            "comparable": comparable,
            "n_a": 0,
            "n_b": 0,
            "items": [],
        }

    if a is None:
        return {
            "status": "no_parent",
            "comparable": False,
            "n_a": 0,
            "n_b": len(proj_b),
            "items": [
                {
                    "probe_id": pb["probe_id"],
                    "status": "b_only",
                    "compatible": False,
                    "message": None,
                    "scope": pb["scope"],
                    "stage": pb.get("stage"),
                    "fixture_digest": pb.get("fixture_digest"),
                    "a": None,
                    "b": pb,
                    "paired_rows": [],
                    "y_domain": pb.get("y_domain"),
                    "predicate_transition": None,
                }
                for pb in proj_b
            ],
        }

    same_lane = a["id"] == b["id"]
    if same_lane:
        return {
            "status": "same_lane",
            "comparable": False,
            "n_a": len(proj_a),
            "n_b": len(proj_b),
            "items": [],
        }

    idx_a = _probe_key_index(proj_a)
    idx_b = _probe_key_index(proj_b)
    all_ids = sorted(set(idx_a) | set(idx_b))
    items: list[dict] = []

    for pid in all_ids:
        pa = idx_a.get(pid)
        pb = idx_b.get(pid)
        if not comparable:
            items.append({
                "probe_id": pid,
                "status": "cross_seal",
                "compatible": False,
                "message": "cross-seal probes are not compared",
                "scope": (pb or pa)["scope"],
                "stage": (pb or pa).get("stage"),
                "fixture_digest": (pb or pa).get("fixture_digest"),
                "a": pa,
                "b": pb,
                "paired_rows": [],
                "y_domain": None,
                "predicate_transition": None,
            })
            continue

        if pa is None:
            items.append({
                "probe_id": pid,
                "status": "b_only",
                "compatible": False,
                "message": f"{a['id']} did not log probe {pid}",
                "scope": pb["scope"],
                "stage": pb.get("stage"),
                "fixture_digest": pb.get("fixture_digest"),
                "a": None,
                "b": pb,
                "paired_rows": [],
                "y_domain": pb.get("y_domain"),
                "predicate_transition": None,
            })
            continue

        if pb is None:
            items.append({
                "probe_id": pid,
                "status": "a_only",
                "compatible": False,
                "message": f"{b['id']} did not log probe {pid}",
                "scope": pa["scope"],
                "stage": pa.get("stage"),
                "fixture_digest": pa.get("fixture_digest"),
                "a": pa,
                "b": None,
                "paired_rows": [],
                "y_domain": pa.get("y_domain"),
                "predicate_transition": None,
            })
            continue

        # Both lanes logged this probe_id: validate fixture_digest match strictly.
        da = pa.get("fixture_digest")
        db = pb.get("fixture_digest")
        if not da or not db or da != db:
            reason = (
                "fixture_digest missing"
                if (not da or not db)
                else f"fixture_digest mismatch ({da} vs {db})"
            )
            items.append({
                "probe_id": pid,
                "status": "incompatible_fixture",
                "compatible": False,
                "message": f"incompatible fixture: {reason}",
                "scope": pb["scope"],
                "stage": pb.get("stage") or pa.get("stage"),
                "fixture_digest_a": da,
                "fixture_digest_b": db,
                "fixture_digest": None,
                "a": pa,
                "b": pb,
                "paired_rows": [],
                "y_domain": None,
                "predicate_transition": None,
            })
            continue

        conds_a = pa.get("condition_labels") or []
        conds_b = pb.get("condition_labels") or []
        set_a, set_b = set(conds_a), set(conds_b)
        shared_conds = [c for c in conds_b if c in set_a]
        only_a_conds = [c for c in conds_a if c not in set_b]
        only_b_conds = [c for c in conds_b if c not in set_a]
        union_conds = list(dict.fromkeys(conds_b + conds_a))

        if not shared_conds:
            items.append({
                "probe_id": pid,
                "status": "incompatible_conditions",
                "compatible": False,
                "message": "no shared condition keys between lanes",
                "scope": pb["scope"],
                "stage": pb.get("stage") or pa.get("stage"),
                "fixture_digest": db,
                "shared_conditions": [],
                "only_a_conditions": only_a_conds,
                "only_b_conditions": only_b_conds,
                "a": pa,
                "b": pb,
                "paired_rows": [],
                "y_domain": None,
                "predicate_transition": None,
            })
            continue

        # Pair all (case, x) from union of A and B without dropping failed/missing rows.
        map_a = {(r["case"], r["x"]): r for r in pa.get("paired_rows") or []}
        map_b = {(r["case"], r["x"]): r for r in pb.get("paired_rows") or []}
        keys = list(dict.fromkeys(list(map_b.keys()) + list(map_a.keys())))
        comp_rows: list[dict] = []
        vals: list[float] = []

        for case, x_val in keys:
            ra = map_a.get((case, x_val))
            rb = map_b.get((case, x_val))
            per_cond: dict[str, dict] = {}
            for cond in union_conds:
                ca = (ra["conditions"].get(cond) if ra else None) or {"status": "missing", "value": None, "error": None}
                cb = (rb["conditions"].get(cond) if rb else None) or {"status": "missing", "value": None, "error": None}
                va = ca["value"] if ca["status"] == "ok" else None
                vb = cb["value"] if cb["status"] == "ok" else None
                if va is not None:
                    vals.append(va)
                if vb is not None:
                    vals.append(vb)
                per_cond[cond] = {
                    "a": ca,
                    "b": cb,
                    "diff": (vb - va) if (va is not None and vb is not None) else None,
                }
            a_delta = ra["delta"] if ra else None
            b_delta = rb["delta"] if rb else None
            comp_rows.append({
                "case": case,
                "x": x_val,
                "a_control": ra["control_value"] if ra else None,
                "a_intervention": ra["intervention_value"] if ra else None,
                "a_delta": a_delta,
                "a_status": ra["pair_status"] if ra else "missing",
                "b_control": rb["control_value"] if rb else None,
                "b_intervention": rb["intervention_value"] if rb else None,
                "b_delta": b_delta,
                "b_status": rb["pair_status"] if rb else "missing",
                "delta_diff": (b_delta - a_delta) if (a_delta is not None and b_delta is not None) else None,
                "by_condition": per_cond,
            })

        y_domain = {"min": min(vals), "max": max(vals)} if vals else None
        trans = _predicate_transition(
            (pa.get("predicate_result") or {}).get("status"),
            (pb.get("predicate_result") or {}).get("status"),
        )
        items.append({
            "probe_id": pid,
            "status": "ok",
            "compatible": True,
            "message": None,
            "scope": pb["scope"],
            "stage": pb.get("stage") or pa.get("stage"),
            "fixture_digest": db,
            "shared_conditions": shared_conds,
            "only_a_conditions": only_a_conds,
            "only_b_conditions": only_b_conds,
            "a": pa,
            "b": pb,
            "paired_rows": comp_rows,
            "y_domain": y_domain,
            "predicate_transition": trans,
        })

    return {
        "status": "ok" if comparable else "cross_seal",
        "comparable": comparable,
        "n_a": len(proj_a),
        "n_b": len(proj_b),
        "items": items,
    }


# --- 4. Single-axis family discrete probe sweeps (pure) ---------------------


def build_family_sweeps(lanes: list[dict], projected_by_lane: dict[str, list[dict]]) -> list[dict]:
    """Discover single-axis family brackets that span >= 2 discrete logged
    axis values and carry compatible probes (matching `probe_id` + `fixture_digest`)
    within the same Seal.

    Points are strictly the logged lane values, ordered monotonically when
    numeric — NEVER interpolated.
    """
    by_group: dict[tuple, list[dict]] = {}
    for lane in lanes:
        fam = lane.get("family")
        axes_map = lane.get("axes") or {}
        if not fam or not axes_map:
            continue
        if not projected_by_lane.get(lane["id"]):
            continue
        scope = lane["seal_scope"] if "seal_scope" in lane else lane.get("seal")
        by_group.setdefault((scope, fam), []).append(lane)

    sweeps: list[dict] = []
    seen_keys: set[tuple] = set()

    for (seal_scope, family), group in sorted(by_group.items(), key=lambda item: (str(item[0][0]), item[0][1])):
        all_dims = sorted({dim for lane in group for dim in (lane.get("axes") or {})})
        for vary_dim in all_dims:
            brackets: dict[tuple, list[tuple[str, dict]]] = {}
            for lane in group:
                ax = lane.get("axes") or {}
                cell = ax.get(vary_dim)
                if not cell or cell.get("value") is None:
                    continue
                fixed_sig = tuple(
                    (d, (ax[d]["value"] if d in ax else None))
                    for d in all_dims
                    if d != vary_dim
                )
                brackets.setdefault(fixed_sig, []).append((cell["value"], lane))

            for fixed_sig, members in brackets.items():
                distinct_vals = {v for v, _ in members}
                if len(distinct_vals) < 2:
                    continue
                # Group members by compatible (probe_id, fixture_digest).
                by_probe: dict[tuple[str, str], list[tuple[str, dict, dict]]] = {}
                for axis_val, lane in members:
                    for proj in projected_by_lane.get(lane["id"]) or []:
                        fd = proj.get("fixture_digest")
                        if not fd:
                            continue
                        by_probe.setdefault((proj["probe_id"], fd), []).append((axis_val, lane, proj))

                for (probe_id, fd), triples in sorted(by_probe.items()):
                    if len({v for v, _, _ in triples}) < 2:
                        continue
                    dedup_key = (seal_scope, family, vary_dim, fixed_sig, probe_id, fd)
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)

                    all_num = all(_try_float(v) is not None for v, _, _ in triples)
                    if all_num:
                        triples.sort(key=lambda t: (_try_float(t[0]), t[1].get("entry_index") or 0, t[1]["id"]))
                    else:
                        triples.sort(key=lambda t: (t[0], t[1].get("entry_index") or 0, t[1]["id"]))

                    all_vals: list[float] = []
                    points: list[dict] = []
                    for idx, (axis_val, lane, proj) in enumerate(triples):
                        yd = proj.get("y_domain")
                        if yd:
                            all_vals.extend([yd["min"], yd["max"]])
                        points.append({
                            "index": idx,
                            "axis_value": axis_val,
                            "axis_numeric": _try_float(axis_val),
                            "lane_id": lane["id"],
                            "entry_index": lane.get("entry_index"),
                            "score": lane.get("score"),
                            "predicate_result": proj.get("predicate_result"),
                            "mean_delta": proj.get("mean_delta"),
                            "max_abs_diff": proj.get("max_abs_diff"),
                            "conditions": proj.get("conditions") or [],
                        })

                    held_fixed = {d: v for d, v in fixed_sig if v is not None}
                    sweeps.append({
                        "axis": vary_dim,
                        "family": family,
                        "seal": seal_scope,
                        "held_fixed": held_fixed,
                        "probe_id": probe_id,
                        "fixture_digest": fd,
                        "scope": triples[0][2]["scope"],
                        "is_numeric_sweep": all_num,
                        "y_domain": {"min": min(all_vals), "max": max(all_vals)} if all_vals else None,
                        "lane_ids": [pt["lane_id"] for pt in points],
                        "points": points,
                    })

    return sweeps


# --- 5. Honest `probe-looks` multiplicity accounting (pure) -----------------


def _lane_probe_entries(lane: dict, slab_probes: dict[str, list[dict]] | None = None) -> list[tuple[str, str]]:
    """Return `[(unique_key, scope), ...]` for every probe artifact on `lane`.

    Works both from `lane["artifacts"]` descriptors (live store & `slab_summary`,
    zero extra disk I/O) and from `slab_probes[lane_id]` (pure projection seam).
    """
    lane_id = lane["id"]
    entries: list[tuple[str, str]] = []
    seen_keys: set[str] = set()

    for desc in lane.get("artifacts") or []:
        if desc.get("role") != "probe":
            continue
        scope = desc.get("scope")
        key = desc.get("sha256") or desc.get("name") or f"desc:{len(entries)}"
        if scope in PROBE_SCOPES:
            if key not in seen_keys:
                seen_keys.add(key)
                entries.append((f"{lane_id}:{key}", scope))

    if slab_probes and lane_id in slab_probes:
        for idx, probe in enumerate(slab_probes.get(lane_id) or []):
            scope = probe.get("scope")
            if scope not in PROBE_SCOPES:
                continue
            art = probe.get("artifact") or {}
            key = probe.get("sha256") or art.get("sha256") or art.get("name") or probe.get("name") or f"idx:{idx}"
            if key in seen_keys:
                continue
            # Also avoid double-counting if descriptor already recorded the same probe_id + scope without sha on pure input.
            if any(
                d.get("role") == "probe" and d.get("probe_id") == probe.get("probe_id") and d.get("scope") == scope
                for d in (lane.get("artifacts") or [])
            ) and not (probe.get("sha256") or art.get("sha256")):
                continue
            seen_keys.add(key)
            entries.append((f"{lane_id}:{key}", scope))

    return entries


def probe_counts(lanes: list[dict], slab_probes: dict[str, list[dict]] | None = None) -> dict:
    """Count unique probe artifacts across `lanes`, broken down by scope.

    Only `scope == "test"` contributes to `probe_looks`. `synthetic` and `train`
    probes incur zero look cost. No probe ever alters `eval_count` or Budget.
    """
    by_scope = {"synthetic": 0, "train": 0, "test": 0}
    seen: set[str] = set()
    lanes_with_probes = 0
    for lane in lanes:
        entries = _lane_probe_entries(lane, slab_probes)
        if entries:
            lanes_with_probes += 1
        for uniq, scope in entries:
            if uniq in seen:
                continue
            seen.add(uniq)
            if scope in by_scope:
                by_scope[scope] += 1
    return {
        "probe_looks": by_scope["test"],
        "by_scope": by_scope,
        "total_probes": sum(by_scope.values()),
        "lanes_with_probes": lanes_with_probes,
    }


def count_probe_looks(lanes: list[dict], slab_probes: dict[str, list[dict]] | None = None) -> int:
    """Number of unique `test`-scope probe artifacts logged on `lanes`."""
    return probe_counts(lanes, slab_probes)["probe_looks"]


# --- 6. Store cache, CLI helper & HTTP UI enrichment ------------------------

_probe_cache: dict = {}
_probe_cache_lock = threading.Lock()


def load_lane_probes(store, slug: str, record: dict | None) -> list[dict]:
    """Read and cache all immutable `--probe` JSON snapshots for one lane."""
    if not record:
        return []
    descs = [a for a in (record.get("artifacts") or []) if a.get("role") == "probe"]
    if not descs:
        return []
    lane_id = record["id"]
    out: list[dict] = []
    for desc in descs:
        key = (str(store.home), slug, lane_id, desc["sha256"], desc["name"])
        with _probe_cache_lock:
            cached = _probe_cache.get(key)
        if cached is None:
            found = store.artifact(slug, lane_id, f"probe/{desc['name']}")
            if found is None:
                continue
            _, data = found
            try:
                parsed = parse_probe_bytes(desc["name"], data)
            except ValueError:
                continue
            cached = project_probe(parsed, descriptor=desc)
            with _probe_cache_lock:
                _probe_cache[key] = cached
        out.append(cached)
    return out


def load_slab_probes(store, slug: str, lane_records: list[dict]) -> dict[str, list[dict]]:
    """Load `{lane_id: [projected_probe, ...]}` for every lane on `slug` with probes."""
    out: dict[str, list[dict]] = {}
    for rec in lane_records:
        if rec.get("type") != "lane":
            continue
        loaded = load_lane_probes(store, slug, rec)
        if loaded:
            out[rec["id"]] = loaded
    return out


def read_probes_cli(probe_files: list[str] | None, cwd: Path) -> dict:
    """CLI helper: read one or more `--probe FILE` JSON files locally, validate
    size & versioned schema, and return `{"probe": [{"name", "data"}, ...]}`.

    Bench's CLI carries bytes; the daemon never opens project files directly.
    Raises `ValueError` on unreadable, oversized, duplicate-named, or invalid files.
    """
    if not probe_files:
        return {}
    if len(probe_files) > MAX_PROBE_FILES:
        raise ValueError(f"at most {MAX_PROBE_FILES} --probe files per log; got {len(probe_files)}")

    items: list[dict] = []
    seen_names: dict[str, bytes] = {}
    for given in probe_files:
        path = (cwd / given).expanduser().resolve()
        try:
            size = path.stat().st_size
            if not path.is_file():
                raise ValueError(f"--probe {given} is not a file")
            if size > MAX_PROBE_BYTES:
                raise ValueError(
                    f"--probe {given} is {size} bytes; Bench snapshots probe files up to "
                    f"{MAX_PROBE_BYTES} bytes ({MAX_PROBE_BYTES // (1024 * 1024)} MiB)"
                )
            data = path.read_bytes()
        except OSError as exc:
            raise ValueError(f"cannot read --probe {given}: {exc.strerror or exc}") from None
        try:
            parse_probe_bytes(path.name, data)
        except ValueError as exc:
            raise ValueError(f"--probe {given}: {exc}") from None
        name = path.name
        if name in seen_names:
            if seen_names[name] == data:
                continue  # exact duplicate file listed twice
            raise ValueError(f"--probe {given} and another --probe would both be stored as {name!r}")
        seen_names[name] = data
        items.append({"name": name, "data": base64.b64encode(data).decode("ascii")})
    return {"probe": items}


def enrich_pair_diff(app, slug: str, a_id: str | None, b_id: str, slab: dict, assessed: dict, pair: dict) -> dict:
    """Attach Rung 3 cross-lane probe pairing (`probes`) to `GET /api/ui/slabs/{slug}/diff`."""
    slab_probes = load_slab_probes(app.store, slug, slab["lane_records"])
    a_lane = assessed.get(a_id) if a_id is not None else None
    b_lane = assessed[b_id]
    pair["probes"] = pair_probes(
        a_lane,
        b_lane,
        slab_probes.get(a_id) if a_id is not None else [],
        slab_probes.get(b_id) or [],
        comparable=bool(pair.get("comparable")),
    )
    return pair
