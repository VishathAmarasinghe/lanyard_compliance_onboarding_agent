"""Write planned actions in the gate's own transaction (architecture section 8, SPEC-15 commit 3).

The workflow never calls the outside world from a node that might run again. An automatic
action becomes an `action.requested` message in the outbox, with its idempotency key, and a
`pending` row in `action_runs`; an action that needs a person becomes a pending `approvals` row
(SPEC-16 releases it). Both tables are unique on the key, so a node that runs twice writes each
action once.

A newer document request replaces the older ones (SPEC-30 build 1): before a `candidate_request`
or `resend_request` approval is written, every older *pending* approval of the same case and
purpose becomes `superseded`, so the queue holds one current request per case and purpose. An
approved but not yet sent approval belongs to the action runner and is never touched.
"""

from __future__ import annotations

import json

from lanyard_contracts.common import EmailPurpose
from lanyard_contracts.events import ActionRequested, build_envelope
from lanyard_contracts.settings import ApprovalMode
from py_common.outbox import write_outbox
from py_common.telemetry import current_traceparent
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.actions.plan import PlannedAction
from lanyard_workflow.cases import CaseRow

SUPERSEDABLE = frozenset({EmailPurpose.CANDIDATE_REQUEST, EmailPurpose.RESEND_REQUEST})


async def _supersede_older(conn: AsyncConnection, case: CaseRow, action: PlannedAction) -> int:
    """Withdraw older pending requests of the same purpose; returns how many were replaced."""
    if action.email_purpose not in SUPERSEDABLE:
        return 0
    result = await conn.execute(
        text(
            """
            UPDATE approvals SET status = 'superseded', decided_at = now(), approver_id = NULL
             WHERE tenant_id = :tenant AND case_id = :case AND email_purpose = :purpose
               AND status = 'pending' AND idempotency_key <> :key
            RETURNING id
            """
        ),
        {
            "tenant": case.tenant_id,
            "case": case.id,
            "purpose": action.email_purpose.value if action.email_purpose else None,
            "key": action.key,
        },
    )
    replaced = [str(r.id) for r in result]
    if replaced:
        await cases.append_event(
            conn,
            case,
            "approval_superseded",
            "An older request was replaced by a newer draft",
            payload={"superseded": replaced, "email_purpose": action.email_purpose},
        )
    return len(replaced)


async def write_actions(
    conn: AsyncConnection, case: CaseRow, planned: list[PlannedAction]
) -> dict[str, int]:
    counts = {"queued": 0, "awaiting_approval": 0}
    for action in planned:
        params = json.loads(action.params.model_dump_json())
        if action.mode is ApprovalMode.APPROVAL_REQUIRED:
            await _supersede_older(conn, case, action)
            await conn.execute(
                text(
                    """
                    INSERT INTO approvals (tenant_id, case_id, action_type, email_purpose,
                                           recipient, payload, status, templated,
                                           idempotency_key)
                    VALUES (:tenant, :case, :type, :purpose, :recipient,
                            CAST(:payload AS jsonb), 'pending', :templated, :key)
                    ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
                    """
                ),
                {
                    "tenant": case.tenant_id,
                    "case": case.id,
                    "type": action.action_type.value,
                    "purpose": action.email_purpose.value if action.email_purpose else None,
                    "recipient": action.recipient.value if action.recipient else None,
                    "payload": json.dumps(
                        {
                            "action_id": str(action.action_id),
                            "action": params,
                            "summary": action.summary,
                            **action.payload,
                        }
                    ),
                    "templated": action.templated,
                    "key": action.key,
                },
            )
            counts["awaiting_approval"] += 1
            continue
        await conn.execute(
            text(
                """
                INSERT INTO action_runs (id, tenant_id, case_id, idempotency_key, action_type)
                VALUES (:id, :tenant, :case, :key, :type)
                ON CONFLICT DO NOTHING
                """
            ),
            {
                "id": action.action_id,
                "tenant": case.tenant_id,
                "case": case.id,
                "key": action.key,
                "type": action.action_type.value,
            },
        )
        envelope = build_envelope(
            ActionRequested(action_id=action.action_id, action=action.params),
            tenant_id=case.tenant_id,
            idempotency_key=action.key,
            case_id=case.id,
            traceparent=current_traceparent(),
        )
        await write_outbox(conn, envelope)
        counts["queued"] += 1
    return counts
