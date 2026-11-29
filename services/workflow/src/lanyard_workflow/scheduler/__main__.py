"""The scheduler process: `python -m lanyard_workflow.scheduler` (the `lanyard-scheduler` command).

One replica is enough; `FOR UPDATE SKIP LOCKED` makes a second one safe (R18-7). It needs no
broker connection: timers go out through the outbox, which the relay publishes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from datetime import datetime

from py_common.db import Database
from py_common.log import configure_logging
from py_common.settings import ServiceSettings, postgres_url
from py_common.telemetry import init_telemetry
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from lanyard_workflow import heartbeat
from lanyard_workflow.scheduler.loop import Scheduler

log = logging.getLogger("lanyard_workflow.scheduler")

HEARTBEAT_FILE = heartbeat.SCHEDULER


class SchedulerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SCHEDULER_", extra="ignore")

    poll_seconds: float = Field(default=5.0, gt=0, le=300)
    retention: bool = True
    """Run the daily retention sweep (R18-1)."""
    retention_hour: int = Field(default=2, ge=0, le=23)
    """UTC hour after which the day's sweep runs."""
    activity_retention_hours: int = Field(
        default=3, ge=1, le=168, validation_alias="ACTIVITY_RETENTION_HOURS"
    )
    """How long a finished card stays on the activity board (SPEC-29); shared with the API."""


async def serve() -> None:
    settings = SchedulerSettings()
    service = ServiceSettings(service_name="scheduler")
    configure_logging(service.service_name, service.log_level)
    init_telemetry(service.service_name)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    db = Database(postgres_url("WORKFLOW"), pool_size=4)
    retention = None
    if settings.retention:
        from lanyard_workflow.retention.job import RetentionJob

        job = RetentionJob(db)

        async def retention(tenant: str, now: datetime) -> None:
            await job.run(tenant, now=now)

    scheduler = Scheduler(
        db,
        service.tenant_ids(),
        retention=retention,
        retention_hour=settings.retention_hour,
        activity_retention_hours=settings.activity_retention_hours,
    )
    log.info("scheduler started", extra={"poll_seconds": settings.poll_seconds})
    try:
        while not stop.is_set():
            HEARTBEAT_FILE.touch()
            try:
                await scheduler.tick()
            except Exception:
                log.exception("scheduler tick failed; trying again")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.poll_seconds)
    finally:
        await db.dispose()
    log.info("scheduler stopped")


def main() -> None:
    asyncio.run(serve())


def heartbeat_is_fresh(max_age_s: float = 60.0) -> bool:
    return heartbeat.is_fresh(HEARTBEAT_FILE, max_age_s)


if __name__ == "__main__":
    main()
