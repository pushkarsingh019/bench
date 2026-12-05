# Instructions for agents working on Bench

Read `CONTEXT.md` first and use its vocabulary exactly. Read `SPEC.md` for the
full v1 design and its "Out of Scope" section — do not reintroduce cut features.

## Issue tracker

Local files. One ticket per file under `.scratch/bench/issues/`, numbered in
dependency order. Each declares its blockers. Work the **frontier**: any ticket
whose blockers are all complete. Ticket 01 is the only one that can start
immediately.

`.scratch/` is committed in this repo on purpose — the tickets travel with the
code. Do not add it to `.gitignore`.

Mark acceptance criteria as you complete them. Do not modify a ticket's
blocking edges.

## Stack & Platform

- Python >=3.11 pinned via `uv` (`python-preference = "only-managed"`).
- Vanilla HTML/JS/CSS frontend with **no build step**, served static.
- Plain HTTP on port `7778` (bound to Tailscale if up, else `127.0.0.1`), no
  TLS, no tokens.
- Develop in `Documents/03_side_projects/bench`; for macOS `launchd` service install, `scripts/install.sh` checks for TCC-protected directories (just like `desk`, which installs from `~/code/desk`). Runtime data lives in `~/.bench/`.
- **The CLI carries bytes.** The daemon never opens project files directly.
- Keep OS-specific code strictly inside `scripts/` and small named helpers in
  `cli.py` / `server.py`.

## Testing

```
uv run pytest
```

Two seams, both as high as possible:
1. **HTTP API + CLI seam (`tests/test_api.py`):** drives the real server, store,
   deterministic verifier, SSE, and CSV/JSONL import.
2. **Pure projection seam (`tests/test_projection.py`):** tests frontier/spine,
   temporal "as of this lane" reconstruction, pair diffing, paired win/tie/loss,
   leave-one-slice-out stability, Cut reach preview, and mechanism stratigraphy
   as pure functions over plain data.

## Conventions

- No LLM calls inside the daemon. Everything computed by Bench is deterministic.
- Never overwrite or delete logged lanes, observations, tickets, or directives.
- Keep `/api/agent/*` and `/api/ui/*` strictly separate; never add CLI commands
  for user-only actions (`cut`, `pin`, `comment`, `resolve`).
