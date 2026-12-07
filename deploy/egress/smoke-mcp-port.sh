#!/usr/bin/env bash
# Smoke test of Squid's MCP port (SPEC-32 section 8, ADR-0050), in throwaway containers:
#
#   - through the MCP port (3129), CONNECT to a public host on 443 is allowed;
#   - through the MCP port, CONNECT to a private address (10.0.0.1:443) is refused (403);
#   - through the fixed port (3128), the same public host is still refused (403).
#
# Needs Docker and outbound internet for the public host. Usage:
#   deploy/egress/smoke-mcp-port.sh [public-host]   (default example.org)
set -euo pipefail

HOST="${1:-example.org}"
HERE="$(cd "$(dirname "$0")" && pwd)"
NET="lanyard-egress-smoke-$$"
PROXY="squid-smoke-$$"
SQUID_IMAGE="ubuntu/squid:6.6-24.04_edge"
CLIENT_IMAGE="curlimages/curl:8.11.1"

cleanup() {
  docker rm -f "$PROXY" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker network create "$NET" >/dev/null
docker run -d --name "$PROXY" --network "$NET" \
  -v "$HERE/squid.conf:/etc/squid/squid.conf:ro" \
  --tmpfs /var/log/squid:uid=13,gid=13 --tmpfs /var/spool/squid:uid=13,gid=13 \
  "$SQUID_IMAGE" >/dev/null
for _ in $(seq 1 30); do
  if docker exec "$PROXY" bash -c 'exec 3<>/dev/tcp/127.0.0.1/3129' 2>/dev/null; then break; fi
  sleep 1
done

# The proxy's answer to CONNECT: 200 when the tunnel opened, 403 when refused.
connect_status() {
  local port="$1" target="$2"
  docker run --rm --network "$NET" "$CLIENT_IMAGE" -s -o /dev/null -w '%{http_connect}' \
    --max-time 20 --proxy "http://$PROXY:$port" "https://$target/" 2>/dev/null || true
}

fail=0
check() {
  local what="$1" got="$2" want="$3"
  if [ "$got" = "$want" ]; then
    echo "ok    $what ($got)"
  else
    echo "FAIL  $what: proxy answered $got, expected $want"
    fail=1
  fi
}

check "MCP port allows CONNECT $HOST:443" "$(connect_status 3129 "$HOST")" "200"
check "MCP port refuses CONNECT 10.0.0.1:443" "$(connect_status 3129 10.0.0.1)" "403"
check "MCP port refuses CONNECT 169.254.169.254:443" "$(connect_status 3129 169.254.169.254)" "403"
check "fixed port still refuses CONNECT $HOST:443" "$(connect_status 3128 "$HOST")" "403"
exit "$fail"
