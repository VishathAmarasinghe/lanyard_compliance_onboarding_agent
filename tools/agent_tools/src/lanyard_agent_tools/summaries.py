"""What the agent sees of a reading: a structured summary, not raw pages (section 14).

Values of fields marked sensitive in the contracts (identity numbers, dates of birth, MRZ
lines, bank account numbers, pay) are never shown to the agent: code checks compare them, and
the agent sees only whether they were found and what the checks said. Check details are masked
the same way. Every check carries its `check_id`, which is what a reason cites.
"""

from __future__ import annotations

from typing import Any

from lanyard_contracts.common import SENSITIVE_KEY
from lanyard_contracts.documents import CheckResult, ExtractedField, Extraction
from py_common.masking import mask
from pydantic import BaseModel, Field


class CheckSummary(BaseModel):
    check_id: str
    check: str
    outcome: str
    detail: str | None = None


class FieldSummary(BaseModel):
    name: str
    status: str
    value: str | None = None
    sensitive: bool = False
    confidence: float
    checks: list[CheckSummary] = Field(default_factory=list)


class PartSummary(BaseModel):
    file_id: str
    pages: list[int]


class DocumentReadSummary(BaseModel):
    document_id: str
    document_type: str
    supporting_kind: str | None = Field(
        default=None,
        description="For a supporting_document: cover_letter, cv, academic_transcript, "
        "reference_letter, service_letter, professional_certificate, or other (filed by a "
        "person). It never satisfies or fails a required item.",
    )
    supporting_label: str | None = None
    pages: list[int]
    parts: list[PartSummary] = Field(
        default_factory=list,
        description="Set when the document spans several photos: each photo and its pages.",
    )
    fields: list[FieldSummary]
    checks: list[CheckSummary] = Field(default_factory=list)
    identities_detected: int = 1
    security_flags: list[str] = Field(default_factory=list)
    citation: str


def summarise_check(check: CheckResult) -> CheckSummary:
    return CheckSummary(
        check_id=check.check_id,
        check=check.check,
        outcome=check.outcome.value,
        detail=mask(check.detail) if check.detail else None,
    )


def is_sensitive(model: type[BaseModel], name: str) -> bool:
    info = model.model_fields.get(name)
    extra: Any = info.json_schema_extra if info is not None else None
    return isinstance(extra, dict) and bool(extra.get(SENSITIVE_KEY))


def _value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, BaseModel):
        return value.model_dump_json()
    return str(value.value if hasattr(value, "value") and not isinstance(value, str) else value)


def summarise_extraction(
    extraction: Extraction, checks: tuple[CheckResult, ...] = ()
) -> DocumentReadSummary:
    data = extraction.data
    fields: list[FieldSummary] = []
    for name in type(data).model_fields:
        field = getattr(data, name)
        if not isinstance(field, ExtractedField):
            continue
        sensitive = is_sensitive(type(data), name)
        fields.append(
            FieldSummary(
                name=name,
                status=field.status.value,
                value=None if sensitive else _value(field.value),
                sensitive=sensitive,
                confidence=round(field.confidence, 3),
                checks=[summarise_check(c) for c in field.checks],
            )
        )
    kind = getattr(data, "kind", None)
    return DocumentReadSummary(
        document_id=str(extraction.document_id),
        document_type=data.document_type.value,
        supporting_kind=kind.value if kind is not None else None,
        supporting_label=getattr(data, "label", None),
        pages=list(extraction.pages),
        parts=[PartSummary(file_id=str(p.file_id), pages=list(p.pages)) for p in extraction.parts],
        fields=fields,
        checks=[summarise_check(c) for c in checks],
        identities_detected=extraction.identities_detected,
        security_flags=[flag.kind.value for flag in extraction.security_flags],
        citation=f"document:{extraction.document_id}",
    )


def field_of(extraction: Extraction, name: str) -> ExtractedField[Any] | None:
    value = getattr(extraction.data, name, None)
    return value if isinstance(value, ExtractedField) else None


def found_value(extraction: Extraction, name: str) -> Any:
    field = field_of(extraction, name)
    if field is None or field.status.value != "found":
        return None
    return field.value
