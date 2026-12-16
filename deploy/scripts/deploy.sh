#!/usr/bin/env bash
# Deploy one release to the VM (SPEC-25 commit 5; architecture section 25, "Deploy steps").
#
#   deploy.sh <sha> --pull      images from GHCR, tagged with the commit SHA (release.yml; the
#                               registry token arrives on stdin, never as an argument)
#   deploy.sh <sha> --build     build the images on the VM from the release's sources
#   deploy.sh --rollback        back to the previous release (no migration, no build)
#
# The release's files must already be in /opt/lanyard/releases/<sha> (release.yml copies them;
# deploy/README.md shows the manual copy). Steps, each one stopping the deploy on failure:
#   1. images: pull or build the release's;
#   2. stores and the ops stack up (no-op when unchanged), one-shot set-up jobs (idempotent);
#   3. migrations, expand-and-contract only, so the previous release still runs on the new schema;
#   4. app services restarted one at a time, each waited on until healthy; the two API replicas
#      in turn, so one always answers; then the parked services removed (4b);
#   5. /readyz on both API replicas, then every public host through Caddy;
#   6. the smoke test: one synthetic email from intake to a route (deploy/scripts/smoke.sh);
#   7. on any failure after step 3: the previous release's images and files, restarted the same
#      way. No down-migration is ever needed (step 3).
set -euo pipefail

LANYARD_HOME=${LANYARD_HOME:-/opt/lanyard}
RELEASES=$LANYARD_HOME/releases
STATE=$LANYARD_HOME/state
GHCR_PREFIX=${GHCR_PREFIX:-ghcr.io/vishathamarasinghe/lanyard-}
SMOKE=${LANYARD_SMOKE:-1}
KEEP_RELEASES=${KEEP_RELEASES:-5}

# Started in this order, one at a time (step 4). api and api-2 are the two replicas.
APP_SERVICES=(model-server outbox-relay scan-worker workflow-intake workflow-urgent
  workflow-normal workflow-bulk workflow-decisions workflow-knowledge scheduler ingestion-worker
  action-runner mcp-server prompt-watchdog api api-2 web caddy)
STORES=(postgres valkey qdrant rabbitmq seaweedfs otel-collector egress-proxy
  clamav-updater clamav)
# Parked in prod.yml (profiles `never` and `admin`): never started here, since naming a service
# on the command line starts it whatever its profile. A live release removes them (step 4b), so
# an older release's copies stop too; pgAdmin is started again by hand when needed.
PARKED=(mailpit fake-orbit-mcp pgadmin)
OPS=(langfuse-postgres langfuse-clickhouse langfuse-valkey langfuse-storage langfuse-web
  langfuse-worker prometheus tempo loki grafana)

log() { printf '%s deploy: %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { log "FAILED: $*"; exit 1; }

usage() { sed -n '3,9p' "$0"; exit 2; }

MODE=""
SHA=""
case "${1:-}" in
  --rollback) MODE=rollback ;;
  [0-9a-f]*)
    SHA=$1
    MODE=${2:-}
    [[ $SHA =~ ^[0-9a-f]{7,40}$ ]] || die "not a commit SHA: $SHA"
    [[ $MODE == --pull || $MODE == --build ]] || usage
    ;;
  *) usage ;;
esac

mkdir -p "$STATE"
exec 9>"$STATE/deploy.lock"
flock -n 9 || die "another deploy is running"

current_sha() { cat "$STATE/current" 2>/dev/null || true; }

compose() { "$RELEASES/$1/deploy/scripts/compose.sh" "${@:2}"; }

write_release_file() {  # <sha> <prefix>
  cat > "$RELEASES/$1/RELEASE" <<EOF
LANYARD_IMAGE_TAG=$1
LANYARD_IMAGE_PREFIX=$2
LANYARD_RELEASE=$1
EOF
}

ensure_ops_network() {
  docker network inspect lanyard-ops >/dev/null 2>&1 || docker network create --internal lanyard-ops >/dev/null
}

wait_healthy() {  # <sha> <service> [timeout seconds]
  local sha=$1 service=$2 timeout=${3:-300} waited=0 id="" status=missing
  while :; do
    id=$(compose "$sha" ps -q "$service" 2>/dev/null | head -1)
    if [ -n "$id" ]; then
      status=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id")
      case "$status" in
        healthy|running) return 0 ;;
        exited|dead|unhealthy) [ "$status" = unhealthy ] || { log "$service $status"; return 1; } ;;
      esac
    fi
    [ "$waited" -ge "$timeout" ] && { log "$service not healthy after ${timeout}s ($status)"; return 1; }
    sleep 3; waited=$((waited + 3))
  done
}

restart_app() {  # <sha>: step 4
  local sha=$1 service
  for service in "${APP_SERVICES[@]}"; do
    log "restart $service"
    compose "$sha" up -d --no-deps --force-recreate "$service" >/dev/null || return 1
    wait_healthy "$sha" "$service" 300 || return 1
  done
}

remove_parked() {  # step 4b, best effort: a parked service with no container is fine
  local service id
  for service in "${PARKED[@]}"; do
    for id in $(docker ps -aq --filter label=com.docker.compose.project=lanyard \
      --filter "label=com.docker.compose.service=$service"); do
      log "remove parked $service"
      docker rm -f "$id" >/dev/null || true
    done
  done
}

readiness() {  # <sha>: step 5
  local sha=$1 replica domain host
  for replica in api api-2; do
    compose "$sha" exec -T "$replica" node -e \
      "fetch('http://127.0.0.1:4000/readyz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))" \
      || { log "$replica /readyz failed"; return 1; }
  done
  domain=$(compose "$sha" exec -T caddy printenv LANYARD_DOMAIN | tr -d '\r')
  for host in "$domain" "api.$domain/readyz" "langfuse.$domain/api/public/health" \
    "grafana.$domain/api/health"; do
    curl -fsS -o /dev/null --max-time 20 --retry 6 --retry-delay 5 --retry-all-errors \
      "https://$host" || { log "https://$host failed"; return 1; }
  done
}

start_stores_and_ops() {  # <sha>: step 2
  # Every command checks its own result: deploy.sh calls this under `||`, where bash ignores -e.
  local sha=$1 service
  ensure_ops_network
  log "stores and ops stack"
  # The first start downloads the ClamAV signatures through the proxy: up to 20 minutes.
  compose "$sha" up -d --wait --wait-timeout 1500 "${STORES[@]}" "${OPS[@]}" || return 1
  # A first boot can pass --wait before a slow store settles; wait on each one explicitly.
  for service in postgres rabbitmq seaweedfs qdrant valkey langfuse-postgres langfuse-web; do
    wait_healthy "$sha" "$service" 600 || return 1
  done
  run_job "$sha" --profile init run --rm rabbitmq-init || return 1
  run_job "$sha" --profile init run --rm create-buckets || return 1
  run_job "$sha" --profile init run --rm langfuse-bucket || return 1
  run_job "$sha" run --rm ops-setup || return 1
}

run_job() {  # <sha> <compose args...>: a one-shot job, retried once (idempotent jobs only)
  local sha=$1
  shift
  compose "$sha" "$@" >/dev/null && return 0
  log "job failed, retrying in 15s: $*"
  sleep 15
  compose "$sha" "$@"
}

rollback_to() {  # <sha>
  local sha=$1
  [ -n "$sha" ] && [ -d "$RELEASES/$sha" ] || die "no previous release to roll back to"
  log "ROLLBACK to $sha"
  restart_app "$sha" || die "rollback to $sha did not come up healthy; see compose.sh ps"
  readiness "$sha" || die "rollback to $sha is not ready"
  echo "$sha" > "$STATE/current"
  log "rolled back to $sha"
}

if [ "$MODE" = rollback ]; then
  rollback_to "$(cat "$STATE/previous" 2>/dev/null || true)"
  exit 0
fi

RELEASE_DIR=$RELEASES/$SHA
[ -d "$RELEASE_DIR/deploy" ] || die "release files missing: $RELEASE_DIR"
PREVIOUS=$(current_sha)
log "release $SHA (previous: ${PREVIOUS:-none}), mode $MODE"

# Step 1: images.
if [ "$MODE" = --pull ]; then
  write_release_file "$SHA" "$GHCR_PREFIX"
  if [ ! -t 0 ]; then
    token=$(head -c 4096)
    [ -n "$token" ] && printf '%s' "$token" | docker login ghcr.io -u lanyard-deploy --password-stdin >/dev/null
  fi
  log "pull images"
  compose "$SHA" pull --quiet "${APP_SERVICES[@]}" migrate \
    || die "image pull failed (is main's image build for $SHA finished?)"
  docker logout ghcr.io >/dev/null 2>&1 || true
else
  write_release_file "$SHA" "lanyard/"
  log "build images (first build takes a while)"
  compose "$SHA" build --pull || die "image build failed"
fi

# Steps 2 and 3: nothing restarted yet, so a failure here leaves the running release untouched.
start_stores_and_ops "$SHA" || die "stores did not come up"
log "migrate"
compose "$SHA" run --rm migrate || die "migration failed; the running release is unchanged"

# Steps 4 to 6, with rollback.
if restart_app "$SHA" && readiness "$SHA" && { [ "$SMOKE" = 0 ] || "$RELEASE_DIR/deploy/scripts/smoke.sh" "$SHA"; }; then
  [ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$SHA" ] && echo "$PREVIOUS" > "$STATE/previous"
  echo "$SHA" > "$STATE/current"
  ln -sfn "$RELEASE_DIR" "$LANYARD_HOME/current"
  remove_parked
  printf '%s %s %s\n' "$(date -u +%FT%TZ)" "$SHA" "$MODE" >> "$STATE/history"
  # Keep the last few releases (their files back the running containers' bind mounts).
  ls -1t "$RELEASES" | tail -n +"$((KEEP_RELEASES + 1))" | while read -r old; do
    [ "$old" = "$SHA" ] || [ "$old" = "$PREVIOUS" ] || rm -rf "${RELEASES:?}/$old"
  done
  docker image prune -f >/dev/null 2>&1 || true
  log "release $SHA is live"
else
  log "release $SHA failed its checks"
  if [ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$SHA" ]; then
    rollback_to "$PREVIOUS"
    printf '%s %s rolled-back-to %s\n' "$(date -u +%FT%TZ)" "$SHA" "$PREVIOUS" >> "$STATE/history"
  fi
  exit 1
fi
