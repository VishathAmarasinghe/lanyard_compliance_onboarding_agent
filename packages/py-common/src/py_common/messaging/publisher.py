"""Publish envelopes with publisher confirms (architecture section 17).

`publish` returns only after the broker has confirmed the message, and raises if the broker
refuses it, so a caller (the outbox relay) marks a row sent only when it really is.
"""

from __future__ import annotations

from datetime import UTC, datetime

from aio_pika import DeliveryMode, Message
from aio_pika.abc import AbstractChannel, AbstractConnection, AbstractExchange
from lanyard_contracts.events import AnyEnvelope

from py_common.messaging.topology import EXCHANGE

PUBLISH_TIMEOUT_S = 10.0


class Publisher:
    """Publishes to the `lanyard` exchange on a confirming channel."""

    def __init__(self, channel: AbstractChannel, exchange: AbstractExchange) -> None:
        self._channel = channel
        self._exchange = exchange

    @classmethod
    async def open(cls, connection: AbstractConnection) -> Publisher:
        """A publisher on its own confirming channel. The exchange is never declared here."""
        channel = await connection.channel(publisher_confirms=True)
        exchange = await channel.get_exchange(EXCHANGE, ensure=False)
        return cls(channel, exchange)

    async def publish(self, envelope: AnyEnvelope, *, routing_key: str | None = None) -> None:
        """Publish an envelope; routes by its type unless a lane is given."""
        await self.publish_raw(
            envelope.model_dump_json().encode(),
            routing_key=routing_key or envelope.type.value,
            message_id=str(envelope.message_id),
            event_type=envelope.type.value,
        )

    async def publish_raw(
        self, body: bytes, *, routing_key: str, message_id: str, event_type: str
    ) -> None:
        """Publish an already-serialised envelope and wait for the broker's confirm."""
        message = Message(
            body=body,
            content_type="application/json",
            delivery_mode=DeliveryMode.PERSISTENT,
            message_id=message_id,
            type=event_type,
            timestamp=datetime.now(UTC),
            app_id="lanyard",
        )
        # Unroutable messages go to the `unrouted` queue through the alternate exchange.
        await self._exchange.publish(
            message, routing_key=routing_key, mandatory=False, timeout=PUBLISH_TIMEOUT_S
        )

    async def close(self) -> None:
        await self._channel.close()
