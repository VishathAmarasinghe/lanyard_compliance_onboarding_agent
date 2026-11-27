"""The workflow process: `python -m lanyard_workflow` (the `lanyard-workflow` command).

`WORKFLOW_ROLE=intake` consumes `case.files_ready`: it matches each settled upload to a case and
queues the case on its lane. `WORKFLOW_ROLE=lane` with `WORKFLOW_LANE=urgent|normal|bulk` is
one lane's worker pool: it runs case graphs, with a per-client cap (R09-4). Each pool is its own
container, so the urgent lane always has reserved consumers.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import signal
import sys
import time
from pathlib import Path

from py_common.db import Database
from py_common.llm import EmbeddingModelMismatch
from py_common.log import configure_logging
from py_common.messaging.connection import connect
from py_common.messaging.consumer import BaseConsumer, Consumer
from py_common.settings import ServiceSettings, postgres_url, rabbitmq_url
from py_common.telemetry import init_telemetry
from valkey.asyncio import Valkey

from lanyard_workflow.checkpoints import checkpointer
from lanyard_workflow.graph import CaseNodes, build_case_graph
from lanyard_workflow.intake import handle_files_ready
from lanyard_workflow.lanes import LaneConsumer, ValkeySemaphore
from lanyard_workflow.runner import CaseRunner, handle_case_message
from lanyard_workflow.settings import ValkeySettings, WorkflowSettings
from lanyard_workflow.vectors import check_embedding_stamps

log = logging.getLogger("lanyard_workflow")

HEARTBEAT_FILE = Path("/tmp/lanyard-workflow-heartbeat")  # noqa: S108 - tmpfs in the container


async def _heartbeat(stop: asyncio.Event) -> None:
    while not stop.is_set():
        HEARTBEAT_FILE.touch()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=10)


async def serve() -> None:
    settings = WorkflowSettings()
    name = "workflow-intake" if settings.role == "intake" else f"workflow-{settings.lane.value}"
    service = ServiceSettings(service_name=name)
    configure_logging(service.service_name, service.log_level)
    init_telemetry(service.service_name)
    # Before taking any work: queries must be embedded in the collections' vector space (R12-3).
    await check_embedding_stamps()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    beat = asyncio.create_task(_heartbeat(stop))

    db = Database(postgres_url("WORKFLOW"), pool_size=settings.db_pool_size)
    connection = None
    while connection is None and not stop.is_set():
        try:
            connection = await connect(rabbitmq_url("workflow"), name=name)
        except Exception as error:
            log.warning("broker not reachable yet: %s", error)
            await asyncio.sleep(5)
    if connection is None:
        beat.cancel()
        return

    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(db.dispose)
        stack.push_async_callback(connection.close)
        channel = await connection.channel()
        consumer: BaseConsumer
        if settings.role == "intake":
            consumer = Consumer(
                name="workflow.files_ready",
                queue="case.files_ready",
                handler=handle_files_ready,
                db=db,
                channel=channel,
            )
        else:
            saver = await stack.enter_async_context(checkpointer(max_size=settings.db_pool_size))
            graph = build_case_graph(CaseNodes(db), saver)
            runner = CaseRunner(db, graph)
            valkey_settings = ValkeySettings()
            valkey = Valkey(
                host=valkey_settings.host,
                port=valkey_settings.port,
                username=valkey_settings.username,
                password=valkey_settings.workflow_password.get_secret_value(),
            )
            stack.push_async_callback(valkey.aclose)
            consumer = LaneConsumer(
                lane=settings.lane,
                handler=functools.partial(handle_case_message, runner),
                db=db,
                channel=channel,
                semaphore=ValkeySemaphore(valkey),
                client_cap=settings.client_cap(settings.lane),
                lease_seconds=settings.lease_seconds,
            )
        await consumer.start(prefetch=settings.prefetch)
        log.info("workflow started", extra={"role": settings.role, "queue": consumer.queue_name})
        await stop.wait()
        await consumer.stop()
    beat.cancel()
    log.info("workflow stopped")


EXIT_MISMATCH = 3


def main() -> None:
    try:
        asyncio.run(serve())
    except EmbeddingModelMismatch as error:
        log.critical("refusing to start: %s", error)
        print(f"lanyard-workflow: refusing to start: {error}", file=sys.stderr)
        sys.exit(EXIT_MISMATCH)


def heartbeat_is_fresh(max_age_s: float = 60.0) -> bool:
    try:
        return time.time() - HEARTBEAT_FILE.stat().st_mtime < max_age_s
    except FileNotFoundError:
        return False


if __name__ == "__main__":
    main()
