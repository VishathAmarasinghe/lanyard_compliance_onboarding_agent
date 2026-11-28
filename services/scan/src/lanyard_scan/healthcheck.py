"""Container health check: `python -m lanyard_scan.healthcheck` exits 0 while the loop is alive."""

from __future__ import annotations

import sys

from lanyard_scan.heartbeat import heartbeat_is_fresh

if __name__ == "__main__":
    sys.exit(0 if heartbeat_is_fresh() else 1)
