#!/usr/bin/env bash
# Verifies the local infrastructure against SPEC-02's acceptance: every service healthy, the
# one-shot jobs finished, every queue and dead-letter queue present, both buckets present,
# ClamAV answering PING, and the internal networks really internal.
# Usage: deploy/compose/check.sh   (run by `make infra-check`; needs `make up` first)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
# shellcheck disable=SC1091
set -a && source .env.example && source .env && set +a

COMPOSE=(docker compose --env-file .env.example --env-file .env -f deploy/compose/infra.yml -f deploy/compose/dev-ports.yml -f deploy/compose/app.yml)
fail=0
ok() { printf '  \033[32mok\033[0m   %s\n' "$1"; }
bad() { printf '  \033[31mFAIL\033[0m %s\n' "$1"; fail=1; }

echo "Services"
for svc in postgres valkey qdrant rabbitmq seaweedfs clamav clamav-updater mailpit; do
  state=$("${COMPOSE[@]}" ps --format '{{.Health}}' "$svc" 2>/dev/null || true)
  [[ "$state" == "healthy" ]] && ok "$svc healthy" || bad "$svc is '${state:-not running}'"
done
# The one-shot jobs (rabbitmq-init, create-buckets) leave no container behind; the queue,
# user and bucket checks below prove they ran.

echo "Queues"
expected=$(python3 -c 'import json; print("\n".join(sorted(q["name"] for q in json.load(open("deploy/rabbitmq/definitions.json"))["queues"])))')
actual=$(curl -fsS -u "${RABBITMQ_ADMIN_USER}:${RABBITMQ_ADMIN_PASSWORD}" \
  "http://127.0.0.1:${RABBITMQ_UI_HOST_PORT:-15672}/api/queues/${RABBITMQ_VHOST}?columns=name,type" \
  | python3 -c 'import json,sys; print("\n".join(sorted(q["name"] for q in json.load(sys.stdin) if q.get("type")=="quorum")))')
missing=$(comm -23 <(echo "$expected") <(echo "$actual"))
n_expected=$(echo "$expected" | wc -l | tr -d ' ')
n_dlq=$(echo "$actual" | grep -c '\.dlq$' || true)
if [[ -z "$missing" ]]; then
  ok "all ${n_expected} quorum queues present (${n_dlq} dead-letter queues)"
else
  bad "missing queues: $(echo "$missing" | tr '\n' ' ')"
fi
for user in lanyard_relay lanyard_scan lanyard_workflow lanyard_ingestion lanyard_api lanyard_mcp; do
  curl -fsS -o /dev/null -u "${RABBITMQ_ADMIN_USER}:${RABBITMQ_ADMIN_PASSWORD}" \
    "http://127.0.0.1:${RABBITMQ_UI_HOST_PORT:-15672}/api/permissions/${RABBITMQ_VHOST}/${user}" \
    && ok "user $user has permissions" || bad "user $user missing"
done

echo "Buckets"
for bucket in "$S3_BUCKET_QUARANTINE" "$S3_BUCKET_CLEAN"; do
  status=$(curl -s -o /dev/null -w '%{http_code}' -I --aws-sigv4 "aws:amz:${S3_REGION}:s3" \
    --user "${S3_ADMIN_ACCESS_KEY}:${S3_ADMIN_SECRET_KEY}" "http://127.0.0.1:${S3_HOST_PORT:-8333}/${bucket}")
  [[ "$status" == "200" ]] && ok "bucket $bucket exists" || bad "bucket $bucket: HTTP $status"
done
# Least privilege: the API identity must not read quarantine.
status=$(curl -s -o /dev/null -w '%{http_code}' --aws-sigv4 "aws:amz:${S3_REGION}:s3" \
  --user "${S3_API_ACCESS_KEY}:${S3_API_SECRET_KEY}" "http://127.0.0.1:${S3_HOST_PORT:-8333}/${S3_BUCKET_QUARANTINE}?list-type=2")
[[ "$status" == "403" ]] && ok "api identity cannot list quarantine (403)" || bad "api identity listing quarantine: HTTP $status (want 403)"
# The retention identity may list clean files (to delete them) but never touch quarantine.
status=$(curl -s -o /dev/null -w '%{http_code}' --aws-sigv4 "aws:amz:${S3_REGION}:s3" \
  --user "${S3_RETENTION_ACCESS_KEY}:${S3_RETENTION_SECRET_KEY}" "http://127.0.0.1:${S3_HOST_PORT:-8333}/${S3_BUCKET_QUARANTINE}?list-type=2")
[[ "$status" == "403" ]] && ok "retention identity cannot list quarantine (403)" || bad "retention identity listing quarantine: HTTP $status (want 403)"

echo "ClamAV"
if "${COMPOSE[@]}" exec -T clamav clamdscan --ping 3 >/dev/null 2>&1; then
  ok "clamd answers PING"
else
  bad "clamd does not answer PING"
fi

# ADR-0044: clamd opens hostile files, so it has no internet; only the updater reaches ClamAV.
clamd_nets=$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' \
  "$("${COMPOSE[@]}" ps -q clamav)" 2>/dev/null || true)
[[ "$clamd_nets" != *egress* ]] && ok "clamd has no egress network" || bad "clamd is on egress"
if "${COMPOSE[@]}" exec -T clamav-updater test -s /var/lib/clamav-status/status.json 2>/dev/null; then
  ok "signature updater has a successful check on record"
else
  bad "signature updater has no successful check on record"
fi

echo "Networks"
for net in core scan; do
  internal=$(docker network inspect -f '{{.Internal}}' "lanyard_${net}" 2>/dev/null || echo missing)
  [[ "$internal" == "true" ]] && ok "$net is internal" || bad "$net internal=$internal"
done
docker network inspect lanyard_egress >/dev/null 2>&1 && ok "egress exists" || bad "egress missing"

echo
if [[ $fail -eq 0 ]]; then echo "infra-check: all good"; else echo "infra-check: failures above" >&2; exit 1; fi
