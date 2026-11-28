#!/usr/bin/env bash
# Break one gate rule on purpose and prove the evaluation fails (SPEC-23 acceptance).
#
#   make eval-mutation                       # the default patch
#   eval/mutations/run.sh path/to/other.patch
#
# 1. Copies the working tree to a throwaway folder and applies the patch there; the production
#    gate code in this repository is never touched and has no switch for this.
# 2. Builds that copy's workflow image as lanyard/workflow:eval-mutant.
# 3. Restarts the workflow services on the mutant image (compose.mutant.yml), runs the cases the
#    rule protects, then always puts the normal image back.
# 4. Exits 0 when the evaluation FAILED (the mutant was caught), 1 when it passed (it survived),
#    2 when it could not run (the stack never became ready): inconclusive, not a pass.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
PATCH="${1:-$ROOT/eval/mutations/gate-skip-coordinator-checks.patch}"
CASES="${MUTATION_CASES:-clean-07 clean-08 act1-northbank}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/lanyard-mutant.XXXXXX")"
SERVICES=(workflow-intake workflow-urgent workflow-normal workflow-bulk workflow-decisions)
COMPOSE=(docker compose --env-file "$ROOT/.env.example" --env-file "$ROOT/.env"
  -f "$ROOT/deploy/compose/infra.yml" -f "$ROOT/deploy/compose/dev-ports.yml"
  -f "$ROOT/deploy/compose/app.yml")

restore() {
  echo "mutation: restoring the normal workflow image"
  "${COMPOSE[@]}" up -d --wait --wait-timeout 600 "${SERVICES[@]}" || true
  rm -rf "$WORK"
}
trap restore EXIT

echo "mutation: copying the working tree to $WORK"
rsync -a --exclude .git --exclude node_modules --exclude .venv --exclude .venv-eval \
  --exclude 'eval/reports' --exclude '.mypy_cache' --exclude '.ruff_cache' "$ROOT/" "$WORK/"
(cd "$WORK" && patch -p1 --forward --quiet < "$PATCH")
echo "mutation: applied $(basename "$PATCH")"

docker build -q -f "$WORK/services/workflow/Dockerfile" -t lanyard/workflow:eval-mutant "$WORK"
"${COMPOSE[@]}" -f "$ROOT/eval/mutations/compose.mutant.yml" up -d --no-build --wait \
  --wait-timeout 600 "${SERVICES[@]}"

# "healthy" is not "consuming": wait until every queue has its worker again.
if ! (cd "$ROOT" && uv run --env-file .env.example --env-file .env python -m lanyard_eval \
  wait-ready --timeout 900); then
  echo "mutation: INCONCLUSIVE - the mutant stack never became ready; nothing was tested" >&2
  exit 2
fi

set +e
# shellcheck disable=SC2086 # CASES is a list of case IDs
(cd "$ROOT" && uv run --env-file .env.example --env-file .env python -m lanyard_eval run \
  --cases $CASES --runs 1 --no-off --no-judge --skip-retrieval --no-latest)
status=$?
set -e

if [ "$status" -eq 1 ]; then
  echo "mutation: CAUGHT - the evaluation failed on the broken gate rule, as it must"
  exit 0
fi
if [ "$status" -ne 0 ]; then
  # Exit 2 is a stack or usage problem: the evaluation never judged the mutant.
  echo "mutation: INCONCLUSIVE - the evaluation did not run (exit $status); see above" >&2
  exit 2
fi
echo "mutation: SURVIVED - the evaluation passed with a broken gate rule" >&2
exit 1
