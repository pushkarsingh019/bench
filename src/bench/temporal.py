""""As of this lane" (ticket 07): the slab exactly as it stood at entry k.

Pure. `slab_as_of(slab, k)` truncates every record stream of a slab dict (the
shape `Store.read()` returns) to what existed at entry `k`, and returns a
slab dict of the same shape, so the ordinary `projection.project_slab`
reconstructs the Frontier, Spine, eval count, multiplicity header, Chapters,
Stratigraphy and standing Directives as they were, with no special case.
It is re-exported as `projection.slab_as_of`.

Entry k's moment is "after lane k was created, before lane k+1 was". The
cut, per stream:

* `lane_records` — cut by position, at the first `lane` record whose
  `entry_index > k`. Observations appended later to an earlier lane come
  later in the append-only stream, so they fall after the cut: a holdout
  logged after lane k+1 is not known as of k, one logged between lanes k and
  k+1 is.
* `seals` — those with `started_at_entry <= k` (a Seal opened for lane k+1
  belongs to k+1).
* `chapters` — those with `at_entry <= k` (a Chapter's `at_entry` is the
  first entry it heads, so one stamped after lane k begins at k+1).
* `directives`, `tickets` and any other list of records (ticket 10 and
  later) — those whose `at_entry` (the slab's entry count when the record
  was written) is `<= k`; then the ordinary fold yields the Directives
  standing at k. A record without an integer `at_entry` is placed by its
  `ts`: kept if it was written before lane k+1 was created. A record with
  neither is kept only when `k` is the latest entry (it cannot be placed).
* `src_tokens` (`{lane_id: [...]}`, stratigraphy input) — the lanes kept.
* `meta` and `tiers` pass through: the Contract identity is fixed and the
  Tier layout is a mutable display choice, not history, so the as-of view
  uses the live layout.

Unknown keys pass through unchanged. The input is never mutated.
"""

from __future__ import annotations

#: Keys passed through untouched (identity and the live display layout).
PASS_THROUGH = ("meta", "tiers")


def lane_cut(lane_records: list[dict], k: int) -> int:
    """Index of the first `lane` record with `entry_index > k` (or the length)."""
    for i, rec in enumerate(lane_records):
        if rec.get("type") == "lane" and (rec.get("entry_index") or 0) > k:
            return i
    return len(lane_records)


def _known_at(record, k: int, cutoff_ts, latest: bool) -> bool:
    if not isinstance(record, dict):
        return latest
    at = record.get("at_entry")
    if isinstance(at, int) and not isinstance(at, bool):
        return at <= k
    ts = record.get("ts")
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return cutoff_ts is None or ts < cutoff_ts
    return latest


def slab_as_of(slab: dict, k: int) -> dict:
    """The slab dict as it stood at entry `k` (see the module docstring)."""
    if isinstance(k, bool) or not isinstance(k, int) or k < 0:
        raise ValueError(f"as-of entry must be a whole number >= 0; got {k!r}")
    records = list(slab.get("lane_records") or [])
    cut = lane_cut(records, k)
    prefix = records[:cut]
    following = records[cut] if cut < len(records) else None
    cutoff_ts = following.get("ts") if following else None
    latest = following is None
    kept_ids = {r["id"] for r in prefix if r.get("type") == "lane"}
    out: dict = {}
    for key, value in slab.items():
        if key in PASS_THROUGH:
            out[key] = value
        elif key == "lane_records":
            out[key] = prefix
        elif key == "seals":
            out[key] = [s for s in value or [] if (s.get("started_at_entry") or 1) <= k]
        elif key == "chapters":
            out[key] = [c for c in value or [] if _known_at(c, k, cutoff_ts, latest)]
        elif key in ("src_tokens", "probes", "predictions", "machines"):
            out[key] = {i: t for i, t in (value or {}).items() if i in kept_ids}
        elif isinstance(value, list):
            out[key] = [r for r in value if _known_at(r, k, cutoff_ts, latest)]
        else:
            out[key] = value
    return out


def live_entry_count(slab: dict) -> int:
    return sum(1 for r in slab.get("lane_records") or [] if r.get("type") == "lane")
