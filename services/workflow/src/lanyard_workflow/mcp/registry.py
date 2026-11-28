"""MCP connections, pinned descriptions and per-client grants in Postgres (SPEC-19 commits 4
and 5, architecture section 19).

- A connection is registered by an admin (URL, transport, a secret reference for its credential).
- Discovery stores every description the server shows, by its SHA-256, and marks which one is
  current. The text is untrusted data: shown to an admin, never given to a model.
- A grant lets one client use one tool, pinned to the description hash the admin approved.
  When the server's current description no longer matches the pin, the grant is disabled until
  an admin reviews the new text and approves it again (the API re-pins it).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.mcp.transport import DiscoveredTool


class ConnectionNotFound(LookupError):  # noqa: N818 - reads as a state
    """No such MCP connection in this tenant."""


@dataclass(frozen=True)
class Connection:
    id: uuid.UUID
    tenant_id: str
    name: str
    url: str
    credential_ref: str | None
    status: str


@dataclass(frozen=True)
class Grant:
    client_id: str
    tool_name: str
    description_sha256: str
    approval: str
    enabled: bool


async def load_connection(conn: AsyncConnection, connection_id: uuid.UUID) -> Connection:
    row = (
        await conn.execute(
            text(
                "SELECT id, tenant_id, name, url, credential_ref, status FROM mcp_connections "
                "WHERE id = :id"
            ),
            {"id": connection_id},
        )
    ).first()
    if row is None:
        raise ConnectionNotFound(f"no MCP connection {connection_id}")
    return Connection(
        id=uuid.UUID(str(row.id)),
        tenant_id=row.tenant_id,
        name=row.name,
        url=row.url,
        credential_ref=row.credential_ref,
        status=row.status,
    )


async def load_grant(
    conn: AsyncConnection, connection_id: uuid.UUID, client_id: str, tool_name: str
) -> Grant | None:
    row = (
        await conn.execute(
            text(
                """
                SELECT client_id, tool_name, description_sha256, approval, enabled
                  FROM mcp_tool_grants
                 WHERE connection_id = :c AND client_id = :client AND tool_name = :tool
                """
            ),
            {"c": connection_id, "client": client_id, "tool": tool_name},
        )
    ).first()
    if row is None:
        return None
    return Grant(
        client_id=row.client_id,
        tool_name=row.tool_name,
        description_sha256=row.description_sha256,
        approval=row.approval,
        enabled=bool(row.enabled),
    )


async def record_descriptions(
    conn: AsyncConnection, connection: Connection, tools: Sequence[DiscoveredTool]
) -> None:
    """Store what the server shows now; earlier texts stay, no longer current."""
    for tool in tools:
        await conn.execute(
            text(
                """
                INSERT INTO mcp_tool_descriptions (tenant_id, connection_id, tool_name,
                                                   description_sha256, description, input_schema,
                                                   read_only, current)
                VALUES (:t, :c, :name, :sha, :description, CAST(:schema AS jsonb), :ro, true)
                ON CONFLICT (connection_id, tool_name, description_sha256) DO UPDATE
                   SET current = true, last_seen_at = now(), input_schema = EXCLUDED.input_schema,
                       read_only = EXCLUDED.read_only
                """
            ),
            {
                "t": connection.tenant_id,
                "c": connection.id,
                "name": tool.name,
                "sha": tool.description_sha256,
                "description": tool.description,
                "schema": json.dumps(tool.input_schema),
                "ro": tool.read_only,
            },
        )
    pairs = [f"{t.name}\x1f{t.description_sha256}" for t in tools]
    await conn.execute(
        text(
            """
            UPDATE mcp_tool_descriptions SET current = false
             WHERE connection_id = :c AND current
               AND NOT (tool_name || chr(31) || description_sha256 = ANY(:pairs))
            """
        ),
        {"c": connection.id, "pairs": pairs},
    )


async def disable_changed_grants(conn: AsyncConnection, connection_id: uuid.UUID) -> list[Any]:
    """Switch off every grant whose pinned text is no longer what the server shows."""
    return list(
        (
            await conn.execute(
                text(
                    """
                    UPDATE mcp_tool_grants g SET enabled = false
                     WHERE g.connection_id = :c AND g.enabled
                       AND NOT EXISTS (
                           SELECT 1 FROM mcp_tool_descriptions d
                            WHERE d.connection_id = g.connection_id AND d.tool_name = g.tool_name
                              AND d.description_sha256 = g.description_sha256 AND d.current)
                    RETURNING g.client_id, g.tool_name
                    """
                ),
                {"c": connection_id},
            )
        ).all()
    )


async def mark_discovered(conn: AsyncConnection, connection_id: uuid.UUID) -> None:
    await conn.execute(
        text(
            """
            UPDATE mcp_connections
               SET status = CASE WHEN status = 'disabled' THEN status ELSE 'discovered' END,
                   discovered_at = now(), last_error = NULL
             WHERE id = :c
            """
        ),
        {"c": connection_id},
    )


async def mark_error(conn: AsyncConnection, connection_id: uuid.UUID, error: str) -> None:
    await conn.execute(
        text("UPDATE mcp_connections SET last_error = :e WHERE id = :c"),
        {"e": error[:500], "c": connection_id},
    )
