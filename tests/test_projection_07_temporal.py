"""Seam 2, ticket 07: Mechanism Stratigraphy and "As of this lane", as pure
functions over plain slab dicts (builders from `test_projection`)."""

from __future__ import annotations

import copy
import csv
from pathlib import Path

import pytest

from bench import projection as p
from bench import stratigraphy as s
from test_projection import GUARDS, OK, chain, contract, lane_rec, obs_rec, seal, slab

FIXTURES = Path(__file__).resolve().parent / "fixtures"


# --- tokenizer ------------------------------------------------------------------


def test_the_tokenizer_splits_on_separators_camel_case_and_digits_and_lowercases():
    assert s.tokenize("HTTPServer_camelCase-x.y/zz=XClip") == ["http", "server", "camel", "case", "zz", "clip"]
    assert s.tokenize("pca10 F39g w015 q2080") == ["pca"]  # digits and 1-letter pieces drop
    assert s.tokenize("ReLU SwiGLU LoRA ResNet BatchNorm getHTTPServer") == [
        "relu", "swiglu", "lora", "res", "net", "batch", "norm", "gethttp", "server"]


def test_the_tokenizer_drops_stop_words_digits_short_and_overlong_pieces_and_keeps_first_occurrence():
    assert s.tokenize("the quad of the Quad and relu vs relu6") == ["quad", "relu"]
    assert s.tokenize("x " + "a" * 41 + " ok") == ["ok"]
    assert s.tokenize("true False None null pos") == ["pos"]
    assert s.tokenize(None) == [] and s.tokenize("") == []
    assert s.tokenize("naïve über-filter") == ["na", "ve", "ber", "filter"]  # non-ASCII letters separate


def test_ids_and_claims_keep_two_letter_tokens_but_src_lines_need_three_and_skip_code_words():
    assert s.id_tokens("F39b_wc_pc6_ok") == ["wc", "pc", "ok"]
    assert s.claim_tokens("Wilson-Cowan (wc) logistic on PC6") == ["wilson", "cowan", "wc", "logistic", "pc"]
    lines = ["def fit(self, x):", "    return np.tanh(hill_gain * x)  # wc gate", "import numpy as np"]
    assert s.src_line_tokens(lines) == ["fit", "tanh", "hill", "gain", "gate", "numpy"]


def test_the_tokenizer_on_the_real_351_row_ledger_ids():
    assert s.id_tokens("F39g_f31e_quad_plus_relu_pc6_w015_q2080_pca10") == ["quad", "plus", "relu", "pc", "pca"]
    assert s.id_tokens("B0_direct_pca10_ols") == ["direct", "pca", "ols"]
    assert s.id_tokens("F21h_v2_siglip_raw_plus_xclip_raw_ok") == ["siglip", "raw", "plus", "xclip", "ok"]
    assert s.id_tokens("F34i_f33f_coupled_circuit_hill_asym_bma_pca10") == [
        "coupled", "circuit", "hill", "asym", "bma", "pca"]
    rows = list(csv.DictReader(open(FIXTURES / "vmhvl_heldout_max_351.csv", newline="")))
    tokens = [s.id_tokens(r["candidate"]) for r in rows]
    assert len(rows) == 351
    assert all(tokens), [r["candidate"] for r, t in zip(rows, tokens) if not t]
    flat = {t for ts in tokens for t in ts}
    assert all(len(t) >= 2 and not t.isdigit() and t == t.lower() for t in flat)
    assert {"pca", "wc", "pc", "hill", "rslds", "xclip", "quad", "bma"} <= flat
    assert [s.id_tokens(r["candidate"]) for r in rows] == tokens  # deterministic


# --- --src added lines ----------------------------------------------------------


def test_added_lines_are_the_inserted_and_replaced_lines_only():
    old = {"m.py": b"a = 1\nb = 2\nc = 3\n"}
    new = {"m.py": b"a = 1\nb = hill(2)\nc = 3\nd = relu(c)\n"}
    assert s.added_lines(old, new) == ["b = hill(2)", "d = relu(c)"]
    assert s.src_tokens(old, new) == ["hill", "relu"]
    assert s.added_lines(new, new) == []
    edited = {"m.py": b"a = 1\nb = hill(2, kappa)\nc = 3\nd = relu(c)\n"}
    assert s.added_lines(new, edited) == ["b = hill(2, kappa)"]
    assert s.src_tokens(new, edited) == ["kappa"]  # hill is already in the parent's snapshot
    assert s.added_lines({"m.py": b"x\n"}, {"m.py": b""}) == []  # pure deletion adds nothing


def test_without_a_parent_snapshot_every_line_is_added_and_binary_files_add_nothing():
    new = {"m.py": b"alpha = 1\n", "w.bin": b"\x00\x01quad"}
    assert s.added_lines(None, new) == ["alpha = 1"]
    assert s.added_lines(None, None) == [] and s.added_lines({"m.py": b"x"}, None) == []


def test_a_single_renamed_file_is_diffed_against_its_old_name():
    old = {"cand_k1.py": b"base = 1\n"}
    new = {"cand_k2.py": b"base = 1\ncoupled = 2\n"}
    assert s.added_lines(old, new) == ["coupled = 2"]


def test_the_src_basis_is_an_earlier_primary_parent_holding_a_src_snapshot():
    src = [{"role": "src", "name": "m.py", "sha256": "h"}]
    by_id = {"a": {"id": "a", "entry_index": 1, "artifacts": src},
             "n": {"id": "n", "entry_index": 2, "artifacts": []},
             "c": {"id": "c", "entry_index": 3, "parents": ["a"], "artifacts": src},
             "d": {"id": "d", "entry_index": 4, "parents": ["n"], "artifacts": src},
             "e": {"id": "e", "entry_index": 5, "parents": ["late"], "artifacts": src},
             "late": {"id": "late", "entry_index": 6, "artifacts": src}}
    assert s.src_basis(by_id["c"], by_id) == "a"
    assert s.src_basis(by_id["d"], by_id) is None       # parent has no --src
    assert s.src_basis(by_id["e"], by_id) is None       # parent logged after the child
    assert s.src_basis(by_id["a"], by_id) is None       # no parent


# --- the timeline -----------------------------------------------------------------


def strata_lanes():
    return [
        {"id": "base_pca", "entry_index": 1, "claim": None},
        {"id": "try_quad", "entry_index": 2, "claim": "quadratic readout"},
        {"id": "pca_relu", "entry_index": 3, "claim": "adds a relu gate"},
        {"id": "relu_quad_hill", "entry_index": 4, "claim": "hill saturation on the relu gate"},
    ]


def test_stratigraphy_records_where_each_token_first_entered_and_whether_it_reached_the_spine():
    out = s.stratigraphy(strata_lanes(), ["base_pca", "pca_relu", "relu_quad_hill"],
                         {"relu_quad_hill": ["sigmoid", "hill"]})
    rows = {r["token"]: r for r in out["timeline"]}

    assert [r["token"] for r in out["timeline"]] == [
        "base", "pca", "try", "quad", "quadratic", "readout", "relu", "adds", "gate", "hill", "saturation", "sigmoid"]
    assert rows["quad"] == {"token": "quad", "first_entry": 2, "first_lane": "try_quad", "source": "id",
                            "lanes": 2, "on_spine": True, "spine_lane": "relu_quad_hill", "spine_entry": 4}
    assert rows["try"]["on_spine"] is False and rows["try"]["spine_entry"] is None
    assert rows["gate"]["source"] == "claim" and rows["gate"]["lanes"] == 2
    assert rows["sigmoid"]["source"] == "src"
    assert out["lane_tokens"]["relu_quad_hill"] == {
        "id": ["relu", "quad", "hill"], "claim": ["saturation", "gate"], "src": ["sigmoid"]}


def test_the_spine_sequence_lists_what_each_spine_step_adds_and_where_borrowed_tokens_came_from():
    out = s.stratigraphy(strata_lanes(), ["base_pca", "pca_relu", "relu_quad_hill"])

    steps = [(st["lane_id"], [t["token"] for t in st["tokens"]]) for st in out["spine"]]
    assert steps == [("base_pca", ["base", "pca"]),
                     ("pca_relu", ["relu", "adds", "gate"]),
                     ("relu_quad_hill", ["quad", "hill", "saturation"])]
    quad = out["spine"][2]["tokens"][0]
    assert (quad["first_entry"], quad["first_lane"]) == (2, "try_quad")  # borrowed off-Spine


def test_first_entries_never_change_as_lanes_append():
    lanes = strata_lanes()
    full = {r["token"]: r["first_entry"] for r in s.stratigraphy(lanes, [])["timeline"]}
    for k in range(1, len(lanes) + 1):
        part = {r["token"]: r["first_entry"] for r in s.stratigraphy(lanes[:k], [])["timeline"]}
        assert all(full[t] == e for t, e in part.items())


def test_project_slab_carries_the_stratigraphy_along_its_spine():
    records = [lane_rec("base_pca", 1), obs_rec("base_pca", 1, 0.5),
               lane_rec("pca_relu", 2, parents=["base_pca"], claim="relu gate"), obs_rec("pca_relu", 1, 0.7)]
    data = slab(records)
    data["src_tokens"] = {"pca_relu": ["sigmoid"]}

    view = p.project_slab(data)

    assert view["spine"]["lane_ids"] == ["base_pca", "pca_relu"]
    assert [[t["token"] for t in st["tokens"]] for st in view["stratigraphy"]["spine"]] == [
        ["base", "pca"], ["relu", "gate", "sigmoid"]]
    assert view["stratigraphy"]["version"] == s.RULES_VERSION


# --- "As of this lane" ---------------------------------------------------------


def as_of_view(data, k):
    return p.project_slab(p.slab_as_of(data, k))


def test_slab_as_of_cuts_the_record_stream_before_lane_k_plus_one():
    records = [lane_rec("a", 1), obs_rec("a", 1, 0.5), obs_rec("a", 2, 0.6),
               lane_rec("b", 2), obs_rec("b", 1, 0.7), obs_rec("a", 3, 0.9),  # a's 3rd obs: after lane b
               lane_rec("c", 3), obs_rec("c", 1, 0.4)]
    data = slab(records)

    assert p.slab_as_of(data, 1)["lane_records"] == records[:3]
    assert p.slab_as_of(data, 2)["lane_records"] == records[:6]
    assert p.slab_as_of(data, 3)["lane_records"] == records
    a1 = as_of_view(data, 1)["lanes"][0]
    assert a1["score"] == pytest.approx(0.55) and len(a1["observations"]) == 2


def test_as_of_before_and_after_a_late_holdout_overturn():
    """a=0.5, b<-a=0.7, c<-b=0.9, d<-a=0.8; c's leaking holdout lands after d."""
    records = chain(("a", 0.5), ("b", 0.7, "a"), ("c", 0.9, "b"), ("d", 0.8, "a"))
    records.append(obs_rec("c", 2, 0.85, kind="holdout", guards={"partial_r": 0.3, "leak": True}))
    records += [lane_rec("e", 5, parents=["d"]), obs_rec("e", 1, 0.6, guards=dict(OK))]
    data = contract(records, GUARDS)

    at3, at4, at5 = (as_of_view(data, k) for k in (3, 4, 5))

    assert (at3["frontier"]["leader"], at3["spine"]["lane_ids"], at3["spine"]["overturned_from"]) == ("c", ["a", "b", "c"], None)
    assert (at4["frontier"]["leader"], at4["spine"]["lane_ids"], at4["spine"]["overturned_from"]) == ("d", ["a", "d"], "c")
    assert at5["frontier"]["lane_ids"] == at4["frontier"]["lane_ids"] == ["a", "b", "d"]
    assert at3["header"]["eval_count"] == 3 and at4["header"]["eval_count"] == 4
    assert at3["header"]["best_lane"] == "c" and at4["header"]["best_lane"] == "d"
    assert next(lane for lane in at3["lanes"] if lane["id"] == "c")["holdout"]["n_obs"] == 0


def test_a_holdout_landing_between_lanes_k_and_k_plus_one_belongs_to_k():
    records = chain(("a", 0.5), ("b", 0.7, "a"), ("c", 0.9, "b"))
    records.append(obs_rec("c", 2, 0.85, kind="holdout", guards={"partial_r": 0.3, "leak": True}))
    records += [lane_rec("d", 4, parents=["a"]), obs_rec("d", 1, 0.8, guards=dict(OK))]
    data = contract(records, GUARDS)

    at3 = as_of_view(data, 3)

    assert at3["frontier"]["leader"] == "b" and at3["spine"]["overturned_from"] == "c"


def test_as_of_across_seal_seams_keeps_the_seals_started_by_entry_k():
    records = chain(("a", 0.5), ("b", 0.9, "a"), ("c", 0.6, "b"), ("d", 0.7, "c"), ("e", 0.8, "d"))
    data = contract(records, GUARDS, seals=[seal(1, 1), seal(2, 3), seal(3, 5)])

    views = {k: as_of_view(data, k) for k in range(1, 6)}

    assert [v["header"]["seal"] for v in views.values()] == [1, 1, 2, 2, 3]
    assert [v["frontier"]["leader"] for v in views.values()] == ["a", "b", "c", "d", "e"]
    assert views[2]["seams"] == [] and [s_["seal"] for s_ in views[4]["seams"]] == [2]
    assert views[4]["frontier"]["seals"] == [{"seal": 1, "lane_ids": ["a", "b"], "leader": "b"},
                                             {"seal": 2, "lane_ids": ["c", "d"], "leader": "d"}]
    assert views[4]["spine"]["lane_ids"] == ["a", "b", "c", "d"]  # ancestry crosses the seam
    # A Seal opened for lane k+1 (started_at_entry k+1) is not yet known at k.
    early = contract(records[:4], GUARDS, seals=[seal(1, 1), seal(2, 3)])
    assert as_of_view(early, 2)["header"]["seal"] == 1 and as_of_view(early, 2)["frontier"]["leader"] == "b"


def test_chapters_directives_and_tickets_are_cut_by_at_entry_and_unplaced_records_by_ts():
    records = chain(("a", 0.5), ("b", 0.7, "a"), ("c", 0.9, "b"))
    data = contract(records, GUARDS)
    data["chapters"] = [{"type": "chapter", "chapter": 1, "title": "one", "at_entry": 1},
                        {"type": "chapter", "chapter": 2, "title": "two", "at_entry": 3}]
    data["directives"] = [{"type": "send", "rev": 1, "at_entry": 1}, {"type": "send", "rev": 2, "at_entry": 2},
                          {"type": "send", "rev": 3, "at_entry": 3}]
    data["tickets"] = [{"id": "t1", "ts": 1.5}, {"id": "t2", "ts": 2.5}, {"id": "t3"}]

    at2 = p.slab_as_of(data, 2)
    at3 = p.slab_as_of(data, 3)

    assert [c["title"] for c in at2["chapters"]] == ["one"]
    assert [d["rev"] for d in at2["directives"]] == [1, 2]
    assert [t["id"] for t in at2["tickets"]] == ["t1", "t2"]  # lane c (ts 3.0) cut: t2 came before it
    assert [t["id"] for t in at3["tickets"]] == ["t1", "t2", "t3"]  # unplaceable: only at the latest entry
    assert as_of_view(data, 1)["header"]["steers"] == 1 and as_of_view(data, 2)["header"]["steers"] == 2
    assert [c["title"] for c in as_of_view(data, 2)["chapters"]] == ["one"]


def test_active_directives_as_of_k_are_the_ordinary_fold_over_the_records_known_at_k(monkeypatch):
    """Ticket 10 owns the fold; whatever `standing_directives` is, the as-of
    view runs it over exactly the directive records with `at_entry <= k`."""
    def fold(records):  # a stand-in fold: send adds, resolve removes, by directive id
        live = {}
        for r in sorted(records, key=lambda r: r["rev"]):
            if r["type"] == "send":
                live[r["did"]] = {"id": r["did"], "kind": r["kind"]}
            elif r["type"] == "resolve":
                live.pop(r["did"], None)
        return list(live.values())

    monkeypatch.setattr(p, "standing_directives", fold)
    data = contract(chain(("a", 0.5), ("b", 0.7, "a"), ("c", 0.6, "a"), ("d", 0.8, "b")), GUARDS)
    data["directives"] = [
        {"type": "send", "did": "cut-1", "kind": "cut", "rev": 1, "at_entry": 1},
        {"type": "send", "did": "pin-1", "kind": "pin", "rev": 2, "at_entry": 2},
        {"type": "resolve", "did": "cut-1", "rev": 3, "at_entry": 3},
    ]

    active = {k: [d["id"] for d in as_of_view(data, k)["directives"]] for k in range(1, 5)}

    assert active == {1: ["cut-1"], 2: ["cut-1", "pin-1"], 3: ["pin-1"], 4: ["pin-1"]}


def test_slab_as_of_never_mutates_its_input_keeps_the_live_tiers_and_passes_unknown_keys():
    data = contract(chain(("a", 0.5), ("b", 0.7, "a")), GUARDS)
    data["tiers"] = {"order": ["fam", "unsorted"], "family_tier": {}}
    data["future_stream"] = [{"at_entry": 1, "x": 1}, {"at_entry": 2, "x": 2}]
    data["src_tokens"] = {"a": ["hill"], "b": ["relu"]}
    data["setting"] = {"keep": True}
    before = copy.deepcopy(data)

    out = p.slab_as_of(data, 1)

    assert data == before
    assert out["tiers"] is data["tiers"] and out["meta"] is data["meta"] and out["setting"] == {"keep": True}
    assert out["future_stream"] == [{"at_entry": 1, "x": 1}] and out["src_tokens"] == {"a": ["hill"]}
    with pytest.raises(ValueError):
        p.slab_as_of(data, -1)


def test_as_of_equals_an_independent_replay_of_the_log_at_every_entry():
    """Build the slab event by event; snapshot the projection just before the
    first event that belongs to entry k+1; the as-of view must equal it."""
    events = [  # (tag: the entry the event belongs to, stream, record)
        (1, "seals", seal(1, 1)),
        (1, "lane_records", lane_rec("a", 1, claim="pca baseline")), (1, "lane_records", obs_rec("a", 1, 0.5, guards=dict(OK))),
        (1, "directives", {"type": "send", "rev": 1, "at_entry": 1}),
        (2, "chapters", {"type": "chapter", "chapter": 1, "title": "relu", "wave": None, "at_entry": 2}),
        (2, "lane_records", lane_rec("b", 2, parents=["a"], claim="relu gate")),
        (2, "lane_records", obs_rec("b", 1, 0.7, guards=dict(OK))),
        (3, "lane_records", lane_rec("c", 3, parents=["b"])), (3, "lane_records", obs_rec("c", 1, 0.9, guards=dict(OK))),
        (3, "lane_records", obs_rec("a", 2, 0.55, guards=dict(OK))),
        (4, "seals", seal(2, 4)),
        (4, "lane_records", lane_rec("d", 4, parents=["c"])), (4, "lane_records", obs_rec("d", 1, 0.6, guards=dict(OK))),
        (4, "lane_records", obs_rec("c", 2, 0.85, kind="holdout", guards={"partial_r": 0.3, "leak": True})),
        (5, "lane_records", lane_rec("e", 5, parents=["d"])), (5, "lane_records", obs_rec("e", 1, 0.65, guards=dict(OK))),
        (5, "directives", {"type": "send", "rev": 2, "at_entry": 5}),
    ]
    live = contract([], GUARDS)
    snapshots = {}
    for tag, stream, record in events:
        if tag - 1 >= 1 and tag - 1 not in snapshots:
            snapshots[tag - 1] = p.project_slab(copy.deepcopy(live))
        live[stream].append(record)
    snapshots[5] = p.project_slab(copy.deepcopy(live))

    for k, expected in snapshots.items():
        assert as_of_view(live, k) == expected, k
    assert snapshots[3]["frontier"]["leader"] == "c" and snapshots[4]["header"]["seal"] == 2


def test_active_directives_as_of_k_with_ticket_10s_real_fold():
    data = contract(chain(("a", 0.5), ("b", 0.7, "a"), ("c", 0.6, "a"), ("d", 0.8, "b")), GUARDS)
    cut = {"id": "D1", "type": "cut", "targets": {"lanes": ["a"], "families": []}}
    data["directives"] = [
        {"type": "send", "rev": 1, "at_entry": 1, "ts": 1.5, "batch": "b1", "directives": [cut]},
        {"type": "delivery", "directive_ids": ["D1"], "via": "log", "rev": 1, "at_entry": 2, "ts": 2.5},
        {"type": "resolve", "directive_id": "D1", "rev": 2, "at_entry": 3, "ts": 3.5},
        {"type": "reopen", "directive_id": "D1", "rev": 3, "at_entry": 4, "ts": 4.5},
    ]

    views = {k: as_of_view(data, k) for k in range(1, 5)}

    assert {k: [d["id"] for d in v["directives"]] for k, v in views.items()} == {1: ["D1"], 2: ["D1"], 3: [], 4: ["D1"]}
    assert [v["directive_rev"] for v in views.values()] == [1, 1, 2, 3]
    assert views[1]["directives_all"][0]["delivered"] is None
    assert views[2]["directives_all"][0]["delivered"]["at_entry"] == 2
    assert [v["header"]["steers"] for v in views.values()] == [1, 1, 1, 1]
