"""Seam 2 — ticket 11: Pin obligations and Anchored Comments as pure functions
over plain records (`bench.pins`, through `bench.directives` and
`bench.projection`)."""

from __future__ import annotations

import pytest

from bench import directives as dm
from bench import pins
from bench import projection as p
from test_projection import lane_rec, obs_rec, slab
from test_projection_10_cuts import resolve, reopen

# --- builders -------------------------------------------------------------------------


def log(records, lane_id, parents=(), score=0.5, wave=None, verdict=None, stale=False, family=None):
    """Append one `bench log` of a new lane: its lane record and its first Observation."""
    entry = 1 + sum(1 for r in records if r.get("type") == "lane")
    rec = lane_rec(lane_id, entry, parents=parents, wave=wave, family=family)
    if verdict is not None:
        rec["verdict"] = verdict
    obs = obs_rec(lane_id, 1, score=score)
    if stale:
        obs["stale_seal"] = {"seal": 1, "changed": ["EVAL.md"], "missing": []}
    records += [rec, obs]
    return records


def relog(records, lane_id, score=0.5):
    n = 1 + sum(1 for r in records if r.get("type") == "observation" and r.get("lane_id") == lane_id)
    records.append(obs_rec(lane_id, n, score=score))
    return records


def entries(records):
    return sum(1 for r in records if r.get("type") == "lane")


def pin_item(did, *parents, deadline):
    return {"id": did, "type": "pin", "parents": list(parents),
            "mode": "prioritize" if len(parents) == 1 else "recombine",
            "targets": {"lanes": list(parents), "families": []}, "source": {"kind": "lane"},
            "note": None, "deadline": deadline}


def send_items(rev, *items, at_entry):
    return {"type": "send", "rev": rev, "at_entry": at_entry, "ts": float(rev), "batch": f"b{rev}",
            "directives": list(items)}


def sent_pin(records, *parents, did="D1", rev=1, chapters=()):
    """Send one Pin now (deadline as `bench.steering.send` computes it)."""
    item = pin_item(did, *parents, deadline=pins.deadline(records, chapters))
    return send_items(rev, item, at_entry=entries(records))


def status(directive_records, lane_records, did="D1"):
    folded = pins.annotate(dm.fold_directives(directive_records), lane_records)
    return next(d for d in folded if d["id"] == did)


def base(*ids, wave=None):
    records = []
    for lane_id in ids:
        log(records, lane_id, wave=wave)
    return records


# --- drafts --------------------------------------------------------------------------------


def test_a_pin_draft_on_one_parent_prioritizes_and_on_several_recombines():
    one = pins.normalize_pin({"type": "pin", "parents": ["a"]}, {"a", "b"}, None)
    two = pins.normalize_pin({"type": "pin", "parents": ["a", "b", "a"], "note": "try it"}, {"a", "b"}, None)
    assert (one["mode"], one["parents"], one["targets"]) == ("prioritize", ["a"], {"lanes": ["a"], "families": []})
    assert (two["mode"], two["parents"], two["note"]) == ("recombine", ["a", "b"], "try it")


@pytest.mark.parametrize("draft,message", [
    ({"type": "pin", "parents": ["ghost"]}, "never logged"),
    ({"type": "pin", "parents": []}, "at least one parent"),
    ({"type": "pin"}, "at least one parent"),
    ({"type": "pin", "parents": [f"l{i}" for i in range(9)]}, "at most 8"),
    ({"type": "pin", "lanes": ["a"]}, "unknown pin draft field"),
    ({"type": "comment", "text": "   ", "lane": "a"}, "needs text"),
    ({"type": "comment", "text": "x" * 2001, "lane": "a"}, "at most 2000"),
    ({"type": "comment", "text": "hi"}, "needs an anchor"),
    ({"type": "comment", "text": "hi", "lane": "ghost"}, "never logged"),
    ({"type": "comment", "text": "hi", "tier": "T", "lane": "a"}, "not both"),
    ({"type": "comment", "text": "hi", "tier": "nope"}, "no tier"),
    ({"type": "comment", "text": "hi", "lane": "a", "html": "<b>"}, "unknown comment draft field"),
])
def test_an_unsendable_pin_or_comment_fails_the_whole_batch(draft, message):
    def tier_families(name):
        if name != "T":
            raise ValueError(f"no tier {name!r}")
        return ["mlp"]
    lane_ids = {"a", "b"} | {f"l{i}" for i in range(9)}
    with pytest.raises(dm.DraftError, match=message):
        dm.normalize_batch([{"type": "cut", "lanes": ["a"]}, draft], lane_ids, tier_families, 1)


def test_comment_text_is_stored_verbatim_and_anchors_on_a_lane_a_slice_or_a_tier():
    text = "  <b>not html</b>\n\tsecond line & more  "
    lane = pins.normalize_comment({"type": "comment", "text": text, "lane": "a"}, {"a"}, None)
    band = pins.normalize_comment({"type": "comment", "text": "x", "lane": "a", "slice": "s1"}, {"a"}, None)
    across = pins.normalize_comment({"type": "comment", "text": "x", "slice": "s1"}, {"a"}, None)
    tier = pins.normalize_comment({"type": "comment", "text": "x", "tier": "T"}, {"a"}, lambda n: ["mlp", "cnn"])
    assert lane["body"] == text
    assert [c["anchor"]["kind"] for c in (lane, band, across, tier)] == ["lane", "slice", "slice", "tier"]
    assert band["anchor"]["lane"] == "a" and across["anchor"]["lane"] is None
    assert tier["anchor"]["families"] == ["cnn", "mlp"] and tier["targets"]["families"] == ["cnn", "mlp"]
    assert tier["source"] == {"kind": "tier", "tier": "T"}


def test_a_mixed_batch_is_numbered_in_order_and_stamped_at_send():
    records = base("a", "b")
    records[-1]["slices"] = {"s1": 0.4}
    records[1]["slices"] = {"s1": 0.3}
    records[0]["seal"] = 1
    items = dm.normalize_batch([
        {"type": "cut", "lanes": ["b"]},
        {"type": "pin", "parents": ["a"]},
        {"type": "comment", "text": "why s1?", "lane": "a", "slice": "s1"},
        {"type": "comment", "text": "all lanes", "slice": "s1"},
    ], {"a", "b"}, lambda n: [], 4)
    pins.stamp_batch(items, slug="demo", lane_records=records, seals=[{"seal": 1}, {"seal": 2}])
    assert [i["id"] for i in items] == ["D4", "D5", "D6", "D7"]
    assert items[1]["deadline"] == {"by": "eval", "eval_count": 2, "due_eval": 7}
    assert items[2]["anchor"] | {} == {"kind": "slice", "slab": "demo", "seal": 1, "lane": "a", "slice": "s1",
                                       "tier": None, "families": []}
    assert items[3]["anchor"]["seal"] == 2  # not on a lane: the active Seal at Send
    assert "deadline" not in items[0]


def test_a_comment_on_a_slice_never_logged_there_is_refused_at_send():
    records = base("a")
    items = dm.normalize_batch([{"type": "comment", "text": "x", "lane": "a", "slice": "zz"}], {"a"}, None, 1)
    with pytest.raises(dm.DraftError, match="never logged on lane a"):
        pins.stamp_batch(items, slug="demo", lane_records=records)


# --- the deadline ---------------------------------------------------------------------------


def test_no_lane_yet_is_ungrouped_and_counts_evals_not_entries():
    assert pins.deadline([]) == {"by": "eval", "eval_count": 0, "due_eval": 5}
    records = base("a", "b")
    log(records, "diag", score=None)  # unscored: an entry, no eval
    assert pins.deadline(records) == {"by": "eval", "eval_count": 2, "due_eval": 7}


def test_explicit_waves_set_the_next_wave_and_inheriting_lanes_keep_wave_mode():
    records = base("a", wave=1)
    log(records, "b", wave=2)
    assert pins.deadline(records)["by"] == "wave" and pins.deadline(records)["due_wave"] == 3
    log(records, "c")  # no --wave mid-wave: inherits W2 (ticket 06)
    assert pins.deadline(records) == {"by": "wave", "current_wave": 2, "due_wave": 3, "eval_count": 3}


def test_a_straggler_with_an_older_wave_never_moves_the_deadline_back():
    records = base("a", wave=5)
    log(records, "late", wave=3)
    assert pins.deadline(records)["due_wave"] == 6


def test_a_chapter_after_the_last_wave_makes_the_slab_ungrouped_again():
    records = base("a", wave=1)
    log(records, "b")
    chapters = [{"at_entry": 2, "wave": None, "title": "sequential now"}]
    assert pins.deadline(records, chapters) == {"by": "eval", "eval_count": 2, "due_eval": 7}


# --- satisfaction -----------------------------------------------------------------------------


def test_a_single_parent_pin_is_satisfied_by_the_first_verified_lane_declaring_it():
    records = base("a", "b")
    dirs = [sent_pin(records, "a")]
    assert status(dirs, records)["pin_status"] == "open"
    log(records, "c", parents=["b"])
    assert status(dirs, records)["pin_status"] == "open"
    log(records, "d", parents=["b", "a"])  # extra parents are fine
    log(records, "e", parents=["a"])
    d = status(dirs, records)
    assert d["pin_status"] == "satisfied_pending_check"
    assert d["obligation"].items() >= {"satisfied_by": "d", "satisfied_at_entry": 4, "late": False}.items()


def test_a_recombine_pin_needs_every_pinned_parent_as_a_direct_parent():
    records = base("a", "b")
    dirs = [sent_pin(records, "a", "b")]
    log(records, "only_a", parents=["a"])
    log(records, "grandchild", parents=["only_a", "b"])  # a is an ancestor, not a direct parent
    assert status(dirs, records)["pin_status"] == "open"
    log(records, "ab", parents=["b", "a", "only_a"])
    assert status(dirs, records)["obligation"]["satisfied_by"] == "ab"


def test_only_lanes_created_after_the_send_count_and_a_relog_never_does():
    records = base("a")
    log(records, "early", parents=["a"])
    dirs = [sent_pin(records, "a")]
    relog(records, "early", score=0.9)
    assert status(dirs, records)["pin_status"] == "open"


@pytest.mark.parametrize("verdict,stale,satisfies", [
    ("violated", False, False),
    ("unverifiable", False, False),
    ("verified", True, False),   # its own log hit a drifted Seal: violated (SEAL_DRIFT)
    ("verified", False, True),
    (None, False, True),          # no stamp: logged before any Directive, verified
])
def test_only_a_verified_lane_satisfies_a_pin(verdict, stale, satisfies):
    records = base("a")
    dirs = [sent_pin(records, "a")]
    log(records, "c", parents=["a"], verdict=verdict, stale=stale)
    assert (status(dirs, records)["pin_status"] == "satisfied_pending_check") is satisfies


def test_a_grandfathered_pre_cut_ticket_lane_is_verified_so_it_satisfies():
    records = base("a")
    dirs = [sent_pin(records, "a")]
    log(records, "c", parents=["a"], verdict="verified")
    records[-2]["pre_cut_ticket"] = ["D0"]
    assert status(dirs, records)["obligation"]["satisfied_by"] == "c"


def test_a_later_stale_observation_never_unsatisfies_a_pin():
    records = base("a")
    dirs = [sent_pin(records, "a")]
    log(records, "c", parents=["a"])
    relog(records, "c")
    records[-1]["stale_seal"] = {"seal": 1, "changed": ["x"], "missing": []}
    assert status(dirs, records)["obligation"]["satisfied_by"] == "c"


# --- overdue ------------------------------------------------------------------------------------


def test_a_wave_pin_goes_overdue_at_the_first_lane_beyond_its_due_wave():
    records = base("a", wave=1)
    dirs = [sent_pin(records, "a")]
    assert dirs[0]["directives"][0]["deadline"]["due_wave"] == 2
    log(records, "b", wave=1)
    log(records, "c", wave=2)
    log(records, "d")  # inherits W2
    assert status(dirs, records)["pin_status"] == "open"
    log(records, "e", wave=3)
    d = status(dirs, records)
    assert d["pin_status"] == "overdue" and d["obligation"]["overdue_at_entry"] == 5


def test_a_lane_in_the_due_wave_is_on_time_and_the_lane_that_passes_it_is_late():
    on_time = base("a", wave=1)
    dirs = [sent_pin(on_time, "a")]
    log(on_time, "c", parents=["a"], wave=2)
    assert status(dirs, on_time)["obligation"].items() >= {"state": "satisfied_pending_check", "late": False}.items()
    late = base("a", wave=1)
    log(late, "c", parents=["a"], wave=3)
    late_dirs = [send_items(1, pin_item("D1", "a", deadline=pins.deadline(base("a", wave=1))), at_entry=1)]
    ob = status(late_dirs, late)["obligation"]
    assert ob.items() >= {"state": "satisfied_pending_check", "late": True, "overdue_at_entry": 2}.items()


def test_an_ungrouped_pin_allows_five_evals_and_the_sixth_passes_the_deadline():
    records = base("a", "b")
    dirs = [sent_pin(records, "a")]
    assert dirs[0]["directives"][0]["deadline"] == {"by": "eval", "eval_count": 2, "due_eval": 7}
    for i in range(5):
        log(records, f"n{i}", parents=["b"])
    d = status(dirs, records)
    assert d["pin_status"] == "open" and d["obligation"]["evals_left"] == 0
    log(records, "n5", parents=["b"])
    d = status(dirs, records)
    assert d["pin_status"] == "overdue" and d["obligation"]["overdue_at_entry"] == 8


def test_five_misses_then_the_match_as_the_sixth_eval_is_satisfied_late():
    records = base("a")
    dirs = [sent_pin(records, "a")]
    for i in range(5):
        log(records, f"n{i}")
    log(records, "m", parents=["a"])
    ob = status(dirs, records)["obligation"]
    assert ob.items() >= {"state": "satisfied_pending_check", "satisfied_by": "m", "late": True,
                       "overdue_at_entry": 7}.items()


def test_the_fifth_eval_can_still_satisfy_on_time():
    records = base("a")
    dirs = [sent_pin(records, "a")]
    for i in range(4):
        log(records, f"n{i}")
    log(records, "m", parents=["a"])
    assert status(dirs, records)["obligation"].items() >= {"state": "satisfied_pending_check", "late": False}.items()


def test_unscored_lanes_never_consume_the_eval_deadline():
    records = base("a")
    dirs = [sent_pin(records, "a")]
    for i in range(12):
        log(records, f"diag{i}", score=None)
    assert status(dirs, records)["pin_status"] == "open"
    for i in range(5):
        log(records, f"n{i}")
    log(records, "late_diag", parents=["a"], score=None)  # 5 evals used, the 6th has not landed: on time
    assert status(dirs, records)["obligation"].items() >= {"state": "satisfied_pending_check", "late": False}.items()


def test_a_relogged_first_eval_on_an_older_lane_counts_toward_the_deadline():
    records = base("a")
    log(records, "old_diag", score=None)
    dirs = [sent_pin(records, "a")]
    for i in range(5):
        log(records, f"n{i}")
    assert status(dirs, records)["pin_status"] == "open"
    relog(records, "old_diag", score=0.4)  # its first scored eval: the 6th eval since the Send
    assert status(dirs, records)["obligation"].items() >= {"state": "overdue", "overdue_at_entry": 7}.items()


# --- resolution, cuts, text ------------------------------------------------------------------------


def test_only_resolve_and_reopen_records_move_a_pin_to_resolved_and_back():
    records = base("a")
    dirs = [sent_pin(records, "a"), resolve(2, "D1", at_entry=1)]
    assert status(dirs, records)["pin_status"] == "resolved"
    dirs.append(reopen(3, "D1", at_entry=1))
    log(records, "c", parents=["a"])
    d = status(dirs, records)
    assert d["status"] == "active" and d["pin_status"] == "satisfied_pending_check"


def test_a_pin_on_a_parent_under_an_active_cut_reports_the_cut():
    records = base("a", "b")
    cut = {"id": "D1", "type": "cut", "targets": {"lanes": ["a"], "families": []}, "source": {"kind": "lane"},
           "note": None}
    dirs = [send_items(1, cut, pin_item("D2", "a", deadline=pins.deadline(records)),
                       pin_item("D3", "b", deadline=pins.deadline(records)), at_entry=2)]
    assert status(dirs, records, "D2")["obligation"]["blocked_by_cuts"] == ["D1"]
    assert status(dirs, records, "D3")["obligation"]["blocked_by_cuts"] == []
    dirs.append(resolve(2, "D1", at_entry=2))
    assert status(dirs, records, "D2")["obligation"]["blocked_by_cuts"] == []


def test_a_malformed_pin_record_never_breaks_the_fold():
    records = base("a")
    dirs = [send_items(1, {"id": "D1", "type": "pin"}, at_entry=1)]
    d = status(dirs, records)
    assert d["pin_status"] == "open" and d["obligation"]["satisfied_by"] is None
    assert "no deadline" in dm.describe(d)


def test_standing_text_says_what_is_asked_by_when_and_its_status():
    records = base("a", "b")
    comment = {"id": "D2", "type": "comment", "body": "why\ndoes s1 drop?",
               "anchor": {"kind": "slice", "slab": "demo", "seal": 3, "lane": "a", "slice": "s1",
                          "tier": None, "families": []},
               "targets": {"lanes": ["a"], "families": []}, "source": {"kind": "slice"}, "note": None}
    dirs = [send_items(1, pin_item("D1", "a", "b", deadline=pins.deadline(records)), comment, at_entry=2)]
    log(records, "n1")
    views = {d["id"]: d for d in dm.standing(dirs, records)}
    assert views["D1"]["text"] == ("Pin D1: log a lane declaring all of a, b as direct parents (recombine); "
                                   "due within 5 evals (by eval 7); open, 4 evals left")
    assert views["D1"]["pin_status"] == "open" and views["D1"]["deadline"]["due_eval"] == 7
    assert views["D2"]["text"] == "Comment D2 on slice s1 of lane a, seal 3: why does s1 drop?"
    assert views["D2"]["body"] == "why\ndoes s1 drop?" and views["D2"]["anchor"]["slab"] == "demo"
    assert "\n" not in views["D2"]["text"]


# --- the slab projection, live and as of entry k ------------------------------------------------


def test_project_slab_carries_pin_status_live_and_as_of_each_entry():
    records = base("a", "b")
    dirs = [sent_pin(records, "a")]
    for i in range(3):
        log(records, f"n{i}")            # entries 3-5
    log(records, "hit", parents=["a"])   # entry 6
    data = slab(records, directives=dirs)
    live = p.project_slab(data)
    assert [d["pin_status"] for d in live["directives"]] == ["satisfied_pending_check"]
    assert live["directives_all"][0]["obligation"]["satisfied_by"] == "hit"
    as_of = {k: p.project_slab(p.slab_as_of(data, k)) for k in range(1, 7)}
    assert [d["id"] for d in as_of[1]["directives"]] == []  # not sent yet
    assert [as_of[k]["directives"][0]["pin_status"] for k in range(2, 7)] == ["open"] * 4 + \
        ["satisfied_pending_check"]
    assert as_of[5]["directives"][0]["obligation"]["evals_left"] == 2


def test_overdue_is_reconstructed_as_of_entry_k_too():
    records = base("a", wave=1)
    dirs = [sent_pin(records, "a")]
    log(records, "b", wave=2)
    log(records, "c", wave=3)
    data = slab(records, directives=dirs)
    states = [p.project_slab(p.slab_as_of(data, k))["directives"][0]["pin_status"] for k in (1, 2, 3)]
    assert states == ["open", "open", "overdue"]
