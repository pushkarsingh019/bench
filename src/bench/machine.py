"""Ticket 15: Notional Machine pipeline and Structure-Mapping analogy slots.

Pure functions first (no I/O, no clocks, no globals), followed by thin
store/CLI/HTTP helpers that preserve Bench's byte-carrying invariant
(the CLI reads `--machine FILE` bytes and ships them over HTTP; the daemon
never opens project directories).

Key guarantees:
- Strict <= 5 stage cap and decision-rich schema validation.
- Deterministic `src_anchor` verification (`file`, `token`, optional
  `line_start`/`line_end`) against snapshotted `--src` bytes; unanchored or
  failed anchors never masquerade as verified code links.
- Structure-Mapping enforcement: a stage's `analogy` is visible *only* when
  `label`, `maps`, and `breaks_at` are all non-empty strings; otherwise the
  ungrounded analogy is stripped (`analogy_visible: False`, `suppressed_reason`).
- Pair comparison highlights only stages whose bound `axes` intersect the
  pair's differing axes or whose `label`/`formal_note` changed between A and B.
"""

from __future__ import annotations

import base64
import json
import threading
from pathlib import Path

SCHEMA_VERSION = 1
MAX_STAGES = 5
MAX_MACHINE_BYTES = 1024 * 1024  # 1 MiB

_TOP_FIELDS = frozenset({"schema_version", "stages", "title", "summary", "family"})
_STAGE_FIELDS = frozenset({
    "id", "label", "inputs", "outputs", "axes", "src_anchor", "formal_note", "analogy",
})
_ANCHOR_FIELDS = frozenset({"file", "token", "line_start", "line_end"})
_ANALOGY_FIELDS = frozenset({"label", "maps", "breaks_at"})


# --- 1. Pure schema validation & parsing ------------------------------------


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


def _clean_str_list(value, what: str, *, strip_axis_prefix: bool = False) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{what} must be a list of strings")
    out: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{what}[{idx}] must be a non-empty string")
        text = item.strip()
        if strip_axis_prefix and text.startswith("axis."):
            text = text[len("axis."):].strip()
            if not text:
                raise ValueError(f"{what}[{idx}] axis name must not be empty")
        if text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _clean_optional_str(value, what: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a string")
    text = value.strip()
    return text if text else None


def _clean_optional_int(value, what: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} must be an integer")
    return value


def _validate_anchor(raw, stage_label: str) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{stage_label}.src_anchor must be an object")
    unknown = set(raw) - _ANCHOR_FIELDS
    if unknown:
        raise ValueError(f"{stage_label}.src_anchor has unknown field(s): {', '.join(sorted(unknown))}")
    file_val = raw.get("file")
    if file_val is not None and not isinstance(file_val, str):
        raise ValueError(f"{stage_label}.src_anchor.file must be a string")
    token_val = raw.get("token")
    if token_val is not None and not isinstance(token_val, str):
        raise ValueError(f"{stage_label}.src_anchor.token must be a string")
    line_start = _clean_optional_int(raw.get("line_start"), f"{stage_label}.src_anchor.line_start")
    line_end = _clean_optional_int(raw.get("line_end"), f"{stage_label}.src_anchor.line_end")
    file_clean = file_val.strip() if isinstance(file_val, str) and file_val.strip() else None
    token_clean = token_val if isinstance(token_val, str) and token_val != "" else None
    return {
        "file": file_clean,
        "token": token_clean,
        "line_start": line_start,
        "line_end": line_end,
    }


def _validate_raw_analogy(raw, stage_label: str) -> dict | None:
    """Validate structure of an analogy slot without rejecting missing
    `maps`/`breaks_at` — those are accepted and deterministically suppressed
    at projection time so ungrounded analogies never render."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{stage_label}.analogy must be an object")
    unknown = set(raw) - _ANALOGY_FIELDS
    if unknown:
        raise ValueError(f"{stage_label}.analogy has unknown field(s): {', '.join(sorted(unknown))}")
    out = {}
    for field in ("label", "maps", "breaks_at"):
        val = raw.get(field)
        if val is not None and not isinstance(val, str):
            raise ValueError(f"{stage_label}.analogy.{field} must be a string")
        out[field] = val.strip() if isinstance(val, str) else ""
    return out


def validate_machine(obj) -> dict:
    """Validate and normalize a Notional Machine JSON document.

    Enforces:
    - Top-level JSON object with `schema_version == 1` (if provided).
    - Non-empty `stages` list of at most `MAX_STAGES` (5) stages.
    - Every stage has a unique non-empty `id` and non-empty `label`.
    """
    if not isinstance(obj, dict):
        raise ValueError("machine must be a JSON object")
    unknown_top = set(obj) - _TOP_FIELDS
    if unknown_top:
        raise ValueError(f"machine has unknown top-level field(s): {', '.join(sorted(unknown_top))}")

    version = obj.get("schema_version", SCHEMA_VERSION)
    if isinstance(version, bool) or version != SCHEMA_VERSION:
        raise ValueError(f"machine schema_version must be {SCHEMA_VERSION}; got {version!r}")

    stages = obj.get("stages")
    if not isinstance(stages, list):
        raise ValueError("machine must contain a 'stages' list")
    if len(stages) == 0:
        raise ValueError("machine 'stages' must contain at least 1 stage")
    if len(stages) > MAX_STAGES:
        raise ValueError(f"machine may declare at most {MAX_STAGES} stages; got {len(stages)}")

    clean_stages: list[dict] = []
    seen_ids: set[str] = set()
    for idx, raw_stage in enumerate(stages):
        label_ref = f"stages[{idx}]"
        if not isinstance(raw_stage, dict):
            raise ValueError(f"{label_ref} must be an object")
        unknown = set(raw_stage) - _STAGE_FIELDS
        if unknown:
            raise ValueError(f"{label_ref} has unknown field(s): {', '.join(sorted(unknown))}")

        sid = _clean_optional_str(raw_stage.get("id"), f"{label_ref}.id")
        if not sid:
            raise ValueError(f"{label_ref} must declare a non-empty 'id'")
        if sid in seen_ids:
            raise ValueError(f"machine declares duplicate stage id {sid!r}")
        seen_ids.add(sid)

        slabel = _clean_optional_str(raw_stage.get("label"), f"stage {sid!r}.label")
        if not slabel:
            raise ValueError(f"stage {sid!r} must declare a non-empty 'label'")

        clean_stages.append({
            "id": sid,
            "label": slabel,
            "inputs": _clean_str_list(raw_stage.get("inputs"), f"stage {sid!r}.inputs"),
            "outputs": _clean_str_list(raw_stage.get("outputs"), f"stage {sid!r}.outputs"),
            "axes": _clean_str_list(raw_stage.get("axes"), f"stage {sid!r}.axes", strip_axis_prefix=True),
            "src_anchor": _validate_anchor(raw_stage.get("src_anchor"), f"stage {sid!r}"),
            "formal_note": _clean_optional_str(raw_stage.get("formal_note"), f"stage {sid!r}.formal_note"),
            "analogy": _validate_raw_analogy(raw_stage.get("analogy"), f"stage {sid!r}"),
        })

    result: dict = {
        "schema_version": SCHEMA_VERSION,
        "stages": clean_stages,
    }
    for opt in ("title", "summary", "family"):
        if opt in obj:
            val = _clean_optional_str(obj.get(opt), f"machine.{opt}")
            if val is not None:
                result[opt] = val
    return result


def parse_machine_bytes(name: str, data: bytes) -> dict:
    """Validate and parse `--machine` JSON bytes. Raises `ValueError`."""
    if not data:
        raise ValueError(f"machine {name!r} is empty")
    if len(data) > MAX_MACHINE_BYTES:
        raise ValueError(
            f"machine {name!r} is {len(data)} bytes; the limit is {MAX_MACHINE_BYTES} bytes"
        )
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"machine {name!r} is not valid UTF-8 JSON: {exc}") from None
    return validate_machine(obj)


# --- 2. Pure deterministic anchor verification & Structure-Mapping ----------


def _decoded_lane_sources(lane_id: str | None, src_texts: dict | None) -> dict[str, str] | None:
    if not lane_id or not src_texts or lane_id not in src_texts:
        return None
    files = src_texts[lane_id]
    if not files:
        return None
    out: dict[str, str] = {}
    for fname, raw in files.items():
        txt = _decode_text(raw)
        if txt is not None:
            out[fname] = txt
    return out if out else None


def _matching_files(target_file: str, sources: dict[str, str]) -> list[str]:
    if target_file in sources:
        return [target_file]
    target_base = target_file.rsplit("/", 1)[-1]
    return sorted(fname for fname in sources if fname.rsplit("/", 1)[-1] == target_base)


def _check_anchor_in_file(anchor: dict, fname: str, text: str) -> tuple[bool, str, int | None]:
    lines = text.splitlines()
    n_lines = len(lines)
    ls = anchor.get("line_start")
    le = anchor.get("line_end")
    token = anchor.get("token")

    if ls is not None or le is not None:
        start = ls if ls is not None else 1
        end = le if le is not None else ls
        if start is None or end is None or start < 1 or end < start or end > n_lines:
            return False, "lines_out_of_range", None
        window = lines[start - 1 : end]
        slice_text = "\n".join(window)
        if token:
            if token not in slice_text:
                return False, "token_not_found", None
            matched_line = start
            for offset, line in enumerate(window):
                if token in line:
                    matched_line = start + offset
                    break
            return True, "verified", matched_line
        return True, "verified", start

    # No line bounds given: search whole file.
    if token:
        if token not in text:
            return False, "token_not_found", None
        matched_line = 1
        for idx, line in enumerate(lines, start=1):
            if token in line:
                matched_line = idx
                break
        return True, "verified", matched_line

    # File matched and neither token nor line bounds requested.
    return True, "verified", 1 if n_lines > 0 else None


def verify_stage_anchor(anchor: dict | None, lane_sources: dict[str, str] | None) -> dict:
    """Deterministically verify one stage's `src_anchor` against decoded `--src`
    file contents `{filename: text}`.

    Returns:
      `{"verified": True | False | None, "status": str,
        "resolved_file": str | None, "matched_line": int | None}`

    - `verified is None` when the stage has no `src_anchor` (`no_anchor`) or
      the lane has no text `--src` snapshots (`no_src`).
    - `verified is False` when `--src` exists and the anchor fails (missing
      file, out-of-range lines, or token absent in the specified slice).
    - `verified is True` only when file, line bounds (if given), and token
      (if given) all match deterministically.
    """
    if anchor is None:
        return {"verified": None, "status": "no_anchor", "resolved_file": None, "matched_line": None}
    if not lane_sources:
        return {"verified": None, "status": "no_src", "resolved_file": None, "matched_line": None}

    target_file = (anchor.get("file") or "").strip()
    if not target_file:
        return {"verified": False, "status": "missing_file", "resolved_file": None, "matched_line": None}

    candidates = _matching_files(target_file, lane_sources)
    if not candidates:
        return {"verified": False, "status": "file_not_found", "resolved_file": None, "matched_line": None}

    first_fail: dict | None = None
    for fname in candidates:
        ok, status, matched_line = _check_anchor_in_file(anchor, fname, lane_sources[fname])
        if ok:
            return {
                "verified": True,
                "status": status,
                "resolved_file": fname,
                "matched_line": matched_line,
            }
        if first_fail is None:
            first_fail = {
                "verified": False,
                "status": status,
                "resolved_file": fname,
                "matched_line": None,
            }
    return first_fail or {"verified": False, "status": "file_not_found", "resolved_file": None, "matched_line": None}


def normalize_analogy(raw: dict | None) -> tuple[dict | None, bool, str | None]:
    """Enforce Gentner Structure-Mapping discipline on an analogy slot.

    An analogy is visible (`analogy_visible: True`) *only* when `label`, `maps`,
    and `breaks_at` are all non-empty stripped strings. If `breaks_at` or `maps`
    (or `label`) is missing/blank, the analogy is stripped (`None`) and a clear
    `suppressed_reason` is recorded so ungrounded analogies never render.
    """
    if raw is None:
        return None, False, None
    label = (raw.get("label") or "").strip() if isinstance(raw.get("label"), str) else ""
    maps = (raw.get("maps") or "").strip() if isinstance(raw.get("maps"), str) else ""
    breaks_at = (raw.get("breaks_at") or "").strip() if isinstance(raw.get("breaks_at"), str) else ""

    if not breaks_at:
        return None, False, "missing_breaks_at"
    if not maps:
        return None, False, "missing_maps"
    if not label:
        return None, False, "missing_label"
    return {"label": label, "maps": maps, "breaks_at": breaks_at}, True, None


def project_lane_machine(
    raw_machine: dict | None,
    lane_id: str | None = None,
    src_texts: dict | None = None,
) -> dict | None:
    """Project one lane's Notional Machine with verified `src_anchor`s and
    Structure-Mapping enforced analogies. Pure; never mutates input."""
    if raw_machine is None:
        return None

    lane_sources = _decoded_lane_sources(lane_id, src_texts)
    projected_stages: list[dict] = []
    verified_count = 0
    unverified_count = 0
    suppressed_analogies = 0

    for stage in raw_machine.get("stages") or []:
        raw_anchor = stage.get("src_anchor")
        check = verify_stage_anchor(raw_anchor, lane_sources)
        if check["verified"] is True:
            verified_count += 1
        elif raw_anchor is not None:
            unverified_count += 1

        if raw_anchor is not None:
            anchor_out = {
                "file": raw_anchor.get("file"),
                "token": raw_anchor.get("token"),
                "line_start": raw_anchor.get("line_start"),
                "line_end": raw_anchor.get("line_end"),
                "resolved_file": check["resolved_file"],
                "matched_line": check["matched_line"],
            }
        else:
            anchor_out = None

        # Support both raw machines and already-projected machines idempotently.
        if "analogy_visible" in stage and "suppressed_reason" in stage:
            analogy_out = dict(stage["analogy"]) if (stage.get("analogy_visible") and stage.get("analogy")) else None
            analogy_visible = bool(stage.get("analogy_visible") and analogy_out is not None)
            suppressed_reason = stage.get("suppressed_reason")
        else:
            analogy_out, analogy_visible, suppressed_reason = normalize_analogy(stage.get("analogy"))

        if suppressed_reason is not None:
            suppressed_analogies += 1

        projected_stages.append({
            "id": stage["id"],
            "label": stage["label"],
            "inputs": list(stage.get("inputs") or []),
            "outputs": list(stage.get("outputs") or []),
            "axes": list(stage.get("axes") or []),
            "src_anchor": anchor_out,
            "anchor_verified": check["verified"],
            "anchor_status": check["status"],
            "formal_note": stage.get("formal_note"),
            "analogy": analogy_out,
            "analogy_visible": analogy_visible,
            "suppressed_reason": suppressed_reason,
        })

    out: dict = {
        "schema_version": raw_machine.get("schema_version", SCHEMA_VERSION),
        "lane_id": lane_id,
        "stages": projected_stages,
        "verified_count": verified_count,
        "unverified_count": unverified_count,
        "suppressed_analogies": suppressed_analogies,
    }
    for opt in ("title", "summary", "family"):
        if raw_machine.get(opt) is not None:
            out[opt] = raw_machine[opt]
    return out


# --- 3. Pure pair comparison & changed-stage highlighting -------------------


def compare_machines(
    machine_a: dict | None,
    machine_b: dict | None,
    axis_diff: dict | None = None,
    *,
    a_id: str | None = None,
    b_id: str | None = None,
    src_texts: dict | None = None,
) -> dict | None:
    """Project Notional Machine(s) for pair `(a, b)` and compute
    `changed_stage_ids`.

    Prefers `b`'s machine, falling back to `a`'s if only `a` declares one.
    A stage is marked changed when:
    1. Any of its bound `axes` appears in `axis_diff["differing"]`, OR
    2. Both `a` and `b` declare machines and this stage's `label` or
       `formal_note` differs between `a` and `b` (or the stage id is new in `b`).
    """
    proj_a = project_lane_machine(machine_a, a_id, src_texts) if machine_a is not None else None
    proj_b = project_lane_machine(machine_b, b_id, src_texts) if machine_b is not None else None

    if proj_b is not None:
        primary = proj_b
        source_lane = b_id
        source_side = "b"
    elif proj_a is not None:
        primary = proj_a
        source_lane = a_id
        source_side = "a"
    else:
        return None

    differing_axes = {
        d["axis"]
        for d in ((axis_diff or {}).get("differing") or [])
        if isinstance(d, dict) and isinstance(d.get("axis"), str)
    }

    stages_a_by_id = {s["id"]: s for s in (proj_a["stages"] if proj_a else [])}
    stages_b_by_id = {s["id"]: s for s in (proj_b["stages"] if proj_b else [])}

    changed_stage_ids: list[str] = []
    changed_stage_reasons: dict[str, dict] = {}
    annotated_stages: list[dict] = []

    for stage in primary["stages"]:
        sid = stage["id"]
        matched_axes = [ax for ax in (stage.get("axes") or []) if ax in differing_axes]
        stage_diffs: list[str] = []
        if proj_a is not None and proj_b is not None:
            other = stages_a_by_id.get(sid) if source_side == "b" else stages_b_by_id.get(sid)
            if other is None:
                stage_diffs.append("added_stage")
            else:
                if stage.get("label") != other.get("label"):
                    stage_diffs.append("label")
                if stage.get("formal_note") != other.get("formal_note"):
                    stage_diffs.append("formal_note")

        changed = bool(matched_axes or stage_diffs)
        if changed:
            changed_stage_ids.append(sid)
            changed_stage_reasons[sid] = {
                "axes": matched_axes,
                "stage_diff": stage_diffs,
            }

        st_copy = dict(stage)
        st_copy["changed"] = changed
        st_copy["changed_axes"] = matched_axes
        st_copy["changed_reasons"] = stage_diffs
        annotated_stages.append(st_copy)

    out: dict = {
        "schema_version": primary["schema_version"],
        "source_lane": source_lane,
        "source_side": source_side,
        "has_a": proj_a is not None,
        "has_b": proj_b is not None,
        "stages": annotated_stages,
        "changed_stage_ids": changed_stage_ids,
        "changed_stage_reasons": changed_stage_reasons,
        "differing_axes": sorted(differing_axes),
        "verified_count": primary["verified_count"],
        "unverified_count": primary["unverified_count"],
        "suppressed_analogies": primary["suppressed_analogies"],
        "a_machine": proj_a,
        "b_machine": proj_b,
    }
    for opt in ("title", "summary", "family"):
        if primary.get(opt) is not None:
            out[opt] = primary[opt]
    return out


# --- 4. CLI byte-reader & daemon Store caches -------------------------------

_machine_cache: dict = {}
_machine_cache_lock = threading.Lock()

_machine_src_cache: dict = {}
_machine_src_cache_lock = threading.Lock()


def _machine_desc(record: dict) -> dict | None:
    return next((a for a in (record.get("artifacts") or []) if a.get("role") == "machine"), None)


def _src_shas(record: dict) -> tuple:
    return tuple(
        sorted(
            (a["name"], a["sha256"])
            for a in (record.get("artifacts") or [])
            if a.get("role") == "src"
        )
    )


def read_machine_cli(machine_path: str | None, cwd: Path) -> dict:
    """CLI helper: read `--machine FILE` locally, validate JSON & schema,
    and return `{"machine": {"name": ..., "data": "<base64>"}}` (or `{}`).
    Raises `ValueError` on unreadable, oversized, or invalid machine files."""
    if not machine_path:
        return {}
    path = (cwd / machine_path).expanduser().resolve()
    try:
        size = path.stat().st_size
        if not path.is_file():
            raise ValueError(f"--machine {machine_path} is not a file")
        if size > MAX_MACHINE_BYTES:
            raise ValueError(
                f"--machine {machine_path} is {size} bytes; Bench snapshots machine files up to "
                f"{MAX_MACHINE_BYTES} bytes"
            )
        data = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"cannot read --machine {machine_path}: {exc.strerror or exc}") from None
    try:
        parse_machine_bytes(path.name, data)
    except ValueError as exc:
        raise ValueError(f"--machine {machine_path}: {exc}") from None
    return {"machine": {"name": path.name, "data": base64.b64encode(data).decode("ascii")}}


def load_lane_machine(store, slug: str, record: dict | None) -> dict | None:
    """Read and cache one lane's immutable `--machine` snapshot from the store."""
    if not record:
        return None
    desc = _machine_desc(record)
    if desc is None:
        return None
    lane_id = record["id"]
    key = (str(store.home), slug, lane_id, desc["sha256"])
    with _machine_cache_lock:
        cached = _machine_cache.get(key)
    if cached is not None:
        return cached
    found = store.artifact(slug, lane_id, f"machine/{desc['name']}")
    if found is None:
        return None
    _, data = found
    try:
        parsed = parse_machine_bytes(desc["name"], data)
    except ValueError:
        return None
    with _machine_cache_lock:
        _machine_cache[key] = parsed
    return parsed


def load_slab_machines(store, slug: str, lane_records: list[dict]) -> dict[str, dict]:
    """Load `{lane_id: parsed_machine}` for every lane on `slug` with a `--machine` snapshot."""
    out: dict[str, dict] = {}
    for rec in lane_records:
        if rec.get("type") != "lane":
            continue
        parsed = load_lane_machine(store, slug, rec)
        if parsed is not None:
            out[rec["id"]] = parsed
    return out


def load_src_texts_for_machines(
    store,
    slug: str,
    lane_records: list[dict],
    existing: dict[str, dict[str, str]] | None = None,
) -> dict[str, dict[str, str]]:
    """Ensure every lane with a `--machine` artifact also has its decoded `--src`
    snapshot texts loaded (even when that lane declares no `axis.*` metadata)."""
    out: dict[str, dict[str, str]] = dict(existing or {})
    for rec in lane_records:
        if rec.get("type") != "lane":
            continue
        lane_id = rec["id"]
        if lane_id in out or _machine_desc(rec) is None:
            continue
        shas = _src_shas(rec)
        if not shas:
            continue
        key = (str(store.home), slug, lane_id, shas)
        with _machine_src_cache_lock:
            cached = _machine_src_cache.get(key)
        if cached is None:
            raw_sources = store.sources(slug, lane_id) or {}
            decoded: dict[str, str] = {}
            for name, data in raw_sources.items():
                txt = _decode_text(data)
                if txt is not None:
                    decoded[name] = txt
            cached = decoded
            with _machine_src_cache_lock:
                _machine_src_cache[key] = cached
        if cached:
            out[lane_id] = cached
    return out


def enrich_pair_diff(
    app,
    slug: str,
    a_id: str | None,
    b_id: str,
    slab: dict,
    pair: dict,
    src_texts: dict[str, dict[str, str]] | None = None,
) -> dict:
    """Attach projected `machine` (with `changed_stage_ids`) to
    `GET /api/ui/slabs/{slug}/diff`."""
    by_id = {r["id"]: r for r in slab["lane_records"] if r.get("type") == "lane"}
    rec_a = by_id.get(a_id) if a_id is not None else None
    rec_b = by_id.get(b_id)
    machine_a = load_lane_machine(app.store, slug, rec_a) if rec_a is not None else None
    machine_b = load_lane_machine(app.store, slug, rec_b) if rec_b is not None else None
    if machine_a is None and machine_b is None:
        pair["machine"] = None
        return pair

    target_records = [r for r in (rec_a, rec_b) if r is not None]
    merged_src = load_src_texts_for_machines(app.store, slug, target_records, existing=src_texts)
    pair["machine"] = compare_machines(
        machine_a,
        machine_b,
        pair.get("axis_diff"),
        a_id=a_id,
        b_id=b_id,
        src_texts=merged_src,
    )
    return pair
