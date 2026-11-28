"""Container health check: exits 0 while the worker's event loop is alive.

Standard library only: importing the worker (Docling, the search stack) takes longer than the
check's timeout. The path matches `HEARTBEAT_FILE` in `lanyard_ingestion.__main__`.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

HEARTBEAT_FILE = Path("/tmp/lanyard-ingestion-heartbeat")  # noqa: S108 - tmpfs in the container


def heartbeat_is_fresh(max_age_s: float = 60.0) -> bool:
    try:
        return time.time() - HEARTBEAT_FILE.stat().st_mtime < max_age_s
    except FileNotFoundError:
        return False


if __name__ == "__main__":
    sys.exit(0 if heartbeat_is_fresh() else 1)
