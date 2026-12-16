"""A client's mapped MCP write actions (SPEC-32 section 7, ADR-0051, R32-4).

Each action names an approved **write** tool, when it runs (on Ready, on Needs review, when the
case closes as withdrawn or rejected, or only on request) and where each input comes from. Code
builds the arguments from the case; no model writes them (rule 8). Every run is an
`update_client_system` action through the outbox, approvals and the gateway, with an
idempotency key, like every outbound action.

Three entry points, one path:

1. the trigger: the gate (Ready, Needs review) or a closing decision plans the client's actions
   for that event;
2. *Run now* on the case page, and
3. a confirmed copilot card: both arrive as the `run_client_action` decision.

A planned action whose tool is not approved, not switched on for the client, or not a write
tool is not planned; the case history says why (a note), and nothing is called.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from lanyard_contracts.common import ActionType
from lanyard_contracts.events import UpdateClientSystemAction
from lanyard_contracts.settings import ApprovalMode, ClientSettings, McpAction, McpActionTrigger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.actions.plan import PlannedAction, action_id_for
from lanyard_workflow.mcp import registry
from lanyard_workflow.mcp.mapping import CaseValues, build_arguments, load_case_values


@dataclass(frozen=True)
class ActionTarget:
    """Where one mapped action's tool lives, and whether it may run now."""

    connection_id: uuid.UUID | None
    usable: bool
    why: str | None = None


@dataclass(frozen=True)
class ClientActionFacts:
    """What planning a client's actions needs, read once in the planner's transaction."""

    targets: dict[str, ActionTarget] = field(default_factory=dict)
    values: CaseValues | None = None


async def load_targets(
    conn: AsyncConnection, client_id: str, actions: Iterable[McpAction]
) -> dict[str, ActionTarget]:
    found: dict[str, ActionTarget] = {}
    for action in actions:
        connection = await registry.load_connection_by_name(conn, action.connection)
        if connection is None:
            found[action.action_id] = ActionTarget(
                None, False, f"the MCP connection {action.connection} is not registered"
            )
            continue
        if connection.status == "disabled":
            found[action.action_id] = ActionTarget(
                connection.id, False, f"the MCP connection {action.connection} is disabled"
            )
            continue
        tool = await registry.load_tool_by_name(conn, connection.id, action.tool)
        why: str | None = None
        if tool is None:
            why = f"{action.connection} does not offer {action.tool}"
        elif not tool.usable:
            why = f"{action.tool} is not approved (it is {tool.state})"
        elif tool.approved_kind != "write":
            why = f"{action.tool} is approved as a read tool, not a write tool"
        elif not await registry.switched_on(conn, tool.id, client_id):
            why = f"{action.tool} is not switched on for this client"
        found[action.action_id] = ActionTarget(connection.id, why is None, why)
    return found


async def load_facts(
    conn: AsyncConnection, case_id: str, client_id: str | None, settings: ClientSettings | None
) -> ClientActionFacts:
    if settings is None or client_id is None or not settings.mcp_actions:
        return ClientActionFacts()
    return ClientActionFacts(
        targets=await load_targets(conn, client_id, settings.mcp_actions),
        values=await load_case_values(conn, case_id),
    )


def plan_one(
    action: McpAction,
    *,
    case_id: str,
    settings: ClientSettings,
    facts: ClientActionFacts,
    key: str,
) -> PlannedAction | str:
    """The planned action, or why it is not planned."""
    target = facts.targets.get(action.action_id)
    if target is None or not target.usable or target.connection_id is None:
        reason = target.why if target is not None else "its tool was not found"
        return f"{action.label}: not run ({reason})"
    arguments, missing = build_arguments(action.inputs, facts.values or CaseValues())
    if missing:
        return f"{action.label}: not run (no value on this case for {', '.join(missing[:5])})"
    # The stricter of the action's rule and the client's rule for client-system actions.
    client_mode = settings.approval_mode(ActionType.UPDATE_CLIENT_SYSTEM)
    mode = (
        ApprovalMode.APPROVAL_REQUIRED
        if ApprovalMode.APPROVAL_REQUIRED in (action.approval, client_mode)
        else ApprovalMode.AUTOMATIC
    )
    return PlannedAction(
        key=key,
        action_id=action_id_for(key),
        params=UpdateClientSystemAction(
            connection_id=target.connection_id,
            tool_name=action.tool,
            arguments=arguments,
        ),
        mode=mode,
        summary=action.label[:200],
        payload={
            "client_action": {
                "action_id": action.action_id,
                "connection": action.connection,
                "tool": action.tool,
                "trigger": action.trigger.value,
            }
        },
    )


def plan_for_trigger(
    trigger: McpActionTrigger,
    *,
    case_id: str,
    settings: ClientSettings | None,
    facts: ClientActionFacts,
    key: Callable[[ActionType, str], str],
    notes: list[str],
) -> list[PlannedAction]:
    """Every action the client runs on this event."""
    if settings is None:
        return []
    planned: list[PlannedAction] = []
    for action in settings.mcp_actions:
        if action.trigger is not trigger:
            continue
        outcome = plan_one(
            action,
            case_id=case_id,
            settings=settings,
            facts=facts,
            key=key(ActionType.UPDATE_CLIENT_SYSTEM, f"mcp-{action.action_id}"),
        )
        if isinstance(outcome, str):
            notes.append(outcome)
        else:
            planned.append(outcome)
    return planned


async def plan_closing(
    conn: AsyncConnection,
    case_id: str,
    client_id: str | None,
    settings: ClientSettings | None,
    version: int,
    notes: list[str],
) -> list[PlannedAction]:
    """The actions a client runs when a case closes as withdrawn or rejected."""
    if settings is None or not any(
        a.trigger is McpActionTrigger.CLOSED for a in settings.mcp_actions
    ):
        return []
    facts = await load_facts(conn, case_id, client_id, settings)
    return plan_for_trigger(
        McpActionTrigger.CLOSED,
        case_id=case_id,
        settings=settings,
        facts=facts,
        key=lambda action, what: f"{case_id}:{action.value}:{what}:v{version}"[:255],
        notes=notes,
    )


async def plan_on_request(
    conn: AsyncConnection,
    case_id: str,
    client_id: str | None,
    settings: ClientSettings | None,
    action_id: str,
    review_id: uuid.UUID,
) -> PlannedAction | str:
    """Run now, or a confirmed copilot card: one action, keyed by the decision, so the same
    decision delivered twice plans it once and a second Run now runs it again."""
    if settings is None or client_id is None:
        return "The case has no client, so it has no hand-off actions."
    action = next((a for a in settings.mcp_actions if a.action_id == action_id), None)
    if action is None:
        return f"The client has no action {action_id}."
    facts = await load_facts(conn, case_id, client_id, settings)
    return plan_one(
        action,
        case_id=case_id,
        settings=settings,
        facts=facts,
        key=f"{case_id}:update_client_system:mcp-{action_id}:run-{review_id}"[:255],
    )


async def client_settings(conn: AsyncConnection, client_id: str | None) -> ClientSettings | None:
    if client_id is None:
        return None
    raw = (
        await conn.execute(text("SELECT settings FROM clients WHERE id = :c"), {"c": client_id})
    ).scalar_one_or_none()
    return ClientSettings.model_validate(raw) if raw else None


__all__ = [
    "ActionTarget",
    "ClientActionFacts",
    "client_settings",
    "load_facts",
    "load_targets",
    "plan_closing",
    "plan_for_trigger",
    "plan_on_request",
    "plan_one",
]
