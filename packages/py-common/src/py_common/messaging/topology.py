"""Names and limits shared with deploy/rabbitmq/generate_definitions.py (architecture §17).

The topology is owned by the definitions file; services never declare queues or exchanges.
`tests/test_common_messaging.py` checks these constants against the generator.
"""

from __future__ import annotations

EXCHANGE = "lanyard"
"""Topic exchange; every work queue is bound with its own name as the routing key."""

RETRY_LIMIT = 3
"""Retry queues per work queue (`<queue>.retry.1` to `.3`); then the message is dead-lettered."""

ATTEMPT_HEADER = "x-lanyard-attempt"
FAILURE_REASON_HEADER = "x-lanyard-failure-reason"
FAILURE_CLASS_HEADER = "x-lanyard-failure-class"
FAILED_QUEUE_HEADER = "x-lanyard-queue"
FAILED_CONSUMER_HEADER = "x-lanyard-consumer"


def retry_queue(queue: str, attempt: int) -> str:
    """The delay queue for a retry attempt (1-based)."""
    if not 1 <= attempt <= RETRY_LIMIT:
        raise ValueError(f"retry attempt must be 1 to {RETRY_LIMIT}")
    return f"{queue}.retry.{attempt}"


def dead_letter_queue(queue: str) -> str:
    return f"{queue}.dlq"
