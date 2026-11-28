"""Release, edit or refuse an outbound action that waits for a person (SPEC-16 commit 3).

The act step (the gate, or a person's route) writes an action that needs approval as a pending
`approvals` row instead of an outbox message (architecture section 15: an action-level approval
is "an approval request from the workflow's act step"). A decision arrives as `case.review_decided`
carrying `DecideApproval`, and in the consumer's transaction, under the approval's row lock:

- approve: the action goes to the outbox exactly as drafted;
- edit: the reviewer's subject and body replace the draft's (recipients never change), and that
  version goes to the outbox; the original and the edit are kept;
- reject: nothing is sent, with the reason code.

A decision on an approval that is no longer pending changes nothing, so a replayed message or a
second click never sends twice; the outbox and the action runner are keyed by the approval's
idempotency key as well. Each decision gets an audit entry and a case event.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from lanyard_contracts.common import ActionType
from lanyard_contracts.events import (
    ActionParams,
    ActionRequested,
    ReviewDecidedEnvelope,
    SendEmailAction,
    build_envelope,
)
from lanyard_contracts.review import ApprovalVerdict, DecideApproval
from py_common.messaging.errors import PermanentError
from py_common.outbox import write_outbox
from py_common.telemetry import current_traceparent
from pydantic import TypeAdapter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.review.dataset import add_candidate

log = logging.getLogger(__name__)

_ACTION: TypeAdapter[Any] = TypeAdapter(ActionParams)


async def decide_approval(
    conn: AsyncConnection, envelope: ReviewDecidedEnvelope, decision: DecideApproval
) -> str:
    """Apply one approval decision; returns the approval's status afterwards."""
    row = (
        await conn.execute(
            text(
                """
                SELECT id, case_id, action_type, email_purpose, status, payload, idempotency_key
                  FROM approvals WHERE id = :id FOR UPDATE
                """
            ),
            {"id": decision.approval_id},
        )
    ).first()
    if row is None or row.case_id != envelope.case_id:
        raise PermanentError("no such approval on this case")
    if row.status != "pending":
        log.info("approval already decided; nothing changes", extra={"status": row.status})
        return str(row.status)
    reviewer = envelope.payload.reviewer_id
    verdict = decision.decision
    case = await cases.get_case(conn, row.case_id, lock=True)
    if case is None:
        raise PermanentError(f"no case {row.case_id}")
    payload = dict(row.payload)
    label = (row.email_purpose or row.action_type).replace("_", " ")

    if verdict.decision is ApprovalVerdict.REJECT:
        await conn.execute(
            text(
                """
                UPDATE approvals SET status = 'rejected', approver_id = :by, decided_at = now(),
                       reject_reason_code = :code, batch_approval_id = :batch
                 WHERE id = :id
                """
            ),
            {
                "by": reviewer,
                "code": verdict.reject_reason_code,
                "batch": decision.batch_approval_id,
                "id": row.id,
            },
        )
        status = "rejected"
        summary = f"The {label} was rejected ({verdict.reject_reason_code}); nothing was sent"
    else:
        action = _ACTION.validate_python(payload["action"])
        status = "approved"
        if verdict.decision is ApprovalVerdict.EDIT:
            if not isinstance(action, SendEmailAction) or verdict.edited_email is None:
                raise PermanentError("only an email can be edited before it is sent")
            original = {"subject": action.subject, "body_text": action.body_text}
            action = action.model_copy(
                update={
                    "subject": verdict.edited_email.subject,
                    "body_text": verdict.edited_email.body_text,
                }
            )
            payload["edited"] = {
                "subject": action.subject,
                "body_text": action.body_text,
                "by": str(reviewer),
            }
            status = "edited"
            await add_candidate(
                conn,
                tenant_id=case.tenant_id,
                case_id=case.id,
                review_id=envelope.payload.review_id,
                kind="approval_edit",
                original=original,
                corrected=payload["edited"],
                reviewer_id=reviewer,
            )
        await conn.execute(
            text(
                """
                UPDATE approvals SET status = :status, approver_id = :by, decided_at = now(),
                       payload = CAST(:payload AS jsonb), batch_approval_id = :batch
                 WHERE id = :id
                """
            ),
            {
                "status": status,
                "by": reviewer,
                "payload": json.dumps(payload),
                "batch": decision.batch_approval_id,
                "id": row.id,
            },
        )
        released = build_envelope(
            ActionRequested(action_id=payload["action_id"], approval_id=row.id, action=action),
            tenant_id=case.tenant_id,
            idempotency_key=row.idempotency_key,
            case_id=case.id,
            traceparent=current_traceparent() or envelope.traceparent,
        )
        await write_outbox(conn, released)
        summary = (
            f"The {label} was approved"
            + (" with edits" if status == "edited" else "")
            + (" in a batch" if decision.batch_approval_id else "")
            + " and is being sent"
            if ActionType(row.action_type) is ActionType.SEND_EMAIL
            else f"The {label} was approved and is running"
        )
    await cases.append_event(
        conn,
        case,
        "approval_decided",
        summary,
        actor=str(reviewer),
        payload={
            "approval_id": str(row.id),
            "status": status,
            "batch_approval_id": str(decision.batch_approval_id)
            if decision.batch_approval_id
            else None,
        },
    )
    await conn.execute(
        text(
            """
            INSERT INTO audit_log (tenant_id, actor, action, target, details)
            VALUES (:tenant, :actor, :action, :target, CAST(:details AS jsonb))
            """
        ),
        {
            "tenant": case.tenant_id,
            "actor": str(reviewer),
            "action": f"approval.{status}",
            "target": f"approval:{row.id}",
            "details": json.dumps(
                {
                    "case_id": case.id,
                    "action_type": row.action_type,
                    "email_purpose": row.email_purpose,
                    "batch_approval_id": str(decision.batch_approval_id)
                    if decision.batch_approval_id
                    else None,
                    "reject_reason_code": verdict.reject_reason_code,
                }
            ),
        },
    )
    return status
