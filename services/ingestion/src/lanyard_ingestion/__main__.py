"""The ingestion worker: `python -m lanyard_ingestion [serve|demo|entities]`.

- `serve` (the default, the container's command) consumes `ingest.requested`, answers the
  admin test search and activation on `rpc.knowledge` (SPEC-20 R20-3, R20-4), and keeps
  `entities__clients` in step with the `clients` table.
- `demo` indexes `data/policies/` and the entity lists (`make ingest-demo`).
- `entities` rebuilds `entities__clients` and `entities__institutions`.

It is the only process holding the Qdrant write key (architecture section 12, isolation layer 3)
and runs on `core` (stores) and `egress` (OpenAI). Its model calls are not urgent, so they never
spend the urgent lane's reserved share of the shared rate limit (the bulk lane).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
import time
from pathlib import Path

from py_common.llm.errors import EmbeddingModelMismatch
from py_common.log import configure_logging
from py_common.messaging.connection import connect
from py_common.messaging.consumer import Consumer
from py_common.messaging.rpc import RpcServer
from py_common.settings import ServiceSettings, rabbitmq_url
from py_common.storage import ObjectStore
from py_common.telemetry import init_telemetry

from lanyard_ingestion.demo import default_policies_dir, ingest_demo
from lanyard_ingestion.healthcheck import HEARTBEAT_FILE
from lanyard_ingestion.runtime import Runtime, open_runtime
from lanyard_ingestion.search_rpc import QUEUE as KNOWLEDGE_QUEUE
from lanyard_ingestion.search_rpc import open_knowledge_rpc
from lanyard_ingestion.worker import IngestWorker

log = logging.getLogger("lanyard_ingestion")

QUEUE = "ingest.requested"
EXIT_MISMATCH = 3


async def _heartbeat(stop: asyncio.Event) -> None:
    while not stop.is_set():
        HEARTBEAT_FILE.touch()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=10)


async def _sync_entities(runtime: Runtime, tenant_id: str, stop: asyncio.Event) -> None:
    """Keep `entities__clients` in step with the `clients` table: a client added or renamed in
    admin becomes findable by `resolve_client`'s search without anyone running `entities`."""
    interval = runtime.settings.entity_sync_interval_s
    if interval <= 0:
        return
    while not stop.is_set():
        try:
            build = await runtime.entities.sync_clients(tenant_id)
            if build is not None:
                log.info(
                    "client entities rebuilt",
                    extra={"collection": build.collection, "points": build.points},
                )
        except Exception:
            log.warning("client entity sync failed; will retry", exc_info=True)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)


async def serve(tenant_id: str) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    async with open_runtime() as runtime:
        beat = asyncio.create_task(_heartbeat(stop))
        sync = asyncio.create_task(_sync_entities(runtime, tenant_id, stop))
        connection = None
        while connection is None and not stop.is_set():
            try:
                connection = await connect(rabbitmq_url("ingestion"), name="ingestion-worker")
            except Exception as error:
                log.warning("broker not reachable yet: %s", error)
                await asyncio.sleep(5)
        if connection is None:
            beat.cancel()
            sync.cancel()
            return
        try:
            # Load Docling before taking a message: the first upload after a start would
            # otherwise wait for the import and the PDF models (about 1.5 minutes on the VPS).
            started = time.monotonic()
            await asyncio.to_thread(runtime.parser.warm)
            log.info("docling ready", extra={"seconds": round(time.monotonic() - started, 1)})
            channel = await connection.channel()
            worker = IngestWorker(
                runtime.ingestor, ObjectStore.from_settings("INGESTION"), runtime.db
            )
            consumer = Consumer(
                name="ingestion.ingest_requested",
                queue=QUEUE,
                handler=worker.handle,
                db=runtime.db,
                channel=channel,
            )
            await consumer.start(prefetch=runtime.settings.prefetch)
            # Admin requests (test search, activation; R20-3, R20-4) answer on their own channel,
            # so a long ingestion never blocks them.
            async with contextlib.AsyncExitStack() as stack:
                rpc = RpcServer(
                    name="ingestion.knowledge",
                    queue=KNOWLEDGE_QUEUE,
                    handler=await open_knowledge_rpc(runtime, stack),
                    channel=await connection.channel(),
                )
                await rpc.start(prefetch=4)
                log.info("ingestion worker started", extra={"queue": QUEUE, "rpc": KNOWLEDGE_QUEUE})
                await stop.wait()
                await rpc.stop()
            await consumer.stop()
        finally:
            await connection.close()
            beat.cancel()
            sync.cancel()
            log.info("ingestion worker stopped")


async def demo(
    tenant_id: str, root: Path, scopes: list[str] | None, *, store_originals: bool = False
) -> None:
    # The originals go to the clean bucket with the storage admin identity (S3_ADMIN_*), which
    # only the one-off demo job has; the worker's own identity may only read clean.
    originals = ObjectStore.from_settings("ADMIN") if store_originals else None
    async with open_runtime() as runtime:
        await ingest_demo(runtime, tenant_id, root, scopes=scopes, originals=originals)


async def entities(tenant_id: str) -> None:
    async with open_runtime() as runtime:
        for build in await runtime.entities.build_all(tenant_id):
            print(f"{build.alias}: {build.collection} ({build.points} entities)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lanyard-ingestion")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="consume ingest.requested (default)")
    demo_parser = sub.add_parser("demo", help="index data/policies and the entity lists")
    demo_parser.add_argument("--dir", type=Path, default=None, help="policies folder")
    demo_parser.add_argument("--scope", action="append", help="only this scope (repeatable)")
    demo_parser.add_argument(
        "--store-originals",
        action="store_true",
        help="also keep each original in the clean bucket, so the admin screen can open it",
    )
    sub.add_parser("entities", help="rebuild the entity collections")
    args = parser.parse_args(argv)

    service = ServiceSettings(service_name="ingestion-worker")
    configure_logging(service.service_name, service.log_level)
    init_telemetry(service.service_name)
    tenant = service.tenant_ids()[0]
    try:
        if args.command == "demo":
            asyncio.run(
                demo(
                    tenant,
                    args.dir or default_policies_dir(),
                    args.scope,
                    store_originals=args.store_originals,
                )
            )
        elif args.command == "entities":
            asyncio.run(entities(tenant))
        else:
            asyncio.run(serve(tenant))
    except EmbeddingModelMismatch as error:
        log.critical("refusing to start: %s", error)
        print(f"lanyard-ingestion: refusing to start: {error}", file=sys.stderr)
        return EXIT_MISMATCH
    return 0


if __name__ == "__main__":
    sys.exit(main())


def cli() -> None:
    """The `lanyard-ingestion` command."""
    sys.exit(main())
