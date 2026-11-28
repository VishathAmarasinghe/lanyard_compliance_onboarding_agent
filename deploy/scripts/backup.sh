#!/usr/bin/env bash
# Nightly encrypted backup (SPEC-25 commit 7; architecture section 21, "Backups").
#
#   backup.sh            run by lanyard-backup.timer (deploy/systemd/) as the deploy user
#
# Into /opt/lanyard/backups/<UTC time>/, every file encrypted with age to BACKUP_AGE_RECIPIENT
# (the operator holds the private key; the VM's copy can decrypt for restore tests):
#   lanyard.dump.age        pg_dump of Lanyard's database (custom format: a simple full restore)
#   lanyard-base.tar.gz.age pg_basebackup, the base for point-in-time recovery, and then
#   wal.tar.gz.age          the archived WAL since the previous backup (postgres archives every
#                           segment, or one each 15 minutes, deploy/compose/prod.yml)
#   langfuse.dump.age       pg_dump of Langfuse's database (prompts, scores, users)
#   buckets.tar.gz.age      SeaweedFS's data volume: the quarantine and clean buckets
#   SHA256SUMS
# Then: WAL older than this base backup is pruned, backups older than BACKUP_KEEP_DAYS go, and
# when BACKUP_REMOTE is set (user@host:/path) the folder is copied off the VM with rsync over SSH.
# A failure exits non-zero, which the timer's unit logs (journalctl -u lanyard-backup).
set -euo pipefail

LANYARD_HOME=${LANYARD_HOME:-/opt/lanyard}
COMPOSE=$LANYARD_HOME/current/deploy/scripts/compose.sh
compose() { "$COMPOSE" "$@"; }
log() { printf '%s backup: %s\n' "$(date -u +%H:%M:%S)" "$*"; }
setting() { compose exec -T postgres printenv "$1" 2>/dev/null | tr -d '\r'; }

# Settings come from the encrypted production file, read through a container's environment.
ENV_FILE=$(mktemp /dev/shm/lanyard-backup.XXXXXX)
trap 'rm -f "$ENV_FILE"' EXIT
SOPS_AGE_KEY_FILE=${SOPS_AGE_KEY_FILE:-$LANYARD_HOME/age/keys.txt} sops decrypt \
  --input-type dotenv --output-type dotenv "$LANYARD_HOME/current/deploy/env/production.sops.env" \
  | grep -E '^(BACKUP_AGE_RECIPIENT|BACKUP_KEEP_DAYS|BACKUP_REMOTE)=' > "$ENV_FILE"
# shellcheck disable=SC1090
. "$ENV_FILE"
RECIPIENT=${BACKUP_AGE_RECIPIENT:?set BACKUP_AGE_RECIPIENT}
KEEP_DAYS=${BACKUP_KEEP_DAYS:-14}

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
DEST=$LANYARD_HOME/backups/$STAMP
umask 077
mkdir -p "$DEST"
enc() { age -r "$RECIPIENT" -o "$1"; }

log "Lanyard database (logical)"
compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' | enc "$DEST/lanyard.dump.age"

log "Lanyard database (base backup)"
compose exec -T postgres sh -c \
  'pg_basebackup -U "$POSTGRES_USER" -D - -Ft -X fetch --checkpoint=fast --label lanyard-'"$STAMP" \
  | gzip -6 | enc "$DEST/lanyard-base.tar.gz.age"

log "archived WAL"
compose exec -T postgres sh -c \
  'mkdir -p /var/lib/postgresql/wal-archive && tar -C /var/lib/postgresql -cf - wal-archive' \
  | gzip -6 | enc "$DEST/wal.tar.gz.age"
# Prune WAL that this base backup supersedes (pg_archivecleanup keeps the newest .backup's needs).
compose exec -T postgres sh -c '
  latest=$(ls -1 /var/lib/postgresql/wal-archive/*.backup 2>/dev/null | sort | tail -1)
  [ -n "$latest" ] && pg_archivecleanup /var/lib/postgresql/wal-archive "$(basename "$latest")" || true'

log "Langfuse database"
compose exec -T langfuse-postgres sh -c 'pg_dump -U langfuse -d langfuse -Fc' | enc "$DEST/langfuse.dump.age"

log "buckets"
docker run --rm -v lanyard_seaweedfs-data:/data:ro alpine:3.22 tar -C /data -cf - . \
  | gzip -6 | enc "$DEST/buckets.tar.gz.age"

(cd "$DEST" && sha256sum ./*.age > SHA256SUMS)
du -sh "$DEST" | awk '{print "size " $1}' | while read -r line; do log "$line"; done

if [ -n "${BACKUP_REMOTE:-}" ]; then
  log "copying off the VM to $BACKUP_REMOTE"
  rsync -a --partial "$DEST" "$BACKUP_REMOTE/"
else
  log "WARNING: BACKUP_REMOTE is not set; this backup is on the VM only"
fi

find "$LANYARD_HOME/backups" -mindepth 1 -maxdepth 1 -type d -mtime +"$KEEP_DAYS" -exec rm -rf {} +
log "done: $DEST"
