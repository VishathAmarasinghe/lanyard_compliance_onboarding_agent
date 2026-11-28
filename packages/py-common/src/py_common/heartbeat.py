"""Heartbeat files for the container health checks: standard library only, so a health check
answers in milliseconds instead of importing the process (SQLAlchemy, the OpenTelemetry SDK,
the Langfuse SDK) every 15 seconds, which costs seconds of CPU and can exceed the 5-second
timeout.

    python -m py_common.heartbeat relay              # exit 0 while the outbox relay runs
    python -m py_common.heartbeat prompt-watchdog    # exit 0 while the watchdog runs
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

RELAY = Path("/tmp/lanyard-relay-heartbeat")  # noqa: S108 - tmpfs in the container
PROMPT_WATCHDOG = Path("/tmp/lanyard-prompt-watchdog-heartbeat")  # noqa: S108

# The file and how old it may be: the relay touches it every pass, the watchdog every minute.
CHECKS: dict[str, tuple[Path, float]] = {
    "relay": (RELAY, 60.0),
    "prompt-watchdog": (PROMPT_WATCHDOG, 180.0),
}


def is_fresh(path: Path, max_age_s: float) -> bool:
    try:
        return time.time() - path.stat().st_mtime < max_age_s
    except FileNotFoundError:
        return False


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in CHECKS:
        print(f"usage: python -m py_common.heartbeat {{{','.join(CHECKS)}}}", file=sys.stderr)
        return 2
    path, max_age_s = CHECKS[argv[0]]
    return 0 if is_fresh(path, max_age_s) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
