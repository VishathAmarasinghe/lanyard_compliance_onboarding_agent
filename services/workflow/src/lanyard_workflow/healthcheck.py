"""Container health check: exits 0 while the worker loop is alive.

The scheduler (`WORKFLOW_ROLE=scheduler`, the `lanyard-scheduler` command) has its own loop and
heartbeat file; every other role uses the workflow worker's. Standard library only: a health
check must answer well inside its timeout.
"""

from __future__ import annotations

import os
import sys

from lanyard_workflow import heartbeat


def main() -> int:
    scheduler = os.environ.get("WORKFLOW_ROLE") == "scheduler"
    return 0 if heartbeat.is_fresh(heartbeat.SCHEDULER if scheduler else heartbeat.WORKFLOW) else 1


if __name__ == "__main__":
    sys.exit(main())
