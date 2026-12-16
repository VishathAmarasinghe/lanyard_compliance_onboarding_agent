"""Read-only loaders for the copilot: one case's record, its run trail and its readings.

Every query is keyed by the turn's own case ID (and runs under the turn's tenant), so a tool
can never reach another case, whatever a document or question says (rule 14). Readings are
summarised exactly as the case agent sees them (`summarise_extraction`): sensitive values are
never shown, only whether they were found and what the checks said.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from lanyard_agent_tools.summaries import DocumentReadSummary, is_sensitive, summarise_extraction
from lanyard_contracts.case import ItemStatus, Reason
from lanyard_contracts.documents import ExtractedField, Extraction
from py_common.masking import mask
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True)
class CaseDocument:
    document_id: uuid.UUID
    file_id: uuid.UUID
    document_type: str
    filename: str
    pages: tuple[int, ...]


@dataclass(frozen=True)
class PendingMessage:
    approval_id: uuid.UUID
    action_type: str
    email_purpose: str | None
    recipient: str | None
    summary: str | None
    subject: str | None


@dataclass(frozen=True)
class ClientActionView:
    """One of the client's mapped MCP write actions, as a card names it."""

    action_id: str
    label: str
    connection: str
    tool: str
    trigger: str
    approval: str


@dataclass(frozen=True)
class CaseSnapshot:
    """What the copilot knows about its case when the turn starts."""

    case_id: str
    tenant_id: str
    client_id: str | None
    client_name: str | None
    state: str
    version: int
    triage: bool
    security_flag: bool
    priority: str
    closed_reason: str | None
    rule_set_version: int | None
    opened_at: datetime
    candidate_name: str | None
    role: str | None
    contract_type: str | None
    country: str | None
    start_date: date | None
    reasons: tuple[Reason, ...]
    items: tuple[ItemStatus, ...]
    final_route: str | None
    documents: tuple[CaseDocument, ...]
    pending_messages: tuple[PendingMessage, ...]
    item_titles: dict[str, str] = field(default_factory=dict)
    agent_runs: int = 0
    client_actions: tuple[ClientActionView, ...] = ()
    """The client's mapped MCP actions (SPEC-32), for Run now cards."""

    def client_action(self, action_id: str) -> ClientActionView | None:
        return next((a for a in self.client_actions if a.action_id == action_id), None)

    def document(self, document_id: uuid.UUID | str) -> CaseDocument | None:
        wanted = str(document_id)
        return next((d for d in self.documents if str(d.document_id) == wanted), None)


async def load_snapshot(conn: AsyncConnection, case_id: str) -> CaseSnapshot | None:
    row = (
        await conn.execute(
            text(
                """
                SELECT c.id, c.tenant_id, c.client_id, cl.name AS client_name, c.state,
                       c.version, c.triage, c.security_flag, c.priority, c.closed_reason,
                       c.rule_set_version, c.created_at, c.start_date AS case_start,
                       cand.full_name, p.role, p.contract_type, p.country, p.start_date,
                       cl.settings -> 'mcp_actions' AS mcp_actions
                  FROM cases c
                  LEFT JOIN clients cl ON cl.id = c.client_id
                  LEFT JOIN placements p ON p.id = c.placement_id
                  LEFT JOIN candidates cand ON cand.id = c.candidate_id
                 WHERE c.id = :id
                """
            ),
            {"id": case_id},
        )
    ).first()
    if row is None:
        return None
    decision = (
        await conn.execute(
            text(
                "SELECT reasons, items, final_route FROM decisions WHERE case_id = :id "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"id": case_id},
        )
    ).first()
    reasons: list[Reason] = []
    items: list[ItemStatus] = []
    for raw in (decision.reasons if decision else None) or []:
        try:
            reasons.append(Reason.model_validate(raw))
        except ValidationError:
            continue
    for raw in (decision.items if decision else None) or []:
        try:
            items.append(ItemStatus.model_validate(raw))
        except ValidationError:
            continue
    documents = (
        await conn.execute(
            text(
                """
                SELECT d.id, d.file_id, d.document_type, f.filename, d.pages
                  FROM documents d JOIN upload_files f ON f.id = d.file_id
                 WHERE d.case_id = :id AND d.deleted_at IS NULL
                 ORDER BY d.created_at, f.filename
                """
            ),
            {"id": case_id},
        )
    ).all()
    approvals = (
        await conn.execute(
            text(
                """
                SELECT id, action_type, email_purpose, recipient, payload FROM approvals
                 WHERE case_id = :id AND status = 'pending' ORDER BY created_at
                """
            ),
            {"id": case_id},
        )
    ).all()
    titles = (
        await conn.execute(
            text(
                """
                SELECT DISTINCT ON (r.requirement_id) r.requirement_id, r.title
                  FROM requirements r JOIN rule_sets rs ON rs.id = r.rule_set_id
                 WHERE r.requirement_id = ANY(:ids) ORDER BY r.requirement_id, rs.version DESC
                """
            ),
            {"ids": [i.requirement_id for i in items]},
        )
    ).all()
    runs = (
        await conn.execute(
            text("SELECT count(*) FROM agent_runs WHERE case_id = :id"), {"id": case_id}
        )
    ).scalar_one()
    return CaseSnapshot(
        case_id=row.id,
        tenant_id=row.tenant_id,
        client_id=row.client_id,
        client_name=row.client_name,
        state=row.state,
        version=int(row.version),
        triage=bool(row.triage),
        security_flag=bool(row.security_flag),
        priority=row.priority,
        closed_reason=row.closed_reason,
        rule_set_version=row.rule_set_version,
        opened_at=row.created_at,
        candidate_name=row.full_name,
        role=row.role,
        contract_type=row.contract_type,
        country=row.country,
        start_date=row.start_date or row.case_start,
        reasons=tuple(reasons),
        items=tuple(items),
        final_route=decision.final_route if decision else None,
        documents=tuple(
            CaseDocument(
                document_id=uuid.UUID(str(d.id)),
                file_id=uuid.UUID(str(d.file_id)),
                document_type=d.document_type,
                filename=d.filename,
                pages=tuple(d.pages or ()),
            )
            for d in documents
        ),
        pending_messages=tuple(_message(a) for a in approvals),
        item_titles={t.requirement_id: t.title for t in titles},
        agent_runs=int(runs or 0),
        client_actions=tuple(_client_actions(row.mcp_actions)),
    )


def _client_actions(raw: Any) -> list[ClientActionView]:
    found: list[ClientActionView] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not item.get("action_id"):
            continue
        found.append(
            ClientActionView(
                action_id=str(item["action_id"]),
                label=str(item.get("label") or item["action_id"]),
                connection=str(item.get("connection") or ""),
                tool=str(item.get("tool") or ""),
                trigger=str(item.get("trigger") or "ready"),
                approval=str(item.get("approval") or "approval_required"),
            )
        )
    return found


def _message(row: Any) -> PendingMessage:
    payload = row.payload if isinstance(row.payload, dict) else {}
    action = payload.get("action") if isinstance(payload.get("action"), dict) else {}
    summary = payload.get("summary")
    subject = action.get("subject") if isinstance(action, dict) else None
    return PendingMessage(
        approval_id=uuid.UUID(str(row.id)),
        action_type=row.action_type,
        email_purpose=row.email_purpose,
        recipient=row.recipient,
        summary=mask(summary)[:300] if isinstance(summary, str) else None,
        subject=mask(subject)[:200] if isinstance(subject, str) else None,
    )


# ------------------------------------------------------------------------------- run trail


@dataclass(frozen=True)
class TrailStep:
    seq: int
    kind: str
    label: str | None
    text: str | None
    tool: str | None
    outcome: str | None
    requirement_id: str | None
    state: str | None
    payload: dict[str, Any] | None


@dataclass(frozen=True)
class RunTrail:
    run_id: uuid.UUID
    started_at: datetime
    steps: tuple[TrailStep, ...]


async def load_trail(conn: AsyncConnection, case_id: str, *, previous: bool) -> RunTrail | None:
    """The latest (or the one before) agent run's trail. Thoughts and notes were masked when
    they were written (SPEC-33); raw model messages are never read."""
    runs = (
        await conn.execute(
            text(
                """
                SELECT run_id, min(created_at) AS started_at FROM agent_run_events
                 WHERE case_id = :id GROUP BY run_id ORDER BY started_at DESC LIMIT 2
                """
            ),
            {"id": case_id},
        )
    ).all()
    index = 1 if previous else 0
    if len(runs) <= index:
        return None
    run = runs[index]
    events = (
        await conn.execute(
            text(
                """
                SELECT seq, kind, label, text, tool, outcome, requirement_id, state, payload
                  FROM agent_run_events WHERE run_id = :run AND case_id = :id ORDER BY seq
                """
            ),
            {"run": run.run_id, "id": case_id},
        )
    ).all()
    return RunTrail(
        run_id=uuid.UUID(str(run.run_id)),
        started_at=run.started_at,
        steps=tuple(
            TrailStep(
                seq=int(e.seq),
                kind=e.kind,
                label=e.label,
                text=e.text,
                tool=e.tool,
                outcome=e.outcome,
                requirement_id=e.requirement_id,
                state=e.state,
                payload=e.payload if isinstance(e.payload, dict) else None,
            )
            for e in events
        ),
    )


# -------------------------------------------------------------------------------- readings


@dataclass(frozen=True)
class Reading:
    document: CaseDocument
    extraction: Extraction
    summary: DocumentReadSummary
    quotes: dict[str, str]
    """Evidence quotes by field, masked; none for sensitive fields."""


async def load_readings(
    conn: AsyncConnection, snapshot: CaseSnapshot, document_id: str | None = None
) -> list[Reading]:
    rows = (
        await conn.execute(
            text(
                """
                SELECT x.document_id, x.data FROM extractions x
                  JOIN documents d ON d.id = x.document_id
                 WHERE x.case_id = :id AND x.superseded_at IS NULL AND d.deleted_at IS NULL
                 ORDER BY x.created_at
                """
            ),
            {"id": snapshot.case_id},
        )
    ).all()
    out: list[Reading] = []
    for row in rows:
        if document_id is not None and str(row.document_id) != document_id:
            continue
        document = snapshot.document(row.document_id)
        if document is None:
            continue
        try:
            extraction = Extraction.model_validate(row.data)
        except ValidationError:
            continue
        data = extraction.data
        quotes: dict[str, str] = {}
        for name in type(data).model_fields:
            value = getattr(data, name)
            if (
                isinstance(value, ExtractedField)
                and value.evidence is not None
                and not is_sensitive(type(data), name)
            ):
                quotes[name] = mask(value.evidence.quote)[:300]
        out.append(
            Reading(
                document=document,
                extraction=extraction,
                summary=summarise_extraction(extraction),
                quotes=quotes,
            )
        )
    return out
