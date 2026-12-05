"""Ticket 10: the steering routes, on both seams.

Agent seam (listed in `bench.api_agent.ROUTES`; read and preflight only, no
agent route writes, edits or resolves a Directive):

* `POST /api/agent/slabs/{slug}/check` — `bench check`: preflight verdict,
  a Ticket when allowed, and the standing Directives.
* `GET  /api/agent/slabs/{slug}/steer` — `bench steer`: the standing
  Directives (plain pull; `?after_rev=N` reports `changed`; ticket 12 adds
  `?wait=1` long-polling on `steer_changed(app)`).
* `log_response(...)` — what `bench log`'s route adds to its response
  (verdict, reasons, standing Directives).

User seam (listed in `bench.api_ui.ROUTES`):

* `POST /api/ui/slabs/{slug}/cut-preview` — Cut Reach Preview of drafts.
* `POST /api/ui/slabs/{slug}/directives/send` — Send a drafted batch.
* `POST /api/ui/slabs/{slug}/directives/{did}/resolve` and `/reopen`.

Every pull (`steer`, `check`, `log`) records the first delivery of each
active Directive (`bench.steering.deliver`).
"""

from __future__ import annotations

import threading

from bench import directives as dm
from bench import projection, steering, tiers as tiers_mod
from bench.store import Invalid, normalize_log, take_seal_check

CHECK_FIELDS = {"id", "parents", "family", "wave"}


def steer_changed(app) -> threading.Condition:
    """Notified (under its own lock) after every Send, Resolve and Reopen.
    Ticket 12's `?wait=1` waits on it, re-reading `directive_rev` on wake."""
    cond = getattr(app, "_steer_changed", None)
    if cond is None:
        cond = app._steer_changed = threading.Condition()
    return cond


def _notify(app) -> None:
    cond = steer_changed(app)
    with cond:
        cond.notify_all()


def _summary(app, slug: str) -> dict:
    return projection.slab_summary(app.store.read(slug))


def _deliver(app, slug: str, via: str) -> dict:
    pulled = steering.deliver(app.store, slug, via)
    if pulled["delivered_now"]:
        app.events.publish("directives_delivered", {"slug": slug, "directive_ids": pulled["delivered_now"],
                                                    "via": via, "summary": _summary(app, slug)})
    return pulled


# --- agent seam ---------------------------------------------------------------------


def check(app, params, body, query):
    slug = params["slug"]
    app.store.require(slug)
    seal_check = take_seal_check(body)
    if seal_check["re_seal"]:
        raise Invalid("check never re-seals; run `bench open` (or `bench log --re-seal`) to open a new Seal")
    flags = steering.take_steering(body)
    if flags["ticket"] is not None:
        raise Invalid("check issues Tickets; it does not take one")
    unknown = set(body) - CHECK_FIELDS
    if unknown:
        raise Invalid(f"unknown check field(s): {', '.join(sorted(unknown))}")
    request = normalize_log(body)
    if flags["baseline"] and request["parents"]:
        raise Invalid("a declared baseline has no parents")
    candidate = {"id": request["id"], "parents": request["parents"], "family": request["family"],
                 "wave": request["wave"], "baseline": flags["baseline"]}
    result = steering.check(app.store, slug, candidate, seal_check["contract"])
    if result["ticket"] is not None:
        app.events.publish("ticket_issued", {"slug": slug, "ticket": result["ticket"]["ticket"],
                                             "lane_id": candidate["id"], "summary": _summary(app, slug)})
    pulled = _deliver(app, slug, "check")
    ticket = {k: v for k, v in result["ticket"].items() if k != "type"} if result["ticket"] else None
    return 200, {
        "slab": slug, "id": candidate["id"], "allowed": result["allowed"], "verdict": result["verdict"],
        "reasons": result["reasons"], "relog": result["relog"], "ticket": ticket, "seal": result["seal"],
        "directive_rev": pulled["directive_rev"], "directives": pulled["directives"],
    }


def _after_rev(query):
    raw = (query.get("after_rev") or [None])[0]
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except ValueError:
        raise Invalid("after_rev must be a whole number") from None


def steer_payload(app, slug: str, after_rev: int | None) -> dict:
    pulled = _deliver(app, slug, "steer")
    seal = app.store.current_seal(slug)
    return {"slab": slug, "seal": seal["seal"] if seal else None, "directive_rev": pulled["directive_rev"],
            "changed": after_rev is None or pulled["directive_rev"] > after_rev,
            "directives": pulled["directives"],
            # Ticket 12: Directives this pull delivered for the first time
            # (`bench steer --wait` reports them at once instead of waiting).
            "delivered_now": pulled["delivered_now"]}


#: Ticket 12: the longest one `?wait=1` request holds, in seconds.
MAX_WAIT_SECONDS = 60.0


def _wait_seconds(query) -> float:
    raw = (query.get("timeout") or [None])[0]
    if raw in (None, ""):
        return MAX_WAIT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        raise Invalid("timeout must be a number of seconds") from None
    if not value == value or value < 0:  # NaN or negative
        raise Invalid("timeout must be a number of seconds")
    return min(value, MAX_WAIT_SECONDS)


def _current_rev(app, slug: str) -> int:
    from bench.store import _read_jsonl

    return dm.directive_rev(_read_jsonl(app.store.require(slug) / "directives.jsonl"))


def wait_for_rev(app, slug: str, after_rev: int, seconds: float) -> None:
    """Block until the slab's `directive_rev` exceeds `after_rev`, or for
    `seconds`. Holds only `steer_changed(app)` (never a slab lock), so a
    waiter never blocks `bench log`; the request thread is a daemon thread,
    so it never blocks shutdown. The rev is re-read under the Condition and
    Send/Resolve/Reopen notify under it after writing, so no wakeup is lost;
    the short slices are belt and braces."""
    import time

    cond = steer_changed(app)
    deadline = time.monotonic() + seconds
    with cond:
        while _current_rev(app, slug) <= after_rev:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            cond.wait(min(remaining, 5.0))


def steer(app, params, body, query):
    slug = params["slug"]
    app.store.require(slug)
    after_rev = _after_rev(query)
    if (query.get("wait") or [""])[0] not in ("", "0", "false"):
        if after_rev is None:
            raise Invalid("wait=1 needs after_rev=N (the directive_rev you already have)")
        wait_for_rev(app, slug, after_rev, _wait_seconds(query))
    return 200, steer_payload(app, slug, after_rev)


def log_response(app, slug: str, response: dict, lane: dict) -> dict:
    """`bench log`'s steering fields: the lane's verdict (stamped when it was
    created; `violated` too once any Observation hit a stale Seal), its
    reasons and badges, and the standing Directives (recording delivery)."""
    pulled = _deliver(app, slug, "log")
    response.update({
        "verdict": lane.get("verdict"),
        "reasons": lane.get("verdict_reasons") or [],
        "pre_cut_ticket": lane.get("pre_cut_ticket") or [],
        "undeclared_kin_of": lane.get("undeclared_kin_of"),
        "ticket": {"id": lane["ticket"], "valid": lane.get("ticket_valid")} if lane.get("ticket") else None,
        "directive_rev": pulled["directive_rev"],
        "directives": pulled["directives"],
    })
    return response


# --- user seam -----------------------------------------------------------------------


def _preview_targets(draft, lane_ids: set, tier_families):
    try:
        if not isinstance(draft, dict) or draft.get("type") not in dm.DRAFT_NORMALIZERS:
            raise dm.DraftError(f"type must be one of {', '.join(dm.DRAFT_NORMALIZERS)}")
        return dm.DRAFT_NORMALIZERS[draft["type"]](draft, lane_ids, tier_families), None
    except dm.DraftError as exc:
        return None, str(exc)


def cut_preview(app, params, body, query):
    """Reach of every drafted Cut (by position) and of the whole draft batch.
    A draft that could not be sent carries `error` and reaches nothing."""
    slug = params["slug"]
    drafts = body.get("drafts")
    if not isinstance(drafts, list) or len(drafts) > 100:
        raise Invalid("cut-preview needs drafts: a list of at most 100 drafts")
    slab = app.store.read(slug)
    by_id = dm.lane_index(slab["lane_records"])
    layout = tiers_mod.normalize(slab["tiers"])
    logged = {r.get("family") for r in by_id.values()}
    items, errors = [], []
    for draft in drafts:
        item, error = _preview_targets(draft, set(by_id), lambda name: tiers_mod.families_of(layout, name, logged))
        items.append(item if item and item.get("type") == "cut" else {"targets": {}})
        errors.append(error)
    reach = dm.batch_reach(items, slab["lane_records"], slab.get("tickets") or [])
    for entry, error, item in zip(reach["drafts"], errors, items):
        if error:
            entry["error"] = error
        entry["source"] = item.get("source")
    reach["directive_rev"] = dm.directive_rev(slab["directives"])
    return 200, reach


def send(app, params, body, query):
    slug = params["slug"]
    unknown = set(body) - {"drafts", "batch"}
    if unknown:
        raise Invalid(f"unknown send field(s): {', '.join(sorted(unknown))}")
    batch = body.get("batch")
    if batch is not None and (not isinstance(batch, str) or not 0 < len(batch) <= 64):
        raise Invalid("batch must be a short string id")
    result = steering.send(app.store, slug, body.get("drafts"), batch)
    record = result["record"]
    ids = [item["id"] for item in record["directives"]]
    slab = app.store.read(slug)
    folded = {d["id"]: d for d in dm.pins.annotate(dm.fold_directives(slab["directives"]), slab["lane_records"])}
    if not result["idempotent"]:
        app.events.publish("directives_sent", {"slug": slug, "rev": record["rev"], "directive_ids": ids,
                                               "summary": projection.slab_summary(slab)})
        _notify(app)
    return 200, {"rev": record["rev"], "idempotent": result["idempotent"],
                 "directives": [folded[i] for i in ids],
                 "directive_rev": dm.directive_rev(slab["directives"]),
                 "header": projection.slab_summary(slab)["header"]}


def _transition(app, params, action):
    slug = params["slug"]
    app.store.require(slug)
    try:
        result = steering.transition(app.store, slug, params["did"], action)
    except steering.NotFound as exc:
        return 404, {"error": str(exc)}
    except steering.Conflict as exc:
        return 409, {"error": str(exc)}
    app.events.publish("directive_resolved", {"slug": slug, "directive_id": params["did"], "action": action,
                                              "rev": result["record"]["rev"], "summary": _summary(app, slug)})
    _notify(app)
    return 200, {"directive": result["directive"], "directive_rev": result["record"]["rev"]}


def resolve(app, params, body, query):
    return _transition(app, params, "resolve")


def reopen(app, params, body, query):
    return _transition(app, params, "reopen")


AGENT_ROUTES = [
    ("POST", r"/api/agent/slabs/(?P<slug>[^/]+)/check", check),
    ("GET", r"/api/agent/slabs/(?P<slug>[^/]+)/steer", steer),
]

UI_ROUTES = [
    ("POST", r"/api/ui/slabs/(?P<slug>[^/]+)/cut-preview", cut_preview),
    ("POST", r"/api/ui/slabs/(?P<slug>[^/]+)/directives/send", send),
    ("POST", r"/api/ui/slabs/(?P<slug>[^/]+)/directives/(?P<did>[^/]+)/resolve", resolve),
    ("POST", r"/api/ui/slabs/(?P<slug>[^/]+)/directives/(?P<did>[^/]+)/reopen", reopen),
]
