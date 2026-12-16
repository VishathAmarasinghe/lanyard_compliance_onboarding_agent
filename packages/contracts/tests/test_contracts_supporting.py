"""SPEC-37 contracts: supporting documents, documents across photos, suggestions, new fields."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from lanyard_contracts.case import DocumentSuggestion
from lanyard_contracts.common import DocumentType, SupportingKind
from lanyard_contracts.documents import (
    DocumentPart,
    Extraction,
    FieldStatus,
    NicData,
    OfferContractData,
    StrField,
    SupportingDocumentData,
)
from lanyard_contracts.review import FileAsSupporting, SetDocumentType
from lanyard_contracts.settings import Requirement
from pydantic import ValidationError

FIXTURES = Path(__file__).parent / "fixtures"
NOT_FOUND = StrField(status=FieldStatus.NOT_FOUND, model_confidence=0, confidence=0)


def test_an_extraction_stored_before_the_new_fields_still_loads() -> None:
    stored = json.loads((FIXTURES / "Extraction" / "kasun-nic.json").read_text())
    assert "sides_shown" not in stored["data"]
    extraction = Extraction.model_validate(stored)
    assert isinstance(extraction.data, NicData)
    assert extraction.data.sides_shown.status is FieldStatus.NOT_FOUND
    assert extraction.data.photo_visible.confidence == 0
    contract = Extraction.model_validate_json(
        (FIXTURES / "Extraction" / "kasun-contract.json").read_text()
    )
    assert isinstance(contract.data, OfferContractData)
    assert contract.data.initialled_every_page.value is None


def test_other_needs_a_label_and_only_other_has_one() -> None:
    SupportingDocumentData(
        holder_name=NOT_FOUND, kind=SupportingKind.OTHER, label="Proof of address"
    )
    with pytest.raises(ValidationError, match="needs a label"):
        SupportingDocumentData(holder_name=NOT_FOUND, kind=SupportingKind.OTHER)
    with pytest.raises(ValidationError, match="only a supporting document of kind 'other'"):
        SupportingDocumentData(holder_name=NOT_FOUND, kind=SupportingKind.CV, label="CV")
    with pytest.raises(ValidationError):
        SupportingDocumentData(holder_name=NOT_FOUND, kind=SupportingKind.OTHER, label="x" * 61)


def test_a_suggestion_never_names_other_and_keeps_its_label_short() -> None:
    base = {
        "document_id": str(uuid4()),
        "label": "Utility bill, likely proof of address",
        "reason": "Shows an account number, a billing period and an amount due.",
        "citations": ["document:x"],
    }
    assert DocumentSuggestion.model_validate(base).kind is None
    with pytest.raises(ValidationError, match="only a person files"):
        DocumentSuggestion.model_validate({**base, "kind": "other"})
    with pytest.raises(ValidationError):
        DocumentSuggestion.model_validate({**base, "label": "y" * 61})


def test_a_person_files_any_kind_and_other_needs_a_label() -> None:
    document_id = uuid4()
    FileAsSupporting(document_id=document_id, supporting_kind=SupportingKind.CV)
    FileAsSupporting(
        document_id=document_id, supporting_kind=SupportingKind.OTHER, label="Proof of address"
    )
    with pytest.raises(ValidationError, match="needs a label"):
        FileAsSupporting(document_id=document_id, supporting_kind=SupportingKind.OTHER)
    with pytest.raises(ValidationError, match="file_as_supporting"):
        SetDocumentType(document_id=document_id, document_type=DocumentType.SUPPORTING_DOCUMENT)


def test_no_requirement_names_or_accepts_a_supporting_document() -> None:
    with pytest.raises(ValidationError, match="accepted_types cannot include supporting_document"):
        Requirement.model_validate(
            {
                "requirement_id": "agency.degree",
                "title": "Degree",
                "document_type": "degree_certificate",
                "conditions": {"accepted_types": ["supporting_document"]},
            }
        )
    with pytest.raises(ValidationError, match="cannot be supporting_document"):
        Requirement.model_validate(
            {"requirement_id": "agency.cv", "title": "CV", "document_type": "supporting_document"}
        )


def test_parts_start_with_the_extraction_file() -> None:
    stored = json.loads((FIXTURES / "Extraction" / "emergency-contact-two-photos.json").read_text())
    extraction = Extraction.model_validate(stored)
    assert [str(f) for f in extraction.file_ids] == [p["file_id"] for p in stored["parts"]]
    wrong = {**stored, "parts": list(reversed(stored["parts"]))}
    with pytest.raises(ValidationError, match="first part"):
        Extraction.model_validate(wrong)
    twice = {**stored, "parts": [stored["parts"][0], stored["parts"][0]]}
    with pytest.raises(ValidationError, match="each file appears once"):
        Extraction.model_validate(twice)
    single = Extraction.model_validate({**stored, "parts": []})
    assert single.file_ids == [single.file_id]
    assert DocumentPart(file_id=single.file_id, pages=[1]).pages == [1]
