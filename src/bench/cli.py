"""`bench` — the command agents and wave-runner scripts call.

Every command talks to the local Bench daemon over HTTP. `open` and `log`
start the daemon if its port is closed (unless `BENCH_NO_AUTOSTART` is set);
`status` never does. The CLI carries bytes: it reads Contract files (and, from
ticket 04, `--src`/`--diff`/`--fig`) itself and ships hashes/bytes, so the
daemon never opens a project file.

There are deliberately no subcommands for user-only actions (cut, pin,
comment, resolve): those happen in the browser, through `/api/ui/*`, which
this CLI never calls.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from bench import cli_steer  # ticket 10
from bench.config import autostart_allowed, bench_port, log_dir, user_cwd
from bench.contract import manifest_entry, parse_guard_specs, parse_scalar
from bench.server import BindError, resolve_host


class CliError(Exception):
    """Printed as `bench: <message>` with exit status 1."""


# --- talking to the daemon -------------------------------------------------


def daemon_address() -> tuple[str, int]:
    try:
        host = resolve_host()
    except BindError as exc:
        raise CliError(str(exc))
    port = bench_port()
    if port == 0:
        raise CliError("BENCH_PORT=0 only makes sense for `bench serve`; set the daemon's real port")
    return host, port


def base_url(host: str, port: int) -> str:
    return f"http://{host}:{port}"


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except OSError:
        return False


def request(base: str, method: str, path: str, body: dict | None = None, timeout: float = 30) -> dict:
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            message = json.load(exc).get("error") or exc.reason
        except Exception:
            message = exc.reason
        raise CliError(f"{message} (HTTP {exc.code})") from None
    except (urllib.error.URLError, OSError) as exc:
        raise CliError(f"cannot reach the daemon at {base}: {exc}") from None


def health(base: str) -> dict:
    payload = request(base, "GET", "/api/health", timeout=5)
    if payload.get("service") != "bench":
        raise CliError(f"{base} is answering, but it is not Bench")
    expected = os.environ.get("BENCH_HOME")
    if expected and Path(payload.get("home", "")).resolve() != Path(expected).expanduser().resolve():
        raise CliError(
            f"the daemon at {base} serves the store {payload.get('home')}, "
            f"not BENCH_HOME={expected}; refusing to write to the wrong store"
        )
    return payload


def start_daemon(host: str, port: int, timeout: float = 30.0) -> None:
    """Start `bench serve` detached, logging to `log_dir()/bench.log`, and wait for it."""
    logs = log_dir()
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / "bench.log"
    with open(log_path, "ab") as log:
        subprocess.Popen(
            [sys.executable, "-m", "bench.cli", "serve", "--port", str(port)],
            stdout=log,
            stderr=log,
            stdin=subprocess.DEVNULL,
            cwd=str(Path.home()),
            start_new_session=True,
        )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if port_open(host, port):
            return
        time.sleep(0.1)
    raise CliError(f"started the daemon but {host}:{port} never opened; see {log_path}")


def connect(autostart: bool) -> str:
    """The daemon's base URL, starting the daemon first if allowed and needed."""
    host, port = daemon_address()
    base = base_url(host, port)
    if not port_open(host, port):
        if not autostart:
            raise CliError(f"Bench is not running on {host}:{port}")
        if not autostart_allowed():
            raise CliError(f"Bench is not running on {host}:{port} (auto-start disabled by BENCH_NO_AUTOSTART)")
        start_daemon(host, port)
    health(base)
    return base


def resolve_slab(base: str, explicit: str | None) -> str:
    """`--slab`, else `$BENCH_SLAB`, else the slab opened for this directory,
    else the only slab there is."""
    if explicit:
        return explicit
    if os.environ.get("BENCH_SLAB"):
        return os.environ["BENCH_SLAB"]
    slabs = health(base)["slabs"]
    here = str(user_cwd())
    mine = [s["slug"] for s in slabs if s.get("dir") == here]
    if len(mine) == 1:
        return mine[0]
    if len(slabs) == 1:
        return slabs[0]["slug"]
    if not slabs:
        raise CliError("no slab is open; run `bench open` first")
    names = ", ".join(s["slug"] for s in slabs)
    raise CliError(f"several slabs are open ({names}); pass --slab or set BENCH_SLAB")


# --- parsing helpers -------------------------------------------------------


def parse_pairs(pairs: list[str] | None, what: str) -> dict:
    out = {}
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep or not key.strip():
            raise CliError(f"{what} must be key=value; got {pair!r}")
        out[key.strip()] = parse_scalar(value)
    return out


# --- commands --------------------------------------------------------------


def cmd_serve(args) -> int:
    from bench.server import serve

    return serve(port=args.port, bind=args.bind)


def cmd_status(args) -> int:
    host, port = daemon_address()
    base = base_url(host, port)
    if not port_open(host, port):
        print(f"bench: not running on {host}:{port}")
        return 1
    state = health(base)
    print(f"bench: running at {base} (pid {state['pid']}, version {state['version']})")
    print(f"store: {state['home']}")
    slabs = state["slabs"]
    if args.slab:
        slabs = [s for s in slabs if s["slug"] == args.slab]
        if not slabs:
            raise CliError(f"no slab {args.slab!r}")
    if not slabs:
        print("no slabs yet; run `bench open`")
    for s in slabs:
        print(f"{s['slug']}: {s['header']['text']} · {s['header']['entry_count']} entries")
    return 0


def cmd_open(args) -> int:
    cwd = user_cwd()
    body: dict = {
        "dir": str((cwd / args.dir).resolve()) if args.dir else str(cwd),
        "direction": args.direction,
    }
    if args.name:
        body["name"] = args.name
    if args.files:
        manifest = []
        for name in args.files:
            path = (cwd / name).expanduser().resolve()
            try:
                data = path.read_bytes()
            except OSError as exc:
                raise CliError(f"cannot read contract file {name}: {exc.strerror or exc}")
            manifest.append(manifest_entry(str(path), data))
        body["contract"] = manifest
    if args.epsilon is not None:
        body["epsilon"] = args.epsilon
    if args.budget is not None:
        body["budget"] = args.budget
    if args.tiers:
        body["tiers"] = [t.strip() for spec in args.tiers for t in spec.split(",") if t.strip()]
    if args.guard:
        try:
            body["guards"] = parse_guard_specs(args.guard)
        except ValueError as exc:
            raise CliError(str(exc))
    base = connect(autostart=True)
    result = request(base, "POST", "/api/agent/slabs/open", body)
    slab = result["slab"]
    verb = "opened" if result["created"] else "attached to"
    seal = result.get("seal")
    sealing = f"sealed, seal {seal['seal']} {seal['hash'][:12]}" if seal else "unsealed"
    print(f"bench: {verb} slab {slab['slug']} ({sealing})")
    opened = result.get("seal_opened")
    if opened and not result["created"]:
        print(f"bench: contract changed ({', '.join(opened['changed']) or 'manifest'}); "
              f"opened seal {opened['seal']} at entry {opened['started_at_entry']}")
    print(f"{base}/?slab={slab['slug']}")
    return 0


def cmd_log(args) -> int:
    body: dict = {}
    if args.json_payload:
        try:
            body = json.loads(args.json_payload)
        except json.JSONDecodeError as exc:
            raise CliError(f"--json is not valid JSON: {exc}")
        if not isinstance(body, dict):
            raise CliError("--json must be a JSON object")
    body["id"] = args.id
    for field in ("score", "kind", "family", "claim", "wave", "complexity", "commit"):
        value = getattr(args, field)
        if value is not None:
            body[field] = value
    if args.parent:
        body["parents"] = args.parent
    for field, flags, what in (("slices", args.slice, "--slice"), ("guards", args.guard, "--guard"),
                               ("meta", args.meta, "--meta")):
        if flags:
            merged = dict(body.get(field) or {})
            merged.update(parse_pairs(flags, what))
            body[field] = merged
    body.update(read_artifacts(args.src, args.diff, args.fig))  # ticket 04: the CLI carries bytes
    if args.pred:  # ticket 16: prediction snapshot bytes
        from bench import probing

        try:
            body.update(probing.read_pred_cli(args.pred, user_cwd()))
        except ValueError as exc:
            raise CliError(str(exc)) from None
    if args.machine:  # ticket 15: Notional Machine pipeline snapshot bytes
        from bench import machine

        try:
            body.update(machine.read_machine_cli(args.machine, user_cwd()))
        except ValueError as exc:
            raise CliError(str(exc)) from None
    if args.probe:  # ticket 17: interventional probe JSON snapshot bytes
        from bench import probes

        try:
            body.update(probes.read_probes_cli(args.probe, user_cwd()))
        except ValueError as exc:
            raise CliError(str(exc)) from None
    body.update(cli_steer.log_fields(args))  # ticket 10: --ticket, --baseline
    base = connect(autostart=True)
    slug = resolve_slab(base, args.slab)
    body.update(contract_check(base, slug, args.re_seal))  # ticket 02
    result = request(base, "POST", f"/api/agent/slabs/{slug}/lanes", body)
    lane = result["lane"]
    if result["idempotent"]:
        what = "identical retry, nothing appended"
    elif result["created"]:
        what = "new lane"
    else:
        what = f"observation {result['observation']['obs_index']} ({result['observation']['kind']}) appended"
    print(f"bench: {slug} lane {lane['id']} · entry {lane['entry_index']} · {what}")
    print(f"bench: {result['header']['text']}")
    report_complexity(result, lane)  # ticket 04
    for field, value in (result.get("ignored_lane_fields") or {}).items():
        if field == "artifacts":  # ticket 04: name the files, not the descriptors
            kept = ", ".join(artifact_label(a) for a in lane.get("artifacts") or []) or "none"
            value = ", ".join(artifact_label(a) for a in value)
            print(f"bench: warning: lane {lane['id']} keeps the snapshot of its first log ({kept}); "
                  f"these were not stored: {value}", file=sys.stderr)
            continue
        print(f"bench: warning: lane {lane['id']} keeps its first {field} {lane.get(field)!r}; "
              f"ignored {value!r}", file=sys.stderr)
    if lane.get("holdout_failed"):
        failed = ", ".join(lane["holdout"]["failed_guards"])
        print(f"bench: holdout failed guard(s) {failed}; lane {lane['id']} is off the Frontier")
    cross = result.get("cross_seal")
    if cross:  # appended honestly, outside the lane's estimate; not an error
        def name(s):
            return "no seal (unsealed)" if s is None else f"seal {s}"
        print(f"bench: warning: observation {cross['obs_index']} on lane {lane['id']} was logged under "
              f"{name(cross['seal'])} but the lane belongs to {name(cross['lane_seal'])}: kept in its history, "
              f"never in its estimate, guards or Frontier standing; to compete under {name(cross['seal'])}, "
              f"log a new lane with --parent {lane['id']}", file=sys.stderr)
    return cli_steer.report_log(result, lane, report_seal(result, lane))  # ticket 10: verdict, exit 3/4/5


# --- 04: byte-carrying artifacts on `log` -----------------------------------


def artifact_name(path: Path, cwd: Path) -> str:
    """The name a file is stored under: its path relative to the directory
    the user stands in, or just its file name when it lives elsewhere."""
    try:
        return path.relative_to(cwd).as_posix()
    except ValueError:
        return path.name


def read_artifact(name: str, role: str, cwd: Path) -> tuple[str, bytes]:
    from bench.store import MAX_ARTIFACT_BYTES

    path = (cwd / name).expanduser().resolve()
    try:
        size = path.stat().st_size
        if not path.is_file():
            raise CliError(f"--{role} {name} is not a file")
        if size > MAX_ARTIFACT_BYTES:
            raise CliError(f"--{role} {name} is {size} bytes; Bench snapshots files up to "
                           f"{MAX_ARTIFACT_BYTES} bytes ({MAX_ARTIFACT_BYTES // (1024 * 1024)} MiB)")
        data = path.read_bytes()
    except OSError as exc:
        raise CliError(f"cannot read --{role} {name}: {exc.strerror or exc}")
    return artifact_name(path, cwd) if role == "src" else path.name, data


def read_artifacts(src: list[str] | None, diff: str | None, fig: str | None) -> dict:
    """Read `--src`/`--diff`/`--fig` here, in the CLI, and return their bytes
    as base64 JSON fields for the daemon (which never opens project files)."""
    import base64

    from bench.store import MAX_ARTIFACTS_BYTES, sniff_figure

    cwd = user_cwd()
    out: dict = {}
    total = 0
    if src:
        files, names = [], {}
        for given in src:
            name, data = read_artifact(given, "src", cwd)
            if name in names:
                if names[name] == data:
                    continue  # the same file named twice
                raise CliError(f"--src {given} and another --src would both be stored as {name!r}")
            names[name] = data
            total += len(data)
            files.append({"name": name, "data": base64.b64encode(data).decode("ascii")})
        out["src"] = files
    for role, given in (("diff", diff), ("fig", fig)):
        if given:
            name, data = read_artifact(given, role, cwd)
            if role == "fig" and sniff_figure(data) is None:
                raise CliError(f"--fig {given} is not a PNG or SVG image")
            total += len(data)
            out[role] = {"name": name, "data": base64.b64encode(data).decode("ascii")}
    if total > MAX_ARTIFACTS_BYTES:
        raise CliError(f"--src/--diff/--fig total {total} bytes; the limit per log is {MAX_ARTIFACTS_BYTES} bytes")
    return out


def artifact_label(desc: dict) -> str:
    return f"{desc['role']}/{desc['name']} ({desc['sha256'][:8]})"


def report_complexity(result: dict, lane: dict) -> None:
    derived = lane.get("derived_complexity")
    if not result.get("created") or not derived:
        return
    basis = derived["diff_basis"]
    if derived["diff_lines"] is not None:
        step = f"diff {derived['diff_lines']} lines vs {basis['parent']}"
    else:
        step = {"no_parent": "no parent to diff against",
                "parent_not_logged": f"parent {basis['parent']} not logged yet, no diff",
                "parent_has_no_src": f"parent {basis['parent']} has no --src snapshot, no diff"}.get(
                    basis["status"], "no diff")
    print(f"bench: complexity (derived) zlib {derived['zlib_bytes']} bytes · {step}")


# --- 02: the Seal check on `log` --------------------------------------------

#: `bench log` exit status when the lane was appended against a drifted
#: Contract (SPEC rule 1: still appended, flagged `stale_seal`, non-zero exit).
#: Not 1 (error, nothing appended) and not 2 (argparse usage error).
EXIT_STALE_SEAL = 3


def contract_check(base: str, slug: str, re_seal: bool) -> dict:
    """Re-hash the active Seal's Contract files, so the daemon can compare.

    The CLI carries bytes: it asks the daemon which files the Seal covers and
    reads them itself. A missing file is sent as `sha256: null` (drift), except
    under `--re-seal`, where it is an error: a Seal needs every file.
    """
    status = request(base, "GET", f"/api/agent/slabs/{slug}/seal")
    if not status.get("sealed"):
        if re_seal:
            raise CliError(f"slab {slug} is unsealed; seal a Contract with `bench open FILE ...`")
        return {}
    entries, missing = [], []
    for sealed in status["seal"]["manifest"]:
        try:
            data = Path(sealed["path"]).read_bytes()
        except OSError:
            missing.append(sealed["path"])
            entries.append({"path": sealed["path"], "sha256": None, "size": None})
            continue
        entries.append(manifest_entry(sealed["path"], data))
    if re_seal and missing:
        raise CliError(f"cannot re-seal: contract file(s) missing: {', '.join(missing)}; "
                       f"run `bench open` with the files the Contract holds now")
    body = {"contract": entries}
    if re_seal:
        body["re_seal"] = True
    return body


def report_seal(result: dict, lane: dict) -> int:
    opened = result.get("seal_opened")
    if opened:
        print(f"bench: contract changed ({', '.join(opened['changed'])}); "
              f"opened seal {opened['seal']} at entry {opened['started_at_entry']}")
    stale = result.get("stale_seal")
    if not stale:
        return 0
    drift = [f"changed {p}" for p in stale["changed"]] + [f"missing {p}" for p in stale["missing"]]
    print(f"bench: SEAL_DRIFT: lane {lane['id']} was appended but flagged stale_seal: the Contract "
          f"changed since seal {stale['seal']} ({'; '.join(drift)}). It is off the Frontier. "
          f"Re-run with --re-seal (or `bench open`) to open seal {stale['seal'] + 1}.", file=sys.stderr)
    return EXIT_STALE_SEAL


# --- 05: import & tail ---------------------------------------------------------
#
# Thin wrappers: `bench.importer` reads and maps rows (the CLI carries bytes),
# the daemon's import route appends them (`bench.api_import`).

#: `bench import` exit status when some rows were skipped as invalid (each is
#: reported with its reason; every other row was still imported).
EXIT_ROWS_SKIPPED = 3
IMPORT_CHUNK = 200


def column_map_from_flags(args) -> dict | None:
    """The column map the flags declare, or None when no mapping flag is given."""
    from bench.importer import COLUMN_ROLES, normalize_column_map
    from bench.store import Invalid

    body = {role: getattr(args, f"map_{role}") for role in COLUMN_ROLES}
    if args.slices:
        body["slices"] = args.slices
    if args.guards:
        body["guards"] = args.guards
    if args.root_token:
        body["root_tokens"] = args.root_token
    if args.parent_sep is not None:
        body["parent_separators"] = args.parent_sep
    if all(v is None for v in body.values()):
        return None
    try:
        return normalize_column_map(body)
    except Invalid as exc:
        raise CliError(str(exc))


def resolve_column_map(base: str, slug: str, args) -> tuple[dict, bool]:
    """`(map, from_flags)`: the flags' map when any mapping flag is given (it
    replaces the saved one), else the map saved on the slab."""
    from bench.importer import normalize_column_map

    cmap = column_map_from_flags(args)
    if cmap is not None:
        return cmap, True
    saved = request(base, "GET", f"/api/agent/slabs/{slug}/column-map")["column_map"]
    if not saved:
        raise CliError(f"slab {slug} has no saved column map; pass --id COL (and --score, --parent, ...)")
    return normalize_column_map(saved), False


def save_column_map(base: str, slug: str, cmap: dict) -> None:
    request(base, "POST", f"/api/agent/slabs/{slug}/column-map", {"column_map": cmap})


def send_rows(base: str, slug: str, source: str, rows: list[dict]) -> tuple[list[dict], dict]:
    """Post mapped rows in file order, in chunks. Returns (results, last response).
    The Seal check (ticket 02) rides along, as on `bench log`."""
    results, last = [], {}
    chunks = [rows[i:i + IMPORT_CHUNK] for i in range(0, len(rows), IMPORT_CHUNK)] or [[]]
    for chunk in chunks:
        body = {"source": source, "rows": chunk}
        body.update(contract_check(base, slug, False))
        last = request(base, "POST", f"/api/agent/slabs/{slug}/import", body, timeout=120)
        results.extend(last["results"])
    return results, last


def report_rows(results: list[dict]) -> None:
    for r in results:
        if r["outcome"] in ("invalid", "duplicate_row"):
            print(f"bench: line {r['line']} skipped ({r['outcome']}): {r['reason']}", file=sys.stderr)
        for field, value in (r.get("ignored_lane_fields") or {}).items():
            print(f"bench: warning: line {r['line']}: lane {r['id']} keeps its first {field}; "
                  f"ignored {value!r}", file=sys.stderr)


def describe(counts: dict) -> str:
    return (f"+{counts['lane']} lanes, +{counts['observation']} observations, "
            f"{counts['already_imported']} already imported, {counts['duplicate_row']} duplicate rows, "
            f"{counts['invalid']} invalid")


def ledger_path(name: str) -> Path:
    return (user_cwd() / name).expanduser()


def cmd_import(args) -> int:
    from bench.importer import Batcher, RowReader, check_columns, detect_format, tally

    path = ledger_path(args.file)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CliError(f"cannot read {args.file}: {exc.strerror or exc}")
    fmt = detect_format(path, args.format)
    reader = RowReader(fmt)
    raw = reader.feed(data) + reader.finish()
    base = connect(autostart=True)
    slug = resolve_slab(base, args.slab)
    cmap, from_flags = resolve_column_map(base, slug, args)
    if fmt == "csv":
        if reader.header is None:
            raise CliError(f"{args.file} has no CSV header")
        columns = reader.header
    else:
        columns = list(dict.fromkeys(k for r in raw if r.get("fields") for k in r["fields"]))
    problems = check_columns(cmap, columns) if columns else []
    if problems:
        raise CliError(f"{args.file}: {'; '.join(problems)}")
    if from_flags:
        save_column_map(base, slug, cmap)
    to_send, local = Batcher(cmap).take(raw)
    remote, last = send_rows(base, slug, path.name, to_send)
    results = sorted(local + remote, key=lambda r: r["line"] or 0)
    counts = tally(results)
    stale = sum(1 for r in results if r.get("stale_seal"))
    if args.json_out:
        print(json.dumps({"file": str(path), "slab": slug, "format": fmt, "rows": len(results),
                          "counts": counts, "entry_count": last.get("entry_count"),
                          "eval_count": last.get("eval_count"), "column_map": cmap,
                          "results": results}, indent=1))
    else:
        print(f"bench: imported {path.name} into slab {slug}: {len(results)} rows: {describe(counts)}")
        print(f"bench: {last['header']['text']} · {last['entry_count']} entries")
    report_rows(results)
    if stale:
        print(f"bench: SEAL_DRIFT: {stale} imported row(s) were flagged stale_seal (the Contract changed "
              f"since the active seal); they are off the Frontier", file=sys.stderr)
        return EXIT_STALE_SEAL
    return EXIT_ROWS_SKIPPED if counts["invalid"] else 0


def cmd_tail(args) -> int:
    """A foreground bridge: follow a growing ledger and push each newly
    complete row. SIGINT/SIGTERM stop it cleanly (exit 0)."""
    import signal
    import threading

    from bench.importer import Batcher, Follower, check_columns, detect_format, tally

    path = ledger_path(args.file)
    fmt = detect_format(path, args.format)
    base = connect(autostart=True)
    slug = resolve_slab(base, args.slab)
    cmap, from_flags = resolve_column_map(base, slug, args)
    if from_flags:
        save_column_map(base, slug, cmap)

    stop = threading.Event()
    previous = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
    follower, batcher = Follower(path, fmt), Batcher(cmap)
    header_checked = False
    queue: list[dict] = []
    say = lambda text, **kw: print(f"bench: {text}", flush=True, **kw)  # noqa: E731
    say(f"tailing {path} into slab {slug} (ctrl-c to stop)")
    if not path.exists():
        say(f"waiting for {path.name} to appear")

    def flush() -> None:
        nonlocal queue
        while queue:
            chunk = queue[:IMPORT_CHUNK]
            try:
                results, last = send_rows(base, slug, path.name, chunk)
            except CliError as exc:
                if "(HTTP 4" in str(exc):
                    raise  # the daemon refused the batch itself: retrying cannot help
                say(f"warning: {exc}; {len(queue)} row(s) queued, retrying", file=sys.stderr)
                return
            queue = queue[len(chunk):]
            counts = tally(results)
            counts["duplicate_row"] = 0
            say(f"lines {results[0]['line']}-{results[-1]['line']}: {describe(counts)} · {last['header']['text']}")
            report_rows(results)
            stale = sum(1 for r in results if r.get("stale_seal"))
            if stale:
                say(f"SEAL_DRIFT: {stale} row(s) flagged stale_seal (the Contract changed since the active "
                    f"seal); they are off the Frontier", file=sys.stderr)

    try:
        while not stop.is_set():
            rows, event = follower.poll()
            if event in ("truncated", "replaced"):
                say(f"{path.name} was {event}; reading it again from the start "
                    f"(rows already imported are skipped)")
                batcher, header_checked = Batcher(cmap), False
            if fmt == "csv" and not header_checked and follower.reader.header is not None:
                problems = check_columns(cmap, follower.reader.header)
                if problems:
                    raise CliError(f"{path.name}: {'; '.join(problems)}")
                header_checked = True
            if rows:
                to_send, local = batcher.take(rows)
                report_rows(local)
                queue.extend(to_send)
            flush()
            stop.wait(args.interval)
        flush()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if queue:
        say(f"stopped with {len(queue)} row(s) not delivered; re-run `bench tail` or `bench import` "
            f"to send them", file=sys.stderr)
    say("tail stopped")
    return 0


def add_ingest_parsers(sub) -> None:
    def mapping(p):
        p.add_argument("file", help="the CSV or JSONL ledger")
        p.add_argument("--slab", help="slab slug (default: $BENCH_SLAB, this directory's slab, or the only slab)")
        p.add_argument("--format", choices=("csv", "jsonl"), help="default: from the extension (.jsonl/.ndjson/.json = jsonl)")
        p.add_argument("--id", dest="map_id", metavar="COL", help="column holding the lane id (required with any mapping flag)")
        p.add_argument("--score", dest="map_score", metavar="COL", help="column holding the primary score")
        p.add_argument("--parent", dest="map_parent", metavar="COL", help="column holding the parent id(s)")
        p.add_argument("--family", dest="map_family", metavar="COL", help="column holding the family")
        p.add_argument("--wave", dest="map_wave", metavar="COL", help="column holding the wave number")
        p.add_argument("--claim", dest="map_claim", metavar="COL", help="column holding the one-line claim")
        p.add_argument("--complexity", dest="map_complexity", metavar="COL", help="column holding complexity")
        p.add_argument("--slices", action="append", metavar="'PREFIX*'", help="slice columns: glob pattern(s), comma-separated or repeated")
        p.add_argument("--guards", action="append", metavar="C1,C2", help="guard columns, comma-separated or repeated")
        p.add_argument("--root-token", dest="root_token", action="append", metavar="VALUE",
                       help="a parent-cell value meaning 'declared root' (default: root)")
        p.add_argument("--parent-sep", dest="parent_sep", metavar="CHARS",
                       help="characters separating several parents in one cell (default: ;|,)")

    imp = sub.add_parser("import", help="import a CSV/JSONL ledger into a slab (saves the column map)")
    mapping(imp)
    imp.add_argument("--json", dest="json_out", action="store_true", help="print the per-row report as JSON")
    imp.set_defaults(func=cmd_import)

    tail = sub.add_parser("tail", help="follow a growing CSV/JSONL ledger and push new rows (foreground)")
    mapping(tail)
    tail.add_argument("--interval", type=float, default=0.5, help="seconds between polls (default 0.5)")
    tail.set_defaults(func=cmd_tail)


# --- argument parsing ------------------------------------------------------


# --- 07: Chapters -------------------------------------------------------------


def cmd_chapter(args) -> int:
    """Stamp a narrative Chapter across the top of the slab (agent voice)."""
    body: dict = {"title": args.title}
    if args.summary is not None:
        body["summary"] = args.summary
    if args.wave is not None:
        body["wave"] = args.wave
    base = connect(autostart=True)
    slug = resolve_slab(base, args.slab)
    result = request(base, "POST", f"/api/agent/slabs/{slug}/chapters", body)
    chapter = result["chapter"]
    where = f"wave {chapter['wave']}" if chapter.get("wave") is not None else f"from entry {chapter['at_entry']}"
    if result["idempotent"]:
        print(f"bench: {slug} chapter {chapter['chapter']} ({where}) · identical retry, nothing stamped")
    else:
        print(f"bench: {slug} chapter {chapter['chapter']} stamped ({where}): {chapter['title']}")
    return 0


def add_chapter_parser(sub) -> None:
    chapter = sub.add_parser("chapter", help="stamp a narrative Chapter across the top of the slab")
    chapter.add_argument("title", help='the Chapter title, e.g. "Wave 5: O(k) invariance"')
    chapter.add_argument("--summary", help="a short summary of the phase")
    chapter.add_argument("--wave", type=int, help="label this Wave (otherwise the Chapter starts at the next entry)")
    chapter.add_argument("--slab", help="slab slug (default: $BENCH_SLAB, this directory's slab, or the only slab)")
    chapter.set_defaults(func=cmd_chapter)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bench", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the Bench daemon in the foreground")
    serve.add_argument("--port", type=int, default=None, help="port (default: $BENCH_PORT or 7778; 0 = any free port)")
    serve.add_argument("--bind", choices=("auto", "local", "tailnet"), default=None,
                       help="where to listen (default: $BENCH_BIND or auto)")
    serve.set_defaults(func=cmd_serve)

    status = sub.add_parser("status", help="is the daemon up, and what is on each slab")
    status.add_argument("--slab", help="show only this slab")
    status.set_defaults(func=cmd_status)

    open_ = sub.add_parser("open", help="open or attach a slab (sealed if contract files are given)")
    open_.add_argument("files", nargs="*", help="contract files to seal (EVAL.md, eval.py, ...)")
    open_.add_argument("--name", help="slab slug (default: the directory's name)")
    open_.add_argument("--dir", help="the project directory (default: $BENCH_CWD or cwd)")
    open_.add_argument("--direction", choices=("max", "min"), default="max")
    open_.add_argument("--epsilon", type=float, help="minimum meaningful step")
    open_.add_argument("--budget", type=int, help="ceiling on evaluation looks")
    open_.add_argument("--tiers", action="append", help='pre-declared tiers, e.g. "family1,family2"')
    open_.add_argument("--guard", action="append", help='guard thresholds, e.g. "partial_r>=0.15,leak==true"')
    open_.set_defaults(func=cmd_open)

    log = sub.add_parser("log", help="append a lane, or an observation to an existing lane")
    log.add_argument("--slab", help="slab slug (default: $BENCH_SLAB, this directory's slab, or the only slab)")
    log.add_argument("--id", required=True, help="the candidate's id")
    log.add_argument("--score", type=float, help="primary score (omit for an unscored diagnostic lane)")
    log.add_argument("--kind", choices=("eval", "recheck", "holdout"),
                     help="observation kind (default eval)")
    log.add_argument("--parent", action="append", help="a declared parent id (repeat for several)")
    log.add_argument("--family", help="immutable approach label")
    log.add_argument("--claim", help="one-line mechanism claim")
    log.add_argument("--wave", type=int, help="batch number")
    log.add_argument("--slice", action="append", metavar="K=V", help="a slice measurement (repeat)")
    log.add_argument("--guard", action="append", metavar="K=V", help="a guard measurement (repeat)")
    log.add_argument("--meta", action="append", metavar="K=V", help="free metadata (repeat)")
    log.add_argument("--complexity", type=float, help="explicit complexity")
    log.add_argument("--commit", help="commit SHA")
    log.add_argument("--src", action="extend", nargs="+", metavar="FILE",
                     help="source file(s) to snapshot (repeatable); derives complexity when --complexity is omitted")
    log.add_argument("--diff", metavar="FILE", help="a diff/patch file to snapshot")
    log.add_argument("--fig", metavar="FILE", help="a diagnostic figure (SVG or PNG) to snapshot")
    log.add_argument("--pred", metavar="FILE",
                     help="prediction snapshot (.json or .npz mapping slices to 1D series)")
    log.add_argument("--machine", metavar="FILE",
                     help="Notional Machine pipeline JSON (<=5 stages anchored to --src)")
    log.add_argument("--probe", action="append", metavar="FILE",
                     help="interventional probe JSON payload (repeatable; shipped as immutable bytes)")
    log.add_argument("--re-seal", dest="re_seal", action="store_true",
                     help="if the Contract files changed, open the next Seal before logging")
    log.add_argument("--json", dest="json_payload", metavar="PAYLOAD",
                     help="a JSON object of log fields; flags given alongside override it")
    cli_steer.add_log_arguments(log)  # ticket 10: --ticket, --baseline, exit status help
    log.set_defaults(func=cmd_log)
    add_ingest_parsers(sub)  # ticket 05
    add_chapter_parser(sub)  # ticket 07
    cli_steer.add_parsers(sub)  # ticket 10: check, steer
    from bench import cli_export
    cli_export.add_parser(sub)  # ticket 12: export
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except CliError as exc:
        print(f"bench: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
