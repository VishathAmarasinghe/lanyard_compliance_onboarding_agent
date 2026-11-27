"""Replay dead-lettered messages (review addition R04-4).

    python -m py_common.dlq replay case.files_ready [--limit 10] [--role admin]

Moves messages from `<queue>.dlq` back to `<queue>`, one at a time with publisher confirms,
logging each message ID. The failure headers and the retry count are cleared, so a replayed
message gets the full retry chain again. Fix the cause first: a message that fails the same way
lands in the dead-letter queue again.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from aio_pika import DeliveryMode, Message
from aio_pika.abc import HeadersType

from py_common.log import configure_logging
from py_common.messaging.connection import connect
from py_common.messaging.topology import (
    ATTEMPT_HEADER,
    FAILED_CONSUMER_HEADER,
    FAILED_QUEUE_HEADER,
    FAILURE_CLASS_HEADER,
    FAILURE_REASON_HEADER,
    dead_letter_queue,
)

log = logging.getLogger(__name__)

_CLEARED = {
    ATTEMPT_HEADER,
    FAILURE_REASON_HEADER,
    FAILURE_CLASS_HEADER,
    FAILED_QUEUE_HEADER,
    FAILED_CONSUMER_HEADER,
}


def _fresh_headers(headers: HeadersType | None) -> HeadersType:
    """Headers without our failure markers or the broker's x-death bookkeeping."""
    return {
        key: value
        for key, value in (headers or {}).items()
        if key not in _CLEARED and not key.startswith(("x-death", "x-first-death", "x-last-death"))
    }


async def replay(url: str, queue: str, *, limit: int | None = None) -> int:
    """Move up to `limit` messages (all by default) from `<queue>.dlq` to `<queue>`."""
    connection = await connect(url, name="lanyard-dlq-replay")
    moved = 0
    try:
        channel = await connection.channel(publisher_confirms=True)
        dlq = await channel.get_queue(dead_letter_queue(queue), ensure=False)
        while limit is None or moved < limit:
            message = await dlq.get(no_ack=False, fail=False)
            if message is None:
                break
            await channel.default_exchange.publish(
                Message(
                    body=message.body,
                    headers=_fresh_headers(message.headers),
                    content_type=message.content_type,
                    delivery_mode=DeliveryMode.PERSISTENT,
                    message_id=message.message_id,
                    type=message.type,
                    timestamp=message.timestamp,
                    app_id=message.app_id,
                ),
                routing_key=queue,
            )
            await message.ack()
            moved += 1
            log.info("replayed message", extra={"message_id": message.message_id, "queue": queue})
    finally:
        await connection.close()
    return moved


def main(argv: list[str] | None = None) -> int:
    from py_common.settings import rabbitmq_url

    parser = argparse.ArgumentParser(prog="python -m py_common.dlq")
    commands = parser.add_subparsers(dest="command", required=True)
    replay_cmd = commands.add_parser("replay", help="move <queue>.dlq messages back to <queue>")
    replay_cmd.add_argument("queue", help="the work queue, for example case.files_ready")
    replay_cmd.add_argument("--limit", type=int, default=None, help="at most this many")
    replay_cmd.add_argument("--role", default="admin", help="broker user role (default: admin)")
    args = parser.parse_args(argv)

    configure_logging("dlq-replay")
    if args.queue.endswith(".dlq"):
        parser.error("name the work queue, not its .dlq")
    moved = asyncio.run(replay(rabbitmq_url(args.role), args.queue, limit=args.limit))
    print(f"replayed {moved} message(s) from {dead_letter_queue(args.queue)} to {args.queue}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
