"""The gate step of the case graph (architecture section 8; SPEC-15 commits 1 and 3).

In one transaction, under the case's row lock:

1. decide the route from the pass summary and the case's own records (`rules.decide`);
2. write the `decisions` row: the proposal, the final route, the conditions that changed it,
   the gate's item statuses and every version used (R15-6);
3. move the case to that state;
4. write each action to the outbox or to approvals, with idempotency keys (`actions.writer`),
   and schedule the deadline timer of any item allowed to arrive after the start.

So a route never changes without its actions, and an action is never written without its
route. A node that runs again finds its decision row and does nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, time
from typing import Any

from lanyard_agent_tools.facts import EmailTemplate
from lanyard_contracts.agent_run import GatePayload, TrailItem
from lanyard_contracts.case import CaseState, ItemState, ItemStatus, Route
from lanyard_contracts.common import EmailPurpose
from lanyard_contracts.settings import McpActionTrigger
from opentelemetry import trace
from py_common.telemetry import gate_span, set_attributes, set_io
from py_common.telemetry import metrics as m
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.actions import client_actions
from lanyard_workflow.actions.plan import PlanFacts, StoredDraft, action_key, plan_actions
from lanyard_workflow.actions.writer import write_actions
from lanyard_workflow.agent.events import write_gate_event
from lanyard_workflow.agent.persist import PassSummary, load_summary
from lanyard_workflow.gate.inputs import client_settings, load_gate_inputs
from lanyard_workflow.gate.rules import GateDecision, decide

log = logging.getLogger(__name__)

DECISION_NAMESPACE = uuid.UUID("5d1e9c3a-77b2-4f0e-9c61-2b8a0e4f7d13")
GATE_VERSION = "1.0.0"
DEFAULT_REVIEW_HOURS = 8


def decision_id(case_id: str, pass_number: int, attempt: str | None = None) -> uuid.UUID:
    """One decision per pass; a gate pass a person's record triggers (a right-to-work check, a
    correction) has its own `attempt` key, so it is decided once too (SPEC-16)."""
    if attempt is not None:
        return uuid.uuid5(DECISION_NAMESPACE, f"{case_id}:decision:{attempt}")
    return uuid.uuid5(DECISION_NAMESPACE, f"{case_id}:decision:pass:{pass_number}")


async def _existing_route(conn: AsyncConnection, ident: uuid.UUID) -> Route | None:
    found = (
        await conn.execute(text("SELECT final_route FROM decisions WHERE id = :id"), {"id": ident})
    ).scalar_one_or_none()
    return Route(found) if found else None


def sampled_for_audit(ident: uuid.UUID, rate: float) -> bool:
    """A deterministic draw at `rate`: the same decision is always in or out (R16-6)."""
    if rate <= 0:
        return False
    if rate >= 1:
        return True
    return int.from_bytes(hashlib.sha256(ident.bytes).digest()[:8], "big") / 2**64 < rate


async def _run_versions(conn: AsyncConnection, run_id: uuid.UUID | None) -> dict[str, Any]:
    if run_id is None:
        return {}
    raw = (
        await conn.execute(text("SELECT versions FROM agent_runs WHERE id = :id"), {"id": run_id})
    ).scalar_one_or_none()
    return dict(raw) if raw else {}


def _items(decision: GateDecision, summary: PassSummary) -> list[dict[str, Any]]:
    """The gate's own status for each required item, with the proposal's evidence when the
    gate agrees the item is satisfied (shape: `ItemStatus`)."""
    evidence = {i.requirement_id: i.evidence for i in summary.proposal.items}
    out = []
    for item in decision.items:
        status = ItemStatus(
            requirement_id=item.requirement_id,
            status=item.status,
            evidence=evidence.get(item.requirement_id, [])
            if item.status is ItemState.SATISFIED
            else [],
        )
        out.append(json.loads(status.model_dump_json()))
    return out


async def plan_facts(
    conn: AsyncConnection, case: cases.CaseRow, coordinator_channel: str
) -> PlanFacts:
    settings, _, _ = await client_settings(conn, case.client_id)
    placement = candidate = None
    if case.placement_id is not None:
        placement = (
            await conn.execute(
                text("SELECT id, role, start_date FROM placements WHERE id = :id"),
                {"id": case.placement_id},
            )
        ).first()
    if case.candidate_id is not None:
        candidate = (
            await conn.execute(
                text("SELECT full_name, email FROM candidates WHERE id = :id"),
                {"id": case.candidate_id},
            )
        ).first()
    templates: dict[EmailPurpose, EmailTemplate] = {}
    client_name = hr = coordinator = None
    if case.client_id is not None:
        templates = {
            EmailPurpose(r.purpose): EmailTemplate(subject=r.subject, body=r.body)
            for r in (
                await conn.execute(
                    text("SELECT purpose, subject, body FROM email_templates WHERE client_id = :c"),
                    {"c": case.client_id},
                )
            ).all()
        }
        client_name = (
            await conn.execute(
                text("SELECT name FROM clients WHERE id = :c"), {"c": case.client_id}
            )
        ).scalar_one_or_none()
        hr = (
            await conn.execute(
                text(
                    "SELECT email FROM client_contacts WHERE client_id = :c AND kind = 'hr' "
                    "ORDER BY created_at LIMIT 1"
                ),
                {"c": case.client_id},
            )
        ).scalar_one_or_none()
        if settings is not None and settings.signoff.hr_contact:
            hr = settings.signoff.hr_contact
        coordinator = (
            await conn.execute(
                text(
                    """
                    SELECT u.display_name FROM user_client_assignments a
                      JOIN users u ON u.id = a.user_id
                     WHERE a.client_id = :c AND u.role = 'coordinator' AND u.active
                     ORDER BY a.created_at LIMIT 1
                    """
                ),
                {"c": case.client_id},
            )
        ).scalar_one_or_none()
    last = (
        await conn.execute(
            text(
                """
                SELECT e.message_id, e."references", e.in_reply_to, e.provider_thread_id
                  FROM inbound_emails e JOIN uploads u ON u.inbound_email_id = e.id
                 WHERE u.case_id = :case ORDER BY e.received_at DESC LIMIT 1
                """
            ),
            {"case": case.id},
        )
    ).first()
    references: tuple[str, ...] = ()
    if last is not None:
        references = tuple(
            dict.fromkeys(
                r for r in [*(last.references or []), last.in_reply_to, last.message_id] if r
            )
        )
    return PlanFacts(
        tenant_id=case.tenant_id,
        case_id=case.id,
        client_id=case.client_id,
        client_name=client_name,
        settings=settings,
        placement_id=placement.id if placement else None,
        role=placement.role if placement else None,
        start_date=placement.start_date if placement else None,
        candidate_name=candidate.full_name if candidate else None,
        candidate_email=candidate.email if candidate else None,
        hr_contact=hr,
        templates=templates,
        coordinator_name=str(coordinator or "The TalentBridge compliance team"),
        last_message_id=last.message_id if last else None,
        references=references,
        provider_thread_id=last.provider_thread_id if last else None,
        coordinator_channel=coordinator_channel,
    )


async def _drafts(conn: AsyncConnection, case_id: str, pass_number: int) -> list[StoredDraft]:
    rows = (
        await conn.execute(
            text(
                "SELECT payload FROM case_events WHERE case_id = :case AND type = 'email_drafted' "
                "AND payload ->> 'pass' = :pass ORDER BY seq"
            ),
            {"case": case_id, "pass": str(pass_number)},
        )
    ).all()
    out = []
    for row in rows:
        p = row.payload
        out.append(
            StoredDraft(
                draft_id=str(p["draft_id"]),
                purpose=EmailPurpose(p["purpose"]),
                recipient=str(p["recipient"]),
                to=tuple(p.get("to") or ()),
                subject=str(p["subject"]),
                body=str(p["body"]),
            )
        )
    return out


async def _review_hours(conn: AsyncConnection, client_id: str | None) -> int:
    raw = await cases.client_settings(conn, client_id)
    return int(raw.get("review_time_limit_hours") or DEFAULT_REVIEW_HOURS)


async def apply_gate(
    conn: AsyncConnection,
    case_id: str,
    pass_number: int,
    *,
    now: Callable[[], datetime],
    coordinator_channel: str,
    attempt: str | None = None,
) -> Route:
    """Decide, record, move the case and write its actions; returns the final route.

    The whole decision is one `policy_gate` span: proposed and final route, and the conditions
    that changed it (architecture section 23)."""
    with gate_span(case_id=case_id):
        return await _apply_gate(
            conn,
            case_id,
            pass_number,
            now=now,
            coordinator_channel=coordinator_channel,
            attempt=attempt,
        )


def _record_gate(decision: GateDecision, client_id: str | None, degraded: bool) -> None:
    span = trace.get_current_span()
    set_attributes(
        span,
        {
            "lanyard.client_id": client_id,
            "lanyard.gate.proposed_route": decision.proposed.value,
            "lanyard.gate.final_route": decision.route.value,
            "lanyard.gate.changed": decision.changed,
            "lanyard.gate.conditions": decision.condition_codes(),
            "lanyard.gate.frozen": decision.frozen,
            "lanyard.gate.degraded": degraded,
            "lanyard.gate.version": GATE_VERSION,
        },
    )
    set_io(
        span,
        input={"proposed_route": decision.proposed.value},
        output={
            "final_route": decision.route.value,
            "changed": decision.changed,
            "frozen": decision.frozen,
            "conditions": decision.condition_codes(),
            "reasons": [r.model_dump(mode="json") for r in decision.reasons],
        },
    )
    m.gate_decisions.add(
        1,
        {
            "client_id": client_id or "none",
            "proposed": decision.proposed.value,
            "final": decision.route.value,
            "changed": str(decision.changed).lower(),
        },
    )


async def _record_case_cost(conn: AsyncConnection, case_id: str, client_id: str | None) -> None:
    """The case's model cost so far, behind the dashboard's cost per case and client (R21-2)."""
    cost = (
        await conn.execute(
            text("SELECT COALESCE(sum(cost_usd), 0) FROM agent_runs WHERE case_id = :case"),
            {"case": case_id},
        )
    ).scalar_one()
    set_attributes(trace.get_current_span(), {"lanyard.case.cost_usd": float(cost)})
    m.case_cost.record(float(cost), {"client_id": client_id or "none"})


async def _apply_gate(
    conn: AsyncConnection,
    case_id: str,
    pass_number: int,
    *,
    now: Callable[[], datetime],
    coordinator_channel: str,
    attempt: str | None,
) -> Route:
    case = await cases.get_case(conn, case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {case_id}")
    ident = decision_id(case_id, pass_number, attempt)
    existing = await _existing_route(conn, ident)
    if existing is not None:
        return existing
    summary = await load_summary(conn, case_id, pass_number)
    if summary is None:
        raise LookupError(f"case {case_id} has no finished Checking pass {pass_number}")
    current = now()
    inputs = await load_gate_inputs(conn, case, summary, today=current.date())
    decision = decide(inputs)
    _record_gate(decision, case.client_id, bool(inputs.degraded_reasons))
    await _record_case_cost(conn, case_id, case.client_id)
    versions = await _run_versions(conn, summary.run_id)
    await conn.execute(
        text(
            """
            INSERT INTO decisions (id, tenant_id, case_id, run_id, case_version, proposed,
                                   proposed_route, final_route, conditions, reasons, items,
                                   versions)
            VALUES (:id, :tenant, :case, :run, :version, CAST(:proposed AS jsonb),
                    :proposed_route, :final_route, CAST(:conditions AS jsonb),
                    CAST(:reasons AS jsonb), CAST(:items AS jsonb), CAST(:versions AS jsonb))
            ON CONFLICT (id) DO NOTHING
            """
        ),
        {
            "id": ident,
            "tenant": case.tenant_id,
            "case": case_id,
            "run": summary.run_id,
            "version": case.version,
            "proposed": summary.proposal.model_dump_json(),
            "proposed_route": decision.proposed.value,
            "final_route": decision.route.value,
            "conditions": json.dumps(
                [
                    {
                        "code": c.code,
                        "severity": c.severity.value,
                        "text": c.text,
                        "citations": list(c.citations),
                        "system": c.system,
                    }
                    for c in decision.conditions
                ]
            ),
            "reasons": json.dumps([json.loads(r.model_dump_json()) for r in decision.reasons]),
            "items": json.dumps(_items(decision, summary)),
            "versions": json.dumps(
                {
                    **versions,
                    "gate_version": GATE_VERSION,
                    **({"gate_attempt": attempt} if attempt else {}),
                }
            ),
        },
    )
    # The gate's verdict ends the run's trail (SPEC-33); it commits with the decision.
    await write_gate_event(
        conn,
        run_id=summary.run_id,
        payload=GatePayload(
            proposed_route=decision.proposed,
            final_route=decision.route,
            changed=decision.changed,
            conditions=[c.text[:200] for c in decision.conditions if c.text][:20],
            items=[
                TrailItem(requirement_id=i.requirement_id, status=i.status) for i in decision.items
            ],
        ),
    )
    target = CaseState(decision.route.value)
    hours = await _review_hours(conn, case.client_id) if target is CaseState.NEEDS_REVIEW else None
    if decision.urgent and case.client_id is not None:
        hours = max(1, (hours or DEFAULT_REVIEW_HOURS) // 2) if hours else None
    moved = await cases.transition(
        conn,
        case_id,
        target,
        summary=_summary_line(decision),
        payload={
            "reasons": [r.code for r in decision.reasons],
            "conditions": decision.condition_codes(),
            "proposed": decision.proposed.value,
        },
        review_hours=hours,
    )
    await conn.execute(
        text(
            """
            UPDATE cases SET priority = CASE WHEN :urgent THEN 'urgent' ELSE priority END,
                             security_flag = security_flag OR :frozen,
                             degraded = :degraded
             WHERE id = :id
            """
        ),
        {
            "urgent": decision.urgent,
            "frozen": decision.frozen,
            "degraded": bool(inputs.degraded_reasons),
            "id": case_id,
        },
    )
    if decision.system_issue:
        log.error(
            "system issue on a case: engineering is alerted",
            extra={"alert": "system_issue", "conditions": decision.condition_codes()},
        )
    for refused in decision.infected_files:
        await cases.append_event(
            conn,
            moved,
            "security_event",
            f"A file did not pass the virus scan and was set aside: {refused.filename}",
            payload={"file_id": str(refused.file_id), "kind": "infected_file"},
        )
    facts = await plan_facts(conn, moved, coordinator_channel)
    planned, notes = plan_actions(
        decision,
        facts,
        await _drafts(conn, case_id, pass_number),
        version=moved.version,
        now=current,
    )
    # The client's mapped MCP actions for this event (SPEC-32): code fills every input from
    # the case; a security issue freezes them like every other outbound action.
    trigger = {
        Route.READY: McpActionTrigger.READY,
        Route.NEEDS_REVIEW: McpActionTrigger.NEEDS_REVIEW,
    }.get(decision.route)
    if trigger is not None and not decision.frozen and facts.settings is not None:
        planned.extend(
            client_actions.plan_for_trigger(
                trigger,
                case_id=moved.id,
                settings=facts.settings,
                facts=await client_actions.load_facts(
                    conn, moved.id, moved.client_id, facts.settings
                ),
                key=lambda action, what: action_key(moved.id, action, what, moved.version),
                notes=notes,
            )
        )
    counts = await write_actions(conn, moved, planned)
    for action in planned:
        if action.email_purpose in (EmailPurpose.CANDIDATE_REQUEST, EmailPurpose.RESEND_REQUEST):
            await cases.append_event(
                conn,
                moved,
                "request_drafted",
                "Drafted a request to the candidate (waiting for approval)",
                payload={"pass": pass_number, "key": action.key, "templated": action.templated},
            )
    await cases.append_event(
        conn,
        moved,
        "actions_planned",
        f"{counts['queued']} action(s) queued, {counts['awaiting_approval']} waiting for approval",
        payload={
            "pass": pass_number,
            "actions": [
                {"type": a.action_type.value, "key": a.key, "mode": a.mode.value} for a in planned
            ],
            "notes": notes,
        },
    )
    for requirement_id, deadline in decision.pending_deadlines:
        await _schedule_deadline(conn, moved, requirement_id, deadline)
    if (
        decision.route is Route.READY
        and attempt is None
        and inputs.settings is not None
        and case.client_id is not None
        and sampled_for_audit(ident, inputs.settings.audit_sample_rate)
    ):
        # An automatic Ready, sampled for a reviewer after the fact; it never blocks Ready.
        await conn.execute(
            text(
                """
                INSERT INTO audit_samples (tenant_id, case_id, client_id, decision_id)
                VALUES (:tenant, :case, :client, :decision) ON CONFLICT DO NOTHING
                """
            ),
            {
                "tenant": case.tenant_id,
                "case": case_id,
                "client": case.client_id,
                "decision": ident,
            },
        )
        await cases.append_event(
            conn, moved, "audit_sampled", "Sampled for an after-the-fact review of automatic Ready"
        )
    log.info(
        "gate decided",
        extra={
            "case_id": case_id,
            "proposed": decision.proposed.value,
            "route": decision.route.value,
            "conditions": decision.condition_codes(),
        },
    )
    return decision.route


def _summary_line(decision: GateDecision) -> str:
    names = {
        Route.READY: "Ready: every required item is verified",
        Route.WAITING_ON_CANDIDATE: "Waiting on the candidate",
        Route.NEEDS_REVIEW: "A person must review the case",
        Route.CLIENT_SIGNOFF: "Waiting for client sign-off",
    }
    line = names[decision.route]
    if decision.changed:
        line += f" (the gate changed {decision.proposed.value})"
    return line


async def _schedule_deadline(
    conn: AsyncConnection, case: cases.CaseRow, requirement_id: str, deadline: date
) -> None:
    exists = (
        await conn.execute(
            text(
                "SELECT 1 FROM scheduled_jobs WHERE case_id = :case AND kind = 'pending_deadline' "
                "AND status = 'pending' AND payload ->> 'requirement_id' = :req"
            ),
            {"case": case.id, "req": requirement_id},
        )
    ).first()
    if exists is not None:
        return
    await conn.execute(
        text(
            """
            INSERT INTO scheduled_jobs (tenant_id, case_id, kind, fire_at, expected_case_version,
                                        payload)
            VALUES (:tenant, :case, 'pending_deadline', :at, :version, CAST(:payload AS jsonb))
            """
        ),
        {
            "tenant": case.tenant_id,
            "case": case.id,
            "at": datetime.combine(deadline, time(9, 0), tzinfo=UTC),
            "version": case.version,
            "payload": json.dumps(
                {"requirement_id": requirement_id, "deadline": deadline.isoformat()}
            ),
        },
    )
