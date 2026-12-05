"""Ticket 12 acceptance: a ~350-lane real ledger plus the paper scenario, end to end."""

from __future__ import annotations

import json

from test_api import VMHVL_351, VMHVL_FLAGS
from test_api_10_cuts import cut_lanes, send


def test_three_hundred_lane_slab_with_cut_grandfathering_and_holdout_overturn(bench):
    bench.cli("open", "--name", "big", "--guard", "leak_gate_pass==true")
    imp = bench.cli("import", str(VMHVL_351), "--slab", "big", *VMHVL_FLAGS)
    assert imp.returncode == 0, imp.stderr
    head = bench.slab("big")["header"]
    assert head["entry_count"] == 351 and head["eval_count"] < 351   # unscored rows count as entries only
    leader = bench.slab("big")["frontier"]["leader"]
    assert leader

    def log(*args):
        return bench.cli("log", "--slab", "big", *args)

    assert log("--id", "diag", "--parent", leader).returncode == 0           # unscored diagnostic lane
    after = bench.slab("big")["header"]
    assert after["entry_count"] == 352 and after["eval_count"] == head["eval_count"]
    assert bench.lane("big", "diag")["entry_index"] == 352

    other = next(i for i in bench.slab("big")["frontier"]["lane_ids"] if i != leader)
    assert log("--id", "recomb", "--parent", leader, "--parent", other, "--score", "0.1").returncode == 0
    assert bench.lane("big", "recomb")["parents"] == [leader, other]

    chk = bench.cli("check", "--slab", "big", "--json", "--id", "late-a", "--parent", "recomb")
    ticket = json.loads(chk.stdout)["ticket"]["ticket"]
    assert send(bench, cut_lanes("recomb"), slug="big").status == 200

    assert log("--id", "late-a", "--parent", "recomb", "--score", "0.2", "--ticket", ticket).returncode == 0
    a = bench.lane("big", "late-a")
    assert a["verdict"] == "verified" and a["pre_cut_ticket"]
    bad = log("--id", "late-b", "--parent", "recomb", "--score", "0.99")
    assert bad.returncode != 0 and "POLICY_VIOLATION" in bad.stderr
    slab = bench.slab("big")
    assert bench.lane("big", "late-b")["verdict"] == "violated"
    assert "late-b" not in slab["frontier"]["lane_ids"]

    spine_leader = slab["spine"]["lane_ids"][-1]
    out = log("--id", spine_leader, "--kind", "holdout", "--score", "0.0", "--guard", "leak_gate_pass=false")
    assert out.returncode == 0, out.stderr
    assert bench.slab("big")["spine"]["lane_ids"][-1] != spine_leader
