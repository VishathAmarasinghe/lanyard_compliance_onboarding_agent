"""Container health check for the action runner: its event loop is alive (standard library
only, so it answers well inside its timeout)."""

from __future__ import annotations

import sys

from lanyard_workflow import heartbeat

if __name__ == "__main__":
    sys.exit(0 if heartbeat.is_fresh(heartbeat.ACTIONS) else 1)
