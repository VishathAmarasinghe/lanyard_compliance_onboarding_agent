"""MCP connections, their tools and every call, in Postgres (SPEC-32, architecture section 19).

- A **connection** is a server an admin added: its URL, transport, the kind of sign-in and its
  non-secret settings. Secrets are sealed (`secret_sealed`, `oauth_tokens_sealed`).
- A **tool** row holds what the server shows now (the contract and its hash), the AI review's
  suggestion, and the admin's approval pinned to a hash. Sync keeps them in step:
  a new tool arrives `pending`; a changed one is `changed` (off) when it was approved; one the
  server no longer offers is `removed`. Server text is untrusted data, never a prompt.
- **Calls** are logged in `mcp_calls`: the rate limit counts them, and the screens show the last
  use.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.mcp.urlguard import host_of


class ConnectionNotFound(LookupError):  # noqa: N818 - reads as a state
    """No such MCP connection in this tenant."""


@dataclass(frozen=True)
class Connection:
    id: uuid.UUID
    tenant_id: str
    name: str
    url: str
    transport: str
    status: str
    auth_kind: str
    auth_config: dict[str, Any]
    credential_ref: str | None
    secret_sealed: str | None
    oauth_tokens_sealed: str | None
    oauth_expires_at: datetime | None

    @property
    def identity(self) -> str:
        """The server identity the pin covers: the host and this connection."""
        return f"{host_of(self.url)}|{self.id}"


@dataclass(frozen=True)
class DiscoveredTool:
    """A tool as the server lists it now (untrusted)."""

    name: str
    description: str
    input_schema: dict[str, Any]
    title: str | None = None
    output_schema: dict[str, Any] | None = None
    annotations: dict[str, Any] = field(default_factory=dict)

    @property
    def read_only_hint(self) -> bool | None:
        value = self.annotations.get("read_only_hint")
        return value if isinstance(value, bool) else None

    def accepts(self, argument: str) -> bool:
        properties = self.input_schema.get("properties")
        return isinstance(properties, dict) and argument in properties


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def contract_sha256(identity: str, tool: DiscoveredTool) -> str:
    """The pin: the server identity, the tool's name, description, input schema and hints.
    The title alone is left out: the model never sees it (decisions log, 2026-12-05)."""
    hints = {k: v for k, v in tool.annotations.items() if k != "title"}
    payload = {
        "server": identity,
        "name": tool.name,
        "description": tool.description,
        "input_schema": tool.input_schema,
        "annotations": hints,
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ToolRow:
    id: uuid.UUID
    connection_id: uuid.UUID
    name: str
    title: str | None
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    annotations: dict[str, Any]
    contract_sha256: str
    state: str
    review_status: str
    review: dict[str, Any] | None
    approved_kind: str | None
    approved_group: str | None
    approved_sha256: str | None
    context_inputs: dict[str, Any]
    timeout_s: float
    rate_per_minute: int

    @property
    def usable(self) -> bool:
        return self.state == "approved" and self.approved_sha256 == self.contract_sha256

    def accepts(self, argument: str) -> bool:
        properties = self.input_schema.get("properties")
        return isinstance(properties, dict) and argument in properties

    @property
    def summary(self) -> str | None:
        value = (self.review or {}).get("summary")
        return value if isinstance(value, str) else None


_TOOL_COLUMNS = (
    "id, connection_id, name, title, description, input_schema, output_schema, annotations, "
    "contract_sha256, state, review_status, review, approved_kind, approved_group, "
    "approved_sha256, context_inputs, timeout_s, rate_per_minute"
)


def _tool(row: Any) -> ToolRow:
    timeout = row.timeout_s
    return ToolRow(
        id=uuid.UUID(str(row.id)),
        connection_id=uuid.UUID(str(row.connection_id)),
        name=row.name,
        title=row.title,
        description=row.description,
        input_schema=dict(row.input_schema or {}),
        output_schema=dict(row.output_schema) if row.output_schema else None,
        annotations=dict(row.annotations or {}),
        contract_sha256=row.contract_sha256,
        state=row.state,
        review_status=row.review_status,
        review=dict(row.review) if row.review else None,
        approved_kind=row.approved_kind,
        approved_group=row.approved_group,
        approved_sha256=row.approved_sha256,
        context_inputs=dict(row.context_inputs or {}),
        timeout_s=float(timeout) if isinstance(timeout, Decimal | int | float) else 15.0,
        rate_per_minute=int(row.rate_per_minute),
    )


_CONNECTION_COLUMNS = (
    "id, tenant_id, name, url, transport, status, auth_kind, auth_config, credential_ref, "
    "secret_sealed, oauth_tokens_sealed, oauth_expires_at"
)


_SELECT_CONNECTION = f"SELECT {_CONNECTION_COLUMNS} FROM mcp_connections"  # noqa: S608 - constants
_SELECT_TOOL = f"SELECT {_TOOL_COLUMNS} FROM mcp_tools"  # noqa: S608 - constants


def _connection(row: Any) -> Connection:
    return Connection(
        id=uuid.UUID(str(row.id)),
        tenant_id=row.tenant_id,
        name=row.name,
        url=row.url,
        transport=row.transport,
        status=row.status,
        auth_kind=row.auth_kind,
        auth_config=dict(row.auth_config or {}),
        credential_ref=row.credential_ref,
        secret_sealed=row.secret_sealed,
        oauth_tokens_sealed=row.oauth_tokens_sealed,
        oauth_expires_at=row.oauth_expires_at,
    )


async def load_connection(
    conn: AsyncConnection, connection_id: uuid.UUID, *, lock: bool = False
) -> Connection:
    row = (
        await conn.execute(
            text(_SELECT_CONNECTION + " WHERE id = :id" + (" FOR UPDATE" if lock else "")),
            {"id": connection_id},
        )
    ).first()
    if row is None:
        raise ConnectionNotFound(f"no MCP connection {connection_id}")
    return _connection(row)


async def load_connection_by_name(conn: AsyncConnection, name: str) -> Connection | None:
    row = (
        await conn.execute(
            text(_SELECT_CONNECTION + " WHERE name = :name"),
            {"name": name},
        )
    ).first()
    return _connection(row) if row is not None else None


async def load_tool(conn: AsyncConnection, tool_id: uuid.UUID) -> ToolRow | None:
    row = (await conn.execute(text(_SELECT_TOOL + " WHERE id = :id"), {"id": tool_id})).first()
    return _tool(row) if row is not None else None


async def load_tool_by_name(
    conn: AsyncConnection, connection_id: uuid.UUID, name: str
) -> ToolRow | None:
    row = (
        await conn.execute(
            text(_SELECT_TOOL + " WHERE connection_id = :c AND name = :n"),
            {"c": connection_id, "n": name},
        )
    ).first()
    return _tool(row) if row is not None else None


async def load_tools(conn: AsyncConnection, connection_id: uuid.UUID) -> list[ToolRow]:
    rows = (
        await conn.execute(
            text(_SELECT_TOOL + " WHERE connection_id = :c ORDER BY name"),
            {"c": connection_id},
        )
    ).all()
    return [_tool(r) for r in rows]


async def switched_on(conn: AsyncConnection, tool_id: uuid.UUID, client_id: str) -> bool:
    value = (
        await conn.execute(
            text("SELECT enabled FROM tool_enablement WHERE mcp_tool_id = :t AND client_id = :c"),
            {"t": tool_id, "c": client_id},
        )
    ).scalar_one_or_none()
    return bool(value)


@dataclass(frozen=True)
class EnabledTool:
    """An approved, switched-on tool and its connection, ready for the agent or an action."""

    tool: ToolRow
    connection: Connection


async def enabled_tools(
    conn: AsyncConnection, client_id: str, *, kind: str | None = None
) -> list[EnabledTool]:
    """Approved tools switched on for the client, whose pin matches, on live connections."""
    columns = ", ".join("t." + c.strip() for c in _TOOL_COLUMNS.split(","))
    rows = (
        await conn.execute(
            text(
                f"""
                SELECT {columns}
                  FROM mcp_tools t
                  JOIN mcp_connections c ON c.id = t.connection_id
                  JOIN tool_enablement e ON e.mcp_tool_id = t.id
                 WHERE e.client_id = :client AND e.enabled
                   AND t.state = 'approved' AND t.approved_sha256 = t.contract_sha256
                   AND c.status <> 'disabled'
                   AND (CAST(:kind AS text) IS NULL OR t.approved_kind = CAST(:kind AS text))
                 ORDER BY c.name, t.name
                """  # noqa: S608 - a constant column list
            ),
            {"client": client_id, "kind": kind},
        )
    ).all()
    tools = [_tool(r) for r in rows]
    connections: dict[uuid.UUID, Connection] = {}
    for tool in tools:
        if tool.connection_id not in connections:
            connections[tool.connection_id] = await load_connection(conn, tool.connection_id)
    return [EnabledTool(tool=t, connection=connections[t.connection_id]) for t in tools]


@dataclass
class SyncResult:
    found: int = 0
    new: list[uuid.UUID] = field(default_factory=list)
    changed: list[uuid.UUID] = field(default_factory=list)
    removed: list[uuid.UUID] = field(default_factory=list)
    review: list[uuid.UUID] = field(default_factory=list)
    """Tools whose contract has no review yet: the AI review's work list."""


async def sync_tools(
    conn: AsyncConnection, connection: Connection, discovered: Sequence[DiscoveredTool]
) -> SyncResult:
    """Store what the server shows now (Loopwix `syncMcpCapabilities`):

    - new tool: `pending`, waiting for the review and an admin;
    - changed contract: an approved tool becomes `changed` (off until approved again; the
      approved contract stays for the side-by-side view); a contract that returns to the
      approved one is `approved` again;
    - gone from the server: `removed`.
    """
    result = SyncResult(found=len(discovered))
    existing = {t.name: t for t in await load_tools(conn, connection.id)}
    seen: set[str] = set()
    for tool in discovered:
        seen.add(tool.name)
        sha = contract_sha256(connection.identity, tool)
        params = {
            "t": connection.tenant_id,
            "c": connection.id,
            "name": tool.name,
            "title": tool.title,
            "description": tool.description,
            "input": json.dumps(tool.input_schema),
            "output": json.dumps(tool.output_schema) if tool.output_schema is not None else None,
            "annotations": json.dumps(tool.annotations),
            "sha": sha,
        }
        row = existing.get(tool.name)
        if row is None:
            new_id = (
                await conn.execute(
                    text(
                        """
                        INSERT INTO mcp_tools (tenant_id, connection_id, name, title,
                                               description, input_schema, output_schema,
                                               annotations, contract_sha256, state,
                                               review_status)
                        VALUES (:t, :c, :name, :title, :description, CAST(:input AS jsonb),
                                CAST(:output AS jsonb), CAST(:annotations AS jsonb), :sha,
                                'pending', 'pending')
                        RETURNING id
                        """
                    ),
                    params,
                )
            ).scalar_one()
            result.new.append(uuid.UUID(str(new_id)))
            result.review.append(uuid.UUID(str(new_id)))
            continue
        if row.contract_sha256 == sha and row.state != "removed":
            await conn.execute(
                text("UPDATE mcp_tools SET last_seen_at = now(), title = :title WHERE id = :id"),
                {"id": row.id, "title": tool.title},
            )
            if row.review_status == "pending":
                result.review.append(row.id)
            continue
        if row.approved_sha256 == sha:
            state = "approved"
        elif row.state in ("approved", "changed"):
            state = "changed"
        elif row.state == "declined":
            state = "declined"
        else:
            state = "pending"
        reviewed_for = (row.review or {}).get("for_sha256")
        review_status = "done" if reviewed_for == sha else "pending"
        await conn.execute(
            text(
                """
                UPDATE mcp_tools
                   SET title = :title, description = :description,
                       input_schema = CAST(:input AS jsonb), output_schema = CAST(:output AS jsonb),
                       annotations = CAST(:annotations AS jsonb), contract_sha256 = :sha,
                       state = :state, review_status = :review_status,
                       review_error = NULL, removed_at = NULL,
                       last_seen_at = now(), updated_at = now()
                 WHERE id = :id
                """
            ),
            {**params, "id": row.id, "state": state, "review_status": review_status},
        )
        if row.contract_sha256 != sha and state == "changed":
            result.changed.append(row.id)
        if review_status == "pending":
            result.review.append(row.id)
    for name, row in existing.items():
        if name not in seen and row.state != "removed":
            await conn.execute(
                text(
                    "UPDATE mcp_tools SET state = 'removed', removed_at = now(), "
                    "updated_at = now() WHERE id = :id"
                ),
                {"id": row.id},
            )
            result.removed.append(row.id)
    return result


async def mark_connected(
    conn: AsyncConnection,
    connection_id: uuid.UUID,
    *,
    server_name: str | None,
    server_version: str | None,
    protocol_version: str | None,
    discovered: bool,
) -> None:
    await conn.execute(
        text(
            """
            UPDATE mcp_connections
               SET status = CASE WHEN status = 'disabled' THEN status ELSE 'connected' END,
                   server_name = COALESCE(:name, server_name),
                   server_version = COALESCE(:version, server_version),
                   protocol_version = COALESCE(:protocol, protocol_version),
                   discovered_at = CASE WHEN :discovered THEN now() ELSE discovered_at END,
                   last_checked_at = now(), last_error = NULL, updated_at = now()
             WHERE id = :c
            """
        ),
        {
            "c": connection_id,
            "name": (server_name or "")[:200] or None,
            "version": (server_version or "")[:100] or None,
            "protocol": (protocol_version or "")[:50] or None,
            "discovered": discovered,
        },
    )


async def mark_state(
    conn: AsyncConnection, connection_id: uuid.UUID, state: str, error: str | None
) -> None:
    """`unreachable` or `needs_sign_in`, with the reason in plain words (never `disabled`:
    only an admin disables a connection)."""
    await conn.execute(
        text(
            """
            UPDATE mcp_connections
               SET status = CASE WHEN status = 'disabled' THEN status ELSE :state END,
                   last_error = :error, last_checked_at = now(), updated_at = now()
             WHERE id = :c
            """
        ),
        {"c": connection_id, "state": state, "error": (error or "")[:500] or None},
    )


async def record_call(
    conn: AsyncConnection,
    *,
    tenant_id: str,
    connection_id: uuid.UUID,
    tool_id: uuid.UUID | None,
    tool_name: str,
    client_id: str | None,
    case_id: str | None,
    caller: str,
    outcome: str,
    detail: str | None,
    duration_ms: int | None,
) -> None:
    await conn.execute(
        text(
            """
            INSERT INTO mcp_calls (tenant_id, connection_id, tool_id, tool_name, client_id,
                                   case_id, caller, outcome, detail, duration_ms)
            VALUES (:t, :c, :tool, :name, :client, :case, :caller, :outcome, :detail, :ms)
            """
        ),
        {
            "t": tenant_id,
            "c": connection_id,
            "tool": tool_id,
            "name": tool_name[:128],
            "client": client_id,
            "case": case_id,
            "caller": caller,
            "outcome": outcome[:50],
            "detail": (detail or "")[:500] or None,
            "ms": duration_ms,
        },
    )


async def calls_last_minute(conn: AsyncConnection, tool_id: uuid.UUID) -> int:
    return int(
        (
            await conn.execute(
                text(
                    "SELECT count(*) FROM mcp_calls WHERE tool_id = :t "
                    "AND created_at > now() - interval '1 minute' AND outcome <> 'rate_limited'"
                ),
                {"t": tool_id},
            )
        ).scalar_one()
    )


__all__ = [
    "Connection",
    "ConnectionNotFound",
    "DiscoveredTool",
    "EnabledTool",
    "SyncResult",
    "ToolRow",
    "calls_last_minute",
    "contract_sha256",
    "enabled_tools",
    "load_connection",
    "load_connection_by_name",
    "load_tool",
    "load_tool_by_name",
    "load_tools",
    "mark_connected",
    "mark_state",
    "record_call",
    "switched_on",
    "sync_tools",
]
