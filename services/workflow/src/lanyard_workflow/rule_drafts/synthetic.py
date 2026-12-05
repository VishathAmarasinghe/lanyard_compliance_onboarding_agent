"""Synthetic readings for the boundary backtest, built in memory and never stored (rule 13).

`reading(kind, issued=…)` is an `Extraction` of one document type in which every field the gate
looks at is found and clean: names and numbers carry the watermark (rule 13), the document is
signed, a police clearance shows no record, an expiry is years away, and the issue date is the
one asked for. Every evidence quote carries the watermark. Fields the gate never reads are
"not found", which the gate allows. The readings exist only for the length of a backtest.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from lanyard_contracts.common import ContractType, DocumentType
from lanyard_contracts.documents import (
    BoolField,
    ClearanceResult,
    ClearanceResultField,
    ContractTypeField,
    DateField,
    Evidence,
    Extraction,
    FieldStatus,
    RtwEvidenceKind,
    RtwEvidenceKindField,
    Sex,
    SexField,
    StrField,
)
from lanyard_read_document.schemas import DATA_MODELS

WATERMARK = "SPECIMEN \u2013 SYNTHETIC"  # the watermark, with its en dash (rule 13)
NAMESPACE = uuid.UUID("5c1e7a9b-3d2f-4b6e-8a0c-1e3f5a7b9d2c")
FUTURE_DAYS = 5 * 365


def _found(value: Any, name: str, file_id: uuid.UUID) -> dict[str, Any]:
    return {
        "value": value,
        "status": FieldStatus.FOUND,
        "evidence": Evidence(file_id=str(file_id), page=1, quote=f"{WATERMARK} · {name}"),
        "model_confidence": 0.99,
        "confidence": 0.99,
    }


def _not_found() -> dict[str, Any]:
    return {
        "value": None,
        "status": FieldStatus.NOT_FOUND,
        "model_confidence": 0.99,
        "confidence": 0.99,
    }


def _date_for(name: str, *, issued: date, today: date) -> date:
    if name == "issue_date":
        return issued
    if "expiry" in name or name == "end_date":
        return today + timedelta(days=FUTURE_DAYS)
    if name == "date_of_birth":
        return date(1990, 1, 1)
    return issued


def reading(
    kind: DocumentType,
    *,
    issued: date,
    today: date,
    contract_type: ContractType | None = None,
    label: str = "",
) -> Extraction:
    """A clean synthetic reading of `kind`, issued on `issued` (see the module docstring)."""
    model = DATA_MODELS[kind]
    file_id = uuid.uuid5(NAMESPACE, f"{kind.value}:{issued.isoformat()}:{label}")
    values: dict[str, Any] = {}
    for name, info in model.model_fields.items():
        if name == "document_type":
            continue
        cls = info.annotation
        spec: dict[str, Any]
        if cls is StrField:
            spec = _found(WATERMARK, name, file_id)
        elif cls is DateField:
            spec = _found(_date_for(name, issued=issued, today=today), name, file_id)
        elif cls is BoolField:
            spec = _found(True, name, file_id)
        elif cls is SexField:
            spec = _found(Sex.X, name, file_id)
        elif cls is ContractTypeField:
            spec = _found(contract_type or ContractType.PERMANENT, name, file_id)
        elif cls is RtwEvidenceKindField:
            spec = _found(RtwEvidenceKind.SHARE_CODE, name, file_id)
        elif cls is ClearanceResultField:
            spec = _found(ClearanceResult.NO_RECORD, name, file_id)
        else:
            spec = _not_found()
        values[name] = spec
    return Extraction.model_validate(
        {
            "document_id": uuid.uuid5(NAMESPACE, f"document:{file_id}"),
            "file_id": file_id,
            "pages": [1],
            "data": model.model_validate(values),
        }
    )
