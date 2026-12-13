"""The consumer base every worker uses (architecture section 17, review addition R04-2).

For each delivery:

1. Parse the envelope. A body that is not a valid envelope is poison: dead-lettered at once.
2. Open a transaction for the envelope's tenant and record the message ID in `inbox`. If it is
   already there, the message was handled before: acknowledge it and do nothing else.
3. Run the handler in the same transaction, then commit, then acknowledge. A message is never
   acknowledged before its effects are committed.
4. On failure, roll back. A permanent failure (validation, constraint violation,
   `PermanentError`) goes straight to `<queue>.dlq`; any other failure goes to
   `<queue>.retry.<n>`, whose TTL sends it back after a growing delay. After the last retry it
   goes to the dead-letter queue. Dead-lettered messages carry the reason in headers.
   `DependencyUnavailable` (a dependency is down) holds the message instead: round the longest
   delay queue, uncounted, until its hold time after the event has passed (ADR-0044).

A handler raises `StaleMessage` to drop an out-of-date event (for example one whose
`expected_case_version` has passed): it is recorded as handled and changes nothing else.

`StatelessConsumer` settles messages the same way for a worker with no database (the scan
worker, architecture section 7). Without an inbox, its handler's effects must be idempotent on
their own: deterministic object keys and message IDs, so a redelivery repeats the same writes.
"""

from __future__ import annotations

import abc
import enum
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from aio_pika import DeliveryMode, Message
from aio_pika.abc import AbstractChannel, AbstractIncomingMessage, AbstractQueue, HeadersType
from lanyard_contracts.events import AnyEnvelope, parse_envelope
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from py_common.db import Database
from py_common.log import log_context
from py_common.masking import mask
from py_common.messaging.errors import DependencyUnavailable, StaleMessage, is_permanent
from py_common.messaging.topology import (
    ATTEMPT_HEADER,
    FAILED_CONSUMER_HEADER,
    FAILED_QUEUE_HEADER,
    FAILURE_CLASS_HEADER,
    FAILURE_REASON_HEADER,
    RETRY_LIMIT,
    dead_letter_queue,
    retry_queue,
)
from py_common.telemetry import continue_trace, start_span
from py_common.telemetry import metrics as m
from py_common.telemetry.genai import langfuse_hop
from py_common.telemetry.io import set_error, set_io

log = logging.getLogger(__name__)

_RECORD_INBOX = text(
    "INSERT INTO inbox (tenant_id, consumer, message_id) VALUES (:tenant, :consumer, :message) "
    "ON CONFLICT DO NOTHING RETURNING message_id"
)


class Outcome(enum.StrEnum):
    """What happened to one delivery."""

    HANDLED = "handled"
    DUPLICATE = "duplicate"
    STALE = "stale"
    RETRIED = "retried"
    DEAD_LETTERED = "dead_lettered"
    DEFERRED = "deferred"
    HELD = "held"


def gives_up(
    error: BaseException,
    attempt: int,
    occurred_at: datetime | None = None,
    *,
    retry_limit: int = RETRY_LIMIT,
) -> bool:
    """True when this failure dead-letters the message: no retry and no hold follows it.

    A handler uses it to leave a clean final state (for example, mark its work failed) only
    when nothing will run it again.
    """
    held = (
        isinstance(error, DependencyUnavailable)
        and occurred_at is not None
        and (datetime.now(UTC) - occurred_at).total_seconds() < error.hold_s
    )
    return not held and (is_permanent(error) or attempt >= retry_limit)


@dataclass(frozen=True)
class MessageContext:
    """What a handler gets: the envelope and the open, tenant-scoped transaction."""

    envelope: AnyEnvelope
    connection: AsyncConnection
    attempt: int
    queue: str

    @property
    def expected_case_version(self) -> int | None:
        """The case version the sender expected; compare it to drop stale events (SPEC-09)."""
        return self.envelope.expected_case_version


Handler = Callable[[MessageContext], Awaitable[None]]


@dataclass(frozen=True)
class StatelessContext:
    """What a handler without a database gets: the envelope and the delivery attempt."""

    envelope: AnyEnvelope
    attempt: int
    queue: str


StatelessHandler = Callable[[StatelessContext], Awaitable[None]]


def attempt_of(headers: object) -> int:
    """How many times the message was retried already (0 on first delivery)."""
    if isinstance(headers, dict):
        value = headers.get(ATTEMPT_HEADER, 0)
        if isinstance(value, int) and value >= 0:
            return value
    return 0


def _reason(error: BaseException) -> str:
    return mask(f"{type(error).__name__}: {error}")[:500]


class BaseConsumer(abc.ABC):
    """Consumes one queue: parse, handle, then acknowledge, retry or dead-letter."""

    def __init__(
        self,
        *,
        name: str,
        queue: str,
        channel: AbstractChannel,
        retry_limit: int = RETRY_LIMIT,
    ) -> None:
        self.name = name
        self.queue_name = queue
        self._channel = channel
        self._retry_limit = retry_limit
        self._queue: AbstractQueue | None = None
        self._tag: str | None = None

    @abc.abstractmethod
    async def _handle(self, envelope: AnyEnvelope, attempt: int) -> Outcome:
        """Apply the message's effects; raise to retry or dead-letter it."""

    async def start(self, *, prefetch: int = 1) -> None:
        """Start consuming. The queue must exist; services never declare topology."""
        await self._channel.set_qos(prefetch_count=prefetch)
        self._queue = await self._channel.get_queue(self.queue_name, ensure=False)
        self._tag = await self._queue.consume(self._on_message)

    async def stop(self) -> None:
        if self._queue is not None and self._tag is not None:
            await self._queue.cancel(self._tag)
            self._tag = None

    async def _on_message(self, message: AbstractIncomingMessage) -> None:
        try:
            await self.process(message)
        except Exception:
            # Even the failure path failed (for example the broker went away mid-retry).
            # Put the message back; the broker's delivery limit stops an endless loop.
            log.exception("consumer could not settle a message; requeued", extra=self._where())
            await message.nack(requeue=True)

    async def process(self, message: AbstractIncomingMessage) -> Outcome:
        """Handle one delivery and settle it (ack, retry or dead-letter)."""
        attempt = attempt_of(message.headers)
        try:
            envelope = parse_envelope(message.body)
        except ValidationError as error:
            with log_context(message_id=message.message_id, **self._where()):
                await self._dead_letter(message, error, attempt)
            self._count(Outcome.DEAD_LETTERED)
            return Outcome.DEAD_LETTERED
        wait = (datetime.now(UTC) - envelope.occurred_at).total_seconds()
        m.message_wait.record(max(wait, 0.0), {"queue": self.queue_name})

        with (
            log_context(
                message_id=str(envelope.message_id),
                event_type=envelope.type.value,
                tenant_id=envelope.tenant_id,
                case_id=envelope.case_id,
                attempt=attempt,
                **self._where(),
            ),
            continue_trace(envelope.traceparent),
            # One span per delivery, a child of the producer's span: the hop shows in the trace.
            start_span(
                f"{self.queue_name} process",
                {
                    "messaging.system": "rabbitmq",
                    "messaging.operation.type": "process",
                    "messaging.destination.name": self.queue_name,
                    "messaging.message.id": str(envelope.message_id),
                    "lanyard.event_type": envelope.type.value,
                    "lanyard.case_id": envelope.case_id,
                    "lanyard.attempt": attempt,
                    # A delivery with no producer trace (a timer) starts the trace: name it.
                    **langfuse_hop(
                        trace_name=None if envelope.traceparent else envelope.type.value,
                        case_id=envelope.case_id,
                    ),
                },
                kind=SpanKind.CONSUMER,
                tracer_name="lanyard.messaging",
            ),
        ):
            hop = trace.get_current_span()
            # The message this worker received (masked), as the hop's input in Langfuse.
            set_io(
                hop,
                input={
                    "event": envelope.type.value,
                    "case_id": envelope.case_id,
                    "attempt": attempt,
                    "payload": _payload_of(envelope),
                },
            )
            try:
                outcome = await self._handle(envelope, attempt)
            except Exception as error:
                span = trace.get_current_span()
                span.record_exception(error)
                span.set_status(Status(StatusCode.ERROR, type(error).__name__))
                set_error(span, error)
                outcome = await self._fail(message, error, attempt, envelope.occurred_at)
                self._count(outcome)
                return outcome
            await message.ack()
            set_io(hop, output={"outcome": outcome.value})
            log.info("message %s", outcome.value)
            self._count(outcome)
            return outcome

    def _count(self, outcome: Outcome) -> None:
        m.messages.add(1, {"queue": self.queue_name, "outcome": outcome.value})

    async def _fail(
        self,
        message: AbstractIncomingMessage,
        error: Exception,
        attempt: int,
        occurred_at: datetime | None = None,
    ) -> Outcome:
        if isinstance(error, DependencyUnavailable) and occurred_at is not None:
            waited = (datetime.now(UTC) - occurred_at).total_seconds()
            if waited < error.hold_s:
                await self.defer(message, delay_attempt=RETRY_LIMIT)
                log.warning(
                    "dependency unavailable; message held (%.0f of %.0f seconds): %s",
                    waited,
                    error.hold_s,
                    mask(str(error)),
                )
                return Outcome.HELD
        if gives_up(error, attempt, retry_limit=self._retry_limit):
            await self._dead_letter(message, error, attempt)
            return Outcome.DEAD_LETTERED
        next_attempt = attempt + 1
        headers: HeadersType = dict(message.headers or {})
        headers[ATTEMPT_HEADER] = next_attempt
        headers[FAILURE_CLASS_HEADER] = type(error).__name__
        await self._channel.default_exchange.publish(
            self._copy(message, headers), routing_key=retry_queue(self.queue_name, next_attempt)
        )
        await message.ack()
        log.warning(
            "message failed; retry %d of %d",
            next_attempt,
            self._retry_limit,
            exc_info=error,
        )
        return Outcome.RETRIED

    async def _dead_letter(
        self, message: AbstractIncomingMessage, error: Exception, attempt: int
    ) -> None:
        headers: HeadersType = dict(message.headers or {})
        headers.update(
            {
                ATTEMPT_HEADER: attempt,
                FAILURE_REASON_HEADER: _reason(error),
                FAILURE_CLASS_HEADER: type(error).__name__,
                FAILED_QUEUE_HEADER: self.queue_name,
                FAILED_CONSUMER_HEADER: self.name,
            }
        )
        try:
            await self._channel.default_exchange.publish(
                self._copy(message, headers), routing_key=dead_letter_queue(self.queue_name)
            )
        except Exception:
            # Fall back to the broker's own dead-lettering (no reason headers, but not lost).
            await message.reject(requeue=False)
            raise
        await message.ack()
        log.error("message dead-lettered after %d retries", attempt, exc_info=error)

    async def defer(self, message: AbstractIncomingMessage, *, delay_attempt: int = 1) -> Outcome:
        """Not now: send the message round a delay queue (the first by default) without counting
        a failure (back-pressure, for example a per-client concurrency cap, or a dependency
        outage), then acknowledge it."""
        headers: HeadersType = dict(message.headers or {})
        await self._channel.default_exchange.publish(
            self._copy(message, headers),
            routing_key=retry_queue(self.queue_name, delay_attempt),
        )
        await message.ack()
        return Outcome.DEFERRED

    @staticmethod
    def _copy(message: AbstractIncomingMessage, headers: HeadersType) -> Message:
        return Message(
            body=message.body,
            headers=headers,
            content_type=message.content_type,
            delivery_mode=DeliveryMode.PERSISTENT,
            message_id=message.message_id,
            type=message.type,
            timestamp=message.timestamp,
            app_id=message.app_id,
        )

    def _where(self) -> dict[str, str]:
        return {"consumer": self.name, "queue": self.queue_name}


class Consumer(BaseConsumer):
    """Consumes one queue with exactly-once effects through the inbox table."""

    def __init__(
        self,
        *,
        name: str,
        queue: str,
        handler: Handler,
        db: Database,
        channel: AbstractChannel,
        retry_limit: int = RETRY_LIMIT,
    ) -> None:
        super().__init__(name=name, queue=queue, channel=channel, retry_limit=retry_limit)
        self._handler = handler
        self._db = db

    async def _handle(self, envelope: AnyEnvelope, attempt: int) -> Outcome:
        async with self._db.transaction(envelope.tenant_id) as connection:
            recorded = await connection.execute(
                _RECORD_INBOX,
                {
                    "tenant": envelope.tenant_id,
                    "consumer": self.name,
                    "message": envelope.message_id,
                },
            )
            if recorded.first() is None:
                return Outcome.DUPLICATE
            context = MessageContext(envelope, connection, attempt, self.queue_name)
            # A savepoint, so a handler that writes and then finds the event stale leaves
            # nothing behind except the inbox row.
            try:
                async with connection.begin_nested():
                    await self._handler(context)
            except StaleMessage as stale:
                log.info("message dropped as stale: %s", stale)
                return Outcome.STALE
            return Outcome.HANDLED


class StatelessConsumer(BaseConsumer):
    """Consumes one queue for a worker with no database; effects must be idempotent."""

    def __init__(
        self,
        *,
        name: str,
        queue: str,
        handler: StatelessHandler,
        channel: AbstractChannel,
        retry_limit: int = RETRY_LIMIT,
    ) -> None:
        super().__init__(name=name, queue=queue, channel=channel, retry_limit=retry_limit)
        self._handler = handler

    async def _handle(self, envelope: AnyEnvelope, attempt: int) -> Outcome:
        try:
            await self._handler(StatelessContext(envelope, attempt, self.queue_name))
        except StaleMessage as stale:
            log.info("message dropped as stale: %s", stale)
            return Outcome.STALE
        return Outcome.HANDLED


def _payload_of(envelope: Any) -> Any:
    payload = getattr(envelope, "payload", None)
    dump = getattr(payload, "model_dump", None)
    return dump(mode="json") if callable(dump) else payload
