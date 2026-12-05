"""The user seam: `/api/ui/*`, read by the browser.

The user's authority owns Tiers, Directives and Resolution; those writes land
here (tickets 06, 10, 11), never under `/api/agent/*`, and the CLI never calls
these routes.

Same shape as `bench.api_agent`: one line per route in `ROUTES`, handlers take
`(app, params, body, query)` and return `(status, payload)`.
"""

from __future__ import annotations

from bench import axes, honesty, machine, pairs, probes, probing, projection, sense
from bench.store import Invalid
from bench import api_lens  # ticket 09: the 2D Lens route
from bench import api_steer  # ticket 10: Send / Resolve / Reopen / cut-preview


def list_slabs(app, params, body, query):
    return 200, {"slabs": [projection.slab_summary(app.store.read(s)) for s in app.store.slugs()]}


def get_slab(app, params, body, query):
    # Ticket 07: `?as_of=k` and the `--src` tokens Stratigraphy needs (bench.api_temporal).
    from bench import api_temporal
    return api_temporal.slab_view(app, params, body, query)


# --- 04: snapshotted artifacts and the `--src` diff ---------------------------

#: Headers on every served artifact. Logged files are untrusted: never sniffed
#: into HTML, and an SVG opened directly runs no script (CSP sandbox).
ARTIFACT_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}


def artifact_content_type(desc: dict) -> str:
    """An allowlisted type: PNG/SVG for figures (sniffed at log time), JSON for
    machine/pred JSON snapshots, plain text for text sources and diffs,
    octet-stream for anything binary."""
    if desc["role"] == "fig" and desc.get("media_type") in ("image/png", "image/svg+xml"):
        return desc["media_type"]
    if desc.get("media_type") == "application/json":
        return "application/json; charset=utf-8"
    if desc.get("media_type") == "text/plain":
        return "text/plain; charset=utf-8"
    return "application/octet-stream"


def get_artifact(handler, params, query):
    """`GET /api/ui/slabs/{slug}/artifact/{lane_id}/{role}/{name}`: one snapshot's bytes."""
    found = handler.app.store.artifact(params["slug"], params["lane_id"], params["name"])
    if found is None:
        return handler._error(404, f"lane {params['lane_id']!r} has no artifact {params['name']!r}")
    desc, data = found
    handler.send_response(200)
    handler.send_header("Content-Type", artifact_content_type(desc))
    handler.send_header("Content-Length", str(len(data)))
    filename = desc["name"].rsplit("/", 1)[-1].encode("ascii", "replace").decode().replace('"', "_")
    disposition = (
        "inline"
        if desc["role"] == "fig" or desc.get("media_type") in ("text/plain", "application/json")
        else "attachment"
    )
    handler.send_header("Content-Disposition", f'{disposition}; filename="{filename}"')
    for name, value in ARTIFACT_HEADERS.items():
        handler.send_header(name, value)
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(data)


get_artifact.raw = True


def _one(query, key):
    values = query.get(key) or []
    return values[0] if values and values[0] != "" else None


def src_diff(app, params, body, query):
    """`GET /api/ui/slabs/{slug}/diff?a=ID1&b=ID2`: the unified `--src` diff
    from lane `a` to lane `b` (any two lanes). Without `a`, `a` is `b`'s
    primary parent (SPEC rule 6's default). Ticket 08: plus the pair
    comparison "What did this branch buy?" (`bench.pairs.compare_lanes`:
    status, score delta, guard transitions, slice presence, paired
    win/tie/loss, top movers, leave-one-slice-out stability)."""
    slug = params["slug"]
    b = _one(query, "b")
    if b is None:
        raise Invalid("diff needs ?b=LANE_ID (and optionally ?a=LANE_ID)")
    slab = app.store.read(slug)
    by_id = {r["id"]: r for r in slab["lane_records"] if r.get("type") == "lane"}
    if b not in by_id:
        return 404, {"error": f"no lane {b!r} on slab {slug!r}"}
    a = _one(query, "a")
    basis = None
    if a is None:
        basis = projection.primary_parent_basis(by_id[b].get("parents") or [], by_id)
        a = basis["parent"]
    elif a not in by_id:
        return 404, {"error": f"no lane {a!r} on slab {slug!r}"}
    old = app.store.sources(slug, a) if a in by_id else None
    new = app.store.sources(slug, b)
    diff = projection.unified_src_diff(old, new, a or "a", b)
    if basis is not None and basis["status"] != "ok":
        diff["status"] = basis["status"]
    elif a is None:
        diff["status"] = "no_parent"
    # Ticket 08: the pair comparison, over assessed lanes (Seal scope, estimate,
    # guard results). `a` absent or never logged: b's facts and a status only.
    meta = slab["meta"]
    try:
        twin_threshold = honesty.parse_threshold_param(query)
    except ValueError as exc:
        raise Invalid(str(exc)) from None
    assessed_list = projection.assess_lanes(
        projection.fold_lanes(slab["lane_records"]), slab["seals"], meta.get("guards") or [])
    for lane in assessed_list:
        lane["tier"] = projection.tier_of(lane, slab["tiers"])
    timeline = projection.eval_timeline(slab["lane_records"])
    segments = projection.wave_segments(assessed_list, timeline, projection.chapter_starts(slab["chapters"]))
    assessed = {lane["id"]: lane for lane in assessed_list}
    for seg in segments:
        for lane_id in seg["lane_ids"]:
            assessed[lane_id]["wave_key"] = seg["key"]
            assessed[lane_id]["wave_label"] = seg["label"]
    src_texts = axes.load_src_texts(app.store, slug, slab["lane_records"])
    pair = pairs.compare_lanes(
        assessed.get(a) if a is not None else None, assessed[b], meta.get("direction") or "max",
        meta.get("epsilon") or 0.0, assessed, "no_parent" if a is None else "parent_not_logged",
        src_texts=src_texts, guards=meta.get("guards") or [])
    probing.enrich_pair_diff(app, slug, a, b, slab, assessed, pair)  # ticket 16
    probes.enrich_pair_diff(app, slug, a, b, slab, assessed, pair)  # ticket 17
    machine.enrich_pair_diff(app, slug, a, b, slab, pair, src_texts=src_texts)  # ticket 15
    pair = honesty.enrich_pair(
        pair, assessed.get(a) if a is not None else None, assessed[b], assessed_list, meta,
        baseline_threshold=twin_threshold)  # ticket 13
    return 200, {"a": a, "b": b, "basis": basis, "src_diff": diff, **pair}


# --- 06: the user's Tier layout ------------------------------------------------


def update_tiers(app, params, body, query):
    """`POST /api/ui/slabs/{slug}/tiers`: one Tier edit (see `bench.tiers` for
    the ops). Optional `rev`: the layout revision the edit was made against;
    a stale one is a 409 carrying the current layout. Broadcasts
    `tiers_updated`. Never touches a lane's logged `family`."""
    slug = params["slug"]
    op = {k: v for k, v in body.items() if k != "rev"}
    rev = body.get("rev")
    if rev is not None and (not isinstance(rev, int) or isinstance(rev, bool)):
        raise Invalid("rev must be a whole number")
    result = app.store.update_tiers(slug, op, rev)
    if result["conflict"]:
        return 409, {"error": "the tier layout changed since it was read; reload and retry",
                     "tier_layout": result["layout"]}
    slab = app.store.read(slug)
    lanes = projection.fold_lanes(slab["lane_records"])
    groups = projection.group_by_tier(lanes, result["layout"])
    app.events.publish("tiers_updated", {"slug": slug, "rev": result["layout"]["rev"], "op": op.get("op"),
                                         "summary": projection.slab_summary(slab)})
    return 200, {"tier_layout": result["layout"], "tiers": groups}


# Later tickets add: directives/send, resolve, reopen,
# cut-preview (10-11); ticket 08 extends `src_diff` into the pair comparison.
ROUTES = [
    ("GET", r"/api/ui/slabs", list_slabs),
    ("GET", r"/api/ui/slabs/(?P<slug>[^/]+)", get_slab),
    ("GET", r"/api/ui/slabs/(?P<slug>[^/]+)/artifact/(?P<lane_id>[^/]+)/(?P<name>(?:src|diff|fig|pred|machine|probe)/.+)", get_artifact),
    ("GET", r"/api/ui/slabs/(?P<slug>[^/]+)/diff", src_diff),
    ("GET", r"/api/ui/slabs/(?P<slug>[^/]+)/trace", probing.get_trace),  # ticket 16
    ("POST", r"/api/ui/slabs/(?P<slug>[^/]+)/tiers", update_tiers),
    ("GET", r"/api/ui/slabs/(?P<slug>[^/]+)/lens", api_lens.lens),  # ticket 09
    *api_steer.UI_ROUTES,  # ticket 10: cut-preview, directives/send, directives/{did}/resolve|reopen
    *sense.UI_ROUTES,  # ticket 18: private Mechanism Map & opt-in Probe Wagers (user-seam only)
]
