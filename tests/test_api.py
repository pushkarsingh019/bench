"""Seam 1 — the HTTP API and the CLI.

These tests drive real `bench serve` processes through HTTP and the `bench`
CLI only. Nothing below this seam is touched. Later tickets append their own
sections below, under a `# --- NN: ... ---` header.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import threading
import time

import pytest

from conftest import free_port, run_bench


# --- 01: walking skeleton -------------------------------------------------


# serve & status


def test_bench_serve_answers_health_from_its_own_store(bench):
    health = bench.get("/api/health").json()

    assert health["ok"] is True
    assert health["service"] == "bench"
    assert health["slabs"] == []


def test_bench_status_reports_liveness_and_then_absence(bench):
    up = bench.cli("status")
    assert up.returncode == 0, up.stderr
    assert f"running at http://127.0.0.1:{bench.port}" in up.stdout

    bench.stop()
    down = bench.cli("status")
    assert down.returncode == 1
    assert "not running" in down.stdout


def test_status_lists_each_slab_with_its_multiplicity_header(bench):
    bench.cli("open", "--name", "demo", "--budget", "10")
    bench.cli("log", "--slab", "demo", "--id", "a", "--score", "0.5")

    out = bench.cli("status", "--slab", "demo")

    assert out.returncode == 0, out.stderr
    assert "demo: best 0.5 · evals 1/10 · 0 steers · unsealed · 1 entries" in out.stdout


def test_the_cli_never_starts_a_daemon_when_autostart_is_disabled(tmp_path):
    port = free_port()

    out = run_bench("open", "--name", "x", port=port, home=tmp_path / "home", log_dir=tmp_path / "logs")

    assert out.returncode == 1
    assert "not running" in out.stderr
    assert not (tmp_path / "home").exists()


def test_the_cli_refuses_a_daemon_serving_a_different_store(bench, tmp_path):
    out = run_bench("open", "--name", "x", port=bench.port, home=tmp_path / "elsewhere",
                    log_dir=tmp_path / "logs")

    assert out.returncode == 1
    assert "refusing to write to the wrong store" in out.stderr
    assert bench.get("/api/ui/slabs").json()["slabs"] == []


def test_open_auto_starts_the_daemon_when_its_port_is_closed(tmp_path):
    port = free_port()
    home, logs = tmp_path / "home", tmp_path / "logs"
    try:
        out = run_bench("open", "--name", "auto", port=port, home=home, log_dir=logs, autostart=True)
        assert out.returncode == 0, out.stderr + out.stdout
        status = run_bench("status", port=port, home=home, log_dir=logs)
        assert status.returncode == 0
        assert "auto: " in status.stdout
        assert (logs / "bench.log").exists()
    finally:
        _kill_daemon_on(port, home)


def _kill_daemon_on(port: int, home) -> None:
    """Stop whatever daemon the auto-start test left on `port`, however the test
    went — but only if it serves this test's own store."""
    import http.client

    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("GET", "/api/health")
        health = json.loads(conn.getresponse().read())
        conn.close()
    except (OSError, ValueError):
        return
    if health.get("service") == "bench" and os.path.realpath(health["home"]) == os.path.realpath(home):
        os.kill(health["pid"], signal.SIGTERM)


# open


def test_open_by_name_opens_an_unsealed_slab(bench):
    out = bench.cli("open", "--name", "quick-loop")

    assert out.returncode == 0, out.stderr
    assert "opened slab quick-loop (unsealed)" in out.stdout
    assert f"http://127.0.0.1:{bench.port}/?slab=quick-loop" in out.stdout
    slab = bench.slab("quick-loop")
    assert slab["slab"]["sealed"] is False
    assert slab["slab"]["contract"] is None
    assert slab["seals"] == []
    assert slab["header"]["text"].endswith("unsealed")


def test_open_with_contract_files_seals_the_manifest_and_contract(bench, project):
    (project / "EVAL.md").write_text("# score = mean partial r\n")
    (project / "eval.py").write_text("print('eval')\n")

    out = bench.cli(
        "open", "EVAL.md", "eval.py", "--name", "vmhvl",
        "--direction", "min", "--epsilon", "0.005", "--budget", "50",
        "--tiers", "baseline,o_k_invariance", "--guard", "partial_r>=0.15,leak==false",
        cwd=project,
    )

    assert out.returncode == 0, out.stderr
    assert "opened slab vmhvl (sealed, seal 1" in out.stdout
    slab = bench.slab("vmhvl")
    manifest = {m["path"]: m["sha256"] for m in slab["slab"]["contract"]["manifest"]}
    assert manifest == {
        str((project / "EVAL.md").resolve()): hashlib.sha256(b"# score = mean partial r\n").hexdigest(),
        str((project / "eval.py").resolve()): hashlib.sha256(b"print('eval')\n").hexdigest(),
    }
    assert slab["slab"]["sealed"] is True
    assert slab["slab"]["direction"] == "min"
    assert slab["slab"]["epsilon"] == 0.005
    assert slab["slab"]["budget"] == 50
    assert slab["slab"]["guards"] == [
        {"name": "partial_r", "op": ">=", "value": 0.15},
        {"name": "leak", "op": "==", "value": False},
    ]
    assert [t["name"] for t in slab["tiers"]] == ["baseline", "o_k_invariance", "unsorted"]
    assert [s["seal"] for s in slab["seals"]] == [1]
    assert slab["seals"][0]["started_at_entry"] == 1
    assert slab["header"]["text"] == "best — · evals 0/50 · 0 steers · seal 1"


def test_the_seal_does_not_depend_on_the_order_contract_files_are_named(bench, project):
    (project / "a.md").write_text("a")
    (project / "b.py").write_text("b")
    bench.cli("open", "a.md", "b.py", "--name", "one", cwd=project)
    bench.cli("open", "b.py", "a.md", "--name", "two", cwd=project)

    assert bench.slab("one")["seals"][0]["hash"] == bench.slab("two")["seals"][0]["hash"]


def test_open_names_the_slab_after_the_project_directory_by_default(bench, project):
    out = bench.cli("open", cwd=project)

    assert out.returncode == 0, out.stderr
    slab = bench.slab("project")
    assert slab["slab"]["dir"] == str(project.resolve())


def test_a_missing_contract_file_fails_loudly(bench, project):
    out = bench.cli("open", "NOPE.md", "--name", "x", cwd=project)

    assert out.returncode == 1
    assert "NOPE.md" in out.stderr
    assert bench.get("/api/ui/slabs").json()["slabs"] == []


def test_reopening_attaches_and_never_rewrites_the_slab(bench):
    bench.cli("open", "--name", "demo", "--budget", "10", "--direction", "max")
    bench.cli("log", "--slab", "demo", "--id", "a", "--score", "1")

    again = bench.cli("open", "--name", "demo", "--budget", "99", "--direction", "min")

    assert again.returncode == 0, again.stderr
    assert "attached to slab demo" in again.stdout
    slab = bench.slab("demo")
    assert slab["slab"]["budget"] == 10
    assert slab["slab"]["direction"] == "max"
    assert [lane["id"] for lane in slab["lanes"]] == ["a"]


@pytest.mark.parametrize("body, needle", [
    ({"name": "Bad Slug!"}, "slab name"),
    ({"name": "../escape"}, "slab name"),
    ({"name": "ok", "direction": "sideways"}, "direction"),
    ({"name": "ok", "budget": 0}, "budget"),
    ({"name": "ok", "guards": [{"name": "r", "op": "~", "value": 1}]}, "guard"),
    ({"name": "ok", "surprise": 1}, "unknown open field"),
    ({}, "name or a dir"),
])
def test_open_rejects_malformed_requests(bench, body, needle):
    resp = bench.post("/api/agent/slabs/open", body)

    assert resp.status == 400
    assert needle in resp.json()["error"]


def test_open_rejects_an_unreadable_guard_spec_in_the_cli(bench):
    out = bench.cli("open", "--name", "x", "--guard", "partial_r=>0.1")

    assert out.returncode == 1
    assert "cannot read guard" in out.stderr


# log


def test_log_appends_a_lane_with_only_an_id(bench):
    bench.cli("open", "--name", "demo")

    out = bench.cli("log", "--slab", "demo", "--id", "autopsy-1")

    assert out.returncode == 0, out.stderr
    assert "lane autopsy-1 · entry 1 · new lane" in out.stdout
    lane = bench.lane("demo", "autopsy-1")
    assert lane["entry_index"] == 1
    assert lane["scored"] is False
    assert lane["score"] is None
    assert lane["parents"] == []


def test_log_records_every_optional_field(bench):
    bench.cli("open", "--name", "demo", "--tiers", "kernel")

    out = bench.cli(
        "log", "--slab", "demo", "--id", "k2", "--score", "0.81",
        "--parent", "k0", "--parent", "k1", "--family", "kernel",
        "--claim", "fused the inner loop", "--wave", "3",
        "--slice", "mouse1=0.7", "--slice", "mouse2=0.9",
        "--guard", "partial_r=0.2", "--guard", "leak=false",
        "--complexity", "412", "--commit", "abc1234",
        "--meta", "seed=7", "--meta", "note=first try",
    )

    assert out.returncode == 0, out.stderr
    lane = bench.lane("demo", "k2")
    assert lane["score"] == 0.81
    assert lane["parents"] == ["k0", "k1"]
    assert lane["family"] == "kernel"
    assert lane["claim"] == "fused the inner loop"
    assert lane["wave"] == 3
    assert lane["slices"] == {"mouse1": 0.7, "mouse2": 0.9}
    assert lane["guards"] == {"partial_r": 0.2, "leak": False}
    assert lane["complexity"] == 412
    assert lane["commit"] == "abc1234"
    assert lane["observations"][0]["meta"] == {"seed": 7, "note": "first try"}
    assert lane["observations"][0]["kind"] == "eval"
    assert lane["tier"] == "kernel"


def test_log_accepts_a_json_payload_and_flags_override_it(bench):
    bench.cli("open", "--name", "demo")
    payload = json.dumps({"score": 0.1, "family": "f", "slices": {"a": 1, "b": 2}, "parents": ["p"]})

    out = bench.cli("log", "--slab", "demo", "--id", "j", "--json", payload, "--score", "0.4", "--slice", "b=3")

    assert out.returncode == 0, out.stderr
    lane = bench.lane("demo", "j")
    assert lane["score"] == 0.4
    assert lane["family"] == "f"
    assert lane["parents"] == ["p"]
    assert lane["slices"] == {"a": 1, "b": 3}


def test_unscored_lanes_take_an_entry_index_without_consuming_eval_count(bench):
    bench.open(name="demo", budget=10)

    first = bench.log("demo", id="a", score=0.5).json()
    diag = bench.log("demo", id="autopsy", claim="why did a stall?").json()
    second = bench.log("demo", id="b", score=0.7).json()

    assert (first["entry_index"], first["eval_count"]) == (1, 1)
    assert (diag["entry_index"], diag["eval_count"]) == (2, 1)
    assert (second["entry_index"], second["eval_count"]) == (3, 2)
    header = bench.slab("demo")["header"]
    assert header["eval_count"] == 2
    assert header["entry_count"] == 3
    assert header["text"] == "best 0.7 · evals 2/10 · 0 steers · unsealed"


def test_an_identical_retry_is_idempotent(bench):
    bench.cli("open", "--name", "demo")
    args = ("log", "--slab", "demo", "--id", "a", "--score", "0.5", "--family", "f", "--slice", "s=1")

    first = bench.cli(*args)
    retry = bench.cli(*args)

    assert first.returncode == 0 and retry.returncode == 0, retry.stderr
    assert "identical retry, nothing appended" in retry.stdout
    slab = bench.slab("demo")
    assert len(slab["lanes"]) == 1
    assert len(slab["lanes"][0]["observations"]) == 1
    assert slab["header"]["eval_count"] == 1


def test_a_retry_sent_as_json_matches_the_same_request_sent_as_flags(bench):
    bench.cli("open", "--name", "demo")
    bench.cli("log", "--slab", "demo", "--id", "a", "--score", "0.5", "--parent", "root", "--slice", "s=1")

    retry = bench.cli("log", "--slab", "demo", "--id", "a",
                      "--json", json.dumps({"score": 0.5, "parents": ["root"], "slices": {"s": 1}}))

    assert retry.returncode == 0, retry.stderr
    assert "identical retry" in retry.stdout
    assert bench.slab("demo")["header"]["eval_count"] == 1


def test_an_identical_retry_after_a_daemon_restart_is_still_idempotent(bench):
    bench.open(name="demo")
    bench.log("demo", id="a", score=0.5)

    bench.restart()
    again = bench.log("demo", id="a", score=0.5).json()

    assert again["idempotent"] is True
    assert again["eval_count"] == 1
    assert len(bench.slab("demo")["lanes"]) == 1


def test_relogging_an_id_with_a_new_payload_appends_and_keeps_the_lane_identity(bench):
    bench.open(name="demo")
    bench.log("demo", id="a", score=0.5, family="f", parents=["root"])
    bench.log("demo", id="b", score=0.6)

    again = bench.log("demo", id="a", score=0.55, family="other", parents=[]).json()

    assert again["created"] is False and again["idempotent"] is False
    lane = bench.lane("demo", "a")
    assert lane["entry_index"] == 1
    assert lane["family"] == "f"
    assert lane["parents"] == ["root"]
    assert [o["score"] for o in lane["observations"]] == [0.5, 0.55]


def test_concurrent_logs_get_distinct_monotonic_entry_indexes(bench):
    bench.open(name="demo")
    results = []

    def log(i):
        results.append(bench.log("demo", id=f"lane-{i}", score=i / 10).json())

    threads = [threading.Thread(target=log, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(r["entry_index"] for r in results) == list(range(1, 13))
    assert bench.slab("demo")["header"]["eval_count"] == 12


def test_lanes_survive_a_daemon_restart(bench):
    bench.open(name="demo")
    bench.log("demo", id="a", score=0.5, claim="first")

    bench.restart()

    lane = bench.lane("demo", "a")
    assert (lane["entry_index"], lane["score"], lane["claim"]) == (1, 0.5, "first")


def test_logging_to_an_unknown_slab_is_a_404(bench):
    resp = bench.log("ghost", id="a")

    assert resp.status == 404
    assert "bench open" in resp.json()["error"]


@pytest.mark.parametrize("body, needle", [
    ({}, "id"),
    ({"id": "a/b"}, "lane id"),
    ({"id": "a", "score": "high"}, "score"),
    ({"id": "a", "score": True}, "score"),
    ({"id": "a", "claim": "two\nlines"}, "one line"),
    ({"id": "a", "parents": ["a"]}, "own parent"),
    ({"id": "a", "slices": {"s": "big"}}, "slices.s"),
    ({"id": "a", "kind": "audit"}, "kind"),  # 03: eval/recheck/holdout are valid
    ({"id": "a", "wave": 1.5}, "wave"),
    ({"id": "a", "scroe": 1}, "unknown log field"),
])
def test_log_rejects_malformed_payloads(bench, body, needle):
    bench.open(name="demo")

    resp = bench.log("demo", **body)

    assert resp.status == 400, resp.text
    assert needle in resp.json()["error"]
    assert bench.slab("demo")["lanes"] == []


def test_a_non_json_body_is_a_400_not_a_crash(bench):
    bench.open(name="demo")

    resp = bench.request("POST", "/api/agent/slabs/demo/lanes", raw=b"{not json")

    assert resp.status == 400
    assert bench.get("/api/health").status == 200


def test_log_finds_the_slab_opened_for_this_directory(bench, project, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    bench.cli("open", cwd=project)
    bench.cli("open", cwd=other)

    out = bench.cli("log", "--id", "a", "--score", "1", cwd=project)

    assert out.returncode == 0, out.stderr
    assert [lane["id"] for lane in bench.slab("project")["lanes"]] == ["a"]
    assert bench.slab("other")["lanes"] == []


def test_log_uses_bench_slab_and_refuses_to_guess_between_several(bench, tmp_path):
    bench.cli("open", "--name", "one")
    bench.cli("open", "--name", "two")

    ambiguous = bench.cli("log", "--id", "a", cwd=tmp_path)
    chosen = bench.cli("log", "--id", "a", cwd=tmp_path, env={"BENCH_SLAB": "two"})

    assert ambiguous.returncode == 1
    assert "pass --slab" in ambiguous.stderr
    assert chosen.returncode == 0, chosen.stderr
    assert [lane["id"] for lane in bench.slab("two")["lanes"]] == ["a"]
    assert bench.slab("one")["lanes"] == []


# the page


def test_the_page_is_plain_static_html_loading_plain_scripts(bench):
    page = bench.get("/")

    assert page.status == 200
    assert "text/html" in page.headers["Content-Type"]
    for asset in ("/static/core.js", "/static/api.js", "/static/slab.js", "/static/app.js",
                  "/static/bench.css", "/static/skins.css"):
        assert asset in page.text
        resp = bench.get(asset)
        assert resp.status == 200, asset
        assert resp.body


def test_static_serving_cannot_escape_the_web_folder(bench):
    assert bench.get("/static/../server.py").status == 404
    assert bench.get("/static/%2e%2e/server.py").status == 404
    assert bench.get("/elsewhere").status == 404


def test_the_ui_projection_groups_lanes_by_tier_with_scores_claims_and_header(bench):
    bench.open(name="demo", tiers=["baseline", "kernel"], budget=20)
    bench.log("demo", id="b0", score=0.4, family="baseline", claim="plain ridge")
    bench.log("demo", id="k1", score=0.6, family="kernel", parents=["b0"], claim="rbf kernel")
    bench.log("demo", id="x1", score=0.5, family="emergent")
    bench.log("demo", id="diag", claim="look at residuals")

    slab = bench.slab("demo")

    tiers = {t["name"]: t["lane_ids"] for t in slab["tiers"]}
    assert [t["name"] for t in slab["tiers"]] == ["baseline", "kernel", "unsorted"]
    assert tiers == {"baseline": ["b0"], "kernel": ["k1"], "unsorted": ["x1", "diag"]}
    lanes = {lane["id"]: lane for lane in slab["lanes"]}
    assert lanes["k1"]["claim"] == "rbf kernel"
    assert lanes["k1"]["score"] == 0.6
    assert lanes["x1"]["family"] == "emergent"  # the logged family is untouched by display
    assert slab["header"]["text"] == "best 0.6 · evals 3/20 · 0 steers · unsealed"
    assert slab["header"]["best_lane"] == "k1"


def test_the_slab_list_summarises_every_slab(bench):
    bench.open(name="one")
    bench.open(name="two", direction="min")
    bench.log("two", id="a", score=3)
    bench.log("two", id="b", score=2)

    slabs = {s["slug"]: s for s in bench.get("/api/ui/slabs").json()["slabs"]}

    assert set(slabs) == {"one", "two"}
    assert slabs["two"]["header"]["best"] == 2
    assert slabs["one"]["header"]["text"] == "best — · evals 0 · 0 steers · unsealed"


# seam separation


def test_agent_and_ui_seams_do_not_answer_for_each_other(bench):
    bench.open(name="demo")

    assert bench.post("/api/ui/slabs/open", {"name": "x"}).status in (404, 405)
    assert bench.post("/api/ui/slabs/demo/lanes", {"id": "a"}).status in (404, 405)
    assert bench.get("/api/agent/slabs").status == 404
    assert bench.get("/api/agent/slabs/demo").status == 404
    assert bench.post("/api/ui/slabs", {}).status == 405
    assert bench.get("/api/ui/slabs/demo").status == 200


@pytest.mark.parametrize("command", ["cut", "pin", "comment", "resolve"])
def test_the_cli_has_no_user_only_commands(bench, command):
    out = bench.cli(command, "--slab", "demo", "a")

    assert out.returncode != 0
    assert "invalid choice" in out.stderr


def test_the_cli_help_lists_only_agent_commands(bench):
    out = bench.cli("--help")

    assert out.returncode == 0
    # 05 adds import, tail; 07 adds chapter. Never a user-only action.
    import re

    commands = set(re.search(r"\{([a-z,]+)\}", out.stdout).group(1).split(","))
    assert {"serve", "status", "open", "log", "import", "tail", "chapter"} <= commands
    assert not commands & {"cut", "pin", "comment", "resolve", "reopen", "send"}


# --- 03: observations, Frontier & Spine, overturning -----------------------


def test_log_kind_flag_appends_typed_observations_defaulting_to_eval(bench):
    bench.cli("open", "--name", "demo")

    bench.cli("log", "--slab", "demo", "--id", "a", "--score", "0.5")
    out = bench.cli("log", "--slab", "demo", "--id", "a", "--score", "0.6", "--kind", "recheck")
    bench.cli("log", "--slab", "demo", "--id", "a", "--score", "0.4", "--kind", "holdout")

    assert out.returncode == 0, out.stderr
    assert "observation 2 (recheck) appended" in out.stdout
    lane = bench.lane("demo", "a")
    assert [o["kind"] for o in lane["observations"]] == ["eval", "recheck", "holdout"]
    assert lane["score"] == 0.6
    assert lane["holdout"]["n_obs"] == 1 and lane["holdout"]["score"] == 0.4
    assert bench.cli("log", "--slab", "demo", "--id", "a", "--kind", "audit").returncode != 0


def test_relogging_never_changes_immutable_lane_fields_and_says_what_it_ignored(bench):
    bench.cli("open", "--name", "demo")
    bench.cli("log", "--slab", "demo", "--id", "a", "--score", "0.5", "--parent", "root", "--family", "f")
    bench.cli("log", "--slab", "demo", "--id", "b", "--score", "0.6")

    out = bench.cli("log", "--slab", "demo", "--id", "a", "--score", "0.55",
                    "--parent", "b", "--family", "g")
    plain = bench.log("demo", id="a", score=0.56).json()

    assert out.returncode == 0, out.stderr
    assert "keeps its first family 'f'; ignored 'g'" in out.stderr
    assert "keeps its first parents ['root']; ignored ['b']" in out.stderr
    assert plain["ignored_lane_fields"] == {}  # omitting a field is not a conflict
    lane = bench.lane("demo", "a")
    assert (lane["entry_index"], lane["parents"], lane["family"]) == (1, ["root"], "f")
    assert lane["observations"][1]["ignored_lane_fields"] == {"parents": ["b"], "family": "g"}
    assert [o["score"] for o in lane["observations"]] == [0.5, 0.55, 0.56]


def test_only_a_repeat_of_the_latest_observation_is_an_idempotent_retry(bench):
    bench.open(name="demo")

    first = bench.log("demo", id="a", score=0.5).json()
    retry = bench.log("demo", id="a", score=0.5).json()
    other = bench.log("demo", id="a", score=0.7).json()
    again = bench.log("demo", id="a", score=0.5).json()

    assert (first["idempotent"], retry["idempotent"]) == (False, True)
    assert retry["observation"]["obs_index"] == 1
    assert (other["idempotent"], again["idempotent"]) == (False, False)
    assert [o["score"] for o in bench.lane("demo", "a")["observations"]] == [0.5, 0.7, 0.5]


def test_separate_seeds_with_the_same_score_both_land_and_aggregate(bench):
    bench.cli("open", "--name", "demo")

    for seed, score in (("1", "0.5"), ("2", "0.5"), ("2", "0.5"), ("3", "0.8")):
        bench.cli("log", "--slab", "demo", "--id", "a", "--score", score, "--meta", f"seed={seed}",
                  "--slice", f"m1={score}")

    lane = bench.lane("demo", "a")
    assert [o["meta"]["seed"] for o in lane["observations"]] == [1, 2, 3]
    score = lane["estimate"]["score"]
    assert (score["min"], score["max"], score["n_obs"]) == (0.5, 0.8, 3)
    assert score["mean"] == pytest.approx(0.6)
    assert lane["estimate"]["slices"]["m1"]["n_obs"] == 3
    assert bench.slab("demo")["header"]["eval_count"] == 1


def test_a_recheck_supersedes_the_estimate_over_http_and_keeps_history(bench):
    bench.open(name="demo")
    bench.log("demo", id="a", score=0.9, meta={"seed": 1})
    bench.log("demo", id="a", score=0.7, meta={"seed": 2})
    bench.log("demo", id="b", score=0.75)

    assert bench.slab("demo")["header"]["best_lane"] == "a"
    bench.log("demo", id="a", score=0.6, kind="recheck")

    slab = bench.slab("demo")
    a = next(lane for lane in slab["lanes"] if lane["id"] == "a")
    assert a["score"] == 0.6 and a["estimate"]["score"]["source"] == "recheck"
    assert [o["score"] for o in a["observations"]] == [0.9, 0.7, 0.6]
    assert slab["header"]["best_lane"] == "b"
    assert slab["frontier"]["lane_ids"] == ["a", "b"]


def test_guards_are_judged_by_bench_from_values_never_from_verdict_strings(bench):
    bench.open(name="demo", guards=[{"name": "partial_r", "op": ">=", "value": 0.15}])

    typed = bench.log("demo", id="a", score=0.9, guards={"partial_r": "pass"})
    bench.log("demo", id="b", score=0.9, guards={"partial_r": 0.1}, meta={"verdict": "pass"})
    bench.log("demo", id="c", score=0.5, guards={"partial_r": 0.2})

    assert typed.status == 400 and "guards.partial_r" in typed.json()["error"]
    slab = bench.slab("demo")
    b = next(lane for lane in slab["lanes"] if lane["id"] == "b")
    assert b["guard_status"] == "fail" and b["eligible"] is False
    assert slab["frontier"]["lane_ids"] == ["c"]


def test_frontier_respects_direction_and_epsilon_over_http(bench):
    bench.open(name="demo", direction="min", epsilon=0.1)
    for lane_id, score in (("a", 3.0), ("b", 2.95), ("c", 2.5), ("d", 2.45)):
        bench.log("demo", id=lane_id, score=score)

    slab = bench.slab("demo")

    assert slab["frontier"]["lane_ids"] == ["a", "c"]
    assert slab["header"]["best_lane"] == "c"


def test_a_late_holdout_failure_overturns_the_spine_end_to_end(bench):
    bench.cli("open", "--name", "demo", "--guard", "partial_r>=0.15,leak==false")
    ok = ("--guard", "partial_r=0.3", "--guard", "leak=false")
    bench.cli("log", "--slab", "demo", "--id", "a", "--score", "0.5", *ok)
    bench.cli("log", "--slab", "demo", "--id", "b", "--score", "0.7", "--parent", "a", *ok)
    bench.cli("log", "--slab", "demo", "--id", "c", "--score", "0.9", "--parent", "b", *ok)
    bench.cli("log", "--slab", "demo", "--id", "d", "--score", "0.8", "--parent", "a", *ok)

    before = bench.slab("demo")
    assert before["frontier"]["lane_ids"] == ["a", "b", "c"]
    assert before["spine"]["lane_ids"] == ["a", "b", "c"]

    out = bench.cli("log", "--slab", "demo", "--id", "c", "--kind", "holdout", "--score", "0.85",
                    "--guard", "partial_r=0.3", "--guard", "leak=true")

    assert out.returncode == 0, out.stderr
    assert "holdout failed guard(s) leak" in out.stdout
    after = bench.slab("demo")
    assert after["frontier"]["lane_ids"] == ["a", "b", "d"]
    assert after["spine"]["lane_ids"] == ["a", "d"]
    assert after["spine"]["overturned_from"] == "c"
    assert after["header"]["best_lane"] == "d"
    c = next(lane for lane in after["lanes"] if lane["id"] == "c")
    assert c["holdout_failed"] is True and c["overturned"] is True
    assert c["ineligible_reasons"] == ["holdout_failed"]
    assert [o["kind"] for o in c["observations"]] == ["eval", "holdout"]
    assert (c["entry_index"], c["parents"]) == (3, ["b"])


def test_the_log_response_reports_the_lane_standing_and_frontier(bench):
    bench.open(name="demo", guards=[{"name": "leak", "op": "==", "value": False}])
    bench.log("demo", id="a", score=0.5, guards={"leak": False})

    resp = bench.log("demo", id="a", kind="holdout", score=0.4, guards={"leak": True}).json()

    assert resp["lane"]["holdout_failed"] is True
    assert resp["frontier"] == {"leader": None, "lane_ids": [], "active_seal": None}


def test_the_page_loads_the_frontier_decorations(bench):
    page = bench.get("/")

    assert "/static/frontier.js" in page.text
    assert bench.get("/static/frontier.js").status == 200


# --- 02: live SSE updates, multi-slab switcher, Seal Seams -----------------

import socket  # noqa: E402  (kept inside this section so other sections' headers stay untouched)

import conftest  # noqa: E402
from conftest import BenchServer  # noqa: E402


class EventStream:
    """A raw reader for `GET /api/events` (conftest's `Response` reads to EOF,
    which a stream never reaches). Frames come back as `(event, data)`."""

    def __init__(self, port: int, timeout: float = 10.0, rcvbuf: int | None = None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if rcvbuf:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.sock.settimeout(timeout)
        self.sock.connect(("127.0.0.1", port))
        self.sock.sendall(b"GET /api/events HTTP/1.1\r\nHost: bench\r\nAccept: text/event-stream\r\n\r\n")
        self.buffer = b""
        self.status_line, self.headers = None, {}

    def read_head(self) -> None:
        while b"\r\n\r\n" not in self.buffer:
            self._fill()
        head, self.buffer = self.buffer.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        self.status_line = lines[0]
        self.headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}

    def _fill(self) -> None:
        chunk = self.sock.recv(65536)
        if not chunk:
            raise EOFError("stream closed")
        self.buffer += chunk

    def frame(self) -> dict:
        """The next raw frame as {field: value} (comments and retry included)."""
        if self.status_line is None:
            self.read_head()
        while b"\n\n" not in self.buffer:
            self._fill()
        raw, self.buffer = self.buffer.split(b"\n\n", 1)
        fields = {}
        for line in raw.decode("utf-8").split("\n"):
            key, _, value = line.partition(":")
            fields[key] = value[1:] if value.startswith(" ") else value
        return fields

    def next_event(self, name: str | None = None, timeout: float = 10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            fields = self.frame()
            if "event" not in fields:
                continue  # `retry:` or a `: keepalive` comment
            if name is None or fields["event"] == name:
                return fields["event"], json.loads(fields["data"])
        raise TimeoutError(f"no {name or 'event'} within {timeout}s")

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def stream(bench):
    opened = []

    def connect(**kw):
        s = EventStream(bench.port, **kw)
        opened.append(s)
        return s

    yield connect
    for s in opened:
        s.close()


def subscribed(connect):
    """A stream that has received its `hello`, so it is registered for events."""
    s = connect()
    s.next_event("hello")
    return s


def write_contract(project, **files):
    for name, text in files.items():
        (project / name).write_text(text)


# the stream


def test_the_event_stream_opens_with_retry_and_a_hello_naming_this_boot(bench, stream):
    s = stream()
    first = s.frame()
    event, hello = s.next_event()

    assert s.status_line.startswith("HTTP/1.1 200")
    assert s.headers["content-type"].startswith("text/event-stream")
    assert "content-length" not in s.headers
    assert first == {"retry": "1000"}
    assert event == "hello"
    assert hello["boot"] == bench.get("/api/health").json()["boot"]
    assert {"lane_logged", "seal_opened", "slab_opened", "chapter_added", "directives_sent",
            "directive_resolved", "tiers_updated"} <= set(hello["types"])


def test_logging_a_lane_broadcasts_lane_logged_and_a_retry_broadcasts_nothing(bench, stream):
    bench.open(name="demo", budget=10)
    s = subscribed(stream)

    bench.log("demo", id="a", score=0.5, claim="one-line mechanism")
    _, first = s.next_event("lane_logged")
    bench.log("demo", id="a", score=0.5, claim="one-line mechanism")  # identical retry
    bench.log("demo", id="b", score=0.7, parents=["a"])
    _, second = s.next_event()

    assert first["slug"] == "demo"
    assert first["lane_id"] == "a" and first["entry_index"] == 1 and first["created"] is True
    assert first["lane"]["claim"] == "one-line mechanism"
    assert first["summary"]["header"]["text"].startswith("best 0.5 · evals 1/10")
    assert first["stale_seal"] is False
    assert second["lane_id"] == "b"  # the retry in between published nothing


def test_opening_a_slab_broadcasts_slab_opened_with_its_summary(bench, stream):
    s = subscribed(stream)

    bench.open(name="fresh")
    _, data = s.next_event("slab_opened")

    assert data["slug"] == "fresh"
    assert data["summary"]["slug"] == "fresh"
    assert data["summary"]["sealed"] is False


def test_every_connected_tab_receives_every_event(bench, stream):
    bench.open(name="demo")
    tabs = [subscribed(stream) for _ in range(3)]

    bench.log("demo", id="a", score=1.0)

    assert [t.next_event("lane_logged")[1]["lane_id"] for t in tabs] == ["a", "a", "a"]
    assert bench.get("/api/health").json()["sse_clients"] == 3


def test_a_stalled_tab_never_blocks_bench_log(tmp_path, monkeypatch, stream):
    # A tab that never reads: its socket fills, its queue fills, it is dropped.
    real_env = conftest.base_env
    monkeypatch.setattr(conftest, "base_env",
                        lambda home, logs: {**real_env(home, logs), "BENCH_SSE_BACKLOG": "8"})
    server = BenchServer(tmp_path / "tuned")
    try:
        server.open(name="demo")
        stalled = EventStream(server.port, rcvbuf=4096)
        stalled.read_head()
        deadline = time.time() + 10
        while server.get("/api/health").json()["sse_clients"] < 1 and time.time() < deadline:
            time.sleep(0.02)
        claim = "x" * 16000
        slowest = 0.0
        for i in range(160):
            t0 = time.time()
            resp = server.log("demo", id=f"lane-{i}", score=float(i), claim=claim)
            slowest = max(slowest, time.time() - t0)
            assert resp.status == 200, resp.text
            if i > 20 and server.get("/api/health").json()["sse_clients"] == 0:
                break
        health = server.get("/api/health").json()

        assert health["sse_clients"] == 0, "the stalled tab should have been dropped"
        assert slowest < 2.0
        live = EventStream(server.port)
        live.next_event("hello")
        server.log("demo", id="after", score=1.0)
        assert live.next_event("lane_logged")[1]["lane_id"] == "after"
        live.close()
        stalled.close()
    finally:
        server.stop()


def test_a_restarted_daemon_ends_old_streams_and_greets_new_ones_with_a_new_boot(bench, stream):
    before = subscribed(stream)
    old_boot = bench.get("/api/health").json()["boot"]

    bench.restart()
    with pytest.raises((EOFError, ConnectionError, OSError)):
        while True:
            before.frame()
    _, hello = stream().next_event("hello")

    assert hello["boot"] != old_boot


def test_the_page_loads_the_live_and_switcher_scripts_before_boot(bench):
    page = bench.get("/").text

    assert page.index("/static/events.js") < page.index("/static/app.js")
    assert page.index("/static/switcher.js") < page.index("/static/app.js")
    assert 'id="corner"' in page
    for asset in ("/static/events.js", "/static/switcher.js"):
        assert bench.get(asset).status == 200


# many slabs


def test_one_daemon_keeps_slabs_isolated_while_logs_land_on_all_of_them(bench, stream):
    for slug in ("alpha", "beta", "gamma"):
        bench.open(name=slug)
    s = subscribed(stream)
    errors = []

    def writer(slug, n):
        for i in range(n):
            resp = bench.log(slug, id=f"{slug}-{i}", score=float(i))
            if resp.status != 200:
                errors.append(resp.text)

    threads = [threading.Thread(target=writer, args=(slug, 8)) for slug in ("alpha", "beta", "gamma")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    seen = {}
    for _ in range(24):
        _, data = s.next_event("lane_logged")
        seen.setdefault(data["slug"], []).append(data["lane_id"])

    assert errors == []
    for slug in ("alpha", "beta", "gamma"):
        lanes = bench.slab(slug)["lanes"]
        assert sorted(lane["entry_index"] for lane in lanes) == list(range(1, 9))
        assert {lane["id"].split("-")[0] for lane in lanes} == {slug}
        assert sorted(seen[slug]) == sorted(f"{slug}-{i}" for i in range(8))
    assert [s_["slug"] for s_ in bench.get("/api/ui/slabs").json()["slabs"]] == ["alpha", "beta", "gamma"]


# Seal Seams


def test_editing_any_contract_file_and_reopening_opens_the_next_seal_on_the_same_slab(bench, project, stream):
    write_contract(project, **{"EVAL.md": "# metric\n", "eval.py": "print(1)\n", "harness.py": "h\n"})
    bench.cli("open", "EVAL.md", "eval.py", "harness.py", "--name", "vm", cwd=project)
    for lane in ("a", "b"):
        bench.cli("log", "--slab", "vm", "--id", lane, "--score", "0.5")
    s = subscribed(stream)

    (project / "harness.py").write_text("h2\n")
    out = bench.cli("open", "EVAL.md", "eval.py", "harness.py", "--name", "vm", cwd=project)
    _, event = s.next_event("seal_opened")
    slab = bench.slab("vm")

    assert out.returncode == 0, out.stderr
    assert "attached to slab vm (sealed, seal 2" in out.stdout
    assert f"opened seal 2 at entry 3" in out.stdout
    assert [x["seal"] for x in slab["seals"]] == [1, 2]
    assert slab["seals"][1]["started_at_entry"] == 3
    assert slab["seals"][1]["changed"] == [str((project / "harness.py").resolve())]
    assert slab["seams"] == [{"seal": 2, "at_entry": 3, "hash": slab["seals"][1]["hash"],
                              "changed": [str((project / "harness.py").resolve())]}]
    assert slab["header"]["seal"] == 2
    assert slab["slab"]["contract"]["seal"] == 2
    assert [x["slug"] for x in bench.get("/api/ui/slabs").json()["slabs"]] == ["vm"]
    assert event["slug"] == "vm" and event["seal"]["seal"] == 2


def test_reopening_with_an_unchanged_contract_or_no_files_opens_no_seal(bench, project):
    write_contract(project, **{"EVAL.md": "m\n"})
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)

    same = bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    bare = bench.cli("open", "--name", "vm", cwd=project)

    assert "attached to slab vm (sealed, seal 1" in same.stdout
    assert "attached to slab vm (sealed, seal 1" in bare.stdout
    assert [x["seal"] for x in bench.slab("vm")["seals"]] == [1]


def test_reverting_a_contract_file_opens_a_new_seal_rather_than_reusing_an_old_one(bench, project):
    write_contract(project, **{"EVAL.md": "A"})
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    (project / "EVAL.md").write_text("B")
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    (project / "EVAL.md").write_text("A")
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)

    seals = bench.slab("vm")["seals"]

    assert [x["seal"] for x in seals] == [1, 2, 3]
    assert seals[2]["hash"] == seals[0]["hash"]


def test_ancestry_crosses_a_seal_seam_while_frontiers_stay_within_each_seal(bench, project):
    write_contract(project, **{"EVAL.md": "v1"})
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    bench.cli("log", "--slab", "vm", "--id", "old-best", "--score", "0.9")
    (project / "EVAL.md").write_text("v2")
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)

    out = bench.cli("log", "--slab", "vm", "--id", "child", "--score", "0.4", "--parent", "old-best")
    slab = bench.slab("vm")
    lanes = {lane["id"]: lane for lane in slab["lanes"]}

    assert out.returncode == 0, out.stderr
    assert lanes["child"]["parents"] == ["old-best"]
    assert (lanes["old-best"]["seal_scope"], lanes["child"]["seal_scope"]) == (1, 2)
    assert (lanes["old-best"]["seal"], lanes["child"]["seal"]) == (1, 2)
    assert slab["header"]["best"] == 0.4  # 0.9 lives behind the seam
    assert {f["seal"]: f["leader"] for f in slab["frontier"]["seals"]} == {1: "old-best", 2: "child"}


def test_logging_against_a_drifted_contract_appends_but_flags_the_lane_and_exits_nonzero(bench, project, stream):
    write_contract(project, **{"EVAL.md": "m", "eval.py": "e"})
    bench.cli("open", "EVAL.md", "eval.py", "--name", "vm", cwd=project)
    bench.cli("log", "--slab", "vm", "--id", "clean", "--score", "0.5")
    s = subscribed(stream)
    (project / "eval.py").write_text("e, but easier")

    out = bench.cli("log", "--slab", "vm", "--id", "drifted", "--score", "0.99")
    _, event = s.next_event("lane_logged")
    slab = bench.slab("vm")
    lane = next(x for x in slab["lanes"] if x["id"] == "drifted")
    eval_py = str((project / "eval.py").resolve())

    assert out.returncode == 3  # appended but flagged; distinct from 1 (error) and 2 (usage)
    assert "SEAL_DRIFT" in out.stderr and eval_py in out.stderr and "--re-seal" in out.stderr
    assert lane["entry_index"] == 2  # still appended, for audit honesty
    assert lane["stale_seal"] is True
    assert lane["observations"][0]["seal"] == 1
    assert lane["observations"][0]["stale_seal"] == {
        "seal": 1, "seal_hash": slab["seals"][0]["hash"], "changed": [eval_py], "missing": []}
    assert "stale_seal" in lane["ineligible_reasons"]
    assert lane["frontier"] is False and slab["header"]["best_lane"] == "clean"
    assert [x["seal"] for x in slab["seals"]] == [1]  # nothing re-sealed behind the user's back
    assert event["lane_id"] == "drifted" and event["stale_seal"] is True


def test_re_seal_on_log_opens_the_next_seal_and_lands_the_lane_under_it(bench, project):
    write_contract(project, **{"EVAL.md": "m"})
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    bench.cli("log", "--slab", "vm", "--id", "a", "--score", "0.5")
    (project / "EVAL.md").write_text("m2")

    out = bench.cli("log", "--slab", "vm", "--id", "b", "--score", "0.6", "--re-seal")
    again = bench.cli("log", "--slab", "vm", "--id", "c", "--score", "0.7")
    slab = bench.slab("vm")
    lanes = {lane["id"]: lane for lane in slab["lanes"]}

    assert out.returncode == 0, out.stderr
    assert "opened seal 2 at entry 2" in out.stdout
    assert again.returncode == 0, again.stderr
    assert [x["seal"] for x in slab["seals"]] == [1, 2]
    assert (lanes["b"]["seal"], lanes["b"]["stale_seal"]) == (2, False)
    assert (lanes["c"]["seal"], lanes["c"]["stale_seal"]) == (2, False)


def test_a_missing_contract_file_is_drift_on_log_and_an_error_on_re_seal(bench, project):
    write_contract(project, **{"EVAL.md": "m", "eval.py": "e"})
    bench.cli("open", "EVAL.md", "eval.py", "--name", "vm", cwd=project)
    (project / "eval.py").unlink()

    drift = bench.cli("log", "--slab", "vm", "--id", "a", "--score", "0.5")
    reseal = bench.cli("log", "--slab", "vm", "--id", "b", "--score", "0.5", "--re-seal")
    lane = bench.lane("vm", "a")

    assert drift.returncode == 3
    assert lane["observations"][0]["stale_seal"]["missing"] == [str((project / "eval.py").resolve())]
    assert reseal.returncode == 1
    assert "cannot re-seal" in reseal.stderr
    assert [lane["id"] for lane in bench.slab("vm")["lanes"]] == ["a"]


def test_a_log_without_contract_hashes_is_not_seal_checked(bench, project):
    write_contract(project, **{"EVAL.md": "m"})
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    (project / "EVAL.md").write_text("changed")

    resp = bench.log("vm", id="raw", score=0.5)  # plain HTTP, no `contract` field

    assert resp.status == 200, resp.text
    assert resp.json()["stale_seal"] is None
    assert resp.json()["seal"] == 1
    assert bench.lane("vm", "raw")["stale_seal"] is False


def test_an_identical_retry_after_drift_appends_nothing_and_opens_no_seal(bench, project):
    write_contract(project, **{"EVAL.md": "m"})
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    bench.cli("log", "--slab", "vm", "--id", "a", "--score", "0.5")
    (project / "EVAL.md").write_text("m2")

    retry = bench.cli("log", "--slab", "vm", "--id", "a", "--score", "0.5", "--re-seal")
    slab = bench.slab("vm")

    assert retry.returncode == 0, retry.stderr
    assert "identical retry" in retry.stdout
    assert [x["seal"] for x in slab["seals"]] == [1]
    assert len(slab["lanes"][0]["observations"]) == 1


def test_an_unsealed_slab_reopened_with_contract_files_opens_seal_1_at_the_current_entry(bench, project):
    bench.cli("open", "--name", "loose")
    bench.cli("log", "--slab", "loose", "--id", "early", "--score", "0.3")
    write_contract(project, **{"EVAL.md": "m"})

    out = bench.cli("open", "EVAL.md", "--name", "loose", cwd=project)
    bench.cli("log", "--slab", "loose", "--id", "late", "--score", "0.1")
    slab = bench.slab("loose")
    lanes = {lane["id"]: lane for lane in slab["lanes"]}

    assert out.returncode == 0, out.stderr
    assert "opened seal 1 at entry 2" in out.stdout
    assert slab["seals"][0]["started_at_entry"] == 2
    assert slab["seams"][0]["at_entry"] == 2
    assert (lanes["early"]["seal_scope"], lanes["late"]["seal_scope"]) == (None, 1)
    assert slab["header"]["best_lane"] == "late"


@pytest.mark.parametrize("body, needle", [
    ({"id": "x", "re_seal": True}, "re_seal needs"),
    ({"id": "x", "contract": "nope"}, "contract must be"),
    ({"id": "x", "contract": [{"path": "/a", "sha256": "zz"}]}, "sha256"),
    ({"id": "x", "re_seal": "yes", "contract": [{"path": "/a", "sha256": None}]}, "re_seal must be"),
    ({"id": "x", "re_seal": True, "contract": [{"path": "/a", "sha256": None}]}, "cannot re-seal"),
])
def test_log_rejects_malformed_seal_checks(bench, body, needle):
    bench.open(name="demo")

    resp = bench.log("demo", **body)

    assert resp.status == 400
    assert needle in resp.json()["error"]


def test_the_agent_seam_reports_the_active_seal_for_the_cli_to_rehash(bench, project):
    write_contract(project, **{"EVAL.md": "m"})
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    bench.open(name="loose")

    sealed = bench.get("/api/agent/slabs/vm/seal").json()
    loose = bench.get("/api/agent/slabs/loose/seal").json()

    assert sealed["sealed"] is True and sealed["seal"]["seal"] == 1
    assert [m["path"] for m in sealed["seal"]["manifest"]] == [str((project / "EVAL.md").resolve())]
    assert loose == {"sealed": False, "seal": None}


def test_relogging_a_seal_1_lane_after_a_re_seal_records_the_observations_own_seal(bench, project):
    # The lane stays in Seal 1 (identity is immutable); the new Observation says
    # it was measured under Seal 2. It is appended and kept, marked cross-Seal,
    # and stays out of the lane's Seal-1 estimate (see the cross-Seal section).
    write_contract(project, **{"EVAL.md": "v1"})
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    bench.cli("log", "--slab", "vm", "--id", "base", "--score", "0.5")
    (project / "EVAL.md").write_text("v2")

    out = bench.cli("log", "--slab", "vm", "--id", "base", "--score", "0.3", "--re-seal")
    slab = bench.slab("vm")
    lane = slab["lanes"][0]

    assert out.returncode == 0, out.stderr
    assert slab["seals"][1]["started_at_entry"] == 2  # Seal 2 opens with no lane under it yet
    assert (lane["seal"], lane["seal_scope"]) == (1, 1)
    assert [o["seal"] for o in lane["observations"]] == [1, 2]
    assert [o["stale_seal"] for o in lane["observations"]] == [None, None]
    assert [o["cross_seal"] for o in lane["observations"]] == [False, True]
    assert lane["cross_seal_count"] == 1
    assert lane["score"] == 0.5 and lane["estimate"]["score"]["n_obs"] == 1
    assert slab["header"]["eval_count"] == 1
    assert "logged under seal 2 but the lane belongs to seal 1" in out.stderr
    assert "--parent base" in out.stderr



# --- 04: byte-carrying artifacts, derived Complexity, `--src` diff ---------

import base64 as _b64  # noqa: E402
import zlib as _zlib  # noqa: E402

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><script>alert(1)</script><rect width="10" height="10"/></svg>'
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


def put(project, name, data):
    path = project / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


def logcli(bench, project, *args):
    out = bench.cli("log", "--slab", "art", *args, cwd=project)
    assert out.returncode == 0, out.stderr
    return out


def artifact(bench, lane_id, path, slug="art"):
    from urllib.parse import quote
    return bench.get(f"/api/ui/slabs/{slug}/artifact/{quote(lane_id, safe='')}/{quote(path)}")


def b64(data: bytes) -> str:
    return _b64.b64encode(data).decode("ascii")


def test_log_ships_src_diff_and_fig_bytes_that_outlive_the_project_files(bench, project):
    bench.open(name="art")
    put(project, "model.py", "def f(x):\n    return x\n")
    put(project, "pkg/helpers.py", "K = 1\n")
    put(project, "change.patch", "--- a\n+++ b\n")
    put(project, "loss.svg", SVG)

    logcli(bench, project, "--id", "c", "--score", "0.5", "--src", "model.py", "pkg/helpers.py",
           "--diff", "change.patch", "--fig", "loss.svg")
    for name in ("model.py", "pkg/helpers.py", "change.patch", "loss.svg"):
        (project / name).unlink()
    put(project, "model.py", "rewritten after the log\n")
    bench.restart()

    lane = bench.lane("art", "c")
    assert [(a["role"], a["name"], a["media_type"]) for a in lane["artifacts"]] == [
        ("src", "model.py", "text/plain"), ("src", "pkg/helpers.py", "text/plain"),
        ("diff", "change.patch", "text/plain"), ("fig", "loss.svg", "image/svg+xml")]
    src = artifact(bench, "c", "src/model.py")
    assert src.status == 200 and src.body == b"def f(x):\n    return x\n"
    assert src.headers["Content-Type"] == "text/plain; charset=utf-8"
    assert artifact(bench, "c", "src/pkg/helpers.py").body == b"K = 1\n"
    assert artifact(bench, "c", "diff/change.patch").body == b"--- a\n+++ b\n"
    fig = artifact(bench, "c", "fig/loss.svg")
    assert fig.status == 200 and fig.body == SVG
    assert fig.headers["Content-Type"] == "image/svg+xml"
    # The logged SVG is untrusted: never sniffed, never allowed to run script.
    assert fig.headers["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in fig.headers["Content-Security-Policy"]
    assert "default-src 'none'" in fig.headers["Content-Security-Policy"]
    # The bytes live in the store, named by content hash under artifacts/<id>/.
    stored = bench.home / "slabs" / "art" / "artifacts" / "c"
    assert sorted(p.name for p in stored.iterdir()) == sorted(a["sha256"] for a in lane["artifacts"])
    assert "data" not in json.dumps(lane["artifacts"])


def test_artifact_urls_resolve_through_the_lane_record_never_the_filesystem(bench, project):
    bench.open(name="art")
    put(project, "m.py", "x\n")
    logcli(bench, project, "--id", "c", "--src", "m.py")

    assert artifact(bench, "c", "src/m.py").status == 200
    assert artifact(bench, "c", "src/../../meta.json").status == 404
    assert artifact(bench, "c", "src/nope.py").status == 404
    assert artifact(bench, "ghost", "src/m.py").status == 404
    assert bench.get("/api/ui/slabs/art/artifact/c/meta.json").status == 404
    assert bench.request("HEAD", "/api/ui/slabs/art/artifact/c/src/m.py").body == b""


def test_a_png_figure_is_served_as_png(bench, project):
    bench.open(name="art")
    put(project, "fig.png", PNG)
    logcli(bench, project, "--id", "c", "--fig", "fig.png")

    resp = artifact(bench, "c", "fig/fig.png")

    assert resp.headers["Content-Type"] == "image/png" and resp.body == PNG


def test_complexity_is_derived_from_src_bytes_against_the_primary_parent(bench, project):
    bench.open(name="art")
    put(project, "m.py", "a = 1\nb = 2\n")
    put(project, "z.py", "zz\n")
    logcli(bench, project, "--id", "p", "--score", "0.4", "--src", "z.py", "m.py")
    put(project, "m.py", "a = 1\nb = 3\n\nc = 4\n")
    out = logcli(bench, project, "--id", "c", "--score", "0.5", "--parent", "p", "--src", "m.py", "z.py")

    parent, child = bench.lane("art", "p"), bench.lane("art", "c")
    assert parent["derived_complexity"]["zlib_bytes"] == len(_zlib.compress(b"a = 1\nb = 2\nzz\n", 9))
    assert parent["derived_complexity"]["diff_lines"] is None
    assert parent["derived_complexity"]["diff_basis"] == {"parent": None, "status": "no_parent"}
    assert child["derived_complexity"]["zlib_bytes"] == len(_zlib.compress(b"a = 1\nb = 3\n\nc = 4\nzz\n", 9))
    assert (child["derived_complexity"]["diff_added"], child["derived_complexity"]["diff_removed"]) == (2, 1)
    assert child["derived_complexity"]["diff_lines"] == 3
    assert child["complexity_view"]["source"] == "derived"
    assert "complexity (derived) zlib" in out.stdout and "diff 3 lines vs p" in out.stdout


def test_an_explicit_complexity_is_kept_and_nothing_is_derived(bench, project):
    bench.open(name="art")
    put(project, "m.py", "a\n")
    logcli(bench, project, "--id", "c", "--complexity", "7", "--src", "m.py")

    lane = bench.lane("art", "c")

    assert lane["complexity"] == 7 and lane["derived_complexity"] is None
    assert lane["complexity_view"] == {"source": "logged", "value": 7, "zlib_bytes": None,
                                       "diff_lines": None, "diff_parent": None}


def test_derived_diff_lines_edge_cases_over_http(bench, project):
    bench.open(name="art")
    put(project, "m.py", "a\n")
    logcli(bench, project, "--id", "bare", "--score", "0.1")
    logcli(bench, project, "--id", "orphan", "--src", "m.py", "--parent", "later")
    logcli(bench, project, "--id", "on-bare", "--src", "m.py", "--parent", "bare")
    logcli(bench, project, "--id", "later", "--src", "m.py")

    basis = {i: bench.lane("art", i)["derived_complexity"] for i in ("orphan", "on-bare", "later")}

    assert basis["orphan"]["diff_basis"] == {"parent": "later", "status": "parent_not_logged"}
    assert basis["on-bare"]["diff_basis"] == {"parent": "bare", "status": "parent_has_no_src"}
    assert basis["later"]["diff_basis"]["status"] == "no_parent"
    assert all(b["diff_lines"] is None and b["zlib_bytes"] > 0 for b in basis.values())
    # Frozen at log time: logging the parent afterwards does not rewrite the child.
    assert bench.lane("art", "orphan")["derived_complexity"]["diff_lines"] is None


def test_a_parent_logged_under_an_earlier_seal_is_still_diffed(bench, project):
    put(project, "EVAL.md", "v1")
    assert bench.cli("open", "EVAL.md", "--name", "art", cwd=project).returncode == 0
    put(project, "m.py", "a\nb\n")
    logcli(bench, project, "--id", "p", "--score", "0.5", "--src", "m.py")
    put(project, "EVAL.md", "v2")
    assert bench.cli("open", "EVAL.md", "--name", "art", cwd=project).returncode == 0
    put(project, "m.py", "a\nc\n")
    logcli(bench, project, "--id", "c", "--score", "0.4", "--parent", "p", "--src", "m.py")

    parent, child = bench.lane("art", "p"), bench.lane("art", "c")

    assert (parent["seal_scope"], child["seal_scope"]) == (1, 2)
    assert child["derived_complexity"]["diff_basis"] == {"parent": "p", "status": "ok"}
    assert child["derived_complexity"]["diff_lines"] == 2
    assert child["leader"] is True  # a new Seal: no comparison with p across the seam


def test_the_diff_route_gives_the_unified_src_diff_between_any_two_lanes(bench, project):
    bench.open(name="art")
    put(project, "m.py", "a\nb\n")
    logcli(bench, project, "--id", "p", "--src", "m.py")
    put(project, "m.py", "a\nB\n")
    logcli(bench, project, "--id", "c", "--parent", "p", "--src", "m.py")
    put(project, "m.py", "x\n")
    put(project, "n.py", "new\n")
    logcli(bench, project, "--id", "d", "--src", "m.py", "n.py")
    logcli(bench, project, "--id", "nosrc", "--parent", "p")

    default = bench.get("/api/ui/slabs/art/diff?b=c").json()
    any_pair = bench.get("/api/ui/slabs/art/diff?a=c&b=d").json()
    root = bench.get("/api/ui/slabs/art/diff?b=d").json()
    empty = bench.get("/api/ui/slabs/art/diff?b=nosrc").json()

    assert default["a"] == "p" and default["basis"] == {"parent": "p", "status": "ok"}
    assert default["src_diff"]["text"] == "--- p/m.py\n+++ c/m.py\n@@ -1,2 +1,2 @@\n a\n-b\n+B\n"
    assert default["src_diff"]["diff_lines"] == bench.lane("art", "c")["derived_complexity"]["diff_lines"] == 2
    assert any_pair["a"] == "c" and any_pair["basis"] is None
    assert {f["name"]: f["status"] for f in any_pair["src_diff"]["files"]} == {"m.py": "modified", "n.py": "added"}
    assert root["a"] is None and root["src_diff"]["status"] == "no_parent" and root["src_diff"]["text"] == ""
    assert empty["src_diff"]["status"] == "new_has_no_src"
    assert bench.get("/api/ui/slabs/art/diff?b=ghost").status == 404
    assert bench.get("/api/ui/slabs/art/diff?a=ghost&b=c").status == 404
    assert bench.get("/api/ui/slabs/art/diff").status == 400


def test_an_exact_retry_with_the_same_files_appends_nothing(bench, project):
    bench.open(name="art")
    put(project, "m.py", "a\n")
    put(project, "f.svg", SVG)
    first = logcli(bench, project, "--id", "c", "--score", "0.5", "--src", "m.py", "--fig", "f.svg")
    retry = logcli(bench, project, "--id", "c", "--score", "0.5", "--src", "m.py", "--fig", "f.svg")

    assert "new lane" in first.stdout
    assert "identical retry, nothing appended" in retry.stdout
    assert len(bench.lane("art", "c")["observations"]) == 1


def test_a_relog_with_new_bytes_appends_its_observation_but_never_replaces_the_snapshot(bench, project):
    bench.open(name="art")
    put(project, "m.py", "original\n")
    logcli(bench, project, "--id", "c", "--score", "0.5", "--src", "m.py")
    put(project, "m.py", "edited\n")

    out = logcli(bench, project, "--id", "c", "--score", "0.6", "--src", "m.py")

    lane = bench.lane("art", "c")
    assert len(lane["observations"]) == 2
    ignored = lane["observations"][1]["ignored_lane_fields"]["artifacts"]
    assert [(a["role"], a["name"]) for a in ignored] == [("src", "m.py")]
    assert ignored[0]["sha256"] == hashlib.sha256(b"edited\n").hexdigest()
    assert artifact(bench, "c", "src/m.py").body == b"original\n"
    assert "keeps the snapshot of its first log" in out.stderr
    # The ignored bytes were not stored.
    stored = bench.home / "slabs" / "art" / "artifacts" / "c"
    assert [p.name for p in stored.iterdir()] == [hashlib.sha256(b"original\n").hexdigest()]


def test_lane_ids_differing_only_in_case_keep_their_own_bytes(bench, project):
    bench.open(name="art")
    put(project, "m.py", "upper\n")
    logcli(bench, project, "--id", "A", "--src", "m.py")
    put(project, "m.py", "lower\n")
    logcli(bench, project, "--id", "a", "--src", "m.py")
    put(project, "m.py", "long\n")
    long_id = "é" * 200
    logcli(bench, project, "--id", long_id, "--src", "m.py")

    assert artifact(bench, "A", "src/m.py").body == b"upper\n"
    assert artifact(bench, "a", "src/m.py").body == b"lower\n"
    assert artifact(bench, long_id, "src/m.py").body == b"long\n"


def test_binary_sources_are_snapshotted_but_not_line_diffed(bench, project):
    bench.open(name="art")
    put(project, "w.bin", b"\x00\x01")
    put(project, "m.py", "a\n")
    logcli(bench, project, "--id", "p", "--src", "w.bin", "m.py")
    put(project, "w.bin", b"\x00\x02")
    put(project, "m.py", "b\n")
    logcli(bench, project, "--id", "c", "--parent", "p", "--src", "w.bin", "m.py")

    diff = bench.get("/api/ui/slabs/art/diff?b=c").json()["src_diff"]

    assert bench.lane("art", "c")["derived_complexity"]["diff_lines"] == 2
    assert {f["name"]: f.get("binary", False) for f in diff["files"]} == {"m.py": False, "w.bin": True}
    resp = artifact(bench, "c", "src/w.bin")
    assert resp.body == b"\x00\x02" and resp.headers["Content-Type"] == "application/octet-stream"


def test_the_cli_refuses_oversized_unreadable_or_mistyped_files_with_a_clear_error(bench, project):
    from bench.store import MAX_ARTIFACT_BYTES

    bench.open(name="art")
    put(project, "huge.py", b"x" * (MAX_ARTIFACT_BYTES + 1))
    put(project, "fake.svg", "not a picture")

    huge = bench.cli("log", "--slab", "art", "--id", "c", "--src", "huge.py", cwd=project)
    missing = bench.cli("log", "--slab", "art", "--id", "c", "--src", "gone.py", cwd=project)
    fake = bench.cli("log", "--slab", "art", "--id", "c", "--fig", "fake.svg", cwd=project)

    assert huge.returncode == 1 and "huge.py" in huge.stderr and "bytes" in huge.stderr
    assert missing.returncode == 1 and "cannot read --src gone.py" in missing.stderr
    assert fake.returncode == 1 and "not a PNG or SVG" in fake.stderr
    assert bench.slab("art")["lanes"] == []


@pytest.mark.parametrize("extra, needle", [
    ({"src": [{"name": "/etc/passwd", "data": ""}]}, "src name"),
    ({"src": [{"name": "../up.py", "data": ""}]}, "src name"),
    ({"src": [{"name": "a.py", "data": "!!!"}]}, "not valid base64"),
    ({"src": [{"name": "a.py", "data": ""}, {"name": "a.py", "data": ""}]}, "both named"),
    ({"src": "a.py"}, "src must be a list"),
    ({"fig": {"name": "x.svg", "data": b64(b"plain text")}}, "not a PNG or SVG"),
    ({"fig": {"name": "dir/x.svg", "data": b64(SVG)}}, "without folders"),
    ({"diff": {"name": "d", "data": "", "path": "/x"}}, "diff must be"),
])
def test_the_daemon_validates_artifact_payloads(bench, extra, needle):
    bench.open(name="art")

    resp = bench.log("art", id="c", **extra)

    assert resp.status == 400
    assert needle in resp.json()["error"]
    assert bench.slab("art")["lanes"] == []


def test_the_daemon_enforces_the_size_limits_too(bench):
    from bench.store import MAX_ARTIFACT_BYTES, MAX_BODY_BYTES

    bench.open(name="art")
    big = bench.log("art", id="c", src=[{"name": "a.py", "data": b64(b"x" * (MAX_ARTIFACT_BYTES + 1))}])
    assert big.status == 400 and "limit" in big.json()["error"]

    # A body over the limit is refused from its Content-Length, before it is read.
    with socket.create_connection(("127.0.0.1", bench.port), timeout=10) as sock:
        sock.sendall((f"POST /api/agent/slabs/art/lanes HTTP/1.1\r\nHost: x\r\n"
                      f"Content-Type: application/json\r\nContent-Length: {MAX_BODY_BYTES + 1}\r\n\r\n").encode())
        reply = sock.recv(4096).decode("utf-8", "replace")
    assert reply.startswith("HTTP/1.1 400") and "limit" in reply
    assert bench.slab("art")["lanes"] == []


def test_the_page_loads_the_detail_drawer_and_ancestry_arcs(bench):
    page = bench.get("/").text

    for asset in ("/static/drawer.js", "/static/arcs.js"):
        assert asset in page
        assert page.index(asset) < page.index("/static/app.js")
        assert bench.get(asset).status == 200
    drawer = bench.get("/static/drawer.js").text
    assert "innerHTML" not in drawer  # agent text and diffs go in as text
    assert "<img" not in drawer or "createElement('img')" in drawer


# --- cross-Seal observations ---
#
# Re-logging a lane after its Seal closed appends an Observation under the new
# Seal: kept and marked `cross_seal`, never in the lane's estimate, guards or
# holdout judgement. The log response and `bench log` say so; it is no error.


def sealed_then_resealed(bench, project):
    write_contract(project, **{"EVAL.md": "v1"})
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    bench.cli("log", "--slab", "vm", "--id", "base", "--score", "0.5")
    (project / "EVAL.md").write_text("v2")
    out = bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    assert "opened seal 2" in out.stdout, out.stdout + out.stderr


def test_the_log_response_reports_a_cross_seal_observation_and_keeps_it_out_of_the_estimate(bench, project):
    sealed_then_resealed(bench, project)

    resp = bench.log("vm", id="base", score=0.9, meta={"run": "2"})
    retry = bench.log("vm", id="base", score=0.9, meta={"run": "2"})
    child = bench.log("vm", id="base-v2", score=0.6, parents=["base"])
    body = resp.json()

    assert resp.status == 200
    assert body["cross_seal"] == {"obs_index": 2, "seal": 2, "lane_seal": 1}
    assert body["observation"]["cross_seal"] is True and body["seal"] == 2
    assert body["lane"]["score"] == 0.5 and body["lane"]["cross_seal_count"] == 1
    assert body["eval_count"] == 1
    assert retry.json()["idempotent"] is True and retry.json()["cross_seal"] == body["cross_seal"]
    assert child.json()["cross_seal"] is None and child.json()["observation"]["cross_seal"] is False
    slab = bench.slab("vm")
    lanes = {lane["id"]: lane for lane in slab["lanes"]}
    assert [o["cross_seal"] for o in lanes["base"]["observations"]] == [False, True]
    assert slab["frontier"]["seals"][0]["lane_ids"] == ["base"]
    assert (slab["frontier"]["active_seal"], slab["frontier"]["leader"]) == (2, "base-v2")
    assert slab["header"]["best"] == 0.6 and slab["header"]["eval_count"] == 2


def test_bench_log_warns_but_exits_zero_when_an_unsealed_lane_is_relogged_under_seal_1(bench, project):
    bench.cli("open", "--name", "loose")
    bench.cli("log", "--slab", "loose", "--id", "early", "--score", "0.3")
    write_contract(project, **{"EVAL.md": "m"})
    bench.cli("open", "EVAL.md", "--name", "loose", cwd=project)

    out = bench.cli("log", "--slab", "loose", "--id", "early", "--score", "0.9")
    lane = bench.lane("loose", "early")

    assert out.returncode == 0, out.stderr
    assert ("bench: warning: observation 2 on lane early was logged under seal 1 but the lane belongs "
            "to no seal (unsealed)") in out.stderr
    assert "to compete under seal 1, log a new lane with --parent early" in out.stderr
    assert len([line for line in out.stderr.splitlines() if "cross" in line or "logged under" in line]) == 1
    assert lane["seal_scope"] is None and lane["score"] == 0.3
    assert [o["cross_seal"] for o in lane["observations"]] == [False, True]


def test_a_lane_scored_only_under_a_later_seal_is_an_eval_look_but_off_every_frontier(bench, project):
    write_contract(project, **{"EVAL.md": "v1"})
    bench.cli("open", "EVAL.md", "--name", "vm", cwd=project)
    bench.cli("log", "--slab", "vm", "--id", "diag")  # unscored diagnostic under Seal 1
    (project / "EVAL.md").write_text("v2")

    out = bench.cli("log", "--slab", "vm", "--id", "diag", "--score", "0.9", "--re-seal")
    slab = bench.slab("vm")
    lane = slab["lanes"][0]

    assert out.returncode == 0, out.stderr
    assert "logged under seal 2 but the lane belongs to seal 1" in out.stderr
    assert lane["scored"] is False and "unscored" in lane["ineligible_reasons"]
    assert [f["lane_ids"] for f in slab["frontier"]["seals"]] == [[], []]
    assert slab["header"]["best"] is None
    assert slab["header"]["eval_count"] == 1  # every look is counted, even cross-Seal


# --- 05: historical import & live tail (`bench import`, `bench tail`) --------

import subprocess  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
VMHVL_63 = FIXTURES / "vmhvl_heldout_63.csv"
VMHVL_351 = FIXTURES / "vmhvl_heldout_max_351.csv"
VMHVL_FLAGS = ("--id", "candidate", "--score", "bio_signed_r_6", "--parent", "parent", "--family", "track",
               "--wave", "round", "--claim", "notes", "--slices", "bio_m*", "--guards", "partial_r_bio_6,leak_gate_pass")


def bench_import(bench, slug, path, *flags):
    """`bench import ... --json`: (exit code, the per-row report)."""
    out = bench.cli("import", str(path), "--slab", slug, "--json", *flags)
    assert out.stdout.strip(), out.stderr
    return out.returncode, json.loads(out.stdout)


def lane_records(bench, slug):
    return [json.loads(line) for line in
            (bench.home / "slabs" / slug / "lanes.jsonl").read_text().splitlines() if line.strip()]


def wait_for(predicate, what, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


# the real VMHvl ledgers


def test_the_real_63_row_vmhvl_ledger_imports_cleanly_and_saves_its_column_map(bench):
    bench.open(name="vmhvl", tiers=["baseline", "Track1", "Track2"],
               guards=[{"name": "leak_gate_pass", "op": "==", "value": True}])

    code, report = bench_import(bench, "vmhvl", VMHVL_63, *VMHVL_FLAGS)

    assert code == 0
    assert report["rows"] == 63
    assert report["counts"] == {"lane": 63, "observation": 0, "already_imported": 0, "duplicate_row": 0, "invalid": 0}
    slab = bench.slab("vmhvl")
    lanes = {lane["id"]: lane for lane in slab["lanes"]}
    assert len(lanes) == 63 and slab["header"]["eval_count"] == 59  # 4 unscored baselines take an entry only
    assert slab["header"]["entry_count"] == 63
    assert {t["name"]: len(t["lane_ids"]) for t in slab["tiers"]} == {"baseline": 8, "Track1": 41, "Track2": 14,
                                                                      "unsorted": 0}
    assert [lane["entry_index"] for lane in slab["lanes"]] == list(range(1, 64))  # file order
    assert sum(1 for lane in lanes.values() if lane["ancestry"] == "root") == 20
    assert all(lane["ancestry"] == "declared" for lane in lanes.values() if lane["ancestry"] != "root")
    assert all("root" not in lane["parents"] for lane in lanes.values())
    b0 = lanes["B0_direct_pca10_ols"]
    assert b0["family"] == "baseline" and b0["wave"] == 1 and b0["declared_root"] is True
    assert b0["claim"] == "Reproduces zero_shot_xclip primary on cfg"
    assert set(b0["slices"]) == {"bio_m30", "bio_m36", "bio_m37", "bio_m38", "bio_m835", "bio_m836"}
    assert b0["guards"] == {"leak_gate_pass": True, "partial_r_bio_6": -0.0347948318873476}
    assert b0["observations"][0]["meta"]["verdict"] == "baseline"  # the ledger's own verdict is meta only
    assert slab["frontier"]["leader"] == slab["header"]["best_lane"]
    assert slab["frontier"]["lane_ids"]
    saved = bench.get("/api/agent/slabs/vmhvl/column-map").json()["column_map"]
    assert saved["slices"] == ["bio_m*"] and saved["guards"] == ["partial_r_bio_6", "leak_gate_pass"]
    assert json.loads((bench.home / "slabs" / "vmhvl" / "meta.json").read_text())["column_map"] == saved


def test_the_real_351_row_vmhvl_ledger_imports_cleanly_and_bench_judges_its_leak_guard(bench):
    bench.open(name="max", tiers=["baseline", "Track1", "Track2"],
               guards=[{"name": "leak_gate_pass", "op": "==", "value": True}])

    code, report = bench_import(bench, "max", VMHVL_351, *VMHVL_FLAGS)

    assert code == 0
    assert report["counts"] == {"lane": 351, "observation": 0, "already_imported": 0, "duplicate_row": 0, "invalid": 0}
    slab = bench.slab("max")
    assert len(slab["lanes"]) == 351 and slab["header"]["eval_count"] == 347
    assert len({lane["wave"] for lane in slab["lanes"]}) == 29
    assert {t["name"]: len(t["lane_ids"]) for t in slab["tiers"]} == {"baseline": 8, "Track1": 327, "Track2": 16,
                                                                      "unsorted": 0}
    leaked = sorted(lane["id"] for lane in slab["lanes"] if lane["guard_status"] == "fail")
    assert leaked == ["F21h_siglip_raw_plus_xclip_raw_ok", "F21l_cross_encoder_geodesic_consensus"]
    assert not set(leaked) & set(slab["frontier"]["lane_ids"])
    assert slab["frontier"]["leader"] == "F39g_f31e_quad_plus_relu_pc6_w015_q2080_pca10"


def test_reimporting_is_idempotent_and_reuses_the_saved_column_map(bench):
    bench.open(name="vmhvl")
    bench_import(bench, "vmhvl", VMHVL_63, *VMHVL_FLAGS)
    before = lane_records(bench, "vmhvl")

    code, again = bench_import(bench, "vmhvl", VMHVL_63)  # no mapping flags: the saved map

    assert code == 0
    assert again["counts"] == {"lane": 0, "observation": 0, "already_imported": 63, "duplicate_row": 0, "invalid": 0}
    assert lane_records(bench, "vmhvl") == before  # nothing appended at all
    assert bench.slab("vmhvl")["header"]["eval_count"] == 59


def test_importing_the_351_row_ledger_over_the_63_row_one_skips_their_identical_rows(bench):
    bench.open(name="vmhvl")
    bench_import(bench, "vmhvl", VMHVL_63, *VMHVL_FLAGS)

    code, report = bench_import(bench, "vmhvl", VMHVL_351)

    # 59 rows are byte-identical in both ledgers; 4 were re-run with new numbers
    # (same ids), so they append Observations; 288 ids are new.
    assert code == 0
    assert report["counts"] == {"lane": 288, "observation": 4, "already_imported": 59, "duplicate_row": 0, "invalid": 0}
    slab = bench.slab("vmhvl")
    assert len(slab["lanes"]) == 351 and slab["header"]["eval_count"] == 347
    twice = sorted(lane["id"] for lane in slab["lanes"] if len(lane["observations"]) == 2)
    assert twice == ["F18a_pca10_physics_consensus", "F18b_pca10_f15a_f17b_blend",
                     "F18c_xclip_full_physics_consensus", "F18d_track2_beh_physics_consensus"]


# synthetic ledgers: repeated ids, bad rows, unknown ancestry


MESSY_CSV = (
    "cand,score,parent,fam,wave,leak,s_a,s_b,verdict\n"
    "A,0.5,root,base,1,True,0.1,0.2,promote\n"        # 2  declared root
    "B,0.6,A,x,1,True,0.3,,keep\n"                   # 3  empty slice cell stays missing
    "A,0.55,root,base,2,True,0.1,0.2,promote\n"       # 4  same id again: an Observation
    "C,0.7,,x,2,False,0.4,0.5,promote\n"             # 5  empty parent: unknown ancestry
    "D,0.8,ghost,x,2,True,0.5,0.6,promote\n"         # 6  parent never logged: kept, unknown
    "E,0.9,A;B,y,3,True,0.6,0.7,promote\n"           # 7  two parents in one cell
    "B,0.6,A,x,1,True,0.3,,keep\n"                   # 8  identical to line 3
    "F,high,A,x,3,True,0.1,0.1,promote\n"            # 9  invalid score
    "G,0.4,G,x,3,True,0.1,0.1,promote\n"             # 10 its own parent: refused by the daemon
    "H,0.3,A,x,3,True\n"                             # 11 torn row
    "A,0.52,root,base,3,True,0.1,0.2,promote\n"       # 12 a third Observation on A
)
MESSY_FLAGS = ("--id", "cand", "--score", "score", "--parent", "parent", "--family", "fam", "--wave", "wave",
               "--slices", "s_*", "--guards", "leak")


def test_every_row_of_a_messy_ledger_is_accounted_for_and_reimport_is_order_independent(bench, project):
    bench.open(name="messy")
    ledger = project / "ledger.csv"
    ledger.write_text(MESSY_CSV)

    code, report = bench_import(bench, "messy", ledger, *MESSY_FLAGS)

    assert code == 3  # some rows were skipped; each says why
    outcomes = {r["line"]: (r["outcome"], r.get("reason")) for r in report["results"]}
    assert sorted(outcomes) == list(range(2, 13))
    assert outcomes[8] == ("duplicate_row", "identical to line 3")
    assert outcomes[9] == ("invalid", "score 'high' is not a number")
    assert outcomes[10] == ("invalid", "a lane cannot be its own parent")
    assert outcomes[11] == ("invalid", "row has 6 cells but the header has 9")
    assert report["counts"] == {"lane": 5, "observation": 2, "already_imported": 0, "duplicate_row": 1, "invalid": 3}
    lanes = {lane["id"]: lane for lane in bench.slab("messy")["lanes"]}
    assert sorted(lanes) == ["A", "B", "C", "D", "E"]
    assert len(lanes["A"]["observations"]) == 3 and lanes["A"]["wave"] == 1  # lane fields fixed by the first row
    assert lanes["A"]["ancestry"] == "root" and lanes["A"]["parents"] == []
    assert lanes["C"]["ancestry"] == "orphan" and lanes["C"]["parents"] == [] and lanes["C"]["declared_root"] is False
    assert lanes["D"]["ancestry"] == "unknown_parent" and lanes["D"]["parents"] == ["ghost"]
    assert lanes["D"]["unknown_parents"] == ["ghost"]
    assert lanes["E"]["parents"] == ["A", "B"] and lanes["E"]["ancestry"] == "declared"
    assert "s_b" not in lanes["B"]["slices"]
    eval_count = bench.slab("messy")["header"]["eval_count"]
    before = lane_records(bench, "messy")

    # Same rows, reversed order: still nothing new (A's three rows replay out of order).
    header, *rows = MESSY_CSV.splitlines()
    ledger.write_text("\n".join([header] + rows[::-1]) + "\n")
    code, again = bench_import(bench, "messy", ledger)

    assert again["counts"] == {"lane": 0, "observation": 0, "already_imported": 7, "duplicate_row": 1, "invalid": 3}
    assert lane_records(bench, "messy") == before
    assert bench.slab("messy")["header"]["eval_count"] == eval_count


def test_a_jsonl_ledger_round_trips_with_nested_slices_and_list_parents(bench, project):
    bench.open(name="j")
    ledger = project / "runs.jsonl"
    rows = [{"id": "a", "score": 0.5, "parent": "root", "m": {"x": 0.1, "y": 0.2}, "ok": True},
            {"id": "b", "score": 0.7, "parent": ["a"], "m": {"x": 0.3}, "ok": True, "note": "two\nlines"},
            {"id": "c", "score": None, "parent": None, "m": {}, "ok": False}]
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows))

    code, report = bench_import(bench, "j", ledger, "--id", "id", "--score", "score", "--parent", "parent",
                                "--claim", "note", "--slices", "m.*", "--guards", "ok")
    code2, again = bench_import(bench, "j", ledger)

    assert code == 0 and report["format"] == "jsonl"
    assert report["counts"]["lane"] == 3
    assert again["counts"]["already_imported"] == 3
    lanes = {lane["id"]: lane for lane in bench.slab("j")["lanes"]}
    assert lanes["a"]["slices"] == {"m.x": 0.1, "m.y": 0.2} and lanes["a"]["ancestry"] == "root"
    assert lanes["b"]["parents"] == ["a"] and lanes["b"]["claim"] == "two lines"
    assert lanes["c"]["scored"] is False and lanes["c"]["ancestry"] == "orphan"
    assert lanes["c"]["guards"] == {"ok": False}
    assert bench.slab("j")["header"]["eval_count"] == 2


def test_a_mapped_column_missing_from_the_file_fails_before_anything_is_written(bench, project):
    bench.open(name="m")
    ledger = project / "l.csv"
    ledger.write_text("id,score\na,1\n")

    out = bench.cli("import", str(ledger), "--slab", "m", "--id", "id", "--score", "scroe", "--slices", "zz*")

    assert out.returncode == 1
    assert "column 'scroe' is not in the file" in out.stderr and "'zz*' matches no column" in out.stderr
    assert bench.slab("m")["lanes"] == []
    assert bench.get("/api/agent/slabs/m/column-map").json()["column_map"] is None


def test_import_without_flags_needs_a_saved_column_map(bench, project):
    bench.open(name="m")
    (project / "l.csv").write_text("id,score\na,1\n")

    out = bench.cli("import", "l.csv", "--slab", "m", cwd=project)  # FILE is read from the user's directory

    assert out.returncode == 1
    assert "no saved column map" in out.stderr


def test_import_prints_a_human_summary_and_finds_the_file_in_the_users_directory(bench, project):
    bench.cli("open", "--name", "m", cwd=project)
    (project / "l.csv").write_text("id,score\na,1\nb,2\n")

    out = bench.cli("import", "l.csv", "--id", "id", "--score", "score", cwd=project)

    assert out.returncode == 0, out.stderr
    assert "imported l.csv into slab m: 2 rows: +2 lanes, +0 observations" in out.stdout
    assert "best 2 · evals 2 · 0 steers · unsealed · 2 entries" in out.stdout


# the import route


def test_the_import_route_gives_each_row_an_outcome_and_refuses_a_malformed_envelope(bench):
    bench.open(name="r")
    key = "a" * 64

    ok = bench.post("/api/agent/slabs/r/import", {"source": "x.csv", "rows": [
        {"line": 2, "key": key, "root": True, "request": {"id": "a", "score": 1}},
        {"line": 3, "key": "b" * 64, "root": True, "request": {"id": "b", "parents": ["a"]}},
        {"line": 4, "key": "c" * 64, "request": {"id": "c", "surprise": 1}},
        {"line": 5, "key": key, "root": True, "request": {"id": "a", "score": 1}},
    ]})

    assert ok.status == 200, ok.text
    assert [(r["line"], r["outcome"]) for r in ok.json()["results"]] == [
        (2, "lane"), (3, "invalid"), (4, "invalid"), (5, "already_imported")]
    assert ok.json()["results"][1]["reason"] == "a declared root has no parents"
    assert "unknown log field" in ok.json()["results"][2]["reason"]
    obs = bench.lane("r", "a")["observations"][0]
    assert obs["import"] == {"key": key, "source": "x.csv", "line": 2}
    for body in ({"rows": "nope"}, {"rows": [{"key": "short", "request": {"id": "a"}}]},
                 {"rows": [], "surprise": 1}, {"rows": [{"key": key, "root": "yes", "request": {"id": "a"}}]}):
        assert bench.post("/api/agent/slabs/r/import", body).status == 400
    assert bench.post("/api/agent/slabs/nope/import", {"rows": []}).status == 404


def test_bench_log_cannot_declare_an_import_key_or_a_root_and_keeps_its_retry_rule(bench):
    bench.open(name="r")

    assert bench.log("r", id="a", score=1, root=True).status == 400
    assert bench.log("r", id="a", score=1, key="a" * 64).status == 400
    bench.log("r", id="a", score=1)
    retry = bench.log("r", id="a", score=1)

    assert retry.json()["idempotent"] is True
    assert bench.lane("r", "a")["ancestry"] == "orphan"


def test_an_import_publishes_one_event_per_batch_not_one_per_row(bench, stream):
    bench.open(name="vmhvl")
    s = subscribed(stream)

    bench_import(bench, "vmhvl", VMHVL_63, *VMHVL_FLAGS)
    _, event = s.next_event("lane_logged")
    bench.log("vmhvl", id="after", score=0.1)
    _, following = s.next_event()

    assert event["imported"] == {"lanes": 63, "observations": 0}
    assert event["summary"]["header"]["entry_count"] == 63
    assert following["lane_id"] == "after"  # nothing else was queued in between


# bench tail


def start_tail(bench, path, *flags, out_path):
    env = conftest.base_env(bench.home, bench.log_dir)
    env["BENCH_PORT"] = str(bench.port)
    with open(out_path, "wb") as out:
        return subprocess.Popen([sys.executable, "-m", "bench.cli", "tail", str(path), "--interval", "0.05", *flags],
                                cwd=str(conftest.REPO), env=env, stdout=out, stderr=subprocess.STDOUT)


def stop_tail(proc, sig=signal.SIGTERM):
    try:
        proc.send_signal(sig)
        return proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def lane_ids(bench, slug):
    return [lane["id"] for lane in bench.slab(slug)["lanes"]]


def test_tail_waits_for_the_file_pushes_complete_rows_live_and_stops_cleanly_on_sigterm(bench, tmp_path):
    bench.open(name="live")
    ledger = tmp_path / "ledger.csv"
    proc = start_tail(bench, ledger, "--id", "id", "--score", "score", "--parent", "parent",
                      out_path=tmp_path / "tail.out")
    try:
        wait_for(lambda: bench.get("/api/agent/slabs/live/column-map").json()["column_map"], "the saved map")
        wait_for(lambda: "waiting for ledger.csv" in (tmp_path / "tail.out").read_text(), "tail to wait")
        ledger.write_text("id,score,parent\na,0.1,root\nb,0.2,a\n")  # the file appears
        wait_for(lambda: lane_ids(bench, "live") == ["a", "b"], "the first rows")

        with open(ledger, "a") as fh:
            fh.write("c,0.3,b\nd,0.")  # a complete row, then a half-written one
            fh.flush()
        wait_for(lambda: lane_ids(bench, "live") == ["a", "b", "c"], "the complete row")
        assert "d" not in lane_ids(bench, "live")  # read in the same pass as c, held back
        with open(ledger, "a") as fh:
            fh.write("4,c\n")
        wait_for(lambda: lane_ids(bench, "live") == ["a", "b", "c", "d"], "the completed row")
        assert bench.lane("live", "d")["score"] == 0.4

        # Rotated: a new file with the old rows and one new row.
        rotated = tmp_path / "next.csv"
        rotated.write_text("id,score,parent\na,0.1,root\nb,0.2,a\nc,0.3,b\nd,0.4,c\ne,0.5,d\n")
        os.replace(rotated, ledger)
        wait_for(lambda: lane_ids(bench, "live") == ["a", "b", "c", "d", "e"], "the rotated file's new row")
        assert all(len(lane["observations"]) == 1 for lane in bench.slab("live")["lanes"])
    finally:
        code = stop_tail(proc)

    assert code == 0
    output = (tmp_path / "tail.out").read_text()
    assert "waiting for ledger.csv" in output and "was replaced" in output and "tail stopped" in output
    assert bench.slab("live")["header"]["eval_count"] == 5


def test_tail_reuses_the_saved_map_follows_jsonl_and_stops_on_sigint(bench, tmp_path, project):
    bench.open(name="live")
    ledger = project / "runs.jsonl"
    ledger.write_text(json.dumps({"id": "a", "score": 1}) + "\n")
    code, _ = bench_import(bench, "live", ledger, "--id", "id", "--score", "score")
    assert code == 0

    proc = start_tail(bench, ledger, "--slab", "live", out_path=tmp_path / "tail.out")  # no mapping flags
    try:
        with open(ledger, "a") as fh:
            fh.write(json.dumps({"id": "b", "score": 2}) + "\n")
        wait_for(lambda: lane_ids(bench, "live") == ["a", "b"], "the appended JSONL row")
        time.sleep(0.3)  # several more polls: the caught-up row a is never appended twice
        assert len(bench.lane("live", "a")["observations"]) == 1
    finally:
        code = stop_tail(proc, signal.SIGINT)

    assert code == 0
    assert "tail stopped" in (tmp_path / "tail.out").read_text()


def test_relogging_part_of_the_same_snapshot_is_not_a_conflict(bench, project):
    bench.open(name="art")
    put(project, "m.py", "a\n")
    put(project, "f.svg", SVG)
    logcli(bench, project, "--id", "c", "--score", "0.5", "--src", "m.py", "--fig", "f.svg")

    again = logcli(bench, project, "--id", "c", "--score", "0.6", "--src", "m.py", "--meta", "seed=2")

    assert "not stored" not in again.stderr
    assert "ignored_lane_fields" not in bench.lane("art", "c")["observations"][1]


# --- 06: physical Slab — Waves, Budget, Tiers ---------------------------------


def tiers_post(bench, slug, **body):
    return bench.post(f"/api/ui/slabs/{slug}/tiers", body)


def tiered_slab(bench):
    bench.open(name="tiers", tiers=["baseline", "kernel"])
    bench.log("tiers", id="b0", score=0.4, family="baseline")
    bench.log("tiers", id="k1", score=0.6, family="kernel", parents=["b0"])
    bench.log("tiers", id="r1", score=0.7, family="rbf", parents=["k1"])
    bench.log("tiers", id="p1", score=0.5, family="poly", parents=["k1"])
    bench.log("tiers", id="diag")


def families(bench, slug):
    return {lane["id"]: lane["family"] for lane in bench.slab(slug)["lanes"]}


def test_the_user_promotes_merges_splits_and_reorders_tiers_without_touching_logged_families(bench, stream):
    tiered_slab(bench)
    logged = families(bench, "tiers")
    records = (bench.home / "slabs" / "tiers" / "lanes.jsonl").read_text()
    s = subscribed(stream)

    steps = [
        {"op": "promote", "family": "rbf"},
        {"op": "promote", "family": "poly", "into": "kernel"},
        {"op": "merge", "tiers": ["kernel", "rbf"], "name": "kernels"},
        {"op": "split", "tier": "kernels", "families": ["poly"], "name": "poly"},
        {"op": "reorder", "order": ["poly", "kernels", "baseline"]},
    ]
    for step in steps:
        resp = tiers_post(bench, "tiers", **step)
        assert resp.status == 200, resp.text
        _, event = s.next_event("tiers_updated")
        assert event["slug"] == "tiers" and event["op"] == step["op"]

    slab = bench.slab("tiers")
    assert [(t["name"], t["lane_ids"], t["families"]) for t in slab["tiers"]] == [
        ("poly", ["p1"], ["poly"]),
        ("kernels", ["k1", "r1"], ["kernel", "rbf"]),
        ("baseline", ["b0"], ["baseline"]),
        ("unsorted", ["diag"], []),
    ]
    assert slab["tier_layout"]["rev"] == 5
    assert families(bench, "tiers") == logged  # every lane keeps its logged family
    assert (bench.home / "slabs" / "tiers" / "lanes.jsonl").read_text() == records  # nothing logged was touched
    assert event["rev"] == 5


def test_tier_edits_are_validated_and_a_stale_revision_is_refused(bench):
    tiered_slab(bench)

    assert tiers_post(bench, "tiers", op="promote", family="nope").status == 400
    assert "already exists" in tiers_post(bench, "tiers", op="create", name="kernel").json()["error"]
    assert tiers_post(bench, "tiers", op="rename", tier="unsorted", name="x").status == 400
    assert tiers_post(bench, "tiers", op="create", name="x", rev="1").status == 400
    assert tiers_post(bench, "nowhere", op="create", name="x").status == 404
    assert bench.slab("tiers")["tier_layout"]["rev"] == 0  # nothing above changed anything

    assert tiers_post(bench, "tiers", op="create", name="fresh", rev=0).status == 200
    stale = tiers_post(bench, "tiers", op="create", name="later", rev=0)

    assert stale.status == 409
    assert stale.json()["tier_layout"]["rev"] == 1
    assert [t["name"] for t in bench.slab("tiers")["tiers"]] == ["baseline", "kernel", "fresh", "unsorted"]


def test_concurrent_tier_edits_all_land_atomically(bench):
    import threading

    bench.open(name="many")
    results = []

    def create(i):
        results.append(tiers_post(bench, "many", op="create", name=f"t{i}").status)

    threads = [threading.Thread(target=create, args=(i,)) for i in range(12)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    slab = bench.slab("many")
    assert results == [200] * 12
    assert slab["tier_layout"]["rev"] == 12
    assert sorted(t["name"] for t in slab["tiers"]) == sorted([f"t{i}" for i in range(12)] + ["unsorted"])


def test_agents_cannot_change_tiers(bench):
    tiered_slab(bench)
    before = (bench.home / "slabs" / "tiers" / "tiers.json").read_text()

    assert bench.post("/api/agent/slabs/tiers/tiers", {"op": "create", "name": "x"}).status in (404, 405)
    bench.open(name="tiers", tiers=["something", "else"])  # re-opening never rewrites the layout
    out = bench.cli("tiers", "--slab", "tiers")

    assert out.returncode != 0 and "invalid choice" in out.stderr
    assert (bench.home / "slabs" / "tiers" / "tiers.json").read_text() == before
    assert [t["name"] for t in bench.slab("tiers")["tiers"]] == ["baseline", "kernel", "unsorted"]


def test_the_projection_places_lanes_in_wave_segments_and_accounts_the_budget_in_evals(bench):
    bench.open(name="waves", budget=3)
    bench.log("waves", id="a", score=0.1, wave=1)
    bench.log("waves", id="diag", wave=1)            # unscored: an entry slot, no eval
    bench.log("waves", id="b", score=0.2, wave=1, slices={"s1": 0.1, "s2": 0.3})
    bench.log("waves", id="c", score=0.3, wave=2)
    bench.log("waves", id="d", score=0.4, wave=2)    # the 4th eval: past the Budget
    bench.log("waves", id="late", score=0.5, wave=1)  # a late lane for wave 1
    before = {lane["id"]: (lane["wave_segment"], lane["wave_slot"]) for lane in bench.slab("waves")["lanes"]}
    bench.log("waves", id="e", score=0.6, wave=2)
    bench.log("waves", id="diag", score=0.05)         # the diagnostic lane is scored at last

    slab = bench.slab("waves")
    lanes = {lane["id"]: lane for lane in slab["lanes"]}
    assert [(w["label"], w["lane_ids"], w["continued"]) for w in slab["waves"]] == [
        ("W1", ["a", "diag", "b"], False), ("W2", ["c", "d"], False), ("W1", ["late"], True), ("W2", ["e"], True)]
    assert {i: (lanes[i]["wave_segment"], lanes[i]["wave_slot"]) for i in before} == before
    assert slab["budget"]["line_after_entry"] == 4 and slab["budget"]["over"] == 4
    assert [i for i in lanes if lanes[i]["over_budget"]] == ["diag", "d", "late", "e"]
    assert lanes["diag"]["eval_ordinal"] == 7
    assert slab["header"]["text"] == "best 0.6 · evals 7/3 · 0 steers · unsealed"
    assert slab["waves"][0]["by_slice"] == {"s1": {"min": 0.1, "max": 0.1}, "s2": {"min": 0.3, "max": 0.3}}
    assert slab["scales"][0]["lo"] <= 0.05 and slab["scales"][0]["hi"] >= 0.6


def test_the_page_loads_the_slab_scripts_and_reserves_the_mount_points(bench):
    page = bench.get("/").text

    for asset in ("/static/geometry.js", "/static/lanes.js", "/static/waves.js", "/static/hover.js",
                  "/static/zoom.js", "/static/tiers.js"):
        assert asset in page
        assert page.index(asset) < page.index("/static/app.js")
        assert bench.get(asset).status == 200
        assert "innerHTML" not in bench.get(asset).text  # agent text goes in as text
    for mount in ('id="lens"', 'id="draft-tray"', 'id="slab"'):
        assert mount in page
    assert "innerHTML" not in bench.get("/static/slab.js").text
