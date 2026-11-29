"""The scheduler loop (SPEC-18 commit 1, architecture sections 8 and 17).

Every few seconds, per tenant, in one transaction:

    SELECT ... FROM scheduled_jobs WHERE status = 'pending' AND fire_at <= now
     ORDER BY fire_at LIMIT n FOR UPDATE SKIP LOCKED

Each due job becomes a `case.timer_fired` message in the outbox (keyed by the job, so it is
published once) and is marked fired, all in that transaction. `SKIP LOCKED` lets a second
scheduler run beside the first without firing a job twice. Timers that belong to a state carry
the case version they were set at, so a timer for a state the case has left is dropped by the
consumer; the others carry the current version.

Once a day the loop also runs the retention sweep (`lanyard_workflow.retention`). With the activity
sweep it deletes knowledge test conversations older than 30 days (SPEC-31).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from lanyard_contracts.events import TimerFired, TimerKind, build_envelope
from py_common.db import Database
from py_common.outbox import write_outbox
from py_common.telemetry import tracer
from sqlalchemy import text

from lanyard_workflow import activity
from lanyard_workflow.knowledge_chat.store import purge_old

log = logging.getLogger(__name__)

TIMER_NAMESPACE = uuid.UUID("2f6b8d0e-4a1c-4e3f-9b57-6c8d0a2e4f61")
VERSION_BOUND = frozenset(
    {"reminder", "chase_limit", "review_timeout", "signoff_timeout", "placement_started"}
)


async def fire_due(
    db: Database, tenant: str, *, now: datetime | None = None, batch: int = 100
) -> int:
    """Publish every due timer of one tenant; returns how many fired."""
    current = now or datetime.now(UTC)
    with tracer("lanyard.scheduler").start_as_current_span("scheduler.fire_due"):
        async with db.transaction(tenant) as conn:
            rows = (
                await conn.execute(
                    text(
                        """
                        SELECT j.id, j.case_id, j.kind, j.fire_at, j.expected_case_version,
                               c.version AS case_version
                          FROM scheduled_jobs j JOIN cases c ON c.id = j.case_id
                         WHERE j.status = 'pending' AND j.fire_at <= :now
                         ORDER BY j.fire_at
                         LIMIT :batch
                         FOR UPDATE OF j SKIP LOCKED
                        """
                    ),
                    {"now": current, "batch": batch},
                )
            ).all()
            for row in rows:
                version = (
                    row.expected_case_version if row.kind in VERSION_BOUND else row.case_version
                )
                envelope = build_envelope(
                    TimerFired(job_id=row.id, kind=TimerKind(row.kind), fire_at=row.fire_at),
                    tenant_id=tenant,
                    idempotency_key=f"timer:{row.id}",
                    case_id=row.case_id,
                    expected_case_version=version,
                    message_id=uuid.uuid5(TIMER_NAMESPACE, f"{tenant}:{row.id}"),
                )
                await write_outbox(conn, envelope)
                await conn.execute(
                    text(
                        "UPDATE scheduled_jobs SET status = 'fired', fired_at = :now WHERE id = :id"
                    ),
                    {"now": current, "id": row.id},
                )
    if rows:
        log.info("timers fired", extra={"count": len(rows)})
    return len(rows)


class Scheduler:
    """Fires due timers for every tenant, and runs retention once a day."""

    def __init__(
        self,
        db: Database,
        tenants: list[str],
        *,
        clock: Callable[[], datetime] | None = None,
        retention: Callable[[str, datetime], object] | None = None,
        retention_hour: int = 2,
        activity_retention_hours: int | None = None,
        activity_sweep_every: timedelta = timedelta(minutes=10),
    ) -> None:
        self.db = db
        self.tenants = tenants
        self.clock = clock or (lambda: datetime.now(UTC))
        self.retention = retention
        self.retention_hour = retention_hour
        self._retention_done: dict[str, str] = {}
        self.activity_retention_hours = activity_retention_hours
        self.activity_sweep_every = activity_sweep_every
        self._activity_swept: dict[str, datetime] = {}

    async def sweep_activity(self, tenant: str, now: datetime) -> tuple[int, int]:
        """The activity board's window (SPEC-29): close day-old running cards as stalled and
        delete finished cards past `activity_retention_hours`."""
        if self.activity_retention_hours is None:
            return 0, 0
        async with self.db.transaction(tenant) as conn:
            closed, deleted = await activity.purge(
                conn, now=now, retention_hours=self.activity_retention_hours
            )
        if closed or deleted:
            log.info(
                "activity board swept",
                extra={"tenant_id": tenant, "stalled": closed, "deleted": deleted},
            )
        return closed, deleted

    async def sweep_knowledge_chats(self, tenant: str) -> int:
        """Knowledge test conversations untouched for 30 days are deleted (SPEC-31)."""
        async with self.db.transaction(tenant) as conn:
            deleted = await purge_old(conn)
        if deleted:
            log.info("knowledge chats purged", extra={"tenant_id": tenant, "deleted": deleted})
        return deleted

    async def tick(self) -> int:
        fired = 0
        now = self.clock()
        for tenant in self.tenants:
            fired += await fire_due(self.db, tenant, now=now)
            last = self._activity_swept.get(tenant)
            if self.activity_retention_hours is not None and (
                last is None or now - last >= self.activity_sweep_every
            ):
                try:
                    await self.sweep_activity(tenant, now)
                except Exception:
                    log.warning("activity sweep failed", exc_info=True)
                try:
                    await self.sweep_knowledge_chats(tenant)
                except Exception:
                    log.warning("knowledge chat sweep failed", exc_info=True)
                self._activity_swept[tenant] = now
            day = now.date().isoformat()
            if (
                self.retention is not None
                and now.hour >= self.retention_hour
                and self._retention_done.get(tenant) != day
            ):
                result = self.retention(tenant, now)
                if hasattr(result, "__await__"):
                    await result
                self._retention_done[tenant] = day
        return fired
