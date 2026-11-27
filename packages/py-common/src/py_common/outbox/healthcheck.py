"""Container health check: `python -m py_common.outbox.healthcheck` exits 0 while the relay runs."""

import sys

from py_common.outbox.relay import heartbeat_is_fresh

sys.exit(0 if heartbeat_is_fresh() else 1)
