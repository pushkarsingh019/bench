"""The Store: `~/.bench/`, owned exclusively by the Bench daemon.

Layout (see SPEC "Store layout"):

    slabs/<slug>/
      meta.json          identity + Contract, written once at creation
      seals.jsonl        append-only Seal records
      lanes.jsonl        append-only: `lane` creation records and `observation` records
      chapters.jsonl     append-only agent Chapters                 (ticket 07)
      tickets.jsonl      append-only preflight Tickets              (ticket 10)
      directives.jsonl   append-only directive sends/resolutions    (tickets 10-11)
      tiers.json         the user's mutable display layout          (ticket 06)
      artifacts/<id>/    immutable byte snapshots                   (ticket 04)

Nothing logged is ever overwritten or deleted. Writes for one slab happen
under that slab's lock, which also makes `entry_index` assignment and the
idempotency check atomic.

This module validates and persists. Everything derived (eval count, best,
tiers, frontier...) is computed by `bench.projection` from what `read()`
returns.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote

from bench import projection
from bench.contract import DIRECTIONS, GUARD_OPS, manifest_changes, seal_drift, seal_hash

SCHEMA = 1
UNSORTED = "unsorted"

SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_BAD_ID_CHARS = re.compile(r"[/\\\x00-\x1f\x7f]")

#: Observation kinds the store accepts (CONTEXT.md "Observation").
OBSERVATION_KINDS = ("eval", "recheck", "holdout")

#: Lane-level fields fixed by the first log of an id. A later log that
#: declares a different value still appends its Observation, but the lane
#: keeps its first value; the ignored values are recorded on that Observation
#: (`ignored_lane_fields`) and returned, so the mismatch is never silent.
#: Ticket 04: `artifacts` (the `--src`/`--diff`/`--fig` snapshot descriptors)
#: follows the same rule: a lane's snapshot is the one its first log carried.
LANE_FIELDS = ("parents", "family", "claim", "wave", "complexity", "commit", "artifacts")

#: The fields a `log` request may carry. Later tickets extend this set
#: (04: artifacts, 10: ticket); anything else is rejected so typos surface.
LOG_FIELDS = {
    "id", "score", "kind", "parents", "family", "claim", "wave",
    "slices", "guards", "meta", "complexity", "commit",
}

OPEN_FIELDS = {
    "name", "dir", "contract", "direction", "epsilon", "budget", "tiers", "guards",
}


class Invalid(ValueError):
    """The request is malformed; the message says what to fix."""


class SlabNotFound(LookupError):
    pass


# --- validation helpers ----------------------------------------------------


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", text.strip().lower()).strip("-._")
    return slug[:64] or "slab"


def check_slug(slug) -> str:
    if not isinstance(slug, str) or not SLUG.match(slug):
        raise Invalid(f"slab name must match {SLUG.pattern}; got {slug!r}")
    return slug


def check_lane_id(value, what: str = "id") -> str:
    if not isinstance(value, str) or not value.strip():
        raise Invalid(f"{what} must be a non-empty string")
    if value != value.strip() or len(value) > 200 or _BAD_ID_CHARS.search(value) or value in (".", ".."):
        raise Invalid(f"{what} {value!r} is not a usable lane id (no slashes, control characters or edge spaces; <=200 chars)")
    return value


def _number(value, what: str, allow_none: bool = True):
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise Invalid(f"{what} must be a finite number; got {value!r}")
    return value


def _int(value, what: str, allow_none: bool = True):
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise Invalid(f"{what} must be an integer; got {value!r}")
    return value


def _text(value, what: str, one_line: bool = False):
    if value is None:
        return None
    if not isinstance(value, str):
        raise Invalid(f"{what} must be a string; got {value!r}")
    if one_line and ("\n" in value or "\r" in value):
        raise Invalid(f"{what} must be one line")
    return value


def _mapping(value, what: str, check) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Invalid(f"{what} must be an object of name -> value")
    out = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key:
            raise Invalid(f"{what} names must be non-empty strings")
        out[key] = check(item, f"{what}.{key}")
    return out


def _guard_value(value, what: str):
    if isinstance(value, bool):
        return value
    return _number(value, what, allow_none=False)


def _meta_value(value, what: str):
    if value is None or isinstance(value, (str, bool)):
        return value
    return _number(value, what, allow_none=False)


def canonical_hash(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


# --- request normalisation (pure) ------------------------------------------


def normalize_open(body: dict) -> dict:
    unknown = set(body) - OPEN_FIELDS
    if unknown:
        raise Invalid(f"unknown open field(s): {', '.join(sorted(unknown))}")
    name = body.get("name")
    contract = body.get("contract")
    manifest = None
    if contract is not None:
        if not isinstance(contract, list) or not contract:
            raise Invalid("contract must be a non-empty list of {path, sha256, size}")
        manifest = []
        for entry in contract:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) \
                    or not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", ""))):
                raise Invalid("each contract entry needs a path and a sha256 hex digest")
            manifest.append({"path": entry["path"], "sha256": entry["sha256"],
                             "size": _int(entry.get("size"), "contract size")})
        manifest.sort(key=lambda m: m["path"])
        if len({m["path"] for m in manifest}) != len(manifest):
            raise Invalid("contract lists the same file twice")
    if name is None:
        if not body.get("dir"):
            raise Invalid("open needs a name or a dir to name the slab after")
        name = slugify(Path(str(body["dir"])).name)
    slug = check_slug(name)
    direction = body.get("direction") or "max"
    if direction not in DIRECTIONS:
        raise Invalid(f"direction must be max or min; got {direction!r}")
    epsilon = _number(body.get("epsilon"), "epsilon")
    if epsilon is not None and epsilon < 0:
        raise Invalid("epsilon must be >= 0")
    budget = _int(body.get("budget"), "budget")
    if budget is not None and budget <= 0:
        raise Invalid("budget must be a positive integer")
    tiers = body.get("tiers") or []
    if not isinstance(tiers, list) or not all(isinstance(t, str) and t.strip() for t in tiers):
        raise Invalid("tiers must be a list of family names")
    tiers = list(dict.fromkeys(t.strip() for t in tiers if t.strip() != UNSORTED))
    guards = body.get("guards") or []
    if not isinstance(guards, list):
        raise Invalid("guards must be a list of {name, op, value}")
    clean_guards = []
    for g in guards:
        if not isinstance(g, dict) or not isinstance(g.get("name"), str) or g.get("op") not in GUARD_OPS:
            raise Invalid(f"guard must be {{name, op in {GUARD_OPS}, value}}; got {g!r}")
        clean_guards.append({"name": g["name"], "op": g["op"],
                             "value": _guard_value(g.get("value"), f"guard {g['name']}")})
    return {
        "slug": slug,
        "dir": _text(body.get("dir"), "dir"),
        "manifest": manifest,
        "direction": direction,
        "epsilon": epsilon if epsilon is not None else 0.0,
        "budget": budget,
        "tiers": tiers,
        "guards": clean_guards,
    }


def normalize_log(body: dict) -> dict:
    """The canonical form of a `log` request. Its hash is the idempotency key,
    so a request sent as flags and the same request sent as `--json` converge."""
    unknown = set(body) - LOG_FIELDS
    if unknown:
        raise Invalid(f"unknown log field(s): {', '.join(sorted(unknown))}")
    lane_id = check_lane_id(body.get("id"))
    kind = body.get("kind") or "eval"
    if kind not in OBSERVATION_KINDS:
        raise Invalid(f"kind must be one of {', '.join(OBSERVATION_KINDS)}; got {kind!r}")
    parents = body.get("parents") or []
    if isinstance(parents, str):
        parents = [parents]
    if not isinstance(parents, list):
        raise Invalid("parents must be a list of lane ids")
    parents = list(dict.fromkeys(check_lane_id(p, "parent") for p in parents))
    if lane_id in parents:
        raise Invalid("a lane cannot be its own parent")
    family = _text(body.get("family"), "family", one_line=True)
    return {
        "id": lane_id,
        "kind": kind,
        "score": _number(body.get("score"), "score"),
        "parents": parents,
        "family": family.strip() if family and family.strip() else None,
        "claim": _text(body.get("claim"), "claim", one_line=True),
        "wave": _int(body.get("wave"), "wave"),
        "slices": _mapping(body.get("slices"), "slices", lambda v, w: _number(v, w, allow_none=False)),
        "guards": _mapping(body.get("guards"), "guards", _guard_value),
        "meta": _mapping(body.get("meta"), "meta", _meta_value),
        "complexity": _number(body.get("complexity"), "complexity"),
        "commit": _text(body.get("commit"), "commit", one_line=True),
    }


def ignored_lane_fields(lane: dict, request: dict) -> dict:
    """Lane-level values a re-log declares that differ from the lane's first
    values. Undeclared fields (None or empty `parents`) never conflict."""
    ignored = {}
    for field in LANE_FIELDS:
        declared = request.get(field)
        if declared is None or declared == []:
            continue
        if field == "artifacts" and all(a in (lane.get("artifacts") or []) for a in declared):
            continue  # ticket 04: re-sending (some of) the same snapshot is no conflict
        if declared != lane.get(field):
            ignored[field] = declared
    return ignored


# --- files -----------------------------------------------------------------


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return default


def _read_jsonl(path: Path) -> list[dict]:
    try:
        lines = path.read_text("utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            # A torn final line from a crash mid-append: never fatal, never rewritten.
            continue
    return out


def _append_jsonl(path: Path, record: dict) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _write_json_new(path: Path, data) -> None:
    """Write a file atomically (tmp + rename)."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", "utf-8")
    os.replace(tmp, path)


def _now() -> float:
    return round(time.time(), 3)


# --- 02: Seal check requests ------------------------------------------------


def take_seal_check(body: dict) -> dict:
    """Pop the Seal-check fields off a `log` body (before `normalize_log`, so
    they never enter the idempotency hash) and validate them.

    `contract`: the CLI's fresh hashes of the active Seal's manifest files,
    `[{path, sha256 | None, size}]` (`None`: the file is missing). Absent means
    "no check" (SPEC rule 1 applies only when the CLI supplies hashes).
    `re_seal`: open Seal s+1 from those hashes when they differ.
    """
    contract = body.pop("contract", None)
    re_seal = body.pop("re_seal", False)
    if not isinstance(re_seal, bool):
        raise Invalid("re_seal must be true or false")
    if contract is None:
        if re_seal:
            raise Invalid("re_seal needs the current contract hashes")
        return {"contract": None, "re_seal": False}
    if not isinstance(contract, list) or not contract:
        raise Invalid("contract must be a non-empty list of {path, sha256, size}")
    entries = []
    for entry in contract:
        digest = entry.get("sha256") if isinstance(entry, dict) else None
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) \
                or not (digest is None or re.fullmatch(r"[0-9a-f]{64}", str(digest))):
            raise Invalid("each contract entry needs a path and a sha256 hex digest (or null if missing)")
        entries.append({"path": entry["path"], "sha256": digest, "size": _int(entry.get("size"), "contract size")})
    entries.sort(key=lambda m: m["path"])
    if len({m["path"] for m in entries}) != len(entries):
        raise Invalid("contract lists the same file twice")
    missing = [m["path"] for m in entries if m["sha256"] is None]
    if re_seal and missing:
        raise Invalid(f"cannot re-seal: contract file(s) missing: {', '.join(missing)}")
    return {"contract": entries, "re_seal": re_seal}


# --- 04: byte-carrying artifacts (request side, pure) ------------------------
#
# The CLI reads `--src`/`--diff`/`--fig` files and ships their bytes as base64
# JSON; the daemon never opens a project path. On the wire (a `log` body):
#
#     "src":  [{"name": "pkg/model.py", "data": "<base64>"}, ...]
#     "diff": {"name": "change.patch", "data": "<base64>"}
#     "fig":  {"name": "loss.svg", "data": "<base64>"}
#
# `take_artifacts` pops these off the body (before `normalize_log`) and turns
# them into descriptors `{role, name, sha256, size, media_type}`, which join
# the request (and so its idempotency hash) by content hash, never as bytes.

ARTIFACT_ROLES = ("src", "diff", "fig", "pred", "machine", "probe")

#: Size limits, checked by the CLI before upload (clear error) and again here.
MAX_ARTIFACT_BYTES = 4 * 1024 * 1024       # one file (src/diff/fig)
MAX_PRED_BYTES = 8 * 1024 * 1024           # one --pred snapshot (ticket 16)
MAX_ARTIFACTS_BYTES = 16 * 1024 * 1024     # all files of one log
MAX_SRC_FILES = 256
#: The daemon refuses a request body larger than this before reading it.
MAX_BODY_BYTES = 24 * 1024 * 1024

_BAD_NAME_CHARS = re.compile(r"[\\\x00-\x1f\x7f]")


def check_artifact_name(name, role: str) -> str:
    """A stored name: a relative path for `src` (`pkg/model.py`), a bare file
    name for `diff`/`fig`. Never absolute, never `..`, no backslashes."""
    if not isinstance(name, str) or not name or len(name) > 255 or _BAD_NAME_CHARS.search(name):
        raise Invalid(f"{role} name must be a non-empty relative path (<=255 chars); got {name!r}")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts) or (role != "src" and len(parts) > 1):
        raise Invalid(f"{role} name {name!r} must be a plain relative path without '.', '..' or empty parts"
                      + ("" if role == "src" else " (and without folders)"))
    return name


def sniff_figure(data: bytes) -> str | None:
    """`image/png` or `image/svg+xml` from the bytes themselves, else None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    head = data[:4096]
    if b"\x00" not in head and projection.source_text(data) is not None \
            and "<svg" in head.decode("utf-8", "ignore").lower():
        return "image/svg+xml"
    return None


def _artifact_bytes(item, role: str) -> tuple[str, bytes]:
    if not isinstance(item, dict) or set(item) - {"name", "data"} or not isinstance(item.get("data"), str):
        raise Invalid(f"{role} must be {{name, data}} with base64 data")
    name = check_artifact_name(item.get("name"), role)
    limit = MAX_PRED_BYTES if role == "pred" else MAX_ARTIFACT_BYTES
    if len(item["data"]) // 4 * 3 > limit + 3:
        raise Invalid(f"{role} {name} is larger than the {limit // (1024 * 1024)} MiB limit per file")
    try:
        data = base64.b64decode(item["data"], validate=True)
    except (binascii.Error, ValueError):
        raise Invalid(f"{role} {name}: data is not valid base64") from None
    if len(data) > limit:
        raise Invalid(f"{role} {name} is {len(data)} bytes; the limit is {limit} bytes per file")
    return name, data


def take_artifacts(body: dict) -> dict:
    """Pop `src`/`diff`/`fig`/`pred` off a `log` body and validate them.

    Returns `{"descriptors": [...], "blobs": {sha256: bytes}}`; descriptors
    are sorted by (role, name). `src` files are text or binary (binary ones
    are stored but never line-diffed); `fig` must be a PNG or SVG by content;
    `pred` must be a valid `.json` or `.npz` prediction snapshot (ticket 16).
    """
    from bench import machine, probes, probing

    raw = {role: body.pop(role) for role in ARTIFACT_ROLES if body.get(role) is not None}
    for role in ARTIFACT_ROLES:
        body.pop(role, None)
    items = []
    src = raw.get("src", [])
    if not isinstance(src, list):
        raise Invalid("src must be a list of {name, data}")
    if len(src) > MAX_SRC_FILES:
        raise Invalid(f"at most {MAX_SRC_FILES} --src files per log; got {len(src)}")
    items += [("src", item) for item in src]
    items += [(role, raw[role]) for role in ("diff", "fig", "pred", "machine") if role in raw]
    if "probe" in raw:
        raw_probes = raw["probe"]
        if isinstance(raw_probes, dict):
            raw_probes = [raw_probes]
        if not isinstance(raw_probes, list):
            raise Invalid("probe must be a list of {name, data}")
        if len(raw_probes) > probes.MAX_PROBE_FILES:
            raise Invalid(f"at most {probes.MAX_PROBE_FILES} --probe files per log; got {len(raw_probes)}")
        items += [("probe", item) for item in raw_probes]
    descriptors, blobs, total, seen = [], {}, 0, set()
    for role, item in items:
        name, data = _artifact_bytes(item, role)
        if (role, name) in seen:
            raise Invalid(f"two {role} files are both named {name!r}")
        seen.add((role, name))
        total += len(data)
        if total > MAX_ARTIFACTS_BYTES:
            raise Invalid(f"the artifacts of one log exceed {MAX_ARTIFACTS_BYTES} bytes in total")
        extra_desc: dict = {}
        if role == "fig":
            media_type = sniff_figure(data)
            if media_type is None:
                raise Invalid(f"fig {name} is not a PNG or SVG image")
        elif role == "pred":
            try:
                probing.parse_prediction_bytes(name, data)
            except ValueError as exc:
                raise Invalid(str(exc)) from None
            media_type = probing.pred_media_type(name, data)
        elif role == "machine":
            try:
                machine.parse_machine_bytes(name, data)
            except ValueError as exc:
                raise Invalid(str(exc)) from None
            media_type = "application/json"
        elif role == "probe":
            try:
                parsed_probe = probes.parse_probe_bytes(name, data)
            except ValueError as exc:
                raise Invalid(str(exc)) from None
            media_type = "application/json"
            extra_desc = {
                "probe_id": parsed_probe["probe_id"],
                "scope": parsed_probe["scope"],
                "fixture_digest": parsed_probe.get("fixture_digest"),
            }
        else:
            media_type = "text/plain" if projection.source_text(data) is not None else "application/octet-stream"
        digest = hashlib.sha256(data).hexdigest()
        blobs[digest] = data
        descriptors.append({"role": role, "name": name, "sha256": digest, "size": len(data),
                            "media_type": media_type, **extra_desc})
    descriptors.sort(key=lambda a: (ARTIFACT_ROLES.index(a["role"]), a["name"]))
    return {"descriptors": descriptors, "blobs": blobs}


def with_artifacts(request: dict, taken: dict) -> dict:
    """Add `take_artifacts`' descriptors to a normalized request. Only when
    there are some, so requests without artifacts hash exactly as before."""
    if taken["descriptors"]:
        request["artifacts"] = taken["descriptors"]
    return request


def artifact_dir_name(lane_id: str) -> str:
    """The `artifacts/<id>/` folder for a lane: the id percent-encoded, or a
    hash of it when that would be too long a file name. Blobs inside are named
    by sha256, so two ids that share a folder on a case-insensitive disk
    (`A`, `a`) can never overwrite each other's bytes."""
    encoded = quote(lane_id, safe="")
    if len(encoded) <= 150:
        return encoded
    return "%%" + hashlib.sha256(lane_id.encode("utf-8")).hexdigest()


# --- the store -------------------------------------------------------------


class Store:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.slabs_dir = self.home / "slabs"
        self.slabs_dir.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _lock(self, slug: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(slug, threading.Lock())

    def slab_dir(self, slug: str) -> Path:
        return self.slabs_dir / check_slug(slug)

    def slugs(self) -> list[str]:
        return sorted(
            p.name for p in self.slabs_dir.iterdir()
            if p.is_dir() and SLUG.match(p.name) and (p / "meta.json").exists()
        )

    def require(self, slug: str) -> Path:
        d = self.slab_dir(slug)
        if not (d / "meta.json").exists():
            raise SlabNotFound(f"no slab {slug!r}; run `bench open` first")
        return d

    # -- reads --------------------------------------------------------------

    def read(self, slug: str) -> dict:
        """Everything logged on one slab, as plain data for `bench.projection`."""
        d = self.require(slug)
        return {
            "meta": _read_json(d / "meta.json", {}),
            "seals": _read_jsonl(d / "seals.jsonl"),
            "lane_records": _read_jsonl(d / "lanes.jsonl"),
            "chapters": _read_jsonl(d / "chapters.jsonl"),
            "tickets": _read_jsonl(d / "tickets.jsonl"),
            "directives": _read_jsonl(d / "directives.jsonl"),
            "tiers": _read_json(d / "tiers.json", {"order": [UNSORTED], "family_tier": {}}),
        }

    # -- open ---------------------------------------------------------------

    def open_slab(self, request: dict) -> dict:
        """Create a slab, or attach to an existing one (whose meta is never rewritten).

        `request` is the output of `normalize_open`.
        Returns `{"created": bool}`.
        """
        slug = request["slug"]
        d = self.slab_dir(slug)
        with self._lock(slug):
            if (d / "meta.json").exists():
                # Ticket 02: re-opening with a changed Contract opens Seal s+1
                # on this same slab (meta.json is still never rewritten).
                manifest = request["manifest"]
                return {"created": False, "seal_opened": self._open_seal_locked(d, manifest) if manifest else None}
            d.mkdir(parents=True, exist_ok=True)
            manifest = request["manifest"]
            meta = {
                "schema": SCHEMA,
                "slug": slug,
                "dir": request["dir"],
                "created_at": _now(),
                "contract": {"manifest": manifest} if manifest else None,
                "direction": request["direction"],
                "epsilon": request["epsilon"],
                "budget": request["budget"],
                "guards": request["guards"],
                "tiers": request["tiers"],
                "column_map": None,
            }
            for name in ("seals.jsonl", "lanes.jsonl", "chapters.jsonl", "tickets.jsonl", "directives.jsonl"):
                (d / name).touch()
            _write_json_new(d / "tiers.json", {"order": request["tiers"] + [UNSORTED], "family_tier": {}})
            if manifest:
                _append_jsonl(d / "seals.jsonl", {
                    "seal": 1,
                    "hash": seal_hash(manifest),
                    "manifest": manifest,
                    "started_at_entry": 1,
                    "ts": _now(),
                })
            # meta.json last: its presence is what makes the slab exist.
            _write_json_new(d / "meta.json", meta)
            return {"created": True}

    # -- log ----------------------------------------------------------------

    def append_log(self, slug: str, request: dict, prepare=None, blobs: dict | None = None,
                   imported: dict | None = None) -> dict:
        """Append a lane (first log of an id) or an observation (any later log).

        `request` is the output of `normalize_log`. An identical retry is a
        no-op: it returns the records already written, with `idempotent: True`.

        Idempotency boundary (ticket 03): a request is a retry only when it
        canonically equals the lane's *latest* observation request. So an
        exact network retry appends nothing, while A, B, A appends three
        observations. Two genuinely separate runs that would send identical
        requests back to back must differ somewhere (e.g. `--meta seed=N`).
        A retry delayed past another observation on the same lane appends.

        Ticket 04: `blobs` maps sha256 -> bytes for `request["artifacts"]`
        (see `take_artifacts`). They are written, and Complexity derived, only
        when this log creates the lane; a re-log's snapshot is recorded in
        `ignored_lane_fields` instead (nothing is ever overwritten).

        Ticket 05: `imported` (`{key, source, line, root}`, from the import
        route only) replaces the retry rule above with the import key: a row
        whose key any Observation on this slab already carries is skipped
        (`idempotent: True`, `already_imported: True`), whatever the order of
        rows. `root` marks a lane created by a row whose parent cell held only
        a root sentinel (`declared_root: true`), so a declared root is never
        confused with unknown ancestry (no parents, no declaration).
        """
        d = self.require(slug)
        key = canonical_hash(request)
        with self._lock(slug):
            records = _read_jsonl(d / "lanes.jsonl")
            lane = next((r for r in records if r.get("type") == "lane" and r["id"] == request["id"]), None)
            observations = [r for r in records if r.get("type") == "observation" and r["lane_id"] == request["id"]]
            if imported is not None:  # ticket 05
                done = next((r for r in records if r.get("type") == "observation"
                             and (r.get("import") or {}).get("key") == imported["key"]), None)
                if done is not None:
                    owner = next(r for r in records if r.get("type") == "lane" and r["id"] == done["lane_id"])
                    return {"lane": owner, "observation": done, "idempotent": True, "already_imported": True,
                            "created": False, "ignored_lane_fields": done.get("ignored_lane_fields", {})}
            elif observations and observations[-1].get("request_hash") == key:
                return {"lane": lane, "observation": observations[-1], "idempotent": True,
                        "created": False, "ignored_lane_fields": observations[-1].get("ignored_lane_fields", {})}

            # Ticket 02: `prepare(d)` runs under the lock, only for a real
            # append, before the lane takes its Seal; it may open a Seal and
            # returns extra Observation fields (see `log_sealed`).
            extra = prepare(d) if prepare else {}
            # Ticket 10: `prepare` may return `_lane`, fields stamped on a new
            # lane's record (its verdict); ignored when the lane exists.
            lane_fields = extra.pop("_lane", None) or {}
            created = lane is None
            ts = _now()
            if created:
                seals = _read_jsonl(d / "seals.jsonl")
                lane = {
                    "type": "lane",
                    "id": request["id"],
                    "entry_index": 1 + sum(1 for r in records if r.get("type") == "lane"),
                    "parents": request["parents"],
                    "family": request["family"],
                    "claim": request["claim"],
                    "wave": request["wave"],
                    "complexity": request["complexity"],
                    "commit": request["commit"],
                    "seal": seals[-1]["seal"] if seals else None,
                    "ts": ts,
                }
                lane.update(self._snapshot_locked(d, request, blobs or {}, records))  # ticket 04
                if imported is not None and imported.get("root"):
                    lane["declared_root"] = True  # ticket 05
                lane.update(lane_fields)  # ticket 10
                _append_jsonl(d / "lanes.jsonl", lane)
            obs = {
                "type": "observation",
                "lane_id": request["id"],
                "obs_index": len(observations) + 1,
                "kind": request["kind"],
                "score": request["score"],
                "slices": request["slices"],
                "guards": request["guards"],
                "meta": request["meta"],
                "request_hash": key,
                "ts": ts,
            }
            ignored = {} if created else ignored_lane_fields(lane, request)
            if ignored:
                obs["ignored_lane_fields"] = ignored
            obs.update(extra)
            if imported is not None:  # ticket 05
                obs["import"] = {"key": imported["key"], "source": imported.get("source"),
                                 "line": imported.get("line")}
            _append_jsonl(d / "lanes.jsonl", obs)
            return {"lane": lane, "observation": obs, "idempotent": False, "created": created,
                    "ignored_lane_fields": ignored}

    # -- 02: Seals ------------------------------------------------------------

    def current_seal(self, slug: str) -> dict | None:
        """The active Seal record (the latest opened), or None if unsealed."""
        seals = _read_jsonl(self.require(slug) / "seals.jsonl")
        return seals[-1] if seals else None

    def _open_seal_locked(self, d: Path, manifest: list[dict]) -> dict | None:
        """Open Seal s+1 when `manifest` hashes differently from the active
        Seal (or Seal 1 on an unsealed slab), starting at the next
        `entry_index`. Same hash: nothing opens, returns None. Only the latest
        Seal counts, so A -> B -> A opens Seal 3. Caller holds the slab lock."""
        seals = _read_jsonl(d / "seals.jsonl")
        digest = seal_hash(manifest)
        if seals and seals[-1]["hash"] == digest:
            return None
        lanes = sum(1 for r in _read_jsonl(d / "lanes.jsonl") if r.get("type") == "lane")
        previous = seals[-1] if seals else None
        record = {
            "seal": previous["seal"] + 1 if previous else 1,
            "hash": digest,
            "manifest": [{"path": m["path"], "sha256": m["sha256"], "size": m.get("size")} for m in manifest],
            "started_at_entry": lanes + 1,
            "changed": manifest_changes(previous["manifest"] if previous else [], manifest),
            "ts": _now(),
        }
        _append_jsonl(d / "seals.jsonl", record)
        return record

    def log_sealed(self, slug: str, request: dict, check: dict, blobs: dict | None = None,
                   imported: dict | None = None, judge=None) -> dict:
        """`append_log` plus SPEC rule 1, atomically under the slab lock.

        `check` is `take_seal_check`'s output. With `re_seal`, changed hashes
        open Seal s+1 first, so the lane lands under it. Without, hashes that
        differ from the active Seal still append (audit honesty) but every
        Observation records the Seal it was logged under (`seal`) and, when the
        Contract had drifted, `stale_seal: {seal, seal_hash, changed, missing}`
        (else null). Identical retries stay no-ops and do no seal work.
        Returns `append_log`'s result plus `seal_opened` and `stale_seal`.

        Ticket 10: `judge(d, stale_seal, seal)` (see `bench.steering`) runs
        next, still under the lock and after any re-seal, and returns extra
        Observation fields plus `_lane` (the verdict stamped on a new lane).
        """
        outcome = {"seal_opened": None, "stale_seal": None}

        def prepare(d: Path) -> dict:
            contract = check.get("contract")
            if contract is not None and check.get("re_seal"):
                outcome["seal_opened"] = self._open_seal_locked(d, contract)
            seals = _read_jsonl(d / "seals.jsonl")
            active = seals[-1] if seals else None
            if contract is not None and active is not None:
                outcome["stale_seal"] = seal_drift(active, contract)
            fields = {"seal": active["seal"] if active else None, "stale_seal": outcome["stale_seal"]}
            if judge is not None:  # ticket 10
                fields.update(judge(d, outcome["stale_seal"], fields["seal"]))
            return fields

        result = self.append_log(slug, request, prepare=prepare, blobs=blobs, imported=imported)
        if result["idempotent"]:
            outcome["stale_seal"] = result["observation"].get("stale_seal")
        result.update(outcome)
        return result

    # -- 04: artifacts ----------------------------------------------------------

    def _snapshot_locked(self, d: Path, request: dict, blobs: dict, records: list[dict]) -> dict:
        """Write a new lane's artifact bytes and derive its Complexity (SPEC
        rule 7). Returns the extra lane-record fields (none without artifacts).

        Blobs land (tmp + rename) before the lane record that names them.
        `derived_complexity` is computed once, here, from the lane's snapshot
        and its primary parent's snapshot as stored at this moment, and only
        when `--complexity` was omitted and `--src` bytes exist. A primary
        parent logged later than its child leaves `diff_lines` null
        (`diff_basis.status == "parent_not_logged"`), as it was at log time.
        """
        descriptors = request.get("artifacts") or []
        if not descriptors:
            return {}
        folder = d / "artifacts" / artifact_dir_name(request["id"])
        folder.mkdir(parents=True, exist_ok=True)
        for desc in descriptors:
            dest_dir = (folder / desc["role"]) if desc["role"] in ("pred", "machine", "probe") else folder
            dest_dir.mkdir(parents=True, exist_ok=True)
            target = dest_dir / desc["sha256"]
            if target.exists() and target.stat().st_size == desc["size"]:
                continue
            tmp = dest_dir / (desc["sha256"] + ".tmp")
            with open(tmp, "wb") as fh:
                fh.write(blobs[desc["sha256"]])
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        fields = {"artifacts": descriptors}
        sources = {a["name"]: blobs[a["sha256"]] for a in descriptors if a["role"] == "src"}
        if sources and request.get("complexity") is None:
            by_id = {r["id"]: r for r in records if r.get("type") == "lane"}
            basis = projection.primary_parent_basis(request.get("parents") or [], by_id)
            parent_sources = self._sources_of(d, by_id[basis["parent"]]) if basis["status"] == "ok" else None
            fields["derived_complexity"] = projection.derive_complexity(sources, parent_sources, basis)
        return fields

    def _blob(self, d: Path, lane_id: str, desc: dict) -> bytes:
        base = d / "artifacts" / artifact_dir_name(lane_id)
        role = desc.get("role")
        path = (base / role / desc["sha256"]) if role in ("pred", "machine", "probe") else (base / desc["sha256"])
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != desc["sha256"]:
            raise RuntimeError(f"artifact {desc['role']}/{desc['name']} of lane {lane_id} is corrupt")
        return data

    def _sources_of(self, d: Path, lane_record: dict) -> dict | None:
        src = [a for a in lane_record.get("artifacts") or [] if a["role"] == "src"]
        if not src:
            return None
        return {a["name"]: self._blob(d, lane_record["id"], a) for a in src}

    def lane_record(self, slug: str, lane_id: str) -> dict | None:
        """One lane's creation record (with its artifact descriptors), or None."""
        d = self.require(slug)
        return next((r for r in _read_jsonl(d / "lanes.jsonl")
                     if r.get("type") == "lane" and r.get("id") == lane_id), None)

    def artifact(self, slug: str, lane_id: str, path: str) -> tuple[dict, bytes] | None:
        """One snapshotted file by its `<role>/<name>` path, or None. The
        path is looked up in the lane's descriptors, never used as a file path."""
        lane = self.lane_record(slug, lane_id)
        role, _, name = path.partition("/")
        desc = next((a for a in (lane or {}).get("artifacts") or []
                     if a["role"] == role and a["name"] == name), None)
        if desc is None:
            return None
        return desc, self._blob(self.require(slug), lane_id, desc)

    def sources(self, slug: str, lane_id: str) -> dict | None:
        """A lane's `--src` snapshot as `{name: bytes}`; None if it has none."""
        lane = self.lane_record(slug, lane_id)
        return self._sources_of(self.require(slug), lane) if lane else None

    # -- 05: the saved import column map ------------------------------------------

    def column_map(self, slug: str) -> dict | None:
        return _read_json(self.require(slug) / "meta.json", {}).get("column_map")

    def save_column_map(self, slug: str, column_map: dict) -> dict:
        """Save the import column map on the Slab (`meta.json` `column_map`).

        The one write that touches `meta.json` after creation: atomically,
        under the slab lock, changing only `column_map` (the map in use is a
        setting, not a logged record; nothing logged is rewritten).
        `column_map` is the output of `bench.importer.normalize_column_map`.
        """
        d = self.require(slug)
        with self._lock(slug):
            meta = _read_json(d / "meta.json", {})
            meta["column_map"] = column_map
            _write_json_new(d / "meta.json", meta)
        return column_map

    # -- 06: the user's Tier layout ------------------------------------------------

    def update_tiers(self, slug: str, op: dict, expect_rev: int | None = None) -> dict:
        """Apply one Tier edit (`bench.tiers.apply_op`) to `tiers.json`.

        Read, edit and write happen under the slab lock, and the write is
        atomic (tmp + rename), so two edits never interleave and a crash
        leaves the old layout or the new one. Display only: no lane record is
        read for anything but its `family` and nothing logged is touched.
        With `expect_rev`, a layout that moved on since the caller read it is
        left alone. Returns `{"layout", "conflict": bool}`; raises `Invalid`.
        """
        from bench import tiers as tiers_mod

        d = self.require(slug)
        with self._lock(slug):
            layout = tiers_mod.normalize(_read_json(d / "tiers.json", {}))
            if expect_rev is not None and expect_rev != layout["rev"]:
                return {"layout": layout, "conflict": True}
            logged = {r.get("family") for r in _read_jsonl(d / "lanes.jsonl")
                      if r.get("type") == "lane" and r.get("family") is not None}
            try:
                layout = tiers_mod.apply_op(layout, op, logged)
            except tiers_mod.TierError as exc:
                raise Invalid(str(exc)) from None
            _write_json_new(d / "tiers.json", layout)
        return {"layout": layout, "conflict": False}

    # -- 07: Chapters -----------------------------------------------------------------

    def append_chapter(self, slug: str, request: dict) -> dict:
        """Append one agent Chapter to `chapters.jsonl` (see `bench.chapters`).

        `request` is `chapters.normalize_chapter`'s output. `at_entry` (the
        first entry the Chapter heads: lane count + 1) is read under the slab
        lock, so it is exact even while lanes land in parallel. An exact
        retry of the latest Chapter appends nothing. Returns
        `{"chapter": record, "idempotent": bool}`.
        """
        d = self.require(slug)
        key = canonical_hash(request)
        with self._lock(slug):
            chapters = _read_jsonl(d / "chapters.jsonl")
            if chapters and chapters[-1].get("request_hash") == key:
                return {"chapter": chapters[-1], "idempotent": True}
            entries = sum(1 for r in _read_jsonl(d / "lanes.jsonl") if r.get("type") == "lane")
            record = {
                "type": "chapter",
                "chapter": len(chapters) + 1,
                "title": request["title"],
                "summary": request["summary"],
                "wave": request["wave"],
                "at_entry": entries + 1,
                "entry_count": entries,
                "request_hash": key,
                "ts": _now(),
            }
            _append_jsonl(d / "chapters.jsonl", record)
        return {"chapter": record, "idempotent": False}
