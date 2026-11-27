"""Which document versions a rebuilt collection holds (`plan_versions`)."""

from __future__ import annotations

import uuid
from datetime import date

from lanyard_contracts.knowledge import KnowledgeDocumentKind
from lanyard_ingestion.pipeline import PreparedDocument, embedding_text, plan_versions, point_id
from lanyard_ingestion.registry import DocumentRow
from lanyard_ingestion.split import DocumentControl

TODAY = date(2026, 11, 27)


def _row(title: str, version: str, effective: date, row_id: uuid.UUID | None = None) -> DocumentRow:
    return DocumentRow(
        id=row_id or uuid.uuid4(),
        scope="northbank",
        title=title,
        version=version,
        effective_date=effective,
        active=True,
        status="ready",
        collection="policies__northbank__v1",
    )


def _prepared(row: DocumentRow) -> PreparedDocument:
    control = DocumentControl(
        title=row.title,
        version=row.version,
        effective_date=row.effective_date,
        document_type=KnowledgeDocumentKind.ONBOARDING_POLICY,
        country=("GB",),
        contract_type=("any",),
    )
    return PreparedDocument(row=row, control=control, chunks=[], headers=[], filename="p.md")


def test_other_documents_are_copied_and_the_new_one_is_written() -> None:
    other = _row("Accepted documents annex", "1.0", date(2026, 1, 1))
    new = _row("Onboarding policy", "1.0", date(2026, 1, 1))
    planned, dropped = plan_versions([other], [_prepared(new)], TODAY)
    assert {(p.title, p.prepared is None) for p in planned} == {
        ("Accepted documents annex", True),
        ("Onboarding policy", False),
    }
    assert dropped == []


def test_a_new_version_in_effect_supersedes_the_old_one() -> None:
    old = _row("Onboarding policy", "1.0", date(2026, 1, 1))
    new = _row("Onboarding policy", "2.0", date(2026, 11, 1))
    planned, dropped = plan_versions([old], [_prepared(new)], TODAY)
    assert [(p.version, p.valid_until) for p in planned] == [("2.0", None)]
    assert dropped == [old]


def test_a_future_version_keeps_the_current_one_until_its_effective_date() -> None:
    old = _row("Onboarding policy", "1.0", date(2026, 1, 1))
    new = _row("Onboarding policy", "2.0", date(2027, 1, 1))
    planned, dropped = plan_versions([old], [_prepared(new)], TODAY)
    assert [(p.version, p.valid_until) for p in planned] == [
        ("1.0", date(2027, 1, 1)),
        ("2.0", None),
    ]
    assert planned[0].prepared is None  # copied with its vectors, not re-embedded
    assert dropped == []


def test_re_sending_the_same_version_replaces_its_chunks() -> None:
    live = _row("Onboarding policy", "1.0", date(2026, 1, 1))
    planned, dropped = plan_versions([live], [_prepared(live)], TODAY)
    assert len(planned) == 1
    assert planned[0].prepared is not None
    assert dropped == []


def test_on_the_same_effective_date_the_new_upload_wins() -> None:
    old = _row("Onboarding policy", "1.0", date(2026, 1, 1))
    new = _row("Onboarding policy", "1.1", date(2026, 1, 1))
    planned, dropped = plan_versions([old], [_prepared(new)], TODAY)
    assert [p.version for p in planned] == ["1.1"]
    assert dropped == [old]


def test_an_old_version_uploaded_after_its_successor_is_never_searchable() -> None:
    live = _row("Onboarding policy", "2.0", date(2026, 6, 1))
    stale = _row("Onboarding policy", "1.0", date(2026, 1, 1))
    planned, dropped = plan_versions([live], [_prepared(stale)], TODAY)
    assert [p.version for p in planned] == ["2.0"]
    assert dropped == [stale]


def test_point_ids_are_stable_per_chunk_of_a_version() -> None:
    document = uuid.uuid4()
    assert point_id(document, 3) == point_id(document, 3)
    assert point_id(document, 3) != point_id(document, 4)
    assert point_id(document, 3) != point_id(uuid.uuid4(), 3)


def test_the_header_goes_before_the_chunk_in_the_embedded_text() -> None:
    assert embedding_text("Context.", "2.1 Consent") == "Context.\n\n2.1 Consent"
    assert embedding_text("", "2.1 Consent") == "2.1 Consent"
