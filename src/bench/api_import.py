"""Ticket 05: the agent-seam routes behind `bench import` and `bench tail`.

The CLI reads the ledger and maps each row (`bench.importer`); the daemon
never opens the file. These handlers follow `bench.api_agent`'s shape
(`(app, params, body, query) -> (status, payload)`) and are listed in its
`ROUTES`:

* `GET/POST /api/agent/slabs/{slug}/column-map` — the saved column map.
* `POST /api/agent/slabs/{slug}/import` — a batch of mapped rows,
  `{source, rows: [{line, key, root, request}], contract?}`. Every row gets
  an outcome, in order: `lane` (a new lane), `observation` (appended to an
  existing lane), `already_imported` (the slab holds its import key), or
  `invalid` (with the reason). A bad row never fails the batch; a malformed
  envelope is a 400.
"""

from __future__ import annotations

import re

from bench import projection
from bench.importer import normalize_column_map
from bench.steering import log_judge  # ticket 10: imported rows get verdicts too
from bench.store import Invalid, normalize_log, take_seal_check

MAX_ROWS = 1000


def get_column_map(app, params, body, query):
    return 200, {"column_map": app.store.column_map(params["slug"])}


def save_column_map(app, params, body, query):
    cmap = normalize_column_map(body.get("column_map"))
    return 200, {"column_map": app.store.save_column_map(params["slug"], cmap)}


def _envelope(body: dict) -> tuple[str | None, list[dict]]:
    unknown = set(body) - {"source", "rows", "contract"}
    if unknown:
        raise Invalid(f"unknown import field(s): {', '.join(sorted(unknown))}")
    source = body.get("source")
    if source is not None and not isinstance(source, str):
        raise Invalid("source must be a string")
    rows = body.get("rows")
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise Invalid(f"rows must be a list of at most {MAX_ROWS} rows")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("request"), dict):
            raise Invalid("each row needs a request object")
        if not re.fullmatch(r"[0-9a-f]{64}", str(row.get("key", ""))):
            raise Invalid("each row needs a 64-hex import key")
        if not isinstance(row.get("root", False), bool):
            raise Invalid("root must be true or false")
        if row.get("line") is not None and (isinstance(row["line"], bool) or not isinstance(row["line"], int)):
            raise Invalid("line must be an integer")
    return source, rows


def import_rows(app, params, body, query):
    slug = params["slug"]
    app.store.require(slug)
    check = take_seal_check(body)
    source, rows = _envelope(body)
    results, appended = [], []
    for row in rows:
        line = row.get("line")
        try:
            request = normalize_log(dict(row["request"]))
            if row.get("root") and request["parents"]:
                raise Invalid("a declared root has no parents")
        except Invalid as exc:
            results.append({"line": line, "id": row["request"].get("id"), "outcome": "invalid", "reason": str(exc)})
            continue
        imported = {"key": row["key"], "source": source, "line": line, "root": bool(row.get("root"))}
        result = app.store.log_sealed(slug, request, check, imported=imported,
                                      judge=log_judge(request, root=imported["root"]))
        if result["idempotent"]:
            outcome = "already_imported"
        else:
            outcome = "lane" if result["created"] else "observation"
            appended.append(result)
        entry = {"line": line, "id": request["id"], "outcome": outcome,
                 "entry_index": result["lane"]["entry_index"],
                 "obs_index": result["observation"].get("obs_index")}
        if result.get("ignored_lane_fields"):
            entry["ignored_lane_fields"] = result["ignored_lane_fields"]
        if result.get("stale_seal"):
            entry["stale_seal"] = True
        results.append(entry)

    slab = app.store.read(slug)
    lanes = projection.fold_lanes(slab["lane_records"])
    summary = projection.slab_summary(slab)
    if appended:
        # One event per batch, not per row: a 351-row ledger must not flood a
        # tab's SSE backlog. Tabs refetch the projection on any event.
        last = appended[-1]
        lane = next(lane for lane in lanes if lane["id"] == last["lane"]["id"])
        app.events.publish("lane_logged", {
            "slug": slug, "lane_id": lane["id"], "entry_index": lane["entry_index"],
            "created": last["created"], "obs_index": last["observation"].get("obs_index"),
            "stale_seal": bool(last.get("stale_seal")), "summary": summary, "lane": lane,
            "imported": {"lanes": sum(1 for r in appended if r["created"]),
                         "observations": sum(1 for r in appended if not r["created"])},
        })
    counts = {"lane": 0, "observation": 0, "already_imported": 0, "invalid": 0}
    for r in results:
        counts[r["outcome"]] += 1
    return 200, {
        "results": results,
        "counts": counts,
        "entry_count": projection.entry_count(lanes),
        "eval_count": projection.eval_count(lanes),
        "header": summary["header"],
    }
