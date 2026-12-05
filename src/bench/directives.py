"""Directives, Tickets and Verdicts (ticket 10; ticket 11 adds Pin and Comment).

Pure functions over plain data: records in, derived views out. No I/O, no
clocks. The daemon's writes live in `bench.steering` (under the slab lock);
the routes in `bench.api_steer`.

Records in `directives.jsonl` (append-only; `type` is the record kind). Every
record carries `rev` (the `directive_rev` after it was written) and
`at_entry` (the slab's entry count when it was written), so "as of entry k"
(ticket 07) is `fold_directives([r for r in records if r["at_entry"] <= k])`.

    {"type": "send", "rev": 3, "at_entry": 12, "ts": ..., "batch": "b-...",
     "directives": [{"id": "D4", "type": "cut",
                     "targets": {"lanes": ["X"], "families": ["fam"]},
                     "source": {"kind": "lane" | "tier" | "family", "tier": "T"?},
                     "note": "one line" | null}, ...]}
    {"type": "resolve",  "directive_id": "D4", "rev": 4, "at_entry": 15, "ts": ...}
    {"type": "reopen",   "directive_id": "D4", "rev": 5, "at_entry": 17, "ts": ...}
    {"type": "delivery", "directive_ids": ["D4"], "via": "steer" | "check" | "log",
     "rev": 5, "at_entry": 17, "ts": ...}

One Send is one line holding the whole batch: it lands whole or (a torn
line) not at all. `directive_rev` is the revision of the standing set: Send
(once per batch), Resolve and Reopen each advance it; a delivery does not.
The header's `m steers` counts Sends only.

Lifecycle, generic over the directive `type`: drafted in the browser (never
stored), sent (`active`), delivered (first pull by an agent, recorded once),
`resolved` and `reopened` by the user only. `active_since_rev` is the rev at
which a directive last became active (its Send, or its latest Reopen): a
Ticket grandfathers a candidate against a Cut only when it was issued
strictly before that rev.

Records in `tickets.jsonl` (append-only, one per allowed `bench check`):

    {"type": "ticket", "ticket": "tkt-3-1a2b3c4d", "slab": slug, "id": CID,
     "parents": [...], "family": F | null, "baseline": bool, "wave": W | null,
     "seal": s | null, "directive_rev": 2, "verdict": "verified" | "unverifiable",
     "at_entry": 9, "ts": ...}

Verdicts (CONTEXT.md "Verdict"), decided by `judge` and stamped on the lane
record when the lane is created (fixed for good; a later Observation never
changes the Cut verdict, only a stale Seal on it makes the lane `violated`):

* a Cut *hits* a candidate when the candidate's `family` is a Cut family, or
  any declared ancestor (all parents, transitively, through logged lanes) is
  a Cut lane or has a Cut family (`cut_hits`). The same predicate drives the
  Cut Reach Preview, `bench check` and `bench log`.
* a Cut *applies* to a log unless a valid Ticket predates it
  (`ticket.directive_rev < cut.active_since_rev`). A hit by a Cut that does
  not apply is grandfathered (`pre_cut_ticket`).
* `violated`: a hit by an applying Cut (`POLICY_VIOLATION`) or a stale Seal
  (`SEAL_DRIFT`).
* `unverifiable`: some Cut applies and the lane has no parents without being
  a declared baseline (`ORPHAN_UNDER_CUT`), or its ancestry reaches a parent
  never logged (`UNKNOWN_PARENT_UNDER_CUT`), or its `--src` is undeclared kin
  of an applying Cut's lane (`UNDECLARED_KIN`, see `kin_tokens`/`similarity`).
* `verified` otherwise.
"""

from __future__ import annotations

import difflib
import re

#: Directive types Send accepts. Ticket 11 added "pin" and "comment"; their
#: normalizers live in `bench.pins` (registered in `DRAFT_NORMALIZERS` when
#: it is imported, at the bottom of this module).
DIRECTIVE_TYPES = ("cut", "pin", "comment")
VERDICTS = ("verified", "violated", "unverifiable")
STATUSES = ("active", "resolved")

#: Default threshold for `--src` kinship (`similarity` above this is kin).
#: The daemon reads `BENCH_KIN_THRESHOLD` (see `bench.steering.kin_threshold`).
KIN_THRESHOLD = 0.78
#: Tokens read from one snapshot for kinship (the rest is ignored), so a
#: large source costs bounded time under the slab lock.
MAX_KIN_TOKENS = 50_000
#: `SequenceMatcher` runs only when both token lists are at most this long.
SEQ_MAX_TOKENS = 4_000
#: Tokens per shingle for the Jaccard measure.
SHINGLE = 4
#: Cut lanes compared per log (the latest by entry), to bound the cost.
MAX_KIN_LANES = 32

MAX_NOTE = 500


class DraftError(ValueError):
    """A draft batch that cannot be sent (a 400 at the HTTP seam)."""


# --- folding the record stream ------------------------------------------------


def directive_rev(records: list[dict]) -> int:
    """The current `directive_rev`: the largest `rev` any record carries."""
    revs = [r.get("rev") for r in records if isinstance(r.get("rev"), int) and not isinstance(r.get("rev"), bool)]
    return max(revs, default=0)


def fold_directives(records: list[dict]) -> list[dict]:
    """Fold `directives.jsonl` records into one dict per Directive, in Send order.

    Each: `{id, type, targets, source, note, rev, at_entry, ts, batch,
    status, active_since_rev, resolved_rev, delivered, history}` (plus any
    other keys a later directive type stores on its batch item). `delivered`
    is `{at_entry, via, rev, ts}` of the first delivery, else None. Records
    the fold cannot place (a bare `{"type": "send"}`, a resolve of an unknown
    id) are ignored, so a prefix of the stream always folds.
    """
    out: dict[str, dict] = {}
    for rec in records:
        kind = rec.get("type")
        stamp = {"rev": rec.get("rev"), "at_entry": rec.get("at_entry"), "ts": rec.get("ts")}
        if kind == "send":
            for item in rec.get("directives") or []:
                if not isinstance(item, dict) or not isinstance(item.get("id"), str) or item["id"] in out:
                    continue
                d = dict(item)
                d.setdefault("targets", {"lanes": [], "families": []})
                d.setdefault("source", None)
                d.setdefault("note", None)
                d.update(stamp)
                d.update({"batch": rec.get("batch"), "status": "active", "active_since_rev": rec.get("rev"),
                          "resolved_rev": None, "delivered": None,
                          "history": [{"action": "send", **stamp}]})
                out[item["id"]] = d
        elif kind in ("resolve", "reopen"):
            d = out.get(rec.get("directive_id"))
            if d is None:
                continue
            if kind == "resolve" and d["status"] == "active":
                d["status"], d["resolved_rev"] = "resolved", rec.get("rev")
            elif kind == "reopen" and d["status"] == "resolved":
                d["status"], d["active_since_rev"], d["resolved_rev"] = "active", rec.get("rev"), None
            else:
                continue
            d["history"].append({"action": kind, **stamp})
        elif kind == "delivery":
            for did in rec.get("directive_ids") or []:
                d = out.get(did)
                if d is not None and d["delivered"] is None:
                    d["delivered"] = {"at_entry": rec.get("at_entry"), "via": rec.get("via"),
                                      "rev": rec.get("rev"), "ts": rec.get("ts")}
    return list(out.values())


def active(folded: list[dict], kind: str | None = None) -> list[dict]:
    return [d for d in folded if d["status"] == "active" and (kind is None or d.get("type") == kind)]


def next_directive_number(records: list[dict]) -> int:
    """Directive ids are `D1`, `D2`, ... per slab, in Send order."""
    numbers = [int(item["id"][1:]) for rec in records if rec.get("type") == "send"
               for item in rec.get("directives") or []
               if isinstance(item, dict) and re.fullmatch(r"D\d+", str(item.get("id", "")))]
    return max(numbers, default=0) + 1


def describe(d: dict) -> str:
    """One line of plain text for a Directive (agents read this; the page shows it as text)."""
    if d.get("type") == "cut":
        targets = d.get("targets") or {}
        parts = []
        if targets.get("lanes"):
            parts.append("no new lanes descending from " + ", ".join(targets["lanes"]))
        if targets.get("families"):
            parts.append("no new lanes in or descending from family " + ", ".join(targets["families"]))
        text = f"Cut {d['id']}: " + "; ".join(parts or ["(no targets)"])
    elif d.get("type") in ("pin", "comment"):
        text = pins.describe(d)  # ticket 11
    else:
        text = f"{d.get('type', 'directive')} {d.get('id')}"
    if d.get("note"):
        text += f" — {d['note']}"
    return text


def agent_view(d: dict) -> dict:
    """A standing Directive as delivered to agents (`steer`, `check`, `log`)."""
    view = {k: v for k, v in d.items() if k not in ("history", "batch", "ts")}
    view["text"] = describe(d)
    return view


def standing(records: list[dict], lane_records: list[dict] | None = None) -> list[dict]:
    """The active Directives, in agent shape. With `lane_records` (ticket
    11), each Pin carries its derived `obligation` and `pin_status`."""
    folded = fold_directives(records)
    if lane_records is not None:
        pins.annotate(folded, lane_records)
    return [agent_view(d) for d in active(folded)]


def undelivered(folded: list[dict]) -> list[str]:
    """Active Directive ids no agent has been delivered yet."""
    return [d["id"] for d in active(folded) if d["delivered"] is None]


# --- drafts -> a Send batch -----------------------------------------------------


def _str_list(value, what: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise DraftError(f"{what} must be a list of non-empty strings")
    return list(dict.fromkeys(v for v in value))


def normalize_cut(draft: dict, lane_ids: set, tier_families) -> dict:
    """One Cut draft -> `{type, targets, source, note}`.

    `{"type": "cut", "lanes": [ID...]}` Cuts exact logged lanes;
    `{"type": "cut", "tier": NAME}` Cuts the exact family ids that Tier
    holds now (`tier_families(name)`, frozen here, at Send);
    `{"type": "cut", "families": [F...]}` Cuts exact family ids.
    """
    unknown = set(draft) - {"type", "lanes", "tier", "families", "note", "draft_id"}
    if unknown:
        raise DraftError(f"unknown cut draft field(s): {', '.join(sorted(unknown))}")
    lanes = _str_list(draft.get("lanes"), "lanes")
    families = _str_list(draft.get("families"), "families")
    tier = draft.get("tier")
    missing = [i for i in lanes if i not in lane_ids]
    if missing:
        raise DraftError(f"cannot Cut lane(s) never logged on this slab: {', '.join(missing)}")
    source = {"kind": "lane" if lanes else "family"}
    if tier is not None:
        if not isinstance(tier, str) or not tier:
            raise DraftError("tier must be a tier name")
        try:
            covered = tier_families(tier)
        except ValueError as exc:
            raise DraftError(str(exc)) from None
        if not covered:
            raise DraftError(f"tier {tier!r} holds no families to Cut")
        families = list(dict.fromkeys(families + covered))
        source = {"kind": "tier", "tier": tier}
    if not lanes and not families:
        raise DraftError("a Cut needs lanes, a tier or families")
    return {"type": "cut", "targets": {"lanes": lanes, "families": sorted(families)},
            "source": source, "note": _note(draft.get("note"))}


def _note(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or "\n" in value or "\r" in value or len(value) > MAX_NOTE:
        raise DraftError(f"note must be one line of at most {MAX_NOTE} characters")
    return value.strip() or None


#: `type` -> normalizer(draft, logged lane ids, tier_families) -> batch item.
DRAFT_NORMALIZERS = {"cut": normalize_cut}


def normalize_batch(drafts, lane_ids: set, tier_families, first_number: int) -> list[dict]:
    """Validate a whole draft batch (all or nothing) and number it `D<n>`..."""
    if not isinstance(drafts, list) or not drafts:
        raise DraftError("send needs a non-empty list of drafts")
    if len(drafts) > 100:
        raise DraftError("at most 100 drafts per Send")
    out = []
    for i, draft in enumerate(drafts):
        if not isinstance(draft, dict) or draft.get("type") not in DRAFT_NORMALIZERS:
            raise DraftError(f"draft {i + 1}: type must be one of {', '.join(DRAFT_NORMALIZERS)}")
        item = DRAFT_NORMALIZERS[draft["type"]](draft, lane_ids, tier_families)
        out.append({"id": f"D{first_number + i}", **item})
    return out


# --- ancestry: the one Cut predicate ---------------------------------------------


def lane_index(lane_records: list[dict]) -> dict:
    """`{id: lane record}` for the creation records (or folded lanes)."""
    return {r["id"]: r for r in lane_records if r.get("type", "lane") == "lane" and "id" in r}


def closure(parents, by_id: dict) -> tuple[list[str], list[str]]:
    """Declared ancestors of a candidate with these `parents`, transitively
    through logged lanes: `(logged ancestor ids, never-logged parent ids)`.
    Cycle-safe (a parent may be logged after its child)."""
    seen, unknown, stack = [], [], list(parents or [])
    marked = set()
    while stack:
        pid = stack.pop(0)
        if pid in marked:
            continue
        marked.add(pid)
        if pid in by_id:
            seen.append(pid)
            stack.extend(by_id[pid].get("parents") or [])
        else:
            unknown.append(pid)
    return seen, unknown


def cut_hits(candidate: dict, cut: dict, by_id: dict) -> list[dict]:
    """How a Cut reaches a candidate `{id, parents, family}`; empty = it does not.

    Each hit: `{"kind": "family", "family"}` (the candidate's own family is
    Cut), `{"kind": "lane", "via": A}` (A, a declared ancestor, is a Cut lane)
    or `{"kind": "family_ancestor", "via": A, "family"}` (A's family is Cut).
    """
    targets = cut.get("targets") or {}
    lanes, families = set(targets.get("lanes") or []), set(targets.get("families") or [])
    hits = []
    if candidate.get("family") is not None and candidate.get("family") in families:
        hits.append({"kind": "family", "family": candidate["family"]})
    known, unknown = closure(candidate.get("parents"), by_id)
    for aid in known + unknown:
        if aid in lanes:
            hits.append({"kind": "lane", "via": aid})
        elif aid in by_id and by_id[aid].get("family") is not None and by_id[aid].get("family") in families:
            hits.append({"kind": "family_ancestor", "via": aid, "family": by_id[aid]["family"]})
    return hits


def hit_text(hit: dict) -> str:
    if hit["kind"] == "family":
        return f"its family {hit['family']} is Cut"
    if hit["kind"] == "lane":
        return f"descends from Cut lane {hit['via']}"
    return f"descends from {hit['via']}, whose family {hit['family']} is Cut"


def cut_reach(targets: dict, lane_records: list[dict], tickets: list[dict] = ()) -> dict:
    """Cut Reach Preview for one (draft) Cut's `targets` `{lanes, families}`.

    `lane_ids`: every recorded lane the Cut reaches, in entry order: the Cut
    lanes, every lane whose logged family is Cut, and all their recorded
    descendants (through any parent of a multi-parent lane). Exactly the
    lanes `cut_hits` reports a hit for, plus the Cut lanes themselves.
    `tickets`: outstanding Tickets (checked, awaiting log) the Cut would hit.
    """
    by_id = lane_index(lane_records)
    cut = {"targets": {"lanes": list(targets.get("lanes") or []), "families": list(targets.get("families") or [])}}
    families = set(cut["targets"]["families"])
    cut_lanes = [i for i in cut["targets"]["lanes"] if i in by_id]
    family_lanes = [i for i, r in by_id.items() if r.get("family") is not None and r.get("family") in families]
    children: dict[str, list[str]] = {}
    for lane_id, rec in by_id.items():
        for pid in rec.get("parents") or []:
            children.setdefault(pid, []).append(lane_id)
    seeds = list(dict.fromkeys(cut_lanes + family_lanes))
    reached, stack = set(seeds), list(seeds)
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in reached:
                reached.add(child)
                stack.append(child)
    order = sorted(reached, key=lambda i: by_id[i].get("entry_index") or 0)
    seed_set = set(seeds)
    return {
        "targets": cut["targets"],
        "cut_lanes": sorted(cut_lanes, key=lambda i: by_id[i].get("entry_index") or 0),
        "family_lanes": sorted(family_lanes, key=lambda i: by_id[i].get("entry_index") or 0),
        "descendants": [i for i in order if i not in seed_set],
        "lane_ids": order,
        "tickets": [ticket_view(t, cut_hits(t, cut, by_id))
                    for t in outstanding_tickets(tickets, by_id) if cut_hits(t, cut, by_id)],
    }


def batch_reach(drafts: list[dict], lane_records: list[dict], tickets: list[dict] = ()) -> dict:
    """Reach of each draft (by position) and of the whole batch."""
    each = [cut_reach(d.get("targets") or {}, lane_records, tickets) for d in drafts]
    lanes = list(dict.fromkeys(i for r in each for i in r["lane_ids"]))
    by_id = lane_index(lane_records)
    lanes.sort(key=lambda i: by_id[i].get("entry_index") or 0)
    seen, tks = set(), []
    for r in each:
        for t in r["tickets"]:
            if t["ticket"] not in seen:
                seen.add(t["ticket"])
                tks.append(t)
    return {"drafts": each, "lane_ids": lanes, "tickets": tks}


# --- Tickets ---------------------------------------------------------------------


def outstanding_tickets(tickets: list[dict], by_id: dict) -> list[dict]:
    """Tickets whose candidate was checked but not logged yet, latest per id."""
    latest: dict[str, dict] = {}
    for t in tickets:
        if t.get("type", "ticket") == "ticket" and t.get("id") not in by_id:
            latest[t.get("id")] = t
    return list(latest.values())


def ticket_view(t: dict, hits=None) -> dict:
    out = {k: t.get(k) for k in ("ticket", "id", "parents", "family", "wave", "seal", "directive_rev", "at_entry")}
    if hits is not None:
        out["hits"] = hits
    return out


def find_ticket(tickets: list[dict], ticket_id) -> dict | None:
    return next((t for t in tickets if t.get("ticket") == ticket_id), None)


def ticket_problems(ticket: dict | None, candidate: dict, seal) -> list[str]:
    """Why a Ticket does not bind this candidate (empty = valid). A Ticket
    binds `(slab, seal, id, parents, family)`; the slab is implicit (each
    slab keeps its own `tickets.jsonl`)."""
    if ticket is None:
        return ["no such ticket on this slab"]
    problems = []
    if ticket.get("id") != candidate.get("id"):
        problems.append(f"issued for id {ticket.get('id')!r}, not {candidate.get('id')!r}")
    if set(ticket.get("parents") or []) != set(candidate.get("parents") or []):
        problems.append(f"issued for parents {ticket.get('parents') or []}, not {candidate.get('parents') or []}")
    if ticket.get("family") != candidate.get("family"):
        problems.append(f"issued for family {ticket.get('family')!r}, not {candidate.get('family')!r}")
    if ticket.get("seal") != seal:
        problems.append(f"issued under seal {ticket.get('seal')}, the active seal is {seal}")
    return problems


# --- verdicts ----------------------------------------------------------------------


def judge(candidate: dict, by_id: dict, folded: list[dict], *, ticket_id=None, ticket: dict | None = None,
          seal=None, stale_seal: dict | None = None, kin=None) -> dict:
    """The verdict for a new lane `candidate` `{id, parents, family, baseline}`.

    `by_id`: the logged lanes (`lane_index`); `folded`: `fold_directives`.
    `ticket_id`/`ticket`: the Ticket the log carries and its record (None if
    unknown). `seal`: the Seal the lane lands under. `stale_seal`: the Seal
    check's drift (None = fine). `kin(cut)`: optional, returns the
    best `{lane_id, similarity}` undeclared-kin match of the candidate's
    `--src` against that Cut's lanes, or None (I/O lives with the caller).

    Returns `{verdict, reasons, pre_cut_ticket, undeclared_kin_of, ticket,
    ticket_valid, applicable}`; every reason is `{code, ...}` with plain text
    in `detail`.
    """
    reasons: list[dict] = []
    valid = None
    if ticket_id is not None:
        problems = ticket_problems(ticket, candidate, seal)
        valid = ticket if not problems else None
        if problems:
            reasons.append({"code": "TICKET_INVALID", "ticket": ticket_id, "problems": problems,
                            "detail": f"ticket {ticket_id} does not bind this candidate: " + "; ".join(problems)})
    applicable, grandfathered, violations = [], [], []
    for cut in active(folded, "cut"):
        hits = cut_hits(candidate, cut, by_id)
        if valid is not None and (valid.get("directive_rev") or 0) < (cut.get("active_since_rev") or 0):
            if hits:
                grandfathered.append(cut["id"])
                reasons.append({"code": "PRE_CUT_TICKET", "directive_id": cut["id"], "ticket": ticket_id,
                                "detail": f"grandfathered: ticket {ticket_id} (rev {valid.get('directive_rev')}) "
                                          f"predates {cut['id']} (rev {cut.get('active_since_rev')}); "
                                          f"{hit_text(hits[0])}; its own future descendants are still blocked"})
            continue
        applicable.append(cut["id"])
        if hits:
            violations.append(cut["id"])
            reasons.append({"code": "POLICY_VIOLATION", "directive_id": cut["id"], "hits": hits,
                            "detail": f"{cut['id']}: {hit_text(hits[0])}"
                                      + (f" (+{len(hits) - 1} more)" if len(hits) > 1 else "")})
    if stale_seal:
        drift = [f"changed {p}" for p in stale_seal.get("changed") or []] + \
                [f"missing {p}" for p in stale_seal.get("missing") or []]
        reasons.append({"code": "SEAL_DRIFT", "seal": stale_seal.get("seal"),
                        "detail": f"the Contract changed since seal {stale_seal.get('seal')}"
                                  + (f" ({'; '.join(drift)})" if drift else "")})
    kin_match = None
    if violations or stale_seal:
        verdict = "violated"
    else:
        verdict = "verified"
        if applicable:
            parents = candidate.get("parents") or []
            _, unknown = closure(parents, by_id)
            if not parents and not candidate.get("baseline"):
                verdict = "unverifiable"
                reasons.append({"code": "ORPHAN_UNDER_CUT", "directive_ids": applicable,
                                "detail": "no declared parents and not a declared baseline while "
                                          + ", ".join(applicable) + " is active: ancestry cannot be checked"})
            elif unknown:
                verdict = "unverifiable"
                reasons.append({"code": "UNKNOWN_PARENT_UNDER_CUT", "directive_ids": applicable, "unknown": unknown,
                                "detail": "declared ancestry reaches parent(s) never logged ("
                                          + ", ".join(unknown) + ") while " + ", ".join(applicable) + " is active"})
            if kin is not None:
                for cut in active(folded, "cut"):
                    if cut["id"] not in applicable:
                        continue
                    match = kin(cut)
                    if match and (kin_match is None or match["similarity"] > kin_match["similarity"]):
                        kin_match = {"directive_id": cut["id"], **match}
                if kin_match:
                    verdict = "unverifiable"
                    reasons.append({"code": "UNDECLARED_KIN", **kin_match,
                                    "detail": f"--src is {kin_match['similarity']:.2f} similar to Cut lane "
                                              f"{kin_match['lane_id']} ({kin_match['directive_id']}) "
                                              f"without declaring it as an ancestor"})
    return {"verdict": verdict, "reasons": reasons, "pre_cut_ticket": grandfathered,
            "undeclared_kin_of": kin_match, "ticket": ticket_id,
            "ticket_valid": None if ticket_id is None else valid is not None, "applicable": applicable}


def preflight(candidate: dict, by_id: dict, folded: list[dict], *, seal_drift: dict | None = None) -> dict:
    """`bench check`: the verdict a log of this candidate would get now
    (no Ticket, no `--src`), and whether it may go ahead (`allowed`: not
    `violated`). A candidate id already logged is a re-log: it may go ahead
    unless the Seal drifted, and keeps its lane's verdict."""
    if candidate["id"] in by_id:
        lane = by_id[candidate["id"]]
        reasons = [{"code": "RELOG", "detail": f"lane {candidate['id']} exists: a log appends an Observation "
                                                "and keeps the lane's verdict"}]
        verdict = lane.get("verdict") or "verified"
        if seal_drift:
            reasons.append({"code": "SEAL_DRIFT", "seal": seal_drift.get("seal"),
                            "detail": f"the Contract changed since seal {seal_drift.get('seal')}"})
            verdict = "violated"
        return {"allowed": not seal_drift, "verdict": verdict, "reasons": reasons, "relog": True}
    result = judge(candidate, by_id, folded, stale_seal=seal_drift)
    return {"allowed": result["verdict"] != "violated", "verdict": result["verdict"],
            "reasons": result["reasons"], "relog": False}


def lane_stamp(result: dict, directive_rev_now: int, baseline: bool) -> dict:
    """The verdict fields written on a new lane's record (fixed at creation)."""
    fields = {"verdict": result["verdict"], "verdict_reasons": result["reasons"],
              "verdict_rev": directive_rev_now}
    if result["pre_cut_ticket"]:
        fields["pre_cut_ticket"] = result["pre_cut_ticket"]
    if result["undeclared_kin_of"]:
        fields["undeclared_kin_of"] = result["undeclared_kin_of"]
    if result["ticket"] is not None:
        fields["ticket"] = result["ticket"]
        fields["ticket_valid"] = result["ticket_valid"]
    if baseline:
        fields["declared_root"] = True
    return fields


def apply_verdict(lane: dict) -> dict:
    """Settle a folded lane's verdict: the one stamped at creation (lanes
    logged before ticket 10 read `verified`), made `violated` (`SEAL_DRIFT`)
    when any Observation was logged against a drifted Contract (ticket 02;
    staleness may arrive on a later Observation, so it is derived here)."""
    stamped = lane.get("verdict") if lane.get("verdict") in VERDICTS else "verified"
    reasons = list(lane.get("verdict_reasons") or [])
    if lane.get("stale_seal"):
        stale =next((o.get("stale_seal") for o in lane.get("observations", []) if o.get("stale_seal")), {}) or {}
        if not any(r.get("code") == "SEAL_DRIFT" for r in reasons):
            reasons.append({"code": "SEAL_DRIFT", "seal": stale.get("seal"),
                            "detail": f"an Observation was logged against a drifted Contract (seal {stale.get('seal')})"})
        stamped = "violated"
    lane["verdict"] = stamped
    lane["verdict_reasons"] = reasons
    lane.setdefault("pre_cut_ticket", [])
    lane.setdefault("undeclared_kin_of", None)
    return lane


# --- `--src` kinship ------------------------------------------------------------------

#: Normalization: the snapshot's text files in name order (binary files are
#: skipped), split into identifier / number / single-symbol tokens,
#: lowercased; whitespace, layout and file names are ignored.
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?|[^\sA-Za-z0-9_]")


def kin_tokens(sources: dict | None, limit: int = MAX_KIN_TOKENS) -> list[str]:
    """The normalized token list of a `--src` snapshot `{name: bytes}` (at most `limit`)."""
    tokens: list[str] = []
    for _, data in sorted((sources or {}).items(), key=lambda item: item[0]):
        if b"\x00" in data:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for m in _TOKEN.finditer(text):
            tokens.append(m.group(0).lower())
            if len(tokens) >= limit:
                return tokens
    return tokens


def _shingles(tokens: list[str]) -> set:
    if len(tokens) < SHINGLE:
        return {tuple(tokens)} if tokens else set()
    return {tuple(tokens[i:i + SHINGLE]) for i in range(len(tokens) - SHINGLE + 1)}


def similarity(a: list[str], b: list[str]) -> float:
    """Deterministic similarity of two normalized token lists in [0, 1]: the
    larger of the Jaccard index of their 4-token shingle sets (linear; robust
    to reordered blocks) and, when both have at most `SEQ_MAX_TOKENS` tokens,
    `difflib.SequenceMatcher` ratio over the tokens (catches small edits to
    small files). Rounded to 4 places."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    sa, sb = _shingles(a), _shingles(b)
    score = len(sa & sb) / len(sa | sb)
    if len(a) <= SEQ_MAX_TOKENS and len(b) <= SEQ_MAX_TOKENS:
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        if sm.real_quick_ratio() > score and sm.quick_ratio() > score:
            score = max(score, sm.ratio())
    return round(score, 4)


def best_kin(candidate: list[str], cut_lanes: list[tuple[str, list[str]]], parents: list[list[str]],
             threshold: float = KIN_THRESHOLD) -> dict | None:
    """The undeclared-kin match of a candidate's tokens among `(lane_id,
    tokens)` Cut lanes, or None. A match is strictly above `threshold` and
    strictly closer than every declared parent's snapshot (so a lane that
    merely shares a declared parent with a Cut sibling is not flagged).
    Ties go to the earlier lane in `cut_lanes`."""
    if not candidate:
        return None
    parent_best = max((similarity(candidate, p) for p in parents), default=0.0)
    best = None
    for lane_id, tokens in cut_lanes:
        s = similarity(candidate, tokens)
        if s > threshold and s > parent_best and (best is None or s > best["similarity"]):
            best = {"lane_id": lane_id, "similarity": s}
    return best


def kin_candidates(cut: dict, by_id: dict, exclude=()) -> list[str]:
    """The Cut lanes `--src` kinship compares against: the Cut's target lanes
    and the lanes logged in its Cut families, with a `--src` snapshot, minus
    `exclude` (the candidate's declared ancestors); the latest
    `MAX_KIN_LANES` by entry."""
    targets = cut.get("targets") or {}
    families = set(targets.get("families") or [])
    ids = [i for i in targets.get("lanes") or [] if i in by_id]
    ids += [i for i, r in by_id.items() if r.get("family") is not None and r.get("family") in families]
    ids = [i for i in dict.fromkeys(ids) if i not in set(exclude)
           and any(a.get("role") == "src" for a in by_id[i].get("artifacts") or [])]
    ids.sort(key=lambda i: by_id[i].get("entry_index") or 0)
    return ids[-MAX_KIN_LANES:]


# Ticket 11: Pin and Comment (pure; imports this module, so it comes last).
from bench import pins  # noqa: E402  registers the pin and comment normalizers
