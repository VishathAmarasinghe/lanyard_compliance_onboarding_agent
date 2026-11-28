#!/usr/bin/env bash
# Tests that run on every pull request whatever it changes (SPEC-24 R24-1, scope "Never cut"):
# client isolation (SPEC-05, SPEC-13, SPEC-23), the policy gate's rules (SPEC-15), the EICAR and
# archive-bomb scan tests (SPEC-07) and masking (SPEC-04, SPEC-21).
#
#   .github/scripts/never-skip.sh python   # pytest, unit and integration (Testcontainers; clamd on
#                                          # 127.0.0.1:3310 from clamav.sh start)
#   .github/scripts/never-skip.sh node     # Vitest: masking units, and the API isolation routes
#                                          # against Postgres, Valkey and SeaweedFS (migrated)
#
# A skipped test fails the run: an isolation or scan test that cannot reach its service must
# never look like a pass (R24-2).
set -euo pipefail

PYTHON_TESTS=(
  # The gate's rules, every branch (SPEC-15).
  services/workflow/tests/test_gate_rules.py
  # EICAR, encrypted and archive-bomb handling, and the clamd client (SPEC-07).
  services/scan/tests/test_scan_pipeline.py
  services/scan/tests/test_scan_clamav.py
  services/scan/tests/test_scan_clamav_integration.py
  # Client isolation: row security, the search scope, the MCP server, the evaluator (SPEC-05,
  # SPEC-13, SPEC-23).
  packages/db/tests/test_db_schema.py
  packages/py-common/tests/test_common_db_integration.py
  tools/search_policy/tests/test_search_units.py
  tools/search_policy/tests/test_search_integration.py
  services/mcp-server/tests/test_mcp_server.py
  eval/tests/test_eval_evaluators.py
  # Masking before any log line or exported span (SPEC-04, SPEC-21).
  packages/py-common/tests/test_common_logging.py
  packages/py-common/tests/test_collector_config.py
  packages/py-common/tests/test_telemetry.py
)

# Vitest file filters, relative to each package.
API_UNIT_TESTS=(src/logging/mask.test.ts src/http/tracing.test.ts)
TS_COMMON_UNIT_TESTS=(src/telemetry/telemetry.test.ts)

python_suite() {
  local report
  report="$(mktemp)"
  # -rs lists skips; any skip is a failure here.
  uv run pytest -q -rs -p no:cacheprovider "${PYTHON_TESTS[@]}" | tee "$report"
  if grep -qE "^SKIPPED|[0-9]+ skipped" "$report"; then
    echo "::error::a never-skip test was skipped (a service it needs was not reachable)" >&2
    exit 1
  fi
}

node_suite() {
  pnpm --filter @lanyard/api exec vitest run "${API_UNIT_TESTS[@]}"
  pnpm --filter @lanyard/ts-common exec vitest run "${TS_COMMON_UNIT_TESTS[@]}"
  # The API's route tests against the stack's stores: a coordinator of one client cannot read
  # another client's cases (SPEC-05 R05-1).
  pnpm --filter @lanyard/api test:integration
}

case "${1:-}" in
  python) python_suite ;;
  node) node_suite ;;
  *) echo "usage: $0 python|node" >&2; exit 2 ;;
esac
