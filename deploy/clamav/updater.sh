#!/bin/sh
# ClamAV signature updater (ADR-0044). Runs in its own container, the only ClamAV process with
# internet access; clamd scans with no egress and reloads new signatures itself (SelfCheck).
#
# Every CLAMAV_UPDATE_INTERVAL_S (7200: twelve checks a day, ClamAV's own default) it runs
# freshclam once. freshclam exits 0 both when it downloaded something and when ClamAV has
# published nothing newer, and non-zero when it could not ask. Only on 0 does this record the
# check, atomically, in the status file the scan worker reads (read-only):
#   {"checked_at": "<UTC ISO time>", "daily_version": <loaded daily version or null>}
# A failed check leaves the old record, so its age shows how long the updater has been silent.
# After a failure it tries again sooner (CLAMAV_RETRY_INTERVAL_S); freshclam itself honours
# ClamAV's cool-down if the mirror asks clients to back off.
set -u

DB=/var/lib/clamav
STATUS_DIR=${CLAMAV_STATUS_DIR:-/var/lib/clamav-status}
STATUS="$STATUS_DIR/status.json"
INTERVAL=${CLAMAV_UPDATE_INTERVAL_S:-7200}
RETRY=${CLAMAV_RETRY_INTERVAL_S:-900}
CONF=/tmp/freshclam.conf

mkdir -p "$STATUS_DIR" /run/lock
chown -R clamav:clamav "$DB"
# Log to stdout, and do not try to notify clamd: it is in another container and reloads alone.
grep -v -E '^(UpdateLogFile|NotifyClamd|LogFileMaxSize|HTTPProxy)' /etc/clamav/freshclam.conf > "$CONF"
# On the VM the updater has no direct route out: it goes through the allow-listing egress proxy
# (SPEC-25 R25-2). Locally these are unset and freshclam connects directly.
if [ -n "${CLAMAV_HTTP_PROXY_HOST:-}" ]; then
  printf 'HTTPProxyServer %s\nHTTPProxyPort %s\n' \
    "$CLAMAV_HTTP_PROXY_HOST" "${CLAMAV_HTTP_PROXY_PORT:-3128}" >> "$CONF"
fi

daily_version() {
  for file in "$DB/daily.cld" "$DB/daily.cvd"; do
    if [ -f "$file" ]; then
      sigtool --info "$file" 2>/dev/null | sed -n 's/^Version: *\([0-9][0-9]*\).*/\1/p' && return
    fi
  done
}

while :; do
  if freshclam --config-file="$CONF" --datadir="$DB" --foreground --stdout; then
    version=$(daily_version)
    printf '{"checked_at": "%s", "daily_version": %s}\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${version:-null}" > "$STATUS.tmp"
    mv "$STATUS.tmp" "$STATUS"
    echo "updater: check recorded (daily ${version:-unknown}); next in ${INTERVAL}s"
    sleep "$INTERVAL"
  else
    echo "updater: freshclam failed (exit $?); the last record stands; retry in ${RETRY}s"
    sleep "$RETRY"
  fi
done
