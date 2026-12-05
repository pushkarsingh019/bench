#!/usr/bin/env bash
# Bench demo / acceptance scenario: takes a server from empty to a convincing state.
#   BENCH_HOME=$(mktemp -d) BENCH_PORT=7790 scripts/demo.sh
# Honours BENCH_HOME / BENCH_PORT / BENCH_HOST; auto-starts the daemon if none is running.
# Uses only the `bench` CLI, plus curl for the user-only /api/ui/* gestures.
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
export BENCH_PORT="${BENCH_PORT:-7778}"
export BENCH_HOST="${BENCH_HOST:-127.0.0.1}"
unset BENCH_NO_AUTOSTART BENCH_SLAB
BENCH="${BENCH_CMD:-uv run --project $REPO bench}"
FIX="$REPO/tests/fixtures"
URL="http://$BENCH_HOST:$BENCH_PORT"
# The acceptance slab's sealed contract (EVAL.md, eval.py) lives here; keep it, or later
# `bench log`s on that slab report SEAL_DRIFT. Override with BENCH_DEMO_DIR.
WORK="${BENCH_DEMO_DIR:-$(mktemp -d -t bench-demo)}"; mkdir -p "$WORK"

b() { $BENCH "$@"; }
must() { b "$@" || { echo "demo: FAILED: bench $*" >&2; exit 1; }; }
ui() { curl -sf -X POST -H 'Content-Type: application/json' -d "$2" "$URL/api/ui/slabs/$1" \
         || { echo "demo: FAILED: POST /api/ui/slabs/$1" >&2; exit 1; }; echo; }
ticket() { b check --slab acceptance --json "$@" | python3 -c 'import json,sys; print(json.load(sys.stdin)["ticket"]["ticket"])'; }

MAP=(--id candidate --score bio_signed_r_6 --parent parent --family track --wave round --claim notes
     --slices 'bio_m*' --guards partial_r_bio_6,leak_gate_pass)

echo "== vmhvl-max (351 rows)"
must open --name vmhvl-max --dir "$WORK"
must import "$FIX/vmhvl_heldout_max_351.csv" --slab vmhvl-max "${MAP[@]}"
must chapter --slab vmhvl-max "Waves 1-3: direct baselines and PCA" --summary "Reproduce the zero-shot primary, then widen."
must chapter --slab vmhvl-max "Late waves: residualised recombinations" --summary "Hybrid tracks recombine the best two lines."

echo "== vmhvl-63"
must open --name vmhvl-63 --dir "$WORK"
must import "$FIX/vmhvl_heldout_63.csv" --slab vmhvl-63 "${MAP[@]}"

echo "== acceptance (sealed, budgeted)"
cd "$WORK"
printf '# Eval\nScore = signed r on held-out sessions. Higher is better.\n' > EVAL.md
printf 'def score(pred, y):\n    return float((pred * y).mean())\n' > eval.py
printf 'def model(x):\n    return x.mean(axis=0)\n' > base.py
printf 'def model(x):\n    return x[:, :10].mean(axis=0)  # pca10\n' > pca.py
printf 'def model(x):\n    return (x[:, :10] - x.mean(0)[:10]).mean(0)  # residual\n' > resid.py
printf 'def model(x):\n    return 0.5 * pca(x) + 0.5 * resid(x)  # hybrid\n' > hybrid.py
must open EVAL.md eval.py --name acceptance --dir "$WORK" --direction max --epsilon 0.01 --budget 40 \
     --guard "leak_pass==true" --guard "partial_r>=0.05"
export BENCH_CWD="$WORK"
A=(--slab acceptance)
must log "${A[@]}" --id base --score 0.10 --baseline --family baseline --wave 1 --claim "Direct OLS on raw features" \
     --src base.py --slice m30=0.08 --slice m36=0.12 --guard leak_pass=true --guard partial_r=0.09
must log "${A[@]}" --id pca --parent base --score 0.08 --family pca --wave 1 --claim "PCA-10 projection (loses alone)" \
     --src pca.py --slice m30=0.05 --slice m36=0.11 --guard leak_pass=true --guard partial_r=0.07
must log "${A[@]}" --id diag-leak --parent base --family diagnostic --wave 1 --claim "Leak probe: no score, diagnostic only"
must log "${A[@]}" --id resid --parent base --score 0.14 --family resid --wave 2 --claim "Residualise session means" \
     --src resid.py --slice m30=0.15 --slice m36=0.13 --guard leak_pass=true --guard partial_r=0.11
must log "${A[@]}" --id hybrid --parent pca --parent resid --score 0.22 --family hybrid --wave 2 \
     --claim "Recombine PCA-10 with residualisation" --src hybrid.py --slice m30=0.21 --slice m36=0.23 \
     --guard leak_pass=true --guard partial_r=0.16
must log "${A[@]}" --id resid-wide --parent resid --score 0.17 --family resid --wave 3 --claim "Wider residual window" \
     --src resid.py --slice m30=0.18 --slice m36=0.16 --guard leak_pass=true --guard partial_r=0.12
T1=$(ticket --id resid-a --parent resid-wide --family resid --wave 4) || { echo "demo: check failed" >&2; exit 1; }
T2=$(ticket --id resid-b --parent resid-wide --family resid --wave 4) || { echo "demo: check failed" >&2; exit 1; }
echo "tickets: $T1 $T2"
ui acceptance/directives/send '{"drafts":[{"type":"cut","lanes":["resid-wide"],"note":"stop widening the residual window"}]}'
must log "${A[@]}" --id resid-a --parent resid-wide --score 0.18 --family resid --wave 4 --ticket "$T1" \
     --claim "In flight before the Cut (grandfathered)" --guard leak_pass=true --guard partial_r=0.12
b log "${A[@]}" --id resid-b --parent resid-wide --score 0.24 --family resid --wave 4 \
     --claim "Logged after the Cut without a ticket" --guard leak_pass=true --guard partial_r=0.13
echo "(the non-zero exit above is expected: resid-b violates the Cut)"
ui acceptance/directives/send '{"drafts":[{"type":"pin","parents":["hybrid","resid"],"note":"recombine from the hybrid line"},{"type":"comment","text":"Why does m30 lag on hybrid?","lane":"hybrid","slice":"m30"}]}'
b log "${A[@]}" --id hybrid --kind holdout --score 0.03 --guard leak_pass=false --guard partial_r=0.02
echo "(hybrid's holdout fails its guards: the Spine leader moves)"

echo
b status
echo
echo "Bench demo ready: $URL/"
echo "Log more lanes into the acceptance slab from its project dir:"
echo "  cd $WORK && BENCH_PORT=$BENCH_PORT BENCH_HOST=$BENCH_HOST bench log --slab acceptance --id next --parent hybrid --parent resid --score 0.2"
