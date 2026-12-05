"""Ticket 12: the read-only routes behind `bench export`.

* `GET /api/agent/slabs/{slug}/export` — everything logged on the slab (raw
  records), the UI projection, the folded and annotated Directives, the
  Stratigraphy summary, and one entry per snapshotted artifact.
* `GET /api/agent/slabs/{slug}/export/artifact/{lane_id}/{role}/{name}` —
  one snapshot's bytes, for any artifact role (looked up by descriptor, so
  kinds later tickets add are exported too).

Nothing here writes. A user-private `sense.json` is never part of the store
read and is never served.
"""

from __future__ import annotations

import time

from bench import directives as dm
from bench import projection
from bench.api_temporal import slab_for_projection

FORMAT_VERSION = 1


def export(app, params, body, query):
    slug = params["slug"]
    raw = app.store.read(slug)
    view = projection.project_slab(slab_for_projection(app.store, slug))
    artifacts = []
    for record in raw["lane_records"]:
        if record.get("type") != "lane":
            continue
        for desc in record.get("artifacts") or []:
            artifacts.append({"lane": record["id"], **desc})
    return 200, {
        "format_version": FORMAT_VERSION,
        "slab": slug,
        "exported_at": time.time(),
        "ledger": {
            "meta": raw["meta"],
            "tiers": raw["tiers"],
            "lanes": raw["lane_records"],
            "seals": raw["seals"],
            "chapters": raw["chapters"],
            "directives": raw["directives"],
            "tickets": raw["tickets"],
        },
        "projection": view,
        "directives": dm.pins.annotate(dm.fold_directives(raw["directives"]), raw["lane_records"]),
        "stratigraphy": view.get("stratigraphy"),
        "artifacts": artifacts,
    }


def export_artifact(handler, params, query):
    """Raw bytes of one snapshot, any role."""
    found = handler.app.store.artifact(params["slug"], params["lane_id"], params["name"])
    if found is None:
        return handler._error(404, f"lane {params['lane_id']!r} has no artifact {params['name']!r}")
    _desc, data = found
    handler.send_response(200)
    handler.send_header("Content-Type", "application/octet-stream")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(data)


export_artifact.raw = True


ROUTES = [
    ("GET", r"/api/agent/slabs/(?P<slug>[^/]+)/export", export),
    ("GET", r"/api/agent/slabs/(?P<slug>[^/]+)/export/artifact/(?P<lane_id>[^/]+)/(?P<name>[^/]+/.+)",
     export_artifact),
]
