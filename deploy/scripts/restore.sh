#!/usr/bin/env bash
# Restore from a backup folder (SPEC-25 commit 7). Two modes:
#
#   restore.sh test <backup dir>      restore Lanyard's dump into a scratch database next to the
#                                     live one, compare row counts with live, drop it (monthly
#                                     restore test; changes nothing live)
#   restore.sh lanyard <backup dir>   replace the live Lanyard database with the dump (stops the
#                                     app services first, starts them after); asks to confirm
#
# Point-in-time recovery from lanyard-base.tar.gz.age plus wal.tar.gz.age is a manual procedure:
# deploy/README.md, "Restore". Decryption uses the VM's age key (SOPS_AGE_KEY_FILE).
set -euo pipefail

MODE=${1:-}
DIR=${2:-}
LANYARD_HOME=${LANYARD_HOME:-/opt/lanyard}
KEY=${SOPS_AGE_KEY_FILE:-$LANYARD_HOME/age/keys.txt}
compose() { "$LANYARD_HOME/current/deploy/scripts/compose.sh" "$@"; }
log() { printf '%s restore: %s\n' "$(date -u +%H:%M:%S)" "$*"; }
psql_admin() { compose exec -T postgres sh -c "psql -U \"\$POSTGRES_USER\" -d ${1} -tAq -v ON_ERROR_STOP=1"; }

[ -f "$DIR/lanyard.dump.age" ] || { echo "usage: restore.sh test|lanyard <backup dir>" >&2; exit 2; }
(cd "$DIR" && sha256sum -c --quiet SHA256SUMS) || { log "checksum mismatch in $DIR"; exit 1; }

TABLES="cases documents case_events agent_runs decisions placements candidates users audit_log"
counts() {  # <database>
  local sql="" t
  for t in $TABLES; do sql+="SELECT '$t', count(*) FROM $t UNION ALL "; done
  sql=${sql% UNION ALL }
  # As the superuser, so row-level security does not hide rows.
  psql_admin "$1" <<<"$sql;" | tr -d '\r' | sort
}

case "$MODE" in
  test)
    scratch=lanyard_restore_test
    log "restoring $DIR into $scratch"
    psql_admin postgres <<<"DROP DATABASE IF EXISTS $scratch WITH (FORCE); CREATE DATABASE $scratch;"
    age -d -i "$KEY" "$DIR/lanyard.dump.age" \
      | compose exec -T postgres sh -c "pg_restore -U \"\$POSTGRES_USER\" -d $scratch --no-owner --exit-on-error"
    restored=$(counts "$scratch")
    live=$(counts '"$POSTGRES_DB"')
    psql_admin postgres <<<"DROP DATABASE $scratch WITH (FORCE);"
    echo "table counts (restored | live now):"
    paste -d' ' <(echo "$restored") <(echo "$live" | cut -d'|' -f2) | sed 's/|/ /'
    [ -n "$restored" ] && log "restore test passed: $DIR" ;;
  lanyard)
    read -r -p "Replace the LIVE Lanyard database with $DIR? Type 'restore' to continue: " answer
    [ "$answer" = restore ] || { log "cancelled"; exit 1; }
    app=$(compose config --services | grep -vE '^(postgres|valkey|qdrant|rabbitmq|seaweedfs|mailpit|clamav|clamav-updater|otel-collector|egress-proxy|caddy|langfuse-.*|prometheus|tempo|loki|grafana)$')
    log "stopping app services"
    # shellcheck disable=SC2086
    compose stop $app
    psql_admin postgres <<<'SELECT 1;' >/dev/null
    compose exec -T postgres sh -c 'dropdb -U "$POSTGRES_USER" --force "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
    age -d -i "$KEY" "$DIR/lanyard.dump.age" \
      | compose exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --exit-on-error'
    log "starting app services"
    # shellcheck disable=SC2086
    compose up -d $app
    log "restored $DIR" ;;
  *) echo "usage: restore.sh test|lanyard <backup dir>" >&2; exit 2 ;;
esac
