# Context

Domain glossary for Bench. These words mean exactly this and nothing else. Use
them in code, tests, commits, and tickets; do not introduce synonyms.

## Nouns

**Bench** — the local daemon, immutable store (`~/.bench`), CLI, and web surface
that tracks and steers agentic optimization loops across any project on this
machine. Sister tool to Desk: Desk is where you look at figures; Bench is where
the search runs.

**Slab** — one optimization campaign, seen from above as a bounded spatial
surface over a floor. A user may keep many slabs (one per project or campaign)
and switch between them in the corner; all slabs keep accepting logs in the
background.

**Contract** — an optional manifest of one or more evaluation/specification
files (e.g., `EVAL.md`, `eval.py`, `harness.py`) declared at `bench open`,
together with the objective direction (`max` or `min`), minimum meaningful step
(`epsilon`), and user-owned guard thresholds.

**Seal** — one SHA-256 content-hash fingerprint of the Contract manifest. As
long as every file in the manifest is unchanged, lanes land under the same Seal.
When any contract file changes, Bench opens a new Seal rendered as a vertical
**Seal Seam** on the *same* slab: ancestry arcs may cross a Seal Seam, while
frontier comparisons never cross it. A slab opened without a Contract file is
**unsealed**.

**Budget** — the declared ceiling on evaluation looks (`--budget N`), rendered
as a hard vertical finish line at the right edge of the slab. Evaluation lanes
beyond `N` are still appended into a visibly tinted **Over-Budget Margin**.
Unbudgeted slabs draw soft dotted reference lines every 100 evaluations.

**Entry Index vs. Eval Count** — every lane receives a permanent, monotonic
`entry_index` when first created. Only lanes with scored `eval` observations
increment `eval_count`. Unscored diagnostic or autopsy lanes occupy an entry
slot without consuming eval budget.

**Lane** — one candidate identified by `--id`. Its identity, `entry_index`,
declared `parents` (0, 1, or more IDs), and logged `family` are immutable once
created. A lane holds an optional one-line `--claim`, optional snapshotted
source/diff/figure artifacts, optional `--commit` SHA, and an append-only list
of **Observations**.

**Observation** — one measurement appended to a Lane (re-logging an existing
`--id` appends an observation and never overwrites). Every observation carries a
`kind`:
- `eval` (default) — primary working evaluation; multiple `eval` observations on
  one lane aggregate as mean ± spread.
- `recheck` — supersedes the active primary estimate while keeping prior history
  visible.
- `holdout` — prospective or audit evaluation; renders a distinct badge and
  disqualifies/overturns the lane from the Frontier if it fails a contract
  guard.

**Slice** — one named disaggregated breakdown inside an Observation (an eval
case, animal, dataset fold, rubric dimension, or secondary sub-metric). On the
Slab, slices render as horizontal **Bands** inside a lane.

**Guard** — a named numeric or boolean check reported on an Observation and
evaluated deterministically by Bench against user-owned thresholds declared in
the Contract (never an agent-typed verdict string).

**Complexity** — a parsimony measure on a Lane. Either explicitly logged via
`--complexity` or derived deterministically from snapshotted `--src` bytes as
two numbers: compressed file size (total parsimony) and unified diff size
against the primary parent (step magnitude).

**Wave** — an explicit batch number (`--wave N`) or, when omitted by sequential
loops, an automatic overview bucket split by **Chapter** boundaries (or fixed
10-eval chunks when no chapters exist). Overview zoom draws one column per Wave;
zooming in reveals permanent-address individual lanes inside each Wave without
reflow.

**Family vs. Tier** — `family` is the immutable approach label recorded on a
Lane at log time. `Tier` is the user's horizontal display strip on the Slab
(pre-declared at `bench open`, plus an `unsorted` inbox tier for emergent
families). Users reorder, merge, or split Tiers freely; display changes never
rewrite logged `family` values or past enforcement.

**Frontier & Spine** — deterministic derived views within the active Seal:
- **Frontier:** eligible, non-violating, guard-passing lanes improving over the
  previous leader by at least `epsilon` in the Contract's direction.
- **Spine:** the declared ancestry chain leading to the reigning Frontier
  leader. Because observations append, a late `holdout` failure can visibly
  **overturn** the Spine back to an earlier surviving lane.

**Chapter** — a narrative phase header stamped by the running agent
(`bench chapter`), rendered across the top of the Slab in a visually distinct
agent-voice style.

**Ticket** — a preflight receipt returned by `bench check` binding `(slab, seal,
id, parents, family, directive_rev)`. Used at `bench log` time to distinguish
lanes started *before* a Cut (grandfathered; future descendants blocked) from
lanes started *under* a Cut (`violated`).

**Directive** — one of three user-authored steering instructions, drafted
locally in the UI and released only when the user clicks **Send**:
- **Cut** — bans descendants of named lane ID(s) or exact logged `family` ID(s).
  Before `Send`, Bench previews the Cut's reach (existing descendants plus
  outstanding preflight Tickets).
- **Pin** — requires the next Wave (or next 5 evals when ungrouped) to contain a
  lane declaring the pinned parent ID(s) (`Pin(A)` prioritizes `A`;
  `Pin(A, B)` requests recombination of `A` and `B`).
- **Comment** — an anchored free-text objection on a Slice/Band, Lane, or Tier.

**Verdict** — Bench's deterministic compliance status on a Lane:
- `verified` — satisfies all standing directives active at its Ticket (or log)
  revision, with declared ancestry intact.
- `violated` (`POLICY_VIOLATION`) — descends from a Cut lane, uses a Cut family,
  or logs against a drifted Contract Seal. Still appended for audit honesty,
  excluded from the Frontier, and `bench log` exits non-zero.
- `unverifiable` — logged under an active Cut with missing/unknown ancestry, or
  flagged by deterministic `--src` content similarity as undeclared kin of a Cut
  lane. Never counted as `verified`.

**Lens (2D)** — the single coordinated secondary view (`Tab`): a fixed-axis
scatterplot with Pareto trace over any logged or derived numeric fields
(default: complexity / diff-size vs. primary score), sharing selection, hover,
and Cut/Pin state with the Slab.

**Stratigraphy** — a deterministic token timeline extracted from lane IDs,
claims, and `--src` diffs showing where each concept token first appeared and
whether it survived into the Spine.

**Axis Sheet** — a slide-down morphological matrix for a Tier or family built
from structured `axis.<dim>=<val>` metadata (tagged `fixed`, `eligible`,
`selected`, or `unknown`), showing only the axes that vary within that family.
Bench deterministically checks each axis value against snapshotted `--src`
bytes; unanchored values render hollow.

**Notional Machine** — an optional compact pipeline description (`--machine`,
at most five ordered stages per family) where each stage is anchored to a
verified line/token range in `--src` and may carry a Structure-Mapping analogy
only when both `maps` and `breaks_at` are declared.

**Behavioral Twin** — two lanes within the same Seal whose logged prediction
vectors (`--pred`) correlate above threshold (default `r >= 0.998`), rendered
as a non-reflowing `≡` glyph overlay on the Slab; distinct from a **Baseline
Twin**, whose per-slice profile closely correlates with a declared baseline.

**Probe** — an immutable, project-agnostic intervention-vs-control measurement
(`--probe`) or dot-namespaced sub-slice diagnostic (`--slice <slice>.<probe>`)
shipped by the CLI and rendered deterministically inside the Contrast Ladder.
Probes carry an explicit `scope` (`synthetic`, `train`, or `test`); only
`test`-scope probes increment the multiplicity header's `probe-looks` counter.

**Wager** — an optional, skippable one-click predict-before-reveal check on the
user seam before opening a Probe or isolating contrast, used to calibrate
intuition against the illusion of explanatory depth without ever blocking
steering or leaking to `/api/agent/*`.

**Mechanism Map** — a private, user-seam record (`sense.json`) tracking earned
familiarity (`0–5`) across a slab's recurring axes and mechanisms from Wagers
and spaced re-checks, exportable on demand to the external `/bench-learn` skill.

**Store** — `~/.bench/`, owned exclusively by the Bench daemon. Holds
append-only slab logs, snapshotted source/diff/figure/probe bytes, user-seam
display and sensemaking state (`tiers.json`, `sense.json`), and saved import
column maps. The daemon never opens project files directly.

## Verbs

**Open** — initialize or attach a Slab (`bench open`), sealing a Contract
manifest if provided or opening an unsealed named slab.

**Check** — preflight-verify a planned candidate (`bench check`) before compute
runs; returns a Ticket and current standing Directives, exiting non-zero if
blocked by a Cut or drifted Seal.

**Log** — append a Lane or a new Observation (`bench log`). The CLI reads local
files (`--src`, `--diff`, `--fig`) and ships their bytes to the daemon over HTTP;
identical retries are idempotent.

**Steer** — pull standing Directives (`bench steer`), optionally blocking with
`--wait` / `--then` until the user clicks `Send`. Every `check` and `log`
response also carries standing Directives (pull delivery).

**Send** — what the *user* does in the browser to release drafted Directives,
advancing `directive_rev` and waking any waiting agent. Nothing leaks before
`Send`.

**Resolve** — what the *user* does to close a Directive once satisfied. Agents
never write, edit, or resolve Directives.

**Import / Tail** — user-invoked adapters (`bench import`, `bench tail`) that
map an existing CSV or JSONL ledger into a Slab using a stored column map.

**Export** — read-only dump (`bench export`) of a Slab's ledger, snapshots,
directives, and provenance into a portable directory (foundation for future
single-file HTML sharing).

## Load-bearing rules

1. **Deterministic enforcement over declared lineage (+ source kinship); threat
   model is a sloppy agent, not an adversary.** Bench never trusts agent-typed
   verdicts. Compliance is checked in code from ancestry, family IDs, contract
   hashes, Tickets, and `--src` similarity, using three states (`verified`,
   `violated`, `unverifiable`).
2. **A Contract is frozen for both parties.** Steering changes *where* the loop
   searches, never *what counts as a win*. Editing the Contract opens a new Seal
   Seam; there are no live gate sliders.
3. **Every look is counted, and Eval Count is distinct from Entry Index.**
   Lanes, steers, `test`-scope `probe-looks`, and seals share one honest
   multiplicity header; unscored diagnostic lanes and `synthetic`/`train` probes
   never distort the eval budget.
4. **The agent's authority ends at appending Lanes, Observations, Chapters, and
   probe/machine artifacts; the user's authority owns Tiers, Directives,
   Resolution, Wagers, and the Mechanism Map.** Separate `/api/agent/*` and
   `/api/ui/*` routes; no CLI commands exist for user-only actions, and
   `sense.json` is never readable by agents.
5. **The CLI carries bytes; the daemon never reads project directories.**
   Protects the store from source deletion and avoids macOS `launchd` TCC blocks
   on `~/Documents`.
6. **Nothing moves once drawn.** Permanent horizontal addresses per Wave/Lane;
   semantic zoom replaces dynamic hairline collapsing; no re-embedding or
   reflow.
7. **Observations append; nothing is overwritten or deleted.** Re-logging an ID
   appends an Observation; `POLICY_VIOLATION` lanes still append; late `holdout`
   observations can visibly overturn the Spine.
