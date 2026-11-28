#!/usr/bin/env bash
# The forced command for the release key (SPEC-25 commit 6; architecture section 25: "run over SSH
# with a restricted deploy key"). In /home/deploy/.ssh/authorized_keys:
#
#   restrict,command="/usr/local/sbin/lanyard-ssh-gate" ssh-ed25519 AAAA... lanyard-release
#
# That key can do two things and nothing else:
#   - copy a release's files: `rsync --server ... /opt/lanyard/releases/<sha>/` (upload only);
#   - deploy it: `deploy <sha>`, with the GHCR token on stdin, running that release's deploy.sh
#     in --pull mode.
# No shell, no port forwarding, no other paths. Installed by deploy/README.md, "Release key".
set -euo pipefail

RELEASES=/opt/lanyard/releases
deny() { echo "ssh-gate: refused: ${SSH_ORIGINAL_COMMAND:-<none>}" >&2; logger -t lanyard-ssh-gate "refused: ${SSH_ORIGINAL_COMMAND:-<none>}" || true; exit 1; }

command=${SSH_ORIGINAL_COMMAND:-}
case "$command" in
  *[\;\&\|\`\$\>\<\\]*) deny ;;  # no shell syntax at all
esac
set -f
# shellcheck disable=SC2086
set -- $command
set +f

case "${1:-}" in
  rsync)
    [ "${2:-}" = --server ] || deny
    for arg in "$@"; do
      [ "$arg" = --sender ] && deny  # upload only: the key cannot read files back
    done
    target=${!#}
    [[ $target =~ ^$RELEASES/[0-9a-f]{7,40}/?$ ]] || deny
    mkdir -p "$target"
    logger -t lanyard-ssh-gate "rsync to $target" || true
    exec "$@"
    ;;
  deploy)
    sha=${2:-}
    [[ $sha =~ ^[0-9a-f]{7,40}$ ]] && [ $# -eq 2 ] || deny
    [ -x "$RELEASES/$sha/deploy/scripts/deploy.sh" ] || deny
    logger -t lanyard-ssh-gate "deploy $sha" || true
    exec "$RELEASES/$sha/deploy/scripts/deploy.sh" "$sha" --pull
    ;;
  *) deny ;;
esac
