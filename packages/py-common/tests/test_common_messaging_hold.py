"""Holding a message while a dependency is down (ADR-0044): round the longest delay queue,
uncounted, until the hold time after the event has passed; then the usual retries."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from lanyard_contracts.events import AnyEnvelope, FilesReady, build_envelope
from py_common.messaging.consumer import Outcome, StatelessConsumer, StatelessContext, gives_up
from py_common.messaging.errors import DependencyUnavailable, PermanentError
from py_common.messaging.topology import ATTEMPT_HEADER, RETRY_LIMIT, retry_queue

QUEUE = "scan.requested"


class FakeExchange:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, message: Any, *, routing_key: str) -> None:
        self.published.append((routing_key, dict(message.headers or {})))


class FakeChannel:
    def __init__(self) -> None:
        self.default_exchange = FakeExchange()


class FakeMessage:
    def __init__(self, envelope: AnyEnvelope, attempt: int = 0) -> None:
        self.body = envelope.model_dump_json().encode()
        self.headers: dict[str, Any] = {ATTEMPT_HEADER: attempt} if attempt else {}
        self.content_type = "application/json"
        self.message_id = str(envelope.message_id)
        self.type = envelope.type.value
        self.timestamp = None
        self.app_id = None
        self.acked = False

    async def ack(self) -> None:
        self.acked = True


def _envelope(age: timedelta) -> AnyEnvelope:
    return build_envelope(
        FilesReady(upload_id=uuid.uuid4()),
        tenant_id="talentbridge",
        idempotency_key=f"upload-{uuid.uuid4()}",
        occurred_at=datetime.now(UTC) - age,
    )


def _consumer(error: Exception) -> tuple[StatelessConsumer, FakeChannel]:
    async def handler(_: StatelessContext) -> None:
        raise error

    channel = FakeChannel()
    consumer = StatelessConsumer(
        name="scan-worker",
        queue=QUEUE,
        handler=handler,
        channel=channel,  # type: ignore[arg-type]
    )
    return consumer, channel


async def test_a_message_is_held_while_its_dependency_is_down() -> None:
    consumer, channel = _consumer(DependencyUnavailable("clamd down", hold_s=3600))
    message = FakeMessage(_envelope(timedelta(minutes=5)), attempt=2)
    assert await consumer.process(message) is Outcome.HELD  # type: ignore[arg-type]
    ((routing_key, headers),) = channel.default_exchange.published
    assert routing_key == retry_queue(QUEUE, RETRY_LIMIT), "the longest delay, not a hot loop"
    assert headers[ATTEMPT_HEADER] == 2, "holding never counts a failed attempt"
    assert message.acked


async def test_after_the_hold_the_usual_retries_and_dead_letter_apply() -> None:
    consumer, channel = _consumer(DependencyUnavailable("clamd down", hold_s=3600))
    retried = FakeMessage(_envelope(timedelta(hours=2)))
    assert await consumer.process(retried) is Outcome.RETRIED  # type: ignore[arg-type]
    assert channel.default_exchange.published[-1][0] == retry_queue(QUEUE, 1)

    last = FakeMessage(_envelope(timedelta(hours=2)), attempt=RETRY_LIMIT)
    assert await consumer.process(last) is Outcome.DEAD_LETTERED  # type: ignore[arg-type]
    assert channel.default_exchange.published[-1][0] == f"{QUEUE}.dlq"


async def test_a_hold_of_zero_is_an_ordinary_failure() -> None:
    consumer, channel = _consumer(DependencyUnavailable("clamd down", hold_s=0))
    message = FakeMessage(_envelope(timedelta(seconds=1)))
    assert await consumer.process(message) is Outcome.RETRIED  # type: ignore[arg-type]
    assert channel.default_exchange.published[-1][0] == retry_queue(QUEUE, 1)


async def test_other_errors_are_never_held() -> None:
    consumer, channel = _consumer(RuntimeError("boom"))
    message = FakeMessage(_envelope(timedelta(seconds=1)))
    assert await consumer.process(message) is Outcome.RETRIED  # type: ignore[arg-type]
    assert channel.default_exchange.published[-1][0] == retry_queue(QUEUE, 1)


def test_gives_up_matches_what_the_consumer_does_with_the_failure() -> None:
    """A handler asks this before leaving a final state (SPEC-12: ingestion marks its versions
    failed only when no retry follows)."""
    now = datetime.now(UTC)
    assert not gives_up(RuntimeError("x"), 0, now), "a retry follows"
    assert gives_up(RuntimeError("x"), RETRY_LIMIT, now), "the last retry failed"
    assert gives_up(PermanentError("bad"), 0, now), "a permanent error is never retried"
    held = DependencyUnavailable("valkey", hold_s=600)
    assert not gives_up(held, RETRY_LIMIT, now), "still inside its hold: deferred, not dropped"
    long_ago = now - timedelta(seconds=601)
    assert gives_up(held, RETRY_LIMIT, long_ago), "past its hold, the usual limit applies"
