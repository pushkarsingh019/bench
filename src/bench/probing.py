"""Ticket 16: Passive behavioral probing — prediction snapshots (`--pred`),
deterministic Behavioral Twins, concrete Trace Rung (Rung 2), dot-namespaced
sub-slice diagnostics (`--slice <slice>.<probe>=<val>`), and honest probe
coverage.

Pure functions first (no I/O, no clocks, no globals), followed by thin
store/CLI/HTTP helpers that keep the daemon's byte-carrying invariant intact.
Zero third-party dependencies: `.npz`/`.npy` files are read with the Python
standard library (`zipfile` + `struct` + `ast.literal_eval`).
"""

from __future__ import annotations

import ast
import base64
import io
import json
import math
import struct
import threading
import zipfile
from pathlib import Path

#: Size limit for one `--pred` artifact (8 MiB, checked by CLI and daemon).
MAX_PRED_BYTES = 8 * 1024 * 1024

#: Uncompressed size guard for `.npz` ZIP archives (protects against zip bombs).
MAX_PRED_UNCOMPRESSED_BYTES = 32 * 1024 * 1024

#: Maximum number of plotted points returned by `/trace` (downsampled cleanly
#: while preserving extrema and divergence peaks).
MAX_TRACE_POINTS = 400

#: Default Pearson correlation threshold for Behavioral Twins within a Seal.
DEFAULT_TWIN_THRESHOLD = 0.998

#: Number of top divergence peaks highlighted on a Trace Rung comparison.
MAX_DIVERGENCE_PEAKS = 3

_NPY_MAGIC = b"\x93NUMPY"
_NPY_TYPES = {
    ("f", 2): "e",
    ("f", 4): "f",
    ("f", 8): "d",
    ("i", 1): "b",
    ("i", 2): "h",
    ("i", 4): "i",
    ("i", 8): "q",
    ("u", 1): "B",
    ("u", 2): "H",
    ("u", 4): "I",
    ("u", 8): "Q",
}
_ENDIAN = {"<": "<", ">": ">", "=": "=", "|": "="}


# --- 1. Prediction snapshot parsing (pure, zero third-party deps) -----------


def _clean_series(values, label: str) -> list[float]:
    """Validate and normalize one 1D numeric series (`None`/NaN -> `float('nan')`)."""
    if not isinstance(values, (list, tuple)) or not values:
        raise ValueError(f"pred {label} must be a non-empty 1D numeric array")
    out: list[float] = []
    for i, item in enumerate(values):
        if item is None:
            out.append(float("nan"))
            continue
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(f"pred {label}[{i}] must be a number or null; got {type(item).__name__}")
        val = float(item)
        if math.isinf(val):
            raise ValueError(f"pred {label}[{i}] must not be infinite")
        out.append(val)
    return out


def parse_npy(data: bytes, label: str = "array") -> list[float]:
    """Parse a 1D numeric NumPy `.npy` (v1.0/v2.0/v3.0) buffer using stdlib only."""
    if len(data) < 10 or data[:6] != _NPY_MAGIC:
        raise ValueError(f"pred {label} is not a valid .npy array")
    major, minor = data[6], data[7]
    if major == 1:
        header_len = struct.unpack("<H", data[8:10])[0]
        offset = 10
    elif major in (2, 3):
        if len(data) < 12:
            raise ValueError(f"pred {label} has a truncated .npy header")
        header_len = struct.unpack("<I", data[8:12])[0]
        offset = 12
    else:
        raise ValueError(f"pred {label} uses unsupported .npy version {major}.{minor}")
    end_header = offset + header_len
    if end_header > len(data):
        raise ValueError(f"pred {label} has a truncated .npy header")
    encoding = "utf-8" if major >= 3 else "latin1"
    try:
        header = ast.literal_eval(data[offset:end_header].decode(encoding).strip())
    except Exception as exc:
        raise ValueError(f"pred {label} has a malformed .npy header: {exc}") from None
    if not isinstance(header, dict) or "descr" not in header or "shape" not in header:
        raise ValueError(f"pred {label} .npy header missing descr or shape")
    shape = header["shape"]
    if not isinstance(shape, tuple) or len(shape) != 1 or not isinstance(shape[0], int) or shape[0] <= 0:
        raise ValueError(f"pred {label} must be a non-empty 1D array; got shape {shape!r}")
    descr = header["descr"]
    if not isinstance(descr, str) or len(descr) < 2:
        raise ValueError(f"pred {label} has unsupported dtype {descr!r}")
    if descr[0] in _ENDIAN:
        endian_char, type_spec = _ENDIAN[descr[0]], descr[1:]
    else:
        endian_char, type_spec = "=", descr
    kind = type_spec[0]
    try:
        itemsize = int(type_spec[1:])
    except ValueError:
        raise ValueError(f"pred {label} has unsupported dtype {descr!r}") from None
    fmt_char = _NPY_TYPES.get((kind, itemsize))
    if fmt_char is None:
        raise ValueError(f"pred {label} has unsupported numeric dtype {descr!r}")
    count = shape[0]
    payload = data[end_header:]
    expected_bytes = count * itemsize
    if len(payload) < expected_bytes:
        raise ValueError(f"pred {label} is truncated ({len(payload)} bytes, expected {expected_bytes})")
    raw = struct.unpack_from(f"{endian_char}{count}{fmt_char}", payload, 0)
    out: list[float] = []
    for i, item in enumerate(raw):
        val = float(item)
        if math.isinf(val):
            raise ValueError(f"pred {label}[{i}] must not be infinite")
        out.append(val)
    return out


def _classify_npz_entry(entry_name: str) -> tuple[str, str]:
    """Map an `.npz` member name to `('slice' | 'target', slice_name)`."""
    clean = entry_name.lstrip("./")
    if not clean.endswith(".npy"):
        raise ValueError(f"pred .npz contains non-.npy member {entry_name!r}")
    stem = clean[:-4]
    if "/" in stem:
        folder, _, rest = stem.partition("/")
        if "/" in rest or not rest:
            raise ValueError(f"pred .npz member {entry_name!r} has an unsupported nested path")
        if folder in ("target", "targets", "reference"):
            return "target", rest
        if folder == "slices":
            return "slice", rest
        raise ValueError(f"pred .npz member {entry_name!r} uses unknown folder {folder!r}")
    for prefix in ("targets__", "target__"):
        if stem.startswith(prefix) and len(stem) > len(prefix):
            return "target", stem[len(prefix):]
    if not stem:
        raise ValueError(f"pred .npz member {entry_name!r} has an empty slice name")
    return "slice", stem


def parse_npz(data: bytes) -> dict:
    """Parse an `.npz` prediction archive into `{"slices": {...}, "targets": {...}}`."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("pred file is not a valid .npz archive") from None
    with zf:
        total_uncompressed = 0
        slices: dict[str, list[float]] = {}
        targets: dict[str, list[float]] = {}
        for info in zf.infolist():
            if info.is_dir() or info.filename.startswith("__MACOSX/"):
                continue
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_PRED_UNCOMPRESSED_BYTES:
                raise ValueError(
                    f"pred .npz uncompressed size exceeds {MAX_PRED_UNCOMPRESSED_BYTES // (1024 * 1024)} MiB limit"
                )
            role, slice_name = _classify_npz_entry(info.filename)
            series = parse_npy(zf.read(info), label=f"{role} {slice_name!r}")
            bucket = targets if role == "target" else slices
            if slice_name in bucket:
                raise ValueError(f"pred .npz defines duplicate {role} {slice_name!r}")
            bucket[slice_name] = series
    if not slices:
        raise ValueError("pred .npz must contain at least one slice prediction array")
    for sname, tvec in targets.items():
        if sname in slices and len(tvec) != len(slices[sname]):
            raise ValueError(
                f"pred target for slice {sname!r} has length {len(tvec)}, expected {len(slices[sname])}"
            )
    return {"slices": dict(sorted(slices.items())), "targets": dict(sorted(targets.items()))}


def parse_pred_json(data: bytes) -> dict:
    """Parse a `.json` prediction snapshot into `{"slices": {...}, "targets": {...}}`.

    Accepts either:
    - Structured: `{"slices": {"m30": [...], ...}, "targets": {"m30": [...]}}`
      (`"reference"` is accepted as an alias for `"targets"`), OR
    - Flat: `{"m30": [...], "m37": [...]}` (with optional `"targets"` dict).
    """
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"pred JSON is malformed: {exc}") from None
    if not isinstance(obj, dict) or not obj:
        raise ValueError("pred JSON must be a non-empty JSON object")

    if "slices" in obj:
        unknown = set(obj) - {"slices", "targets", "reference"}
        if unknown:
            raise ValueError(f"pred JSON has unknown top-level field(s): {', '.join(sorted(unknown))}")
        raw_slices = obj["slices"]
        if not isinstance(raw_slices, dict) or not raw_slices:
            raise ValueError("pred JSON 'slices' must be a non-empty object mapping slice names to 1D arrays")
        raw_targets = obj.get("targets") if obj.get("targets") is not None else obj.get("reference")
    else:
        raw_targets = obj.get("targets") if isinstance(obj.get("targets"), dict) else (
            obj.get("reference") if isinstance(obj.get("reference"), dict) else None
        )
        raw_slices = {k: v for k, v in obj.items() if not (k in ("targets", "reference") and isinstance(v, dict))}
        if not raw_slices:
            raise ValueError("pred JSON must contain at least one slice prediction array")

    slices: dict[str, list[float]] = {}
    for key, val in raw_slices.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("pred slice names must be non-empty strings")
        slices[key] = _clean_series(val, f"slice {key!r}")

    targets: dict[str, list[float]] = {}
    if raw_targets is not None:
        if not isinstance(raw_targets, dict):
            raise ValueError("pred 'targets' must be an object mapping slice names to 1D arrays")
        for key, val in raw_targets.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("pred target slice names must be non-empty strings")
            tvec = _clean_series(val, f"target {key!r}")
            if key in slices and len(tvec) != len(slices[key]):
                raise ValueError(
                    f"pred target for slice {key!r} has length {len(tvec)}, expected {len(slices[key])}"
                )
            targets[key] = tvec

    return {"slices": dict(sorted(slices.items())), "targets": dict(sorted(targets.items()))}


def pred_media_type(name: str, data: bytes) -> str:
    """Detect whether a prediction artifact is `.npz` or `.json`."""
    lower = name.lower()
    if lower.endswith(".npz") or data.startswith(b"PK\x03\x04"):
        return "application/x-npz"
    return "application/json"


def parse_prediction_bytes(name: str, data: bytes) -> dict:
    """Validate and parse `--pred` bytes (`.json` or `.npz`). Raises `ValueError`."""
    if not data:
        raise ValueError(f"pred {name!r} is empty")
    if len(data) > MAX_PRED_BYTES:
        raise ValueError(
            f"pred {name!r} is {len(data)} bytes; the limit is {MAX_PRED_BYTES} bytes "
            f"({MAX_PRED_BYTES // (1024 * 1024)} MiB)"
        )
    lower = name.lower()
    is_zip = data.startswith(b"PK\x03\x04")
    if lower.endswith(".npz") or is_zip:
        return parse_npz(data)
    if lower.endswith(".json") or data.lstrip().startswith(b"{"):
        return parse_pred_json(data)
    raise ValueError(f"pred {name!r} must be a .json or .npz file")


# --- 2. Dot-namespaced sub-slice diagnostics (pure) -------------------------


def base_slice_names(items: list[dict]) -> set[str]:
    """Collect all top-level (non-dotted) slice names across lanes or observations."""
    names: set[str] = set()
    for item in items or []:
        for key in (item.get("slices") or {}):
            if "." not in key:
                names.add(key)
        for obs in item.get("observations") or []:
            for key in (obs.get("slices") or {}):
                if "." not in key:
                    names.add(key)
    return names


def split_slice_key(key: str, base_slices: set[str] | None = None) -> tuple[str, str] | None:
    """If `key` is a dot-namespaced sub-slice diagnostic (`<slice>.<probe>`),
    return `(slice, probe)`; otherwise return `None` (it stays a top-level slice).

    A key containing `.` splits ONLY when its prefix before the first `.`
    matches a known top-level slice (`base_slices`). That keeps JSONL-imported
    nested slice paths like `m.x` / `m.y` (where `m` is not a top-level slice)
    and numeric labels like `v1.0` 100% intact, while grouping `m37.mse_early`
    and `m37.peak_lag` cleanly underneath top-level Band `m37`.
    """
    parent, dot, probe = key.partition(".")
    if not dot or not parent or not probe:
        return None
    if base_slices and parent in base_slices:
        return parent, probe
    return None


def split_slice_map(raw: dict | None, base_slices: set[str] | None = None) -> tuple[dict, dict]:
    """Split a flat `{slice_key: value}` mapping into `(top_slices, sub_slices)`.

    `top_slices` holds only top-level slices (Bands on the Slab).
    `sub_slices` groups dot-namespaced probes under their parent slice:
        `{parent: {probe: value}}`
    """
    top: dict = {}
    sub: dict[str, dict] = {}
    for key, val in (raw or {}).items():
        if val is None:
            continue
        parsed = split_slice_key(key, base_slices)
        if parsed is None:
            top[key] = val
        else:
            parent, probe = parsed
            sub.setdefault(parent, {})[probe] = val
    sorted_sub = {parent: dict(sorted(probes.items())) for parent, probes in sorted(sub.items())}
    return top, sorted_sub


def compare_sub_slices(a_sub: dict | None, b_sub: dict | None, comparable: bool) -> dict:
    """Pairwise comparison of grouped dot-namespaced sub-slice diagnostics.

    Returns `{parent_slice: [{"probe", "key", "a", "b", "delta"}, ...]}`.
    `delta` is `b - a` when `comparable` is True and both values exist, else `None`.
    """
    a_sub = a_sub or {}
    b_sub = b_sub or {}
    parents = sorted(set(a_sub) | set(b_sub))
    out: dict[str, list[dict]] = {}
    for parent in parents:
        pa = a_sub.get(parent) or {}
        pb = b_sub.get(parent) or {}
        rows = []
        for probe in sorted(set(pa) | set(pb)):
            va = pa.get(probe)
            vb = pb.get(probe)
            delta = (vb - va) if (comparable and va is not None and vb is not None) else None
            rows.append({
                "probe": probe,
                "key": f"{parent}.{probe}",
                "a": va,
                "b": vb,
                "delta": delta,
            })
        if rows:
            out[parent] = rows
    return out


# --- 3. Deterministic Pearson correlation & Behavioral Twins (pure) ---------


def _is_valid_num(v) -> bool:
    return v is not None and not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def pearson_r(xs: list[float], ys: list[float]) -> tuple[float | None, int]:
    """Deterministic Pearson `r` over aligned numeric vectors, ignoring NaN/None pairs.

    Returns `(r, n_valid)`. Returns `(None, n_valid)` if fewer than 2 valid
    pairs exist or either side has zero variance.
    """
    if len(xs) != len(ys):
        return None, 0
    valid_x: list[float] = []
    valid_y: list[float] = []
    for x, y in zip(xs, ys):
        if _is_valid_num(x) and _is_valid_num(y):
            valid_x.append(float(x))
            valid_y.append(float(y))
    n = len(valid_x)
    if n < 2:
        return None, n
    mx = math.fsum(valid_x) / n
    my = math.fsum(valid_y) / n
    sxx = math.fsum((x - mx) ** 2 for x in valid_x)
    syy = math.fsum((y - my) ** 2 for y in valid_y)
    if sxx <= 0.0 or syy <= 0.0:
        return None, n
    sxy = math.fsum((x - mx) * (y - my) for x, y in zip(valid_x, valid_y))
    r = sxy / math.sqrt(sxx * syy)
    return max(-1.0, min(1.0, r)), n


def aligned_pred_correlation(pred_a: dict | None, pred_b: dict | None) -> dict:
    """Compute Pearson `r` across concatenated aligned vectors on all shared
    slices of matching length between `pred_a` and `pred_b`."""
    if not pred_a or not pred_b:
        return {"r": None, "shared_points": 0, "shared_slices": []}
    sa = pred_a.get("slices") or {}
    sb = pred_b.get("slices") or {}
    shared_slices: list[str] = []
    xs: list[float] = []
    ys: list[float] = []
    for name in sorted(set(sa) & set(sb)):
        va, vb = sa[name], sb[name]
        if len(va) == len(vb) and len(va) > 0:
            shared_slices.append(name)
            xs.extend(va)
            ys.extend(vb)
    if not shared_slices:
        return {"r": None, "shared_points": 0, "shared_slices": []}
    r, n_valid = pearson_r(xs, ys)
    return {"r": r, "shared_points": n_valid, "shared_slices": shared_slices}


def detect_behavioral_twins(
    lanes: list[dict],
    predictions: dict[str, dict] | None,
    threshold: float = DEFAULT_TWIN_THRESHOLD,
) -> dict:
    """Deterministically detect Behavioral Twins (`r >= threshold`) among lanes
    within the same Seal.

    Never compares across Seal Seams. Never modifies lane positions or order.
    Returns:
        {"by_lane": {lane_id: [{"twin_id", "r", "shared_points", "shared_slices", "same_family"}]},
         "twin_pairs": [{"a", "b", "seal", "r", "shared_points", "shared_slices", "same_family"}]}
    """
    predictions = predictions or {}
    by_lane: dict[str, list[dict]] = {lane["id"]: [] for lane in lanes}
    twin_pairs: list[dict] = []

    ordered = sorted(lanes, key=lambda lane: (lane.get("entry_index") or 0, lane["id"]))
    by_seal: dict = {}
    for lane in ordered:
        if lane["id"] not in predictions:
            continue
        scope = lane["seal_scope"] if "seal_scope" in lane else lane.get("seal")
        by_seal.setdefault(scope, []).append(lane)

    entry_of = {lane["id"]: lane.get("entry_index") or 0 for lane in ordered}
    for scope, group in by_seal.items():
        for i in range(len(group)):
            la = group[i]
            pa = predictions.get(la["id"])
            for j in range(i + 1, len(group)):
                lb = group[j]
                pb = predictions.get(lb["id"])
                corr = aligned_pred_correlation(pa, pb)
                r = corr["r"]
                if r is not None and r >= threshold:
                    same_fam = la.get("family") is not None and la.get("family") == lb.get("family")
                    twin_pairs.append({
                        "a": la["id"],
                        "b": lb["id"],
                        "seal": scope,
                        "r": r,
                        "shared_points": corr["shared_points"],
                        "shared_slices": corr["shared_slices"],
                        "same_family": same_fam,
                    })
                    by_lane[la["id"]].append({
                        "twin_id": lb["id"],
                        "r": r,
                        "shared_points": corr["shared_points"],
                        "shared_slices": corr["shared_slices"],
                        "same_family": same_fam,
                    })
                    by_lane[lb["id"]].append({
                        "twin_id": la["id"],
                        "r": r,
                        "shared_points": corr["shared_points"],
                        "shared_slices": corr["shared_slices"],
                        "same_family": same_fam,
                    })

    for lane_id, twins in by_lane.items():
        twins.sort(key=lambda t: (-t["r"], entry_of.get(t["twin_id"], 0), t["twin_id"]))
    twin_pairs.sort(key=lambda p: (-p["r"], entry_of.get(p["a"], 0), entry_of.get(p["b"], 0)))
    return {"by_lane": by_lane, "twin_pairs": twin_pairs}


def probe_coverage(lanes: list[dict], predictions: dict[str, dict] | None = None) -> dict:
    """Honest coverage accounting: how many lanes logged `--pred` traces and
    how many logged dot-namespaced sub-slice diagnostics."""
    predictions = predictions or {}
    total = len(lanes)
    traces = sum(
        1 for lane in lanes
        if lane["id"] in predictions
        or any(a.get("role") == "pred" for a in (lane.get("artifacts") or []))
    )
    sub_probes = sum(1 for lane in lanes if bool(lane.get("sub_slices")))
    return {
        "total_lanes": total,
        "traces": traces,
        "sub_probes": sub_probes,
        "traces_text": f"traces: {traces}/{total}",
        "sub_probes_text": f"sub-probes: {sub_probes}/{total}",
    }


def compare_pair_predictions(
    a: dict | None,
    b: dict,
    pred_a: dict | None,
    pred_b: dict | None,
    comparable: bool,
    threshold: float = DEFAULT_TWIN_THRESHOLD,
) -> dict:
    """Compute prediction correlation & Behavioral Twin status for a pair diff."""
    if a is None:
        return {
            "pred_status": "no_parent",
            "pred_r": None,
            "pred_shared_points": 0,
            "pred_shared_slices": [],
            "behavioral_twin": None,
        }
    if a["id"] == b["id"]:
        return {
            "pred_status": "same_lane",
            "pred_r": None,
            "pred_shared_points": 0,
            "pred_shared_slices": [],
            "behavioral_twin": None,
        }
    if not comparable:
        return {
            "pred_status": "cross_seal",
            "pred_r": None,
            "pred_shared_points": 0,
            "pred_shared_slices": [],
            "behavioral_twin": None,
        }
    if not pred_a and not pred_b:
        return {
            "pred_status": "no_trace",
            "pred_r": None,
            "pred_shared_points": 0,
            "pred_shared_slices": [],
            "behavioral_twin": None,
        }
    if not pred_a:
        return {
            "pred_status": "a_no_trace",
            "pred_r": None,
            "pred_shared_points": 0,
            "pred_shared_slices": [],
            "behavioral_twin": None,
        }
    if not pred_b:
        return {
            "pred_status": "b_no_trace",
            "pred_r": None,
            "pred_shared_points": 0,
            "pred_shared_slices": [],
            "behavioral_twin": None,
        }
    corr = aligned_pred_correlation(pred_a, pred_b)
    if not corr["shared_slices"]:
        return {
            "pred_status": "no_shared_slices",
            "pred_r": None,
            "pred_shared_points": 0,
            "pred_shared_slices": [],
            "behavioral_twin": None,
        }
    r = corr["r"]
    twin = None
    if r is not None and r >= threshold:
        twin = {
            "twin_id": a["id"],
            "r": r,
            "shared_points": corr["shared_points"],
            "shared_slices": corr["shared_slices"],
            "same_family": a.get("family") is not None and a.get("family") == b.get("family"),
        }
    return {
        "pred_status": "ok",
        "pred_r": r,
        "pred_shared_points": corr["shared_points"],
        "pred_shared_slices": corr["shared_slices"],
        "behavioral_twin": twin,
    }


# --- 4. Concrete Trace Rung (Rung 2, pure) ----------------------------------


def _json_safe(values: list[float] | None) -> list[float | None] | None:
    if values is None:
        return None
    return [None if not _is_valid_num(v) else float(v) for v in values]


def _divergence_peaks(va: list[float], vb: list[float], max_peaks: int = MAX_DIVERGENCE_PEAKS) -> list[dict]:
    """Find up to `max_peaks` well-spaced indices where `|b - a|` is largest."""
    n = len(va)
    diffs: list[tuple[float, int, float, float, float]] = []
    for i in range(n):
        if _is_valid_num(va[i]) and _is_valid_num(vb[i]):
            d = vb[i] - va[i]
            diffs.append((abs(d), i, va[i], vb[i], d))
    if not diffs:
        return []
    diffs.sort(key=lambda item: (-item[0], item[1]))
    min_gap = max(1, n // 20)
    picked: list[dict] = []
    for abs_d, idx, a_val, b_val, diff in diffs:
        if any(abs(idx - p["index"]) < min_gap for p in picked):
            continue
        picked.append({
            "index": idx,
            "a": a_val,
            "b": b_val,
            "diff": diff,
            "abs_diff": abs_d,
        })
        if len(picked) >= max_peaks:
            break
    picked.sort(key=lambda p: p["index"])
    return picked


def downsample_indices(
    n: int,
    primary: list[float],
    secondary: list[float] | None = None,
    force_indices: list[int] | None = None,
    max_points: int = MAX_TRACE_POINTS,
) -> list[int]:
    """Select `<= max_points` sorted indices preserving endpoints, local extrema,
    and forced divergence-peak indices."""
    if n <= max_points:
        return list(range(n))
    forced = {0, n - 1}
    for idx in force_indices or []:
        if 0 <= idx < n:
            forced.add(idx)
    budget = max(2, max_points - len(forced))
    n_buckets = max(1, budget // 2)
    selected = set(forced)
    for b_idx in range(n_buckets):
        start = (b_idx * n) // n_buckets
        end = ((b_idx + 1) * n) // n_buckets
        if start >= end:
            continue
        min_i = max_i = None
        min_v = max_v = None
        diff_i = None
        diff_v = -1.0
        for i in range(start, end):
            v = primary[i]
            if _is_valid_num(v):
                if min_v is None or v < min_v:
                    min_v, min_i = v, i
                if max_v is None or v > max_v:
                    max_v, max_i = v, i
            if secondary is not None and _is_valid_num(v) and _is_valid_num(secondary[i]):
                d = abs(v - secondary[i])
                if d > diff_v:
                    diff_v, diff_i = d, i
        if secondary is not None and diff_i is not None:
            selected.add(diff_i)
            # Also preserve the more extreme endpoint in this bucket.
            ext_i = max_i if (max_i is not None and max_i != diff_i) else min_i
            if ext_i is not None:
                selected.add(ext_i)
        else:
            if min_i is not None:
                selected.add(min_i)
            if max_i is not None:
                selected.add(max_i)
    ordered = sorted(selected)
    if len(ordered) > max_points:
        # Never drop forced indices; evenly thin non-forced indices.
        non_forced = [i for i in ordered if i not in forced]
        keep_n = max(0, max_points - len(forced))
        if keep_n == 0:
            ordered = sorted(forced)[:max_points]
        else:
            step = len(non_forced) / keep_n
            kept = {non_forced[int(k * step)] for k in range(keep_n)}
            ordered = sorted(forced | kept)
    return ordered


def build_slice_trace(
    slice_name: str,
    a_id: str | None,
    b_id: str,
    pred_a: dict | None,
    pred_b: dict | None,
    comparable: bool = True,
    max_points: int = MAX_TRACE_POINTS,
) -> dict:
    """Build the Concrete Trace Rung (Rung 2) payload for one slice.

    Never fabricates or interpolates missing traces: absent traces report
    `"no trace logged"`.
    """
    va = (pred_a.get("slices") or {}).get(slice_name) if pred_a else None
    vb = (pred_b.get("slices") or {}).get(slice_name) if pred_b else None
    ta = (pred_a.get("targets") or {}).get(slice_name) if pred_a else None
    tb = (pred_b.get("targets") or {}).get(slice_name) if pred_b else None
    target = tb if tb is not None else ta

    base = {
        "slice": slice_name,
        "a_id": a_id,
        "b_id": b_id,
        "comparable": comparable,
        "a": None,
        "b": None,
        "target": None,
        "residual": None,
        "indices": [],
        "n_points": 0,
        "downsampled": False,
        "r": None,
        "max_abs_diff": None,
        "mean_abs_diff": None,
        "divergence_peaks": [],
    }

    if va is None and vb is None:
        return {**base, "status": "no_trace", "message": "no trace logged"}

    if not comparable and a_id is not None and a_id != b_id:
        # Cross-seal: never compare traces across a Seal Seam.
        return {**base, "status": "cross_seal", "message": "cross-seal traces are not compared"}

    if va is None and vb is not None:
        n = len(vb)
        idxs = downsample_indices(n, vb, max_points=max_points)
        t_sampled = [target[i] for i in idxs] if (target is not None and len(target) == n) else None
        return {
            **base,
            "status": "b_only",
            "message": "no trace logged" if a_id is None else f"{a_id}: no trace logged",
            "a_message": "no trace logged" if a_id is not None else None,
            "b": _json_safe([vb[i] for i in idxs]),
            "target": _json_safe(t_sampled),
            "indices": idxs,
            "n_points": n,
            "downsampled": len(idxs) < n,
        }

    if vb is None and va is not None:
        n = len(va)
        idxs = downsample_indices(n, va, max_points=max_points)
        t_sampled = [target[i] for i in idxs] if (target is not None and len(target) == n) else None
        return {
            **base,
            "status": "a_only",
            "message": f"{b_id}: no trace logged",
            "b_message": "no trace logged",
            "a": _json_safe([va[i] for i in idxs]),
            "target": _json_safe(t_sampled),
            "indices": idxs,
            "n_points": n,
            "downsampled": len(idxs) < n,
        }

    # Both va and vb exist.
    if len(va) != len(vb):
        return {
            **base,
            "status": "length_mismatch",
            "message": f"trace length mismatch ({len(va)} vs {len(vb)})",
            "n_points": max(len(va), len(vb)),
        }

    n = len(vb)
    r, _ = pearson_r(va, vb)
    abs_diffs = [abs(vb[i] - va[i]) for i in range(n) if _is_valid_num(va[i]) and _is_valid_num(vb[i])]
    max_abs = max(abs_diffs) if abs_diffs else None
    mean_abs = (math.fsum(abs_diffs) / len(abs_diffs)) if abs_diffs else None
    peaks = _divergence_peaks(va, vb)
    idxs = downsample_indices(n, vb, va, force_indices=[p["index"] for p in peaks], max_points=max_points)
    pos_of = {orig_i: plot_i for plot_i, orig_i in enumerate(idxs)}
    for p in peaks:
        p["plot_index"] = pos_of.get(p["index"])
    a_sampled = [va[i] for i in idxs]
    b_sampled = [vb[i] for i in idxs]
    res_sampled = [
        (vb[i] - va[i]) if (_is_valid_num(va[i]) and _is_valid_num(vb[i])) else float("nan")
        for i in idxs
    ]
    t_sampled = [target[i] for i in idxs] if (target is not None and len(target) == n) else None
    return {
        **base,
        "status": "ok",
        "message": None,
        "a": _json_safe(a_sampled),
        "b": _json_safe(b_sampled),
        "target": _json_safe(t_sampled),
        "residual": _json_safe(res_sampled),
        "indices": idxs,
        "n_points": n,
        "downsampled": len(idxs) < n,
        "r": r,
        "max_abs_diff": max_abs,
        "mean_abs_diff": mean_abs,
        "divergence_peaks": peaks,
    }


# --- 5. Store cache, CLI helper & HTTP UI handlers --------------------------

_pred_cache: dict = {}
_pred_cache_lock = threading.Lock()


def _pred_desc(record: dict) -> dict | None:
    return next((a for a in (record.get("artifacts") or []) if a.get("role") == "pred"), None)


def load_lane_prediction(store, slug: str, record: dict | None) -> dict | None:
    """Read and cache one lane's immutable `--pred` snapshot from the store."""
    if not record:
        return None
    desc = _pred_desc(record)
    if desc is None:
        return None
    lane_id = record["id"]
    key = (str(store.home), slug, lane_id, desc["sha256"])
    with _pred_cache_lock:
        cached = _pred_cache.get(key)
    if cached is not None:
        return cached
    found = store.artifact(slug, lane_id, f"pred/{desc['name']}")
    if found is None:
        return None
    _, data = found
    try:
        parsed = parse_prediction_bytes(desc["name"], data)
    except ValueError:
        return None
    with _pred_cache_lock:
        _pred_cache[key] = parsed
    return parsed


def load_slab_predictions(store, slug: str, lane_records: list[dict]) -> dict[str, dict]:
    """Load `{lane_id: parsed_pred}` for every lane on `slug` with a `--pred` snapshot."""
    out: dict[str, dict] = {}
    for rec in lane_records:
        if rec.get("type") != "lane":
            continue
        parsed = load_lane_prediction(store, slug, rec)
        if parsed is not None:
            out[rec["id"]] = parsed
    return out


def read_pred_cli(pred: str | None, cwd: Path) -> dict:
    """CLI helper: read `--pred FILE` bytes locally, validate size & format,
    and return `{"pred": {"name": ..., "data": "<base64>"}}` (or `{}`).
    Raises `ValueError` on unreadable, oversized, or malformed files."""
    if not pred:
        return {}
    path = (cwd / pred).expanduser().resolve()
    try:
        size = path.stat().st_size
        if not path.is_file():
            raise ValueError(f"--pred {pred} is not a file")
        if size > MAX_PRED_BYTES:
            raise ValueError(
                f"--pred {pred} is {size} bytes; Bench snapshots prediction files up to "
                f"{MAX_PRED_BYTES} bytes ({MAX_PRED_BYTES // (1024 * 1024)} MiB)"
            )
        data = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"cannot read --pred {pred}: {exc.strerror or exc}") from None
    try:
        parse_prediction_bytes(path.name, data)
    except ValueError as exc:
        raise ValueError(f"--pred {pred}: {exc}") from None
    return {"pred": {"name": path.name, "data": base64.b64encode(data).decode("ascii")}}


def enrich_pair_diff(app, slug: str, a_id: str | None, b_id: str, slab: dict, assessed: dict, pair: dict) -> dict:
    """Attach `pred_r`, `pred_status`, `behavioral_twin`, and `behavioral_twins`
    to `GET /api/ui/slabs/{slug}/diff`."""
    preds = load_slab_predictions(app.store, slug, slab["lane_records"])
    a_lane = assessed.get(a_id) if a_id is not None else None
    b_lane = assessed[b_id]
    pair_pred = compare_pair_predictions(
        a_lane, b_lane,
        preds.get(a_id) if a_id is not None else None,
        preds.get(b_id),
        bool(pair.get("comparable")),
    )
    twins = detect_behavioral_twins(list(assessed.values()), preds)
    pair["pred_status"] = pair_pred["pred_status"]
    pair["pred_r"] = pair_pred["pred_r"]
    pair["pred_shared_points"] = pair_pred["pred_shared_points"]
    pair["pred_shared_slices"] = pair_pred["pred_shared_slices"]
    pair["behavioral_twin"] = pair_pred["behavioral_twin"]
    pair["behavioral_twins"] = twins["by_lane"].get(b_id, [])
    return pair


def get_trace(app, params, body, query):
    """`GET /api/ui/slabs/{slug}/trace?a=ID1&b=ID2&slice=SLICE`: Concrete Trace
    Rung (Rung 2) for one slice. Without `a`, defaults to `b`'s primary parent."""
    from bench import projection
    from bench.store import Invalid

    slug = params["slug"]
    def _one(key):
        values = query.get(key) or []
        return values[0] if values and values[0] != "" else None

    slice_name = _one("slice")
    if slice_name is None:
        raise Invalid("trace needs ?slice=SLICE_NAME")
    b = _one("b") or _one("lane")
    if b is None:
        raise Invalid("trace needs ?b=LANE_ID (and optionally ?a=LANE_ID)")
    slab = app.store.read(slug)
    by_id = {r["id"]: r for r in slab["lane_records"] if r.get("type") == "lane"}
    if b not in by_id:
        return 404, {"error": f"no lane {b!r} on slab {slug!r}"}
    a = _one("a")
    if a is None:
        parents = by_id[b].get("parents") or []
        a = parents[0] if parents and parents[0] in by_id else None
    elif a not in by_id:
        return 404, {"error": f"no lane {a!r} on slab {slug!r}"}

    assessed = {
        lane["id"]: lane for lane in projection.assess_lanes(
            projection.fold_lanes(slab["lane_records"]), slab["seals"], slab["meta"].get("guards") or []
        )
    }
    comparable = True
    if a is not None:
        comparable = (a != b) and (assessed[a].get("seal_scope") == assessed[b].get("seal_scope"))

    pred_a = load_lane_prediction(app.store, slug, by_id[a]) if a is not None else None
    pred_b = load_lane_prediction(app.store, slug, by_id[b])
    payload = build_slice_trace(slice_name, a, b, pred_a, pred_b, comparable=comparable)
    return 200, payload
