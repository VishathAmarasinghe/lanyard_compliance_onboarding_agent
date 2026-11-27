"""The outbox relay: publish pending outbox rows from every producer (review addition R04-3).

Each pass, for each tenant it serves, the relay locks a batch of pending rows with
`FOR UPDATE SKIP LOCKED` (so several relays never send the same row), publishes them with
publisher confirms, and marks them sent in the same transaction. A row that fails to publish
is retried later with a growing delay and marked `failed` after `max_attempts`; a row that is
not a valid envelope is marked failed at once, because publishing it would only poison a queue.

If the relay dies between publishing and committing, the row is published again on the next
pass: delivery is at least once, and the consumers' inbox makes the duplicate harmless.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import signal
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from lanyard_contracts.events import Envelope
from pydantic import ValidationError
from sqlalchemy import text

from py_common.db import Database
from py_common.log import configure_logging, log_context
from py_common.masking import mask
from py_common.telemetry import init_telemetry

log = logging.getLogger(__name__)

HEARTBEAT_FILE = Path("/tmp/lanyard-relay-heartbeat")  # noqa: S108 - tmpfs in the container
MAX_BACKOFF_S = 300

_PENDING = text(
    """
    SELECT id, message_id, event_type, routing_key, envelope, attempts
      FROM outbox
     WHERE status = 'pending' AND available_at <= now()
     ORDER BY created_at, id
     LIMIT :limit
     FOR UPDATE SKIP LOCKED
    """
)
_SENT = text(
    "UPDATE outbox SET status = 'sent', sent_at = now(), attempts = attempts + 1, "
    "last_error = NULL WHERE id = :id"
)
_FAILED_ATTEMPT = text(
    """
    UPDATE outbox
       SET attempts = attempts + 1,
           last_error = :error,
           available_at = now() + make_interval(secs => :delay),
           status = CASE WHEN attempts + 1 >= :max_attempts THEN 'failed' ELSE 'pending' END
     WHERE id = :id
    """
)
_POISON = text(
    "UPDATE outbox SET status = 'failed', attempts = attempts + 1, last_error = :error "
    "WHERE id = :id"
)


class RawPublisher(Protocol):
    async def publish_raw(
        self, body: bytes, *, routing_key: str, message_id: str, event_type: str
    ) -> None: ...


def backoff_seconds(attempts: int) -> int:
    """Delay before the next try after `attempts` failures: 2, 4, 8 ... capped at 5 minutes."""
    return int(min(2 ** max(attempts, 1), MAX_BACKOFF_S))


@dataclass
class DrainResult:
    sent: int = 0
    retried: int = 0
    failed: int = 0

    def __iadd__(self, other: DrainResult) -> DrainResult:
        self.sent += other.sent
        self.retried += other.retried
        self.failed += other.failed
        return self


class OutboxRelay:
    """Drains the outbox of each tenant it serves."""

    def __init__(
        self,
        db: Database,
        publisher: RawPublisher,
        tenants: Sequence[str],
        *,
        batch_size: int = 100,
        max_attempts: int = 10,
    ) -> None:
        if not tenants:
            raise ValueError("the relay needs at least one tenant")
        self._db = db
        self._publisher = publisher
        self._tenants = list(tenants)
        self._batch_size = batch_size
        self._max_attempts = max_attempts

    async def drain_once(self) -> DrainResult:
        """One pass over every tenant; returns what was sent, retried and failed."""
        total = DrainResult()
        for tenant in self._tenants:
            with log_context(tenant_id=tenant):
                total += await self._drain_tenant(tenant)
        return total

    async def _drain_tenant(self, tenant: str) -> DrainResult:
        result = DrainResult()
        async with self._db.transaction(tenant) as connection:
            rows = (await connection.execute(_PENDING, {"limit": self._batch_size})).all()
            for row in rows:
                outcome = await self._publish(row)
                if outcome is None:
                    await connection.execute(_SENT, {"id": row.id})
                    result.sent += 1
                    continue
                kind, error = outcome
                if kind == "poison":
                    await connection.execute(_POISON, {"id": row.id, "error": error})
                    result.failed += 1
                    log.error(
                        "outbox row is not a valid envelope; marked failed",
                        extra={"outbox_id": str(row.id), "reason": error},
                    )
                    continue
                await connection.execute(
                    _FAILED_ATTEMPT,
                    {
                        "id": row.id,
                        "error": error,
                        "delay": backoff_seconds(row.attempts + 1),
                        "max_attempts": self._max_attempts,
                    },
                )
                gave_up = row.attempts + 1 >= self._max_attempts
                result.failed += int(gave_up)
                result.retried += int(not gave_up)
                log.warning(
                    "outbox publish failed%s",
                    "; giving up" if gave_up else "",
                    extra={"outbox_id": str(row.id), "reason": error},
                )
        return result

    async def _publish(self, row: Any) -> tuple[str, str] | None:
        try:
            envelope = Envelope.model_validate(row.envelope).root
        except ValidationError as error:
            return "poison", mask(str(error))[:500]
        try:
            await self._publisher.publish_raw(
                json.dumps(row.envelope, separators=(",", ":")).encode(),
                routing_key=row.routing_key,
                message_id=str(envelope.message_id),
                event_type=envelope.type.value,
            )
        except Exception as error:
            return "retry", mask(f"{type(error).__name__}: {error}")[:500]
        return None

    async def run(self, stop: asyncio.Event, *, poll_interval: float = 0.5) -> None:
        """Drain until `stop` is set; a busy pass starts the next one at once."""
        failures = 0
        while not stop.is_set():
            HEARTBEAT_FILE.touch()
            try:
                result = await self.drain_once()
                failures = 0
                if result.sent or result.retried or result.failed:
                    log.info("outbox pass", extra=vars(result))
                busy = result.sent >= self._batch_size
            except Exception:
                failures += 1
                log.exception("outbox pass failed; retrying")
                busy = False
            delay = 0.0 if busy else min(poll_interval * (2 ** min(failures, 6)), 30.0)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=delay or 0.001)


async def _serve() -> None:
    from py_common.messaging.connection import connect
    from py_common.messaging.publisher import Publisher
    from py_common.settings import PostgresSettings, ServiceSettings, postgres_url, rabbitmq_url

    service = ServiceSettings()
    configure_logging(service.service_name, service.log_level)
    init_telemetry(service.service_name)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    db = Database(postgres_url("WORKFLOW"), pool_size=PostgresSettings().pool_size)
    connection = None
    while connection is None and not stop.is_set():
        HEARTBEAT_FILE.touch()
        try:
            connection = await connect(rabbitmq_url("relay"), name=service.service_name)
        except Exception as error:
            log.warning("broker not reachable yet: %s", error)
            await asyncio.sleep(5)
    if connection is None:
        return
    try:
        publisher = await Publisher.open(connection)
        relay = OutboxRelay(db, publisher, service.tenant_ids())
        log.info("outbox relay started", extra={"tenants": service.tenant_ids()})
        await relay.run(stop)
    finally:
        await connection.close()
        await db.dispose()
        log.info("outbox relay stopped")


def main() -> None:
    """Entry point of the `lanyard-relay` command and the relay container."""
    asyncio.run(_serve())


def heartbeat_is_fresh(max_age_s: float = 60.0) -> bool:
    """For the container health check: the run loop touched the heartbeat recently."""
    try:
        return time.time() - HEARTBEAT_FILE.stat().st_mtime < max_age_s
    except FileNotFoundError:
        return False
