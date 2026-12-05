"""The agent seam: `/api/agent/*`.

The agent's authority ends at appending Lanes, Observations and Chapters.
Nothing here writes Tiers or Directives — those live in `bench.api_ui`.

Each route is one line in `ROUTES`; each handler takes
`(app, params, body, query)` and returns `(status, payload)`. Handlers stay
thin: validate with `bench.store`, write with `app.store`, derive with
`bench.projection`.
"""

from __future__ import annotations

from bench import api_export, api_import, api_steer, api_temporal, projection
from bench.steering import log_judge, take_steering, with_steering  # ticket 10
from bench.store import normalize_log, normalize_open, take_artifacts, take_seal_check, with_artifacts


def open_slab(app, params, body, query):
    request = normalize_open(body)
    result = app.store.open_slab(request)
    slab = app.store.read(request["slug"])
    summary = projection.slab_summary(slab)
    # Ticket 02: tell every open tab (after the write, outside the lock).
    if result["created"]:
        app.events.publish("slab_opened", {"slug": request["slug"], "summary": summary})
    elif result.get("seal_opened"):
        app.events.publish("seal_opened", {"slug": request["slug"], "seal": result["seal_opened"],
                                           "summary": summary})
    return 200, {
        "created": result["created"],
        "slab": summary,
        "seal": slab["seals"][-1] if slab["seals"] else None,
        "seal_opened": result.get("seal_opened"),
    }


def log_lane(app, params, body, query):
    slug = params["slug"]
    check = take_seal_check(body)  # ticket 02: pops `contract`/`re_seal` first
    taken = take_artifacts(body)   # ticket 04: pops `src`/`diff`/`fig` bytes
    flags = take_steering(body)    # ticket 10: pops `ticket`/`baseline`
    request = with_steering(with_artifacts(normalize_log(body), taken), flags)
    result = app.store.log_sealed(slug, request, check, blobs=taken["blobs"],
                                  judge=log_judge(request, taken["blobs"]))  # ticket 10: verdict under the lock
    slab = app.store.read(slug)
    lanes = projection.fold_lanes(slab["lane_records"])
    standing = projection.frontier_and_spine(lanes, slab["seals"], slab["meta"])
    lane = next(lane for lane in standing["lanes"] if lane["id"] == request["id"])
    response = {
        "lane": lane,
        "observation": {k: v for k, v in result["observation"].items() if k not in ("type", "request_hash")},
        "created": result["created"],
        "idempotent": result["idempotent"],
        "ignored_lane_fields": result.get("ignored_lane_fields", {}),
        "frontier": {"leader": standing["leader"], "lane_ids": standing["frontier"],
                     "active_seal": standing["active_seal"]},
        "entry_index": lane["entry_index"],
        "eval_count": projection.eval_count(lanes),
        "header": projection.multiplicity(slab["meta"], slab["seals"], lanes, slab["directives"]),
        "directives": projection.standing_directives(slab["directives"]),
        # Ticket 02: the Seal check (SPEC rule 1). `stale_seal` is null or
        # {seal, seal_hash, changed, missing}; the lane was still appended.
        "seal": result["observation"].get("seal"),
        "seal_opened": result.get("seal_opened"),
        "stale_seal": result.get("stale_seal"),
    }
    # Cross-Seal: this Observation was logged under a Seal other than the
    # lane's own. Appended and kept in history, but outside its estimate,
    # guards and holdout judgement. `cross_seal` is null or
    # {obs_index, seal, lane_seal}.
    logged = next((o for o in lane["observations"]
                   if o.get("obs_index") == result["observation"].get("obs_index")), {})
    response["observation"]["cross_seal"] = bool(logged.get("cross_seal"))
    response["cross_seal"] = ({"obs_index": logged.get("obs_index"), "seal": logged.get("seal"),
                               "lane_seal": lane["seal_scope"]} if logged.get("cross_seal") else None)
    _publish_log(app, slug, slab, result, lane)
    api_steer.log_response(app, slug, response, lane)  # ticket 10: verdict + pull delivery
    return 200, response


def _publish_log(app, slug, slab, result, lane):
    """Ticket 02: broadcast a real append (never an idempotent retry)."""
    summary = projection.slab_summary(slab)
    if result.get("seal_opened"):
        app.events.publish("seal_opened", {"slug": slug, "seal": result["seal_opened"], "summary": summary})
    if not result["idempotent"]:
        app.events.publish("lane_logged", {
            "slug": slug, "lane_id": lane["id"], "entry_index": lane["entry_index"],
            "created": result["created"], "obs_index": result["observation"].get("obs_index"),
            "stale_seal": bool(result.get("stale_seal")), "summary": summary, "lane": lane,
        })


def seal_status(app, params, body, query):
    """Ticket 02: the active Seal, so `bench log` knows which files to re-hash."""
    seal = app.store.current_seal(params["slug"])
    return 200, {"sealed": seal is not None, "seal": seal}


# Later tickets add: check (10), chapters (07), steer (10/12).
ROUTES = [
    ("POST", r"/api/agent/slabs/open", open_slab),
    ("POST", r"/api/agent/slabs/(?P<slug>[^/]+)/lanes", log_lane),
    ("POST", r"/api/agent/slabs/(?P<slug>[^/]+)/chapters", api_temporal.post_chapter),  # ticket 07
    ("GET", r"/api/agent/slabs/(?P<slug>[^/]+)/seal", seal_status),
    # Ticket 05: import / tail (handlers in bench.api_import).
    ("GET", r"/api/agent/slabs/(?P<slug>[^/]+)/column-map", api_import.get_column_map),
    ("POST", r"/api/agent/slabs/(?P<slug>[^/]+)/column-map", api_import.save_column_map),
    ("POST", r"/api/agent/slabs/(?P<slug>[^/]+)/import", api_import.import_rows),
    *api_steer.AGENT_ROUTES,  # ticket 10: check, steer (read/preflight only; never writes a Directive)
    *api_export.ROUTES,  # ticket 12: export (read-only)
]
