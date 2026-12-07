#!/bin/sh
# One-shot job: load the queue topology and create one user per service.
# Runs in the curlimages/curl container after RabbitMQ is healthy. Safe to re-run:
# definition import and the user and permission PUTs are idempotent.
set -eu

API="http://rabbitmq:15672/api"
AUTH="${RABBITMQ_ADMIN_USER}:${RABBITMQ_ADMIN_PASSWORD}"
VHOST="${RABBITMQ_VHOST:-lanyard}"

call() {
  # call METHOD PATH [JSON]
  if [ -n "${3:-}" ]; then
    curl -fsS -u "$AUTH" -X "$1" -H "content-type: application/json" -d "$3" "$API$2" >/dev/null
  else
    curl -fsS -u "$AUTH" -X "$1" "$API$2" >/dev/null
  fi
}

echo "rabbitmq-init: importing definitions"
curl -fsS -u "$AUTH" -X POST -H "content-type: application/json" \
  --data-binary @/definitions/definitions.json "$API/definitions" >/dev/null

# user NAME PASSWORD WRITE_REGEX READ_REGEX
# Services never declare or change topology (configure is empty); the definitions own it.
user() {
  call PUT "/users/$1" "{\"password\":\"$2\",\"tags\":\"\"}"
  call PUT "/permissions/$VHOST/$1" "{\"configure\":\"^$\",\"write\":\"$3\",\"read\":\"$4\"}"
  echo "rabbitmq-init: user $1 ready"
}

PUBLISH='^(lanyard|amq\\.default)$'

# The outbox relay publishes rows from every producer (SPEC-04); it consumes nothing.
user lanyard_relay "$RABBITMQ_RELAY_PASSWORD" '^lanyard$' '^$'
# The scan worker consumes scan requests and publishes verdicts and files-ready (SPEC-07).
user lanyard_scan "$RABBITMQ_SCAN_PASSWORD" "$PUBLISH" '^scan\\.requested(\\.retry\\.[0-9]+)?$'
# The workflow worker, action runner and scheduler consume case and action queues; the action
# runner also answers MCP discovery and sign-in (SPEC-32) and hand-off tests, the intake role
# people writes, and the knowledge role the Test knowledge questions (ADR-0040, SPEC-31), rule
# drafts (SPEC-36) and the AI review of MCP tools (SPEC-32).
user lanyard_workflow "$RABBITMQ_WORKFLOW_PASSWORD" "$PUBLISH" \
  '^((case|action)\\.[a-z_.0-9]+|rpc\\.(mcp\\.(discover|oauth)|people|actions\\.test)|(knowledge\\.chat|rules\\.draft|mcp\\.review)\\.requested(\\.retry\\.[0-9]+)?)$'
# The ingestion worker consumes ingestion requests (SPEC-12) and answers admin knowledge requests.
user lanyard_ingestion "$RABBITMQ_INGESTION_PASSWORD" "$PUBLISH" '^(ingest\\.requested(\\.retry\\.[0-9]+)?|rpc\\.knowledge)$'
# The API publishes request messages to the rpc.* queues and reads the answers on direct
# reply-to (ADR-0040). Every other message from the API goes through its outbox and the relay.
user lanyard_api "$RABBITMQ_API_PASSWORD" '^lanyard$' '^amq\\.rabbitmq\\.reply-to.*$'
# The read-only Lanyard MCP server (SPEC-19 R19-5) asks knowledge searches only: a topic
# permission limits what it publishes on the lanyard exchange to the rpc.knowledge routing key,
# and the ingestion worker answers `activate` only for the API's user. Skipped without a password.
if [ -n "${RABBITMQ_MCP_PASSWORD:-}" ]; then
  user lanyard_mcp "$RABBITMQ_MCP_PASSWORD" '^lanyard$' '^amq\\.rabbitmq\\.reply-to.*$'
  call PUT "/topic-permissions/$VHOST/lanyard_mcp" \
    '{"exchange":"lanyard","write":"^rpc\\.knowledge$","read":"^$"}'
fi

echo "rabbitmq-init: done"
