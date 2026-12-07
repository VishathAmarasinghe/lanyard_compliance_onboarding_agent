"""The workflow process: `python -m lanyard_workflow` (the `lanyard-workflow` command).

`WORKFLOW_ROLE=intake` consumes `case.files_ready`: it matches each settled upload to a case and
queues the case on its lane. `WORKFLOW_ROLE=lane` with `WORKFLOW_LANE=urgent|normal|bulk` is
one lane's worker pool: it runs case graphs, with a per-client cap (R09-4). Each pool is its own
container, so the urgent lane always has reserved consumers. `WORKFLOW_ROLE=decisions` consumes
people's decisions, client sign-offs and fired timers, and resumes each paused case (SPEC-16,
SPEC-18). `WORKFLOW_ROLE=knowledge` answers the knowledge test agent's questions
(`knowledge.chat.requested`, SPEC-31) and the case copilot's (`case.chat.requested`, SPEC-35),
drafts client rules from policy (`rules.draft.requested`, SPEC-36) and reviews MCP tools with AI
(`mcp.review.requested`, SPEC-32), on separate queues over one shared model layer. The intake role
also answers `rpc.people`.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import signal
import sys

from py_common.db import Database
from py_common.llm import EmbeddingModelMismatch
from py_common.log import configure_logging
from py_common.messaging.connection import connect
from py_common.messaging.consumer import BaseConsumer, Consumer
from py_common.messaging.rpc import RpcServer
from py_common.settings import ServiceSettings, postgres_url, rabbitmq_url
from py_common.telemetry import init_telemetry
from valkey.asyncio import Valkey

from lanyard_workflow import heartbeat
from lanyard_workflow.agent.verifier import Verifier
from lanyard_workflow.case_chat import QUEUE as CASE_CHAT_QUEUE
from lanyard_workflow.checking import AgentChecker, Checker, StubChecker
from lanyard_workflow.checkpoints import checkpointer
from lanyard_workflow.graph import CaseNodes, build_case_graph
from lanyard_workflow.intake import handle_files_ready
from lanyard_workflow.knowledge_chat import QUEUE as KNOWLEDGE_CHAT_QUEUE
from lanyard_workflow.lanes import LaneConsumer, ValkeySemaphore
from lanyard_workflow.mcp.review import QUEUE as MCP_REVIEW_QUEUE
from lanyard_workflow.people.rpc import QUEUE as PEOPLE_QUEUE
from lanyard_workflow.people.rpc import PeopleRpc
from lanyard_workflow.rule_drafts import QUEUE as RULE_DRAFT_QUEUE
from lanyard_workflow.runner import CaseRunner, handle_case_message
from lanyard_workflow.settings import ValkeySettings, WorkflowSettings
from lanyard_workflow.vectors import check_embedding_stamps

log = logging.getLogger("lanyard_workflow")

HEARTBEAT_FILE = heartbeat.WORKFLOW


async def _heartbeat(stop: asyncio.Event) -> None:
    while not stop.is_set():
        HEARTBEAT_FILE.touch()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=10)


async def serve() -> None:
    settings = WorkflowSettings()
    suffix = settings.lane.value if settings.role == "lane" else settings.role
    name = f"workflow-{suffix}"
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
        consumers: list[BaseConsumer | RpcServer] = []
        if settings.role == "intake":
            consumers.append(
                Consumer(
                    name="workflow.files_ready",
                    queue="case.files_ready",
                    handler=handle_files_ready,
                    db=db,
                    channel=channel,
                )
            )
            # People written from the app (SPEC-31): the intake role holds the identity keys
            # the roster importer uses, so both write candidates the same way.
            consumers.append(
                RpcServer(
                    name="workflow.people",
                    queue=PEOPLE_QUEUE,
                    handler=PeopleRpc(db),
                    channel=await connection.channel(),
                )
            )
        elif settings.role == "knowledge":
            from lanyard_workflow.agent.settings import AgentSettings
            from lanyard_workflow.case_chat.consumer import build_case_chat
            from lanyard_workflow.chat.services import open_chat_services
            from lanyard_workflow.knowledge_chat.consumer import build_knowledge_chat
            from lanyard_workflow.mcp.review import build_reviews
            from lanyard_workflow.rule_drafts.consumer import build_rule_drafts

            services = await stack.enter_async_context(open_chat_services())
            chat = build_knowledge_chat(db, services)
            consumers.append(
                Consumer(
                    name="workflow.knowledge_chat",
                    queue=KNOWLEDGE_CHAT_QUEUE,
                    handler=chat.handle,
                    db=db,
                    channel=channel,
                )
            )
            # The case copilot (SPEC-35): its own queue and channel, so a case question never
            # waits behind a knowledge test question, and no new process is needed.
            copilot = build_case_chat(db, services)
            consumers.append(
                Consumer(
                    name="workflow.case_chat",
                    queue=CASE_CHAT_QUEUE,
                    handler=copilot.handle,
                    db=db,
                    channel=await connection.channel(),
                )
            )
            # Rule drafts from a client's policy (SPEC-36): their own queue and channel, so a
            # long draft never holds up a question.
            drafts = build_rule_drafts(db, services)
            consumers.append(
                Consumer(
                    name="workflow.rule_drafts",
                    queue=RULE_DRAFT_QUEUE,
                    handler=drafts.handle,
                    db=db,
                    channel=await connection.channel(),
                )
            )
            # The AI review of MCP tools an admin discovered (SPEC-32, ADR-0051): a suggestion
            # per tool, never an approval.
            reviews = build_reviews(db, services.layer, AgentSettings().prompts_dir)
            consumers.append(
                Consumer(
                    name="workflow.mcp_review",
                    queue=MCP_REVIEW_QUEUE,
                    handler=reviews.handle,
                    db=db,
                    channel=await connection.channel(),
                )
            )
        else:
            saver = await stack.enter_async_context(checkpointer(max_size=settings.db_pool_size))
            checker: Checker
            if settings.agent:
                from lanyard_agent_tools import REGISTRY
                from lanyard_tool_registry import sync_tools

                from lanyard_workflow.agent.runtime import open_agent_runtime

                runtime = await stack.enter_async_context(open_agent_runtime(db))
                for tenant in service.tenant_ids():
                    async with db.transaction(tenant) as conn:
                        await sync_tools(conn, REGISTRY)
                checker = AgentChecker(
                    db,
                    runtime.harness,
                    runtime.services,
                    verifier=Verifier(
                        runtime.layer, prompts_dir=runtime.harness.settings.prompts_dir
                    ),
                )
            else:
                log.warning("WORKFLOW_AGENT is off: every case with documents goes to a person")
                checker = StubChecker(db)
            nodes = CaseNodes(db, checker=checker, coordinator_channel=settings.coordinator_channel)
            graph = build_case_graph(nodes, saver)
            runner = CaseRunner(db, graph)
            if settings.role == "decisions":
                from lanyard_workflow.review.consumer import (
                    handle_review_decided,
                    handle_signoff_decided,
                    handle_timer_fired,
                )

                for queue, handler in (
                    ("case.review_decided", handle_review_decided),
                    ("case.signoff_decided", handle_signoff_decided),
                    ("case.timer_fired", handle_timer_fired),
                ):
                    consumers.append(
                        Consumer(
                            name=f"workflow.{queue.removeprefix('case.')}",
                            queue=queue,
                            handler=functools.partial(handler, runner, db),
                            db=db,
                            channel=await connection.channel(),
                        )
                    )
            else:
                valkey_settings = ValkeySettings()
                valkey = Valkey(
                    host=valkey_settings.host,
                    port=valkey_settings.port,
                    username=valkey_settings.username,
                    password=valkey_settings.workflow_password.get_secret_value(),
                )
                stack.push_async_callback(valkey.aclose)
                consumers.append(
                    LaneConsumer(
                        lane=settings.lane,
                        handler=functools.partial(handle_case_message, runner),
                        db=db,
                        channel=channel,
                        semaphore=ValkeySemaphore(valkey),
                        client_cap=settings.client_cap(settings.lane),
                        lease_seconds=settings.lease_seconds,
                    )
                )
        for consumer in consumers:
            await consumer.start(prefetch=settings.prefetch)
        log.info(
            "workflow started",
            extra={"role": settings.role, "queues": [c.queue_name for c in consumers]},
        )
        await stop.wait()
        for consumer in consumers:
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
    return heartbeat.is_fresh(HEARTBEAT_FILE, max_age_s)


if __name__ == "__main__":
    main()
