---
name: bench
description: Record an optimization loop on Bench — open a slab, preflight candidates with `bench check`, log every lane with `bench log`, mark phases with `bench chapter`, and obey the user's steering (Cut, Pin, Comment) from `bench steer`. Use whenever you run an eval/optimization loop, a wave of candidates, or the user mentions Bench, a slab, a lane, or steering.
argument-hint: "[open|check|log|chapter|steer] ..."
allowed-tools: Bash(bench:*)
---

# Bench

Bench is the user's window onto your optimization loop. Every candidate you
evaluate becomes a **lane** on a **slab** (one slab per project). The user
watches the slab in a browser and steers you with **Directives** — **Cut**,
**Pin**, **Comment** — that they draft and release with **Send**. You record;
they judge. Bench computes every verdict deterministically from what you log.

If the shell cannot find `bench`, use `"$HOME/.local/bin/bench"`. Commands
that write (`open`, `log`) start the daemon if it is down; `steer` and
`status` never do.

## Hard rules

- **Never resolve, edit, dismiss or work around a Directive.** There is no
  command for it, on purpose: only the user resolves a Directive, in the
  browser. Do not call `/api/ui/*`, do not edit `~/.bench`, do not rename a
  lane or relabel a `--family` to escape a Cut, do not re-log a lane under a
  new id to dodge one.
- **Never type a verdict by hand.** `verified`, `violated`, `unverifiable`,
  `pin_status` and every score badge come from Bench. Do not write them into
  `--claim`, `--meta`, a Chapter, or your reply as if you had decided them.
  Quote what Bench printed.
- **Log every lane you evaluate**, including losers and unscored diagnostic
  runs (omit `--score`). The losers are the history the user is reading.
- Never re-use an `--id` for a different candidate. Re-logging the same id
  appends an Observation (`--kind recheck` or `holdout`), it does not replace.

## Open the slab (once per project)

```
bench open EVAL.md eval.py --direction max --epsilon 0.005 --budget 300
bench open --name my-slab              # unsealed: no contract files yet
```

Files given to `open` are the **Contract**; Bench seals their SHA-256. If one
changes later, `check` fails with `SEAL_DRIFT` (exit 3); re-run `bench open`
with the same files (or `bench log --re-seal`) to open the next Seal. Other
flags: `--name SLUG`, `--dir DIR`, `--tiers "fam1,fam2"`,
`--guard "partial_r>=0.15,leak==true"` (guards are the user's thresholds —
set them only when the user gave them). `--slab SLUG` (or `$BENCH_SLAB`)
picks the slab on every other command; it defaults to this directory's slab.

## Before compute: `bench check`

In a wave runner, check each planned candidate *before* spending compute:

```
bench check --id c42 --parent c17 --parent c30 --family attn-pool --wave 5 --json
```

Flags: `--id` (required), `--parent` (repeat; every direct parent you built
on), `--family` (the immutable approach label), `--wave`, `--baseline` (a
deliberate from-scratch candidate), `--json`. On exit 0 it issues a
**Ticket**; pass it to `bench log --ticket`. A Ticket taken before a Cut keeps
that in-flight lane legitimate (grandfathered). Exit 3 or 4 means blocked: no
Ticket — do not run that candidate.

## After compute: `bench log`

```
bench log --id c42 --score 0.817 --parent c17 --parent c30 --family attn-pool \
  --wave 5 --claim "pooling over heads removes the slice-3 dip" \
  --slice s1=0.80 --slice s2=0.83 --guard partial_r=0.21 \
  --src model.py --ticket <TICKET>
```

- `--id` (required), `--score` (omit for an unscored diagnostic lane).
- `--parent` (repeat) and `--family`: declare ancestry honestly — Cut and Pin
  are verified from these edges.
- `--wave`, `--claim` (one line, your mechanism hypothesis; shown as agent
  voice), `--slice K=V` and `--guard K=V` (repeat), `--meta K=V`.
- `--kind eval|recheck|holdout` (default `eval`): re-logging an existing id
  adds an Observation. A failing `holdout` can overturn the Spine.
- `--baseline`: a new lane with no parents on purpose.
- Bytes: `--src FILE ...`, `--diff FILE`, `--fig FILE` (SVG/PNG), `--pred FILE`,
  `--machine FILE`, `--probe FILE`, `--commit SHA`, `--complexity N`.
- `--json PAYLOAD` takes the same fields as a JSON object (flags override).

## Chapters

At a phase change, stamp a Chapter (agent voice) across the slab:

```
bench chapter "Wave 5: O(k) invariance" --summary "pooling variants" --wave 5
```

## Steering: `bench steer`

Standing Directives come back on **every** `check` and `log` response, so a
busy loop sees them without asking. Read them each time. To pull them alone:

```
bench steer [--json]
```

To sleep until the user presses **Send** (no busy polling):

```
bench steer --wait [--timeout MIN] [--then CMD]
```

`--wait` blocks until the user Sends (or Resolves/Reopens) a Directive, then
prints it; Directives you have never been shown are reported at once. On
timeout (default 110 minutes) it prints `no directive arrived` and exits 0 —
just wait again. `--then CMD` runs `CMD` through the shell instead of printing,
with the directive payload JSON on stdin and `$BENCH_SLAB` set, and exits with
`CMD`'s status (not run on timeout) — the way to wake a harness that has no
background notifications. In Claude Code, run `bench steer --wait` as a
background command and you are woken when it exits.

How to react:

- **Cut** (lanes or families): stop descending from the cut lane(s) and
  family. Do not start new children of them, under any id or family name.
  Work already holding a pre-Cut Ticket may be logged as usual.
- **Pin** (one or more parent ids): log a lane that declares **all** pinned
  ids as direct `--parent` before the deadline (the next wave, or the next 5
  evals when ungrouped). Read `pin_status` and `obligation` in the
  `--json` output: `open` (do it), `satisfied_pending_check` (done — stop
  chasing it; the user will resolve it), `overdue` (still do it; it is late).
  If `blocked_by_cuts` is set, only a grandfathered lane can satisfy it — tell
  the user.
- **Comment** (on a lane, slice or tier): read it and respond *in the work* —
  the next lanes, a `--claim`, a Chapter, or your reply. It stays open until
  the user resolves it; that is expected, not a problem to fix.

## Exit codes (`check`, `log`)

| code | meaning | what to do |
|---|---|---|
| 0 | allowed / verified | continue |
| 1 | error; nothing checked or appended | read the message, fix, retry |
| 2 | usage error | fix the command line |
| 3 | `SEAL_DRIFT`: Contract changed | `check`: don't run it. Tell the user; re-seal only if the change was intended |
| 4 | `POLICY_VIOLATION`: an active Cut bans it | `check`: drop the candidate. `log`: it was recorded as `violated`; don't build on it |
| 5 | `log` only: recorded `unverifiable` | declare real parents (or `--baseline`); don't copy a Cut lane's source |

Report a nonzero exit to the user verbatim; never retry the same candidate
under a new id or family to get a 0.

## A minimal loop

```sh
bench open EVAL.md eval.py --direction max --budget 100
wave=1
for cand in $(plan_candidates); do
  out=$(bench check --id "$cand" --parent "$(parent_of "$cand")" \
        --family "$(family_of "$cand")" --wave "$wave" --json) || continue  # blocked
  ticket=$(printf '%s' "$out" | python3 -c 'import json,sys; print(json.load(sys.stdin)["ticket"]["ticket"])')
  score=$(run_eval "$cand")                      # the expensive part
  bench log --id "$cand" --score "$score" --parent "$(parent_of "$cand")" \
    --family "$(family_of "$cand")" --wave "$wave" --ticket "$ticket" --src "src/$cand.py"
done
bench chapter "Wave $wave done" --wave "$wave"
bench steer --json        # read Cuts / Pins / Comments before planning the next wave
```
