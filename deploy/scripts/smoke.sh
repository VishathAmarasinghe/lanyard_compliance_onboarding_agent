#!/usr/bin/env bash
# The deploy smoke test (SPEC-25 commit 5; architecture section 25, step 5): one synthetic case
# from intake to a route, through the public front door.
#
#   smoke.sh <sha>
#
# It posts Kasun's synthetic act-1 PDF (data/samples/act1, "SPECIMEN – SYNTHETIC") to the signed
# email webhook at https://api.<domain> (EMAIL_MODE=test), then waits until the case it opened
# reaches one of the routes (ready, waiting_on_candidate, needs_review, client_signoff). That
# passes through Caddy, the API, the scan worker and ClamAV, the workflow, the agent with its model
# provider and retrieval, and the policy gate. The sender is tagged so smoke cases are easy to find.
set -euo pipefail

SHA=${1:?usage: smoke.sh <sha>}
LANYARD_HOME=${LANYARD_HOME:-/opt/lanyard}
RELEASE_DIR=$LANYARD_HOME/releases/$SHA
TIMEOUT=${SMOKE_TIMEOUT_S:-900}
compose() { "$RELEASE_DIR/deploy/scripts/compose.sh" "$@"; }
log() { printf '%s smoke: %s\n' "$(date -u +%H:%M:%S)" "$*"; }

# The settings this needs, read inside a container so they never touch disk here.
setting() { compose exec -T api printenv "$1" | tr -d '\r'; }
SECRET=$(setting WEBHOOK_HMAC_SECRET)
MAILBOX=$(setting GMAIL_MAILBOX)
API_URL=$(setting API_PUBLIC_URL)
SENDER=${SMOKE_SENDER:-kasun.perera@example.test}

log "sending the act-1 sample to $API_URL"
response=$(API_PUBLIC_URL=$API_URL WEBHOOK_HMAC_SECRET=$SECRET GMAIL_MAILBOX=$MAILBOX EMAIL_MODE=test \
  python3 "$RELEASE_DIR/scripts/dev/send_email.py" \
  "$RELEASE_DIR/data/samples/act1/kasun-perera-documents.pdf" \
  --from "$SENDER" --subject "Smoke test $SHA" --body "Deploy smoke test for release $SHA.")
log "intake answered: $response"
email_id=$(printf '%s' "$response" | sed -n 's/.*"id":"\([0-9a-f-]\{36\}\)".*/\1/p')
[ -n "$email_id" ] || { log "no email id in the answer"; exit 1; }

psql_admin() {
  compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAq -v ON_ERROR_STOP=1' <<<"$1"
}

waited=0
while :; do
  row=$(psql_admin "SELECT c.id || ' ' || c.state FROM uploads u JOIN cases c ON c.id = u.case_id
                     WHERE u.inbound_email_id = '$email_id' ORDER BY c.created_at DESC LIMIT 1;" | tr -d '\r')
  state=${row##* }
  case "$state" in
    ready|waiting_on_candidate|needs_review|client_signoff)
      log "case ${row% *} reached a route: $state (${waited}s)"
      exit 0 ;;
  esac
  if [ "$waited" -ge "$TIMEOUT" ]; then
    log "no route after ${TIMEOUT}s (case: ${row:-none yet})"
    exit 1
  fi
  sleep 10; waited=$((waited + 10))
done
