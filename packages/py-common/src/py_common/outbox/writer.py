"""Write a message to the outbox inside the caller's database transaction."""

from __future__ import annotations

from typing import Literal

from lanyard_contracts.events import AnyEnvelope
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

Producer = Literal["api", "workflow"]

_INSERT = text(
    """
    INSERT INTO outbox (tenant_id, producer, message_id, event_type, routing_key, case_id,
                        idempotency_key, envelope)
    VALUES (:tenant, :producer, :message_id, :event_type, :routing_key, :case_id,
            :idempotency_key, CAST(:envelope AS jsonb))
    ON CONFLICT DO NOTHING
    """
)


async def write_outbox(
    connection: AsyncConnection,
    envelope: AnyEnvelope,
    *,
    producer: Producer = "workflow",
    routing_key: str | None = None,
) -> bool:
    """Queue `envelope` for publishing; returns False if its idempotency key is already queued.

    A node that runs twice writes one row, so the message is published once. `routing_key`
    picks a lane (`case.urgent`, `case.normal`, `case.bulk`); by default it is the event type.
    """
    result = await connection.execute(
        _INSERT,
        {
            "tenant": envelope.tenant_id,
            "producer": producer,
            "message_id": envelope.message_id,
            "event_type": envelope.type.value,
            "routing_key": routing_key or envelope.type.value,
            "case_id": envelope.case_id,
            "idempotency_key": envelope.idempotency_key,
            "envelope": envelope.model_dump_json(),
        },
    )
    # No conflict target and no RETURNING: both need SELECT, and the API role may insert outbox
    # rows but not read them. The only unique keys are the idempotency key and the message ID,
    # and a clash on either means the message is already queued.
    return result.rowcount == 1
