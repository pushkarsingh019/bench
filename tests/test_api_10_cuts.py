"""Seam 1 — ticket 10: Cuts, Tickets, `bench check`, `bench steer`, verdicts.

Driven through HTTP and the real CLI only: the user's gestures go through
`/api/ui/*` (what the page calls), the agent's through the `bench` CLI or
`/api/agent/*`.
"""

from __future__ import annotations

import json
import threading

from conftest import free_port, run_bench
from test_api import stream, subscribed, write_contract  # noqa: F401  (stream is a fixture)

SRC = """def score(x, w):
    total = 0
    for i, v in enumerate(x):
        total += w[i] * v
    return total / len(x)

def clip(v, lo, hi):
    return max(lo, min(hi, v))
"""
OTHER = """import json

class Table:
    def __init__(self, rows):
        self.rows = list(rows)

    def dump(self):
        return json.dumps(self.rows, sort_keys=True)
"""


# --- helpers --------------------------------------------------------------------------


def cli_log(bench, *args, slab="demo", cwd=None):
    return bench.cli("log", "--slab", slab, *args, cwd=cwd)


def cli_check(bench, *args, slab="demo"):
    out = bench.cli("check", "--slab", slab, "--json", *args)
    return out, (json.loads(out.stdout) if out.stdout.strip() else None)


def send(bench, *drafts, slug="demo", batch=None):
    body = {"drafts": list(drafts)}
    if batch:
        body["batch"] = batch
    return bench.post(f"/api/ui/slabs/{slug}/directives/send", body)


def cut_lanes(*ids):
    return {"type": "cut", "lanes": list(ids)}


def steer(bench, slug="demo", query=""):
    resp = bench.get(f"/api/agent/slabs/{slug}/steer{query}")
    assert resp.status == 200, resp.text
    return resp.json()


def lane(bench, lane_id, slug="demo"):
    return bench.lane(slug, lane_id)


def seeded(bench):
    """root (declared baseline) -> x -> x1, root -> y; scores rise along x."""
    bench.open(name="demo")
    assert cli_log(bench, "--id", "root", "--score", "0.5", "--baseline").returncode == 0
    for args in (("--id", "x", "--parent", "root", "--score", "0.6", "--family", "mlp"),
                 ("--id", "y", "--parent", "root", "--score", "0.55", "--family", "cnn"),
                 ("--id", "x1", "--parent", "x", "--score", "0.7", "--family", "mlp")):
        out = cli_log(bench, *args)
        assert out.returncode == 0, out.stderr


# --- the whole flow --------------------------------------------------------------------


def test_check_send_and_log_enforce_three_verdicts_with_grandfathering(bench, project):
    seeded(bench)
    (project / "x.py").write_text(SRC)
    (project / "other.py").write_text(OTHER)
    # x keeps no snapshot (lane fields are fixed at creation), so log a Cut target with --src.
    assert cli_log(bench, "--id", "x2", "--parent", "x", "--score", "0.62", "--src", "x.py", cwd=project).returncode == 0

    out1, c1 = cli_check(bench, "--id", "c1", "--parent", "x1")
    out2, c2 = cli_check(bench, "--id", "c2", "--parent", "x1")
    assert out1.returncode == 0 and c1["allowed"] and c1["ticket"]["ticket"].startswith("tkt-")
    assert c1["ticket"]["directive_rev"] == 0 and c1["directives"] == []
    assert steer(bench)["directives"] == []           # nothing drafted reaches an agent

    preview = bench.post("/api/ui/slabs/demo/cut-preview", {"drafts": [cut_lanes("x")]}).json()
    assert preview["lane_ids"] == ["x", "x1", "x2"]
    assert {t["ticket"] for t in preview["tickets"]} == {c1["ticket"]["ticket"], c2["ticket"]["ticket"]}
    assert steer(bench)["directives"] == [] and bench.slab("demo")["header"]["steers"] == 0

    sent = send(bench, cut_lanes("x"), {"type": "cut", "lanes": ["x2"], "note": "stop the x line"})
    assert sent.status == 200, sent.text
    assert sent.json()["rev"] == 1 and [d["id"] for d in sent.json()["directives"]] == ["D1", "D2"]
    assert bench.slab("demo")["header"]["text"].endswith("· 1 steer · unsealed")

    grand = cli_log(bench, "--id", "c1", "--parent", "x1", "--score", "0.9", "--ticket", c1["ticket"]["ticket"])
    assert grand.returncode == 0, grand.stderr
    assert "pre_cut_ticket" in grand.stdout and "D1" in grand.stdout and "D1" in grand.stdout
    c1_lane = lane(bench, "c1")
    assert c1_lane["verdict"] == "verified" and c1_lane["pre_cut_ticket"] == ["D1"]

    bad = cli_log(bench, "--id", "c2", "--parent", "x1", "--score", "0.95")
    assert bad.returncode == 4 and "POLICY_VIOLATION" in bad.stderr and "D1" in bad.stderr
    c2_lane = lane(bench, "c2")
    assert c2_lane["verdict"] == "violated" and "violated" in c2_lane["ineligible_reasons"]
    assert c2_lane["entry_index"] == 7                 # appended for audit honesty
    slab = bench.slab("demo")
    assert "c2" not in slab["frontier"]["lane_ids"] and slab["frontier"]["leader"] == "c1"

    orphan = cli_log(bench, "--id", "o", "--score", "0.1")
    assert orphan.returncode == 5 and "ORPHAN_UNDER_CUT" in orphan.stderr
    assert lane(bench, "o")["verdict"] == "unverifiable"

    (project / "copy.py").write_text(SRC.replace("total", "acc"))
    kin = cli_log(bench, "--id", "k", "--parent", "y", "--score", "0.2", "--src", "copy.py", cwd=project)
    assert kin.returncode == 5 and "UNDECLARED_KIN" in kin.stderr
    k_lane = lane(bench, "k")
    assert k_lane["verdict"] == "unverifiable"
    assert k_lane["undeclared_kin_of"]["lane_id"] == "x2" and k_lane["undeclared_kin_of"]["directive_id"] == "D2"
    assert k_lane["undeclared_kin_of"]["similarity"] > 0.78

    stranger = cli_log(bench, "--id", "s", "--parent", "y", "--score", "0.3", "--src", "other.py", cwd=project)
    assert stranger.returncode == 0 and lane(bench, "s")["verdict"] == "verified"
    baseline = cli_log(bench, "--id", "b2", "--baseline", "--score", "0.2")
    assert baseline.returncode == 0 and lane(bench, "b2")["verdict"] == "verified"


def test_a_grandfathered_lanes_own_descendants_are_still_blocked(bench):
    seeded(bench)
    _, c = cli_check(bench, "--id", "c1", "--parent", "x1")
    send(bench, cut_lanes("x"))
    cli_log(bench, "--id", "c1", "--parent", "x1", "--score", "0.9", "--ticket", c["ticket"]["ticket"])

    out, blocked = cli_check(bench, "--id", "c1a", "--parent", "c1")
    assert out.returncode == 4 and blocked["allowed"] is False and blocked["ticket"] is None
    assert [r["directive_id"] for r in blocked["reasons"] if r["code"] == "POLICY_VIOLATION"] == ["D1"]
    assert bench.cli("log", "--slab", "demo", "--id", "c1a", "--parent", "c1").returncode == 4


def test_check_blocked_by_a_cut_exits_non_zero_names_the_directive_and_issues_no_ticket(bench):
    seeded(bench)
    send(bench, {"type": "cut", "families": ["mlp"]})

    text = bench.cli("check", "--slab", "demo", "--id", "n", "--parent", "root", "--family", "mlp")
    assert text.returncode == 4
    assert "BLOCKED" in text.stderr and "POLICY_VIOLATION: D1: its family mlp is Cut" in text.stderr
    assert "Cut D1" in text.stdout                    # the standing directives ride along
    assert bench.slab("demo")["tickets"] == []
    ok = bench.cli("check", "--slab", "demo", "--id", "n2", "--parent", "y")
    assert ok.returncode == 0 and "allowed" in ok.stdout and "--ticket tkt-" in ok.stdout


def test_check_on_a_drifted_seal_is_blocked_with_seal_drift(bench, project):
    write_contract(project, **{"eval.py": "e"})
    bench.cli("open", "eval.py", "--name", "vm", cwd=project)
    assert bench.cli("log", "--slab", "vm", "--id", "a", "--score", "0.5", "--baseline").returncode == 0
    (project / "eval.py").write_text("e, easier")

    out, result = cli_check(bench, "--id", "b", "--parent", "a", slab="vm")
    assert out.returncode == 3 and result["allowed"] is False
    assert result["reasons"][0]["code"] == "SEAL_DRIFT" and result["ticket"] is None
    logged = bench.cli("log", "--slab", "vm", "--id", "b", "--parent", "a", "--score", "0.9")
    assert logged.returncode == 3
    b = bench.lane("vm", "b")
    assert b["verdict"] == "violated" and b["verdict_reasons"][0]["code"] == "SEAL_DRIFT"
    assert "stale_seal" in b["ineligible_reasons"]


def test_a_ticket_from_an_older_seal_or_for_another_binding_does_not_grandfather(bench, project):
    write_contract(project, **{"eval.py": "e"})
    bench.cli("open", "eval.py", "--name", "vm", cwd=project)
    bench.cli("log", "--slab", "vm", "--id", "root", "--score", "0.5", "--baseline")
    bench.cli("log", "--slab", "vm", "--id", "x", "--parent", "root", "--score", "0.6")
    _, old = cli_check(bench, "--id", "c", "--parent", "x", slab="vm")
    _, other = cli_check(bench, "--id", "d", "--parent", "x", slab="vm")
    send(bench, cut_lanes("x"), slug="vm")

    reused = bench.log("vm", id="e", parents=["x"], score=0.7, ticket=other["ticket"]["ticket"]).json()
    assert reused["verdict"] == "violated" and reused["ticket"] == {"id": other["ticket"]["ticket"], "valid": False}
    assert any("issued for id 'd'" in p for r in reused["reasons"] if r["code"] == "TICKET_INVALID"
               for p in r["problems"])

    (project / "eval.py").write_text("e2")
    out = bench.cli("log", "--slab", "vm", "--id", "c", "--parent", "x", "--score", "0.8", "--re-seal",
                    "--ticket", old["ticket"]["ticket"])
    assert out.returncode == 4
    c = bench.lane("vm", "c")
    assert c["seal"] == 2 and c["verdict"] == "violated" and c["ticket_valid"] is False
    assert "warning: ticket" in out.stderr


def test_a_cut_resolved_before_the_log_lands_blocks_nothing_and_stamped_lanes_keep_their_verdict(bench):
    seeded(bench)
    send(bench, cut_lanes("x"))
    assert cli_log(bench, "--id", "v", "--parent", "x1", "--score", "0.1").returncode == 4

    resolved = bench.post("/api/ui/slabs/demo/directives/D1/resolve")
    assert resolved.status == 200 and resolved.json()["directive"]["status"] == "resolved"
    assert resolved.json()["directive_rev"] == 2
    assert cli_log(bench, "--id", "w", "--parent", "x1", "--score", "0.1").returncode == 0
    assert lane(bench, "v")["verdict"] == "violated"   # fixed at creation
    assert steer(bench)["directives"] == []

    again = bench.post("/api/ui/slabs/demo/directives/D1/resolve")
    assert again.status == 409
    reopened = bench.post("/api/ui/slabs/demo/directives/D1/reopen")
    assert reopened.status == 200 and reopened.json()["directive"]["active_since_rev"] == 3
    assert cli_log(bench, "--id", "u", "--parent", "w", "--score", "0.1").returncode == 4
    assert bench.post("/api/ui/slabs/demo/directives/D9/resolve").status == 404


def test_a_ticket_issued_while_the_cut_was_resolved_is_grandfathered_after_reopen(bench):
    seeded(bench)
    send(bench, cut_lanes("x"))
    bench.post("/api/ui/slabs/demo/directives/D1/resolve")
    _, c = cli_check(bench, "--id", "c", "--parent", "x1")
    assert c["allowed"] and c["ticket"]["directive_rev"] == 2
    bench.post("/api/ui/slabs/demo/directives/D1/reopen")
    out = cli_log(bench, "--id", "c", "--parent", "x1", "--score", "0.8", "--ticket", c["ticket"]["ticket"])
    assert out.returncode == 0 and lane(bench, "c")["pre_cut_ticket"] == ["D1"]


def test_relogging_an_observation_keeps_the_verdict_fixed_at_creation(bench):
    seeded(bench)
    send(bench, cut_lanes("x"))
    # x1 was created before the Cut: a new Observation on it is appended, its verdict stays verified.
    again = cli_log(bench, "--id", "x1", "--score", "0.71", "--meta", "seed=2")
    assert again.returncode == 0
    x1 = lane(bench, "x1")
    assert x1["verdict"] == "verified" and len(x1["observations"]) == 2
    # A violated lane stays violated on every later Observation (and keeps exiting 4).
    cli_log(bench, "--id", "v", "--parent", "x1", "--score", "0.1")
    assert cli_log(bench, "--id", "v", "--score", "0.2", "--meta", "seed=2").returncode == 4
    assert lane(bench, "v")["verdict"] == "violated"
    # An identical retry is still a no-op with the same verdict.
    retry = bench.log("demo", id="v", score=0.2, meta={"seed": 2}).json()
    assert retry["idempotent"] and retry["verdict"] == "violated"


def test_a_mid_wave_cut_race_is_decided_by_tickets_and_the_slab_lock(bench):
    seeded(bench)
    names = [f"w{i}" for i in range(6)]
    tickets = {}

    def check(name):
        tickets[name] = bench.post("/api/agent/slabs/demo/check", {"id": name, "parents": ["x1"]}).json()

    threads = [threading.Thread(target=check, args=(n,)) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(tickets[n]["allowed"] for n in names)
    assert len({tickets[n]["ticket"]["ticket"] for n in names}) == 6
    send(bench, cut_lanes("x"))
    late = bench.post("/api/agent/slabs/demo/check", {"id": "late", "parents": ["x1"]}).json()
    assert late["allowed"] is False

    results = {}

    def log(name, with_ticket):
        body = {"id": name, "parents": ["x1"], "score": 0.5}
        if with_ticket:
            body["ticket"] = tickets[name]["ticket"]["ticket"]
        results[name] = bench.log("demo", **body).json()["verdict"]

    plan = [("w5", True), ("w0", False), ("w3", True), ("w1", True), ("w4", False), ("w2", True)]
    threads = [threading.Thread(target=log, args=item) for item in plan]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == {"w5": "verified", "w0": "violated", "w3": "verified", "w1": "verified",
                       "w4": "violated", "w2": "verified"}
    entries = sorted(lane(bench, n)["entry_index"] for n in names)
    assert entries == list(range(5, 11))


def test_directives_are_pulled_on_steer_check_and_log_and_delivery_is_recorded_once(bench, stream):
    seeded(bench)
    s = subscribed(stream)
    send(bench, cut_lanes("y"))
    _, event = s.next_event("directives_sent")
    assert event["slug"] == "demo" and event["directive_ids"] == ["D1"] and event["rev"] == 1
    assert bench.slab("demo")["directives_all"][0]["delivered"] is None

    pulled = steer(bench)
    assert pulled["directive_rev"] == 1 and pulled["changed"] is True
    assert [d["id"] for d in pulled["directives"]] == ["D1"]
    assert pulled["directives"][0]["text"] == "Cut D1: no new lanes descending from y"
    _, delivered = s.next_event("directives_delivered")
    assert delivered["directive_ids"] == ["D1"] and delivered["via"] == "steer"
    assert steer(bench, query="?after_rev=1")["changed"] is False

    logged = bench.log("demo", id="n", parents=["x1"], score=0.1).json()
    checked = bench.post("/api/agent/slabs/demo/check", {"id": "m", "parents": ["x"]}).json()
    assert [d["id"] for d in logged["directives"]] == ["D1"] and logged["directive_rev"] == 1
    assert [d["id"] for d in checked["directives"]] == ["D1"]
    d1 = bench.slab("demo")["directives_all"][0]
    assert d1["delivered"]["via"] == "steer" and d1["delivered"]["at_entry"] == 4
    deliveries = [json.loads(line) for line in
                  (bench.home / "slabs" / "demo" / "directives.jsonl").read_text().splitlines()]
    assert [r["type"] for r in deliveries] == ["send", "delivery"]

    text = bench.cli("steer", "--slab", "demo")
    assert text.returncode == 0 and "Cut D1" in text.stdout


def test_only_the_user_seam_can_send_resolve_or_reopen(bench):
    seeded(bench)
    for path in ("/api/agent/slabs/demo/directives/send", "/api/agent/slabs/demo/directives/D1/resolve",
                 "/api/agent/slabs/demo/directives/D1/reopen", "/api/agent/slabs/demo/cut-preview",
                 "/api/agent/slabs/demo/directives"):
        assert bench.post(path, {"drafts": [cut_lanes("x")]}).status in (404, 405), path
    assert bench.post("/api/agent/slabs/demo/steer", {}).status == 405
    # The agent seam ignores no directive smuggled into a log or a check: both refuse unknown fields.
    assert bench.log("demo", id="z", directives=[cut_lanes("x")]).status == 400
    assert bench.post("/api/agent/slabs/demo/check", {"id": "z", "resolve": "D1"}).status == 400
    for command in ("cut", "resolve", "reopen", "send"):
        out = bench.cli(command, "--slab", "demo", "D1")
        assert out.returncode != 0 and "invalid choice" in out.stderr
    assert (bench.home / "slabs" / "demo" / "directives.jsonl").read_text() == ""


def test_drafts_are_invisible_until_send_and_preview_writes_nothing(bench):
    seeded(bench)
    before = (bench.home / "slabs" / "demo" / "directives.jsonl").read_text()
    preview = bench.post("/api/ui/slabs/demo/cut-preview",
                         {"drafts": [{"type": "cut", "families": ["mlp"]}, cut_lanes("ghost")]})
    assert preview.status == 200
    body = preview.json()
    assert body["drafts"][0]["lane_ids"] == ["x", "x1"] and "never logged" in body["drafts"][1]["error"]
    assert (bench.home / "slabs" / "demo" / "directives.jsonl").read_text() == before
    assert steer(bench)["directive_rev"] == 0


def test_send_is_atomic_numbered_once_per_batch_and_idempotent_on_its_batch_id(bench):
    seeded(bench)
    failed = send(bench, cut_lanes("x"), cut_lanes("ghost"))
    assert failed.status == 400 and "ghost" in failed.json()["error"]
    assert steer(bench)["directive_rev"] == 0

    first = send(bench, cut_lanes("x"), {"type": "cut", "families": ["cnn"]}, batch="b-1").json()
    retry = send(bench, cut_lanes("x"), {"type": "cut", "families": ["cnn"]}, batch="b-1").json()
    assert first["rev"] == retry["rev"] == 1 and retry["idempotent"] is True
    assert [d["id"] for d in retry["directives"]] == ["D1", "D2"]
    second = send(bench, cut_lanes("y")).json()
    assert second["rev"] == 2 and second["directives"][0]["id"] == "D3"
    assert bench.slab("demo")["header"]["steers"] == 2


def test_tier_rename_merge_and_split_never_change_the_families_a_cut_locked(bench):
    bench.open(name="demo", tiers=["dense"])
    cli_log(bench, "--id", "root", "--score", "0.5", "--baseline")
    for lane_id, fam in (("a", "mlp"), ("b", "cnn"), ("c", "rnn")):
        cli_log(bench, "--id", lane_id, "--parent", "root", "--family", fam, "--score", "0.6")
    tiers = "/api/ui/slabs/demo/tiers"
    assert bench.post(tiers, {"op": "assign", "family": "mlp", "tier": "dense"}).status == 200
    assert bench.post(tiers, {"op": "assign", "family": "cnn", "tier": "dense"}).status == 200

    sent = send(bench, {"type": "cut", "tier": "dense"}).json()
    locked = sent["directives"][0]["targets"]
    # A pre-declared Tier holds its namesake family too: the exact ids it held at Send.
    assert locked == {"lanes": [], "families": ["cnn", "dense", "mlp"]}
    assert sent["directives"][0]["source"] == {"kind": "tier", "tier": "dense"}

    assert bench.post(tiers, {"op": "rename", "tier": "dense", "name": "convex"}).status == 200
    assert bench.post(tiers, {"op": "split", "tier": "convex", "families": ["cnn"], "name": "conv"}).status == 200
    assert bench.post(tiers, {"op": "promote", "family": "rnn", "name": "recurrent"}).status == 200
    assert bench.post(tiers, {"op": "merge", "tiers": ["convex", "recurrent"]}).status == 200

    d1 = bench.slab("demo")["directives_all"][0]
    assert d1["targets"] == locked
    assert cli_log(bench, "--id", "r2", "--parent", "c", "--score", "0.7").returncode == 0    # rnn: not Cut
    assert cli_log(bench, "--id", "m2", "--parent", "a", "--score", "0.7").returncode == 4    # mlp: Cut


def test_imported_rows_are_judged_too(bench):
    seeded(bench)
    send(bench, cut_lanes("x"))
    rows = [{"line": 2, "key": "a" * 64, "root": False, "request": {"id": "imp1", "parents": ["x1"], "score": 0.4}},
            {"line": 3, "key": "b" * 64, "root": True, "request": {"id": "imp2", "score": 0.4}}]
    resp = bench.post("/api/agent/slabs/demo/import", {"source": "ledger.csv", "rows": rows})
    assert resp.status == 200, resp.text
    assert lane(bench, "imp1")["verdict"] == "violated"
    assert lane(bench, "imp2")["verdict"] == "verified"   # a declared root is a baseline


def test_a_baseline_with_parents_is_refused(bench):
    seeded(bench)
    assert bench.log("demo", id="b", parents=["root"], baseline=True).status == 400
    out = bench.cli("check", "--slab", "demo", "--id", "b", "--parent", "root", "--baseline")
    assert out.returncode == 1 and "baseline has no parents" in out.stderr


def test_steer_is_read_only_and_never_starts_the_daemon(tmp_path):
    port = free_port()
    home, logs = tmp_path / "home", tmp_path / "logs"
    out = run_bench("steer", "--slab", "demo", port=port, home=home, log_dir=logs, autostart=True)
    assert out.returncode == 1 and "not running" in out.stderr
    assert not home.exists() or not (home / "slabs").exists()
