"""Generate deploy/rabbitmq/definitions.json from one readable list of queues.

Run after changing a queue:  uv run python deploy/rabbitmq/generate_definitions.py
Check for drift (no write):  uv run python deploy/rabbitmq/generate_definitions.py --check

Topology (architecture section 17):
- `lanyard` topic exchange; each work queue is bound with its own name as the routing key.
  Messages nobody is bound for (for example `scan.passed`) go to the `unrouted` queue through
  the exchange's alternate exchange, so a publish is never silently dropped.
- Retries: a consumer that fails publishes the message to `<queue>.retry.<n>` through the
  default exchange and acknowledges the original. Each retry queue holds the message for its TTL,
  then dead-letters it back to `<queue>`.
- After the last retry the consumer rejects the message; `<queue>` dead-letters it to
  `lanyard.dlx`, which routes it to `<queue>.dlq`. Any message there raises an alert (SPEC-21).
- Every queue is a durable quorum queue; dead-lettering is at-least-once.
- `rpc.*` request queues have a short TTL and no retries or dead letters (ADR-0040).
- A queue whose job can outlast RabbitMQ's 30-minute delivery acknowledgement timeout gets a
  longer one through a `consumer-timeout` policy (quorum queues only), not a queue argument:
  changing an existing queue's arguments fails the import, a policy applies in place.
- Users and passwords are not in this file. The init job creates them from the environment.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

VHOST = "lanyard"
EXCHANGE = "lanyard"
DLX = "lanyard.dlx"
UNROUTED_EXCHANGE = "lanyard.unrouted"
UNROUTED_QUEUE = "unrouted"

# Consumer queues from architecture section 17. Lanes are separate queues, not priorities (ADR-007).
WORK_QUEUES: tuple[str, ...] = (
    "scan.requested",
    "case.files_ready",
    "case.urgent",
    "case.normal",
    "case.bulk",
    "case.review_decided",
    "case.signoff_decided",
    "case.timer_fired",
    "action.requested",
    "ingest.requested",
    "knowledge.chat.requested",
    "case.chat.requested",
    "rules.draft.requested",
    "mcp.review.requested",
)

# Request and reply queues (ADR-0040): the API asks a worker a question and waits a few seconds
# for the answer on RabbitMQ's direct reply-to. A request is never retried or dead-lettered; one
# nobody took within the TTL is dropped (the API has already answered with a timeout).
RPC_QUEUES: tuple[str, ...] = (
    "rpc.knowledge",
    "rpc.mcp.discover",
    "rpc.mcp.oauth",
    "rpc.people",
    "rpc.actions.test",
)
RPC_TTL_MS = 15_000

# Growing retry delays, in milliseconds: 5 seconds, 30 seconds, 2 minutes.
RETRY_DELAYS_MS: tuple[int, ...] = (5_000, 30_000, 120_000)

# Broker-side safety net for poison messages; the consumer's own retry chain normally ends first.
DELIVERY_LIMIT = 10

# Queues whose one message can take longer than the broker's default 30 minutes to acknowledge.
# Ingestion reads a long PDF on the shared CPU: 65 pages took 20 minutes in the 2026-12-13 dry
# run. Past the timeout RabbitMQ cancels the consumer and redelivers, so the job starts over.
CONSUMER_TIMEOUTS_MS: dict[str, int] = {"ingest.requested": 90 * 60_000}

OUTPUT = Path(__file__).with_name("definitions.json")


def _quorum(arguments: dict[str, Any]) -> dict[str, Any]:
    return {"x-queue-type": "quorum", **arguments}


def _queue(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "vhost": VHOST,
        "durable": True,
        "auto_delete": False,
        "arguments": _quorum(arguments),
    }


def _binding(source: str, destination: str, routing_key: str) -> dict[str, Any]:
    return {
        "source": source,
        "vhost": VHOST,
        "destination": destination,
        "destination_type": "queue",
        "routing_key": routing_key,
        "arguments": {},
    }


def build() -> dict[str, Any]:
    queues: list[dict[str, Any]] = []
    bindings: list[dict[str, Any]] = []

    for name in WORK_QUEUES:
        queues.append(
            _queue(
                name,
                {
                    "x-dead-letter-exchange": DLX,
                    "x-dead-letter-routing-key": name,
                    "x-dead-letter-strategy": "at-least-once",
                    "x-overflow": "reject-publish",
                    "x-delivery-limit": DELIVERY_LIMIT,
                },
            )
        )
        bindings.append(_binding(EXCHANGE, name, name))

        for attempt, delay_ms in enumerate(RETRY_DELAYS_MS, start=1):
            queues.append(
                _queue(
                    f"{name}.retry.{attempt}",
                    {
                        "x-message-ttl": delay_ms,
                        "x-dead-letter-exchange": "",
                        "x-dead-letter-routing-key": name,
                        "x-dead-letter-strategy": "at-least-once",
                        "x-overflow": "reject-publish",
                    },
                )
            )

        queues.append(_queue(f"{name}.dlq", {}))
        bindings.append(_binding(DLX, f"{name}.dlq", name))

    for name in RPC_QUEUES:
        queues.append(
            _queue(
                name,
                {
                    "x-message-ttl": RPC_TTL_MS,
                    "x-overflow": "reject-publish",
                    "x-max-length": 1_000,
                },
            )
        )
        bindings.append(_binding(EXCHANGE, name, name))

    queues.append(_queue(UNROUTED_QUEUE, {"x-max-length": 10_000, "x-overflow": "drop-head"}))
    bindings.append(_binding(UNROUTED_EXCHANGE, UNROUTED_QUEUE, ""))

    exchanges = [
        {
            "name": EXCHANGE,
            "vhost": VHOST,
            "type": "topic",
            "durable": True,
            "auto_delete": False,
            "internal": False,
            "arguments": {"alternate-exchange": UNROUTED_EXCHANGE},
        },
        {
            "name": DLX,
            "vhost": VHOST,
            "type": "direct",
            "durable": True,
            "auto_delete": False,
            "internal": False,
            "arguments": {},
        },
        {
            "name": UNROUTED_EXCHANGE,
            "vhost": VHOST,
            "type": "fanout",
            "durable": True,
            "auto_delete": False,
            "internal": False,
            "arguments": {},
        },
    ]

    policies = [
        {
            "vhost": VHOST,
            "name": f"consumer-timeout.{name}",
            "pattern": "^" + name.replace(".", "\\.") + "$",
            "apply-to": "quorum_queues",
            "definition": {"consumer-timeout": timeout_ms},
            "priority": 0,
        }
        for name, timeout_ms in CONSUMER_TIMEOUTS_MS.items()
    ]

    return {
        "vhosts": [{"name": VHOST, "metadata": {"default_queue_type": "quorum"}}],
        "exchanges": exchanges,
        "queues": queues,
        "bindings": bindings,
        "policies": policies,
    }


def render() -> str:
    return json.dumps(build(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if definitions.json is stale")
    args = parser.parse_args()

    content = render()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text() != content:
            print(f"{OUTPUT} is out of date; run generate_definitions.py", file=sys.stderr)
            return 1
        print(f"{OUTPUT.name} is up to date")
        return 0

    OUTPUT.write_text(content)
    print(f"wrote {OUTPUT} ({len(build()['queues'])} queues)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
