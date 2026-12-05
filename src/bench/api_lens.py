"""Ticket 09: the 2D Lens route on the user seam (`/api/ui/*`).

`GET /api/ui/slabs/{slug}/lens?x=&y=&xdir=&ydir=&as_of=k`

Every query parameter is optional: axes default per `pareto.default_axes`,
directions per the field's default (`pareto.default_direction`). With
`as_of=k` (ticket 07's "As of this lane"), eligibility and the Pareto
frontier come from `project_slab(slab_as_of(slab, k))`, while the points and
the fixed scales stay those of the live slab, so nothing moves. The payload
is `pareto.lens_view`'s. Registered in `bench.api_ui.ROUTES`.
"""

from __future__ import annotations

from bench import pareto, projection
from bench.store import Invalid


def _one(query, key):
    values = query.get(key) or []
    return values[0] if values and values[0] != "" else None


def lens(app, params, body, query):
    x, y = _one(query, "x"), _one(query, "y")
    for name, key in (("x", x), ("y", y)):
        if key is not None and not pareto.valid_key(key):
            raise Invalid(f"{name}={key!r} is not a Lens field; see `fields` in the Lens payload")
    xdir, ydir = _one(query, "xdir"), _one(query, "ydir")
    for name, d in (("xdir", xdir), ("ydir", ydir)):
        if d is not None and d not in pareto.DIRECTIONS:
            raise Invalid(f"{name} must be max or min")
    as_of = _one(query, "as_of")
    if as_of is not None:
        if not as_of.isdigit():
            raise Invalid("as_of must be a whole number (an entry index)")
        as_of = int(as_of)
    slab = app.store.read(params["slug"])
    view = projection.project_slab(slab)
    standing = projection.project_slab(projection.slab_as_of(slab, as_of)) if as_of is not None else None
    return 200, pareto.lens_view(view, x, y, xdir, ydir, standing=standing, as_of=as_of)
