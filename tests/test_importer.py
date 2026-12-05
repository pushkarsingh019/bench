"""Ticket 05 — pure row mapping for `bench import` / `bench tail`.

`bench.importer` as plain functions: bytes -> raw rows -> mapped `log`
requests, with every row accounted for. No server here (seam 1 drives the
real thing in `tests/test_api.py`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from bench.importer import (
    Batcher,
    Follower,
    RowError,
    RowReader,
    check_columns,
    detect_format,
    map_row,
    normalize_column_map,
    row_key,
    tally,
)
from bench.store import Invalid

FIXTURES = Path(__file__).resolve().parent / "fixtures"
VMHVL_63 = FIXTURES / "vmhvl_heldout_63.csv"
VMHVL_351 = FIXTURES / "vmhvl_heldout_max_351.csv"
VMHVL_MAP = {"id": "candidate", "score": "bio_signed_r_6", "parent": "parent", "family": "track",
             "wave": "round", "claim": "notes", "slices": ["bio_m*"], "guards": ["partial_r_bio_6,leak_gate_pass"]}


def cmap(**overrides):
    return normalize_column_map({"id": "id", "score": "score", "parent": "parent", **overrides})


def read_all(data: bytes, fmt: str = "csv"):
    reader = RowReader(fmt)
    return reader.feed(data) + reader.finish(), reader


# --- the column map --------------------------------------------------------------


def test_a_column_map_normalises_names_lists_and_defaults():
    m = normalize_column_map({"id": " candidate ", "slices": ["bio_m*", "x*,y*"], "guards": "a, b"})

    assert m["id"] == "candidate"
    assert m["score"] is None and m["parent"] is None
    assert m["slices"] == ["bio_m*", "x*", "y*"]  # patterns stored as given, not expanded
    assert m["guards"] == ["a", "b"]
    assert m["root_tokens"] == ["root"]
    assert m["parent_separators"] == ";|,"


@pytest.mark.parametrize("body, needle", [
    ({}, "id column"),
    ({"id": ""}, "id must be a column name"),
    ({"id": "a", "surprise": "x"}, "unknown field"),
    ({"id": "a", "guards": [1]}, "guards"),
    ({"id": "a", "parent_separators": 5}, "parent_separators"),
])
def test_a_malformed_column_map_is_refused(body, needle):
    with pytest.raises(Invalid, match=needle):
        normalize_column_map(body)


def test_check_columns_names_missing_columns_and_dead_slice_patterns():
    m = cmap(family="track", slices=["bio_*", "zz*"], guards=["leak"])

    problems = check_columns(m, ["id", "score", "parent", "bio_a", "leak"])

    assert problems == ["column 'track' is not in the file", "slice pattern 'zz*' matches no column"]
    assert check_columns(m, ["id", "score", "parent", "track", "bio_a", "zz1", "leak"]) == []


def test_format_comes_from_the_extension_unless_given():
    assert detect_format("LEDGER.csv") == "csv"
    assert detect_format("runs.jsonl") == "jsonl"
    assert detect_format("runs.ndjson") == "jsonl"
    assert detect_format("runs.log", "jsonl") == "jsonl"


# --- reading rows ------------------------------------------------------------------


def test_csv_rows_carry_their_file_line_and_a_partial_last_line_waits():
    reader = RowReader("csv")

    first = reader.feed(b"id,score\na,1\nb,2\nc,")

    assert [(r["line"], r["fields"]) for r in first] == [(2, {"id": "a", "score": "1"}), (3, {"id": "b", "score": "2"})]
    assert reader.feed(b"3") == []  # still no newline
    assert [r["fields"] for r in reader.feed(b"\n")] == [{"id": "c", "score": "3"}]


def test_finish_completes_a_last_line_without_a_newline():
    rows, _ = read_all(b"id,score\na,1\nb,2")

    assert [r["fields"]["id"] for r in rows] == ["a", "b"]


def test_csv_handles_bom_crlf_blank_lines_and_quoted_cells_spanning_lines():
    data = '﻿id,claim\r\na,"two\r\nlines, one cell"\r\n\r\nb,"say ""hi"""\r\n'.encode("utf-8")

    rows, reader = read_all(data)

    assert reader.header == ["id", "claim"]
    assert [(r["line"], r["fields"]) for r in rows] == [
        (2, {"id": "a", "claim": "two\r\nlines, one cell"}),
        (5, {"id": "b", "claim": 'say "hi"'}),
    ]


def test_a_row_with_the_wrong_number_of_cells_is_an_error_row_not_a_guess():
    rows, _ = read_all(b"id,score\na,1,extra\nb\n")

    assert [r["error"] for r in rows] == ["row has 3 cells but the header has 2",
                                          "row has 1 cells but the header has 2"]


def test_jsonl_rows_flatten_nested_objects_and_report_bad_lines():
    data = b'{"id": "a", "m": {"x": 1, "y": {"z": 2}}}\n\nnot json\n[1]\n{"id": "b"}\n'

    rows, _ = read_all(data, "jsonl")

    assert rows[0] == {"line": 1, "fields": {"id": "a", "m.x": 1, "m.y.z": 2}, "error": None}
    assert rows[1]["line"] == 3 and rows[1]["error"].startswith("not valid JSON")
    assert rows[2]["error"] == "a JSONL row must be a JSON object"
    assert rows[3]["fields"] == {"id": "b"}


# --- mapping one row -----------------------------------------------------------------


def test_a_row_maps_every_role_and_keeps_unmapped_columns_as_meta():
    m = cmap(family="track", wave="round", claim="notes", complexity="cx", slices=["bio_*"], guards=["leak,pr"])
    fields = {"id": "F1", "score": "0.5", "parent": "B0", "track": "Track1", "round": "3.0",
              "notes": "two\nlines", "cx": "12", "bio_a": "0.1", "bio_b": "", "leak": "False", "pr": "0.2",
              "verdict": "promote", "uses_test_annot": "True", "n": "7"}

    mapped = map_row(fields, m)

    assert mapped["root"] is False
    assert mapped["request"] == {
        "id": "F1", "score": 0.5, "parents": ["B0"], "family": "Track1", "wave": 3,
        "claim": "two lines", "complexity": 12.0,
        "slices": {"bio_a": 0.1},  # the empty bio_b cell stays missing, never 0
        "guards": {"leak": False, "pr": 0.2},
        "meta": {"verdict": "promote", "uses_test_annot": True, "n": 7},
    }


def test_the_root_sentinel_is_a_declared_root_while_an_empty_parent_is_unknown_ancestry():
    m = cmap()

    root = map_row({"id": "B0", "score": "1", "parent": "root"}, m)
    orphan = map_row({"id": "X", "score": "1", "parent": ""}, m)
    unmapped = map_row({"id": "Y", "score": "1"}, normalize_column_map({"id": "id", "score": "score"}))
    dangling = map_row({"id": "Z", "score": "1", "parent": "never_logged"}, m)

    assert root == {"request": {"id": "B0", "score": 1.0}, "root": True}
    assert orphan == {"request": {"id": "X", "score": 1.0}, "root": False}
    assert unmapped == {"request": {"id": "Y", "score": 1.0}, "root": False}
    assert dangling["request"]["parents"] == ["never_logged"] and dangling["root"] is False


def test_several_parents_in_one_cell_split_on_the_separators_and_root_tokens_beside_ids_drop():
    m = cmap()

    assert map_row({"id": "c", "parent": "a; b|a"}, m)["request"]["parents"] == ["a", "b"]
    assert map_row({"id": "c", "parent": "root+a"}, cmap(parent_separators="+"))["request"]["parents"] == ["a"]
    assert map_row({"id": "c", "parent": "a+b"}, m)["request"]["parents"] == ["a+b"]  # + is not a default separator
    assert map_row({"id": "c", "parent": ["a", "b"]}, m)["request"]["parents"] == ["a", "b"]  # JSONL list
    assert map_row({"id": "c", "parent": "BASE"}, cmap(root_tokens=["BASE"]))["root"] is True


@pytest.mark.parametrize("fields, reason", [
    ({"id": "", "score": "1"}, "empty id (column 'id')"),
    ({"id": "a", "score": "high"}, "score 'high' is not a number"),
    ({"id": "a", "score": "inf"}, "score 'inf' is not a finite number"),
    ({"id": "a", "score": True}, "score True is not a number"),
    ({"id": "a", "score": "1", "round": "2.5"}, "wave '2.5' is not a whole number"),
    ({"id": "a", "score": "1", "bio_a": "x"}, "slice bio_a 'x' is not a number"),
    ({"id": "a", "score": "1", "leak": "maybe"}, "guard leak 'maybe' is neither a number nor true/false"),
])
def test_an_unmappable_row_raises_its_stated_reason(fields, reason):
    m = cmap(wave="round", slices=["bio_*"], guards=["leak"])

    with pytest.raises(RowError) as exc:
        map_row(fields, m)

    assert str(exc.value) == reason


@pytest.mark.parametrize("cell", ["", "nan", "NaN", "NA", "null", None, float("nan")])
def test_a_missing_score_makes_an_unscored_lane(cell):
    assert "score" not in map_row({"id": "a", "score": cell}, cmap())["request"]


def test_the_import_key_fingerprints_cells_not_column_order_or_the_map():
    assert row_key({"a": "1", "b": "2"}) == row_key({"b": "2", "a": "1"})
    assert row_key({"a": "1", "b": "2"}) != row_key({"a": "1", "b": "2.0"})


def test_the_batcher_accounts_for_every_row_and_names_a_repeated_identical_row():
    rows, _ = read_all(b"id,score,parent\na,1,root\nb,x,a\na,1,root\na,2,root\n,3,a\nshort\n")

    to_send, local = Batcher(cmap()).take(rows)

    assert [(r["line"], r["request"]["id"], r["root"]) for r in to_send] == [(2, "a", True), (5, "a", True)]
    assert local == [
        {"line": 3, "outcome": "invalid", "reason": "score 'x' is not a number"},
        {"line": 4, "outcome": "duplicate_row", "reason": "identical to line 2"},
        {"line": 6, "outcome": "invalid", "reason": "empty id (column 'id')"},
        {"line": 7, "outcome": "invalid", "reason": "row has 1 cells but the header has 3"},
    ]
    assert len(to_send) + len(local) == 6
    assert tally(local)["invalid"] == 3


# --- the real VMHvl ledgers --------------------------------------------------------


@pytest.mark.parametrize("path, rows, scored, roots, leak_failed", [
    (VMHVL_63, 63, 59, 20, 0),
    (VMHVL_351, 351, 347, 20, 2),
])
def test_both_real_vmhvl_ledgers_map_every_row(path, rows, scored, roots, leak_failed):
    raw, reader = read_all(path.read_bytes())
    m = normalize_column_map(VMHVL_MAP)

    to_send, local = Batcher(m).take(raw)

    assert check_columns(m, reader.header) == []
    assert local == [] and len(to_send) == rows
    requests = [r["request"] for r in to_send]
    assert len({r["id"] for r in requests}) == rows
    assert sum(1 for r in requests if "score" in r) == scored
    assert sum(1 for r in to_send if r["root"]) == roots
    assert all("parents" not in r["request"] for r in to_send if r["root"])  # `root` never becomes a parent id
    assert sum(1 for r in requests if r["guards"].get("leak_gate_pass") is False) == leak_failed
    assert all(set(r["slices"]) <= {"bio_m30", "bio_m36", "bio_m37", "bio_m38", "bio_m835", "bio_m836"}
               for r in requests)
    assert all("verdict" in r["meta"] and "verdict" not in r["guards"] for r in requests)


# --- following a growing file -------------------------------------------------------


def test_the_follower_waits_for_the_file_then_reads_only_complete_appended_rows(tmp_path):
    path = tmp_path / "ledger.csv"
    follower = Follower(path, "csv")

    assert follower.poll() == ([], None)
    path.write_bytes(b"id,score\na,1\nb,")
    rows, event = follower.poll()
    assert event == "appeared" and [r["fields"]["id"] for r in rows] == ["a"]
    with open(path, "ab") as fh:
        fh.write(b"2\nc,3\n")
    rows, event = follower.poll()
    assert event is None and [(r["line"], r["fields"]["id"]) for r in rows] == [(3, "b"), (4, "c")]
    assert follower.poll() == ([], None)


def test_the_follower_rereads_a_truncated_or_replaced_file_from_the_start(tmp_path):
    path = tmp_path / "ledger.jsonl"
    path.write_text('{"id": "a"}\n{"id": "b"}\n')
    follower = Follower(path, "jsonl")
    follower.poll()

    path.write_text('{"id": "c"}\n')  # truncated in place
    rows, event = follower.poll()
    assert event == "truncated" and [r["fields"]["id"] for r in rows] == ["c"]

    replacement = tmp_path / "next.jsonl"
    replacement.write_text('{"id": "d"}\n{"id": "e"}\n')
    os.replace(replacement, path)  # rotated: a new inode
    rows, event = follower.poll()
    assert event == "replaced" and [r["fields"]["id"] for r in rows] == ["d", "e"]


def test_a_jsonl_round_trip_maps_like_csv():
    data = "\n".join(json.dumps(r) for r in [
        {"id": "a", "score": 0.5, "parent": "root", "s": {"x": 0.1, "y": None}, "leak": True},
        {"id": "b", "score": None, "parent": ["a"], "s": {"x": 0.2}, "leak": False, "tags": ["t1"]},
    ]).encode() + b"\n"
    rows, _ = read_all(data, "jsonl")

    to_send, local = Batcher(cmap(slices=["s.*"], guards=["leak"])).take(rows)

    assert local == []
    assert to_send[0]["root"] is True
    assert to_send[0]["request"] == {"id": "a", "score": 0.5, "slices": {"s.x": 0.1}, "guards": {"leak": True}}
    assert to_send[1]["request"] == {"id": "b", "parents": ["a"], "slices": {"s.x": 0.2}, "guards": {"leak": False},
                                     "meta": {"tags": '["t1"]'}}
