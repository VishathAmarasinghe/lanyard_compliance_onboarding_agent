"""The action runner process: `python -m lanyard_workflow.actions` (the `lanyard-actions`
command). Consumes `action.requested` and performs each outbound action exactly once, and
answers admins' MCP requests (tool discovery on `rpc.mcp.discover`, OAuth sign-in on
`rpc.mcp.oauth`, SPEC-32) and hand-off tests on `rpc.actions.test` (SPEC-31), and lists every
connected MCP server's tools again every few hours (the resync)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

from lanyard_contracts.common import ActionType
from py_common.db import Database
from py_common.log import configure_logging
from py_common.messaging.connection import connect
from py_common.messaging.consumer import Consumer
from py_common.messaging.rpc import RpcServer
from py_common.settings import ServiceSettings, postgres_url, rabbitmq_url
from py_common.telemetry import init_telemetry

from lanyard_workflow import heartbeat
from lanyard_workflow.actions.adapters.base import ActionAdapter
from lanyard_workflow.actions.adapters.client_system import ClientSystemAdapter
from lanyard_workflow.actions.adapters.email import email_adapter
from lanyard_workflow.actions.adapters.record import SaveRecordAdapter
from lanyard_workflow.actions.adapters.sheet import SheetAdapter
from lanyard_workflow.actions.adapters.slack import SlackAdapter
from lanyard_workflow.actions.mailbox import MailboxStore, token_key
from lanyard_workflow.actions.runner import ActionRunner
from lanyard_workflow.actions.settings import ActionSettings, resolve_secret
from lanyard_workflow.actions.test_send import QUEUE as TEST_QUEUE
from lanyard_workflow.actions.test_send import HandoffTestRpc
from lanyard_workflow.mcp.gateway import McpGateway
from lanyard_workflow.mcp.oauth import OAuthFlow
from lanyard_workflow.mcp.resync import resync_loop
from lanyard_workflow.mcp.rpc import OAUTH_QUEUE, DiscoverRpc, OAuthRpc
from lanyard_workflow.mcp.rpc import QUEUE as DISCOVER_QUEUE
from lanyard_workflow.mcp.settings import McpSettings

log = logging.getLogger("lanyard_workflow.actions")

QUEUE = "action.requested"
HEARTBEAT_FILE = heartbeat.ACTIONS


def mailbox_store(db: Database, settings: ActionSettings) -> MailboxStore | None:
    """The connected mailbox (SPEC-28); not needed when every email goes to Mailpit."""
    if settings.email_transport == "smtp":
        return None
    return MailboxStore(
        db, token_key(resolve_secret(settings.mailbox_token_key, settings.secrets_dir))
    )


def build_adapters(
    db: Database, settings: ActionSettings, gateway: McpGateway | None = None
) -> tuple[dict[ActionType, ActionAdapter], SlackAdapter]:
    slack = SlackAdapter(
        webhook_url=settings.slack_webhook_url if settings.slack_mode == "webhook" else None,
        timeout_s=settings.slack_timeout_s,
    )
    adapters: dict[ActionType, ActionAdapter] = {
        ActionType.SAVE_RECORD: SaveRecordAdapter(db),
        ActionType.SEND_EMAIL: email_adapter(settings, mailbox_store(db, settings)),
        ActionType.NOTIFY_SLACK: slack,
        ActionType.APPEND_SHEET_ROW: SheetAdapter(settings),
        ActionType.UPDATE_CLIENT_SYSTEM: ClientSystemAdapter(gateway or McpGateway(db)),
    }
    return adapters, slack


async def _heartbeat(stop: asyncio.Event) -> None:
    while not stop.is_set():
        HEARTBEAT_FILE.touch()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=10)


async def serve() -> None:
    service = ServiceSettings(service_name="action-runner")
    configure_logging(service.service_name, service.log_level)
    init_telemetry(service.service_name)
    settings = ActionSettings()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    beat = asyncio.create_task(_heartbeat(stop))
    db = Database(postgres_url("WORKFLOW"), pool_size=max(4, settings.prefetch * 3))
    connection = None
    while connection is None and not stop.is_set():
        try:
            connection = await connect(rabbitmq_url("workflow"), name="action-runner")
        except Exception as error:
            log.warning("broker not reachable yet: %s", error)
            await asyncio.sleep(5)
    if connection is None:
        beat.cancel()
        return
    gateway = McpGateway(db, McpSettings())
    adapters, slack = build_adapters(db, settings, gateway)
    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(db.dispose)
        stack.push_async_callback(connection.close)
        stack.push_async_callback(slack.aclose)
        channel = await connection.channel()
        consumer = Consumer(
            name="actions.runner",
            queue=QUEUE,
            handler=ActionRunner(
                db, adapters, coordinator_channel=settings.coordinator_slack_channel
            ).handle,
            db=db,
            channel=channel,
        )
        await consumer.start(prefetch=settings.prefetch)
        # Admins discover a client system's MCP tools through here (SPEC-20, ADR-0040): the
        # action runner is the only process that talks to client systems.
        discover = RpcServer(
            name="actions.mcp_discover",
            queue=DISCOVER_QUEUE,
            handler=DiscoverRpc(gateway),
            channel=await connection.channel(),
        )
        await discover.start(prefetch=2)
        # An admin's OAuth sign-in for an MCP connection: start, then finish from the callback.
        oauth = RpcServer(
            name="actions.mcp_oauth",
            queue=OAUTH_QUEUE,
            handler=OAuthRpc(OAuthFlow(db, gateway.store), gateway),
            channel=await connection.channel(),
        )
        await oauth.start(prefetch=2)
        resync = asyncio.create_task(resync_loop(db, gateway, service.tenant_ids(), stop))
        # *Send test* on a client's hand-off settings (SPEC-31): one synthetic message.
        handoff_test = RpcServer(
            name="actions.handoff_test",
            queue=TEST_QUEUE,
            handler=HandoffTestRpc(db, adapters),
            channel=await connection.channel(),
        )
        await handoff_test.start(prefetch=2)
        log.info(
            "action runner started",
            extra={"queue": QUEUE, "rpc": DISCOVER_QUEUE, "email": settings.email_transport},
        )
        await stop.wait()
        resync.cancel()
        await handoff_test.stop()
        await oauth.stop()
        await discover.stop()
        await consumer.stop()
    beat.cancel()
    log.info("action runner stopped")


def main() -> None:
    asyncio.run(serve())


def heartbeat_is_fresh(max_age_s: float = 60.0) -> bool:
    return heartbeat.is_fresh(HEARTBEAT_FILE, max_age_s)


if __name__ == "__main__":
    main()
