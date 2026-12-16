"""Discovery and every MCP tool call, checked, bounded and logged (SPEC-32 sections 2 and 4,
ADR-0050).

`discover` lists a server's tools for an admin (or the 6-hourly resync), stores what changed
(`registry.sync_tools`), records the server's name and protocol, and asks for the AI review of
new and changed tools through the outbox (`mcp.review.requested`).

`call` is the only way anything calls a tool. Before calling, in this order:

1. the tool is approved and not removed (`state = approved`);
2. it is switched on for the case's client;
3. the caller matches the kind: the agent and the copilot call **read** tools only; a **write**
   tool runs only from the outbox (`caller = action`), never from a model (rule 8);
4. the rate limit (per tool, per minute) and the run's call budget allow it;
5. the URL passes the guard, and the sign-in is valid (an OAuth token refreshes once);
6. the server still offers the tool, and its contract hash is the pinned one. A drift marks the
   tool `changed` and refuses the call: nothing reaches the tool.

A refusal is `ToolNotAllowed` (permanent: nothing was called). A server that cannot be reached is
retried a few times with a short back-off, then raised as `ServerUnreachable` (safe to retry).
Every outcome is written to `mcp_calls`, and calls an action makes to the case history.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from lanyard_contracts.events import McpReviewRequested, build_envelope
from py_common.db import Database
from py_common.masking import mask
from py_common.messaging.errors import PermanentError
from py_common.outbox import write_outbox
from py_common.telemetry import set_attributes, tracer
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.mcp import registry
from lanyard_workflow.mcp.auth import CredentialStore, NeedsSignIn, SecretsUnavailable
from lanyard_workflow.mcp.registry import Connection, DiscoveredTool, SyncResult, ToolRow
from lanyard_workflow.mcp.sealing import TokenKeyMissing
from lanyard_workflow.mcp.settings import McpSettings
from lanyard_workflow.mcp.transport import (
    AuthFailed,
    CallFailed,
    McpError,
    ServerInfo,
    ServerUnreachable,
    Target,
    ToolError,
    ToolResult,
    call_tool,
    list_tools,
    open_client,
    server_info,
)

log = logging.getLogger(__name__)

CALLERS = frozenset({"agent", "copilot", "action", "admin"})
MODEL_CALLERS = frozenset({"agent", "copilot"})


class ToolNotAllowed(PermanentError):  # noqa: N818 - reads as a refusal
    """The call was refused before it reached the tool; the message says why, plainly."""


class RateLimited(McpError):  # noqa: N818 - reads as a state
    """The tool's per-minute limit, or the run's call budget, is used up. Nothing was sent."""


@dataclass
class CallBudget:
    """Outside calls one agent run or copilot turn may make."""

    limit: int
    used: int = 0

    def take(self) -> bool:
        if self.used >= self.limit:
            return False
        self.used += 1
        return True


@dataclass(frozen=True)
class DiscoverOutcome:
    connection_id: uuid.UUID
    state: str
    sync: SyncResult = field(default_factory=SyncResult)
    error: str | None = None
    review_requested: bool = False


def _plain(error: BaseException) -> str:
    return mask(str(error))[:300] or type(error).__name__


class McpGateway:
    def __init__(
        self,
        db: Database,
        settings: McpSettings | None = None,
        *,
        store: CredentialStore | None = None,
        secrets: Callable[[str], str] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._db = db
        self.settings = settings or McpSettings()
        self.store = store or CredentialStore(db, self.settings, secrets=secrets)
        self._clock = clock
        self._tracer = tracer("lanyard.mcp")
        self._pins: dict[uuid.UUID, tuple[float, dict[str, str]]] = {}

    # ---------------------------------------------------------------------------- shared

    async def target(self, connection: Connection, timeout_s: float | None = None) -> Target:
        credentials = await self.store.credentials(connection)
        return Target(
            url=connection.url,
            transport=connection.transport,
            headers=credentials.headers,
            auth=credentials.auth,
            timeout_s=timeout_s or self.settings.timeout_s,
        )

    async def _with_retries(self, run: Callable[[], Any]) -> Any:
        last: ServerUnreachable | None = None
        for attempt in range(self.settings.retries + 1):
            try:
                return await run()
            except ServerUnreachable as error:
                last = error
                if attempt < self.settings.retries:
                    await asyncio.sleep(self.settings.backoff_s * (2**attempt))
        assert last is not None  # noqa: S101 - the loop ran at least once
        raise last

    async def _mark(self, tenant: str, connection: Connection, error: BaseException) -> str:
        if isinstance(error, NeedsSignIn | AuthFailed | SecretsUnavailable):
            state = "needs_sign_in"
            message = (
                "The sign-in expired and could not be renewed; sign in again."
                if isinstance(error, NeedsSignIn)
                else "The server refused the sign-in; check the token, key or headers."
                if isinstance(error, AuthFailed)
                else "The connection's secret cannot be opened; enter it again."
            )
        else:
            state = "unreachable"
            message = f"The server could not be reached: {_plain(error)}"
        async with self._db.transaction(tenant) as conn:
            await registry.mark_state(conn, connection.id, state, message)
        return message

    # ------------------------------------------------------------------------- discover

    async def discover(
        self, tenant: str, connection_id: uuid.UUID, *, request_review: bool = True
    ) -> DiscoverOutcome:
        """List the server's tools and store what changed; ask for the AI review."""
        async with self._db.transaction(tenant) as conn:
            connection = await registry.load_connection(conn, connection_id)
        if connection.status == "disabled":
            return DiscoverOutcome(connection.id, "disabled", error="The connection is disabled.")
        with self._tracer.start_as_current_span(
            "mcp.discover", attributes={"lanyard.mcp.connection": connection.name}
        ) as span:
            try:
                info, tools = await self._with_retries(lambda: self._list(connection))
            except TokenKeyMissing:
                raise
            except (McpError, SecretsUnavailable) as error:
                message = await self._mark(tenant, connection, error)
                set_attributes(span, {"lanyard.mcp.outcome": type(error).__name__})
                async with self._db.transaction(tenant) as conn:
                    state = (await registry.load_connection(conn, connection.id)).status
                return DiscoverOutcome(connection.id, state, error=message)
            async with self._db.transaction(tenant) as conn:
                result = await registry.sync_tools(conn, connection, tools)
                await registry.mark_connected(
                    conn,
                    connection.id,
                    server_name=info.name,
                    server_version=info.version,
                    protocol_version=info.protocol_version,
                    discovered=True,
                )
                requested = False
                if request_review and result.review:
                    await request_tool_review(conn, tenant, connection.id, result.review)
                    requested = True
            set_attributes(
                span,
                {
                    "lanyard.mcp.tools": len(tools),
                    "lanyard.mcp.new": len(result.new),
                    "lanyard.mcp.changed": len(result.changed),
                    "lanyard.mcp.removed": len(result.removed),
                },
            )
        self._pins.pop(connection.id, None)
        if result.changed:
            log.warning(
                "MCP tools changed; switched off until approved again",
                extra={"connection": connection.name, "tools": len(result.changed)},
            )
        return DiscoverOutcome(connection.id, "connected", sync=result, review_requested=requested)

    async def _list(self, connection: Connection) -> tuple[ServerInfo, list[DiscoveredTool]]:
        target = await self.target(connection)
        async with open_client(target, self.settings) as client:
            return server_info(client), await list_tools(client)

    # ----------------------------------------------------------------------------- call

    async def call(
        self,
        tenant: str,
        *,
        client_id: str,
        caller: str,
        arguments: dict[str, Any],
        tool_id: uuid.UUID | None = None,
        connection_id: uuid.UUID | None = None,
        tool_name: str | None = None,
        case_id: str | None = None,
        idempotency_key: str | None = None,
        budget: CallBudget | None = None,
    ) -> ToolResult:
        if caller not in CALLERS:
            raise ValueError(f"unknown MCP caller {caller}")
        async with self._db.transaction(tenant) as conn:
            tool, connection = await self._load(conn, tool_id, connection_id, tool_name)
            refusal = await self._refusal(conn, tool, connection, client_id, caller)
            if (
                refusal is None
                and await registry.calls_last_minute(conn, tool.id) >= tool.rate_per_minute
            ):
                refusal = (
                    "rate_limited",
                    f"{tool.name} reached its limit of {tool.rate_per_minute} calls a minute",
                )
            if refusal is None and budget is not None and not budget.take():
                refusal = ("rate_limited", f"this run used its {budget.limit} outside calls")
        record = _Recorder(self._db, tenant, connection, tool, client_id, case_id, caller)
        if refusal is not None:
            outcome, message = refusal
            await record(outcome, message, None)
            if outcome == "rate_limited":
                raise RateLimited(message)
            raise ToolNotAllowed(message)
        args = dict(arguments)
        if idempotency_key and tool.accepts("idempotency_key"):
            args["idempotency_key"] = idempotency_key
        started = time.monotonic()
        with self._tracer.start_as_current_span(
            "mcp.call",
            attributes={
                "lanyard.mcp.connection": connection.name,
                "lanyard.mcp.tool": tool.name,
                "lanyard.mcp.caller": caller,
            },
        ) as span:
            try:
                result: ToolResult = await self._with_retries(
                    lambda: self._call_once(tenant, connection, tool, args)
                )
            except TokenKeyMissing:
                # This process cannot open secrets: its setup, not the connection's sign-in.
                await record("failed", "MCP_TOKEN_KEY is not set in this process", _ms(started))
                raise CallFailed("MCP secrets cannot be opened here (MCP_TOKEN_KEY)") from None
            except ToolNotAllowed as error:
                await record("refused", str(error), _ms(started))
                set_attributes(span, {"lanyard.mcp.outcome": "refused"})
                raise
            except TimeoutError:
                await record("timeout", f"no answer within {tool.timeout_s:g}s", _ms(started))
                set_attributes(span, {"lanyard.mcp.outcome": "timeout"})
                raise CallFailed(f"{tool.name} did not answer within {tool.timeout_s:g}s") from None
            except (McpError, SecretsUnavailable) as error:
                outcome = {
                    ServerUnreachable: "unreachable",
                    ToolError: "tool_error",
                    NeedsSignIn: "needs_sign_in",
                    AuthFailed: "needs_sign_in",
                    SecretsUnavailable: "needs_sign_in",
                }.get(type(error), "failed")
                if outcome in ("needs_sign_in", "unreachable"):
                    await self._mark(tenant, connection, error)
                await record(outcome, _plain(error), _ms(started))
                set_attributes(span, {"lanyard.mcp.outcome": outcome})
                raise
            set_attributes(span, {"lanyard.mcp.outcome": "ok"})
        await record(
            "ok",
            "keys: " + ", ".join(sorted((result.structured or {}).keys())[:20]),
            _ms(started),
        )
        return result

    async def _load(
        self,
        conn: AsyncConnection,
        tool_id: uuid.UUID | None,
        connection_id: uuid.UUID | None,
        tool_name: str | None,
    ) -> tuple[ToolRow, Connection]:
        tool: ToolRow | None
        if tool_id is not None:
            tool = await registry.load_tool(conn, tool_id)
        elif connection_id is not None and tool_name is not None:
            tool = await registry.load_tool_by_name(conn, connection_id, tool_name)
        else:
            raise ValueError("call needs a tool_id, or a connection_id and a tool_name")
        if tool is None:
            raise ToolNotAllowed("the tool is not known; discover the server's tools first")
        return tool, await registry.load_connection(conn, tool.connection_id)

    @staticmethod
    async def _refusal(
        conn: AsyncConnection,
        tool: ToolRow,
        connection: Connection,
        client_id: str,
        caller: str,
    ) -> tuple[str, str] | None:
        if connection.status == "disabled":
            return ("refused", f"the MCP connection {connection.name} is disabled")
        if tool.state == "removed":
            return ("refused", f"{connection.name} no longer offers {tool.name}")
        if tool.state != "approved" or tool.approved_sha256 != tool.contract_sha256:
            return ("refused", f"{tool.name} is not approved (it is {tool.state})")
        if not await registry.switched_on(conn, tool.id, client_id):
            return ("refused", f"{tool.name} is not switched on for {client_id}")
        if caller in MODEL_CALLERS and tool.approved_kind != "read":
            return ("refused", f"{tool.name} is a write tool; it runs only as a mapped action")
        if caller == "action" and tool.approved_kind != "write":
            return ("refused", f"{tool.name} is a read tool; actions run write tools only")
        return None

    async def _call_once(
        self, tenant: str, connection: Connection, tool: ToolRow, args: dict[str, Any]
    ) -> ToolResult:
        target = await self.target(connection, tool.timeout_s)
        async with (
            asyncio.timeout(tool.timeout_s + 5),
            open_client(target, self.settings) as client,
        ):
            if not self._pin_fresh(connection.id, tool):
                listed = await list_tools(client)
                current = {t.name: registry.contract_sha256(connection.identity, t) for t in listed}
                self._pins[connection.id] = (self._clock(), current)
                if current.get(tool.name) != tool.approved_sha256:
                    await self._drifted(tenant, connection, listed, tool)
            return await call_tool(
                client,
                tool.name,
                args,
                timeout_s=tool.timeout_s,
                max_chars=self.settings.max_result_chars,
            )

    def _pin_fresh(self, connection_id: uuid.UUID, tool: ToolRow) -> bool:
        cached = self._pins.get(connection_id)
        if cached is None:
            return False
        at, shas = cached
        if self._clock() - at > self.settings.pin_cache_s:
            return False
        return shas.get(tool.name) == tool.approved_sha256

    async def _drifted(
        self,
        tenant: str,
        connection: Connection,
        listed: list[DiscoveredTool],
        tool: ToolRow,
    ) -> None:
        """The server no longer shows what was approved: store it, refuse the call."""
        self._pins.pop(connection.id, None)
        async with self._db.transaction(tenant) as conn:
            result = await registry.sync_tools(conn, connection, listed)
            if result.review:
                await request_tool_review(conn, tenant, connection.id, result.review)
        offered = any(t.name == tool.name for t in listed)
        raise ToolNotAllowed(
            f"{tool.name} changed since it was approved; it is off until an admin approves it again"
            if offered
            else f"{connection.name} no longer offers {tool.name}"
        )

    async def accepts_idempotency_key(
        self, tenant: str, connection_id: uuid.UUID, tool_name: str
    ) -> bool:
        async with self._db.transaction(tenant) as conn:
            tool = await registry.load_tool_by_name(conn, connection_id, tool_name)
        return tool is not None and tool.accepts("idempotency_key")


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


@dataclass
class _Recorder:
    db: Database
    tenant: str
    connection: Connection
    tool: ToolRow
    client_id: str
    case_id: str | None
    caller: str

    async def __call__(self, outcome: str, detail: str | None, duration_ms: int | None) -> None:
        async with self.db.transaction(self.tenant) as conn:
            await registry.record_call(
                conn,
                tenant_id=self.tenant,
                connection_id=self.connection.id,
                tool_id=self.tool.id,
                tool_name=self.tool.name,
                client_id=self.client_id,
                case_id=self.case_id,
                caller=self.caller,
                outcome=outcome,
                detail=mask(detail or ""),
                duration_ms=duration_ms,
            )
            # An action's call is part of the case's story; the agent's and the copilot's
            # calls are in their run trail and turn steps (a case event would bump the case
            # version under a running pass).
            if self.caller == "action" and self.case_id is not None:
                case = await cases.get_case(conn, self.case_id, lock=True)
                if case is not None:
                    await cases.append_event(
                        conn,
                        case,
                        "mcp_call" if outcome == "ok" else "mcp_call_failed",
                        f"Called {self.connection.name}.{self.tool.name}: {outcome}",
                        payload={
                            "connection": self.connection.name,
                            "tool": self.tool.name,
                            "outcome": outcome,
                        },
                    )


async def request_tool_review(
    conn: AsyncConnection, tenant: str, connection_id: uuid.UUID, tool_ids: list[uuid.UUID]
) -> None:
    """Ask the knowledge role to review these tools (`mcp.review.requested`)."""
    ids = sorted({str(t) for t in tool_ids})[:200]
    envelope = build_envelope(
        McpReviewRequested(connection_id=connection_id, tool_ids=[uuid.UUID(i) for i in ids]),
        tenant_id=tenant,
        idempotency_key=f"mcp.review:{connection_id}:{uuid.uuid4()}",
    )
    await write_outbox(conn, envelope)


def summarise(result: ToolResult) -> str:
    """The result as compact text for logs and steps (masked)."""
    if result.structured is not None:
        return mask(json.dumps(result.structured, default=str))[:500]
    return mask(result.text)[:500]


__all__ = [
    "CallBudget",
    "DiscoverOutcome",
    "McpGateway",
    "RateLimited",
    "ToolNotAllowed",
    "request_tool_review",
    "summarise",
]
