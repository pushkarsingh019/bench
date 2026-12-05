"""Mechanism Stratigraphy (ticket 07): a deterministic token timeline.

Pure: plain data in, plain data out, zero LLM calls. Concept tokens are
pulled from three places on each Lane — its id, its `--claim`, and the lines
its `--src` snapshot *added* relative to its primary parent — and the
timeline records, for every token, the entry where it first appeared on the
Slab and whether it survived into the Spine.

The tokenizer (`tokenize`) is a fixed contract; changing any rule below
changes what a researcher reads, so the rules are pinned by tests
(`tests/test_projection_07_temporal.py`), including on the real 351-row
ledger's ids (`F39g_f31e_quad_plus_relu_pc6_w015_q2080_pca10`):

1. Split on every character that is not an ASCII letter or digit (`_`, `-`,
   `.`, `/`, `=`, spaces, punctuation, non-ASCII letters).
2. Split each remaining run at camelCase and letter/digit boundaries with
   `PIECE`: `HTTPServer` -> `HTTP`, `Server`; `camelCase` -> `camel`,
   `Case`; `pca10` -> `pca`, `10`; `F39g` -> `F`, `39`, `g`. A capital run
   trailing a word stays with it unless it starts a new Capitalised word:
   `ReLU`, `SwiGLU`, `LoRA` are one token each; `getHTTPServer` ->
   `getHTTP`, `Server`.
3. Lowercase every piece.
4. Drop pieces that are all digits (hyper-parameter values and lineage
   numbers: `10`, `2080`), shorter than the minimum length, longer than
   `MAX_LEN` (hashes, blobs), or in the stop-word list.
   * ids and claims: minimum length 2 (`wc`, `pc` are real mechanism names
     in the ledger), stop-words `STOP_WORDS` (English function words);
   * `--src` added lines: minimum length 3, stop-words `STOP_WORDS` plus
     `CODE_WORDS` (language keywords and ubiquitous builtins).
5. Keep the first occurrence of each token, in reading order.

`--src` tokens come from added lines only: the lines a lane's snapshot adds
over its primary parent's snapshot (`added_lines`, difflib opcodes `insert`
and `replace` over `projection.source_lines`; files paired exactly as
`projection.unified_src_diff` pairs them), minus any token that occurs
anywhere in the parent's snapshot (`src_tokens`). With no usable parent snapshot
(no parent, parent has no `--src`, or the parent was logged *after* the
lane), every line of the lane's own snapshot counts as added. Binary files
and files over `projection.DIFF_MAX_BYTES` add nothing. The parent must have
a lower `entry_index`, so the tokens of a lane never change once it is
logged and the timeline is identical over every prefix of the log.
"""

from __future__ import annotations

import difflib
import re

#: Stratigraphy rules version, carried in the output so a reader can tell
#: which tokenizer produced it.
RULES_VERSION = 1

_SPLIT = re.compile(r"[^0-9A-Za-z]+")
#: One piece of an ASCII alphanumeric run: an acronym before a Capitalised
#: word; a (Capitalised) lowercase word, with any capitals that trail it
#: without starting a new word (`ReLU`, `SwiGLU`, `LoRA` stay whole); an
#: all-caps run; or a digit run.
PIECE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+(?:[A-Z]+(?![a-z]))?|[A-Z]+|[0-9]+")

ID_MIN_LEN = 2
SRC_MIN_LEN = 3
MAX_LEN = 40

#: Order of the token sources on one lane (a token is credited to the first).
SOURCES = ("id", "claim", "src")

STOP_WORDS = frozenset("""
an as at be by do go if in is it me my no of on or so to up us vs we
all and any are but can did does for from had has have her him his how its
not now off one our out own per she than that the then them they this those
these too two use via was way were what when where which while who whom why
will with would yet you true false none null
also again after against before being below between both could each else
even ever into just more most much must only other over same should since
some such under until upon used uses using very without
""".split())

CODE_WORDS = frozenset("""
def return import from class self none true false and not for while else
elif try except finally raise pass with lambda yield global nonlocal print
len range int float str list dict tuple set bool bytes object type super
var let const function new this null undefined async await break continue
assert del case switch default void static public private protected
args kwargs init main todo fixme
""".split())


def tokenize(text: str | None, min_len: int = ID_MIN_LEN, stop: frozenset = STOP_WORDS) -> list[str]:
    """The concept tokens of `text`, first occurrence first (see the module rules)."""
    out: list[str] = []
    seen: set[str] = set()
    for run in _SPLIT.split(text or ""):
        for piece in PIECE.findall(run):
            token = piece.lower()
            if (token.isdigit() or len(token) < min_len or len(token) > MAX_LEN
                    or token in stop or token in seen):
                continue
            seen.add(token)
            out.append(token)
    return out


def id_tokens(lane_id: str) -> list[str]:
    return tokenize(lane_id, ID_MIN_LEN, STOP_WORDS)


def claim_tokens(claim: str | None) -> list[str]:
    return tokenize(claim, ID_MIN_LEN, STOP_WORDS)


def src_line_tokens(lines: list[str]) -> list[str]:
    return tokenize("\n".join(lines), SRC_MIN_LEN, STOP_WORDS | CODE_WORDS)


def added_lines(old: dict | None, new: dict | None) -> list[str]:
    """The lines snapshot `new` adds over snapshot `old` (both `{name: bytes}`).

    `old is None` (no parent snapshot): every line of `new` is added. Files
    are paired like `projection.unified_src_diff`: by name, except that two
    single-file snapshots with different names are one renamed file.
    """
    from bench.projection import DIFF_MAX_BYTES, source_lines, source_text

    if not new:
        return []
    old = old or {}
    if len(old) == 1 and len(new) == 1 and set(old) != set(new):
        pairs = [(next(iter(old.values())), next(iter(new.values())))]
    else:
        pairs = [(old.get(name), new[name]) for name in sorted(new)]
    out: list[str] = []
    for before, after in pairs:
        if before is not None and before == after:
            continue
        if max(len(before or b""), len(after)) > DIFF_MAX_BYTES:
            continue
        new_text = source_text(after)
        if new_text is None:
            continue
        old_text = source_text(before) if before is not None else ""
        b = source_lines(new_text)
        if old_text is None:  # the parent's file was binary: all of this one is new
            out.extend(b)
            continue
        a = source_lines(old_text)
        for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag in ("insert", "replace"):
                out.extend(b[j1:j2])
    return out


def src_basis(lane: dict, lanes_by_id: dict) -> str | None:
    """Which lane's snapshot a lane's `--src` tokens are measured against:
    its primary parent, when that parent was logged earlier and holds a
    `--src` snapshot; else None (the whole snapshot counts as added)."""
    parents = lane.get("parents") or []
    if not parents:
        return None
    parent = lanes_by_id.get(parents[0])
    if parent is None or parent.get("entry_index", 0) >= lane.get("entry_index", 0):
        return None
    if not any(a.get("role") == "src" for a in parent.get("artifacts") or []):
        return None
    return parent["id"]


def snapshot_lines(sources: dict | None) -> list[str]:
    """Every line of every text file of a snapshot (binary and oversized files skipped)."""
    from bench.projection import DIFF_MAX_BYTES, source_lines, source_text

    out: list[str] = []
    for name in sorted(sources or {}):
        data = sources[name]
        text = source_text(data) if len(data) <= DIFF_MAX_BYTES else None
        if text is not None:
            out.extend(source_lines(text))
    return out


def src_tokens(old: dict | None, new: dict | None) -> list[str]:
    """The `--src` tokens a snapshot introduces over its basis snapshot: the
    tokens of its added lines that occur nowhere in the basis snapshot (so a
    line edited around an existing name does not re-credit that name)."""
    known = set(src_line_tokens(snapshot_lines(old)))
    return [t for t in src_line_tokens(added_lines(old, new)) if t not in known]


def lane_tokens(lane: dict, src: list[str] | None = None) -> dict:
    """`{"id": [...], "claim": [...], "src": [...]}` for one lane; a token is
    listed once, under the first source in `SOURCES` order that carries it."""
    out = {"id": id_tokens(lane["id"])}
    seen = set(out["id"])
    out["claim"] = [t for t in claim_tokens(lane.get("claim")) if t not in seen]
    seen.update(out["claim"])
    out["src"] = [t for t in (src or []) if t not in seen]
    return out


def stratigraphy(lanes: list[dict], spine_ids: list[str], src_by_lane: dict | None = None) -> dict:
    """The Slab's Mechanism Stratigraphy.

    `lanes`: folded lanes (any order; `id`, `entry_index`, `claim`);
    `spine_ids`: the Spine, root first (`projection.spine(...)["lane_ids"]`);
    `src_by_lane`: `{lane_id: [src tokens]}` from `src_tokens` (lanes without
    a `--src` snapshot are simply absent). Returns:

        {"version": RULES_VERSION,
         "lane_tokens": {lane_id: {"id": [...], "claim": [...], "src": [...]}},
         "timeline": [{"token", "first_entry", "first_lane", "source", "lanes",
                       "on_spine", "spine_entry", "spine_lane"}, ...]
                     ordered by (first_entry, source, reading order),
         "spine": [{"lane_id", "entry_index",
                    "tokens": [{"token", "source", "first_entry", "first_lane"}]}]}

    `lanes` counts the lanes carrying a token. A token survives into the
    Spine (`on_spine`) when any Spine lane carries it; `spine_entry` is the
    first such lane. `spine` lists, for each Spine lane, the tokens it adds
    to the chain (carried by no earlier Spine lane); a token whose
    `first_entry` is earlier than the lane's own entry was borrowed from
    elsewhere on the Slab (`first_lane`).
    """
    src_by_lane = src_by_lane or {}
    ordered = sorted(lanes, key=lambda lane: lane["entry_index"])
    tokens_of = {lane["id"]: lane_tokens(lane, src_by_lane.get(lane["id"])) for lane in ordered}
    by_id = {lane["id"]: lane for lane in ordered}
    first: dict[str, dict] = {}
    counts: dict[str, int] = {}
    order: list[str] = []
    for lane in ordered:
        for source in SOURCES:
            for token in tokens_of[lane["id"]][source]:
                counts[token] = counts.get(token, 0) + 1
                if token not in first:
                    first[token] = {"token": token, "first_entry": lane["entry_index"],
                                    "first_lane": lane["id"], "source": source}
                    order.append(token)
    spine_lanes = [i for i in spine_ids if i in tokens_of]
    spine_first: dict[str, str] = {}
    steps = []
    for lane_id in spine_lanes:
        added = []
        for source in SOURCES:
            for token in tokens_of[lane_id][source]:
                if token in spine_first:
                    continue
                spine_first[token] = lane_id
                info = first[token]
                added.append({"token": token, "source": source, "first_entry": info["first_entry"],
                              "first_lane": info["first_lane"]})
        steps.append({"lane_id": lane_id, "entry_index": by_id[lane_id]["entry_index"], "tokens": added})
    timeline = []
    for token in order:
        row = dict(first[token])
        row["lanes"] = counts[token]
        spine_lane = spine_first.get(token)
        row["on_spine"] = spine_lane is not None
        row["spine_lane"] = spine_lane
        row["spine_entry"] = by_id[spine_lane]["entry_index"] if spine_lane else None
        timeline.append(row)
    return {"version": RULES_VERSION, "lane_tokens": tokens_of, "timeline": timeline, "spine": steps}
