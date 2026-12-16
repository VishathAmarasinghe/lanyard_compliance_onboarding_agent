"""Apply a person's decision to a case (SPEC-16 commit 2, R16-1 to R16-5, R20-5).

    next_node = await apply_review(conn, case_id, review_id, ...)

The decision was stored in `reviews` by the consumer before the case's thread was resumed; the
graph's decide node calls this in one transaction. It returns where the graph goes next:

- `decide_reasons`: Ready, Client sign-off, or Waiting with requests (`review.decide`).
- `ask_for_more`: Waiting on candidate, with a drafted request for the items.
- `withdraw`, `reject`: Closed with the reason (the placement is withdrawn); the client's mapped
  MCP actions on close are planned (SPEC-32).
- `run_client_action`: one of the client's mapped MCP actions, now (Run now, or a confirmed
  copilot card; SPEC-32), through the outbox and approvals; on a closed case too.
- `assign_placement`: triage resolved. The case becomes the placement's case and is checked
  again (`checking`), or, when the placement already has an open case, its files join that case
  and this one closes (`closed`).
- `set_document_type`: the document is read again with that type (`checking`).
- `file_as_supporting`: an unknown document is filed as a supporting document of the kind a
  person chose; no re-read, then a gate pass (`regate`). The `document_filed` event keeps the
  agent's suggestion beside the person's answer (SPEC-37).
- `leave_document_unknown`: the person's answer to a suggestion is recorded; nothing changes.
- `correct_field`: one value changed, the dependent checks re-run, then a gate pass (`regate`).
- `record_rtw_check`: the coordinator's official check recorded, then a gate pass (`regate`).
- `reopen`: a Closed case is checked again, unless retention deleted its files (`checking`).
- `rescan_document`: one document's reading is superseded, so the next pass reads it again
  (`checking`); the other readings stay (SPEC-35).
- `rescan_case`: the case is checked again (`checking`). `recheck` keeps every reading;
  `reread` supersedes them all, so every live document is read again (SPEC-35).

`stay` means the case waits where it is. A `review_applied` event records the outcome, so a
node that runs again returns the same answer and repeats nothing.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from typing import Any

from lanyard_contracts.case import CaseState, Reason, Route
from lanyard_contracts.events import FilesReady, build_envelope
from lanyard_contracts.review import (
    AskForMore,
    AssignPlacement,
    CorrectField,
    DecideReasons,
    FileAsSupporting,
    LeaveDocumentUnknown,
    RecordRtwCheck,
    RejectCase,
    ReopenCase,
    RescanCase,
    RescanDocument,
    RescanMode,
    ReviewDecision,
    RtwResult,
    RunClientAction,
    SetDocumentType,
    Withdraw,
)
from lanyard_contracts.settings import ClientSettings
from py_common.outbox import write_outbox
from py_common.telemetry import current_traceparent
from pydantic import TypeAdapter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.actions import client_actions
from lanyard_workflow.actions.writer import write_actions
from lanyard_workflow.gate.inputs import client_settings
from lanyard_workflow.gate.rules import RequestItem
from lanyard_workflow.lanes import lane_queue
from lanyard_workflow.review.corrections import CorrectionRefusedError, apply_correction
from lanyard_workflow.review.dataset import add_candidate
from lanyard_workflow.review.decide import DecisionMismatchError, decide_reasons
from lanyard_workflow.review.route import apply_route, candidate_email, close_case, latest_decision
from lanyard_workflow.review.scores import score_review

log = logging.getLogger(__name__)

REVIEW_NAMESPACE = uuid.UUID("7c4e9d21-3f8a-4b56-9e0d-1a2b3c4d5e6f")
DECISION_ADAPTER: TypeAdapter[ReviewDecision] = TypeAdapter(ReviewDecision)

ROUTE_NODES = {
    Route.READY: "ready",
    Route.CLIENT_SIGNOFF: "client_signoff",
    Route.WAITING_ON_CANDIDATE: "waiting_on_candidate",
    Route.NEEDS_REVIEW: "needs_review",
}


async def applied(conn: AsyncConnection, case_id: str, review_id: uuid.UUID) -> str | None:
    """The recorded outcome of a review already applied, or None."""
    found = (
        await conn.execute(
            text(
                "SELECT payload ->> 'next' FROM case_events WHERE case_id = :case "
                "AND type = 'review_applied' AND payload ->> 'review_id' = :review LIMIT 1"
            ),
            {"case": case_id, "review": str(review_id)},
        )
    ).scalar_one_or_none()
    return str(found) if found is not None else None


async def load_review(conn: AsyncConnection, review_id: uuid.UUID) -> Any:
    row = (
        await conn.execute(
            text(
                """
                SELECT r.id, r.case_id, r.reviewer_id, r.decision, r.decision_kind, u.role,
                       u.display_name
                  FROM reviews r JOIN users u ON u.id = r.reviewer_id
                 WHERE r.id = :id
                """
            ),
            {"id": review_id},
        )
    ).first()
    if row is None:
        raise LookupError(f"no review {review_id}")
    return row


async def _record_applied(
    conn: AsyncConnection,
    case_id: str,
    review_id: uuid.UUID,
    kind: str,
    next_node: str,
    **extra: Any,
) -> str:
    case = await cases.get_case(conn, case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {case_id}")
    await cases.append_event(
        conn,
        case,
        "review_applied",
        f"A person's decision ({kind.replace('_', ' ')}) was applied",
        payload={"review_id": str(review_id), "kind": kind, "next": next_node, **extra},
    )
    await score_review(
        conn,
        case_id=case_id,
        client_id=case.client_id,
        review_id=review_id,
        kind=kind,
        next_node=next_node,
    )
    return next_node


def _stay(state: CaseState) -> str:
    return state.value if state.value in ROUTE_NODES.values() else "stay"


async def _settings(conn: AsyncConnection, case: cases.CaseRow) -> ClientSettings | None:
    settings, _, _ = await client_settings(conn, case.client_id)
    return settings


async def _country(conn: AsyncConnection, case: cases.CaseRow) -> str | None:
    if case.placement_id is None:
        return None
    found = (
        await conn.execute(
            text("SELECT country FROM placements WHERE id = :id"), {"id": case.placement_id}
        )
    ).scalar_one_or_none()
    return str(found) if found else None


async def _rtw_recorded(conn: AsyncConnection, case_id: str) -> bool:
    count = (
        await conn.execute(
            text(
                "SELECT count(*) FROM rtw_checks WHERE case_id = :case "
                "AND result IN ('permitted', 'permitted_time_limited')"
            ),
            {"case": case_id},
        )
    ).scalar_one()
    return bool(count)


async def _requirement_titles(conn: AsyncConnection, ids: list[str]) -> dict[str, str]:
    rows = (
        await conn.execute(
            text(
                """
                SELECT DISTINCT ON (r.requirement_id) r.requirement_id, r.title
                  FROM requirements r JOIN rule_sets rs ON rs.id = r.rule_set_id
                 WHERE r.requirement_id = ANY(:ids) ORDER BY r.requirement_id, rs.version DESC
                """
            ),
            {"ids": ids},
        )
    ).all()
    return {row.requirement_id: row.title for row in rows}


async def apply_review(
    conn: AsyncConnection,
    case_id: str,
    review_id: uuid.UUID,
    *,
    now: datetime,
    coordinator_channel: str,
) -> str:
    done = await applied(conn, case_id, review_id)
    if done is not None:
        return done
    case = await cases.get_case(conn, case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {case_id}")
    review = await load_review(conn, review_id)
    decision = DECISION_ADAPTER.validate_python(review.decision)
    actor = str(review.reviewer_id)
    key = f"review:{review_id}"
    kind = decision.kind

    if isinstance(decision, RunClientAction):
        # Run now, or a confirmed copilot card (SPEC-32): one mapped MCP action through the
        # outbox. It may run on a closed case too (a cancellation after a withdrawal).
        await _run_client_action(conn, case, decision.action_id, review_id, actor)
        return await _record_applied(conn, case_id, review_id, kind, _stay(case.state))

    if case.state is CaseState.CLOSED and not isinstance(decision, ReopenCase):
        return await _record_applied(conn, case_id, review_id, kind, "stay", ignored="closed")

    if isinstance(decision, DecideReasons):
        return await _decide_reasons(
            conn, case, review, decision, key=key, now=now, channel=coordinator_channel
        )

    if isinstance(decision, AskForMore):
        titles = await _requirement_titles(conn, list(decision.requirement_ids))
        note = f" {decision.note}" if decision.note else ""
        requests = [
            RequestItem(f"{titles.get(rid, rid)}: please send it.{note}", requirement_id=rid)
            for rid in decision.requirement_ids
        ]
        if not await candidate_email(conn, case_id):
            await cases.append_event(
                conn, case, "request_not_drafted", "No candidate email on the case: ask by phone"
            )
            return await _record_applied(conn, case_id, review_id, kind, _stay(case.state))
        route = await apply_route(
            conn,
            case_id,
            Route.WAITING_ON_CANDIDATE,
            key=key,
            reasons=[
                Reason(
                    code="ASKED_FOR_MORE",
                    text="A reviewer asked the candidate for: "
                    + ", ".join(titles.get(r, r) for r in decision.requirement_ids),
                    citations=["review.decision"],
                )
            ],
            requests=requests,
            summary="A reviewer asked the candidate for more",
            actor=actor,
            now=now,
            coordinator_channel=coordinator_channel,
        )
        return await _record_applied(conn, case_id, review_id, kind, ROUTE_NODES[route])

    if isinstance(decision, Withdraw):
        await close_case(
            conn,
            case_id,
            reason="withdrawn" + (f": {decision.note}" if decision.note else ""),
            summary="The candidate withdrew; the case is closed",
            actor=actor,
            placement_status="withdrawn",
        )
        await _closing_actions(conn, case)
        return await _record_applied(conn, case_id, review_id, kind, "closed")

    if isinstance(decision, RejectCase):
        await close_case(
            conn,
            case_id,
            reason=f"rejected: {decision.reason_code}"
            + (f": {decision.note}" if decision.note else ""),
            summary=f"The case was rejected ({decision.reason_code}) and closed",
            actor=actor,
            placement_status="withdrawn",
        )
        await _closing_actions(conn, case)
        return await _record_applied(conn, case_id, review_id, kind, "closed")

    if isinstance(decision, AssignPlacement):
        next_node = await _assign_placement(conn, case, decision, review_id=review_id, actor=actor)
        return await _record_applied(conn, case_id, review_id, kind, next_node)

    if isinstance(decision, SetDocumentType):
        next_node = await _set_document_type(conn, case, decision, actor=actor)
        return await _record_applied(conn, case_id, review_id, kind, next_node)

    if isinstance(decision, FileAsSupporting | LeaveDocumentUnknown):
        next_node = await _answer_suggestion(conn, case, decision, review_id=review_id, actor=actor)
        return await _record_applied(conn, case_id, review_id, kind, next_node)

    if isinstance(decision, RescanDocument | RescanCase):
        next_node = await _rescan(conn, case, decision, actor=actor)
        return await _record_applied(conn, case_id, review_id, kind, next_node)

    if isinstance(decision, CorrectField):
        try:
            result = await apply_correction(
                conn,
                case,
                review_id=review_id,
                reviewer_id=review.reviewer_id,
                correction=decision.correction,
            )
        except CorrectionRefusedError as error:
            await cases.append_event(
                conn, case, "correction_refused", f"A correction could not be applied: {error}"
            )
            return await _record_applied(conn, case_id, review_id, kind, _stay(case.state))
        await add_candidate(
            conn,
            tenant_id=case.tenant_id,
            case_id=case_id,
            review_id=review_id,
            kind="correction",
            original={"extraction_id": str(result.extraction_id)},
            corrected={
                "value": decision.correction.new_value,
                "reason": decision.correction.reason,
            },
            reviewer_id=review.reviewer_id,
            document_id=decision.correction.document_id,
            field_path=decision.correction.field_path,
        )
        return await _record_applied(conn, case_id, review_id, kind, "regate")

    if isinstance(decision, RecordRtwCheck):
        check = decision.check
        await conn.execute(
            text(
                """
                INSERT INTO rtw_checks (id, tenant_id, case_id, method, checked_at, result,
                                        reference, follow_up_date, checked_by)
                VALUES (:id, :tenant, :case, :method, :at, :result, :ref, :follow, :by)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": uuid.uuid5(REVIEW_NAMESPACE, f"{review_id}:rtw"),
                "tenant": case.tenant_id,
                "case": case_id,
                "method": check.method.value,
                "at": check.checked_at,
                "result": check.result.value,
                "ref": check.reference,
                "follow": check.follow_up_date,
                "by": check.checked_by,
            },
        )
        passing = check.result is not RtwResult.NOT_PERMITTED
        await cases.append_event(
            conn,
            case,
            "rtw_check_recorded",
            f"Right-to-work check recorded by a coordinator: {check.result.value.replace('_', ' ')}"
            f" ({check.method.value.replace('_', ' ')})",
            actor=actor,
            payload={"result": check.result.value, "method": check.method.value},
        )
        if not passing:
            route = await apply_route(
                conn,
                case_id,
                Route.NEEDS_REVIEW,
                key=key,
                reasons=[
                    Reason(
                        code="RTW_NOT_PERMITTED",
                        text="The official right-to-work check says the candidate may not work "
                        "in the UK. A person must decide what happens next.",
                        citations=["review.rtw_check"],
                    )
                ],
                summary="The right-to-work check did not pass",
                actor=actor,
                now=now,
                coordinator_channel=coordinator_channel,
            )
            return await _record_applied(conn, case_id, review_id, kind, ROUTE_NODES[route])
        return await _record_applied(conn, case_id, review_id, kind, "regate")

    if isinstance(decision, ReopenCase):
        deleted = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM documents WHERE case_id = :c AND deleted_at IS NOT NULL"
                ),
                {"c": case_id},
            )
        ).scalar_one()
        if case.state is not CaseState.CLOSED or deleted:
            why = (
                "it is not closed"
                if case.state is not CaseState.CLOSED
                else ("retention has already deleted its documents")
            )
            await cases.append_event(conn, case, "reopen_refused", f"Not reopened: {why}")
            return await _record_applied(conn, case_id, review_id, kind, _stay(case.state))
        await conn.execute(
            text("UPDATE cases SET closed_reason = NULL WHERE id = :id"), {"id": case_id}
        )
        await cases.append_event(
            conn, case, "case_reopened", f"Reopened by an admin: {decision.reason}", actor=actor
        )
        if case.placement_id is not None:
            await conn.execute(
                text(
                    "UPDATE placements SET status = 'active', updated_at = now() "
                    "WHERE id = :id AND status = 'withdrawn'"
                ),
                {"id": case.placement_id},
            )
        return await _record_applied(conn, case_id, review_id, kind, "checking")

    raise LookupError(f"unknown decision {kind}")  # pragma: no cover - the union is closed


async def _closing_actions(conn: AsyncConnection, case: cases.CaseRow) -> None:
    """The client's mapped MCP actions on close (SPEC-32): a cancelled ticket, a revoked badge.
    A security issue freezes them like every outbound action (R15-1)."""
    if await _security(conn, case.id):
        return
    settings = await client_actions.client_settings(conn, case.client_id)
    notes: list[str] = []
    planned = await client_actions.plan_closing(
        conn, case.id, case.client_id, settings, case.version, notes
    )
    if planned:
        counts = await write_actions(conn, case, planned)
        await cases.append_event(
            conn,
            case,
            "actions_planned",
            f"{counts['queued']} closing action(s) queued, "
            f"{counts['awaiting_approval']} waiting for approval",
            payload={"actions": [{"key": a.key, "mode": a.mode.value} for a in planned]},
        )
    for note in notes:
        await cases.append_event(conn, case, "client_action_skipped", note[:500])


async def _run_client_action(
    conn: AsyncConnection,
    case: cases.CaseRow,
    action_id: str,
    review_id: uuid.UUID,
    actor: str,
) -> None:
    settings = await client_actions.client_settings(conn, case.client_id)
    outcome = await client_actions.plan_on_request(
        conn, case.id, case.client_id, settings, action_id, review_id
    )
    if isinstance(outcome, str):
        await cases.append_event(conn, case, "client_action_refused", outcome[:500], actor=actor)
        return
    counts = await write_actions(conn, case, [outcome])
    waiting = counts["awaiting_approval"] > 0
    await cases.append_event(
        conn,
        case,
        "client_action_requested",
        f"{outcome.summary}: " + ("waiting for approval" if waiting else "queued"),
        actor=actor,
        payload={"key": outcome.key, "action_id": action_id, "mode": outcome.mode.value},
    )


async def _decide_reasons(
    conn: AsyncConnection,
    case: cases.CaseRow,
    review: Any,
    decision: DecideReasons,
    *,
    key: str,
    now: datetime,
    channel: str,
) -> str:
    last = await latest_decision(conn, case.id)
    packet = [Reason.model_validate(r) for r in (last.reasons if last is not None else [])]
    try:
        outcome = decide_reasons(
            packet,
            decision.decisions,
            settings=await _settings(conn, case),
            uk=await _country(conn, case) == "GB",
            rtw_recorded=await _rtw_recorded(conn, case.id),
        )
    except DecisionMismatchError as error:
        await cases.append_event(
            conn, case, "review_refused", f"The review was not applied: {error}"
        )
        return await _record_applied(conn, case.id, review.id, decision.kind, _stay(case.state))
    route = outcome.route
    if route is Route.WAITING_ON_CANDIDATE and not await candidate_email(conn, case.id):
        route = Route.NEEDS_REVIEW
    lead = review.role in ("compliance_lead", "admin")
    security_cleared = lead and "SECURITY_SUSPECTED_INJECTION" in outcome.cleared
    for reason, item in zip(packet, decision.decisions, strict=False):
        await add_candidate(
            conn,
            tenant_id=case.tenant_id,
            case_id=case.id,
            review_id=review.id,
            kind="reason_decision",
            original={"code": reason.code, "citations": reason.citations},
            corrected=json.loads(item.model_dump_json()),
            reviewer_id=review.reviewer_id,
            reason_codes=[reason.code],
            field_path=f"reason:{reason.code}:{packet.index(reason)}",
        )
        if item.copilot is not None and not item.copilot.followed:
            # The reviewer went against the copilot's suggestion: the most useful cases for the
            # evaluation set (SPEC-35).
            await add_candidate(
                conn,
                tenant_id=case.tenant_id,
                case_id=case.id,
                review_id=review.id,
                kind="copilot_disagreement",
                original={
                    "code": reason.code,
                    "citations": reason.citations,
                    "suggestion": item.copilot.suggestion.value,
                    "action_id": str(item.copilot.action_id),
                },
                corrected=json.loads(item.model_dump_json(exclude={"copilot"})),
                reviewer_id=review.reviewer_id,
                reason_codes=[reason.code],
                field_path=f"copilot:{reason.code}:{packet.index(reason)}",
            )
    final = await apply_route(
        conn,
        case.id,
        route,
        key=key,
        reasons=list(outcome.reasons),
        requests=list(outcome.requests),
        summary={
            Route.READY: "A reviewer approved every reason: Ready",
            Route.CLIENT_SIGNOFF: "A reviewer approved every reason: to the client for sign-off",
            Route.WAITING_ON_CANDIDATE: "A reviewer rejected an item: the candidate is asked again",
            Route.NEEDS_REVIEW: "A reviewer decided, but the case cannot move on yet",
        }[route],
        actor=str(review.reviewer_id),
        now=now,
        coordinator_channel=channel,
        frozen=case_frozen(await _security(conn, case.id), security_cleared),
        event_payload={"cleared": list(outcome.cleared), "rejected": list(outcome.rejected)},
    )
    return await _record_applied(conn, case.id, review.id, decision.kind, ROUTE_NODES[final])


def case_frozen(security_flag: bool, cleared_by_lead: bool) -> bool:
    """A security issue freezes outbound actions until a compliance lead clears it."""
    return security_flag and not cleared_by_lead


async def _security(conn: AsyncConnection, case_id: str) -> bool:
    return bool(
        (
            await conn.execute(
                text("SELECT security_flag FROM cases WHERE id = :id"), {"id": case_id}
            )
        ).scalar_one()
    )


async def _assign_placement(
    conn: AsyncConnection,
    case: cases.CaseRow,
    decision: AssignPlacement,
    *,
    review_id: uuid.UUID,
    actor: str,
) -> str:
    placement = (
        await conn.execute(
            text(
                "SELECT id, client_id, candidate_id, start_date, role FROM placements "
                "WHERE id = :id FOR UPDATE"
            ),
            {"id": decision.placement_id},
        )
    ).first()
    if placement is None:
        await cases.append_event(conn, case, "triage_refused", "That placement does not exist")
        return _stay(case.state)
    open_case = (
        await conn.execute(
            text(
                "SELECT id, lane, version FROM cases WHERE placement_id = :p "
                "AND state <> 'closed' AND id <> :me"
            ),
            {"p": placement.id, "me": case.id},
        )
    ).first()
    if open_case is not None:
        # The placement already has a case: this email's files join it and are checked there.
        uploads = [
            str(u)
            for u in (
                await conn.execute(
                    text("UPDATE uploads SET case_id = :to WHERE case_id = :me RETURNING id"),
                    {"to": open_case.id, "me": case.id},
                )
            ).scalars()
        ]
        for table in ("documents", "extractions"):
            await conn.execute(
                text(f"UPDATE {table} SET case_id = :to WHERE case_id = :me"),  # noqa: S608
                {"to": open_case.id, "me": case.id},
            )
        target = await cases.get_case(conn, open_case.id, lock=True)
        if target is not None:
            await cases.append_event(
                conn,
                target,
                "files_received",
                f"Files from triage case {case.id} were assigned to this case by a coordinator",
                actor=actor,
                payload={"from_case": case.id, "upload_ids": uploads},
            )
        if uploads:
            run = build_envelope(
                FilesReady(upload_id=uuid.UUID(uploads[0])),
                tenant_id=case.tenant_id,
                idempotency_key=f"case.run:triage:{review_id}",
                case_id=open_case.id,
                traceparent=current_traceparent(),
                message_id=uuid.uuid5(REVIEW_NAMESPACE, f"{review_id}:run"),
            )
            await write_outbox(conn, run, routing_key=lane_queue(_lane(open_case.lane)))
        await close_case(
            conn,
            case.id,
            reason=f"merged into {open_case.id}",
            summary=f"Assigned by a coordinator: the files joined case {open_case.id}",
            actor=actor,
        )
        return "closed"
    await conn.execute(
        text(
            """
            UPDATE cases
               SET client_id = :client, placement_id = :placement, candidate_id = :candidate,
                   start_date = :start, triage = false, updated_at = now(),
                   rule_set_version = (SELECT max(version) FROM rule_sets
                                        WHERE scope = :client AND layer = 'client'),
                   settings_version = (SELECT settings_version FROM clients WHERE id = :client)
             WHERE id = :id
            """
        ),
        {
            "client": placement.client_id,
            "placement": placement.id,
            "candidate": placement.candidate_id,
            "start": placement.start_date,
            "id": case.id,
        },
    )
    moved = await cases.get_case(conn, case.id, lock=True)
    if moved is not None:
        await cases.append_event(
            conn,
            moved,
            "triage_resolved",
            f"A coordinator assigned the case to the {placement.client_id} placement "
            f"({placement.role}); it is checked again",
            actor=actor,
            payload={"placement_id": str(placement.id), "client_id": placement.client_id},
        )
        await cases.notify(conn, moved)
    return "checking"


def _lane(value: str) -> Any:
    from lanyard_contracts.case import Lane

    return Lane(value)


async def _set_document_type(
    conn: AsyncConnection, case: cases.CaseRow, decision: SetDocumentType, *, actor: str
) -> str:
    row = (
        await conn.execute(
            text(
                "UPDATE documents SET document_type = :type WHERE id = :id AND case_id = :case "
                "AND deleted_at IS NULL RETURNING file_id"
            ),
            {"type": decision.document_type.value, "id": decision.document_id, "case": case.id},
        )
    ).first()
    if row is None:
        await cases.append_event(
            conn, case, "document_type_refused", "That document is not on this case"
        )
        return _stay(case.state)
    await conn.execute(
        text(
            "UPDATE extractions SET superseded_at = now() "
            "WHERE document_id = :id AND superseded_at IS NULL"
        ),
        {"id": decision.document_id},
    )
    await cases.append_event(
        conn,
        case,
        "document_type_set",
        f"A coordinator named a document: {decision.document_type.value.replace('_', ' ')}; "
        "it is read again with that type",
        actor=actor,
        payload={
            "document_id": str(decision.document_id),
            "file_id": str(row.file_id),
            "document_type": decision.document_type.value,
        },
    )
    return "checking"


FILED_NAMESPACE = uuid.UUID("3b0f6a52-8d1e-4c7a-9f25-6e0c1d2a7b48")


async def _latest_suggestion(
    conn: AsyncConnection, case_id: str, document_id: uuid.UUID
) -> dict[str, Any] | None:
    """The agent's suggestion for this document in the latest pass, if it made one."""
    row = (
        await conn.execute(
            text(
                "SELECT payload -> 'pass_summary' -> 'proposal' -> 'document_suggestions' AS items "
                "FROM case_events "
                "WHERE case_id = :case AND type = 'checking_finished' ORDER BY seq DESC LIMIT 1"
            ),
            {"case": case_id},
        )
    ).first()
    for item in (row.items if row is not None else None) or []:
        if str(item.get("document_id")) == str(document_id):
            return {k: item.get(k) for k in ("label", "kind", "sensitive")}
    return None


async def _answer_suggestion(
    conn: AsyncConnection,
    case: cases.CaseRow,
    decision: FileAsSupporting | LeaveDocumentUnknown,
    *,
    review_id: uuid.UUID,
    actor: str,
) -> str:
    """A person's answer to an unknown document (SPEC-37). Filing writes a new reading of the
    same document as a supporting document (the old one is superseded, nothing is read
    again), so the gate's UNKNOWN_DOCUMENT no longer cites it. Every answer is recorded with
    the suggestion it answered: the data a later spec uses to grow the list of kinds."""
    from lanyard_contracts.common import DocumentType
    from lanyard_contracts.documents import (
        Extraction,
        StrField,
        SupportingDocumentData,
        not_read,
    )

    row = (
        await conn.execute(
            text(
                """
                SELECT d.file_id, d.document_type, x.id AS extraction_id, x.data
                  FROM documents d
                  LEFT JOIN extractions x ON x.document_id = d.id AND x.superseded_at IS NULL
                 WHERE d.id = :id AND d.case_id = :case AND d.deleted_at IS NULL
                 ORDER BY x.created_at DESC NULLS LAST LIMIT 1
                """
            ),
            {"id": decision.document_id, "case": case.id},
        )
    ).first()
    if row is None or row.data is None or row.document_type != DocumentType.UNKNOWN.value:
        await cases.append_event(
            conn,
            case,
            "document_filing_refused",
            "Not filed: that document is not an unknown document on this case",
            actor=actor,
            payload={"document_id": str(decision.document_id)},
        )
        return _stay(case.state)
    suggestion = await _latest_suggestion(conn, case.id, decision.document_id)
    payload: dict[str, Any] = {
        "document_id": str(decision.document_id),
        "file_id": str(row.file_id),
        "suggestion": suggestion,
        "answer": decision.kind,
        "review_id": str(review_id),
    }
    if isinstance(decision, LeaveDocumentUnknown):
        await cases.append_event(
            conn,
            case,
            "document_filed",
            "A person left a document unknown",
            actor=actor,
            payload=payload,
        )
        return _stay(case.state)

    old = Extraction.model_validate(row.data)
    filed = old.model_copy(
        update={
            "data": SupportingDocumentData(
                holder_name=not_read(StrField)(),
                kind=decision.supporting_kind,
                label=decision.label,
            ),
        }
    )
    new_id = uuid.uuid5(FILED_NAMESPACE, f"{review_id}:{decision.document_id}")
    await conn.execute(
        text("UPDATE extractions SET superseded_at = now() WHERE id = :id"),
        {"id": row.extraction_id},
    )
    await conn.execute(
        text(
            """
            INSERT INTO extractions (id, tenant_id, document_id, case_id, run_id, schema_version,
                                     data, confidence)
            SELECT :new, tenant_id, document_id, case_id, run_id, schema_version,
                   CAST(:data AS jsonb), NULL
              FROM extractions WHERE id = :old
            ON CONFLICT (id) DO NOTHING
            """
        ),
        {"new": new_id, "old": row.extraction_id, "data": filed.model_dump_json()},
    )
    await conn.execute(
        text("UPDATE documents SET document_type = :type WHERE id = :id"),
        {"type": DocumentType.SUPPORTING_DOCUMENT.value, "id": decision.document_id},
    )
    payload.update(
        supporting_kind=decision.supporting_kind.value,
        label=decision.label,
        extraction_id=str(new_id),
    )
    what = decision.label or decision.supporting_kind.value.replace("_", " ")
    await cases.append_event(
        conn,
        case,
        "document_filed",
        f"A person filed a document as supporting: {what}"[:500],
        actor=actor,
        payload=payload,
    )
    return "regate"


RESCAN_STATES = (CaseState.WAITING_ON_CANDIDATE, CaseState.NEEDS_REVIEW, CaseState.READY)


async def _rescan(
    conn: AsyncConnection,
    case: cases.CaseRow,
    decision: RescanDocument | RescanCase,
    *,
    actor: str,
) -> str:
    """Check the case again (SPEC-35). The API refuses the states below; a decision that arrives
    after the case moved on is refused here too, so a stale rescan never interrupts a run."""
    if case.state not in RESCAN_STATES:
        await cases.append_event(
            conn,
            case,
            "rescan_refused",
            f"Not checked again: the case is {case.state.value.replace('_', ' ')}",
        )
        return _stay(case.state)
    if isinstance(decision, RescanDocument):
        row = (
            await conn.execute(
                text(
                    "SELECT file_id, document_type FROM documents "
                    "WHERE id = :id AND case_id = :case AND deleted_at IS NULL"
                ),
                {"id": decision.document_id, "case": case.id},
            )
        ).first()
        if row is None:
            await cases.append_event(
                conn, case, "rescan_refused", "Not read again: that document is not on this case"
            )
            return _stay(case.state)
        await conn.execute(
            text(
                "UPDATE extractions SET superseded_at = now() "
                "WHERE document_id = :id AND superseded_at IS NULL"
            ),
            {"id": decision.document_id},
        )
        summary = (
            f"A person asked to read the {str(row.document_type).replace('_', ' ')} again: "
            f"{decision.reason}"
        )
        payload: dict[str, Any] = {
            "document_id": str(decision.document_id),
            "file_id": str(row.file_id),
            "reason": decision.reason,
        }
    else:
        payload = {"mode": decision.mode.value, "reason": decision.reason}
        if decision.mode is RescanMode.REREAD:
            superseded = await conn.execute(
                text(
                    """
                    UPDATE extractions x SET superseded_at = now()
                      FROM documents d
                     WHERE d.id = x.document_id AND d.case_id = :case
                       AND d.deleted_at IS NULL AND x.superseded_at IS NULL
                    """
                ),
                {"case": case.id},
            )
            payload["readings_superseded"] = int(getattr(superseded, "rowcount", 0) or 0)
            summary = f"A person asked to read every document again: {decision.reason}"
        else:
            summary = f"A person asked to check the case again: {decision.reason}"
    await cases.append_event(
        conn, case, "rescan_requested", summary[:500], actor=actor, payload=payload
    )
    return "checking"
