"""Lanes, urgency and fairness (architecture sections 17 and 22, SPEC-09 R09-4).

- A case is urgent when its start date is within the client's urgent window, counted in working
  days in the placement country's calendar (SPEC-18 R18-5; calendar days when it is unknown).
- Roster child cases always run on the bulk lane, so a roster never delays a single case.
- Each lane is its own queue and its own worker pool; the urgent pool is never shared, so urgent
  cases always have reserved consumers.
- Within a lane, a per-client cap in Valkey limits how many of one client's cases run at once
  across every worker. A message over the cap is deferred round the first delay queue without
  counting as a failure, so another client's case behind it starts first.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import date, datetime
from typing import Protocol

from aio_pika.abc import AbstractChannel, AbstractIncomingMessage, HeadersType
from lanyard_contracts.case import Lane, Priority
from lanyard_contracts.events import parse_envelope
from py_common.calendar import working_days_until
from py_common.db import Database
from py_common.messaging.consumer import Consumer, Handler, Outcome
from py_common.messaging.topology import RETRY_LIMIT, retry_queue
from pydantic import ValidationError
from sqlalchemy import text

from lanyard_workflow.checking import CaseParked

log = logging.getLogger(__name__)


def lane_queue(lane: Lane) -> str:
    return f"case.{lane.value}"


def choose_lane(
    *,
    start_date: date | None,
    urgent_window_days: int | None,
    roster_child: bool,
    today: date,
    country: str | None = None,
) -> tuple[Priority, Lane]:
    days = working_days_until(country, start_date, today)
    urgent = days is not None and urgent_window_days is not None and days <= urgent_window_days
    priority = Priority.URGENT if urgent else Priority.NORMAL
    if roster_child:
        return priority, Lane.BULK
    return priority, Lane.URGENT if urgent else Lane.NORMAL


class Semaphore(Protocol):
    async def acquire(self, key: str, token: str, *, limit: int, lease_seconds: int) -> bool: ...

    async def release(self, key: str, token: str) -> None: ...


# Leases in a sorted set scored by expiry: expired holders are dropped before each count, so a
# worker that crashed while holding a slot frees it when its lease runs out.
_ACQUIRE = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
if redis.call('ZCARD', KEYS[1]) < tonumber(ARGV[3]) then
  redis.call('ZADD', KEYS[1], tonumber(ARGV[1]) + tonumber(ARGV[2]), ARGV[4])
  redis.call('PEXPIRE', KEYS[1], ARGV[2])
  return 1
end
return 0
"""


class ValkeySemaphore:
    """A counting semaphore with leases, shared by every worker through Valkey."""

    def __init__(self, client: object) -> None:
        from valkey.asyncio import Valkey

        if not isinstance(client, Valkey):
            raise TypeError("ValkeySemaphore needs a valkey.asyncio.Valkey client")
        self._client = client
        self._script = client.register_script(_ACQUIRE)

    async def acquire(self, key: str, token: str, *, limit: int, lease_seconds: int) -> bool:
        now_ms = int(time.time() * 1000)
        result = await self._script(keys=[key], args=[now_ms, lease_seconds * 1000, limit, token])
        return bool(int(result))

    async def release(self, key: str, token: str) -> None:
        await self._client.zrem(key, token)


class MemorySemaphore:
    """The same semantics in one process, for tests."""

    def __init__(self) -> None:
        self.holders: dict[str, dict[str, float]] = {}

    async def acquire(self, key: str, token: str, *, limit: int, lease_seconds: int) -> bool:
        now = time.monotonic()
        held = {t: exp for t, exp in self.holders.get(key, {}).items() if exp > now}
        if len(held) >= limit:
            self.holders[key] = held
            return False
        held[token] = now + lease_seconds
        self.holders[key] = held
        return True

    async def release(self, key: str, token: str) -> None:
        self.holders.get(key, {}).pop(token, None)


def slot_key(tenant_id: str, lane: Lane, client_id: str | None) -> str:
    return f"lane:{tenant_id}:{lane.value}:{client_id or 'triage'}"


class LaneConsumer(Consumer):
    """A lane's consumer: exactly-once through the inbox, with a per-client concurrency cap."""

    def __init__(
        self,
        *,
        lane: Lane,
        handler: Handler,
        db: Database,
        channel: AbstractChannel,
        semaphore: Semaphore,
        client_cap: int,
        lease_seconds: int,
    ) -> None:
        super().__init__(
            name=f"workflow.lane.{lane.value}",
            queue=lane_queue(lane),
            handler=handler,
            db=db,
            channel=channel,
        )
        self._lane = lane
        self._db_for_lookup = db
        self._semaphore = semaphore
        self._cap = client_cap
        self._lease = lease_seconds

    async def _client_of(self, tenant_id: str, case_id: str) -> str | None:
        async with self._db_for_lookup.transaction(tenant_id) as conn:
            result = await conn.execute(
                text("SELECT client_id FROM cases WHERE id = :id"), {"id": case_id}
            )
            client = result.scalar_one_or_none()
        return str(client) if client else None

    async def process(self, message: AbstractIncomingMessage) -> Outcome:
        try:
            envelope = parse_envelope(message.body)
        except ValidationError:
            return await super().process(message)  # dead-lettered as poison by the base class
        if envelope.case_id is None:
            return await super().process(message)
        key = slot_key(
            envelope.tenant_id,
            self._lane,
            await self._client_of(envelope.tenant_id, envelope.case_id),
        )
        token = uuid.uuid4().hex
        if not await self._semaphore.acquire(
            key, token, limit=self._cap, lease_seconds=self._lease
        ):
            log.info("client at its concurrency cap; deferred", extra={"case_id": envelope.case_id})
            return await self.defer(message)
        try:
            return await super().process(message)
        finally:
            await self._semaphore.release(key, token)

    async def _fail(
        self,
        message: AbstractIncomingMessage,
        error: Exception,
        attempt: int,
        occurred_at: datetime | None = None,
    ) -> Outcome:
        """A parked case (no model available, R14-6) waits on the longest delay queue as
        often as it takes, without using up its retries: an outage is not a poison message.
        The case shows "model unavailable" and alerts once it waits too long (SPEC-14)."""
        if isinstance(error, CaseParked):
            headers: HeadersType = dict(message.headers or {})
            await self._channel.default_exchange.publish(
                self._copy(message, headers), routing_key=retry_queue(self.queue_name, RETRY_LIMIT)
            )
            await message.ack()
            log.warning("case parked: no model available; retrying later")
            return Outcome.DEFERRED
        return await super()._fail(message, error, attempt, occurred_at)
