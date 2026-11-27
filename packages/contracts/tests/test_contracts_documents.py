"""Document, extraction and case models (commit 2, review addition R01-2)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from lanyard_contracts.case import CaseDetail, CaseState, Reason
from lanyard_contracts.common import SENSITIVE_KEY, DocumentType
from lanyard_contracts.documents import (
    DateField,
    DocumentData,
    Evidence,
    EvidenceSource,
    Extraction,
    OfferContractData,
    PassportData,
    RosterRow,
    StrField,
)
from pydantic import TypeAdapter, ValidationError

FILE_ID = str(uuid4())


def _found(value: Any, quote: str) -> dict[str, Any]:
    return {
        "value": value,
        "status": "found",
        "evidence": {"file_id": FILE_ID, "page": 1, "quote": quote},
        "model_confidence": 0.9,
        "confidence": 0.9,
    }


NOT_FOUND: dict[str, Any] = {"status": "not_found", "model_confidence": 0.0, "confidence": 0.0}


def test_a_found_value_needs_value_and_evidence() -> None:
    with pytest.raises(ValidationError, match="needs both value and evidence"):
        StrField.model_validate({**NOT_FOUND, "status": "found", "value": "x"})
    field = StrField.model_validate(_found("Kasun Perera", "KASUN PERERA"))
    assert field.value == "Kasun Perera"


@pytest.mark.parametrize("status", ["not_found", "unreadable"])
def test_a_value_that_was_not_read_stays_null(status: str) -> None:
    with pytest.raises(ValidationError, match="must be null"):
        StrField.model_validate({**NOT_FOUND, "status": status, "value": "guessed"})
    assert StrField.model_validate({**NOT_FOUND, "status": status}).value is None


def test_the_prd_missing_status_is_not_a_status() -> None:
    with pytest.raises(ValidationError):
        StrField.model_validate({**NOT_FOUND, "status": "missing"})


def test_dates_are_normalised() -> None:
    field = DateField.model_validate(_found("1991-04-17", "17 APR 1991"))
    assert field.model_dump(mode="json")["value"] == "1991-04-17"


def test_evidence_from_the_email_body_has_no_page() -> None:
    email = Evidence(
        source=EvidenceSource.EMAIL_BODY, file_id=str(uuid4()), quote="share code W4K-9PT-7QX"
    )
    assert email.page is None
    with pytest.raises(ValidationError, match="no page or bbox"):
        Evidence(source=EvidenceSource.EMAIL_BODY, file_id="e", page=1, quote="x")
    with pytest.raises(ValidationError, match="needs a page"):
        Evidence(file_id=FILE_ID, quote="x")


def test_bbox_is_nullable_and_bounded() -> None:
    assert Evidence(file_id=FILE_ID, page=1, quote="x").bbox is None
    boxed = Evidence(file_id=FILE_ID, page=1, quote="x", bbox=(0.1, 0.2, 0.5, 0.3))
    assert boxed.bbox == (0.1, 0.2, 0.5, 0.3)
    with pytest.raises(ValidationError):
        Evidence(file_id=FILE_ID, page=1, quote="x", bbox=(0.1, 0.2, 1.5, 0.3))


def test_document_data_is_chosen_by_document_type() -> None:
    adapter: TypeAdapter[Any] = TypeAdapter(DocumentData)
    data = adapter.validate_python({"document_type": "unknown", "summary": "A utility bill"})
    assert data.document_type is DocumentType.UNKNOWN
    with pytest.raises(ValidationError):
        adapter.validate_python({"document_type": "payslip"})


def test_every_document_type_has_a_schema() -> None:
    schema = TypeAdapter(DocumentData).json_schema()
    assert set(schema["discriminator"]["mapping"]) == {t.value for t in DocumentType}


def test_personal_and_pay_fields_are_marked_sensitive() -> None:
    passport = PassportData.model_json_schema()["properties"]
    assert passport["passport_number"][SENSITIVE_KEY] is True
    assert passport["date_of_birth"][SENSITIVE_KEY] is True
    assert SENSITIVE_KEY not in passport["surname"]
    offer = OfferContractData.model_json_schema()["properties"]
    assert offer["pay"][SENSITIVE_KEY] is True


def test_roster_rows_keep_bad_cells_as_issues_not_guesses() -> None:
    row = RosterRow.model_validate(
        {
            "row_number": 7,
            "name": "Nimal Silva",
            "email": None,
            "raw_cells": ["Nimal Silva", "", '=HYPERLINK("http://x")'],
            "issues": [{"field": "email", "code": "MISSING_EMAIL", "message": "Email is empty."}],
        }
    )
    assert row.email is None
    assert row.raw_cells[2].startswith("=")
    with pytest.raises(ValidationError):
        RosterRow.model_validate({"row_number": 0, "raw_cells": []})


def test_an_extraction_needs_at_least_one_page() -> None:
    with pytest.raises(ValidationError):
        Extraction.model_validate(
            {
                "document_id": str(uuid4()),
                "file_id": FILE_ID,
                "pages": [],
                "data": {"document_type": "unknown"},
            }
        )


def test_a_reason_cites_at_least_one_source() -> None:
    with pytest.raises(ValidationError):
        Reason(code="DOC_NOT_ACCEPTED", text="BRP not accepted", citations=[])


def test_a_triage_case_has_no_client_yet() -> None:
    detail = CaseDetail.model_validate(
        {
            "case_id": "TB-2026-0150",
            "version": 1,
            "state": "needs_review",
            "priority": "normal",
            "lane": "normal",
            "triage": True,
            "updated_at": "2026-11-27T09:00:00Z",
        }
    )
    assert detail.state is CaseState.NEEDS_REVIEW
    assert detail.client_id is None
    assert detail.documents == []
