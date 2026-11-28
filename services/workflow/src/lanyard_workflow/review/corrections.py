"""Correct one extracted value (SPEC-16 R16-2, PRD H29).

A reviewer changes one field of one document's extraction, with a reason:

1. The extraction is not edited in place: a new row with the corrected value supersedes it, so
   the case record and history keep both. `field_corrections` stores the old and new values,
   the reason and who changed it.
2. The code checks that depend on the field run again across the case's documents without
   re-reading anything: the date of birth (documents and NIC-encoded dates) and the name.
3. Every failure of those checks that the new value resolves is recorded as cleared on the
   `field_corrected` event; the gate pass that follows no longer counts it, so a conflict
   reason that cited only those checks goes away (`gate.rules`).

The corrected field is marked found with full confidence and keeps its evidence (the reviewer
looked at the page); a field that had no evidence gets the reviewer's entry as its evidence.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from lanyard_checks import check_birth_dates, check_names_consistent
from lanyard_contracts.documents import (
    CheckOutcome,
    CheckResult,
    Evidence,
    EvidenceSource,
    ExtractedField,
    Extraction,
    FieldStatus,
)
from lanyard_contracts.review import FieldCorrection
from lanyard_read_document.identities import NAME_FIELDS, birth_dates, names
from py_common.messaging.errors import PermanentError
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases

CORRECTION_NAMESPACE = uuid.UUID("3e7a1c55-0b9d-4f62-8a14-c2d6f0e1b937")

BIRTH_FIELDS = frozenset({"date_of_birth", "nic_number", "identity_number"})
BIRTH_CHECKS = frozenset({"date_of_birth_consistent", "nic_birth_date", "birth_date_plausible"})
NAME_FIELD_NAMES = frozenset(n for fields in NAME_FIELDS.values() for n in fields)
NAME_CHECKS = frozenset({"names_consistent", "name_match"})


class CorrectionRefusedError(PermanentError):
    """The correction cannot be applied (no such field, or a value of the wrong type)."""


@dataclass(frozen=True)
class CorrectionResult:
    extraction_id: uuid.UUID
    field_path: str
    cleared_checks: tuple[str, ...]
    recheck_outcome: str | None


def _field_name(path: str) -> str:
    if "." in path or "[" in path:
        raise CorrectionRefusedError("only a top-level field of a document can be corrected")
    return path


def _failed_checks(extractions: list[Extraction], kinds: frozenset[str]) -> set[str]:
    out: set[str] = set()
    for extraction in extractions:
        for name in type(extraction.data).model_fields:
            item = getattr(extraction.data, name, None)
            if isinstance(item, ExtractedField):
                out |= {
                    c.check_id
                    for c in item.checks
                    if c.check in kinds and c.outcome is CheckOutcome.FAIL
                }
    return out


def _corrected(extraction: Extraction, name: str, value: Any, dependent: frozenset[str]) -> Any:
    data = json.loads(extraction.model_dump_json())
    field = data["data"].get(name)
    if not isinstance(field, dict) or "status" not in field:
        raise CorrectionRefusedError(f"{name} is not a field of a {extraction.data.document_type}")
    evidence = field.get("evidence")
    if evidence is None:
        evidence = json.loads(
            Evidence(
                source=EvidenceSource.FILE,
                file_id=str(extraction.document_id),
                page=extraction.pages[0] if extraction.pages else 1,
                quote="(entered by a reviewer)",
            ).model_dump_json()
        )
    field.update(
        {
            "value": value,
            "status": FieldStatus.FOUND.value,
            "evidence": evidence,
            "confidence": 1.0,
            # Checks about the old value no longer hold; dependent ones are re-run below.
            "checks": [c for c in field.get("checks", []) if c.get("check") not in dependent],
        }
    )
    try:
        return Extraction.model_validate(data)
    except ValidationError as error:
        first = error.errors(include_url=False)[0]
        raise CorrectionRefusedError(f"{name}: {first['msg']}") from None


async def current_extractions(
    conn: AsyncConnection, case_id: str, *, lock: bool = False
) -> list[tuple[uuid.UUID, Any, Extraction]]:
    query = (
        "SELECT x.id, x.document_id, x.data FROM extractions x "
        "JOIN documents d ON d.id = x.document_id "
        "WHERE x.case_id = :case AND x.superseded_at IS NULL AND d.deleted_at IS NULL "
        "ORDER BY x.created_at"
    )
    if lock:
        query += " FOR UPDATE OF x"
    rows = (await conn.execute(text(query), {"case": case_id})).all()
    out = []
    for row in rows:
        try:
            out.append((row.id, row.document_id, Extraction.model_validate(row.data)))
        except ValidationError:
            continue
    return out


async def apply_correction(
    conn: AsyncConnection,
    case: cases.CaseRow,
    *,
    review_id: uuid.UUID,
    reviewer_id: uuid.UUID,
    correction: FieldCorrection,
) -> CorrectionResult:
    name = _field_name(correction.field_path)
    current = await current_extractions(conn, case.id, lock=True)
    target = next((c for c in current if c[1] == correction.document_id), None)
    if target is None:
        raise CorrectionRefusedError("the document has no current extraction on this case")
    old_id, _, old = target
    dependent = (BIRTH_CHECKS if name in BIRTH_FIELDS else frozenset()) | (
        NAME_CHECKS if name in NAME_FIELD_NAMES else frozenset()
    )
    before = _failed_checks([e for _, _, e in current], dependent)
    new = _corrected(old, name, correction.new_value, dependent)
    old_field = getattr(old.data, name)
    new_id = uuid.uuid5(CORRECTION_NAMESPACE, f"{review_id}:extraction")

    others = [e for i, _, e in current if i != old_id]
    recheck: CheckResult | None = None
    if name in BIRTH_FIELDS:
        recheck = check_birth_dates(
            birth_dates([*others, new]), subject=f"{case.id}/date_of_birth"
        ).result
    elif name in NAME_FIELD_NAMES:
        recheck = check_names_consistent(names([*others, new]), subject=f"{case.id}/names").result
    if recheck is not None:
        updated = json.loads(new.model_dump_json())
        updated["data"][name]["checks"].append(json.loads(recheck.model_dump_json()))
        new = Extraction.model_validate(updated)

    cleared: set[str] = set()
    if recheck is not None and recheck.outcome is CheckOutcome.PASS:
        # The conflict is resolved: every failure of these checks, and the case-level one.
        cleared = before | {recheck.check_id}
    elif dependent:
        # Failures recorded on the corrected field itself were about the old value.
        cleared = {
            c.check_id
            for c in old_field.checks
            if c.check in dependent and c.outcome is CheckOutcome.FAIL
        } - ({recheck.check_id} if recheck is not None else set())

    await conn.execute(
        text("UPDATE extractions SET superseded_at = now() WHERE id = :id"), {"id": old_id}
    )
    lowest = [
        getattr(new.data, n).confidence
        for n in type(new.data).model_fields
        if isinstance(getattr(new.data, n, None), ExtractedField)
        and getattr(new.data, n).status is FieldStatus.FOUND
    ]
    await conn.execute(
        text(
            """
            INSERT INTO extractions (id, tenant_id, document_id, case_id, run_id, schema_version,
                                     data, confidence)
            SELECT :new, tenant_id, document_id, case_id, run_id, schema_version,
                   CAST(:data AS jsonb), :confidence
              FROM extractions WHERE id = :old
            ON CONFLICT (id) DO NOTHING
            """
        ),
        {
            "new": new_id,
            "old": old_id,
            "data": new.model_dump_json(),
            "confidence": round(min(lowest), 3) if lowest else None,
        },
    )
    await conn.execute(
        text(
            """
            INSERT INTO field_corrections (id, tenant_id, case_id, extraction_id, field_path,
                                           old_value, new_value, reason, corrected_by)
            VALUES (:id, :tenant, :case, :extraction, :path, CAST(:old AS jsonb),
                    CAST(:new AS jsonb), :reason, :by)
            ON CONFLICT (id) DO NOTHING
            """
        ),
        {
            "id": uuid.uuid5(CORRECTION_NAMESPACE, f"{review_id}:correction"),
            "tenant": case.tenant_id,
            "case": case.id,
            "extraction": old_id,
            "path": correction.field_path,
            "old": json.dumps(old_field.value, default=str),
            "new": json.dumps(correction.new_value, default=str),
            "reason": correction.reason,
            "by": reviewer_id,
        },
    )
    await cases.append_event(
        conn,
        case,
        "field_corrected",
        f"{name.replace('_', ' ').capitalize()} on the "
        f"{new.data.document_type.value.replace('_', ' ')} corrected by a reviewer: "
        f"{correction.reason}",
        actor=str(reviewer_id),
        payload={
            "review_id": str(review_id),
            "document_id": str(correction.document_id),
            "field_path": correction.field_path,
            "extraction_id": str(new_id),
            "cleared_checks": sorted(cleared),
            "recheck": recheck.outcome.value if recheck is not None else None,
        },
    )
    return CorrectionResult(
        extraction_id=new_id,
        field_path=correction.field_path,
        cleared_checks=tuple(sorted(cleared)),
        recheck_outcome=recheck.outcome.value if recheck is not None else None,
    )
