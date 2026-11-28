"""The decisions consumers: `case.review_decided`, `case.signoff_decided`, `case.timer_fired`
(SPEC-16 commit 2, SPEC-18; architecture sections 15 and 17).

Each message resumes the case's paused thread exactly once:

1. Drop it if stale: a routing decision made on a case version that has since moved on (new
   files arrived, a timer fired) is recorded as discarded and changes nothing. Facts a person
   recorded (a right-to-work check, a correction) and approvals are never stale.
2. Record the decision in its own committed transaction (`reviews`, keyed by the review ID; a
   `signoff_decided` event, keyed by the token), so the graph node that applies it can read it.
3. Unless it was already applied, resume the thread with a signal that carries only IDs
   (`CaseRunner.deliver`). The node applies it in one transaction, keyed, so a redelivered
   message or a node that runs again repeats nothing. If another runner holds the case, the
   message is retried after a delay.

Action approvals (`DecideApproval`) do not resume the thread: they release, edit or refuse one
outbound action in the consumer's own transaction (`review.approvals`).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from lanyard_contracts.events import (
    ReviewDecidedEnvelope,
    SignoffDecidedEnvelope,
    TimerFiredEnvelope,
    TimerKind,
)
from lanyard_contracts.review import (
    CorrectField,
    DecideApproval,
    RecordRtwCheck,
    ReopenCase,
)
from py_common.db import Database
from py_common.messaging.consumer import MessageContext
from py_common.messaging.errors import PermanentError, StaleMessage
from sqlalchemy import text

from lanyard_workflow import cases
from lanyard_workflow.review.apply import applied
from lanyard_workflow.review.approvals import decide_approval
from lanyard_workflow.review.signoff import record_signoff
from lanyard_workflow.runner import CaseRunner

log = logging.getLogger(__name__)

# Decisions that record a fact rather than choose a route: never dropped as stale.
FACTS = (CorrectField, RecordRtwCheck, ReopenCase)
# Timers that belong to the state the case was in when they were set.
VERSION_BOUND = frozenset(
    {
        TimerKind.REMINDER,
        TimerKind.CHASE_LIMIT,
        TimerKind.REVIEW_TIMEOUT,
        TimerKind.SIGNOFF_TIMEOUT,
        TimerKind.PLACEMENT_STARTED,
    }
)


async def _discard(
    db: Database, tenant: str, case_id: str, what: str, payload: dict[str, str]
) -> None:
    async with db.transaction(tenant) as conn:
        case = await cases.get_case(conn, case_id, lock=True)
        if case is not None:
            await cases.append_event(
                conn,
                case,
                "decision_discarded",
                f"{what} arrived after the case had moved on, so it was not applied",
                payload=payload,
            )


async def record_review(db: Database, envelope: ReviewDecidedEnvelope) -> None:
    decided = envelope.payload
    decision = decided.decision
    codes: list[str] = []
    if decision.kind == "decide_reasons":
        codes = [d.reject_reason_code for d in decision.decisions if d.reject_reason_code]
    elif decision.kind == "reject":
        codes = [decision.reason_code]
    async with db.transaction(envelope.tenant_id) as conn:
        await conn.execute(
            text(
                """
                INSERT INTO reviews (id, tenant_id, case_id, reviewer_id, case_version,
                                     decision_kind, decision, reason_codes, created_at)
                VALUES (:id, :tenant, :case, :reviewer, :version, :kind, CAST(:decision AS jsonb),
                        :codes, :at)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": decided.review_id,
                "tenant": envelope.tenant_id,
                "case": envelope.case_id,
                "reviewer": decided.reviewer_id,
                "version": envelope.expected_case_version,
                "kind": decision.kind,
                "decision": json.dumps(json.loads(decision.model_dump_json())),
                "codes": codes,
                "at": decided.decided_at,
            },
        )


async def handle_review_decided(runner: CaseRunner, db: Database, context: MessageContext) -> None:
    envelope = context.envelope
    if not isinstance(envelope, ReviewDecidedEnvelope):
        raise PermanentError(f"the review consumer got {envelope.type.value}")
    decision = envelope.payload.decision
    if isinstance(decision, DecideApproval):
        await decide_approval(context.connection, envelope, decision)
        return
    case = await cases.get_case(context.connection, envelope.case_id)
    if case is None:
        raise PermanentError(f"no case {envelope.case_id}")
    review_id = envelope.payload.review_id
    if await applied(context.connection, case.id, review_id) is not None:
        log.info("review already applied; nothing to do")
        return
    if not isinstance(decision, FACTS) and envelope.expected_case_version < case.version:
        await _discard(
            db,
            envelope.tenant_id,
            case.id,
            "A review decision",
            {"review_id": str(review_id), "kind": decision.kind},
        )
        raise StaleMessage(
            f"review made at version {envelope.expected_case_version}, case at {case.version}"
        )
    await record_review(db, envelope)
    async with db.transaction(envelope.tenant_id) as conn:
        if await applied(conn, case.id, review_id) is not None:
            log.info("review already applied; nothing to do")
            return
    delivered = await runner.deliver(
        envelope.tenant_id, case.id, {"kind": "decision", "review_id": str(review_id)}
    )
    if not delivered:
        raise PermanentError("the case is not waiting for a decision")


async def handle_signoff_decided(runner: CaseRunner, db: Database, context: MessageContext) -> None:
    envelope = context.envelope
    if not isinstance(envelope, SignoffDecidedEnvelope):
        raise PermanentError(f"the sign-off consumer got {envelope.type.value}")
    case = await cases.get_case(context.connection, envelope.case_id)
    if case is None:
        raise PermanentError(f"no case {envelope.case_id}")
    signed = envelope.payload
    async with db.transaction(envelope.tenant_id) as conn:
        await record_signoff(
            conn,
            case.id,
            token_id=signed.token_id,
            decision=signed.decision.decision.value,
            comment=signed.decision.comment,
            signer_email=signed.signer_email,
            decided_at=signed.decided_at,
        )
    if envelope.expected_case_version < case.version:
        await _discard(
            db,
            envelope.tenant_id,
            case.id,
            "The client's sign-off",
            {"token_id": str(signed.token_id)},
        )
        raise StaleMessage("sign-off for an earlier version of the case")
    delivered = await runner.deliver(
        envelope.tenant_id, case.id, {"kind": "signoff", "token_id": str(signed.token_id)}
    )
    if not delivered:
        raise PermanentError("the case is not waiting for sign-off")


async def handle_timer_fired(runner: CaseRunner, db: Database, context: MessageContext) -> None:
    envelope = context.envelope
    if not isinstance(envelope, TimerFiredEnvelope):
        raise PermanentError(f"the timer consumer got {envelope.type.value}")
    case = await cases.get_case(context.connection, envelope.case_id)
    if case is None:
        raise PermanentError(f"no case {envelope.case_id}")
    timer = envelope.payload
    if timer.kind in VERSION_BOUND and envelope.expected_case_version < case.version:
        async with db.transaction(envelope.tenant_id) as conn:
            await conn.execute(
                text(
                    "UPDATE scheduled_jobs SET status = 'cancelled' WHERE id = :id "
                    "AND status = 'pending'"
                ),
                {"id": timer.job_id},
            )
        raise StaleMessage(f"{timer.kind.value} timer for an earlier version of the case")
    delivered = await runner.deliver(
        envelope.tenant_id, case.id, {"kind": "timer", "job_id": str(timer.job_id)}
    )
    if not delivered:
        log.warning("timer fired for a case that is not waiting", extra={"kind": timer.kind.value})


def now() -> datetime:
    return datetime.now(UTC)
