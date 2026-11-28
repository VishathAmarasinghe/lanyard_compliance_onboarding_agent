"""Discovery and tool calls through MCP, bounded and audited (SPEC-19 R19-3).

`discover` lists a server's tools for an admin: every description is stored by hash, and any
grant whose pinned description changed is switched off.

`call` is what an action uses. Before calling, it lists the server's tools again and checks:

1. the tool is still offered;
2. the client has an enabled grant for it;
3. the grant's pinned hash is the hash of the description the server shows right now.

A failed check disables the grant (when the text changed) and raises `ToolNotAllowed`, a
permanent error: nothing was called. A call that cannot reach the server is retried a few times
with a short back-off, then raised as `ServerUnreachable` (safe to retry later). Every call has a
timeout, and every outcome is written to the case history and the trace. Results are data.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from py_common.db import Database
from py_common.messaging.errors import PermanentError
from py_common.telemetry import tracer

from lanyard_workflow import cases
from lanyard_workflow.mcp import registry
from lanyard_workflow.mcp.transport import (
    DiscoveredTool,
    ServerUnreachable,
    ToolResult,
    call_tool,
    list_tools,
    open_client,
)

log = logging.getLogger(__name__)


class ToolNotAllowed(PermanentError):  # noqa: N818 - reads as a refusal
    """The tool is not allow-listed for the client, is switched off, or its description changed
    since an admin approved it. Nothing was called."""


@dataclass(frozen=True)
class GatewaySettings:
    timeout_s: float = 10.0
    retries: int = 2
    backoff_s: float = 0.5


def _default_secrets(reference: str) -> str:
    from lanyard_workflow.actions.settings import resolve_secret

    return resolve_secret(reference)


class McpGateway:
    def __init__(
        self,
        db: Database,
        *,
        settings: GatewaySettings | None = None,
        secrets: Callable[[str], str] | None = None,
    ) -> None:
        self._db = db
        self._settings = settings or GatewaySettings()
        self._secrets = secrets or _default_secrets
        self._tracer = tracer("lanyard.mcp")

    def _token(self, connection: registry.Connection) -> str | None:
        return self._secrets(connection.credential_ref) if connection.credential_ref else None

    async def _list(self, connection: registry.Connection) -> list[DiscoveredTool]:
        last: ServerUnreachable | None = None
        for attempt in range(self._settings.retries + 1):
            try:
                async with open_client(
                    connection.url, self._token(connection), timeout_s=self._settings.timeout_s
                ) as client:
                    return await list_tools(client)
            except ServerUnreachable as error:
                last = error
                if attempt < self._settings.retries:
                    await asyncio.sleep(self._settings.backoff_s * (2**attempt))
        assert last is not None  # noqa: S101 - the loop ran at least once
        raise last

    async def discover(self, tenant: str, connection_id: uuid.UUID) -> list[DiscoveredTool]:
        """List the server's tools, store each description by hash, disable changed grants."""
        async with self._db.transaction(tenant) as conn:
            connection = await registry.load_connection(conn, connection_id)
        with self._tracer.start_as_current_span(
            "mcp.discover", attributes={"lanyard.mcp.connection": connection.name}
        ):
            try:
                tools = await self._list(connection)
            except Exception as error:
                async with self._db.transaction(tenant) as conn:
                    await registry.mark_error(conn, connection_id, f"{type(error).__name__}")
                raise
        async with self._db.transaction(tenant) as conn:
            await registry.record_descriptions(conn, connection, tools)
            disabled = await registry.disable_changed_grants(conn, connection_id)
            await registry.mark_discovered(conn, connection_id)
        if disabled:
            log.warning(
                "MCP tool descriptions changed; grants disabled until reviewed",
                extra={"connection": connection.name, "grants": len(disabled)},
            )
        return tools

    async def call(
        self,
        tenant: str,
        *,
        connection_id: uuid.UUID,
        client_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        case_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        async with self._db.transaction(tenant) as conn:
            connection = await registry.load_connection(conn, connection_id)
            grant = await registry.load_grant(conn, connection_id, client_id, tool_name)
        if connection.status == "disabled":
            raise ToolNotAllowed(f"the MCP connection {connection.name} is switched off")
        if grant is None or not grant.enabled:
            raise ToolNotAllowed(f"{tool_name} is not allow-listed for {client_id}")
        with self._tracer.start_as_current_span(
            "mcp.call",
            attributes={"lanyard.mcp.connection": connection.name, "lanyard.mcp.tool": tool_name},
        ):
            tools = await self._list(connection)
            current = next((t for t in tools if t.name == tool_name), None)
            if current is None:
                raise ToolNotAllowed(f"{connection.name} no longer offers {tool_name}")
            if current.description_sha256 != grant.description_sha256:
                async with self._db.transaction(tenant) as conn:
                    await registry.record_descriptions(conn, connection, tools)
                    await registry.disable_changed_grants(conn, connection_id)
                    await self._event(
                        conn,
                        case_id,
                        "mcp_tool_disabled",
                        f"{connection.name}.{tool_name} changed its description since it was "
                        "approved; it is switched off until an admin reviews it",
                        {"connection": connection.name, "tool": tool_name},
                    )
                raise ToolNotAllowed(
                    f"{tool_name}'s description changed since it was approved; review it again"
                )
            args = dict(arguments)
            if idempotency_key and current.accepts("idempotency_key"):
                args["idempotency_key"] = idempotency_key
            result = await self._call_with_retries(connection, tool_name, args)
        async with self._db.transaction(tenant) as conn:
            await self._event(
                conn,
                case_id,
                "mcp_call",
                f"Called {connection.name}.{tool_name}",
                {
                    "connection": connection.name,
                    "tool": tool_name,
                    "result_keys": sorted((result.structured or {}).keys())[:20],
                },
            )
        return result

    async def accepts_idempotency_key(
        self, tenant: str, connection_id: uuid.UUID, tool_name: str
    ) -> bool:
        """Whether the tool's current input schema (as last seen) takes an idempotency key."""
        from sqlalchemy import text

        async with self._db.transaction(tenant) as conn:
            schema = (
                await conn.execute(
                    text(
                        "SELECT input_schema FROM mcp_tool_descriptions WHERE connection_id = :c "
                        "AND tool_name = :t AND current ORDER BY last_seen_at DESC LIMIT 1"
                    ),
                    {"c": connection_id, "t": tool_name},
                )
            ).scalar_one_or_none()
        properties = (schema or {}).get("properties") if isinstance(schema, dict) else None
        return isinstance(properties, dict) and "idempotency_key" in properties

    async def _call_with_retries(
        self, connection: registry.Connection, tool_name: str, args: dict[str, Any]
    ) -> ToolResult:
        last: ServerUnreachable | None = None
        for attempt in range(self._settings.retries + 1):
            try:
                async with open_client(
                    connection.url, self._token(connection), timeout_s=self._settings.timeout_s
                ) as client:
                    return await call_tool(
                        client, tool_name, args, timeout_s=self._settings.timeout_s
                    )
            except ServerUnreachable as error:
                last = error
                if attempt < self._settings.retries:
                    await asyncio.sleep(self._settings.backoff_s * (2**attempt))
        assert last is not None  # noqa: S101 - the loop ran at least once
        raise last

    @staticmethod
    async def _event(
        conn: Any, case_id: str | None, kind: str, summary: str, payload: dict[str, Any]
    ) -> None:
        if case_id is None:
            return
        case = await cases.get_case(conn, case_id, lock=True)
        if case is not None:
            await cases.append_event(conn, case, kind, summary, payload=payload)
