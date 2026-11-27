"""Outbox, relay and consumer end to end on real Postgres and RabbitMQ (SPEC-04; needs Docker).

The broker runs the real topology from deploy/rabbitmq with 200 ms retry delays.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import pytest
from aio_pika import Message
from aio_pika.abc import AbstractIncomingMessage, AbstractRobustConnection
from lanyard_contracts.events import AnyEnvelope, FilesReady, build_envelope
from platform_testkit import MigratedDatabase
from py_common.db import Database
from py_common.dlq import replay
from py_common.messaging.connection import connect
from py_common.messaging.consumer import Consumer, MessageContext, Outcome
from py_common.messaging.errors import PermanentError, StaleMessage
from py_common.messaging.publisher import Publisher
from py_common.messaging.topology import (
    ATTEMPT_HEADER,
    FAILED_QUEUE_HEADER,
    FAILURE_CLASS_HEADER,
    FAILURE_REASON_HEADER,
    RETRY_LIMIT,
)
from py_common.outbox import write_outbox
from py_common.outbox.relay import OutboxRelay
from sqlalchemy import text

pytestmark = pytest.mark.integration

TENANT = "talentbridge"
QUEUE = "case.files_ready"


def _envelope(key: str | None = None) -> AnyEnvelope:
    return build_envelope(
        FilesReady(upload_id=uuid.uuid4()),
        tenant_id=TENANT,
        idempotency_key=key or f"upload-{uuid.uuid4()}",
    )


async def _until(check: Callable[[], bool], timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            raise TimeoutError("condition not met in time")
        await asyncio.sleep(0.05)


class RecordingConsumer(Consumer):
    """A consumer that also records the outcome of every delivery."""

    outcomes: list[Outcome]

    async def process(self, message: AbstractIncomingMessage) -> Outcome:
        outcome = await super().process(message)
        self.outcomes.append(outcome)
        return outcome


@dataclass
class Harness:
    db: Database
    admin: Database  # assertions read through the admin role: services cannot read audit_log
    connection: AbstractRobustConnection
    publisher: Publisher
    calls: list[uuid.UUID] = field(default_factory=list)

    async def consumer(
        self, handler: Callable[[MessageContext], Awaitable[None]]
    ) -> RecordingConsumer:
        consumer = RecordingConsumer(
            name="test-consumer",
            queue=QUEUE,
            handler=handler,
            db=self.db,
            channel=await self.connection.channel(),
        )
        consumer.outcomes = []
        await consumer.start()
        return consumer

    async def count(self, sql: str) -> int:
        async with self.admin.transaction(TENANT) as conn:
            return int((await conn.execute(text(sql))).scalar_one())

    async def dead_letters(self) -> list[AbstractIncomingMessage]:
        channel = await self.connection.channel()
        dlq = await channel.declare_queue(f"{QUEUE}.dlq", passive=True)
        found = []
        while (message := await dlq.get(no_ack=True, fail=False)) is not None:
            found.append(message)
        await channel.close()
        return found

    async def depth(self, queue: str) -> int:
        channel = await self.connection.channel()
        declared = await channel.declare_queue(queue, passive=True)
        await channel.close()
        result = declared.declaration_result
        return int(result.message_count or 0)


@asynccontextmanager
async def harness(database: MigratedDatabase, amqp_url: str) -> AsyncIterator[Harness]:
    db = Database(database.role_url("lanyard_workflow"))
    admin = Database(database.admin_url())
    connection = await connect(amqp_url, name="lanyard-tests")
    try:
        yield Harness(db, admin, connection, await Publisher.open(connection))
    finally:
        await connection.close()
        await db.dispose()
        await admin.dispose()


async def _audit(ctx: MessageContext) -> None:
    await ctx.connection.execute(
        text(
            "INSERT INTO audit_log (tenant_id, actor, action, target) "
            "VALUES (:t, 'test-consumer', 'handled', :m)"
        ),
        {"t": ctx.envelope.tenant_id, "m": str(ctx.envelope.message_id)},
    )


def test_an_outbox_row_is_published_consumed_once_and_a_redelivery_does_nothing(
    database: MigratedDatabase, rabbit_vhost: str
) -> None:
    async def scenario() -> None:
        async with harness(database, rabbit_vhost) as h:
            envelope = _envelope("upload-1")
            async with h.db.transaction(TENANT) as conn:
                assert await write_outbox(conn, envelope)
                assert not await write_outbox(conn, envelope)  # same key: still one row
            relay = OutboxRelay(h.db, h.publisher, [TENANT])
            assert (await relay.drain_once()).sent == 1
            assert (await relay.drain_once()).sent == 0
            assert await h.count("SELECT count(*) FROM outbox WHERE status = 'sent'") == 1

            async def handler(ctx: MessageContext) -> None:
                h.calls.append(ctx.envelope.message_id)
                await _audit(ctx)

            consumer = await h.consumer(handler)
            await _until(lambda: consumer.outcomes == [Outcome.HANDLED])

            await h.publisher.publish(envelope)  # the broker delivers the same message again
            await _until(lambda: len(consumer.outcomes) == 2)
            await consumer.stop()

            assert consumer.outcomes == [Outcome.HANDLED, Outcome.DUPLICATE]
            assert h.calls == [envelope.message_id]
            assert await h.count("SELECT count(*) FROM audit_log") == 1
            assert await h.count("SELECT count(*) FROM inbox") == 1
            assert await h.depth(QUEUE) == 0

    asyncio.run(scenario())


def test_a_handler_that_always_fails_ends_in_the_dead_letter_queue(
    database: MigratedDatabase, rabbit_vhost: str
) -> None:
    async def scenario() -> None:
        async with harness(database, rabbit_vhost) as h:

            async def handler(ctx: MessageContext) -> None:
                h.calls.append(ctx.envelope.message_id)
                await _audit(ctx)
                raise RuntimeError("downstream timed out for NIC 199701234567")

            consumer = await h.consumer(handler)
            envelope = _envelope()
            await h.publisher.publish(envelope)
            await _until(lambda: Outcome.DEAD_LETTERED in consumer.outcomes)
            await consumer.stop()

            assert consumer.outcomes == [Outcome.RETRIED] * RETRY_LIMIT + [Outcome.DEAD_LETTERED]
            assert len(h.calls) == RETRY_LIMIT + 1
            (dead,) = await h.dead_letters()
            assert dead.message_id == str(envelope.message_id)
            headers = dead.headers
            assert headers[ATTEMPT_HEADER] == RETRY_LIMIT
            assert headers[FAILURE_CLASS_HEADER] == "RuntimeError"
            assert headers[FAILED_QUEUE_HEADER] == QUEUE
            assert "199701234567" not in str(headers[FAILURE_REASON_HEADER])  # masked
            # Every attempt rolled back: no side effect and no inbox row.
            assert await h.count("SELECT count(*) FROM audit_log") == 0
            assert await h.count("SELECT count(*) FROM inbox") == 0

    asyncio.run(scenario())


def test_poison_messages_dead_letter_on_the_first_attempt(
    database: MigratedDatabase, rabbit_vhost: str
) -> None:
    async def scenario() -> None:
        async with harness(database, rabbit_vhost) as h:

            async def handler(ctx: MessageContext) -> None:
                h.calls.append(ctx.envelope.message_id)
                raise PermanentError("this upload can never be processed")

            consumer = await h.consumer(handler)
            channel = await h.connection.channel()
            await channel.default_exchange.publish(
                Message(b'{"type": "case.files_ready", "not": "an envelope"}', message_id="bad"),
                routing_key=QUEUE,
            )
            await h.publisher.publish(_envelope())
            await _until(lambda: len(consumer.outcomes) == 2)
            await consumer.stop()

            assert consumer.outcomes == [Outcome.DEAD_LETTERED, Outcome.DEAD_LETTERED]
            assert len(h.calls) == 1  # the invalid body never reached the handler
            classes = sorted(str(m.headers[FAILURE_CLASS_HEADER]) for m in await h.dead_letters())
            assert classes == ["PermanentError", "ValidationError"]

    asyncio.run(scenario())


def test_a_stale_message_is_recorded_and_dropped_without_side_effects(
    database: MigratedDatabase, rabbit_vhost: str
) -> None:
    async def scenario() -> None:
        async with harness(database, rabbit_vhost) as h:
            envelope = _envelope()

            async def handler(ctx: MessageContext) -> None:
                await _audit(ctx)  # written, then rolled back to the savepoint
                raise StaleMessage(f"expected case version {ctx.expected_case_version} passed")

            consumer = await h.consumer(handler)
            await h.publisher.publish(envelope)
            await _until(lambda: consumer.outcomes == [Outcome.STALE])
            await h.publisher.publish(envelope)
            await _until(lambda: len(consumer.outcomes) == 2)
            await consumer.stop()

            assert consumer.outcomes == [Outcome.STALE, Outcome.DUPLICATE]
            assert await h.count("SELECT count(*) FROM audit_log") == 0
            assert await h.count("SELECT count(*) FROM inbox") == 1
            assert await h.dead_letters() == []

    asyncio.run(scenario())


def test_the_relay_publishes_rows_the_api_wrote(
    database: MigratedDatabase, rabbit_vhost: str
) -> None:
    async def scenario() -> None:
        api = Database(database.role_url("lanyard_api"))
        try:
            async with harness(database, rabbit_vhost) as h:
                envelope = _envelope()
                async with api.transaction(TENANT) as conn:
                    assert await write_outbox(conn, envelope, producer="api")
                relay = OutboxRelay(h.db, h.publisher, [TENANT])
                assert (await relay.drain_once()).sent == 1

                async def handler(ctx: MessageContext) -> None:
                    h.calls.append(ctx.envelope.message_id)

                consumer = await h.consumer(handler)
                await _until(lambda: consumer.outcomes == [Outcome.HANDLED])
                await consumer.stop()
                assert h.calls == [envelope.message_id]
                assert await h.count("SELECT count(*) FROM outbox WHERE producer = 'api'") == 1
        finally:
            await api.dispose()

    asyncio.run(scenario())


def test_the_relay_backs_off_on_broker_failures_and_fails_poison_rows(
    database: MigratedDatabase,
) -> None:
    class FailingPublisher:
        async def publish_raw(self, body: bytes, **_: str) -> None:
            raise ConnectionError("broker unavailable")

    async def scenario() -> None:
        db = Database(database.role_url("lanyard_workflow"))
        try:
            async with db.transaction(TENANT) as conn:
                await write_outbox(conn, _envelope())
                await conn.execute(
                    text(
                        "INSERT INTO outbox (tenant_id, producer, message_id, event_type, "
                        "routing_key, idempotency_key, envelope) VALUES ('talentbridge', "
                        "'workflow', gen_random_uuid(), 'case.files_ready', 'case.files_ready', "
                        "'broken', '{\"not\": \"an envelope\"}')"
                    )
                )
            relay = OutboxRelay(db, FailingPublisher(), [TENANT], max_attempts=3)
            result = await relay.drain_once()
            assert (result.sent, result.retried, result.failed) == (0, 1, 1)
            # The retried row is not due again yet, and the poison row is failed for good.
            assert (await relay.drain_once()).retried == 0
            async with db.transaction(TENANT) as conn:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT idempotency_key, status, attempts, last_error, "
                            "available_at > now() AS later FROM outbox ORDER BY idempotency_key"
                        )
                    )
                ).all()
            broken, retried = rows
            assert (broken.status, broken.attempts) == ("failed", 1)
            assert (retried.status, retried.attempts, retried.later) == ("pending", 1, True)
            assert "broker unavailable" in retried.last_error
        finally:
            await db.dispose()

    asyncio.run(scenario())


def test_a_dead_lettered_message_is_replayed_and_consumed_once(
    database: MigratedDatabase, rabbit_vhost: str
) -> None:
    async def scenario() -> None:
        async with harness(database, rabbit_vhost) as h:
            broken = True

            async def handler(ctx: MessageContext) -> None:
                if broken:
                    raise PermanentError("needs a fix")
                h.calls.append(ctx.envelope.message_id)
                await _audit(ctx)

            consumer = await h.consumer(handler)
            envelope = _envelope()
            await h.publisher.publish(envelope)
            await _until(lambda: consumer.outcomes == [Outcome.DEAD_LETTERED])
            assert await h.depth(f"{QUEUE}.dlq") == 1

            broken = False  # the cause is fixed; replay the dead letter
            assert await replay(rabbit_vhost, QUEUE) == 1
            await _until(lambda: len(consumer.outcomes) == 2)
            assert await replay(rabbit_vhost, QUEUE) == 0
            await consumer.stop()

            assert consumer.outcomes == [Outcome.DEAD_LETTERED, Outcome.HANDLED]
            assert h.calls == [envelope.message_id]
            assert await h.count("SELECT count(*) FROM audit_log") == 1
            assert await h.depth(f"{QUEUE}.dlq") == 0

    asyncio.run(scenario())
