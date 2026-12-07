"""The scheduled resync (SPEC-32 section 2): every connected server's tools are listed again
when its last discovery is older than `MCP_RESYNC_HOURS` (6 by default).

It runs in the action runner, the process that holds MCP credentials, as a loop that wakes every
`MCP_RESYNC_CHECK_S`. A replica-safe claim (`FOR UPDATE SKIP LOCKED` on the connection, and a
last-checked time moved forward before the call) means two runners never list one server at once.
A drift found here switches the tool off and asks for the AI review, as an admin's *Discover*
does.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Iterable

from py_common.db import Database
from sqlalchemy import text

from lanyard_workflow.mcp.gateway import McpGateway

log = logging.getLogger(__name__)


async def due_connections(db: Database, tenant: str, hours: float) -> list[uuid.UUID]:
    """Claim the connections whose tools are due to be listed again."""
    async with db.transaction(tenant) as conn:
        rows = (
            await conn.execute(
                text(
                    """
                    SELECT id FROM mcp_connections
                     WHERE status IN ('connected', 'unreachable')
                       AND COALESCE(discovered_at, created_at)
                           < now() - CAST(:h AS double precision) * interval '1 hour'
                       AND COALESCE(last_checked_at, created_at) < now() - interval '10 minutes'
                     ORDER BY discovered_at NULLS FIRST
                     LIMIT 20
                       FOR UPDATE SKIP LOCKED
                    """
                ),
                {"h": hours},
            )
        ).all()
        ids = [uuid.UUID(str(r.id)) for r in rows]
        if ids:
            await conn.execute(
                text("UPDATE mcp_connections SET last_checked_at = now() WHERE id = ANY(:ids)"),
                {"ids": ids},
            )
    return ids


async def resync_once(db: Database, gateway: McpGateway, tenants: Iterable[str]) -> int:
    done = 0
    for tenant in tenants:
        for connection_id in await due_connections(db, tenant, gateway.settings.resync_hours):
            try:
                outcome = await gateway.discover(tenant, connection_id)
            except Exception:
                log.exception("MCP resync failed", extra={"connection": str(connection_id)})
                continue
            done += 1
            log.info(
                "MCP tools listed again",
                extra={
                    "connection": str(connection_id),
                    "state": outcome.state,
                    "changed": len(outcome.sync.changed),
                },
            )
    return done


async def resync_loop(
    db: Database, gateway: McpGateway, tenants: Iterable[str], stop: asyncio.Event
) -> None:
    tenants = list(tenants)
    while not stop.is_set():
        try:
            await resync_once(db, gateway, tenants)
        except Exception:
            log.exception("MCP resync pass failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=gateway.settings.resync_check_s)


__all__ = ["due_connections", "resync_loop", "resync_once"]
