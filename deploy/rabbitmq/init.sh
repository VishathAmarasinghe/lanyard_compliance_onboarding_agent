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
# The workflow worker, action runner and scheduler consume case and action queues.
user lanyard_workflow "$RABBITMQ_WORKFLOW_PASSWORD" "$PUBLISH" '^(case|action)\\.[a-z_.0-9]+$'
# The ingestion worker consumes ingestion requests (SPEC-12).
user lanyard_ingestion "$RABBITMQ_INGESTION_PASSWORD" "$PUBLISH" '^ingest\\.requested(\\.retry\\.[0-9]+)?$'

echo "rabbitmq-init: done"
