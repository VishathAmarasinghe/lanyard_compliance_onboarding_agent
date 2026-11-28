"""The scan worker's heartbeat file: standard library only, so the container health check does
not import the worker (and the OpenTelemetry SDK) every 15 seconds."""

from __future__ import annotations

import time
from pathlib import Path

HEARTBEAT_FILE = Path("/tmp/lanyard-scan-heartbeat")  # noqa: S108 - tmpfs in the container


def heartbeat_is_fresh(max_age_s: float = 60.0) -> bool:
    """For the container health check: the process is alive and its loop is running."""
    try:
        return time.time() - HEARTBEAT_FILE.stat().st_mtime < max_age_s
    except FileNotFoundError:
        return False
