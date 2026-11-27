"""Container health check: exits 0 while the worker's event loop is alive."""

from __future__ import annotations

import sys

from lanyard_ingestion.__main__ import heartbeat_is_fresh

if __name__ == "__main__":
    sys.exit(0 if heartbeat_is_fresh() else 1)
