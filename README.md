# Bench

A sensemaking and steering surface for agentic optimization loops.

Your coding agent runs an eval loop: propose a candidate, edit code, evaluate,
repeat — a hundred times, four hundred. Bench turns that loop into one page you
keep open. Every candidate is a **lane** on a **slab**, laid out by wave and by
mechanism family, with its score, its slices, its guards, its parents, and the
code it shipped. You read *how* a gain was earned, not just the best number.
And when you want the agent to change course, you do not paste prose into the
chat and hope: you **Cut** a branch, **Pin** parents to build on, or pin a
**Comment** on a lane, press **Send**, and Bench checks the agent's every next
step against it, deterministically.

It runs on the machine your agent runs on, macOS or Linux, on port `7778`. You
browse it there, or from another machine over Tailscale. It is the sister tool
of [Desk](https://github.com/pushkarsingh019/desk).

## Install

```
git clone <this repo> ~/code/bench
cd ~/code/bench
sh scripts/install.sh
```

You need [uv](https://docs.astral.sh/uv/) and nothing else. The installer builds
the pinned environment, installs the `bench` command, links the `/bench` skill
into your agents, starts a daemon that survives reboots, and prints the URL.
`sh scripts/uninstall.sh` undoes all of it and leaves your slabs in `~/.bench`.

On macOS, install from a directory outside `~/Documents`, `~/Desktop` and
`~/Downloads` — launchd cannot read those, and the installer will say so and
print the commands to copy the checkout to `~/code/bench`. See
[`SETUP.md`](SETUP.md).

## Quick start (no install)

```
uv run bench serve                     # the daemon, in the foreground, on :7778
uv run bench open EVAL.md eval.py --direction max --budget 300   # seal a slab
uv run bench log --id base --score 0.71 --baseline
uv run bench log --id c1 --score 0.74 --parent base --family attn --claim "pool over heads"
uv run bench status                    # the URL and what is on each slab
```

`bench open` and `bench log` start the daemon themselves if the port is closed.

## The CLI at a glance

The agent's commands. There is deliberately no command for the user's actions
(Cut, Pin, Comment, Resolve) — those happen only in the browser.

| command | what it does |
|---|---|
| `bench open [FILE ...] [--name SLUG] [--direction max\|min] [--epsilon E] [--budget N] [--tiers ...] [--guard ...]` | open or attach a slab; files given are the sealed Contract |
| `bench check --id ID [--parent P ...] [--family F] [--wave W] [--baseline] [--json]` | preflight a candidate *before* compute; returns a Ticket and the standing Directives |
| `bench log --id ID [--score S] [--parent P ...] [--family F] [--wave W] [--claim "..."] [--slice k=v ...] [--guard k=v ...] [--meta k=v ...] [--kind eval\|recheck\|holdout] [--ticket T] [--src FILE ...] [--pred FILE] [--probe FILE ...] [--machine FILE] [--baseline] ...` | append a lane, or an Observation to an existing lane |
| `bench chapter "TITLE" [--summary S] [--wave W]` | stamp a narrative Chapter across the slab |
| `bench steer [--json]` | pull the standing Directives (read-only) |
| `bench steer --wait [--timeout MIN] [--then CMD]` | sleep until the user presses **Send**; optionally run `CMD` with the Directives on stdin |
| `bench import FILE --id COL [--score COL] ...` / `bench tail FILE ...` | load or follow an existing CSV/JSONL ledger |
| `bench export [--slab SLUG] [--out DIR] [--force] [--with-sense]` | write a portable, self-contained copy of a slab (default `./bench-export-<slug>`) |
| `bench status` / `bench serve [--port P] [--bind auto\|local\|tailnet]` | is it up; run the daemon in the foreground |

`bench check` and `bench log` exit `0` ok, `1` error, `2` usage, `3`
`SEAL_DRIFT` (the Contract files changed), `4` `POLICY_VIOLATION` (an active
Cut bans the candidate), `5` recorded as `unverifiable`. `bench <cmd> --help`
has every flag.

## The two views

- **The Slab** (home): waves left to right, expanding into individual lanes up
  to the Budget wall; mechanism **Tiers** top to bottom. Each lane shows its
  slice bands, aggregate tick, guard pips and complexity; the Frontier and the
  Spine (the winning lineage) are traced through it, Chapters run across the
  top, and a Seal Seam marks every Contract change.
- **The 2D Lens** (`Tab`): a scatterplot of any two numeric fields — by
  default complexity against the primary score — with the Pareto frontier,
  sharing selection and steering gestures with the Slab.

## Inspecting approaches

Beyond scores and diffs, Bench keeps mechanism claims checked against data and code:

- **Counter-evidence & stability:** flags lanes whose slice profile mimics a
  baseline (`≈ <baseline>`), mutes gains inside the wave's sibling spread, and
  surfaces leave-one-slice-out drops whenever one slice supplies most of a gain.
- **Axis Sheet (`m`) & Strip Names (`n`):** structured `--meta axis.<dim>=<val>`
  choices are checked literally against `--src` snapshots (unanchored values
  render hollow). Strip Names replaces evocative IDs with bare axis tuples, and
  pair comparisons flag multi-axis confounds with links to 1-axis isolating pairs.
- **Notional Machine (`--machine`):** up to five source-anchored pipeline stages
  highlighting only what changed between two lanes; analogies render only when
  both `maps` and `breaks_at` are declared.
- **Behavioral & interventional probes (`--pred`, `--slice s.probe`, `--probe`):**
  detects near-identical prediction outputs (`≡` behavioral twins), renders
  per-slice `A vs B` traces and grouped sub-slice diagnostics, and evaluates
  controlled intervention-vs-control probes with a discrete condition scrubber
  (`test`-scope probes are counted separately as `probe-looks`).
- **Private Mechanism Map & `/bench-learn`:** optional, skippable prediction
  checks stored privately in `sense.json` (never exposed to `/api/agent/*`),
  with a **Deep Dive ↗** handoff to the read-only [`skill/bench-learn/SKILL.md`](skill/bench-learn/SKILL.md)
  skill over a frozen `bench export`.

## Steering

Draft Directives on the slab, preview a Cut's reach, and press **Send**:

- **Cut** a lane or a family: its descendants are refused from then on. Work
  that took a Ticket before the Cut is grandfathered.
- **Pin** one or more lanes: the agent owes a lane that declares all of them as
  direct parents by the next wave (or the next 5 evals).
- **Comment** on a lane, slice or tier: words the agent reads and answers in
  the work.

The agent sees standing Directives on every `bench check` and `bench log`
response, or waits for them with `bench steer --wait`. Bench decides each
lane's verdict — `verified`, `violated`, `unverifiable` — from the declared
parents, families, Tickets, Seal and source similarity; the agent never types
one. Only you resolve a Directive.

## Agents

[`SETUP.md`](SETUP.md) is the install written for an agent to carry out. Point
yours at it:

> read SETUP.md and set up bench

The skill the agent uses afterwards is [`skill/bench/SKILL.md`](skill/bench/SKILL.md).

## Design

- [`SPEC.md`](SPEC.md) — the full specification, and what was deliberately left
  out. Read its "Out of Scope" section before adding anything.
- [`CONTEXT.md`](CONTEXT.md) — the domain glossary.
- [`CLAUDE.md`](CLAUDE.md) — instructions for agents working on the code.
