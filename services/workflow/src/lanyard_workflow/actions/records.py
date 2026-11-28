"""The case as one JSON record (`CaseRecord`, PRD "Data captured", REVIEW G04).

Built from the case's own rows when `save_record` runs: the placement, the candidate's details
with their sources (from the extractions), the documents, each required item with the rule it
was checked against, the route and its reasons, the next actions, every version used and the
cost. It is written to `placements.record`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from lanyard_contracts.api import RetrievedChunk
from lanyard_contracts.case import (
    CandidateRecord,
    CaseRecord,
    CaseState,
    CostSummary,
    ItemState,
    PlacementRecord,
    Priority,
    Reason,
    RecordAction,
    RecordCheck,
    RecordCheckResult,
    RecordDocument,
    RecordValue,
    Route,
    RuleCitation,
    VersionsUsed,
)
from lanyard_contracts.common import ActionType, ContractType, Country, DocumentType
from lanyard_contracts.documents import ExtractedField, Extraction, FieldStatus
from lanyard_contracts.events import Recipient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.actions.adapters.base import AdapterConfigError
from lanyard_workflow.gate.inputs import case_extractions

T = DocumentType
_RESULT = {
    ItemState.SATISFIED: RecordCheckResult.PASS,
    ItemState.NOT_ACCEPTED: RecordCheckResult.FAIL,
    ItemState.MISSING: RecordCheckResult.MISSING,
    ItemState.UNCERTAIN: RecordCheckResult.UNCERTAIN,
}
# Where each candidate detail is read from, best source first.
_SOURCES: dict[str, list[tuple[DocumentType, tuple[str, ...]]]] = {
    "full_name": [
        (T.PASSPORT, ("given_names", "surname")),
        (T.NIC, ("full_name",)),
        (T.BRP, ("full_name",)),
        (T.SHARE_CODE_RESULT, ("full_name",)),
    ],
    "date_of_birth": [(T.PASSPORT, ("date_of_birth",)), (T.NIC, ("date_of_birth",))],
    "nationality": [(T.PASSPORT, ("nationality",)), (T.BRP, ("nationality",))],
    "nic_number": [(T.NIC, ("nic_number",))],
    "passport_number": [(T.PASSPORT, ("passport_number",))],
}


def _value(extractions: list[Extraction], key: str) -> RecordValue | None:
    for kind, names in _SOURCES[key]:
        for extraction in extractions:
            if extraction.data.document_type is not kind:
                continue
            fields = [getattr(extraction.data, n, None) for n in names]
            found = [f for f in fields if isinstance(f, ExtractedField)]
            if not found or any(f.status is not FieldStatus.FOUND for f in found):
                continue
            value = " ".join(str(f.value) for f in found)
            return RecordValue(
                value=value[:2000],
                source=found[0].evidence,
                confidence=min(f.confidence for f in found),
                status=FieldStatus.FOUND,
            )
    return None


async def build_case_record(conn: AsyncConnection, case_id: str) -> tuple[CaseRecord, Any]:
    """The record and the placement ID it belongs to."""
    case = (
        await conn.execute(
            text(
                "SELECT id, client_id, placement_id, candidate_id, state, priority, degraded "
                "FROM cases WHERE id = :id"
            ),
            {"id": case_id},
        )
    ).first()
    if case is None or case.placement_id is None or case.client_id is None:
        raise AdapterConfigError("only a case with a placement has a record")
    placement = (
        await conn.execute(
            text(
                "SELECT id, role, country, contract_type, location, start_date, end_date "
                "FROM placements WHERE id = :id"
            ),
            {"id": case.placement_id},
        )
    ).one()
    candidate = (
        await conn.execute(
            text("SELECT full_name, email FROM candidates WHERE id = :id"),
            {"id": case.candidate_id},
        )
    ).first()
    decision = (
        await conn.execute(
            text(
                "SELECT final_route, reasons, items FROM decisions WHERE case_id = :id "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"id": case_id},
        )
    ).first()
    extractions = list((await case_extractions(conn, case_id)).values())
    documents = (
        await conn.execute(
            text(
                """
                SELECT d.id, f.filename, d.document_type, d.quality_notes
                  FROM documents d JOIN upload_files f ON f.id = d.file_id
                 WHERE d.case_id = :id AND d.deleted_at IS NULL ORDER BY f.created_at, d.id
                """
            ),
            {"id": case_id},
        )
    ).all()
    run = (
        await conn.execute(
            text(
                "SELECT versions FROM agent_runs WHERE case_id = :id AND outcome IS NOT NULL "
                "ORDER BY started_at DESC LIMIT 1"
            ),
            {"id": case_id},
        )
    ).first()
    totals = (
        await conn.execute(
            text(
                """
                SELECT COALESCE(sum(model_calls), 0) AS model_calls,
                       COALESCE(sum(tool_calls), 0) AS tool_calls,
                       COALESCE(sum(tokens_in), 0) AS tokens_in,
                       COALESCE(sum(tokens_out), 0) AS tokens_out,
                       COALESCE(sum(cost_usd), 0) AS cost_usd,
                       COALESCE(sum(duration_ms), 0) AS duration_ms
                  FROM agent_runs WHERE case_id = :id
                """
            ),
            {"id": case_id},
        )
    ).one()
    chunks = await _chunks(conn, case_id)
    pending = (
        await conn.execute(
            text(
                "SELECT action_type, recipient FROM approvals WHERE case_id = :id "
                "AND status = 'pending' ORDER BY created_at"
            ),
            {"id": case_id},
        )
    ).all()

    reasons = [Reason.model_validate(r) for r in (decision.reasons if decision else [])]
    checks: list[RecordCheck] = []
    for raw in decision.items if decision else []:
        requirement_id = str(raw.get("requirement_id"))
        status = ItemState(raw.get("status", "uncertain"))
        checks.append(
            RecordCheck(
                check=requirement_id.replace(".", "_")[:63],
                result=_RESULT[status],
                requirement_id=requirement_id,
                note=(raw.get("detail") or None),
                rule=_rule_for(requirement_id, reasons, chunks),
            )
        )
    cost = Decimal(str(totals.cost_usd)).quantize(Decimal("0.000001"))
    record = CaseRecord(
        case_id=case.id,
        client=case.client_id,
        placement=PlacementRecord(
            placement_id=placement.id,
            role=placement.role,
            country=Country(placement.country),
            contract_type=ContractType(placement.contract_type),
            location=placement.location,
            start_date=placement.start_date,
            end_date=placement.end_date,
        ),
        candidate=CandidateRecord(
            full_name=_value(extractions, "full_name")
            or (
                RecordValue(value=candidate.full_name, confidence=1.0, status=FieldStatus.FOUND)
                if candidate
                else None
            ),
            date_of_birth=_value(extractions, "date_of_birth"),
            nationality=_value(extractions, "nationality"),
            email=(
                RecordValue(value=candidate.email, confidence=1.0, status=FieldStatus.FOUND)
                if candidate and candidate.email
                else None
            ),
            nic_number=_value(extractions, "nic_number"),
            passport_number=_value(extractions, "passport_number"),
        ),
        documents=[
            RecordDocument(
                document_id=d.id,
                file=d.filename,
                type=DocumentType(d.document_type),
                quality=", ".join(d.quality_notes or [])[:200] or None,
            )
            for d in documents
        ],
        checks=checks,
        state=CaseState(case.state),
        route=Route(decision.final_route) if decision else Route.NEEDS_REVIEW,
        priority=Priority(case.priority),
        degraded=bool(case.degraded),
        reasons=reasons,
        next_actions=[
            RecordAction(
                type=ActionType(p.action_type),
                to=Recipient(p.recipient) if p.recipient else None,
                needs_approval=True,
            )
            for p in pending
        ],
        versions=VersionsUsed.model_validate(run.versions) if run else VersionsUsed(),
        cost=CostSummary(
            model_calls=int(totals.model_calls),
            tool_calls=int(totals.tool_calls),
            tokens_in=int(totals.tokens_in),
            tokens_out=int(totals.tokens_out),
            cost_usd=format(cost, "f"),
            duration_ms=int(totals.duration_ms),
        ),
        generated_at=datetime.now(UTC),
    )
    return record, placement.id


async def _chunks(conn: AsyncConnection, case_id: str) -> dict[str, RetrievedChunk]:
    raw: Any = (
        await conn.execute(
            text(
                "SELECT COALESCE(payload -> 'pass_summary', payload -> 'summary') -> 'chunks' "
                "FROM case_events WHERE case_id = :id "
                "AND type = 'checking_finished' ORDER BY seq DESC LIMIT 1"
            ),
            {"id": case_id},
        )
    ).scalar_one_or_none()
    found: dict[str, RetrievedChunk] = {}
    for item in raw or []:
        try:
            chunk = RetrievedChunk.model_validate(item)
        except ValidationError:
            continue
        found[chunk.chunk_id] = chunk
    return found


def _rule_for(
    requirement_id: str, reasons: list[Reason], chunks: dict[str, RetrievedChunk]
) -> RuleCitation | None:
    for reason in reasons:
        if f"rule:{requirement_id}" not in reason.citations:
            continue
        for citation in reason.citations:
            chunk = chunks.get(citation)
            if chunk is not None:
                return RuleCitation(
                    source=chunk.document_title,
                    section=chunk.clause,
                    text=chunk.text[:2000],
                    chunk_id=chunk.chunk_id,
                    version=chunk.document_version,
                )
    return None
