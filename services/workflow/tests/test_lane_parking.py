"""R14-6 at the consumer: a parked case waits on the longest delay queue, without using up its
retries, and any other failure keeps the normal retry path."""

from __future__ import annotations

from typing import Any

from lanyard_contracts.case import Lane
from lanyard_workflow.checking import CaseParked
from lanyard_workflow.lanes import LaneConsumer, MemorySemaphore
from py_common.messaging.consumer import Outcome


class FakeExchange:
    def __init__(self) -> None:
        self.published: list[tuple[Any, str]] = []

    async def publish(self, message: Any, routing_key: str) -> None:
        self.published.append((message, routing_key))


class FakeChannel:
    def __init__(self) -> None:
        self.default_exchange = FakeExchange()


class FakeMessage:
    def __init__(self, attempt: int = 0) -> None:
        self.headers: dict[str, Any] = {"x-lanyard-attempt": attempt}
        self.body = b"{}"
        self.content_type = "application/json"
        self.message_id = "m-1"
        self.type = "case.normal"
        self.timestamp = None
        self.app_id = None
        self.acked = False

    async def ack(self) -> None:
        self.acked = True


def consumer(channel: FakeChannel) -> LaneConsumer:
    return LaneConsumer(
        lane=Lane.NORMAL,
        handler=None,  # type: ignore[arg-type]
        db=None,  # type: ignore[arg-type]
        channel=channel,  # type: ignore[arg-type]
        semaphore=MemorySemaphore(),
        client_cap=2,
        lease_seconds=60,
    )


async def test_a_parked_case_waits_on_the_longest_delay_queue_keeping_its_attempts() -> None:
    channel = FakeChannel()
    message = FakeMessage(attempt=2)
    outcome = await consumer(channel)._fail(message, CaseParked("no model"), 2)  # type: ignore[arg-type]
    assert outcome is Outcome.DEFERRED and message.acked
    published, queue = channel.default_exchange.published[0]
    assert queue == "case.normal.retry.3"
    assert published.headers["x-lanyard-attempt"] == 2  # not counted as a failure


async def test_other_failures_keep_the_normal_retry_path() -> None:
    channel = FakeChannel()
    message = FakeMessage(attempt=0)
    outcome = await consumer(channel)._fail(message, RuntimeError("boom"), 0)  # type: ignore[arg-type]
    assert outcome is Outcome.RETRIED
    assert channel.default_exchange.published[0][1] == "case.normal.retry.1"


async def test_the_override_accepts_the_base_consumers_occurred_at() -> None:
    """The base consumer passes `occurred_at` (ADR-0044 holds); the lane override takes it."""
    from datetime import UTC, datetime

    channel = FakeChannel()
    message = FakeMessage(attempt=0)
    outcome = await consumer(channel)._fail(  # type: ignore[arg-type]
        message, RuntimeError("boom"), 0, datetime.now(UTC)
    )
    assert outcome is Outcome.RETRIED
