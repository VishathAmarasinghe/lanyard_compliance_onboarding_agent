#!/usr/bin/env bash
# The provider bake-off (SPEC-23 R23-5): the dataset with OpenAI primary, then with Anthropic
# primary, each judged by the other provider; writes eval/reports/bakeoff.md.
#
#   make eval-bakeoff            # BAKEOFF_ARGS="--cases clean messy" to narrow it
#
# The OpenAI run is the stack as configured. For the Anthropic run the workflow services are
# restarted with a swapped models config (compose.yml) and always restarted without it after.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
SERVICES=(workflow-intake workflow-urgent workflow-normal workflow-bulk workflow-decisions)
COMPOSE=(docker compose --env-file "$ROOT/.env.example" --env-file "$ROOT/.env"
  -f "$ROOT/deploy/compose/infra.yml" -f "$ROOT/deploy/compose/dev-ports.yml"
  -f "$ROOT/deploy/compose/app.yml")
EVAL=(uv run --env-file "$ROOT/.env.example" --env-file "$ROOT/.env"
  --with-requirements "$ROOT/eval/requirements-judge.txt" python -m lanyard_eval)
# shellcheck disable=SC2206 # extra arguments, split on purpose
EXTRA=(${BAKEOFF_ARGS:-})

latest() { ls -t "$ROOT"/eval/reports/runs/*/results-on.json | head -1; }

restore() {
  echo "bake-off: restoring the configured models"
  "${COMPOSE[@]}" up -d --wait --wait-timeout 600 --force-recreate "${SERVICES[@]}" || true
}
trap restore EXIT

cd "$ROOT"
echo "bake-off: OpenAI primary"
"${EVAL[@]}" run --provider openai --no-off --skip-retrieval --no-latest "${EXTRA[@]}" || true
openai="$(latest)"

"${EVAL[@]}" bakeoff swapped-config
"${COMPOSE[@]}" -f "$ROOT/eval/bakeoff/compose.yml" up -d --wait --wait-timeout 600 \
  --force-recreate "${SERVICES[@]}"
echo "bake-off: Anthropic primary"
"${EVAL[@]}" run --provider anthropic --no-off --skip-retrieval --no-latest "${EXTRA[@]}" || true
anthropic="$(latest)"

"${EVAL[@]}" bakeoff compare "$openai" "$anthropic"
