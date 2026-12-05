"""Ticket 18: Private Mechanism Map, opt-in Probe Wagers, and Deep Dive handoff.

Strictly user-seam: `sense.json` lives inside `~/.bench/slabs/<slug>/sense.json`
and is read/written ONLY through `/api/ui/slabs/{slug}/sense*`. Neither
`/api/agent/*`, `Store.read()`, nor any agent CLI command ever reads or writes
this file.

Pure functions (level math, calibration, mechanism discovery, command building)
come first with zero I/O; thin store and HTTP handlers follow.
"""

from __future__ import annotations

import json
import os
import shlex
import time
import uuid
from pathlib import Path

from bench import axes, probes, projection
from bench.store import Invalid, _read_json

SCHEMA = 1
SENSE_FILE = "sense.json"
WAGER_KINDS = ("contrast", "probe", "sweep")
DEFAULT_MAX_MECHANISMS = 8
MAX_NOTE_CHARS = 1000
MAX_TEXT_CHARS = 400
MAX_KEY_CHARS = 200


# --- 1. Pure earned-level & calibration math --------------------------------


def default_sense() -> dict:
    return {
        "schema": SCHEMA,
        "wager_mode": False,
        "mechanisms": {},
        "wagers": [],
    }


def _earned_from_correct(correct_checks: list[dict], seen: bool) -> int:
    """Earned familiarity level (0..5) from verified correct checks alone:
      0: unseen
      1: read/seen (or interacted without a correct wager yet)
      2: 1 correct wager
      3: 2+ independent correct wagers (same wave or ungrouped)
      4: 2+ correct wagers across distinct waves (spaced transfer)
      5: 3+ correct wagers across distinct waves including a `probe` check
    """
    n = len(correct_checks)
    if n == 0:
        return 1 if seen else 0
    if n == 1:
        return 2
    waves = {c["wave"] for c in correct_checks if c.get("wave") is not None}
    has_probe = any(c.get("kind") == "probe" for c in correct_checks)
    if len(waves) >= 2:
        if n >= 3 and has_probe:
            return 5
        return 4
    return 3


def compute_level(checks: list[dict], *, seen: bool = False) -> dict:
    """Compute earned familiarity level (0..5) with spaced transfer and
    spaced regression.

    Returns `{"level": int, "needs_recheck": bool, "last_wave": int | None}`.

    Rules:
    - Skipped ("Just show me") checks mark the mechanism seen (`level >= 1`)
      without counting as correct or missed.
    - Deduplicates independent correct checks by non-empty `id` (if repeated).
    - Spaced regression: if a later wave's wager is missed (`correct == False`
      on a wave strictly greater than prior mastery's max wave), lower `level`
      by 1 (floor `1`) and set `needs_recheck = True` so the UI softens the
      top pip and flags the divergence.
    - Passing a subsequent check on or after the regressed wave clears
      `needs_recheck` and recomputes earned level from all correct checks.
    """
    effective_seen = bool(seen)
    level = 1 if effective_seen else 0
    needs_recheck = False
    regressed_wave: int | None = None
    max_mastery_wave: int | None = None
    last_wave: int | None = None
    correct_checks: list[dict] = []
    seen_correct_ids: set[str] = set()

    for chk in checks or []:
        if not isinstance(chk, dict):
            continue
        effective_seen = True
        w = chk.get("wave")
        if isinstance(w, bool) or not isinstance(w, int):
            w = None
        if w is not None:
            last_wave = w if last_wave is None else max(last_wave, w)

        if chk.get("skipped"):
            if level == 0:
                level = 1
            continue

        if chk.get("correct") is True:
            cid = chk.get("id")
            if not (isinstance(cid, str) and cid and cid in seen_correct_ids):
                if isinstance(cid, str) and cid:
                    seen_correct_ids.add(cid)
                correct_checks.append(chk)
            if w is not None:
                max_mastery_wave = w if max_mastery_wave is None else max(max_mastery_wave, w)
            earned = _earned_from_correct(correct_checks, seen=True)
            if needs_recheck:
                if w is None or regressed_wave is None or w >= regressed_wave:
                    needs_recheck = False
                    regressed_wave = None
                    level = earned
            else:
                level = max(level, earned)
        elif chk.get("correct") is False:
            if level == 0:
                level = 1
            elif (
                level >= 2
                and w is not None
                and max_mastery_wave is not None
                and w > max_mastery_wave
            ):
                level = max(1, level - 1)
                needs_recheck = True
                regressed_wave = w if regressed_wave is None else max(regressed_wave, w)

    return {
        "level": max(0, min(5, level)),
        "needs_recheck": needs_recheck,
        "last_wave": last_wave,
    }


def compute_calibration(wagers: list[dict]) -> dict:
    """Private calibration tally excluding skipped `"Just show me"` checks."""
    correct = 0
    total = 0
    skipped = 0
    for w in wagers or []:
        if not isinstance(w, dict):
            continue
        if w.get("skipped"):
            skipped += 1
            continue
        if w.get("correct") is True:
            correct += 1
            total += 1
        elif w.get("correct") is False:
            total += 1
    return {"correct": correct, "total": total, "skipped": skipped}


# --- 2. Deep Dive command builder (pure) ------------------------------------


def _shell_token(value: str) -> str:
    if not value:
        return "''"
    if all(ch.isalnum() or ch in "._-/:@" for ch in value):
        return value
    return shlex.quote(value)


def deep_dive_command(
    slug: str,
    *,
    lane_a: str | None = None,
    lane_b: str | None = None,
    mechanism: str | None = None,
    with_sense: bool = True,
) -> str:
    """Build the ready-to-run `bench export ... && /bench-learn ...` handoff."""
    out_dir = f"/tmp/bench-export-{slug}"
    export_parts = ["bench", "export", "--slab", _shell_token(slug), "--out", _shell_token(out_dir), "--force"]
    if with_sense:
        export_parts.append("--with-sense")
    learn_parts = ["/bench-learn", _shell_token(out_dir)]
    if lane_a:
        learn_parts.extend(["--a", _shell_token(lane_a)])
    if lane_b:
        learn_parts.extend(["--b", _shell_token(lane_b)])
    if mechanism:
        learn_parts.extend(["--mechanism", _shell_token(mechanism)])
    return f"{' '.join(export_parts)} && {' '.join(learn_parts)}"


# --- 3. Recurring mechanism discovery (pure) --------------------------------


def _lane_wave_map(lanes: list[dict], slab: dict) -> dict[str, int]:
    """Best-effort integer wave index per lane (explicit `--wave` else 1-based segment)."""
    out: dict[str, int] = {}
    timeline = projection.eval_timeline(slab.get("lane_records") or [])
    segments = projection.wave_segments(
        lanes, timeline, projection.chapter_starts(slab.get("chapters") or [])
    )
    for seg_idx, seg in enumerate(segments, start=1):
        explicit = seg.get("number") if seg.get("kind") == "wave" else None
        w_num = explicit if isinstance(explicit, int) and not isinstance(explicit, bool) else seg_idx
        for lid in seg.get("lane_ids") or []:
            out[lid] = w_num
    for lane in lanes:
        w = lane.get("wave")
        if isinstance(w, int) and not isinstance(w, bool):
            out[lane["id"]] = w
    return out


def discover_mechanisms(
    slab: dict,
    *,
    lane_probes: dict[str, list[dict]] | None = None,
    max_items: int = DEFAULT_MAX_MECHANISMS,
) -> list[dict]:
    """Discover up to `max_items` (default 8) recurring axes/mechanisms from a
    slab's logged `axis.*` metadata and interventional `--probe` artifacts
    (falling back to logged families only when fewer than 4 exist)."""
    lanes = projection.fold_lanes(slab.get("lane_records") or [])
    annotated = axes.annotate_lanes(lanes)
    wave_of = _lane_wave_map(annotated, slab)

    # 1. Axes from `axis.<dim>` metadata
    axis_buckets: dict[str, dict] = {}
    for lane in annotated:
        lid = lane["id"]
        w = wave_of.get(lid)
        for dim, cell in (lane.get("axes") or {}).items():
            val = cell.get("value")
            if val is None:
                continue
            b = axis_buckets.setdefault(
                dim,
                {
                    "key": dim,
                    "label": dim,
                    "source": "axis",
                    "lane_ids": set(),
                    "values": set(),
                    "probe_ids": set(),
                    "latest_wave": None,
                },
            )
            b["lane_ids"].add(lid)
            b["values"].add(str(val))
            if w is not None:
                b["latest_wave"] = w if b["latest_wave"] is None else max(b["latest_wave"], w)

    # 2. Mechanisms from `--probe` stages / probe_ids
    probe_buckets: dict[str, dict] = {}
    for lid, plist in (lane_probes or {}).items():
        w = wave_of.get(lid)
        for pr in plist or []:
            key = (pr.get("stage") or pr.get("probe_id") or "").strip()
            if not key:
                continue
            if key in axis_buckets:
                axis_buckets[key]["probe_ids"].add(pr.get("probe_id") or key)
                if w is not None:
                    lw = axis_buckets[key]["latest_wave"]
                    axis_buckets[key]["latest_wave"] = w if lw is None else max(lw, w)
                continue
            b = probe_buckets.setdefault(
                key,
                {
                    "key": key,
                    "label": key,
                    "source": "probe",
                    "lane_ids": set(),
                    "values": set(),
                    "probe_ids": set(),
                    "latest_wave": None,
                },
            )
            b["lane_ids"].add(lid)
            if pr.get("probe_id"):
                b["probe_ids"].add(pr["probe_id"])
            if pr.get("scope"):
                b["values"].add(pr["scope"])
            if w is not None:
                b["latest_wave"] = w if b["latest_wave"] is None else max(b["latest_wave"], w)

    varying_axes = [b for b in axis_buckets.values() if len(b["values"]) >= 2]
    constant_axes = [b for b in axis_buckets.values() if len(b["values"]) < 2]
    varying_axes.sort(key=lambda b: (-len(b["lane_ids"]), -len(b["values"]), b["key"]))
    probe_list = sorted(probe_buckets.values(), key=lambda b: (-len(b["lane_ids"]), b["key"]))
    constant_axes.sort(key=lambda b: (-len(b["lane_ids"]), b["key"]))

    ordered = varying_axes + probe_list + constant_axes

    # 3. Family fallback when axes + probes yield fewer than 4 recurring mechanisms
    if len(ordered) < 4:
        seen_keys = {b["key"] for b in ordered}
        fam_buckets: dict[str, dict] = {}
        for lane in annotated:
            fam = lane.get("family")
            if not fam or fam == "unsorted" or fam in seen_keys:
                continue
            w = wave_of.get(lane["id"])
            b = fam_buckets.setdefault(
                fam,
                {
                    "key": fam,
                    "label": fam,
                    "source": "family",
                    "lane_ids": set(),
                    "values": set(),
                    "probe_ids": set(),
                    "latest_wave": None,
                },
            )
            b["lane_ids"].add(lane["id"])
            if w is not None:
                b["latest_wave"] = w if b["latest_wave"] is None else max(b["latest_wave"], w)
        fams = sorted(fam_buckets.values(), key=lambda b: (-len(b["lane_ids"]), b["key"]))
        ordered.extend(fams)

    result = []
    for b in ordered[:max_items]:
        result.append(
            {
                "key": b["key"],
                "label": b["label"],
                "source": b["source"],
                "lane_count": len(b["lane_ids"]),
                "distinct_values": sorted(b["values"]),
                "probe_ids": sorted(b["probe_ids"]),
                "latest_wave": b["latest_wave"],
            }
        )
    return result


def build_sense_view(
    slug: str,
    sense_data: dict,
    discovered: list[dict],
) -> dict:
    """Merge persisted `sense.json` with discovered slab mechanisms, calibration
    summary, and ready-to-run Deep Dive commands."""
    raw_mechs = sense_data.get("mechanisms") or {}
    wagers = list(sense_data.get("wagers") or [])
    calibration = compute_calibration(wagers)

    # Re-normalize stored mechanisms with fresh compute_level.
    mechanisms: dict[str, dict] = {}
    for key, entry in raw_mechs.items():
        if not isinstance(entry, dict):
            continue
        checks = list(entry.get("checks") or [])
        seen = bool(entry.get("seen") or entry.get("level", 0) >= 1 or checks or (entry.get("note") or "").strip())
        stats = compute_level(checks, seen=seen)
        mechanisms[key] = {
            "level": stats["level"],
            "checks": checks,
            "note": str(entry.get("note") or ""),
            "last_wave": stats["last_wave"],
            "needs_recheck": stats["needs_recheck"],
            "seen": seen,
        }

    merged_list: list[dict] = []
    seen_keys: set[str] = set()
    for item in discovered:
        key = item["key"]
        seen_keys.add(key)
        st = mechanisms.get(key) or {
            "level": 0,
            "checks": [],
            "note": "",
            "last_wave": None,
            "needs_recheck": False,
            "seen": False,
        }
        merged_list.append(
            {
                **item,
                "level": st["level"],
                "needs_recheck": st["needs_recheck"],
                "last_wave": st["last_wave"],
                "note": st["note"],
                "checks_count": len([c for c in st["checks"] if not c.get("skipped")]),
                "deep_dive": deep_dive_command(slug, mechanism=key, with_sense=True),
            }
        )

    # Include any recorded mechanisms not in top-8 discovered so history is never lost.
    for key in sorted(mechanisms):
        if key in seen_keys:
            continue
        st = mechanisms[key]
        merged_list.append(
            {
                "key": key,
                "label": key,
                "source": "recorded",
                "lane_count": 0,
                "distinct_values": [],
                "probe_ids": [],
                "latest_wave": st["last_wave"],
                "level": st["level"],
                "needs_recheck": st["needs_recheck"],
                "last_wave": st["last_wave"],
                "note": st["note"],
                "checks_count": len([c for c in st["checks"] if not c.get("skipped")]),
                "deep_dive": deep_dive_command(slug, mechanism=key, with_sense=True),
            }
        )

    return {
        "slug": slug,
        "schema": SCHEMA,
        "wager_mode": bool(sense_data.get("wager_mode", False)),
        "calibration": calibration,
        "mechanisms": mechanisms,
        "discovered": merged_list,
        "wagers": wagers,
        "deep_dive_template": deep_dive_command(slug, with_sense=True),
    }


# --- 4. Validation helpers (pure) -------------------------------------------


def _clean_str(value, what: str, *, required: bool = False, max_len: int = MAX_TEXT_CHARS) -> str | None:
    if value is None:
        if required:
            raise Invalid(f"{what} is required")
        return None
    if not isinstance(value, str):
        raise Invalid(f"{what} must be a string")
    trimmed = value.strip()
    if not trimmed:
        if required:
            raise Invalid(f"{what} must be a non-empty string")
        return None
    if len(trimmed) > max_len:
        raise Invalid(f"{what} must be <= {max_len} characters")
    return trimmed


def _clean_int(value, what: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise Invalid(f"{what} must be an integer")
    return value


def normalize_wager_request(body: dict) -> dict:
    if not isinstance(body, dict):
        raise Invalid("wager body must be a JSON object")
    mechanism = _clean_str(body.get("mechanism"), "mechanism", required=True, max_len=MAX_KEY_CHARS)
    kind = body.get("kind") or "contrast"
    if kind not in WAGER_KINDS:
        raise Invalid(f"kind must be one of {', '.join(WAGER_KINDS)}; got {kind!r}")
    skipped = body.get("skipped", False)
    if not isinstance(skipped, bool):
        raise Invalid("skipped must be a boolean")

    lane_a = _clean_str(body.get("lane_a"), "lane_a", max_len=MAX_KEY_CHARS)
    lane_b = _clean_str(body.get("lane_b"), "lane_b", max_len=MAX_KEY_CHARS)
    wave = _clean_int(body.get("wave"), "wave")
    entry_index = _clean_int(body.get("entry_index"), "entry_index")
    prompt = _clean_str(body.get("prompt"), "prompt") or ""
    choice = _clean_str(body.get("choice"), "choice")
    expected = _clean_str(body.get("expected"), "expected")
    wager_id = _clean_str(body.get("id"), "id", max_len=120) or f"w_{uuid.uuid4().hex[:12]}"

    raw_correct = body.get("correct")
    if skipped:
        correct = None
    else:
        if choice is None:
            raise Invalid("choice is required unless skipped=true")
        if raw_correct is None:
            if expected is None:
                raise Invalid("expected or correct is required unless skipped=true")
            correct = choice == expected
        elif isinstance(raw_correct, bool):
            correct = raw_correct
        else:
            raise Invalid("correct must be a boolean")

    return {
        "id": wager_id,
        "mechanism": mechanism,
        "lane_a": lane_a,
        "lane_b": lane_b,
        "wave": wave,
        "entry_index": entry_index,
        "kind": kind,
        "prompt": prompt,
        "choice": choice,
        "expected": expected,
        "correct": correct,
        "skipped": skipped,
        "ts": round(time.time(), 3),
    }


def normalize_settings_request(body: dict) -> dict:
    if not isinstance(body, dict) or not body:
        raise Invalid("settings body must be a non-empty JSON object")
    allowed = {"wager_mode", "mechanism", "note", "seen"}
    unknown = set(body) - allowed
    if unknown:
        raise Invalid(f"unknown settings field(s): {', '.join(sorted(unknown))}")
    out: dict = {}
    if "wager_mode" in body:
        if not isinstance(body["wager_mode"], bool):
            raise Invalid("wager_mode must be a boolean")
        out["wager_mode"] = body["wager_mode"]
    if "mechanism" in body:
        out["mechanism"] = _clean_str(body["mechanism"], "mechanism", required=True, max_len=MAX_KEY_CHARS)
    if "note" in body:
        if "mechanism" not in out:
            raise Invalid("note requires mechanism")
        if body["note"] is None:
            out["note"] = ""
        elif not isinstance(body["note"], str):
            raise Invalid("note must be a string")
        elif len(body["note"]) > MAX_NOTE_CHARS:
            raise Invalid(f"note must be <= {MAX_NOTE_CHARS} characters")
        else:
            out["note"] = body["note"].strip()
    if "seen" in body:
        if "mechanism" not in out:
            raise Invalid("seen requires mechanism")
        if not isinstance(body["seen"], bool):
            raise Invalid("seen must be a boolean")
        out["seen"] = body["seen"]
    if not out:
        raise Invalid("no settings changes provided")
    return out


# --- 5. Store persistence (strictly user-seam, atomic writes) ---------------


def sense_path(store, slug: str) -> Path:
    return store.require(slug) / SENSE_FILE


def read_sense(store, slug: str) -> dict:
    path = sense_path(store, slug)
    raw = _read_json(path, None)
    if not isinstance(raw, dict):
        return default_sense()
    return {
        "schema": SCHEMA,
        "wager_mode": bool(raw.get("wager_mode", False)),
        "mechanisms": dict(raw.get("mechanisms") or {}),
        "wagers": list(raw.get("wagers") or []),
    }


def write_sense_atomic(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    encoded = json.dumps(data, indent=2, sort_keys=True) + "\n"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(encoded)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _apply_wager_to_sense(data: dict, wager: dict) -> dict:
    mechs = data.setdefault("mechanisms", {})
    key = wager["mechanism"]
    entry = dict(mechs.get(key) or {"level": 0, "checks": [], "note": "", "last_wave": None, "needs_recheck": False, "seen": False})
    checks = list(entry.get("checks") or [])
    check_rec = {
        "id": wager["id"],
        "wave": wager["wave"],
        "entry_index": wager["entry_index"],
        "correct": wager["correct"],
        "kind": wager["kind"],
        "skipped": wager["skipped"],
        "ts": wager["ts"],
    }
    checks.append(check_rec)
    stats = compute_level(checks, seen=True)
    entry.update(
        {
            "level": stats["level"],
            "checks": checks,
            "last_wave": stats["last_wave"],
            "needs_recheck": stats["needs_recheck"],
            "seen": True,
        }
    )
    mechs[key] = entry
    wagers = list(data.get("wagers") or [])
    wagers.append(wager)
    data["wagers"] = wagers
    return data


def _apply_settings_to_sense(data: dict, settings: dict) -> dict:
    if "wager_mode" in settings:
        data["wager_mode"] = settings["wager_mode"]
    if "mechanism" in settings:
        mechs = data.setdefault("mechanisms", {})
        key = settings["mechanism"]
        entry = dict(mechs.get(key) or {"level": 0, "checks": [], "note": "", "last_wave": None, "needs_recheck": False, "seen": False})
        if "note" in settings:
            entry["note"] = settings["note"]
        seen = bool(entry.get("seen") or entry.get("level", 0) >= 1 or bool(entry.get("checks")))
        if "seen" in settings:
            seen = settings["seen"] or bool(entry.get("checks"))
        elif settings.get("note"):
            seen = True
        stats = compute_level(entry.get("checks") or [], seen=seen)
        entry.update(
            {
                "level": stats["level"],
                "last_wave": stats["last_wave"],
                "needs_recheck": stats["needs_recheck"],
                "seen": seen,
            }
        )
        mechs[key] = entry
    return data


def _view_for_slab(store, slug: str, data: dict) -> dict:
    slab = store.read(slug)
    lane_probes = probes.load_slab_probes(store, slug, slab["lane_records"])
    discovered = discover_mechanisms(slab, lane_probes=lane_probes)
    return build_sense_view(slug, data, discovered)


# --- 6. HTTP handlers (mounted ONLY on `/api/ui/*`) -------------------------


def get_sense(app, params, body, query):
    """`GET /api/ui/slabs/{slug}/sense`."""
    slug = params["slug"]
    data = read_sense(app.store, slug)
    return 200, _view_for_slab(app.store, slug, data)


def post_wager(app, params, body, query):
    """`POST /api/ui/slabs/{slug}/sense/wager`."""
    slug = params["slug"]
    wager = normalize_wager_request(body)
    path = sense_path(app.store, slug)
    with app.store._lock(slug):
        data = read_sense(app.store, slug)
        _apply_wager_to_sense(data, wager)
        write_sense_atomic(path, data)
    view = _view_for_slab(app.store, slug, data)
    view["recorded"] = wager
    return 200, view


def post_settings(app, params, body, query):
    """`POST /api/ui/slabs/{slug}/sense/settings`."""
    slug = params["slug"]
    settings = normalize_settings_request(body)
    path = sense_path(app.store, slug)
    with app.store._lock(slug):
        data = read_sense(app.store, slug)
        _apply_settings_to_sense(data, settings)
        write_sense_atomic(path, data)
    return 200, _view_for_slab(app.store, slug, data)


UI_ROUTES = [
    ("GET", r"/api/ui/slabs/(?P<slug>[^/]+)/sense", get_sense),
    ("POST", r"/api/ui/slabs/(?P<slug>[^/]+)/sense/wager", post_wager),
    ("POST", r"/api/ui/slabs/(?P<slug>[^/]+)/sense/settings", post_settings),
]
