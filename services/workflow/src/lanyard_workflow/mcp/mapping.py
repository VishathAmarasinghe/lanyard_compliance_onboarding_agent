"""Inputs filled by code from the case (SPEC-32 sections 6 and 7, rule 8).

A write action's arguments, and the inputs of a read tool that the case fills (a licence number
read from a document, the case ID), come from here: a mapping per input to a case field, a
document field from the latest reading, a fixed value, or nothing. No model writes them.
Identity, passport and bank numbers and dates of birth never leave (`SENSITIVE_DOCUMENT_FIELDS`,
refused by the contract and again here).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from lanyard_contracts.documents import Extraction
from lanyard_contracts.settings import (
    SENSITIVE_DOCUMENT_FIELDS,
    CaseField,
    McpInputMapping,
    McpInputSource,
)

Scalar = str | int | float | bool | None


@dataclass(frozen=True)
class CaseValues:
    fields: dict[CaseField, Scalar] = field(default_factory=dict)
    documents: dict[str, dict[str, Scalar]] = field(default_factory=dict)
    """Document type to its fields' latest values (personal numbers left out)."""


def _scalar(value: Any) -> Scalar:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    if hasattr(value, "value") and not callable(value.value):  # an enum
        return _scalar(value.value)
    return str(value)


def document_values(extractions: Iterable[Extraction]) -> dict[str, dict[str, Scalar]]:
    """The latest value of each field of each document type (later extractions win)."""
    found: dict[str, dict[str, Scalar]] = {}
    for extraction in extractions:
        data = extraction.data
        kind = getattr(getattr(data, "document_type", None), "value", None)
        if not isinstance(kind, str):
            continue
        values = found.setdefault(kind, {})
        for name in type(data).model_fields:
            if name in SENSITIVE_DOCUMENT_FIELDS or name == "document_type":
                continue
            item = getattr(data, name, None)
            value = (
                getattr(item, "value", None)
                if item is not None and hasattr(item, "status")
                else None
            )
            if value is not None:
                values[name] = _scalar(value)
    return found


def case_fields(
    *,
    case_id: str,
    client_name: str | None,
    candidate_name: str | None,
    candidate_email: str | None,
    role: str | None,
    start_date: date | None,
    end_date: date | None,
    contract_type: str | None,
    country: str | None,
    location: str | None,
    placement_ref: str | None,
) -> dict[CaseField, Scalar]:
    first = (candidate_name or "").split()[0] if (candidate_name or "").split() else None
    return {
        CaseField.CASE_ID: case_id,
        CaseField.CLIENT_NAME: client_name,
        CaseField.CANDIDATE_NAME: candidate_name,
        CaseField.CANDIDATE_FIRST_NAME: first,
        CaseField.CANDIDATE_EMAIL: candidate_email,
        CaseField.ROLE: role,
        CaseField.START_DATE: start_date.isoformat() if start_date else None,
        CaseField.END_DATE: end_date.isoformat() if end_date else None,
        CaseField.CONTRACT_TYPE: contract_type,
        CaseField.COUNTRY: country,
        CaseField.LOCATION: location,
        CaseField.PLACEMENT_REF: placement_ref,
    }


def resolve(mapping: McpInputMapping, values: CaseValues) -> Scalar:
    if mapping.source is McpInputSource.CASE_FIELD and mapping.field is not None:
        return values.fields.get(mapping.field)
    if mapping.source is McpInputSource.DOCUMENT_FIELD and mapping.document_field:
        kind, _, name = mapping.document_field.partition(".")
        if name in SENSITIVE_DOCUMENT_FIELDS:
            return None
        return values.documents.get(kind, {}).get(name)
    if mapping.source is McpInputSource.FIXED:
        return mapping.value
    return None


def build_arguments(
    mappings: Mapping[str, McpInputMapping], values: CaseValues
) -> tuple[dict[str, Scalar], list[str]]:
    """The arguments, and the mapped inputs that had no value on this case."""
    arguments: dict[str, Scalar] = {}
    missing: list[str] = []
    for name, mapping in mappings.items():
        if mapping.source is McpInputSource.EMPTY:
            continue
        value = resolve(mapping, values)
        if value is None or value == "":
            missing.append(name)
            continue
        arguments[name] = value
    return arguments, missing


async def load_case_values(conn: Any, case_id: str) -> CaseValues | None:
    """The case's values as stored: its placement, candidate, client and latest readings."""
    from sqlalchemy import text

    from lanyard_workflow.agent.facts import load_stored_extractions

    row = (
        await conn.execute(
            text(
                """
                SELECT c.id, cl.name AS client_name, cand.full_name, cand.email, p.role,
                       COALESCE(p.start_date, c.start_date) AS start_date, p.end_date,
                       p.contract_type, p.country, p.location, p.external_ref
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
    stored = await load_stored_extractions(conn, case_id)
    return CaseValues(
        fields=case_fields(
            case_id=row.id,
            client_name=row.client_name,
            candidate_name=row.full_name,
            candidate_email=row.email,
            role=row.role,
            start_date=row.start_date,
            end_date=row.end_date,
            contract_type=row.contract_type,
            country=row.country,
            location=row.location,
            placement_ref=row.external_ref,
        ),
        documents=document_values(
            {x.document_id: x for group in stored.values() for x in group}.values()
        ),
    )


__all__ = [
    "CaseValues",
    "Scalar",
    "build_arguments",
    "case_fields",
    "document_values",
    "load_case_values",
    "resolve",
]
