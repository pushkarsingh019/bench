"""Ticket 11: Pin obligations and Anchored Comments (pure).

Plain data in, plain data out: no I/O, no clocks. The writes are
`bench.steering.send` (which calls `stamp_batch` under the slab lock); the
fold is `bench.directives.fold_directives`; this module adds the two new
directive types to it.

Pin — what one sent Pin looks like in `directives.jsonl` (an item of a
`send` record's `directives`):

    {"id": "D4", "type": "pin", "parents": ["A", "B"], "mode": "recombine",
     "targets": {"lanes": ["A", "B"], "families": []}, "source": {"kind": "lane"},
     "note": "one line" | null,
     "deadline": {"by": "wave", "current_wave": 3, "due_wave": 4, "eval_count": 17}
              | {"by": "eval", "eval_count": 17, "due_eval": 22}}

`mode` is `prioritize` (one parent) or `recombine` (two or more). The
deadline is computed once, at Send, from the record streams as they stand
under the lock (`deadline`), and never changes afterwards:

* The slab *uses Waves* when its latest lane (by entry) sits in an explicit
  Wave bucket under ticket 06's bucketing (`projection.wave_segments`): it
  logged `--wave`, or it inherited the Wave in progress (no `--wave`, no
  Chapter since that Wave opened). No lane yet, or a latest lane in a
  Chapter or 10-eval bucket, means *ungrouped*.
* `current_wave` is the highest explicit `wave` any lane has logged (so a
  straggler logged late with an older wave number never moves the deadline
  backwards); `due_wave = current_wave + 1`.
* Ungrouped: `due_eval = eval_count + 5`, where `eval_count` counts lanes
  with a scored `eval` (CONTEXT.md "Eval Count"), never entries.

Pin status (`obligation`) is a pure function of the Pin and the lane records;
nothing about it is stored, so "As of this lane" (`slab_as_of`) shows it as
of entry k for free. Walking the lane records in order, for each *log* of a
new lane created after the Send (`entry_index > send.at_entry`):

1. the log *passes the deadline* when, by wave, the lane logged an explicit
   `wave > due_wave`; by eval, it makes `eval_count > due_eval` (its first
   Observation, written in the same log, is a scored `eval`: the 6th eval
   after the Send passes a 5-eval deadline; an unscored lane never does). A
   later first scored eval on an older lane (a re-log) can pass it too. The
   first log that passes it, while the Pin is unsatisfied, makes the Pin
   `overdue` (`overdue_at_entry`).
2. the lane *satisfies* the Pin when it declares every pinned parent among
   its own direct `parents` (extra parents are fine) and its verdict is
   `verified`: the verdict stamped at creation (a `pre_cut_ticket`
   grandfathered lane is `verified`, so it counts; `violated` and
   `unverifiable` do not), made `violated` only by a stale Seal on that same
   creating log. A later Observation never un-satisfies a Pin.
3. the first satisfying lane makes the Pin `satisfied_pending_check`
   (`satisfied_by`, `satisfied_at_entry`) and settles it: nothing after it
   changes the status. A lane that both passes the deadline and satisfies
   the Pin is late (step 1 runs first).

Late satisfaction: a lane that satisfies an `overdue` Pin moves it to
`satisfied_pending_check` with `late: true` (keeping `overdue_at_entry`):
the obligation is met, so the agent should stop chasing it, while the user
still sees it was met past its deadline. A re-log of a lane created before
the Send never satisfies (parents are fixed at creation). Only the user
moves a Pin to `resolved` (and back with Reopen); `pin_status` is
`resolved` then, else the derived state. Deriving the state writes no
record, so it does not advance `directive_rev`.

`blocked_by_cuts` lists active Cuts that would make any child of the pinned
parents `violated` (a parent is a Cut lane, in a Cut family, or descends
from one): such a Pin can only be satisfied by a grandfathered lane.

Comment — one sent Comment:

    {"id": "D5", "type": "comment", "body": "verbatim text",
     "anchor": {"kind": "lane" | "slice" | "tier", "slab": slug, "seal": 2 | null,
                "lane": "A" | null, "slice": "s" | null, "tier": "T" | null,
                "families": ["fam", ...]},
     "targets": {"lanes": ["A"] | [], "families": [...]},
     "source": {"kind": "lane" | "slice" | "tier", "tier": "T"?}, "note": null}

The anchor is frozen at Send: the slab, the Seal (the anchored lane's own
Seal, else the active Seal), and for a Tier the exact logged family ids it
held (as a Cut on a Tier does). `body` is user-authored data stored
verbatim (at most `MAX_COMMENT` characters, not blank); pages render it as
text. A Comment stays active until the user resolves it.
"""

from __future__ import annotations

from bench import directives as dm

#: The 5-eval window of an ungrouped slab (SPEC rule 4).
EVAL_WINDOW = 5
MAX_PIN_PARENTS = 8
MAX_COMMENT = 2000
MAX_SLICE_NAME = 200
#: How much of a Comment's body its one-line `text` carries.
TEXT_PREVIEW = 160

PIN_STATES = ("open", "satisfied_pending_check", "overdue")
ANCHOR_KINDS = ("lane", "slice", "tier")


def _int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# --- drafts -------------------------------------------------------------------------


def normalize_pin(draft: dict, lane_ids: set, tier_families) -> dict:
    """`{"type": "pin", "parents": [ID, ...], "note"?}` -> a batch item (no
    deadline yet: `stamp_batch` adds it at Send). Every parent must be a
    logged lane: a Pin on an id never logged is refused (400)."""
    unknown = set(draft) - {"type", "parents", "note", "draft_id"}
    if unknown:
        raise dm.DraftError(f"unknown pin draft field(s): {', '.join(sorted(unknown))}")
    parents = dm._str_list(draft.get("parents"), "parents")
    if not parents:
        raise dm.DraftError("a Pin needs at least one parent lane")
    if len(parents) > MAX_PIN_PARENTS:
        raise dm.DraftError(f"a Pin takes at most {MAX_PIN_PARENTS} parents")
    missing = [i for i in parents if i not in lane_ids]
    if missing:
        raise dm.DraftError(f"cannot Pin lane(s) never logged on this slab: {', '.join(missing)}")
    return {"type": "pin", "parents": parents, "mode": "prioritize" if len(parents) == 1 else "recombine",
            "targets": {"lanes": list(parents), "families": []}, "source": {"kind": "lane"},
            "note": dm._note(draft.get("note"))}


def comment_body(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise dm.DraftError("a Comment needs text")
    if len(value) > MAX_COMMENT:
        raise dm.DraftError(f"a Comment is at most {MAX_COMMENT} characters")
    if "\x00" in value:
        raise dm.DraftError("a Comment cannot hold NUL characters")
    return value


def normalize_comment(draft: dict, lane_ids: set, tier_families) -> dict:
    """`{"type": "comment", "text": ..., "lane"?, "slice"?}` (a Lane, or a
    Slice/Band on a lane, or a Slice across the slab) or `{"type":
    "comment", "text": ..., "tier": NAME}` -> a batch item. `stamp_batch`
    adds the slab and Seal and checks the slice was logged."""
    unknown = set(draft) - {"type", "text", "lane", "slice", "tier", "draft_id"}
    if unknown:
        raise dm.DraftError(f"unknown comment draft field(s): {', '.join(sorted(unknown))}")
    body = comment_body(draft.get("text"))
    lane, slice_, tier = draft.get("lane"), draft.get("slice"), draft.get("tier")
    for value, what in ((lane, "lane"), (slice_, "slice"), (tier, "tier")):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise dm.DraftError(f"{what} must be a non-empty string")
    if slice_ is not None and ("\n" in slice_ or len(slice_) > MAX_SLICE_NAME):
        raise dm.DraftError(f"slice must be one line of at most {MAX_SLICE_NAME} characters")
    families: list[str] = []
    if tier is not None:
        if lane is not None or slice_ is not None:
            raise dm.DraftError("a Comment anchors on a Tier, or on a lane and/or slice, not both")
        try:
            families = sorted(tier_families(tier))
        except ValueError as exc:
            raise dm.DraftError(str(exc)) from None
        kind = "tier"
    elif slice_ is not None:
        kind = "slice"
    elif lane is not None:
        kind = "lane"
    else:
        raise dm.DraftError("a Comment needs an anchor: a lane, a slice or a tier")
    if lane is not None and lane not in lane_ids:
        raise dm.DraftError(f"cannot Comment on lane {lane!r}: never logged on this slab")
    anchor = {"kind": kind, "slab": None, "seal": None, "lane": lane, "slice": slice_, "tier": tier,
              "families": families}
    source = {"kind": kind, "tier": tier} if kind == "tier" else {"kind": kind}
    return {"type": "comment", "body": body, "anchor": anchor,
            "targets": {"lanes": [lane] if lane else [], "families": families},
            "source": source, "note": None}


def deadline(lane_records: list[dict], chapters: list[dict] = ()) -> dict:
    """A new Pin's deadline from the records as they stand at Send (see the
    module docstring)."""
    from bench import projection  # lazy: projection imports this module

    lanes = [r for r in lane_records if r.get("type") == "lane" and _int(r.get("entry_index"))]
    timeline = projection.eval_timeline(lane_records)
    evals = len(timeline["after_entry"])
    segments = projection.wave_segments(lanes, timeline, projection.chapter_starts(list(chapters or [])))
    explicit = [r["wave"] for r in lanes if _int(r.get("wave"))]
    if segments and segments[-1]["kind"] == "wave" and explicit:
        current = max(explicit)
        return {"by": "wave", "current_wave": current, "due_wave": current + 1, "eval_count": evals}
    return {"by": "eval", "eval_count": evals, "due_eval": evals + EVAL_WINDOW}


def _logged_slices(lane_records: list[dict], lane_id=None) -> set:
    out = set()
    for r in lane_records:
        if r.get("type") == "observation" and (lane_id is None or r.get("lane_id") == lane_id):
            out.update((r.get("slices") or {}).keys())
    return out


def stamp_batch(items: list[dict], *, slug: str, lane_records: list[dict], chapters: list[dict] = (),
                seals: list[dict] = ()) -> list[dict]:
    """Freeze what a Send fixes for good: each Pin's deadline, each
    Comment's slab and Seal (and check its slice was logged). Mutates and
    returns `items`; raises `DraftError` (the whole batch is refused)."""
    by_id = dm.lane_index(lane_records)
    active_seal = seals[-1].get("seal") if seals else None
    due = None
    for i, item in enumerate(items):
        if item.get("type") == "pin":
            due = due or deadline(lane_records, chapters)
            item["deadline"] = dict(due)
        elif item.get("type") == "comment":
            anchor = item["anchor"]
            lane = anchor.get("lane")
            if anchor.get("slice") is not None and anchor["slice"] not in _logged_slices(lane_records, lane):
                where = f"lane {lane}" if lane else "this slab"
                raise dm.DraftError(f"draft {i + 1}: slice {anchor['slice']!r} was never logged on {where}")
            anchor["slab"] = slug
            anchor["seal"] = by_id[lane].get("seal") if lane in by_id else active_seal
    return items


# --- status ---------------------------------------------------------------------------


def _scored(obs) -> bool:
    return bool(obs) and obs.get("kind") == "eval" and obs.get("score") is not None


def _verified(lane: dict, creating_obs) -> bool:
    verdict = lane.get("verdict") if lane.get("verdict") in dm.VERDICTS else "verified"
    return verdict == "verified" and not (creating_obs or {}).get("stale_seal")


def pin_parents(pin: dict) -> list[str]:
    parents = pin.get("parents")
    if not isinstance(parents, list):
        parents = (pin.get("targets") or {}).get("lanes") or []
    return [p for p in parents if isinstance(p, str)]


def obligation(pin: dict, lane_records: list[dict], cuts: list[dict] = ()) -> dict:
    """The derived state of one sent Pin over the lane records (see the
    module docstring). `cuts`: the active Cuts, for `blocked_by_cuts`."""
    parents = pin_parents(pin)
    sent_at = pin.get("at_entry") if _int(pin.get("at_entry")) else 0
    dl = pin.get("deadline") if isinstance(pin.get("deadline"), dict) else {}
    by = dl.get("by")
    due_wave = dl.get("due_wave") if _int(dl.get("due_wave")) else None
    due_eval = dl.get("due_eval") if _int(dl.get("due_eval")) else None
    creating: dict = {}
    for r in lane_records:
        if r.get("type") == "observation" and r.get("lane_id") not in creating:
            creating[r.get("lane_id")] = r
    scored: set = set()
    evals, latest_entry, latest_wave = 0, 0, None
    satisfied_by = satisfied_at = overdue_at = None
    late = False
    for r in lane_records:
        kind = r.get("type")
        if kind == "lane" and _int(r.get("entry_index")):
            entry = r["entry_index"]
            latest_entry = max(latest_entry, entry)
            if _int(r.get("wave")):
                latest_wave = r["wave"] if latest_wave is None else max(latest_wave, r["wave"])
            if entry <= sent_at or satisfied_by is not None:
                continue
            first = creating.get(r.get("id"))
            if by == "wave" and due_wave is not None:
                passes = _int(r.get("wave")) and r["wave"] > due_wave
            elif by == "eval" and due_eval is not None:
                passes = evals + (1 if _scored(first) and r.get("id") not in scored else 0) > due_eval
            else:
                passes = False
            if passes and overdue_at is None:
                overdue_at = entry
            if parents and set(parents) <= set(r.get("parents") or []) and _verified(r, first):
                satisfied_by, satisfied_at, late = r.get("id"), entry, overdue_at is not None
        elif kind == "observation" and _scored(r) and r.get("lane_id") not in scored:
            scored.add(r.get("lane_id"))
            evals += 1
            if by == "eval" and due_eval is not None and evals > due_eval and overdue_at is None \
                    and satisfied_by is None:
                overdue_at = latest_entry
    state = "satisfied_pending_check" if satisfied_by else ("overdue" if overdue_at is not None else "open")
    by_id = dm.lane_index(lane_records)
    blocked = [c["id"] for c in cuts if parents
               and dm.cut_hits({"id": None, "parents": parents, "family": None}, c, by_id)]
    out = {"state": state, "satisfied_by": satisfied_by, "satisfied_at_entry": satisfied_at, "late": late,
           "overdue_at_entry": overdue_at, "eval_count": evals, "latest_wave": latest_wave,
           "missing_parents": [p for p in parents if p not in by_id], "blocked_by_cuts": blocked}
    if by == "eval" and due_eval is not None:
        out["evals_left"] = max(0, due_eval - evals)
    return out


def annotate(folded: list[dict], lane_records: list[dict]) -> list[dict]:
    """Add each Pin's derived `obligation` and `pin_status` (`resolved`, or
    the derived state) to folded Directives, in place; returns `folded`.
    Directives of other types are untouched. Works on agent views too
    (`standing`): their one-line `text` is rebuilt with the status."""
    cuts = [d for d in folded if d.get("type") == "cut" and d.get("status") == "active"]
    for d in folded:
        if d.get("type") == "pin":
            d["obligation"] = obligation(d, lane_records, cuts)
            d["pin_status"] = "resolved" if d.get("status") == "resolved" else d["obligation"]["state"]
            if "text" in d:
                d["text"] = dm.describe(d)
    return folded


# --- one line of text -------------------------------------------------------------------


def deadline_text(dl) -> str:
    if not isinstance(dl, dict):
        return "no deadline"
    if dl.get("by") == "wave":
        return f"due by wave {dl.get('due_wave')}"
    if dl.get("by") == "eval":
        return f"due within {EVAL_WINDOW} evals (by eval {dl.get('due_eval')})"
    return "no deadline"


def status_text(d: dict) -> str | None:
    ob = d.get("obligation")
    if not isinstance(ob, dict):
        return None
    if d.get("status") == "resolved":
        return "resolved"
    if ob["state"] == "satisfied_pending_check":
        return (f"satisfied_pending_check by {ob['satisfied_by']}"
                + (f" (late: overdue since entry {ob['overdue_at_entry']})" if ob.get("late") else ""))
    if ob["state"] == "overdue":
        return f"overdue since entry {ob['overdue_at_entry']}"
    if "evals_left" in ob:
        return f"open, {ob['evals_left']} eval{'s' if ob['evals_left'] != 1 else ''} left"
    return "open"


def anchor_text(anchor) -> str:
    if not isinstance(anchor, dict):
        return "(no anchor)"
    kind = anchor.get("kind")
    if kind == "tier":
        fams = anchor.get("families") or []
        text = f"tier {anchor.get('tier')}" + (f" (families {', '.join(fams)})" if fams else " (no families)")
    elif kind == "slice":
        text = f"slice {anchor.get('slice')}" + (f" of lane {anchor['lane']}" if anchor.get("lane") else " (all lanes)")
    else:
        text = f"lane {anchor.get('lane')}"
    seal = anchor.get("seal")
    return text + (f", seal {seal}" if seal is not None else "")


def one_line(body, limit: int = TEXT_PREVIEW) -> str:
    text = " ".join(str(body or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def describe(d: dict) -> str:
    """One line of plain text for a Pin or Comment (no note; the caller adds it)."""
    if d.get("type") == "pin":
        parents = pin_parents(d)
        if len(parents) == 1:
            ask = f"log a lane declaring {parents[0]} as a direct parent (prioritize)"
        else:
            ask = f"log a lane declaring all of {', '.join(parents)} as direct parents (recombine)"
        text = f"Pin {d.get('id')}: {ask}; {deadline_text(d.get('deadline'))}"
        status = status_text(d)
        return text + (f"; {status}" if status else "")
    return f"Comment {d.get('id')} on {anchor_text(d.get('anchor'))}: {one_line(d.get('body'))}"


dm.DRAFT_NORMALIZERS.update({"pin": normalize_pin, "comment": normalize_comment})
