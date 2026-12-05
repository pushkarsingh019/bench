"""Import / Tail (ticket 05): map an existing CSV or JSONL ledger into a Slab.

Pure, apart from `Follower`, which only reads the one file the user named.
The CLI uses this module (the CLI carries bytes; the daemon never opens a
project file), and the daemon uses `normalize_column_map` to validate the map
it saves on the Slab (`meta.json` `column_map`).

The pieces, in the order a row passes through them:

* `RowReader` turns bytes into raw rows `{line, fields, error}`. It consumes
  only complete (newline-terminated) records, so it serves both `bench import`
  (feed everything, then `finish()`) and `bench tail` (feed what was appended).
* `row_key` fingerprints a raw row's cells. It is the import key: the daemon
  records it on the Observation and skips any row whose key a slab already
  holds, so re-importing a file (in any order, or a ledger that repeats rows
  of one already imported) appends nothing. It hashes the cells, not the
  mapped request, so it does not move when the column map or the log fields
  change.
* `map_row` applies the column map, giving a `log` request plus `root` (the
  parent cell held only a root sentinel: a declared root), or raises
  `RowError` with the reason the row is skipped.
* `Batcher` runs both over a stream of raw rows and accounts for every one:
  sent to the daemon, or skipped locally (`invalid`, `duplicate_row`).

Ancestry (never conflated): a parent cell holding only a root token (default
`root`) means a declared root, sent as `root: true` with no parents; an empty
parent cell (or an unmapped parent column) means the ancestry is unknown: no
parents and no root declaration, i.e. an orphan; a parent id the slab has
never seen is kept as a declared parent, and stays visible as unknown.
"""

from __future__ import annotations

import csv
import fnmatch
import hashlib
import io
import json
import math
import os
import re
from pathlib import Path

from bench.contract import parse_scalar
from bench.store import Invalid

FORMATS = ("csv", "jsonl")

#: Single-column roles of the column map, in flag order.
COLUMN_ROLES = ("id", "score", "parent", "family", "wave", "claim", "complexity")
DEFAULT_ROOT_TOKENS = ("root",)
DEFAULT_PARENT_SEPARATORS = ";|,"

#: Cells read as "not measured" in numeric roles (empty, or how pandas and
#: friends write a missing value). Never read as 0.
MISSING = {"", "nan", "na", "n/a", "none", "null"}


class RowError(ValueError):
    """This row is skipped; the message is the stated reason."""


# --- the column map ----------------------------------------------------------


def _column(value, role: str):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise Invalid(f"column map: {role} must be a column name")
    return value.strip()


def _names(value, role: str) -> list[str]:
    """A list of names; each item may itself be comma-separated."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise Invalid(f"column map: {role} must be a list of names")
    out = [part.strip() for v in value for part in v.split(",") if part.strip()]
    return list(dict.fromkeys(out))


def normalize_column_map(body: dict) -> dict:
    """The canonical column map (the shape saved on the Slab).

    `{id, score, parent, family, wave, claim, complexity}`: column names (only
    `id` is required). `slices`: glob patterns (`bio_m*`), stored as given.
    `guards`: column names. `root_tokens`: parent-cell values meaning "declared
    root" (default `["root"]`). `parent_separators`: characters that split a
    parent cell holding several parents (default `;|,`).
    """
    if not isinstance(body, dict):
        raise Invalid("column map must be an object")
    known = set(COLUMN_ROLES) | {"slices", "guards", "root_tokens", "parent_separators"}
    unknown = set(body) - known
    if unknown:
        raise Invalid(f"column map: unknown field(s): {', '.join(sorted(unknown))}")
    out = {role: _column(body.get(role), role) for role in COLUMN_ROLES}
    if out["id"] is None:
        raise Invalid("column map needs an id column (--id COL)")
    out["slices"] = _names(body.get("slices"), "slices")
    out["guards"] = _names(body.get("guards"), "guards")
    roots = body.get("root_tokens")
    out["root_tokens"] = _names(roots, "root_tokens") if roots is not None else list(DEFAULT_ROOT_TOKENS)
    seps = body.get("parent_separators")
    if seps is None:
        seps = DEFAULT_PARENT_SEPARATORS
    if not isinstance(seps, str):
        raise Invalid("column map: parent_separators must be a string of characters")
    out["parent_separators"] = seps
    return out


def map_columns(cmap: dict) -> set[str]:
    """Columns a map names directly (slices are patterns, matched per row)."""
    return {cmap[role] for role in COLUMN_ROLES if cmap.get(role)} | set(cmap["guards"])


def check_columns(cmap: dict, columns: list[str]) -> list[str]:
    """Problems with a map against a file's columns (a CSV header, or every key
    the JSONL rows use). Empty means every mapped column exists."""
    have = set(columns)
    problems = [f"column {name!r} is not in the file" for name in sorted(map_columns(cmap)) if name not in have]
    for pattern in cmap["slices"]:
        if not any(fnmatch.fnmatchcase(c, pattern) for c in columns):
            problems.append(f"slice pattern {pattern!r} matches no column")
    return problems


# --- reading rows --------------------------------------------------------------


def detect_format(path: str | Path, explicit: str | None = None) -> str:
    if explicit:
        if explicit not in FORMATS:
            raise ValueError(f"format must be csv or jsonl; got {explicit!r}")
        return explicit
    suffix = Path(path).suffix.lower()
    return "jsonl" if suffix in (".jsonl", ".ndjson", ".json") else "csv"


def flatten(obj: dict, prefix: str = "") -> dict:
    """Nested JSON objects become dotted columns (`{"m": {"a": 1}}` -> `m.a`)."""
    out = {}
    for key, value in obj.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            out.update(flatten(value, name + "."))
        else:
            out[name] = value
    return out


class RowReader:
    """Bytes in, raw rows out: `{"line": n, "fields": {...} | None, "error": str | None}`.

    Only complete records are returned: a CSV record or JSONL line ends at a
    newline (a quoted CSV cell may span lines). A partial last line is held
    back until its newline arrives, or until `finish()` (end of an imported
    file). `line` is the file line the record starts on (the header is line 1).
    `header` is the CSV header once read.
    """

    def __init__(self, fmt: str):
        if fmt not in FORMATS:
            raise ValueError(f"format must be csv or jsonl; got {fmt!r}")
        self.fmt = fmt
        self.header: list[str] | None = None
        self._buffer = b""
        self._pending: list[str] = []  # lines of a CSV record still inside quotes
        self._pending_start = 0
        self._line = 0  # physical lines consumed so far

    def feed(self, data: bytes) -> list[dict]:
        self._buffer += data
        rows = []
        while True:
            cut = self._buffer.find(b"\n")
            if cut < 0:
                return rows
            raw, self._buffer = self._buffer[:cut + 1], self._buffer[cut + 1:]
            rows.extend(self._line_in(raw))

    def finish(self) -> list[dict]:
        """End of file: a last line without a newline is complete after all."""
        rows = []
        if self._buffer:
            raw, self._buffer = self._buffer, b""
            rows.extend(self._line_in(raw))
        if self._pending:
            start, self._pending = self._pending_start, []
            rows.append({"line": start, "fields": None, "error": "unterminated quoted CSV cell at end of file"})
        return rows

    def _line_in(self, raw: bytes) -> list[dict]:
        self._line += 1
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return [{"line": self._line, "fields": None, "error": "line is not valid UTF-8"}]
        if self._line == 1:
            text = text.lstrip("﻿")
        return self._jsonl(text) if self.fmt == "jsonl" else self._csv(text)

    def _jsonl(self, text: str) -> list[dict]:
        if not text.strip():
            return []
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            return [{"line": self._line, "fields": None, "error": f"not valid JSON ({exc.msg})"}]
        if not isinstance(obj, dict):
            return [{"line": self._line, "fields": None, "error": "a JSONL row must be a JSON object"}]
        return [{"line": self._line, "fields": flatten(obj), "error": None}]

    def _csv(self, text: str) -> list[dict]:
        if not self._pending:
            if not text.strip():
                return []  # blank lines are not rows
            self._pending_start = self._line
        self._pending.append(text)
        record = "".join(self._pending)
        if record.count('"') % 2:
            return []  # still inside a quoted cell: wait for the rest
        self._pending = []
        start = self._pending_start
        try:
            cells = next(csv.reader(io.StringIO(record)), [])
        except csv.Error as exc:
            return [{"line": start, "fields": None, "error": f"unreadable CSV ({exc})"}]
        if self.header is None:
            self.header = cells
            return []
        if len(cells) != len(self.header):
            return [{"line": start, "fields": None,
                     "error": f"row has {len(cells)} cells but the header has {len(self.header)}"}]
        return [{"line": start, "fields": dict(zip(self.header, cells)), "error": None}]


# --- one row -> one log request -----------------------------------------------


def row_key(fields: dict) -> str:
    """The import key: a fingerprint of the row's cells, independent of the
    column map and of column order."""
    blob = json.dumps(fields, sort_keys=True, separators=(",", ":"), default=str, allow_nan=True)
    return hashlib.sha256(("bench-import-v1\n" + blob).encode("utf-8")).hexdigest()


def _missing(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return isinstance(value, str) and value.strip().lower() in MISSING


def parse_number(value, what: str):
    """A numeric cell -> float/int, or None when missing. Raises RowError."""
    if _missing(value):
        return None
    if isinstance(value, bool):
        raise RowError(f"{what} {value!r} is not a number")
    if isinstance(value, (int, float)):
        number = value
    else:
        try:
            number = float(str(value).strip())
        except ValueError:
            raise RowError(f"{what} {value!r} is not a number") from None
    if not math.isfinite(number):
        raise RowError(f"{what} {value!r} is not a finite number")
    return number


def parse_guard(value, what: str):
    """A guard cell: a bool (`True`/`False`, any case) or a number; None when missing."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    try:
        return parse_number(value, what)
    except RowError:
        raise RowError(f"{what} {value!r} is neither a number nor true/false") from None


def parse_wave(value):
    number = parse_number(value, "wave")
    if number is None:
        return None
    if float(number) != int(number):
        raise RowError(f"wave {value!r} is not a whole number")
    return int(number)


def _text(value) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    return str(value).strip()


def parse_parents(value, cmap: dict) -> tuple[list[str], bool]:
    """A parent cell -> (declared parent ids, declared root?).

    Only root tokens -> ([], True). Empty -> ([], False): unknown ancestry.
    Root tokens beside real ids are dropped; the real ids are the parents.
    """
    if isinstance(value, list):
        items = [str(v).strip() for v in value if v is not None]
    elif value is None or (isinstance(value, str) and not value.strip()):
        items = []
    else:
        seps = cmap["parent_separators"]
        text = str(value)
        items = re.split("[" + re.escape(seps) + "]", text) if seps else [text]
        items = [i.strip() for i in items]
    items = [i for i in items if i]
    if not items:
        return [], False
    roots = set(cmap["root_tokens"])
    parents = list(dict.fromkeys(i for i in items if i not in roots))
    return parents, not parents


def _meta_value(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    if isinstance(value, bool) or (isinstance(value, (int, float)) and math.isfinite(value)):
        return value
    if isinstance(value, float):
        return str(value)
    return parse_scalar(str(value))


def map_row(fields: dict, cmap: dict) -> dict:
    """One raw row -> `{"request": <log request>, "root": bool}`; raises RowError.

    Unmapped columns go into the Observation's `meta`, parsed as scalars, so
    nothing in the ledger is dropped. Bench never judges `meta` (an agent's own
    verdict column lands there and only there).
    """
    def cell(role):
        column = cmap.get(role)
        return fields.get(column) if column else None

    lane_id = _text(cell("id"))
    if not lane_id:
        raise RowError(f"empty id (column {cmap['id']!r})")
    request: dict = {"id": lane_id}
    score = parse_number(cell("score"), "score")
    if score is not None:
        request["score"] = score
    parents, root = parse_parents(cell("parent"), cmap) if cmap.get("parent") else ([], False)
    if parents:
        request["parents"] = parents
    family = _text(cell("family"))
    if family:
        request["family"] = family
    wave = parse_wave(cell("wave"))
    if wave is not None:
        request["wave"] = wave
    claim = _text(cell("claim"))
    if claim:
        request["claim"] = " ".join(claim.split())  # a claim is one line
    complexity = parse_number(cell("complexity"), "complexity")
    if complexity is not None:
        request["complexity"] = complexity

    used = map_columns(cmap)
    slices = {}
    for column, value in fields.items():
        if column in (cmap["score"], cmap["id"]) or not any(fnmatch.fnmatchcase(column, p) for p in cmap["slices"]):
            continue
        used.add(column)
        number = parse_number(value, f"slice {column}")
        if number is not None:
            slices[column] = number
    if slices:
        request["slices"] = slices
    guards = {}
    for column in cmap["guards"]:
        value = parse_guard(fields.get(column), f"guard {column}")
        if value is not None:
            guards[column] = value
    if guards:
        request["guards"] = guards
    meta = {}
    for column, value in fields.items():
        if column in used or column == "" or _missing(value):
            continue
        meta[column] = _meta_value(value)
    if meta:
        request["meta"] = meta
    return {"request": request, "root": root}


# --- accounting for a stream of rows -------------------------------------------


class Batcher:
    """Turns raw rows into daemon-ready rows, accounting for every one.

    `take(raw_rows)` returns `(to_send, local)`: rows for the import route
    (`{line, key, root, request}`) and rows already settled here (`{line,
    outcome, reason}`, outcome `invalid` or `duplicate_row`). A row identical
    to an earlier row of the same file (same key) is a `duplicate_row`; the
    daemon would skip it anyway, this just names the earlier line.
    """

    def __init__(self, cmap: dict):
        self.cmap = cmap
        self.seen: dict[str, int] = {}

    def take(self, raw_rows: list[dict]) -> tuple[list[dict], list[dict]]:
        to_send, local = [], []
        for raw in raw_rows:
            line = raw["line"]
            if raw.get("error"):
                local.append({"line": line, "outcome": "invalid", "reason": raw["error"]})
                continue
            key = row_key(raw["fields"])
            if key in self.seen:
                local.append({"line": line, "outcome": "duplicate_row",
                              "reason": f"identical to line {self.seen[key]}"})
                continue
            try:
                mapped = map_row(raw["fields"], self.cmap)
            except RowError as exc:
                local.append({"line": line, "outcome": "invalid", "reason": str(exc)})
                continue
            self.seen[key] = line
            to_send.append({"line": line, "key": key, "root": mapped["root"], "request": mapped["request"]})
        return to_send, local


def tally(results: list[dict]) -> dict:
    """Outcome counts. `lane` + `observation` + `already_imported` +
    `duplicate_row` + `invalid` == rows read."""
    counts = {"lane": 0, "observation": 0, "already_imported": 0, "duplicate_row": 0, "invalid": 0}
    for r in results:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    return counts


# --- following a growing file (bench tail) -------------------------------------


class Follower:
    """Watches one file and returns the complete rows appended since the last poll.

    * The file does not exist yet: `poll()` returns nothing until it appears.
    * It was truncated (smaller than what was read) or replaced (a new inode,
      e.g. log rotation): reading restarts from byte 0 with a fresh header.
      Rows the slab already holds are then skipped by their import key; bytes
      appended to a rotated-away file after its last poll are not read.
    * It disappears: the follower waits for it to come back.
    """

    def __init__(self, path: Path, fmt: str):
        self.path = Path(path)
        self.fmt = fmt
        self.reader = RowReader(fmt)
        self._inode = None
        self._offset = 0

    def poll(self, max_bytes: int = 4 << 20) -> tuple[list[dict], str | None]:
        """`(rows, event)`; event is None, `appeared`, `truncated` or `replaced`."""
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return [], None
        event = None
        if self._inode is None:
            event = "appeared"
        elif st.st_ino != self._inode:
            event = "replaced"
        elif st.st_size < self._offset:
            event = "truncated"
        if event:
            self._inode, self._offset = st.st_ino, 0
            self.reader = RowReader(self.fmt)
        if st.st_size <= self._offset:
            return [], event
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self._offset)
                data = fh.read(min(st.st_size - self._offset, max_bytes))
        except FileNotFoundError:
            return [], event
        self._offset += len(data)
        return self.reader.feed(data), event
