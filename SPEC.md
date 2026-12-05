# Spec: Bench — a trajectory sensemaking and deterministic steering surface for agentic search

## Problem Statement

Agentic optimization loops — where a coding agent iteratively proposes, edits,
and evaluates hypotheses against an eval — are becoming a primary workflow in
scientific research, prompt/skill engineering, and numerical/system tuning.

Unlike pure leaderboard optimization, **the approach matters**:
- A scalar metric hides *how* a gain was earned (e.g., whether 1 slice supplied
  half the gain, whether complexity exploded, or whether the loop collapsed into
  200 tweaks of one lineage).
- Reading 100–400 rows of `LEDGER.csv`, JSON logs, and per-wave scripts induces
  severe cognitive overload and makes it hard to tell *where a winning mechanism
  first appeared* or *what an intermediate branch actually bought*.
- Steering an agent by pasting prose into chat is probabilistic: across waves
  and context compactions, agents drift past constraints, descend from banned
  branches, or re-test dead families.
- Existing ML trackers (W&B, MLflow, TensorBoard) optimize for training curves
  and hyperparameter tables, not code-evolving lineages, disaggregated slice
  attribution, or deterministic mid-flight steering.

## Solution

**Bench** is a project-agnostic, single-machine local daemon, CLI, and web UI
(sister to `desk`) that turns any iterative agentic search into one spatial,
inspectable, deterministically steerable surface.

- **One daemon** on `http://<machine>:7778` (or Tailscale hostname), managed via
  `uv` and `launchd` / `systemd`, holding one **Slab** per campaign.
- **One minimal CLI + cross-harness skill (`/bench`, `$bench`)** that works on
  any project — Python modeling, prompt/skill optimization, simulation/kernel
  tuning, or legacy CSV logs via `bench import` / `bench tail`.
- **Two coordinated views** (`day` drafting-table / lab-plate skin in v1):
  1. **The Slab (Home):** Bounded spatial surface over a floor. X-axis = Waves
     (overview zoom) expanding seamlessly into permanent-address **Lanes**
     (detail zoom) up to the right-hand **Budget** wall; Y-axis = **Tiers**
     (mechanism families + `unsorted` inbox). Each lane displays disaggregated
     **Bands**, aggregate tick, guard pips, and derived/logged **Complexity**.
  2. **The 2D Lens (`Tab`):** Fixed-axis scatterplot + Pareto trace over any
     logged or derived numeric fields (defaulting to complexity/diff-size vs.
     primary score), sharing selection, hover, and Cut/Pin gestures.
- **Deterministic steering:** Draft **Cut**, **Pin** (1+ parents, unifying
  prioritize and recombine), and **Comment** directives in the UI, preview Cut
  reach, and press **Send**. The agent checks preflight compliance via
  `bench check` (receiving a **Ticket**) and pulls standing directives on every
  `bench check` / `bench log` or via `bench steer [--wait/--then]`.

## User & Agent Stories

### Navigation & Sensemaking
1. As a researcher, I want one URL (`:7778`) with a slab switcher in the corner so every optimization campaign across all my projects lives in one calm place.
2. As a researcher, I want overview zoom to group a 350-lane run into crisp **Wave** columns (showing best, spread, count, and violations) so I can read a whole campaign in 30 seconds without 4-pixel hairlines.
3. As a researcher, I want zooming in to reveal permanent-address individual **Lanes** with disaggregated **Bands**, guard pips, and a complexity/diff footer — with nothing ever reflowing as new lanes arrive.
4. As a researcher, I want hovering any **Band** (eval slice) to highlight that same slice across the entire Slab so single-slice dominance or sign flips jump out immediately.
5. As a researcher, I want clicking a lane to show its ancestry arcs, paired **win/tie/loss** and **leave-one-slice-out stability** vs. its parent, and its unified `--src` code diff.
6. As a researcher, I want **"What did this branch buy?"** — selecting any two lanes (e.g., a losing stepping-stone ancestor and a winning descendant, or either parent of a recombination) to compare Δ score, top-moving slices, guard flips, and code diff.
7. As a researcher, I want **"As of this lane"** — one gesture that dims everything after lane `k` and reconstructs the exact frontier and active directives known at that moment, so I understand *why* a branch was worth pursuing then.
8. As a researcher, I want **Mechanism Stratigraphy** along the Spine — deterministic novel tokens extracted from IDs, claims, and diffs showing where each idea first entered and survived.
9. As a researcher, I want a toggleable **2D Lens (`Tab`)** defaulting to complexity/diff-size vs. primary score with the Pareto frontier traced, sharing selection and Cut/Pin with the Slab.
10. As a researcher, I want agent-authored text (`--claim`, `bench chapter`) visually styled as distinct "agent voice" so it never blurs with deterministic data.

### Honesty, Sealing & Budget
11. As a researcher, I want `bench open <file...>` to seal a Contract manifest (SHA-256) with `direction (max|min)`, `epsilon`, and user-owned guard thresholds, and when any contract file changes, draw a vertical **Seal Seam** on the same slab so ancestry crosses it while score comparisons do not.
12. As a researcher, I want `bench open --name <slug>` to open an unsealed slab when running quick exploratory loops with no formal contract file yet.
13. As a researcher, I want the right edge of the slab to mark `--budget N` with a tinted Over-Budget Margin past `N` (and dotted 100-eval lines when unbudgeted), and I want unscored diagnostic/autopsy lanes to take an `entry_index` without incrementing `eval_count`.
14. As a researcher, I want every score header to wear its honest multiplicity badge (`best · evals k/N · m steers · seal s`).
15. As a researcher, I want re-logging an existing `--id` to append a typed **Observation** (`eval`, `recheck`, `holdout`) so stochastic multi-seed runs aggregate cleanly and a late `holdout` failure visibly **overturns the Spine** back to the surviving ancestor.

### Deterministic Steering
16. As a researcher, I want to arrange pre-declared **Tiers** (plus promote, merge, or split emergent families from an `unsorted` inbox tier) without altering any lane's immutable logged `family` or past enforcement.
17. As a researcher, I want to draft **Cut** (lane or exact family IDs), **Pin** (1+ parent IDs, covering prioritize and recombine), and **Comment** (anchored to a slice, lane, or tier) locally, **preview the Cut's reach** (existing descendants + outstanding preflight Tickets), and release them only when I click **Send**.
18. As an agent (or wave-runner script), I want `bench check --parent ... --family ...` to verify compliance *before* compute runs, return a **Ticket**, and piggyback standing Directives in JSON so busy loops receive steering without blocking on `--wait`.
19. As a researcher, I want `bench log` with a pre-Cut Ticket to grandfather in-flight work cleanly (while blocking future descendants), whereas a violating candidate without a pre-Cut Ticket still appends as `POLICY_VIOLATION` (excluded from Frontier) and exits non-zero.
20. As a researcher, I want orphan lanes logged under an active Cut — or lanes whose `--src` closely matches a Cut lane's snapshot — flagged deterministically as `unverifiable` (never `verified`).
21. As a researcher, I want `Pin` obligations verified deterministically from subsequent lanes' declared `--parent` edges by the next wave (or next 5 evals when ungrouped), and I want **only the user** to resolve Directives.

### Generality, Import & Export
22. As a researcher, I want `bench log` to work with just `--id` (and optional `--score`) and ship `--src`/`--diff`/`--fig` bytes directly from the CLI so macOS `launchd` never touches `~/Documents`.
23. As a researcher, I want `bench import` and `bench tail` to ingest existing CSV/JSONL ledgers using a column map saved on the slab, so I can load historical runs (like `heldout_session_transfer` and `heldout_session_transfer_max`) immediately.
24. As a researcher, I want `bench export` to dump a slab's complete JSON ledger, artifacts, and directives into a clean directory (ready for future single-file HTML sharing or taste distillation).

## CLI Contract

All commands talk to the local Bench daemon (auto-starting it on `open`/`log`/`import`/`tail` if needed; read-only `steer`/`status`/`export` never auto-start). No CLI subcommands exist for user-only UI mutations (`cut`, `pin`, `comment`, `resolve`).

```bash
# Open or re-open a slab (sealed if contract files are passed, else unsealed)
bench open [CONTRACT_FILE ...] [--name SLUG] [--dir PATH] \
  [--direction max|min] [--epsilon 0.005] [--budget N] \
  [--tiers "family1,family2,..."] [--guard "partial_r>=0.15,leak==true"]

# Preflight verification before spending compute (returns Ticket + standing directives JSON)
bench check [--slab SLUG] --id CID [--parent P1 --parent P2] [--family FAM] [--wave W] [--json]

# Log a lane or append an observation (ships --src/--diff/--fig bytes; idempotent on exact retry)
bench log [--slab SLUG] --id CID [--score VAL] [--kind eval|recheck|holdout] \
  [--parent P1 ...] [--family FAM] [--wave W] [--claim "one-line mechanism"] \
  [--complexity NUM] [--ticket TKT] [--src FILE ...] [--diff FILE] [--fig FILE] \
  [--commit SHA] [--slice k=v ...] [--guard k=v ...] [--meta k=v ...] [--json PAYLOAD]

# Stamp a narrative chapter marker across the top of the slab (agent voice)
bench chapter [--slab SLUG] "Wave 5: O(k) invariance" [--summary "..."] [--wave W]

# Pull standing directives (optional --wait / --then wakeup matching Desk)
bench steer [--slab SLUG] [--wait] [--timeout MIN] [--then CMD] [--json]

# Historical import & foreground live tail for existing CSV/JSONL pipelines
bench import FILE [--slab SLUG] --id COL [--score COL] [--parent COL] \
  [--family COL] [--wave COL] [--claim COL] [--slices 'prefix*'] [--guards 'c1,c2']
bench tail FILE [--slab SLUG] [same column map flags or reuse saved map]

# Inspect & export
bench status [--slab SLUG]
bench export [--slab SLUG] [--out DIR]
bench serve [--port 7778] [--bind local|tailnet]
```

## HTTP API Contract

Plain HTTP on port `7778` (bound to Tailscale address if up, else `127.0.0.1`). Clean separation of agent vs. user endpoints:

- **Agent seam (`/api/agent/*`):**
  - `POST /api/agent/slabs/open` — create/attach slab or detect contract hash change → new Seal Seam.
  - `POST /api/agent/slabs/{slug}/check` — preflight check → returns `ticket`, `allowed`, `verdict`, `reasons`, `directives`.
  - `POST /api/agent/slabs/{slug}/lanes` — append lane or observation (base64/JSON artifacts, idempotent on identical payload) → returns `lane`, `verdict`, `directives`.
  - `POST /api/agent/slabs/{slug}/chapters` — append agent chapter marker.
  - `GET /api/agent/slabs/{slug}/steer` — read standing directives (`?wait=1&after_rev=N` long-poll up to 60s, re-polled by CLI).
- **User UI seam (`/api/ui/*`):**
  - `GET /api/ui/slabs` — list all slabs with summary headers.
  - `GET /api/ui/slabs/{slug}` — full slab projection (seals, tiers, waves, lanes, derived frontier/spine, directives, stratigraphy, multiplicity).
  - `GET /api/ui/slabs/{slug}/diff?a=ID1&b=ID2` — arbitrary pair comparison ("What did this branch buy?"): Δ score, top-moving slices, paired win/tie/loss, leave-one-slice-out stability, guard transitions, unified `--src` diff.
  - `GET /api/ui/slabs/{slug}/artifact/{lane_id}/{name}` — serve snapshotted source/diff/figure bytes.
  - `POST /api/ui/slabs/{slug}/tiers` — update display tier order, merges, splits, or promotion from `unsorted`.
  - `POST /api/ui/slabs/{slug}/directives/send` — atomically release drafted `Cut`/`Pin`/`Comment` batch, incrementing `directive_rev` and waking waiters.
  - `POST /api/ui/slabs/{slug}/directives/{did}/resolve` & `reopen` — user-only resolution.
  - `POST /api/ui/slabs/{slug}/cut-preview` — compute affected descendants + open Tickets before `Send`.
- **Live stream & static:**
  - `GET /api/events` — SSE stream (`lane_logged`, `chapter_added`, `seal_opened`, `directives_sent`, `directive_resolved`, `tiers_updated`).
  - `GET /` and `/static/*` — vanilla JS/CSS frontend (`day` skin in v1).

## Data Model & Verification Semantics

### Store layout (`~/.bench/`)
```
~/.bench/
  slabs/
    <slug>/
      meta.json          # identity, contract manifest, direction, epsilon, budget, guards, column_map
      seals.jsonl        # append-only seal records (seal_id, manifest hashes, started_at_entry)
      lanes.jsonl        # append-only lane creations + observation appends
      chapters.jsonl     # agent-stamped chapters
      tickets.jsonl      # preflight check tickets (id, parents, family, directive_rev, ts)
      directives.jsonl   # append-only directive sends, deliveries, resolutions
      tiers.json         # mutable user display layout (tier order, family->tier map)
      artifacts/<id>/    # immutable byte snapshots of --src, --diff, --fig
```

### Deterministic Verification Rules
1. **Seal check:** If the slab has a Contract manifest and the CLI supplies current manifest hashes, any hash mismatch on `check` fails preflight (`SEAL_DRIFT`); on `log`, `--re-seal` (or `bench open`) opens Seal `s+1` at a vertical Seal Seam, while logging against a stale seal marks `violated`.
2. **Cut enforcement:** A `Cut` directive pins exact target lane IDs and/or exact immutable logged `family` strings (frozen at `Send`).
   - Walk the candidate's declared ancestor closure (`parents` transitively). If any ancestor is Cut, or its `family` is Cut:
     - If accompanied by a valid **Ticket** whose `directive_rev < cut.rev`, mark **grandfathered** (`verified`, with a `pre_cut_ticket` badge; future descendants are still blocked).
     - Otherwise mark **`violated`** (`POLICY_VIOLATION`), exclude from Frontier, and exit non-zero.
3. **Unverifiable & source-kinship check:**
   - If any `Cut` is active and a new lane declares zero parents (orphan) without being a declared baseline, verdict is **`unverifiable`** (never `verified`).
   - If `--src` is supplied and a Cut lane has a stored `--src`, compute deterministic normalized token Jaccard / SequenceMatcher ratio; above threshold (default `0.78`, configurable), flag `undeclared_kin_of: <cut_id>` and verdict **`unverifiable`**.
4. **Pin verification:** A `Pin(P1[, P2...])` directive records `due_wave = current_wave + 1` (or `due_eval = eval_count + 5` when ungrouped). Bench deterministically marks it **`satisfied_pending_check`** as soon as a verified lane declares all pinned IDs among its direct `parents`, or **`overdue`** once the deadline passes unfulfilled. Only the user transitions it to `resolved`.
5. **Observation aggregation & overturning Spine:**
   - Multiple `eval` observations on one lane compute `mean`, `min`, `max`, `n_obs` per score and per slice.
   - A `recheck` observation supersedes the active primary estimate (keeping prior observations in the drawer).
   - A `holdout` observation displays as a distinct badge; if any contract guard fails on the `holdout` observation, the lane becomes `holdout_failed` (excluded from Frontier), causing the Frontier and Spine to deterministically re-compute and visually **overturn** back to the highest surviving eligible ancestor.
6. **Paired attribution & stability (deterministic):**
   - Given a lane and any comparison lane (default: primary parent) sharing `>= 2` slices, compute `wins / ties / losses` (within `epsilon`), `top_movers` (largest signed slice deltas), and **leave-one-slice-out stability** (`k / m` slices where removing slice `i` still leaves the child beating the comparison lane).
7. **Derived complexity:** When `--complexity` is omitted and `--src` is present, compute `zlib_bytes` (compressed size of concatenated sources) and `diff_lines` (added + removed non-blank lines vs. primary parent's snapshot).

## UI & Visual Design (v1)

- **Single `day` skin** in v1 (warm drafting-paper / lab-plate surface over a subtle desk floor, CSS custom properties structured so a `night` skin is a drop-in stylesheet later). Muted neutral ink for routine lanes; color reserved strictly for **Frontier/Spine**, **Guard Fail / Violation**, **Cut / Pin**, and **Holdout overturn**.
- **Bounded Slab with semantic zoom:**
  - *Overview zoom:* One column per Wave (or chapter/10-eval bucket) showing best tick, slice range, lane count, violation pips, and Chapter headers across the top (styled distinctly as agent voice).
  - *Detail zoom (wheel / pinch / click wave):* Permanent-address Lanes inside each Wave showing Slice Bands, aggregate tick, guard pips, complexity/diff footer, and Seal Seams.
  - *Budget wall:* Crisp vertical line at `--budget N`, tinted Over-Budget Margin beyond it.
- **Zero-clutter interactions:**
  - Hover Band → highlights that slice across the entire Slab.
  - Click Lane → ancestry arcs + right-hand **Detail Drawer** (paired win/tie/loss, leave-one-slice-out stability, unified `--src` diff, observations history, Stratigraphy breadcrumb).
  - Shift-click second Lane → **"What did this branch buy?"** pair comparison card.
  - **"As of this lane"** button / key (`t`) → dims entries `> k` and reconstructs frontier + active directives as of entry `k`.
  - **Draft tray (bottom bar):** Cut (`x`), Pin (`p`, supports multi-select for recombination), Comment (`c`). Hovering Cut shows **Cut Reach Preview** (descendants + open Tickets). Clicking **Send** commits the batch.
  - **`Tab`:** Switches to the coordinated **2D Lens** (configurable axes + Pareto frontier trace, default complexity/diff-size vs. primary score).

## Testing Decisions

Two high seams, matching `desk`, testing external behavior only:

1. **Seam 1 — HTTP API & CLI End-to-End (`tests/test_api.py`):**
   Drive the real server through HTTP (and CLI helpers):
   - Sealed `open`, hash-drift detection → Seal Seam, unsealed `--name` open.
   - Idempotent `log` retries; entry index vs. eval count separation for unscored diagnostic lanes.
   - Multi-observation append (`eval` mean ± spread, `recheck`, `holdout` veto overturning the Spine).
   - Deterministic Cut verification: pre-Cut Ticket grandfathered, post-Cut child stamped `violated` (non-zero exit, appended, excluded from Frontier), orphan under Cut stamped `unverifiable`, `--src` copy of Cut lane flagged `undeclared_kin`.
   - Deterministic Pin (single & multi-parent) fulfillment & overdue transition; user-only resolution; pull delivery of directives on `check`/`log` and `--wait` wakeup on `Send`.
   - Display tier merge/split leaves immutable logged `family` and past Cuts untouched.
   - CSV/JSONL `import` with saved column map (tested directly against the real 63-row and 351-row VMHvl fixtures).
2. **Seam 2 — Pure Projection & Analytics Model (`tests/test_projection.py`):**
   Test pure functions over plain slab dicts: Frontier/Spine computation (both `max` and `min`, with `epsilon` and across Seal Seams), **"As of this lane"** temporal reconstruction, **"What did this branch buy?"** paired win/tie/loss + leave-one-slice-out stability, Cut reach preview, and Mechanism Stratigraphy token extraction.
3. **Paper Acceptance Test (manual / scripted check on imported 300+ entry fixture):**
   Given a trace with a losing stepping-stone ancestor, an unscored diagnostic lane, a recombination, and a mid-wave Cut: in under 60 seconds, find where the winning mechanism first appeared, inspect what evidence supports that attribution, and predict which next submissions pass `bench check`.

## Out of Scope (v1)

Deliberately cut from v1; store and API stay clean so each can layer in later without migration:

- **MAP-Elites binned QD grid** (requires domain-specific behavior descriptors; keep fixed-axis 2D scatter + Pareto trace in v1).
- **Wells (`bench plan` pre-wave planning slots)** — deferred to v2.
- **Criteria-Drift Compiler** (compiling Comments into retroactive executable Watch scripts) — deferred to v2.
- **Tripwire Cards & overnight lineage auto-quarantine** — agreed conceptually, deferred to v2 once the live surface proves itself.
- **Desk Portraits** (live frontier figure sync to `desk`) — deferred to v2.
- **Dedicated Vault holdout UI** (padlocked tray past budget edge) — `holdout` observations already work in the data model; dedicated Vault UI deferred to v2.
- **Single-file HTML share export (`bench export --html`)** — store is JSON-clean for it; v1 ships directory `bench export`.
- **`night` skin** — v1 ships `day` skin with CSS custom properties ready for `night`.
- **Daemon-side LLM / automated prose narration** — daemon stays deterministic, offline, and free.
- **Job control** (launching/killing GPU jobs, SSH, Slurm).
- **Live gate sliders or free-floating chat boxes.**
- **Authentication, mobile/tablet UI, and MCP server** (Tailscale + CLI + skill, matching `desk`).
