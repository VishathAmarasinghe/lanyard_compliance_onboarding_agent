#!/usr/bin/env bash
# ClamAV for CI (SPEC-24 R24-2): signatures cached between runs, and a job that FAILS (never
# skips) when clamd cannot load them. The image is the one deploy/compose/infra.yml pins.
#
#   .github/scripts/clamav.sh update DIR   # freshclam once into DIR (incremental on a warm cache)
#   .github/scripts/clamav.sh start DIR    # clamd on DIR, published on 127.0.0.1:3310, then
#                                          # wait for PONG and a loaded daily signature version
#   .github/scripts/clamav.sh seed-volume DIR VOLUME   # copy DIR into the stack's signature
#                                          # volume before `make up` (the updater then only
#                                          # refreshes it)
#   .github/scripts/clamav.sh stop
set -euo pipefail

IMAGE="clamav/clamav-debian:1.5.5"
NAME="ci-clamd"
PORT="${CLAMAV_PORT:-3310}"
WAIT_S="${CLAMAV_WAIT_S:-300}"

cmd="${1:-}"
dir="${2:-}"

update() {
  mkdir -p "$dir"
  chmod 0777 "$dir"
  # The updater's own config filter (deploy/clamav/updater.sh): log to stdout, no clamd to notify.
  docker run --rm -v "$dir":/var/lib/clamav --entrypoint sh "$IMAGE" -c '
    set -e
    chown -R clamav:clamav /var/lib/clamav
    grep -v -E "^(UpdateLogFile|NotifyClamd|LogFileMaxSize)" /etc/clamav/freshclam.conf > /tmp/freshclam.conf
    freshclam --config-file=/tmp/freshclam.conf --datadir=/var/lib/clamav --foreground --stdout
  '
}

ask() {
  # One clamd command over TCP (zINSTREAM-style "z" prefix: NUL-terminated).
  python3 - "$1" "$PORT" <<'PY'
import socket, sys
command, port = sys.argv[1], int(sys.argv[2])
try:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(b"z" + command.encode() + b"\0")
        print(s.recv(4096).decode(errors="replace").strip("\0\n"))
except OSError:
    sys.exit(1)
PY
}

start() {
  if ! ls "$dir"/daily.c[lv]d >/dev/null 2>&1; then
    echo "::error::no ClamAV daily signatures in $dir: run 'update' first" >&2
    exit 1
  fi
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker run -d --name "$NAME" -p "127.0.0.1:$PORT:3310" \
    -e CLAMAV_NO_FRESHCLAMD=true -v "$dir":/var/lib/clamav "$IMAGE" >/dev/null
  deadline=$((SECONDS + WAIT_S))
  until [ "$(ask PING 2>/dev/null || true)" = "PONG" ]; do
    if [ "$SECONDS" -ge "$deadline" ]; then
      docker logs --tail 40 "$NAME" >&2 || true
      echo "::error::clamd did not answer PING within ${WAIT_S}s" >&2
      exit 1
    fi
    sleep 3
  done
  version="$(ask VERSION)"
  echo "clamd: $version"
  # "ClamAV 1.5.5/28194/Tue Nov 25 ..." - the middle field is the loaded daily version.
  daily="$(echo "$version" | cut -d/ -f2)"
  if ! [[ "$daily" =~ ^[0-9]+$ ]]; then
    echo "::error::clamd answered but reports no loaded signature database: $version" >&2
    exit 1
  fi
}

stop() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
}

seed_volume() {
  local volume="$1"
  docker volume create "$volume" >/dev/null
  docker run --rm -v "$dir":/from:ro -v "$volume":/to --entrypoint sh "$IMAGE" \
    -c 'cp -a /from/. /to/ && chown -R clamav:clamav /to'
}

case "$cmd" in
  update) [ -n "$dir" ] || { echo "usage: $0 update DIR" >&2; exit 2; }; update ;;
  start) [ -n "$dir" ] || { echo "usage: $0 start DIR" >&2; exit 2; }; start ;;
  seed-volume)
    [ -n "$dir" ] && [ -n "${3:-}" ] || { echo "usage: $0 seed-volume DIR VOLUME" >&2; exit 2; }
    seed_volume "$3"
    ;;
  stop) stop ;;
  *) echo "usage: $0 update|start DIR | seed-volume DIR VOLUME | stop" >&2; exit 2 ;;
esac
