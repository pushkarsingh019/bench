"""Tiers: the user's display layout (`tiers.json`), as plain data.

A Tier is a named horizontal display strip holding a set of exact logged
`family` ids. A lane sits in the Tier whose set holds its `family`; a family
in no Tier (and a lane with no family) sits in the `unsorted` inbox, which is
always last and never named in the layout. Display only: nothing here ever
reads or writes a lane's logged `family`, past enforcement, or any log.

The stored document (`tiers.json`):

    {"version": 2, "rev": 7, "tiers": [{"name": "baseline", "families": ["baseline"]}, ...]}

`bench open --tiers a,b` writes the older shape `{"order": [...], "family_tier":
{family: tier}}`; `normalize` reads both (a pre-declared tier holds the family
of the same name, plus any family mapped to it). The first user edit stores
the new shape.

`apply_op` is the one place a layout changes. It is pure (layout in, new
layout out, `rev` + 1) and raises `TierError` on anything invalid, so the store
can run it under the slab lock and write the result atomically. Ops (the body
of `POST /api/ui/slabs/{slug}/tiers`):

    {"op": "create",   "name": N, "families": [F...]?}   new Tier, last before the inbox
    {"op": "promote",  "family": F, "into": T?, "name": N?}
                       an inbox family into Tier T, or into a new Tier N (default: F)
    {"op": "assign",   "family": F, "tier": T}           any family to Tier T ("unsorted" = back to the inbox)
    {"op": "reorder",  "order": [T...]}                  a permutation of the Tiers
    {"op": "merge",    "tiers": [T1, T2, ...], "name": N?}  one Tier at T1's place (named N, default T1)
    {"op": "split",    "tier": T, "families": [F...], "name": N}  those families into new Tier N, right after T
    {"op": "rename",   "tier": T, "name": N}
    {"op": "dissolve", "tier": T}                        its families go back to the inbox

Ticket 10 asks `families_of(layout, name)` for the exact family ids a Tier
covers at Send time and stores that list in the Cut; later merges, splits or
renames change the layout only, never what a Cut locked.
"""

from __future__ import annotations

UNSORTED = "unsorted"
MAX_NAME = 64
OPS = ("create", "promote", "assign", "reorder", "merge", "split", "rename", "dissolve")


class TierError(ValueError):
    """An invalid Tier edit (a 400 at the HTTP seam)."""


# --- reading ----------------------------------------------------------------


def normalize(doc: dict | None) -> dict:
    """Either stored shape -> `{"version": 2, "rev": int, "tiers": [{"name", "families"}]}`.

    Every family sits in at most one Tier (the first that claims it). The
    `unsorted` inbox is implicit and never listed.
    """
    doc = doc or {}
    tiers: list[dict] = []
    if isinstance(doc.get("tiers"), list):
        for tier in doc["tiers"]:
            name = tier.get("name") if isinstance(tier, dict) else None
            if not isinstance(name, str) or name == UNSORTED or any(t["name"] == name for t in tiers):
                continue
            families = [f for f in tier.get("families") or [] if isinstance(f, str)]
            tiers.append({"name": name, "families": list(dict.fromkeys(families))})
    else:
        order = [t for t in doc.get("order") or [] if isinstance(t, str) and t != UNSORTED]
        mapped = doc.get("family_tier") or {}
        for name in dict.fromkeys(order):
            families = [] if name in mapped else [name]  # an explicit mapping wins over the namesake
            families += [f for f, t in mapped.items() if t == name and f not in families]
            tiers.append({"name": name, "families": families})
    seen: set[str] = set()
    for tier in tiers:
        tier["families"] = [f for f in tier["families"] if f not in seen]
        seen.update(tier["families"])
    rev = doc.get("rev")
    return {"version": 2, "rev": rev if isinstance(rev, int) and rev >= 0 else 0, "tiers": tiers}


def names(layout: dict) -> list[str]:
    """Tier names in display order, `unsorted` last."""
    return [t["name"] for t in layout["tiers"]] + [UNSORTED]


def family_map(layout: dict) -> dict:
    """`{family: tier}` for every family some Tier holds."""
    return {f: t["name"] for t in layout["tiers"] for f in t["families"]}


def tier_of_family(family, layout: dict) -> str:
    if family is None:
        return UNSORTED
    return family_map(layout).get(family, UNSORTED)


def families_of(layout: dict, name: str, logged_families=()) -> list[str]:
    """The exact family ids Tier `name` covers now, sorted (ticket 10 stores
    this list in a Cut at Send). For `unsorted`: the logged families no Tier
    holds. A declared Tier may hold families no lane has logged yet."""
    if name == UNSORTED:
        held = family_map(layout)
        return sorted({f for f in logged_families if f is not None and f not in held})
    tier = _find(layout, name)
    return sorted(tier["families"])


# --- editing ----------------------------------------------------------------


def _find(layout: dict, name) -> dict:
    for tier in layout["tiers"]:
        if tier["name"] == name:
            return tier
    raise TierError(f"no tier {name!r}" if name != UNSORTED else "the unsorted inbox cannot be edited this way")


def _name(value, what: str = "name") -> str:
    if not isinstance(value, str) or not value.strip():
        raise TierError(f"{what} must be a non-empty string")
    value = value.strip()
    if len(value) > MAX_NAME:
        raise TierError(f"{what} is longer than {MAX_NAME} characters")
    if any(ord(c) < 32 for c in value):
        raise TierError(f"{what} must be one line of printable text")
    if value == UNSORTED:
        raise TierError(f"{what} {UNSORTED!r} is reserved for the inbox")
    return value


def _new_name(layout: dict, value, what: str = "name", allow=()) -> str:
    value = _name(value, what)
    if value not in allow and any(t["name"] == value for t in layout["tiers"]):
        raise TierError(f"a tier named {value!r} already exists")
    return value


def _family(value, what: str = "family") -> str:
    if not isinstance(value, str) or not value:
        raise TierError(f"{what} must be a non-empty string")
    if len(value) > 256:
        raise TierError(f"{what} is too long")
    return value


def _families(value, what: str = "families") -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise TierError(f"{what} must be a list of family ids")
    return list(dict.fromkeys(_family(v, "each family") for v in value))


def _tier_names(value, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise TierError(f"{what} must be a list of tier names")
    return value


def _take(layout: dict, families) -> None:
    """Remove `families` from whatever Tier holds them."""
    drop = set(families)
    for tier in layout["tiers"]:
        tier["families"] = [f for f in tier["families"] if f not in drop]


def apply_op(layout: dict, op: dict, logged_families=()) -> dict:
    """One Tier edit: `layout` (normalized) in, a new layout out with `rev` + 1.

    `logged_families` (the families lanes have logged) is only needed by
    `promote`, which moves a family out of the inbox. Raises `TierError`.
    """
    if not isinstance(op, dict):
        raise TierError("a tier edit must be a JSON object")
    kind = op.get("op")
    if kind not in OPS:
        raise TierError(f"op must be one of {', '.join(OPS)}")
    new = {"version": 2, "rev": layout.get("rev", 0) + 1,
           "tiers": [{"name": t["name"], "families": list(t["families"])} for t in layout["tiers"]]}
    tiers = new["tiers"]

    if kind == "create":
        name = _new_name(new, op.get("name"))
        families = _families(op.get("families"))
        _take(new, families)
        tiers.append({"name": name, "families": families})

    elif kind == "promote":
        family = _family(op.get("family"))
        held = family_map(new)
        if family not in set(logged_families):
            raise TierError(f"no lane has logged family {family!r}; use assign to pre-declare one")
        if family in held:
            raise TierError(f"family {family!r} is already in tier {held[family]!r}, not the inbox")
        if op.get("into") is not None:
            _find(new, op["into"])["families"].append(family)
        else:
            tiers.append({"name": _new_name(new, op.get("name") or family), "families": [family]})

    elif kind == "assign":
        family = _family(op.get("family"))
        target = op.get("tier")
        if target == UNSORTED:
            _take(new, [family])
        else:
            tier = _find(new, target)
            _take(new, [family])
            tier["families"].append(family)

    elif kind == "reorder":
        order = [t for t in _tier_names(op.get("order"), "order") if t != UNSORTED]
        current = [t["name"] for t in tiers]
        if sorted(order) != sorted(current) or len(set(order)) != len(order):
            raise TierError("order must name every tier exactly once")
        by_name = {t["name"]: t for t in tiers}
        new["tiers"] = [by_name[n] for n in order]

    elif kind == "merge":
        merged = _tier_names(op.get("tiers"), "tiers")
        if len(merged) < 2 or len(set(merged)) != len(merged):
            raise TierError("merge needs two or more distinct tiers")
        parts = [_find(new, n) for n in merged]
        name = _new_name(new, op.get("name") or merged[0], allow=merged)
        families = list(dict.fromkeys(f for part in parts for f in part["families"]))
        # Land where T1 stood: count only the Tiers before it that stay.
        at = sum(1 for t in tiers[:tiers.index(parts[0])] if t["name"] not in merged)
        rest = [t for t in tiers if t["name"] not in merged]
        rest.insert(at, {"name": name, "families": families})
        new["tiers"] = rest

    elif kind == "split":
        tier = _find(new, op.get("tier"))
        families = _families(op.get("families"))
        if not families:
            raise TierError("split needs one or more of the tier's families")
        outside = [f for f in families if f not in tier["families"]]
        if outside:
            raise TierError(f"tier {tier['name']!r} does not hold {', '.join(map(repr, outside))}")
        name = _new_name(new, op.get("name"))
        tier["families"] = [f for f in tier["families"] if f not in families]
        tiers.insert(tiers.index(tier) + 1, {"name": name, "families": families})

    elif kind == "rename":
        tier = _find(new, op.get("tier"))
        tier["name"] = _new_name(new, op.get("name"), allow=(tier["name"],))

    elif kind == "dissolve":
        tier = _find(new, op.get("tier"))
        tiers.remove(tier)

    return new
