"""`update_client_system`: a call to an allow-listed tool on the client's MCP server, such as
Orbit's `create_ticket` (SPEC-19 commit 6, R19-3).

The gateway checks the client's grant and the tool's pinned description before every call, and
bounds it with a timeout and a few quick retries. Outcomes, for the action runner:

- the server could not be reached: `NotPerformed` (nothing happened; safe to retry);
- the tool is not allowed, or its description changed: a permanent refusal, nothing called;
- the tool said it failed: a permanent refusal (a retry would repeat the same call);
- anything after the request was sent: unknown, and the next attempt reconciles.

Reconciling repeats the call only when the tool takes an `idempotency_key` (Orbit's
`create_ticket` returns the ticket the key created the first time); otherwise the outcome stays
unknown for a person, so a ticket is never opened twice.
"""

from __future__ import annotations

from lanyard_contracts.common import ActionType
from lanyard_contracts.events import UpdateClientSystemAction
from py_common.messaging.errors import PermanentError

from lanyard_workflow.actions.adapters.base import (
    ActionContext,
    AdapterConfigError,
    AdapterResult,
    CaseContext,
    NotPerformed,
)
from lanyard_workflow.mcp.gateway import McpGateway
from lanyard_workflow.mcp.transport import ServerUnreachable, ToolError, ToolResult


class ToolRefused(PermanentError):  # noqa: N818 - reads as a refusal
    """The client's system answered that the call failed."""


def _result(result: ToolResult) -> AdapterResult:
    data = result.structured or {}
    external = data.get("ticket_id") or data.get("id")
    details = {"result": result.text[:300]} if result.text else {}
    if data.get("created") is False:
        details["note"] = "the ticket already existed for this action"
    return AdapterResult(external_id=str(external) if external else None, details=details)


class ClientSystemAdapter:
    action_type = ActionType.UPDATE_CLIENT_SYSTEM

    def __init__(self, gateway: McpGateway | None) -> None:
        self._gateway = gateway

    async def _call(
        self, ctx: ActionContext, action: UpdateClientSystemAction, case: CaseContext
    ) -> ToolResult:
        if self._gateway is None:
            raise AdapterConfigError("update_client_system needs the MCP gateway")
        if case.client_id is None:
            raise AdapterConfigError("a case with no client has no client system")
        try:
            return await self._gateway.call(
                ctx.tenant_id,
                connection_id=action.connection_id,
                client_id=case.client_id,
                tool_name=action.tool_name,
                arguments={k: v for k, v in action.arguments.items() if v is not None},
                case_id=ctx.case_id,
                idempotency_key=ctx.idempotency_key,
            )
        except ServerUnreachable as error:
            raise NotPerformed(str(error)) from None
        except ToolError as error:
            raise ToolRefused(str(error)) from None

    async def perform(
        self, ctx: ActionContext, action: UpdateClientSystemAction, case: CaseContext
    ) -> AdapterResult:
        return _result(await self._call(ctx, action, case))

    async def reconcile(
        self, ctx: ActionContext, action: UpdateClientSystemAction, case: CaseContext
    ) -> AdapterResult | None:
        if self._gateway is None or not await self._gateway.accepts_idempotency_key(
            ctx.tenant_id, action.connection_id, action.tool_name
        ):
            return None
        return _result(await self._call(ctx, action, case))
