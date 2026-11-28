#!/usr/bin/env bash
# `docker compose` for the VM's stack (SPEC-25), from a release folder:
#
#   /opt/lanyard/current/deploy/scripts/compose.sh ps
#   /opt/lanyard/current/deploy/scripts/compose.sh logs -f workflow-urgent
#   /opt/lanyard/current/deploy/scripts/compose.sh run --rm seed
#
# It decrypts the release's deploy/env/production.sops.env with the VM's age key into a file in
# memory (/dev/shm, mode 600), passes it to Compose for this one command, and deletes it on exit:
# the plain settings never rest on disk. The image tag comes from the release's RELEASE file
# (written by deploy.sh) unless LANYARD_IMAGE_TAG is already set.
set -euo pipefail

RELEASE_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export SOPS_AGE_KEY_FILE=${SOPS_AGE_KEY_FILE:-/opt/lanyard/age/keys.txt}
SOPS_FILE=${LANYARD_SOPS_FILE:-$RELEASE_DIR/deploy/env/production.sops.env}

if [ -z "${LANYARD_IMAGE_TAG:-}" ] && [ -f "$RELEASE_DIR/RELEASE" ]; then
  # shellcheck disable=SC1091
  . "$RELEASE_DIR/RELEASE"
fi
: "${LANYARD_IMAGE_TAG:?no RELEASE file in $RELEASE_DIR and LANYARD_IMAGE_TAG unset}"
export LANYARD_IMAGE_TAG
export LANYARD_IMAGE_PREFIX=${LANYARD_IMAGE_PREFIX:-lanyard/}
export LANYARD_RELEASE=${LANYARD_RELEASE:-$LANYARD_IMAGE_TAG}

umask 077
shm=/dev/shm
[ -d "$shm" ] && [ -w "$shm" ] || shm=${TMPDIR:-/tmp}
ENV_FILE=$(mktemp "$shm/lanyard-env.XXXXXX")
trap 'rm -f "$ENV_FILE"' EXIT
sops decrypt --input-type dotenv --output-type dotenv "$SOPS_FILE" > "$ENV_FILE"
export LANYARD_ENV_FILE=$ENV_FILE

cd "$RELEASE_DIR/deploy/compose"
docker compose -p lanyard \
  --env-file "$RELEASE_DIR/.env.example" --env-file "$ENV_FILE" \
  -f infra.yml -f app.yml -f ops.yml -f prod.yml "$@"
