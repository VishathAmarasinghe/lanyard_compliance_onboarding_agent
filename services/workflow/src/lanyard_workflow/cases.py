"""Case rows, their history and their state changes (architecture sections 8 and 16).

Only the workflow changes a case's state. Every change happens under a row lock on the case:
the state and version move together, a `case_events` row records it, and a Postgres NOTIFY
tells the API's live stream, all in one transaction. Moving to the state a case is already in
does nothing, so a graph node that re-runs after a crash repeats no effect.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from lanyard_contracts.case import CASE_CHANGED_CHANNEL, CaseChanged, CaseState
from opentelemetry import trace
from py_common.telemetry import set_attributes
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

log = logging.getLogger(__name__)

# Allowed moves (architecture section 8). Any open case may also close (withdrawn, rejected).
TRANSITIONS: dict[CaseState, frozenset[CaseState]] = {
    CaseState.RECEIVED: frozenset({CaseState.CHECKING}),
    CaseState.CHECKING: frozenset(
        {
            CaseState.WAITING_ON_CANDIDATE,
            CaseState.NEEDS_REVIEW,
            CaseState.CLIENT_SIGNOFF,
            CaseState.READY,
        }
    ),
    CaseState.WAITING_ON_CANDIDATE: frozenset({CaseState.CHECKING, CaseState.NEEDS_REVIEW}),
    CaseState.NEEDS_REVIEW: frozenset(
        {
            CaseState.CHECKING,
            CaseState.READY,
            CaseState.CLIENT_SIGNOFF,
            CaseState.WAITING_ON_CANDIDATE,
        }
    ),
    CaseState.CLIENT_SIGNOFF: frozenset(
        {CaseState.CHECKING, CaseState.READY, CaseState.NEEDS_REVIEW}
    ),
    # Ready back to a person only when a hand-off to the client's system failed (SPEC-19 R19-3).
    CaseState.READY: frozenset({CaseState.CHECKING, CaseState.NEEDS_REVIEW}),
    CaseState.CLOSED: frozenset({CaseState.CHECKING}),
}


class InvalidTransitionError(RuntimeError):
    """A move the case workflow does not allow (a bug, never a user error)."""


@dataclass(frozen=True)
class CaseRow:
    id: str
    tenant_id: str
    client_id: str | None
    placement_id: Any
    candidate_id: Any
    state: CaseState
    version: int
    priority: str
    lane: str
    start_date: date | None
    triage: bool


_SELECT = """
    SELECT id, tenant_id, client_id, placement_id, candidate_id, state, version, priority, lane,
           start_date, triage
      FROM cases WHERE id = :id
"""


def _row(row: Any) -> CaseRow:
    return CaseRow(
        id=row.id,
        tenant_id=row.tenant_id,
        client_id=row.client_id,
        placement_id=row.placement_id,
        candidate_id=row.candidate_id,
        state=CaseState(row.state),
        version=row.version,
        priority=row.priority,
        lane=row.lane,
        start_date=row.start_date,
        triage=row.triage,
    )


async def get_case(conn: AsyncConnection, case_id: str, *, lock: bool = False) -> CaseRow | None:
    result = await conn.execute(text(_SELECT + (" FOR UPDATE" if lock else "")), {"id": case_id})
    row = result.first()
    return _row(row) if row else None


async def append_event(
    conn: AsyncConnection,
    case: CaseRow,
    event_type: str,
    summary: str,
    *,
    actor: str = "system",
    state: CaseState | None = None,
    payload: dict[str, Any] | None = None,
) -> int:
    """Add one row to the case's history; the caller holds the case's row lock."""
    body = {"summary": summary[:2000], **(payload or {})}
    result = await conn.execute(
        text(
            """
            INSERT INTO case_events (tenant_id, case_id, seq, type, payload, actor, state)
            SELECT :tenant, :case, COALESCE(MAX(seq), 0) + 1, :type, CAST(:payload AS jsonb),
                   :actor, :state
              FROM case_events WHERE case_id = :case
            RETURNING seq
            """
        ),
        {
            "tenant": case.tenant_id,
            "case": case.id,
            "type": event_type,
            "payload": json.dumps(body, default=str),
            "actor": actor[:200],
            "state": state.value if state else None,
        },
    )
    return int(result.scalar_one())


async def notify(conn: AsyncConnection, case: CaseRow) -> None:
    """Tell the API's live stream; delivered only if this transaction commits."""
    message = CaseChanged(
        tenant_id=case.tenant_id,
        case_id=case.id,
        client_id=case.client_id,
        state=case.state,
        version=case.version,
        changed_at=datetime.now(UTC),
    )
    await conn.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": CASE_CHANGED_CHANNEL, "payload": message.model_dump_json()},
    )


async def transition(
    conn: AsyncConnection,
    case_id: str,
    to: CaseState,
    *,
    summary: str,
    actor: str = "system",
    payload: dict[str, Any] | None = None,
    review_hours: int | None = None,
) -> CaseRow:
    """Move a case to `to`; a no-op when it is already there."""
    case = await get_case(conn, case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {case_id}")
    if case.state is to:
        return case
    if to is not CaseState.CLOSED and to not in TRANSITIONS[case.state]:
        raise InvalidTransitionError(f"{case.state.value} -> {to.value} is not allowed")
    result = await conn.execute(
        text(
            """
            UPDATE cases
               SET state = :to,
                   version = version + 1,
                   updated_at = now(),
                   closed_at = CASE WHEN :to = 'closed' THEN now() ELSE NULL END,
                   review_due_at = CASE
                       WHEN CAST(:hours AS integer) IS NULL THEN NULL
                       ELSE now() + make_interval(hours => CAST(:hours AS integer))
                   END
             WHERE id = :id
            RETURNING version
            """
        ),
        {"to": to.value, "id": case_id, "hours": review_hours},
    )
    moved = CaseRow(**{**case.__dict__, "state": to, "version": int(result.scalar_one())})
    await append_event(
        conn, moved, "state_changed", summary, actor=actor, state=to, payload=payload
    )
    await notify(conn, moved)
    # The new state's timers, in the same transaction (SPEC-18): no process sleeps on a case.
    from lanyard_workflow.scheduler.timers import schedule_state_timers

    await schedule_state_timers(conn, moved, previous=case.state)
    record_transition(case, to)
    log.info("case moved", extra={"case_id": case_id, "from": case.state.value, "to": to.value})
    return moved


def record_transition(case: CaseRow, to: CaseState) -> None:
    """A state transition as an event on the current `invoke_workflow` span (section 23)."""
    span = trace.get_current_span()
    if not span.is_recording():
        return
    span.add_event(
        "lanyard.case.transition",
        {"lanyard.case.state_from": case.state.value, "lanyard.case.state_to": to.value},
    )
    set_attributes(
        span,
        {
            "lanyard.case_id": case.id,
            "lanyard.client_id": case.client_id,
            "lanyard.case.state_to": to.value,
        },
    )


async def client_settings(conn: AsyncConnection, client_id: str | None) -> dict[str, Any]:
    if client_id is None:
        return {}
    result = await conn.execute(
        text("SELECT settings FROM clients WHERE id = :client"), {"client": client_id}
    )
    settings = result.scalar_one_or_none()
    return dict(settings) if isinstance(settings, dict) else {}
