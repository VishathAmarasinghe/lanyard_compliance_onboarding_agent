"""Container health check, kept for compatibility: the image runs
`python -m py_common.heartbeat relay`, which does not import the relay."""

import sys

from py_common.heartbeat import main

sys.exit(main(["relay"]))
