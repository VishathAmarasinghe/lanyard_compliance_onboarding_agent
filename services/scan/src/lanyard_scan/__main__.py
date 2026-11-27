"""The scan worker process: `python -m lanyard_scan` (the `lanyard-scan` command).

Consumes `scan.requested` with prefetch 1 (architecture section 17). It reaches only RabbitMQ,
SeaweedFS and ClamAV on the `scan` network, with its own credentials, and never the database or
the internet (section 7).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import time
from pathlib import Path

from py_common.log import configure_logging
from py_common.messaging.connection import connect
from py_common.messaging.consumer import StatelessConsumer
from py_common.messaging.publisher import Publisher
from py_common.settings import RabbitMQSettings, ServiceSettings, rabbitmq_url
from py_common.storage import ObjectStore
from py_common.telemetry import init_telemetry

from lanyard_scan.clamav import ClamdClient
from lanyard_scan.pipeline import Scanner
from lanyard_scan.settings import ScanSettings
from lanyard_scan.settlement import Settlement
from lanyard_scan.worker import ScanWorker

log = logging.getLogger("lanyard_scan")

QUEUE = "scan.requested"
HEARTBEAT_FILE = Path("/tmp/lanyard-scan-heartbeat")  # noqa: S108 - tmpfs in the container


async def _heartbeat(stop: asyncio.Event) -> None:
    while not stop.is_set():
        HEARTBEAT_FILE.touch()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=10)


async def serve() -> None:
    service = ServiceSettings(service_name="scan-worker")
    configure_logging(service.service_name, service.log_level)
    init_telemetry(service.service_name)
    settings = ScanSettings()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    beat = asyncio.create_task(_heartbeat(stop))

    store = ObjectStore.from_settings("SCAN")
    clamd = ClamdClient(
        settings.clamav_host, settings.clamav_port, timeout_s=settings.clamav_timeout_s
    )
    connection = None
    while connection is None and not stop.is_set():
        try:
            connection = await connect(rabbitmq_url("scan"), name=service.service_name)
        except Exception as error:
            log.warning("broker not reachable yet: %s", error)
            await asyncio.sleep(5)
    if connection is None:
        beat.cancel()
        return
    try:
        publisher = await Publisher.open(connection)
        channel = await connection.channel()
        worker = ScanWorker(Scanner(settings, clamd), store, Settlement(store), publisher)
        consumer = StatelessConsumer(
            name="scan-worker", queue=QUEUE, handler=worker.handle, channel=channel
        )
        await consumer.start(prefetch=RabbitMQSettings().prefetch)
        log.info("scan worker started", extra={"queue": QUEUE})
        await stop.wait()
        await consumer.stop()
    finally:
        await connection.close()
        beat.cancel()
        log.info("scan worker stopped")


def main() -> None:
    asyncio.run(serve())


def heartbeat_is_fresh(max_age_s: float = 60.0) -> bool:
    """For the container health check: the process is alive and its loop is running."""
    try:
        return time.time() - HEARTBEAT_FILE.stat().st_mtime < max_age_s
    except FileNotFoundError:
        return False


if __name__ == "__main__":
    main()
