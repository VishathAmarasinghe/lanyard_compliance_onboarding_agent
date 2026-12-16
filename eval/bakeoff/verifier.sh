#!/usr/bin/env bash
# The verifier model bake-off (SPEC-34): the same cases with each candidate as the second check's
# model, in enforce mode; writes eval/reports/verifier-bakeoff.md.
#
#   make eval-verifier-bakeoff        # VERIFIER_BAKEOFF_ARGS="--cases clean messy" to narrow it
#
# Real model calls: run it on purpose. The catches column only means something when the cases
# include planted wrong-Ready: run the mutation with each candidate as well
# (VERIFIER_MODE=enforce eval/mutations/run.sh eval/mutations/gate-trust-agent-dates.patch).
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
SERVICES=(workflow-intake workflow-urgent workflow-normal workflow-bulk workflow-decisions)
COMPOSE=(docker compose --env-file "$ROOT/.env.example" --env-file "$ROOT/.env"
  -f "$ROOT/deploy/compose/infra.yml" -f "$ROOT/deploy/compose/dev-ports.yml"
  -f "$ROOT/deploy/compose/app.yml")
EVAL=(uv run --env-file "$ROOT/.env.example" --env-file "$ROOT/.env" python -m lanyard_eval)
# shellcheck disable=SC2206 # extra arguments, split on purpose
EXTRA=(${VERIFIER_BAKEOFF_ARGS:-})
CANDIDATES=("gpt-6-luna:high" "gpt-6.1-terra:medium")

latest() { ls -t "$ROOT"/eval/reports/runs/*/results-on.json | head -1; }

restore() {
  echo "verifier bake-off: restoring the configured models"
  "${COMPOSE[@]}" up -d --wait --wait-timeout 600 --force-recreate "${SERVICES[@]}" || true
}
trap restore EXIT

cd "$ROOT"
results=()
for candidate in "${CANDIDATES[@]}"; do
  model="${candidate%%:*}"
  effort="${candidate##*:}"
  "${EVAL[@]}" bakeoff verifier-config "$model" "$effort"
  "${COMPOSE[@]}" -f "$ROOT/eval/bakeoff/compose.verifier.yml" up -d --wait \
    --wait-timeout 600 --force-recreate "${SERVICES[@]}"
  "${EVAL[@]}" wait-ready --timeout 900
  echo "verifier bake-off: $model at $effort"
  "${EVAL[@]}" run --no-off --no-judge --skip-retrieval --no-latest "${EXTRA[@]}" || true
  results+=("$model@$effort=$(latest)")
done

"${EVAL[@]}" bakeoff verifier-compare "${results[@]}"
