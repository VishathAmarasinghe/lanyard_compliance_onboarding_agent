"""Heartbeat files for the container health checks: standard library only, so a health check
answers in milliseconds instead of importing the worker (and its model and graph libraries)."""

from __future__ import annotations

import time
from pathlib import Path

WORKFLOW = Path("/tmp/lanyard-workflow-heartbeat")  # noqa: S108 - tmpfs in the container
ACTIONS = Path("/tmp/lanyard-actions-heartbeat")  # noqa: S108
SCHEDULER = Path("/tmp/lanyard-scheduler-heartbeat")  # noqa: S108


def is_fresh(path: Path, max_age_s: float = 60.0) -> bool:
    try:
        return time.time() - path.stat().st_mtime < max_age_s
    except FileNotFoundError:
        return False
