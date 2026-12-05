---
name: bench-learn
description: Read-only deep-dive sensemaking over a frozen `bench export` directory (and optional exported `sense.json`). Runs an explicit Intent Guard offering either (1) a self-contained Concreteness-Fading HTML Explorable Lesson with strict provenance badges, or (2) a tight Focused Socratic Drill scoped to 1-2 mechanisms below level 3/5 in `sense.json`. Never mutates Bench or writes Directives.
argument-hint: "<export-dir> [--a LANE_A --b LANE_B | --mechanism KEY] [--mode lesson|drill]"
---

# Bench Learn (`/bench-learn`)

`/bench-learn` reads a frozen `bench export` directory (and an optional
`sense.json` from `bench export --with-sense`) to work through unfamiliar math,
code diffs, or probe results from a campaign without touching the live search.

Typical handoff copied from Bench's **Deep Dive ↗** button:

```
bench export --slab <slug> --out /tmp/bench-export-<slug> --force --with-sense && /bench-learn /tmp/bench-export-<slug> --a <A> --b <B>
bench export --slab <slug> --out /tmp/bench-export-<slug> --force --with-sense && /bench-learn /tmp/bench-export-<slug> --mechanism <key>
```

## Hard rules (read-only boundary)

1. **Read ONLY the frozen export directory.** Never call `bench log`, `bench open`,
   `bench chapter`, `bench steer`, `/api/agent/*`, or `/api/ui/*`. Never edit
   `~/.bench/` or write, edit, send, or resolve any Bench Directive.
2. **Every campaign number must come from stored export files.** Quote exact
   scores, slice deltas, guard values, probe readouts, and source lines from
   `derived/projection.json`, `ledger/lanes.jsonl`, and `artifacts/<lane>/...`.
   Never invent, extrapolate, or interpolate campaign metrics.
3. **Label synthetic examples clearly.** Any toy input, synthetic curve, or
   interactive control in an Explorable Lesson MUST carry a visible
   **`SYNTHETIC TOY`** badge so it is never confused with campaign data.
4. **Be plain and direct.** Do not praise guesses or soften wrong predictions.
   State what matched the stored evidence and where the reasoning diverged.

## Export directory layout to read

Before asking any question or generating any artifact, inspect the export
directory passed as the first argument:

- `export.json` — slab slug, timestamp, counts
- `derived/projection.json` — lanes, scores, slices, Frontier/Spine, Axis Sheet,
  Notional Machine stages, behavioral twins, probes
- `ledger/lanes.jsonl` — raw lane & observation records
- `artifacts/manifest.json` and `artifacts/<lane>/<role>/<name>` — snapshotted
  `--src`, `--diff`, `--machine`, `--probe`, `--pred`, and `--fig` files
- `sense.json` *(optional, present only when exported with `--with-sense`)* —
  private Mechanism Map (`mechanisms` with earned levels `0–5` and
  `needs_recheck` flags, plus past wager calibration)

Focus scope:
- If `--a <A> --b <B>` was passed: anchor everything on the contrast `A → B`
  (their differing `axis.*` values, paired slice movers, probes, Notional
  Machine changed stages, and `--src` diff).
- If `--mechanism <key>` was passed: anchor on the lanes that vary `<key>`
  (preferring clean 1-axis isolating pairs and sibling brackets from the Axis
  Sheet + probes targeting `<key>`).
- Otherwise: inspect `sense.json` for mechanisms below level `3/5` or flagged
  `needs_recheck: true`, and surface the top 1–2 candidates.

## Mandatory Intent Guard (always run first)

Unless the user explicitly specified `--mode lesson` or `--mode drill` in their
prompt, **stop after reading the export summary** and ask the user to choose
one of two modes (state the target pair or 1–2 low-familiarity mechanisms you
found in 2–3 lines):

1. **Explorable Lesson** — Build one self-contained Concreteness-Fading HTML
   artifact you can open locally in a browser.
2. **Focused Socratic Drill** — Run a short, 1-question-at-a-time Socratic loop
   in chat scoped strictly to 1–2 mechanisms below `3/5` (or flagged
   `needs_recheck`).

Wait for the user's choice before generating an HTML file or starting a drill.

---

## Mode 1: Explorable Lesson (Concreteness-Fading HTML artifact)

Generate **one self-contained HTML file** (inline `<style>` and `<script>`, no
external CDN dependencies, works offline via `file://`), saved alongside the
export (e.g. `<export-dir>/lesson-<target>.html`), organized in three strict
**Concreteness-Fading** stages:

### Stage 1 — Concrete Interactive Toy (`SYNTHETIC TOY`)
- A minimal, manipulable toy signal or 2D/1D mechanism illustrating the core
  mathematical idea behind the target axis or diff (e.g., an interactive SVG/canvas
  with 1–3 parameter controls).
- **Mandatory provenance badge:** Display a visible **`SYNTHETIC TOY`** badge on
  the control panel and plot header stating that these curves are synthetic
  illustrations, not campaign evaluations.

### Stage 2 — Schematic & Structure-Mapping (`maps:` / `breaks at:`)
- Render the pipeline schematic (anchored to `machine` stages in the export if
  present, or the key code stages in `--src`) highlighting what changed between
  `A` and `B`.
- Every analogy MUST include both an explicit **`maps:`** line (what structural
  relation transfers from the toy) and an explicit **`breaks at:`** line (where
  the analogy fails on real campaign data).

### Stage 3 — Abstract Campaign Evidence & Source Diff (`EXPORTED DATA`)
- Present the actual campaign numbers resolved strictly from the frozen export:
  - Lane IDs, entry indices, Seal scope, scores, paired slice win/tie/loss, and
    top movers (`derived/projection.json`).
  - Logged interventional probe readouts and predicate verdicts
    (`artifacts/<lane>/probe/...`), showing any failed or missing rows visibly.
  - Exact unified `--src` diff excerpts (`artifacts/<lane>/src/...`) linked to
    the changed mechanism.
- Display an **`EXPORTED DATA · <slab>`** provenance header citing the export
  timestamp and exact lane IDs.

Before finishing Mode 1, verify:
- Every number in Stage 3 appears verbatim in the frozen export files.
- Every synthetic toy element in Stage 1 carries the `SYNTHETIC TOY` badge.
- Every analogy in Stage 2 declares both `maps:` and `breaks at:`.

---

## Mode 2: Focused Socratic Drill

Run a short Socratic loop scoped **strictly to the 1–2 mechanisms below level
`3/5`** (prioritizing any mechanism with `needs_recheck: true`) in `sense.json`
— or the single `--mechanism` / `--a --b` contrast requested.

### Loop rules
1. **One question at a time.** Never stack multiple questions in one turn.
2. **Anchor every question in real candidates from the export.** Name concrete
   lane IDs, axis settings, slice names, code lines, or probe fixtures from the
   frozen export — never abstract textbook trivia.
3. **Three question types** (rotate across 3–5 short rounds total):
   - **Predict:** Give the code/axis change from `A → B` (hiding the outcome)
     and ask which slice or probe readout moves and in which direction.
   - **Spot the flaw:** Present a plausible claim from the slab (or a
     confounded pair, single-slice lift, or behavioral twin) and ask what
     counter-evidence in the export undermines single-cause attribution.
   - **Transfer:** Show a second lane pair from a later wave varying the same
     mechanism and ask whether the same effect holds or breaks.
4. **Direct `"just tell me"` escape on every turn.** Note that the user can
   reply `"just tell me"` at any step to get a direct, export-grounded
   explanation instead of another question.
5. **Direct feedback after each reply:** Show the exact stored values from the
   export, state plainly whether the prediction matched or missed, explain the
   mechanism in 2–4 concise sentences, and move on (wrapping up after 3–5
   rounds with a brief summary of what held and what did not).

## What `/bench-learn` never does

- Never runs optimization steps or modifies project code.
- Never writes back to `~/.bench/slabs/<slug>/sense.json` or posts to the
  Bench daemon — familiarity updates happen only through the user's own
  actions inside Bench's UI.
