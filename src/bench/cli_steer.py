"""Ticket 10: `bench check`, `bench steer`, and `bench log`'s verdict.

Agent commands only. There is no command to write, edit or resolve a
Directive: the user does that in the browser (`/api/ui/*`), which the CLI
never calls.

Exit status (`bench check`, `bench log`; see `EXIT_HELP`):

    0  allowed / verified
    1  error: nothing was checked or appended
    2  usage error (argparse)
    3  SEAL_DRIFT: the Contract changed since the active Seal (ticket 02).
       `check`: blocked, no Ticket. `log`: appended, flagged stale_seal, `violated`.
    4  POLICY_VIOLATION: an active Cut bans this candidate.
       `check`: blocked, no Ticket. `log`: appended as `violated`, off the Frontier.
       (Also when SEAL_DRIFT applies too.)
    5  `log` only: appended as `unverifiable` (orphan or unknown parent under an
       active Cut, or `--src` undeclared kin of a Cut lane). `check` reports an
       unverifiable candidate as allowed (exit 0) with a warning.
"""

from __future__ import annotations

import json
import sys

EXIT_STALE_SEAL = 3
EXIT_POLICY_VIOLATION = 4
EXIT_UNVERIFIABLE = 5

EXIT_HELP = """exit status:
  0  allowed / verified
  1  error (nothing checked or appended)
  3  SEAL_DRIFT: the Contract changed since the active Seal (check: blocked;
     log: appended as violated, flagged stale_seal)
  4  POLICY_VIOLATION: an active Cut bans this candidate (check: blocked, no
     Ticket; log: appended as violated, off the Frontier)
  5  log only: appended as unverifiable (no/unknown parents under an active
     Cut without --baseline, or --src undeclared kin of a Cut lane)"""


def _cli():
    from bench import cli

    return cli


def _codes(reasons) -> set:
    return {r.get("code") for r in reasons or []}


def print_directives(payload: dict, out=sys.stdout) -> None:
    directives = payload.get("directives") or []
    rev = payload.get("directive_rev")
    if not directives:
        print(f"bench: no standing directives (directive_rev {rev})", file=out)
        return
    print(f"bench: {len(directives)} standing directive{'s' if len(directives) != 1 else ''} "
          f"(directive_rev {rev}):", file=out)
    for d in directives:
        print(f"  {d['text']}", file=out)
        # Ticket 11: a Comment's full text, verbatim, when its one line shortened it.
        body = d.get("body") if d.get("type") == "comment" else None
        if isinstance(body, str) and (" ".join(body.split()) != body or len(body) > 160):
            for line in body.splitlines() or [""]:
                print(f"      | {line}", file=out)


def print_reasons(reasons, out=sys.stderr) -> None:
    for r in reasons or []:
        print(f"bench: {r.get('code')}: {r.get('detail', '')}", file=out)


# --- bench check ------------------------------------------------------------------


def cmd_check(args) -> int:
    cli = _cli()
    body: dict = {"id": args.id}
    if args.parent:
        body["parents"] = args.parent
    if args.family is not None:
        body["family"] = args.family
    if args.wave is not None:
        body["wave"] = args.wave
    if args.baseline:
        body["baseline"] = True
    base = cli.connect(autostart=True)
    slug = cli.resolve_slab(base, args.slab)
    body.update(cli.contract_check(base, slug, False))
    result = cli.request(base, "POST", f"/api/agent/slabs/{slug}/check", body)
    codes = _codes(result["reasons"])
    if args.json_out:
        print(json.dumps(result, indent=1))
    else:
        if result["allowed"]:
            ticket = result["ticket"]
            print(f"bench: {slug} check {result['id']}: allowed · ticket {ticket['ticket']} · "
                  f"verdict {result['verdict']} · directive_rev {ticket['directive_rev']}")
            print(f"bench: log it with --ticket {ticket['ticket']}")
        else:
            print(f"bench: {slug} check {result['id']}: BLOCKED · no ticket issued", file=sys.stderr)
        print_reasons(result["reasons"])
        print_directives(result)
    if not result["allowed"]:
        return EXIT_POLICY_VIOLATION if "POLICY_VIOLATION" in codes else EXIT_STALE_SEAL
    return 0


#: Ticket 12: how long `bench steer --wait` holds by default (as Desk: under
#: the two hours a harness lets a background command run, so the agent hears
#: "nothing arrived" from Bench rather than a kill from the harness).
DEFAULT_WAIT_MINUTES = 110.0
#: The longest one long-poll request asks the daemon to hold.
WAIT_SLICE_SECONDS = 60.0


def _minutes(minutes: float) -> str:
    if minutes < 1:
        return f"{minutes * 60:g} seconds"
    return f"{minutes:g} minute" + ("" if minutes == 1 else "s")


def wait_for_directives(slab: str | None, seconds: float) -> dict | None:
    """Hold until the user Sends (or Resolves/Reopens) on the slab, for at
    most `seconds`; return the steer payload, or None on timeout. Standing
    Directives never delivered before are reported at once. An unreachable or
    restarting daemon is retried quietly until the deadline (never started)."""
    import http.client
    import time
    import urllib.parse

    cli = _cli()
    deadline = time.monotonic() + seconds
    base = slug = None
    after_rev = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            if base is None:
                base = cli.connect(autostart=False)
            if slug is None:
                slug = cli.resolve_slab(base, slab)
            if after_rev is None:
                first = cli.request(base, "GET", f"/api/agent/slabs/{slug}/steer")
                if first.get("delivered_now"):
                    return first
                after_rev = first["directive_rev"]
                continue
            hold = min(remaining, WAIT_SLICE_SECONDS)
            query = urllib.parse.urlencode({"wait": 1, "after_rev": after_rev, "timeout": f"{hold:.3f}"})
            result = cli.request(base, "GET", f"/api/agent/slabs/{slug}/steer?{query}", timeout=hold + 30)
            if result.get("changed"):
                return result
        except cli.CliError as exc:
            message = str(exc)
            if "cannot reach the daemon" not in message and "is not running on" not in message:
                raise  # a real error (unknown or ambiguous slab, wrong store), not a daemon that is away
            base = None  # away or restarting: reconnect (and re-check health) next time
        except (ValueError, OSError, http.client.HTTPException):
            base = None  # a reply cut short by a restart: ask again
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def run_then(command: str, payload: dict) -> int:
    """Hand the payload (JSON) to the harness's own command on stdin, with
    `$BENCH_SLAB` set; Bench exits with that command's status."""
    import os
    import subprocess

    env = {**os.environ, "BENCH_SLAB": payload.get("slab") or ""}
    done = subprocess.run(command, shell=True, input=json.dumps(payload, indent=1) + "\n", text=True, env=env)
    return done.returncode


def cmd_steer(args) -> int:
    cli = _cli()
    if args.wait:
        result = wait_for_directives(args.slab, args.timeout * 60)
        if result is None:
            print(f"bench: waited {_minutes(args.timeout)} and no directive arrived")
            return 0
    else:
        base = cli.connect(autostart=False)  # read-only: never starts the daemon
        slug = cli.resolve_slab(base, args.slab)
        result = cli.request(base, "GET", f"/api/agent/slabs/{slug}/steer")
    if args.then and (args.wait or result.get("directives")):
        return run_then(args.then, result)
    if args.json_out:
        print(json.dumps(result, indent=1))
    else:
        print_directives(result)
    return 0


def add_parsers(sub) -> None:
    import argparse

    check = sub.add_parser("check", help="preflight a planned candidate before compute (returns a Ticket)",
                           epilog=EXIT_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    check.add_argument("--slab", help="slab slug (default: $BENCH_SLAB, this directory's slab, or the only slab)")
    check.add_argument("--id", required=True, help="the planned candidate's id")
    check.add_argument("--parent", action="append", help="a declared parent id (repeat for several)")
    check.add_argument("--family", help="immutable approach label")
    check.add_argument("--wave", type=int, help="batch number")
    check.add_argument("--baseline", action="store_true",
                       help="the candidate is a declared baseline (no parents, on purpose)")
    check.add_argument("--json", dest="json_out", action="store_true",
                       help="print the full response (ticket, verdict, reasons, directives) as JSON")
    check.set_defaults(func=cmd_check)

    steer = sub.add_parser("steer", help="pull the standing directives (read-only; never starts the daemon)")
    steer.add_argument("--slab", help="slab slug (default: $BENCH_SLAB, this directory's slab, or the only slab)")
    steer.add_argument("--json", dest="json_out", action="store_true", help="print the directives as JSON")
    steer.add_argument("--wait", action="store_true",
                       help="hold until the user Sends (or Resolves/Reopens) a directive, then report; "
                            "standing directives never delivered before are reported at once")
    steer.add_argument("--timeout", type=float, default=DEFAULT_WAIT_MINUTES, metavar="MIN",
                       help=f"with --wait: give up after MIN minutes (default {DEFAULT_WAIT_MINUTES:g}); "
                            "a timeout prints a line and exits 0 without running --then")
    steer.add_argument("--then", metavar="CMD",
                       help="instead of printing, run CMD through the shell with the directive payload JSON "
                            "on stdin and $BENCH_SLAB set; exit with CMD's status")
    steer.set_defaults(func=cmd_steer)


# --- bench log ---------------------------------------------------------------------


def add_log_arguments(log) -> None:
    import argparse

    log.add_argument("--ticket", metavar="TKT", help="the Ticket `bench check` issued for this candidate")
    log.add_argument("--baseline", action="store_true",
                     help="declare this new lane a baseline (no parents, on purpose): under an active Cut "
                          "it stays verified instead of unverifiable")
    log.epilog = EXIT_HELP
    log.formatter_class = argparse.RawDescriptionHelpFormatter


def log_fields(args) -> dict:
    body = {}
    if getattr(args, "ticket", None):
        body["ticket"] = args.ticket
    if getattr(args, "baseline", False):
        body["baseline"] = True
    return body


def report_log(result: dict, lane: dict, seal_code: int) -> int:
    """Print the verdict and the standing Directives; return the exit status.
    `seal_code`: ticket 02's status for this log (3 when it hit a stale Seal)."""
    verdict = result.get("verdict") or lane.get("verdict")
    reasons = result.get("reasons") or []
    codes = _codes(reasons)
    if result.get("pre_cut_ticket"):
        print(f"bench: verified with pre_cut_ticket: grandfathered past {', '.join(result['pre_cut_ticket'])}; "
              f"lanes descending from {lane['id']} are still blocked")
    ticket = result.get("ticket")
    if ticket and ticket.get("valid") is False:
        print(f"bench: warning: ticket {ticket['id']} does not bind this candidate", file=sys.stderr)
    if verdict in ("violated", "unverifiable"):
        print(f"bench: lane {lane['id']} verdict {verdict}", file=sys.stderr)
        print_reasons([r for r in reasons if r.get("code") not in ("PRE_CUT_TICKET", "SEAL_DRIFT")])
    if result.get("directives"):
        print_directives(result)
    if verdict == "violated" and "POLICY_VIOLATION" in codes:
        return EXIT_POLICY_VIOLATION
    if seal_code:
        return seal_code
    if verdict == "unverifiable":
        return EXIT_UNVERIFIABLE
    return 0
