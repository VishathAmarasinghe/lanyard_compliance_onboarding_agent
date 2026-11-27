"""The transactional outbox (architecture section 17, REVIEW C11).

`write_outbox` adds a message to the outbox in the caller's transaction, so it is sent if and
only if the change commits. The relay (`python -m py_common.outbox`, the `lanyard-relay`
command) publishes pending rows from every producer and marks them sent.
"""

from py_common.outbox.writer import write_outbox

__all__ = ["write_outbox"]
