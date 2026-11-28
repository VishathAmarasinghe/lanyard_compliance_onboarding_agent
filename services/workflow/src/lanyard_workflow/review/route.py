"""Move a case on a person's decision, with its actions, in one transaction (SPEC-16).

The gate decides routes from an agent's proposal; this decides them from a person's decision
(review, client sign-off, a timer's escalation). It does what the gate step does: write a
`decisions` row (no proposal: a person decided), move the case, and write the actions the new
route leads to (Ready's hand-off, a drafted request for Waiting) to the outbox or to approvals,
keyed by the case version. The decision row is keyed by `key`, so a node that runs again does
nothing the second time.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from lanyard_contracts.case import CaseState, Reason, Route
from lanyard_contracts.common import EmailPurpose
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.actions.plan import plan_actions
from lanyard_workflow.actions.writer import write_actions
from lanyard_workflow.gate.apply import DECISION_NAMESPACE, DEFAULT_REVIEW_HOURS, plan_facts
from lanyard_workflow.gate.rules import GateDecision, RequestItem


def route_decision_id(case_id: str, key: str) -> uuid.UUID:
    return uuid.uuid5(DECISION_NAMESPACE, f"{case_id}:decision:{key}")


async def latest_decision(conn: AsyncConnection, case_id: str) -> Any:
    return (
        await conn.execute(
            text(
                """
                SELECT id, final_route, reasons, items, versions, case_version
                  FROM decisions WHERE case_id = :case ORDER BY created_at DESC, id DESC LIMIT 1
                """
            ),
            {"case": case_id},
        )
    ).first()


async def review_hours(conn: AsyncConnection, client_id: str | None) -> int:
    raw = await cases.client_settings(conn, client_id)
    return int(raw.get("review_time_limit_hours") or DEFAULT_REVIEW_HOURS)


async def apply_route(
    conn: AsyncConnection,
    case_id: str,
    route: Route,
    *,
    key: str,
    reasons: Sequence[Reason],
    summary: str,
    actor: str,
    now: datetime,
    coordinator_channel: str,
    requests: Sequence[RequestItem] = (),
    frozen: bool = False,
    event_payload: dict[str, Any] | None = None,
) -> Route:
    """Record a person's route for the case, move it there and write the route's actions."""
    case = await cases.get_case(conn, case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {case_id}")
    ident = route_decision_id(case_id, key)
    found = (
        await conn.execute(text("SELECT final_route FROM decisions WHERE id = :id"), {"id": ident})
    ).scalar_one_or_none()
    if found is not None:
        return Route(found)
    last = await latest_decision(conn, case_id)
    items = last.items if last is not None else []
    versions = dict(last.versions) if last is not None and last.versions else {}
    await conn.execute(
        text(
            """
            INSERT INTO decisions (id, tenant_id, case_id, run_id, case_version, proposed,
                                   proposed_route, final_route, conditions, reasons, items,
                                   versions)
            VALUES (:id, :tenant, :case, NULL, :version, NULL, NULL, :route, '[]'::jsonb,
                    CAST(:reasons AS jsonb), CAST(:items AS jsonb), CAST(:versions AS jsonb))
            """
        ),
        {
            "id": ident,
            "tenant": case.tenant_id,
            "case": case_id,
            "version": case.version,
            "route": route.value,
            "reasons": json.dumps([json.loads(r.model_dump_json()) for r in reasons]),
            "items": json.dumps(items),
            "versions": json.dumps({**versions, "decided_by": actor, "decision_key": key}),
        },
    )
    target = CaseState(route.value)
    hours = await review_hours(conn, case.client_id) if target is CaseState.NEEDS_REVIEW else None
    moved = await cases.transition(
        conn,
        case_id,
        target,
        summary=summary,
        actor=actor,
        payload={"reasons": [r.code for r in reasons], **(event_payload or {})},
        review_hours=hours,
    )
    decision = GateDecision(
        proposed=route,
        route=route,
        reasons=tuple(reasons),
        conditions=(),
        items=(),
        requests=tuple(requests) if not frozen else (),
        frozen=frozen,
    )
    facts = await plan_facts(conn, moved, coordinator_channel)
    planned, notes = plan_actions(decision, facts, [], version=moved.version, now=now)
    counts = await write_actions(conn, moved, planned)
    for action in planned:
        if action.email_purpose is EmailPurpose.CANDIDATE_REQUEST:
            await cases.append_event(
                conn,
                moved,
                "request_drafted",
                "Drafted a request to the candidate (waiting for approval)",
                payload={"key": action.key, "templated": action.templated, "by": actor},
            )
    await cases.append_event(
        conn,
        moved,
        "actions_planned",
        f"{counts['queued']} action(s) queued, {counts['awaiting_approval']} waiting for approval",
        payload={
            "decision": key,
            "actions": [
                {"type": a.action_type.value, "key": a.key, "mode": a.mode.value} for a in planned
            ],
            "notes": notes,
        },
    )
    return route


async def candidate_email(conn: AsyncConnection, case_id: str) -> str | None:
    found = (
        await conn.execute(
            text(
                "SELECT cand.email FROM cases c JOIN candidates cand ON cand.id = c.candidate_id "
                "WHERE c.id = :id"
            ),
            {"id": case_id},
        )
    ).scalar_one_or_none()
    return str(found) if found else None


async def close_case(
    conn: AsyncConnection,
    case_id: str,
    *,
    reason: str,
    summary: str,
    actor: str,
    placement_status: str | None = None,
) -> None:
    """Close a case with a reason; optionally mark its placement (withdrawn, started)."""
    case = await cases.get_case(conn, case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {case_id}")
    if case.state is CaseState.CLOSED:
        return
    await conn.execute(
        text("UPDATE cases SET closed_reason = :reason WHERE id = :id"),
        {"reason": reason[:2000], "id": case_id},
    )
    await cases.transition(
        conn,
        case_id,
        CaseState.CLOSED,
        summary=summary,
        actor=actor,
        payload={"closed_reason": reason[:200]},
    )
    if placement_status is not None and case.placement_id is not None:
        await conn.execute(
            text("UPDATE placements SET status = :s, updated_at = now() WHERE id = :id"),
            {"s": placement_status, "id": case.placement_id},
        )
