"""The Contract, as plain data: manifest entries, Seal hashes, guard thresholds.

Pure helpers shared by the CLI (which reads contract files and hashes their
bytes) and the daemon (which validates what arrives and never opens a project
file itself).
"""

from __future__ import annotations

import hashlib
import json
import math
import re

DIRECTIONS = ("max", "min")

#: Longest operators first, so `>=` is never read as `>` followed by `=1`.
GUARD_OPS = (">=", "<=", "==", "!=", ">", "<")

_GUARD_SPEC = re.compile(r"^\s*([A-Za-z0-9_.:-]+)\s*(>=|<=|==|!=|>|<)\s*(\S+)\s*$")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_entry(path: str, data: bytes) -> dict:
    """One Contract file, as the CLI ships it: where it is and what it hashes to."""
    return {"path": path, "sha256": sha256_hex(data), "size": len(data)}


def seal_hash(manifest: list[dict]) -> str:
    """The Seal fingerprint: SHA-256 over the sorted (path, sha256) pairs.

    Order-independent, so `bench open a b` and `bench open b a` seal alike.
    """
    pairs = sorted((m["path"], m["sha256"]) for m in manifest)
    return sha256_hex(json.dumps(pairs, separators=(",", ":")).encode("utf-8"))


def parse_scalar(text: str):
    """A `k=v` value as typed on the command line: bool, number, or string."""
    lowered = text.strip().lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    try:
        number = float(text)
    except ValueError:
        return text
    if not math.isfinite(number):
        return text
    return int(number) if number.is_integer() and re.fullmatch(r"[+-]?\d+", text.strip()) else number


def parse_guard_specs(specs: list[str]) -> list[dict]:
    """`["partial_r>=0.15,leak==true"]` -> `[{"name", "op", "value"}, ...]`.

    Raises ValueError naming the spec it could not read.
    """
    guards = []
    for spec in specs:
        for part in spec.split(","):
            if not part.strip():
                continue
            match = _GUARD_SPEC.match(part)
            if not match:
                raise ValueError(f"cannot read guard {part.strip()!r}; expected e.g. partial_r>=0.15")
            name, op, raw = match.groups()
            guards.append({"name": name, "op": op, "value": parse_scalar(raw)})
    return guards


# --- 02: Seals over time --------------------------------------------------
#
# Pure comparisons behind SPEC verification rule 1 ("Seal check"). The CLI
# re-hashes the active Seal's manifest files on every `bench log` and ships
# `[{path, sha256 | None}]` (None: the file is gone); the daemon compares here.
# Paths are the absolute paths sealed at `bench open`, kept on purpose: `log`
# can re-hash them from any cwd, and a moved project (the files are no longer
# where they were sealed) reads as drift until `bench open` re-seals it.


def manifest_changes(old: list[dict], new: list[dict]) -> list[str]:
    """Paths added, removed or whose bytes changed between two manifests."""
    before = {m["path"]: m["sha256"] for m in old or []}
    after = {m["path"]: m["sha256"] for m in new or []}
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


def seal_drift(seal: dict, supplied: list[dict]) -> dict | None:
    """How the files the CLI just hashed differ from `seal`'s manifest.

    `None` when every sealed file is present and byte-identical (files the CLI
    sent that the Seal never listed are not part of the Contract and are
    ignored). Otherwise `{"seal", "seal_hash", "changed": [paths], "missing": [paths]}`.
    """
    got = {e["path"]: e.get("sha256") for e in supplied}
    changed, missing = [], []
    for entry in seal.get("manifest") or []:
        current = got.get(entry["path"])
        if current is None:
            missing.append(entry["path"])
        elif current != entry["sha256"]:
            changed.append(entry["path"])
    if not changed and not missing:
        return None
    return {"seal": seal["seal"], "seal_hash": seal["hash"], "changed": sorted(changed), "missing": sorted(missing)}
