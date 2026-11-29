"""The live activity board, workflow side (SPEC-29, ADR-0046).

The API opens a card for each email and upload. Here the workflow adds the steps it performs and
finishes the cards:

- `handle_files_ready` finishes the scan step, adds the match step and links the card to its case.
- The case runner opens a card for a resumed run (a decision, a timer, a sign-off, a withdrawal)
  and, when the case's run pauses, finishes every running card of the case with where the case
  now rests (`settle_case`).
- The graph's nodes add the agent pass, the decision and the actions as steps of every running
  card of the case (`case_step`).
- The agent's tool calls are written live by `LiveSteps`, on short transactions of their own.
- The action runner opens one `send` card per outbound action.
- The scheduler deletes finished cards after the retention window (`purge`).

Every write is followed by `pg_notify` in the same transaction, so the board shows only work that
committed. Text on a card comes from the templates here, never from documents or the model.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from lanyard_contracts.activity import (
    ACTIVITY_CHANGED_CHANNEL,
    ActivityChanged,
    ActivityKind,
    ActivityStage,
    ActivityStatus,
    ActivityStepStatus,
)
from lanyard_contracts.case import CaseState
from py_common.db import Database
from py_common.telemetry import current_trace_id
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

log = logging.getLogger(__name__)

STALE_AFTER = timedelta(hours=24)

# Where a case rests when its run pauses, as a card's outcome.
RESTING: dict[CaseState, str] = {
    CaseState.NEEDS_REVIEW: "Needs review: waiting for a person",
    CaseState.WAITING_ON_CANDIDATE: "Waiting on the candidate",
    CaseState.CLIENT_SIGNOFF: "Waiting for the client's sign-off",
    CaseState.READY: "Ready: every required item is verified",
    CaseState.CLOSED: "Case closed",
}

# The agent's tools, as a person would say what it is doing. Unknown tools (an MCP tool, a new
# one) fall back to their name.
TOOL_LABELS: dict[str, str] = {
    "list_attachments": "Listing the attachments",
    "read_document": "Reading a document",
    "get_client_rules": "Looking up the client's rules",
    "search_policy": "Searching the client's policy",
    "check_dates": "Checking the document dates",
    "check_passport_mrz": "Checking the passport's machine-readable zone",
    "check_university": "Checking the university",
    "compare_fields": "Comparing details across documents",
    "compare_names": "Comparing names across documents",
    "validate_nic": "Validating the national identity card number",
    "find_past_placement": "Looking for a past placement",
    "resolve_client": "Working out the client",
    "resolve_institution": "Working out the institution",
    "request_human_review": "Asking for a person's review",
    "draft_email": "Drafting the email to the candidate",
    "propose_route": "Proposing the outcome",
    "check_public_holiday": "Checking public holidays",
}

TIMER_TITLES: dict[str, str] = {
    "reminder": "Reminder to the candidate",
    "chase_limit": "Chasing limit reached",
    "review_timeout": "Review time limit",
    "signoff_timeout": "Sign-off time limit",
    "pending_deadline": "Pending deadline",
    "start_date_escalation": "Start date at risk",
    "placement_started": "Placement start date",
    "retention": "Document retention",
}

RESUME_TITLES: dict[str, str] = {
    "decision": "A person's decision",
    "signoff": "The client's sign-off",
    "withdraw": "Withdrawn",
    "files_arrived": "New files",
}

SEND_TITLES: dict[str, str] = {
    "send_email": "Sending an email",
    "notify_slack": "Message to the coordinators",
    "save_record": "Saving the case record",
    "append_sheet_row": "Adding a row to the client's spreadsheet",
    "update_client_system": "Updating the client's system",
}


def _clip(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    value = " ".join(value.split())
    if not value:
        return None
    return value if len(value) <= limit else value[: limit - 1] + "…"


def tool_label(name: str) -> str:
    return TOOL_LABELS.get(name) or _clip(f"Tool: {name.replace('_', ' ')}", 200) or "Tool"


async def notify(conn: AsyncConnection, card_id: uuid.UUID) -> None:
    """Tell the API's stream; delivered only if this transaction commits."""
    row = (
        await conn.execute(
            text("SELECT tenant_id, client_id, case_id FROM activity WHERE id = :id"),
            {"id": card_id},
        )
    ).first()
    if row is None:
        return
    message = ActivityChanged(
        tenant_id=row.tenant_id,
        activity_id=card_id,
        client_id=row.client_id,
        has_case=row.case_id is not None,
        changed_at=datetime.now(UTC),
    )
    await conn.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": ACTIVITY_CHANGED_CHANNEL, "payload": message.model_dump_json()},
    )


async def open_card(
    conn: AsyncConnection,
    tenant_id: str,
    kind: ActivityKind,
    title: str,
    *,
    case_id: str | None = None,
    client_id: str | None = None,
    idempotency_key: str | None = None,
) -> uuid.UUID:
    """A new running card; with `idempotency_key`, the existing card for that key."""
    trace_id = current_trace_id()
    params = {
        "tenant": tenant_id,
        "kind": kind.value,
        "title": _clip(title, 200) or kind.value,
        "case": case_id,
        "client": client_id,
        "key": idempotency_key,
        "trace": trace_id,
    }
    if idempotency_key is not None:
        existing = (
            await conn.execute(
                text(
                    "SELECT id FROM activity WHERE tenant_id = :tenant AND idempotency_key = :key"
                ),
                params,
            )
        ).scalar_one_or_none()
        if existing is not None:
            return uuid.UUID(str(existing))
    card = (
        await conn.execute(
            text(
                """
                INSERT INTO activity (tenant_id, kind, title, case_id, client_id,
                                      idempotency_key, trace_id)
                VALUES (:tenant, :kind, :title, :case, :client, :key, :trace)
                RETURNING id
                """
            ),
            params,
        )
    ).scalar_one()
    await notify(conn, card)
    return uuid.UUID(str(card))


async def add_step(
    conn: AsyncConnection,
    card_id: uuid.UUID,
    stage: ActivityStage,
    label: str,
    *,
    status: ActivityStepStatus = ActivityStepStatus.DONE,
    detail: str | None = None,
    notify_now: bool = True,
) -> uuid.UUID:
    finished = status is not ActivityStepStatus.RUNNING
    step = (
        await conn.execute(
            text(
                """
                INSERT INTO activity_steps (tenant_id, activity_id, stage, status, label, detail,
                                            finished_at)
                SELECT tenant_id, id, :stage, :status, :label, :detail,
                       CASE WHEN :finished THEN clock_timestamp() END
                  FROM activity WHERE id = :card
                RETURNING id
                """
            ),
            {
                "card": card_id,
                "stage": stage.value,
                "status": status.value,
                "label": _clip(label, 200) or stage.value,
                "detail": _clip(detail, 500),
                "finished": finished,
            },
        )
    ).scalar_one()
    await _touch(conn, card_id, notify_now)
    return uuid.UUID(str(step))


async def finish_steps(
    conn: AsyncConnection,
    step_ids: Sequence[uuid.UUID],
    *,
    status: ActivityStepStatus = ActivityStepStatus.DONE,
    detail: str | None = None,
) -> None:
    """Finish steps started earlier (running → `status`)."""
    if not step_ids:
        return
    cards = (
        await conn.execute(
            text(
                """
                UPDATE activity_steps
                   SET status = :status, finished_at = clock_timestamp(),
                       detail = COALESCE(:detail, detail)
                 WHERE id = ANY(:ids) AND status = 'running'
                RETURNING activity_id
                """
            ),
            {"ids": list(step_ids), "status": status.value, "detail": _clip(detail, 500)},
        )
    ).scalars()
    for card in set(cards):
        await _touch(conn, uuid.UUID(str(card)), True)


async def finish_stage(
    conn: AsyncConnection,
    card_id: uuid.UUID,
    stage: ActivityStage,
    *,
    status: ActivityStepStatus = ActivityStepStatus.DONE,
    detail: str | None = None,
    label: str | None = None,
) -> None:
    """Finish the card's running step of `stage`, or add it finished when there is none."""
    updated = (
        await conn.execute(
            text(
                """
                UPDATE activity_steps
                   SET status = :status, finished_at = clock_timestamp(),
                       detail = COALESCE(:detail, detail), label = COALESCE(:label, label)
                 WHERE activity_id = :card AND stage = :stage AND status = 'running'
                RETURNING id
                """
            ),
            {
                "card": card_id,
                "stage": stage.value,
                "status": status.value,
                "detail": _clip(detail, 500),
                "label": _clip(label, 200),
            },
        )
    ).first()
    if updated is None:
        await add_step(
            conn, card_id, stage, label or stage.value.capitalize(), status=status, detail=detail
        )
    else:
        await _touch(conn, card_id, True)


async def _touch(conn: AsyncConnection, card_id: uuid.UUID, notify_now: bool) -> None:
    await conn.execute(
        text("UPDATE activity SET updated_at = now() WHERE id = :id"), {"id": card_id}
    )
    if notify_now:
        await notify(conn, card_id)


async def finish(
    conn: AsyncConnection,
    card_id: uuid.UUID,
    status: ActivityStatus,
    outcome: str,
) -> None:
    """Finish a card; steps still running end with it (failed when the card failed)."""
    step_status = (
        ActivityStepStatus.FAILED
        if status in (ActivityStatus.FAILED, ActivityStatus.STALLED)
        else ActivityStepStatus.DONE
    )
    await conn.execute(
        text(
            """
            UPDATE activity_steps SET status = :status, finished_at = clock_timestamp()
             WHERE activity_id = :card AND status = 'running'
            """
        ),
        {"card": card_id, "status": step_status.value},
    )
    await conn.execute(
        text(
            """
            UPDATE activity SET status = :status, outcome = :outcome, finished_at = now(),
                                updated_at = now()
             WHERE id = :card AND status = 'running'
            """
        ),
        {"card": card_id, "status": status.value, "outcome": _clip(outcome, 500)},
    )
    await notify(conn, card_id)


async def running_cards(conn: AsyncConnection, case_id: str) -> list[uuid.UUID]:
    rows = await conn.execute(
        text(
            "SELECT id FROM activity WHERE case_id = :case AND status = 'running' "
            "ORDER BY started_at"
        ),
        {"case": case_id},
    )
    return [uuid.UUID(str(row)) for row in rows.scalars()]


async def case_step(
    conn: AsyncConnection,
    case_id: str,
    stage: ActivityStage,
    label: str,
    *,
    status: ActivityStepStatus = ActivityStepStatus.DONE,
    detail: str | None = None,
) -> list[uuid.UUID]:
    """The same step on every running card of the case (a pass covers all of them)."""
    steps = []
    for card in await running_cards(conn, case_id):
        steps.append(await add_step(conn, card, stage, label, status=status, detail=detail))
    return steps


async def case_finish_stage(
    conn: AsyncConnection,
    case_id: str,
    stage: ActivityStage,
    *,
    status: ActivityStepStatus = ActivityStepStatus.DONE,
    detail: str | None = None,
    label: str | None = None,
) -> None:
    for card in await running_cards(conn, case_id):
        await finish_stage(conn, card, stage, status=status, detail=detail, label=label)


async def link_upload(
    conn: AsyncConnection,
    upload_id: uuid.UUID,
    case_id: str,
    client_id: str | None,
) -> list[uuid.UUID]:
    """The card the API opened for this upload now belongs to `case_id`."""
    rows = await conn.execute(
        text(
            """
            UPDATE activity SET case_id = :case, client_id = :client, updated_at = now(),
                                trace_id = COALESCE(trace_id, :trace)
             WHERE upload_id = :upload
            RETURNING id
            """
        ),
        {"case": case_id, "client": client_id, "upload": upload_id, "trace": current_trace_id()},
    )
    return [uuid.UUID(str(row)) for row in rows.scalars()]


async def upload_cards(conn: AsyncConnection, upload_id: uuid.UUID) -> list[uuid.UUID]:
    rows = await conn.execute(
        text("SELECT id FROM activity WHERE upload_id = :upload AND status = 'running'"),
        {"upload": upload_id},
    )
    return [uuid.UUID(str(row)) for row in rows.scalars()]


async def settle_case(
    conn: AsyncConnection, case_id: str, *, waiting_uploads: Sequence[str] = ()
) -> int:
    """The case's run paused: every running card of the case is done, ending where it rests.

    A card whose upload no Checking pass has covered yet (`waiting_uploads`) stays open: the
    next run checks it."""
    state = (
        await conn.execute(text("SELECT state FROM cases WHERE id = :id"), {"id": case_id})
    ).scalar_one_or_none()
    if state is None:
        return 0
    try:
        outcome = RESTING.get(CaseState(state)) or f"Paused while {state.replace('_', ' ')}"
    except ValueError:
        outcome = "Paused"
    waiting = (
        set(
            (
                await conn.execute(
                    text("SELECT id FROM activity WHERE upload_id = ANY(CAST(:ids AS uuid[]))"),
                    {"ids": list(waiting_uploads)},
                )
            ).scalars()
        )
        if waiting_uploads
        else set()
    )
    cards = [card for card in await running_cards(conn, case_id) if card not in waiting]
    for card in cards:
        await add_step(conn, card, ActivityStage.FINISHED, outcome, notify_now=False)
        await finish(conn, card, ActivityStatus.DONE, outcome)
    return len(cards)


async def trace_card(conn: AsyncConnection, case_id: str, trace_id: str | None) -> None:
    """Point the case's running cards at the agent run's trace."""
    if trace_id is None:
        return
    await conn.execute(
        text("UPDATE activity SET trace_id = :trace WHERE case_id = :case AND status = 'running'"),
        {"trace": trace_id, "case": case_id},
    )


async def purge(conn: AsyncConnection, *, now: datetime, retention_hours: int) -> tuple[int, int]:
    """Close cards running for a day as stalled, then delete finished cards past retention."""
    stalled = (
        await conn.execute(
            text(
                """
                SELECT id FROM activity WHERE status = 'running' AND started_at < :limit
                """
            ),
            {"limit": now - STALE_AFTER},
        )
    ).scalars()
    closed = 0
    for card in list(stalled):
        await finish(
            conn,
            uuid.UUID(str(card)),
            ActivityStatus.STALLED,
            "Stopped without finishing; see the case history",
        )
        closed += 1
    deleted = (
        await conn.execute(
            text("DELETE FROM activity WHERE status <> 'running' AND finished_at < :limit"),
            {"limit": now - timedelta(hours=retention_hours)},
        )
    ).rowcount
    return closed, int(deleted or 0)


# ------------------------------------------------------------------------ live agent tool steps


@dataclass(frozen=True)
class LiveSteps:
    """Writes the agent's tool calls as they happen, each on its own short transaction: the
    run itself holds no transaction. Never raises into the agent."""

    db: Database
    tenant_id: str
    case_id: str

    async def started(self, tool: str) -> list[uuid.UUID]:
        try:
            async with self.db.transaction(self.tenant_id) as conn:
                return await case_step(
                    conn,
                    self.case_id,
                    ActivityStage.TOOL,
                    tool_label(tool),
                    status=ActivityStepStatus.RUNNING,
                )
        except Exception:
            log.warning("activity tool step not written", exc_info=True)
            return []

    async def finished(self, steps: list[uuid.UUID], *, ok: bool, detail: str | None) -> None:
        if not steps:
            return
        try:
            async with self.db.transaction(self.tenant_id) as conn:
                await finish_steps(
                    conn,
                    steps,
                    status=ActivityStepStatus.DONE if ok else ActivityStepStatus.WARNING,
                    detail=detail,
                )
        except Exception:
            log.warning("activity tool step not finished", exc_info=True)


LIVE_STEPS: ContextVar[LiveSteps | None] = ContextVar("lanyard_activity_live_steps", default=None)


# ----------------------------------------------------------------------- outbound action cards


async def card_for_key(conn: AsyncConnection, tenant_id: str, key: str) -> uuid.UUID | None:
    found = (
        await conn.execute(
            text("SELECT id FROM activity WHERE tenant_id = :tenant AND idempotency_key = :key"),
            {"tenant": tenant_id, "key": key},
        )
    ).scalar_one_or_none()
    return uuid.UUID(str(found)) if found is not None else None


async def send_started(
    conn: AsyncConnection, tenant_id: str, case_id: str, key: str, action_type: str, attempt: int
) -> None:
    """An outbound action is being performed: its card (one per action) shows a running step."""
    client = (
        await conn.execute(text("SELECT client_id FROM cases WHERE id = :id"), {"id": case_id})
    ).scalar_one_or_none()
    title = SEND_TITLES.get(action_type, action_type.replace("_", " ").capitalize())
    card = await open_card(
        conn,
        tenant_id,
        ActivityKind.SEND,
        title,
        case_id=case_id,
        client_id=client,
        idempotency_key=key,
    )
    await conn.execute(
        text(
            "UPDATE activity SET status = 'running', finished_at = NULL, outcome = NULL "
            "WHERE id = :id AND status = 'failed'"
        ),
        {"id": card},
    )
    await add_step(
        conn,
        card,
        ActivityStage.SENDING,
        "Performing the action" if attempt <= 1 else f"Trying again (attempt {attempt})",
        status=ActivityStepStatus.RUNNING,
    )


async def send_finished(
    conn: AsyncConnection,
    tenant_id: str,
    key: str,
    *,
    status: ActivityStatus,
    outcome: str,
    step_status: ActivityStepStatus,
) -> None:
    card = await card_for_key(conn, tenant_id, key)
    if card is None:
        return
    await finish_stage(conn, card, ActivityStage.SENDING, status=step_status, detail=outcome)
    if status is not ActivityStatus.RUNNING:
        await finish(conn, card, status, outcome)
