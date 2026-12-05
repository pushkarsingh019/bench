"""Ticket 10: the Store's writes for Directives, Tickets and Verdicts.

Every function here takes the `Store`, holds that slab's lock for its whole
read-decide-append, and appends one record (or none). The decisions are the
pure functions in `bench.directives`; this module only reads the files and
the `--src` bytes they need. So a Cut sent mid-wave and a log racing it are
ordered by the lock: whichever takes it first is what the other sees.

* `log_judge(...)` builds the `judge` hook `Store.log_sealed` runs under the
  lock (the verdict is stamped on the new lane's record).
* `check(...)`: `bench check` (preflight); appends a Ticket when allowed.
* `send(...)`, `transition(...)`: the user's Send / Resolve / Reopen.
* `deliver(...)`: pull delivery on `steer`, `check` and `log`; records the
  first delivery of each Directive.

Configuration: `BENCH_KIN_THRESHOLD` (default 0.78) is the `--src` kinship
threshold (`kin_threshold`).
"""

from __future__ import annotations

import hashlib
import os
import re

from bench import directives as dm
from bench import tiers as tiers_mod
from bench.contract import seal_drift
from bench.store import Invalid, _append_jsonl, _now, _read_json, _read_jsonl

TICKET_ID = re.compile(r"^tkt-\d+-[0-9a-f]{8}$")


class Conflict(Exception):
    """The request is valid but the Directive is not in a state that allows it (409)."""


class NotFound(LookupError):
    """No such Directive on this slab (404)."""


def kin_threshold() -> float:
    raw = os.environ.get("BENCH_KIN_THRESHOLD")
    if raw in (None, ""):
        return dm.KIN_THRESHOLD
    value = float(raw)
    if not 0.0 < value <= 1.0:
        raise ValueError("BENCH_KIN_THRESHOLD must be in (0, 1]")
    return value


# --- request fields -----------------------------------------------------------


def take_steering(body: dict) -> dict:
    """Pop `ticket` and `baseline` off a `log`/`check` body (before
    `normalize_log`) and validate them."""
    ticket = body.pop("ticket", None)
    baseline = body.pop("baseline", False)
    if ticket is not None and (not isinstance(ticket, str) or not TICKET_ID.match(ticket)):
        raise Invalid(f"ticket must look like tkt-<n>-<8 hex> (from `bench check`); got {ticket!r}")
    if not isinstance(baseline, bool):
        raise Invalid("baseline must be true or false")
    return {"ticket": ticket, "baseline": baseline}


def with_steering(request: dict, steering: dict) -> dict:
    """Add them to a normalized `log` request only when given, so requests
    without them hash (and stay idempotent) exactly as before."""
    if steering["baseline"]:
        if request["parents"]:
            raise Invalid("a declared baseline has no parents")
        request["baseline"] = True
    if steering["ticket"] is not None:
        request["ticket"] = steering["ticket"]
    return request


# --- helpers (caller holds the lock) ----------------------------------------------


def _entry_count(lane_records: list[dict]) -> int:
    return sum(1 for r in lane_records if r.get("type") == "lane")


def _sources(d, rec: dict) -> dict | None:
    """A lane's `--src` snapshot as {name: bytes}, read without the lock-taking Store methods."""
    from bench.store import artifact_dir_name

    src = [a for a in rec.get("artifacts") or [] if a.get("role") == "src"]
    if not src:
        return None
    out = {}
    for a in src:
        try:
            out[a["name"]] = (d / "artifacts" / artifact_dir_name(rec["id"]) / a["sha256"]).read_bytes()
        except OSError:
            continue
    return out


# --- log: the verdict hook ---------------------------------------------------------


def log_judge(request: dict, blobs: dict | None = None, root: bool = False):
    """The `judge(d, stale_seal, seal)` hook for `Store.log_sealed`.

    For a new lane: decides its verdict (`bench.directives.judge`) from the
    lanes, Directives and Tickets as they stand under the lock, and returns
    `{"_lane": stamp, "ticket"?}`. For an existing lane (a re-log): only the
    Ticket id is recorded on the Observation; the lane keeps its verdict.
    `root`: an imported row that declared a root (ticket 05) counts as a
    declared baseline.
    """
    ticket_id = request.get("ticket")
    baseline = bool(request.get("baseline") or root)

    def judge(d, stale, seal) -> dict:
        records = _read_jsonl(d / "lanes.jsonl")
        by_id = dm.lane_index(records)
        obs_fields = {"ticket": ticket_id} if ticket_id is not None else {}
        if request["id"] in by_id:
            return obs_fields
        dir_records = _read_jsonl(d / "directives.jsonl")
        folded = dm.fold_directives(dir_records)
        tickets = _read_jsonl(d / "tickets.jsonl")
        candidate = {"id": request["id"], "parents": request["parents"], "family": request["family"],
                     "baseline": baseline}
        kin = _kin(d, request, blobs or {}, by_id)
        result = dm.judge(candidate, by_id, folded, ticket_id=ticket_id,
                          ticket=dm.find_ticket(tickets, ticket_id) if ticket_id else None,
                          seal=seal, stale_seal=stale, kin=kin)
        return {"_lane": dm.lane_stamp(result, dm.directive_rev(dir_records), baseline), **obs_fields}

    return judge


def _kin(d, request: dict, blobs: dict, by_id: dict):
    """The `kin(cut)` callable for `judge`, or None when the log has no `--src`."""
    src = [a for a in request.get("artifacts") or [] if a["role"] == "src"]
    if not src:
        return None
    candidate = dm.kin_tokens({a["name"]: blobs[a["sha256"]] for a in src if a["sha256"] in blobs})
    if not candidate:
        return None
    threshold = kin_threshold()
    parents = []
    for pid in request["parents"]:
        if pid in by_id:
            parents.append(dm.kin_tokens(_sources(d, by_id[pid])))
    ancestors, _ = dm.closure(request["parents"], by_id)
    cache: dict[str, list[str]] = {}

    def kin(cut: dict):
        lanes = []
        for lane_id in dm.kin_candidates(cut, by_id, exclude=ancestors):
            if lane_id not in cache:
                cache[lane_id] = dm.kin_tokens(_sources(d, by_id[lane_id]))
            lanes.append((lane_id, cache[lane_id]))
        return dm.best_kin(candidate, lanes, parents, threshold)

    return kin


# --- check: preflight + Ticket ----------------------------------------------------------


def check(store, slug: str, candidate: dict, contract: list | None) -> dict:
    """`bench check`: the preflight verdict now and, when allowed, a new
    Ticket binding `(slab, seal, id, parents, family, directive_rev)`.

    `contract`: the CLI's fresh Contract hashes (None: no Seal check)."""
    d = store.require(slug)
    with store._lock(slug):
        seals = _read_jsonl(d / "seals.jsonl")
        active_seal = seals[-1] if seals else None
        drift = seal_drift(active_seal, contract) if contract is not None and active_seal is not None else None
        records = _read_jsonl(d / "lanes.jsonl")
        by_id = dm.lane_index(records)
        dir_records = _read_jsonl(d / "directives.jsonl")
        folded = dm.fold_directives(dir_records)
        result = dm.preflight(candidate, by_id, folded, seal_drift=drift)
        rev = dm.directive_rev(dir_records)
        ticket = None
        if result["allowed"]:
            tickets = _read_jsonl(d / "tickets.jsonl")
            number = len(tickets) + 1
            seal_no = active_seal["seal"] if active_seal else None
            digest = hashlib.sha256(repr((slug, number, candidate["id"], sorted(candidate["parents"]),
                                          candidate["family"], seal_no, rev)).encode("utf-8")).hexdigest()
            ticket = {"type": "ticket", "ticket": f"tkt-{number}-{digest[:8]}", "slab": slug,
                      "id": candidate["id"], "parents": candidate["parents"], "family": candidate["family"],
                      "baseline": candidate["baseline"], "wave": candidate.get("wave"), "seal": seal_no,
                      "directive_rev": rev, "verdict": result["verdict"],
                      "at_entry": _entry_count(records), "ts": _now()}
            _append_jsonl(d / "tickets.jsonl", ticket)
        return {**result, "ticket": ticket, "directive_rev": rev,
                "seal": active_seal["seal"] if active_seal else None}


# --- Send / Resolve / Reopen (the user's) -----------------------------------------------


def send(store, slug: str, drafts, batch: str | None = None) -> dict:
    """Commit a drafted batch atomically: one `send` record, `directive_rev` + 1.

    `batch`: the page's id for this batch; re-sending it (a retry) returns
    the record already written (`idempotent: True`). A Tier draft freezes the
    exact family ids that Tier holds now."""
    d = store.require(slug)
    with store._lock(slug):
        dir_records = _read_jsonl(d / "directives.jsonl")
        if batch is not None:
            done = next((r for r in dir_records if r.get("type") == "send" and r.get("batch") == batch), None)
            if done is not None:
                return {"record": done, "idempotent": True}
        records = _read_jsonl(d / "lanes.jsonl")
        by_id = dm.lane_index(records)
        layout = tiers_mod.normalize(_read_json(d / "tiers.json", {}))
        logged = {r.get("family") for r in by_id.values()}

        def tier_families(name):
            return tiers_mod.families_of(layout, name, logged)

        try:
            items = dm.normalize_batch(drafts, set(by_id), tier_families, dm.next_directive_number(dir_records))
            # Ticket 11: freeze each Pin's deadline and each Comment's slab and Seal.
            dm.pins.stamp_batch(items, slug=slug, lane_records=records,
                                chapters=_read_jsonl(d / "chapters.jsonl"), seals=_read_jsonl(d / "seals.jsonl"))
        except dm.DraftError as exc:
            raise Invalid(str(exc)) from None
        record = {"type": "send", "rev": dm.directive_rev(dir_records) + 1, "at_entry": _entry_count(records),
                  "batch": batch, "directives": items, "ts": _now()}
        _append_jsonl(d / "directives.jsonl", record)
        return {"record": record, "idempotent": False}


def transition(store, slug: str, directive_id: str, action: str) -> dict:
    """Resolve (active -> resolved) or Reopen (resolved -> active) one
    Directive; each advances `directive_rev`. Lanes already stamped keep
    their verdicts."""
    assert action in ("resolve", "reopen")
    d = store.require(slug)
    with store._lock(slug):
        dir_records = _read_jsonl(d / "directives.jsonl")
        current = next((x for x in dm.fold_directives(dir_records) if x["id"] == directive_id), None)
        if current is None:
            raise NotFound(f"no directive {directive_id!r} on slab {slug!r}")
        wanted = "active" if action == "resolve" else "resolved"
        if current["status"] != wanted:
            raise Conflict(f"directive {directive_id} is {current['status']}; only a{'n' if wanted == 'active' else ''} "
                           f"{wanted} directive can be {'resolved' if action == 'resolve' else 'reopened'}")
        records = _read_jsonl(d / "lanes.jsonl")
        record = {"type": action, "directive_id": directive_id, "rev": dm.directive_rev(dir_records) + 1,
                  "at_entry": _entry_count(records), "ts": _now()}
        _append_jsonl(d / "directives.jsonl", record)
        after = next(x for x in dm.fold_directives(dir_records + [record]) if x["id"] == directive_id)
        return {"record": record, "directive": after}


# --- pull delivery --------------------------------------------------------------------


def deliver(store, slug: str, via: str) -> dict:
    """The standing Directives for an agent pull (`via`: steer, check or
    log). Records, append-only, the first delivery of each active Directive
    (`delivered at entry k`). Returns `{directive_rev, directives,
    delivered_now}`."""
    d = store.require(slug)
    with store._lock(slug):
        dir_records = _read_jsonl(d / "directives.jsonl")
        folded = dm.fold_directives(dir_records)
        fresh = dm.undelivered(folded)
        lane_records = _read_jsonl(d / "lanes.jsonl")
        if fresh:
            record = {"type": "delivery", "directive_ids": fresh, "via": via,
                      "rev": dm.directive_rev(dir_records),
                      "at_entry": _entry_count(lane_records), "ts": _now()}
            _append_jsonl(d / "directives.jsonl", record)
            dir_records.append(record)
        # Ticket 11: Pins carry their derived status (from the lanes as they stand now).
        return {"directive_rev": dm.directive_rev(dir_records), "directives": dm.standing(dir_records, lane_records),
                "delivered_now": fresh}
