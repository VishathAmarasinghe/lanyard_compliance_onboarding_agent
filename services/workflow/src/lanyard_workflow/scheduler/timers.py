"""Case timers: what each state schedules, and what each timer does when it fires (SPEC-18
commit 2, R18-2 to R18-4; architecture sections 8 and 15).

Scheduling happens inside `cases.transition`, in the same transaction as the state change:
leaving a state cancels its pending timers, and entering one schedules its own. Times are
counted in working days in the placement country's calendar (`py_common.calendar`).

- `reminder`, on entering Waiting on candidate: after the client's reminder interval it drafts
  a reminder (approval per the client's rules) and schedules the next; past the chase limit the
  case goes to Needs review.
- `review_timeout`, on entering Needs review: at the review time limit, a review nobody picked
  up is escalated one level (the compliance lead, on Slack).
- `signoff_timeout`, when the sign-off link is created: at its expiry, Needs review.
- `start_date_escalation`, the first time a case waits for anyone: N working days before the
  start, a case that is not Ready goes to Needs review (`START_DATE_AT_RISK`), the urgent lane,
  and the coordinators' Slack channel.
- `placement_started`, on entering Ready: on the start date the case closes and the placement
  is `started`.
- `pending_deadline`, from the gate for an item allowed after the start (Orbit's day 14): if
  it is still missing, Needs review citing the rule.

A timer resumes the case's thread (`case.timer_fired`); no process sleeps while a case waits.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from lanyard_contracts.case import CaseState, Reason, Route
from lanyard_contracts.common import ActionType, EmailPurpose
from lanyard_contracts.events import NotifySlackAction, Recipient, SendEmailAction
from lanyard_contracts.settings import ApprovalMode
from py_common.calendar import CalendarError, calendars
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases

log = logging.getLogger(__name__)

STATE_TIMERS = (
    "reminder",
    "chase_limit",
    "review_timeout",
    "signoff_timeout",
    "placement_started",
)
DEFAULT_REMINDER_DAYS = 2
DEFAULT_CHASE_LIMIT = 3
DEFAULT_ESCALATION_DAYS = 5
WORK_HOUR = time(9, 0)


# ----------------------------------------------------------------------------- calendar


async def case_country(conn: AsyncConnection, case: cases.CaseRow) -> str | None:
    if case.placement_id is not None:
        found = (
            await conn.execute(
                text("SELECT country FROM placements WHERE id = :id"), {"id": case.placement_id}
            )
        ).scalar_one_or_none()
        if found:
            return str(found)
    if case.client_id is not None:
        found = (
            await conn.execute(
                text("SELECT country FROM clients WHERE id = :id"), {"id": case.client_id}
            )
        ).scalar_one_or_none()
        return str(found) if found else None
    return None


def add_working_days(country: str | None, start: date, days: int) -> date:
    if country is not None:
        try:
            return calendars().for_country(country).add_working_days(start, days)
        except CalendarError:
            pass
    return start + timedelta(days=days)


def at_work_hour(day: date) -> datetime:
    return datetime.combine(day, WORK_HOUR, tzinfo=UTC)


async def _schedule(
    conn: AsyncConnection,
    case: cases.CaseRow,
    kind: str,
    fire_at: datetime,
    payload: dict[str, Any] | None = None,
) -> None:
    await conn.execute(
        text(
            """
            INSERT INTO scheduled_jobs (tenant_id, case_id, kind, fire_at, expected_case_version,
                                        payload)
            VALUES (:tenant, :case, :kind, :at, :version, CAST(:payload AS jsonb))
            """
        ),
        {
            "tenant": case.tenant_id,
            "case": case.id,
            "kind": kind,
            "at": fire_at,
            "version": case.version,
            "payload": json.dumps(payload or {}),
        },
    )


async def _pending(conn: AsyncConnection, case_id: str, kind: str) -> bool:
    found = (
        await conn.execute(
            text(
                "SELECT 1 FROM scheduled_jobs WHERE case_id = :case AND kind = :kind "
                "AND status = 'pending' LIMIT 1"
            ),
            {"case": case_id, "kind": kind},
        )
    ).first()
    return found is not None


async def schedule_state_timers(
    conn: AsyncConnection,
    case: cases.CaseRow,
    *,
    previous: CaseState,
    now: datetime | None = None,
) -> None:
    """Called by `cases.transition` after a move from `previous` to `case.state`."""
    current = now or datetime.now(UTC)
    await conn.execute(
        text(
            "UPDATE scheduled_jobs SET status = 'cancelled' WHERE case_id = :case "
            "AND status = 'pending' AND kind = ANY(:kinds)"
        ),
        {"case": case.id, "kinds": list(STATE_TIMERS)},
    )
    if case.state is CaseState.CLOSED:
        await conn.execute(
            text(
                "UPDATE scheduled_jobs SET status = 'cancelled' WHERE case_id = :case "
                "AND status = 'pending'"
            ),
            {"case": case.id},
        )
        return
    settings = await cases.client_settings(conn, case.client_id)
    country = await case_country(conn, case)
    if case.state is CaseState.WAITING_ON_CANDIDATE:
        days = int(settings.get("reminder_interval_working_days") or DEFAULT_REMINDER_DAYS)
        when = at_work_hour(add_working_days(country, current.date(), days))
        await _schedule(conn, case, "reminder", when, {"reminder": 1})
    elif case.state is CaseState.NEEDS_REVIEW:
        due = (
            await conn.execute(
                text("SELECT review_due_at FROM cases WHERE id = :id"), {"id": case.id}
            )
        ).scalar_one_or_none()
        if due is not None:
            await _schedule(conn, case, "review_timeout", due)
    elif case.state is CaseState.READY and case.start_date is not None:
        await _schedule(conn, case, "placement_started", at_work_hour(case.start_date))
    waiting = case.state in (
        CaseState.WAITING_ON_CANDIDATE,
        CaseState.NEEDS_REVIEW,
        CaseState.CLIENT_SIGNOFF,
    )
    if (
        waiting
        and case.start_date is not None
        and not await _pending(conn, case.id, "start_date_escalation")
        and not await _escalated(conn, case.id)
    ):
        days = int(settings.get("escalation_working_days_before_start") or DEFAULT_ESCALATION_DAYS)
        at_risk = at_work_hour(add_working_days(country, case.start_date, -days))
        await _schedule(conn, case, "start_date_escalation", max(at_risk, current))


async def _escalated(conn: AsyncConnection, case_id: str) -> bool:
    return (
        await conn.execute(
            text(
                "SELECT 1 FROM scheduled_jobs WHERE case_id = :case "
                "AND kind = 'start_date_escalation' AND status = 'fired' LIMIT 1"
            ),
            {"case": case_id},
        )
    ).first() is not None


# ------------------------------------------------------------------------------ firing


def _stay(state: CaseState) -> str:
    return {
        CaseState.WAITING_ON_CANDIDATE: "waiting_on_candidate",
        CaseState.NEEDS_REVIEW: "needs_review",
        CaseState.CLIENT_SIGNOFF: "client_signoff",
        CaseState.READY: "ready",
        CaseState.CLOSED: "closed",
    }.get(state, "stay")


async def _slack(
    conn: AsyncConnection, case: cases.CaseRow, *, what: str, channel: str, message: str
) -> None:
    from lanyard_workflow.actions.plan import PlannedAction, action_id_for, action_key
    from lanyard_workflow.actions.writer import write_actions

    key = action_key(case.id, ActionType.NOTIFY_SLACK, what, case.version)
    await write_actions(
        conn,
        case,
        [
            PlannedAction(
                key=key,
                action_id=action_id_for(key),
                params=NotifySlackAction(channel=channel, text=message[:4000]),
                mode=ApprovalMode.AUTOMATIC,
                summary=f"Tell the coordinators: {what.replace('_', ' ')}",
            )
        ],
    )


async def _missing_titles(conn: AsyncConnection, case_id: str) -> list[str]:
    from lanyard_workflow.review.route import latest_decision

    last = await latest_decision(conn, case_id)
    if last is None:
        return []
    ids = [i["requirement_id"] for i in last.items or [] if i.get("status") != "satisfied"]
    if not ids:
        return []
    rows = (
        await conn.execute(
            text(
                "SELECT DISTINCT ON (r.requirement_id) r.requirement_id, r.title "
                "FROM requirements r JOIN rule_sets rs ON rs.id = r.rule_set_id "
                "WHERE r.requirement_id = ANY(:ids) ORDER BY r.requirement_id, rs.version DESC"
            ),
            {"ids": ids},
        )
    ).all()
    titles = {row.requirement_id: row.title for row in rows}
    return [titles.get(i, i) for i in ids]


async def handle_timer(
    conn: AsyncConnection,
    case_id: str,
    job_id: uuid.UUID,
    *,
    now: datetime,
    coordinator_channel: str,
) -> str:
    """Act on a fired timer; returns where the case's graph goes next (`stay` to wait)."""
    from lanyard_workflow.review.route import apply_route, close_case

    case = await cases.get_case(conn, case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {case_id}")
    job = (
        await conn.execute(
            text(
                "SELECT id, kind, payload, expected_case_version, status FROM scheduled_jobs "
                "WHERE id = :id AND case_id = :case"
            ),
            {"id": job_id, "case": case_id},
        )
    ).first()
    if job is None:
        return _stay(case.state)
    handled = (
        await conn.execute(
            text(
                "SELECT payload ->> 'next' FROM case_events WHERE case_id = :case "
                "AND type = 'timer_handled' AND payload ->> 'job_id' = :job LIMIT 1"
            ),
            {"case": case_id, "job": str(job_id)},
        )
    ).scalar_one_or_none()
    if handled is not None:
        return str(handled)
    settings = await cases.client_settings(conn, case.client_id)
    kind = str(job.kind)
    next_node = _stay(case.state)
    key = f"timer:{job_id}"

    if kind == "reminder" and case.state is CaseState.WAITING_ON_CANDIDATE:
        number = int((job.payload or {}).get("reminder", 1))
        limit = int(settings.get("chase_limit", DEFAULT_CHASE_LIMIT))
        if number > limit:
            route = await apply_route(
                conn,
                case_id,
                Route.NEEDS_REVIEW,
                key=key,
                reasons=[
                    Reason(
                        code="CHASE_LIMIT_REACHED",
                        text=f"The candidate was reminded {limit} time(s) and has not sent "
                        "what is missing; a person decides what happens next.",
                        citations=[f"timer:{job_id}"],
                    )
                ],
                summary="The chase limit was reached: a person must follow up",
                actor="system",
                now=now,
                coordinator_channel=coordinator_channel,
            )
            next_node = route.value
        else:
            await _send_reminder(conn, case, number, settings)
            days = int(settings.get("reminder_interval_working_days") or DEFAULT_REMINDER_DAYS)
            country = await case_country(conn, case)
            await _schedule(
                conn,
                case,
                "reminder",
                at_work_hour(add_working_days(country, now.date(), days)),
                {"reminder": number + 1},
            )
    elif kind == "review_timeout" and case.state is CaseState.NEEDS_REVIEW:
        decided = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM reviews WHERE case_id = :case "
                    "AND case_version >= :version"
                ),
                {"case": case_id, "version": job.expected_case_version},
            )
        ).scalar_one()
        if not decided:
            await cases.append_event(
                conn,
                case,
                "review_escalated",
                "Not picked up within the review time limit: escalated to the compliance lead",
                payload={"level": "compliance_lead", "job_id": str(job_id)},
            )
            await conn.execute(
                text(
                    "INSERT INTO audit_log (tenant_id, actor, action, target, details) "
                    "VALUES (:t, 'system', 'review.escalated', :target, '{}'::jsonb)"
                ),
                {"t": case.tenant_id, "target": f"case:{case_id}"},
            )
            await _slack(
                conn,
                case,
                what="review_escalated",
                channel=coordinator_channel,
                message=f"Escalated to the compliance lead: case {case_id} has waited longer "
                "than its review time limit.",
            )
    elif kind == "signoff_timeout" and case.state is CaseState.CLIENT_SIGNOFF:
        open_token = (
            await conn.execute(
                text(
                    "SELECT 1 FROM signoff_tokens WHERE case_id = :case AND used_at IS NULL "
                    "AND expires_at > :now LIMIT 1"
                ),
                {"case": case_id, "now": now},
            )
        ).first()
        if open_token is None:
            route = await apply_route(
                conn,
                case_id,
                Route.NEEDS_REVIEW,
                key=key,
                reasons=[
                    Reason(
                        code="SIGNOFF_EXPIRED",
                        text="The client did not sign off before the link expired; a "
                        "coordinator follows up.",
                        citations=[f"timer:{job_id}"],
                    )
                ],
                summary="The sign-off link expired without an answer",
                actor="system",
                now=now,
                coordinator_channel=coordinator_channel,
            )
            next_node = route.value
    elif kind == "start_date_escalation" and case.state not in (
        CaseState.READY,
        CaseState.CLOSED,
    ):
        next_node = await _escalate_start_date(
            conn, case, job_id, settings, now=now, channel=coordinator_channel
        )
    elif kind == "placement_started" and case.state is CaseState.READY:
        await close_case(
            conn,
            case_id,
            reason="placement started",
            summary="The placement started; the case is closed",
            actor="system",
            placement_status="started",
        )
        next_node = "closed"
    elif kind == "pending_deadline" and case.state not in (CaseState.CLOSED,):
        next_node = await _pending_deadline(
            conn, case, job, now=now, channel=coordinator_channel, key=key
        )

    await conn.execute(
        text("UPDATE scheduled_jobs SET status = 'fired', fired_at = now() WHERE id = :id"),
        {"id": job_id},
    )
    moved = await cases.get_case(conn, case_id, lock=True)
    if moved is not None:
        await cases.append_event(
            conn,
            moved,
            "timer_handled",
            f"Timer {kind.replace('_', ' ')} fired",
            payload={"job_id": str(job_id), "kind": kind, "next": next_node},
        )
    return next_node


async def _send_reminder(
    conn: AsyncConnection, case: cases.CaseRow, number: int, settings: dict[str, Any]
) -> None:
    from lanyard_workflow.actions.plan import PlannedAction, action_id_for, action_key, render_email
    from lanyard_workflow.actions.writer import write_actions
    from lanyard_workflow.gate.apply import plan_facts

    facts = await plan_facts(conn, case, str(settings.get("slack_channel") or ""))
    if not facts.candidate_email:
        await cases.append_event(
            conn, case, "reminder_not_drafted", "No candidate email on the case for a reminder"
        )
        return
    missing = await _missing_titles(conn, case.id)
    items = "\n".join(f"- {t}" for t in missing) or "- The documents we asked for"
    subject, body = render_email(facts, EmailPurpose.REMINDER, items)
    key = action_key(case.id, ActionType.SEND_EMAIL, f"reminder:{number}", case.version)
    mode = (
        facts.settings.approval_mode(ActionType.SEND_EMAIL, EmailPurpose.REMINDER)
        if facts.settings is not None
        else ApprovalMode.APPROVAL_REQUIRED
    )
    action = PlannedAction(
        key=key,
        action_id=action_id_for(key),
        params=SendEmailAction(
            purpose=EmailPurpose.REMINDER,
            recipient=Recipient.CANDIDATE,
            to=[facts.candidate_email],
            subject=subject,
            body_text=body,
            in_reply_to=facts.last_message_id,
            references=list(facts.references),
            provider_thread_id=facts.provider_thread_id,
        ),
        mode=mode,
        summary=f"Remind the candidate (reminder {number})",
        email_purpose=EmailPurpose.REMINDER,
        recipient=Recipient.CANDIDATE,
        templated=True,
        payload={"reminder": number, "items": missing},
    )
    counts = await write_actions(conn, case, [action])
    await cases.append_event(
        conn,
        case,
        "reminder_drafted",
        f"Reminder {number} to the candidate drafted"
        + (" (waiting for approval)" if counts["awaiting_approval"] else ""),
        payload={"reminder": number, "key": key},
    )


async def _escalate_start_date(
    conn: AsyncConnection,
    case: cases.CaseRow,
    job_id: uuid.UUID,
    settings: dict[str, Any],
    *,
    now: datetime,
    channel: str,
) -> str:
    from lanyard_workflow.review.route import apply_route

    days = int(settings.get("escalation_working_days_before_start") or DEFAULT_ESCALATION_DAYS)
    start = case.start_date.isoformat() if case.start_date else "soon"
    await conn.execute(
        text(
            "UPDATE cases SET priority = 'urgent', lane = 'urgent', updated_at = now() "
            "WHERE id = :id"
        ),
        {"id": case.id},
    )
    await _slack(
        conn,
        case,
        what="start_date_at_risk",
        channel=channel,
        message=f"Start date at risk: case {case.id} starts on {start} and is not Ready "
        f"({case.state.value.replace('_', ' ')}).",
    )
    reason = Reason(
        code="START_DATE_AT_RISK",
        text=f"The placement starts on {start}, within {days} working days, and the case is "
        "not Ready.",
        citations=[f"timer:{job_id}"],
    )
    if case.state in (
        CaseState.NEEDS_REVIEW,
        CaseState.CLIENT_SIGNOFF,
        CaseState.CHECKING,
        CaseState.RECEIVED,
    ):
        # Already with a person (or about to be): the reason joins the history, the review
        # packet is kept as it is, and the case moves to the urgent lane.
        await cases.append_event(
            conn, case, "start_date_at_risk", reason.text, payload={"job_id": str(job_id)}
        )
        return _stay(case.state)
    route = await apply_route(
        conn,
        case.id,
        Route.NEEDS_REVIEW,
        key=f"timer:{job_id}",
        reasons=[reason],
        summary="The start date is at risk: a person must act",
        actor="system",
        now=now,
        coordinator_channel=channel,
    )
    return route.value


async def _pending_deadline(
    conn: AsyncConnection,
    case: cases.CaseRow,
    job: Any,
    *,
    now: datetime,
    channel: str,
    key: str,
) -> str:
    from lanyard_workflow.review.route import apply_route

    payload = job.payload or {}
    requirement_id = str(payload.get("requirement_id", ""))
    requirement = (
        await conn.execute(
            text(
                "SELECT r.title, r.document_type, r.conditions FROM requirements r "
                "JOIN rule_sets rs ON rs.id = r.rule_set_id WHERE r.requirement_id = :rid "
                "ORDER BY rs.version DESC LIMIT 1"
            ),
            {"rid": requirement_id},
        )
    ).first()
    if requirement is None:
        return _stay(case.state)
    accepted = list((requirement.conditions or {}).get("accepted_types") or []) or [
        requirement.document_type
    ]
    received = (
        await conn.execute(
            text(
                "SELECT count(*) FROM extractions x JOIN documents d ON d.id = x.document_id "
                "WHERE x.case_id = :case AND x.superseded_at IS NULL AND d.deleted_at IS NULL "
                "AND x.data -> 'data' ->> 'document_type' = ANY(:types)"
            ),
            {"case": case.id, "types": accepted},
        )
    ).scalar_one()
    if received:
        return _stay(case.state)
    text_ = (
        f"{requirement.title} was allowed after the start, until "
        f"{payload.get('deadline', 'the deadline')}, and has still not arrived."
    )
    if case.state is CaseState.NEEDS_REVIEW:
        await cases.append_event(
            conn, case, "pending_item_overdue", text_, payload={"requirement_id": requirement_id}
        )
        return _stay(case.state)
    route = await apply_route(
        conn,
        case.id,
        Route.NEEDS_REVIEW,
        key=key,
        reasons=[
            Reason(
                code="PENDING_ITEM_OVERDUE",
                text=text_,
                citations=[f"rule:{requirement_id}", f"timer:{job.id}"],
            )
        ],
        summary=f"{requirement.title} is overdue",
        actor="system",
        now=now,
        coordinator_channel=channel,
    )
    return route.value
