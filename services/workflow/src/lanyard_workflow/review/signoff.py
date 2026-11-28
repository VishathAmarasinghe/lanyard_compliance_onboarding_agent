"""Client sign-off links (SPEC-18 commit 4, architecture section 10 flow 4, R18-6).

A link is signed, single-use and expiring, and only its hash is stored:

    token = "<token id hex>.<HMAC-SHA256(secret, 'signoff:' + token id hex), 32 hex>"

The workflow creates the token row (its SHA-256 hash and expiry) when a case enters Client
sign-off, and drafts the sign-off request to the client's HR contact with a `{signoff_link}`
placeholder. The raw token is never written anywhere: the action runner rebuilds it from the
token ID and the secret when it sends the approved email, and the API checks the signature and
the hash, then marks the token used in the same statement that accepts the decision.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from lanyard_contracts.common import ActionType, EmailPurpose
from lanyard_contracts.events import Recipient, SendEmailAction
from lanyard_contracts.settings import ApprovalMode
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.actions.plan import PlannedAction, action_id_for, action_key, render_email
from lanyard_workflow.actions.writer import write_actions
from lanyard_workflow.gate.apply import plan_facts
from lanyard_workflow.review.tokens import (
    DEFAULT_TTL_HOURS,
    LINK_PLACEHOLDER,
    sign_token,
    token_hash,
    token_id_for,
)


async def open_token(conn: AsyncConnection, case_id: str) -> Any:
    """The case's newest token that is still usable, if any."""
    return (
        await conn.execute(
            text(
                """
                SELECT id, expires_at FROM signoff_tokens
                 WHERE case_id = :case AND used_at IS NULL AND expires_at > now()
                 ORDER BY created_at DESC LIMIT 1
                """
            ),
            {"case": case_id},
        )
    ).first()


async def ensure_signoff_request(
    conn: AsyncConnection,
    case_id: str,
    *,
    now: datetime,
    coordinator_channel: str,
    secret: str,
) -> uuid.UUID | None:
    """Create the case's sign-off token and draft the request to client HR (once per entry).

    Returns the token ID, or None when the client has no sign-off contact (the case then
    stays for a coordinator, with an event saying why)."""
    case = await cases.get_case(conn, case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {case_id}")
    facts = await plan_facts(conn, case, coordinator_channel)
    settings = facts.settings
    hr = facts.hr_contact
    if settings is None or hr is None:
        await cases.append_event(
            conn,
            case,
            "signoff_not_requested",
            "No sign-off contact is configured for this client; a coordinator must follow up",
        )
        return None
    token_id = token_id_for(case_id, case.version)
    ttl = settings.signoff.link_ttl_hours or DEFAULT_TTL_HOURS
    expires = now + timedelta(hours=ttl)
    inserted = (
        await conn.execute(
            text(
                """
                INSERT INTO signoff_tokens (id, tenant_id, case_id, token_hash, expires_at)
                VALUES (:id, :tenant, :case, :hash, :expires)
                ON CONFLICT (id) DO NOTHING
                RETURNING id
                """
            ),
            {
                "id": token_id,
                "tenant": case.tenant_id,
                "case": case_id,
                "hash": token_hash(sign_token(token_id, secret)),
                "expires": expires,
            },
        )
    ).scalar_one_or_none()
    if inserted is None:
        return token_id  # already requested for this entry
    subject, body = render_email(facts, EmailPurpose.SIGNOFF_REQUEST, "")
    body = body.replace("{signoff_expires}", expires.astimezone(UTC).strftime("%d %B %Y %H:%M UTC"))
    if LINK_PLACEHOLDER not in body:
        body += f"\n\nApprove or reject here: {LINK_PLACEHOLDER}"
    key = action_key(case_id, ActionType.SEND_EMAIL, "signoff_request", case.version)
    action = PlannedAction(
        key=key,
        action_id=action_id_for(key),
        params=SendEmailAction(
            purpose=EmailPurpose.SIGNOFF_REQUEST,
            recipient=Recipient.CLIENT_HR,
            to=[hr],
            subject=subject,
            body_text=body,
        ),
        mode=settings.approval_mode(ActionType.SEND_EMAIL, EmailPurpose.SIGNOFF_REQUEST),
        summary="Ask the client's HR to sign off",
        email_purpose=EmailPurpose.SIGNOFF_REQUEST,
        recipient=Recipient.CLIENT_HR,
        templated=False,
        payload={"token_id": str(token_id), "expires_at": expires.isoformat()},
    )
    counts = await write_actions(conn, case, [action])
    await conn.execute(
        text(
            """
            INSERT INTO scheduled_jobs (tenant_id, case_id, kind, fire_at, expected_case_version,
                                        payload)
            VALUES (:tenant, :case, 'signoff_timeout', :at, :version, CAST(:payload AS jsonb))
            """
        ),
        {
            "tenant": case.tenant_id,
            "case": case_id,
            "at": expires,
            "version": case.version,
            "payload": json.dumps({"token_id": str(token_id)}),
        },
    )
    waits = action.mode is ApprovalMode.APPROVAL_REQUIRED
    await cases.append_event(
        conn,
        case,
        "signoff_requested",
        "Drafted the sign-off request to the client's HR"
        + (" (waiting for approval)" if waits else ""),
        payload={
            "token_id": str(token_id),
            "expires_at": expires.isoformat(),
            "key": key,
            "awaiting_approval": counts["awaiting_approval"],
        },
    )
    return token_id


async def record_signoff(
    conn: AsyncConnection,
    case_id: str,
    *,
    token_id: uuid.UUID,
    decision: str,
    comment: str | None,
    signer_email: str | None,
    decided_at: datetime,
) -> bool:
    """Keep the client's answer on the case (once per token); False when already recorded."""
    found = (
        await conn.execute(
            text(
                "SELECT 1 FROM case_events WHERE case_id = :case AND type = 'signoff_decided' "
                "AND payload ->> 'token_id' = :token LIMIT 1"
            ),
            {"case": case_id, "token": str(token_id)},
        )
    ).first()
    if found is not None:
        return False
    case = await cases.get_case(conn, case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {case_id}")
    words = "approved" if decision == "approve" else "rejected"
    await cases.append_event(
        conn,
        case,
        "signoff_decided",
        f"The client's HR {words} the placement"
        + (f": {comment}" if comment and decision != "approve" else ""),
        actor="client_hr",
        payload={
            "token_id": str(token_id),
            "decision": decision,
            "comment": comment,
            "signer": signer_email,
            "decided_at": decided_at.isoformat(),
        },
    )
    return True


async def apply_signoff(
    conn: AsyncConnection,
    case_id: str,
    token_id: uuid.UUID,
    *,
    now: datetime,
    coordinator_channel: str,
) -> str:
    """Approve moves the case to Ready (with its hand-off); reject returns it to Needs review
    with HR's comment (R18-6). Returns the next node, `stay` when there is nothing to do."""
    from lanyard_contracts.case import CaseState, Reason, Route

    from lanyard_workflow.review.dataset import add_candidate
    from lanyard_workflow.review.route import apply_route

    case = await cases.get_case(conn, case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {case_id}")
    event = (
        await conn.execute(
            text(
                "SELECT payload FROM case_events WHERE case_id = :case "
                "AND type = 'signoff_decided' AND payload ->> 'token_id' = :token LIMIT 1"
            ),
            {"case": case_id, "token": str(token_id)},
        )
    ).scalar_one_or_none()
    key = f"signoff:{token_id}"
    done = (
        await conn.execute(
            text(
                "SELECT final_route FROM decisions WHERE case_id = :case "
                "AND versions ->> 'decision_key' = :key LIMIT 1"
            ),
            {"case": case_id, "key": key},
        )
    ).scalar_one_or_none()
    if done is not None:
        return str(done)
    if event is None or case.state is not CaseState.CLIENT_SIGNOFF:
        return "stay"
    if event.get("decision") == "approve":
        route = await apply_route(
            conn,
            case_id,
            Route.READY,
            key=key,
            reasons=[
                Reason(
                    code="CLIENT_SIGNED_OFF",
                    text="The client's HR approved the placement through the sign-off link.",
                    citations=[f"signoff:{token_id}"],
                )
            ],
            summary="The client signed off: Ready",
            actor="client_hr",
            now=now,
            coordinator_channel=coordinator_channel,
        )
        return route.value
    comment = str(event.get("comment") or "no comment given")
    await add_candidate(
        conn,
        tenant_id=case.tenant_id,
        case_id=case_id,
        review_id=None,
        kind="signoff_reject",
        original={"route": "client_signoff"},
        corrected={"decision": "reject", "comment": comment},
        reviewer_id=None,
    )
    route = await apply_route(
        conn,
        case_id,
        Route.NEEDS_REVIEW,
        key=key,
        reasons=[
            Reason(
                code="CLIENT_SIGNOFF_REJECTED",
                text=f"The client's HR rejected the placement: {comment}"[:2000],
                citations=[f"signoff:{token_id}"],
            )
        ],
        summary="The client's HR rejected the placement: back to review",
        actor="client_hr",
        now=now,
        coordinator_channel=coordinator_channel,
    )
    return route.value
