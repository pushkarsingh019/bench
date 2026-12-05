"""Ticket 07 routes: Chapters (agent seam) and the slab view with `?as_of=k`
(user seam). Wired by one line each in `api_agent.ROUTES` and
`api_ui.get_slab`.

* `POST /api/agent/slabs/{slug}/chapters` — append an agent Chapter
  (`bench.chapters`); broadcasts `chapter_added` unless it was an exact retry.
* `GET /api/ui/slabs/{slug}[?as_of=k]` — the full projection. With `as_of`,
  the same shape rebuilt from `projection.slab_as_of(slab, k)`, plus
  `as_of: k`, `as_of_lane` (entry k's lane id) and `live_entry_count`; the
  live view carries `as_of: null`.

Stratigraphy needs the `--src` tokens of each lane, which come from bytes;
`slab_for_projection` derives them here (the daemon reads its own store,
never a project file) and hands them to the pure projection as plain data.
Snapshots are immutable, so each lane's tokens are computed once per daemon
and cached by the content hashes involved.
"""

from __future__ import annotations

import threading

from bench import axes, honesty, machine, probes, probing, projection, stratigraphy
from bench.chapters import normalize_chapter
from bench.store import Invalid
from bench.temporal import live_entry_count

_cache: dict = {}
_cache_lock = threading.Lock()


def _src_shas(record: dict) -> tuple:
    return tuple(sorted((a["name"], a["sha256"]) for a in record.get("artifacts") or [] if a.get("role") == "src"))


def src_tokens(store, slug: str, lane_records: list[dict]) -> dict:
    """`{lane_id: [src tokens]}` for every lane holding a `--src` snapshot."""
    by_id = {r["id"]: r for r in lane_records if r.get("type") == "lane"}
    out = {}
    for lane_id, record in by_id.items():
        own = _src_shas(record)
        if not own:
            continue
        basis = stratigraphy.src_basis(record, by_id)
        key = (slug, lane_id, own, basis, _src_shas(by_id[basis]) if basis else ())
        with _cache_lock:
            cached = _cache.get(key)
        if cached is None:
            old = store.sources(slug, basis) if basis else None
            cached = stratigraphy.src_tokens(old, store.sources(slug, lane_id))
            with _cache_lock:
                _cache[key] = cached
        out[lane_id] = cached
    return out


def slab_for_projection(store, slug: str) -> dict:
    """`Store.read(slug)` plus `src_tokens` and `src_texts`, ready for `project_slab`."""
    slab = store.read(slug)
    slab["src_tokens"] = src_tokens(store, slug, slab["lane_records"])
    src_texts = axes.load_src_texts(store, slug, slab["lane_records"])  # ticket 14
    slab["machines"] = machine.load_slab_machines(store, slug, slab["lane_records"])  # ticket 15
    slab["src_texts"] = machine.load_src_texts_for_machines(
        store, slug, slab["lane_records"], existing=src_texts
    )  # ticket 15
    slab["predictions"] = probing.load_slab_predictions(store, slug, slab["lane_records"])  # ticket 16
    slab["probes"] = probes.load_slab_probes(store, slug, slab["lane_records"])  # ticket 17
    return slab


def _as_of_param(query: dict):
    values = query.get("as_of") or []
    if not values or values[0] == "":
        return None
    raw = values[0]
    try:
        k = int(raw)
    except ValueError:
        raise Invalid(f"as_of must be an entry index (a whole number); got {raw!r}") from None
    return k


def slab_view(app, params, body, query):
    """`GET /api/ui/slabs/{slug}[?as_of=k]`."""
    slug = params["slug"]
    slab = slab_for_projection(app.store, slug)
    try:
        twin_threshold = honesty.parse_threshold_param(query)
    except ValueError as exc:
        raise Invalid(str(exc)) from None
    if twin_threshold is not None:
        slab["baseline_twin_threshold"] = twin_threshold
    k = _as_of_param(query)
    if k is None:
        view = projection.project_slab(slab)
        view["as_of"] = None
        return 200, view
    entries = live_entry_count(slab)
    if not 1 <= k <= entries:
        raise Invalid(f"as_of must be an entry index from 1 to {entries}; got {k}")
    view = projection.project_slab(projection.slab_as_of(slab, k))
    view["as_of"] = k
    view["as_of_lane"] = next(r["id"] for r in slab["lane_records"]
                              if r.get("type") == "lane" and r.get("entry_index") == k)
    view["live_entry_count"] = entries
    return 200, view


def post_chapter(app, params, body, query):
    """`POST /api/agent/slabs/{slug}/chapters`: append one agent Chapter."""
    slug = params["slug"]
    request = normalize_chapter(body)
    result = app.store.append_chapter(slug, request)
    chapter = {k: v for k, v in result["chapter"].items() if k != "request_hash"}
    summary = projection.slab_summary(app.store.read(slug))
    if not result["idempotent"]:
        app.events.publish("chapter_added", {"slug": slug, "chapter": chapter, "summary": summary})
    return 200, {"chapter": chapter, "idempotent": result["idempotent"], "slab": summary}
