"""Digital PDFs: page splitting, evidence on every field, checks and confidence (SPEC-11)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from lanyard_contracts.common import DocumentType as T
from lanyard_contracts.documents import (
    CheckOutcome,
    EvidenceSource,
    ExtractedField,
    Extraction,
    FieldStatus,
    OfferContractData,
    SecurityFlagKind,
)
from lanyard_read_document import FileSource, NoteCode
from read_testkit import (
    CONTEXT_LK,
    FILE_ID,
    REPO,
    Responder,
    classification,
    found,
    human_content,
    make_reader,
    reading,
)

from data.samples.generator import extras
from data.samples.generator.extras import kasun_passport_mrz

KASUN_PDF = REPO / "data" / "samples" / "act1" / "kasun-perera-documents.pdf"
PDF = "application/pdf"


def _fields(extraction: Extraction) -> dict[str, ExtractedField[Any]]:
    return {name: value for name, value in extraction.data if isinstance(value, ExtractedField)}


def kasun_answers() -> Responder:
    return Responder(
        readings={
            T.NIC: [
                reading(
                    T.NIC,
                    full_name=found("KASUN MADUSHANKA PERERA"),
                    nic_number=found("199701234567"),
                    date_of_birth=found("1997-01-12", "12/01/1997"),
                    sex=found("M", "Male"),
                    address=found("No. 42, Temple Road, Nugegoda"),
                    issue_date=found("2016-03-15", "15/03/2016"),
                )
            ],
            T.DEGREE_CERTIFICATE: [
                reading(
                    T.DEGREE_CERTIFICATE,
                    holder_name=found("KASUN MADUSHANKA PERERA", page=2),
                    degree=found("Bachelor of Science of Engineering Honours", page=2),
                    field_of_study=found("Computer Science and Engineering", page=2),
                    university=found("UNIVERSITY OF MORATUWA", page=2),
                    award_date=found("2020-10-14", "14th October 2020", page=2),
                    certificate_number=found("UOM/2020/CSE/0412", page=2),
                )
            ],
            T.OFFER_CONTRACT: [
                reading(
                    T.OFFER_CONTRACT,
                    candidate_name=found("Kasun Perera", page=3),
                    client_name=found("Lumio (Private) Limited", page=3),
                    role=found("Associate Software Engineer", page=3),
                    contract_type=found("contractor", "Contractor", page=3),
                    start_date=found("2026-12-11", "11 December 2026", page=3),
                    end_date=found("2027-12-10", "10 December 2027", page=3),
                    location=found("Colombo", page=3),
                    signed=found("yes", "Signed and accepted by the Contractor", page=3),
                    signed_date=found("2026-11-20", "Date: 20 November 2026", page=3),
                    pay=found("285000 LKR per month", "LKR 285,000 per month", page=3),
                )
            ],
            T.BANK_DETAILS: [
                reading(
                    T.BANK_DETAILS,
                    account_holder=found("K M PERERA", page=4),
                    bank_name=found("Ceylon Specimen Bank PLC", page=4),
                    branch=found("Nugegoda", "Branch: Nugegoda", page=4),
                    account_number=found("800123456789", "8001 2345 6789", page=4),
                    letter_date=found("2026-11-18", "18 November 2026", page=4),
                )
            ],
        }
    )


async def _read(data: bytes, responder: Responder, *, filename: str = "documents.pdf") -> Any:
    reader, _ = make_reader(responder)
    return await reader.read_file(FileSource(FILE_ID, filename, PDF, data), CONTEXT_LK)


# ------------------------------------------------------------------------------- act 1


async def test_kasun_pdf_is_split_into_four_documents_with_evidence_for_every_field() -> None:
    result = await _read(KASUN_PDF.read_bytes(), kasun_answers())
    types = [d.document_type for d in result.documents]
    assert types == [T.NIC, T.DEGREE_CERTIFICATE, T.OFFER_CONTRACT, T.BANK_DETAILS]
    assert [d.extraction.pages for d in result.documents] == [[1], [2], [3], [4]]
    assert all(d.method == "text" for d in result.documents)
    for document in result.documents:
        for name, item in _fields(document.extraction).items():
            if item.status is not FieldStatus.FOUND:
                continue
            evidence = item.evidence
            assert evidence is not None, name
            assert evidence.source is EvidenceSource.FILE
            assert evidence.page == document.extraction.pages[0], name
            assert evidence.quote, name
            assert evidence.bbox is not None, f"{document.document_type}.{name} has no box"
    assert not result.needs_review
    assert len(result.identities) == 1


async def test_kasun_nic_is_checked_and_its_confidence_raised() -> None:
    result = await _read(KASUN_PDF.read_bytes(), kasun_answers())
    nic = _fields(result.documents[0].extraction)
    for name in ("full_name", "nic_number", "date_of_birth", "sex", "address", "issue_date"):
        assert nic[name].status is FieldStatus.FOUND, name
    assert str(nic["date_of_birth"].value) == "1997-01-12"
    checks = {c.check: c.outcome for c in nic["nic_number"].checks}
    assert checks["nic_birth_date"] is CheckOutcome.PASS
    # Model said 0.95; the NIC check and the birth-date consistency raise it.
    assert nic["date_of_birth"].confidence > nic["date_of_birth"].model_confidence
    names = {c.check: c.outcome for c in nic["full_name"].checks}
    assert names["names_consistent"] is CheckOutcome.PASS


async def test_kasun_contract_is_signed_with_a_date_and_evidence() -> None:
    result = await _read(KASUN_PDF.read_bytes(), kasun_answers())
    contract = result.documents[2].extraction.data
    assert isinstance(contract, OfferContractData)
    assert contract.signed.value is True and contract.signed.status is FieldStatus.FOUND
    assert contract.signed.evidence is not None and contract.signed.evidence.page == 3
    assert str(contract.signed_date.value) == "2026-11-20"
    assert contract.signed_date.evidence is not None
    assert "20 November 2026" in contract.signed_date.evidence.quote
    assert contract.pay.value is not None and contract.pay.value.currency == "LKR"
    order = {c.check: c.outcome for c in contract.signed_date.checks}
    assert order["date_order"] is CheckOutcome.PASS


async def test_bank_account_number_is_masked_in_value_and_quote() -> None:
    result = await _read(KASUN_PDF.read_bytes(), kasun_answers())
    bank = _fields(result.documents[3].extraction)
    account = bank["account_number"]
    assert account.value == "********6789"
    assert account.evidence is not None and "2345" not in account.evidence.quote
    assert account.evidence.quote.endswith("6789")
    assert "800123456789" not in result.documents[3].extraction.model_dump_json()


async def test_the_reader_prompt_carries_the_text_as_tagged_data_and_records_versions() -> None:
    responder = kasun_answers()
    result = await _read(KASUN_PDF.read_bytes(), responder)
    purpose, messages = responder.calls[0]
    assert purpose == "nic"
    body = "".join(b["text"] for b in messages[1].content if isinstance(b, dict))
    assert body.startswith('<document type="untrusted-data" kind="nic">')
    assert '<page number="1">' in body and "199701234567" in body
    assert result.documents[0].prompts == ("lanyard/read/reader@0", "lanyard/read/nic@0")


# ------------------------------------------------------------------------------ passport


async def test_kasun_passport_is_extracted_with_page_and_quote_for_every_field() -> None:
    line1, line2 = kasun_passport_mrz()
    responder = Responder(
        readings={
            T.PASSPORT: [
                reading(
                    T.PASSPORT,
                    surname=found("PERERA"),
                    given_names=found("KASUN MADUSHANKA"),
                    nationality=found("SRI LANKAN"),
                    passport_number=found("N1234567"),
                    date_of_birth=found("1997-01-12", "12 JAN 1997"),
                    sex=found("M"),
                    issue_date=found("2022-03-05", "05 MAR 2022"),
                    expiry_date=found("2032-03-05", "05 MAR 2032"),
                    issuing_country=found("LKA"),
                    mrz_line_1=found(line1),
                    mrz_line_2=found(line2),
                )
            ]
        }
    )
    result = await _read(extras.kasun_passport_pdf(), responder, filename="passport.pdf")
    (document,) = result.documents
    assert document.document_type is T.PASSPORT
    fields = _fields(document.extraction)
    assert all(f.status is FieldStatus.FOUND for f in fields.values())
    for name, item in fields.items():
        assert item.evidence is not None and item.evidence.page == 1, name
        assert item.evidence.quote and item.evidence.bbox is not None, name
    mrz = {c.check: c.outcome for c in fields["passport_number"].checks}
    assert mrz["mrz_check_digits"] is CheckOutcome.PASS
    assert mrz["mrz_matches_visual"] is CheckOutcome.PASS
    assert mrz["passport_number_format"] is CheckOutcome.PASS
    assert fields["passport_number"].confidence > 0.95
    assert not any(n.code is NoteCode.TYPE_MISMATCH for n in result.all_notes)


async def test_an_altered_mrz_caps_the_fields_it_protects() -> None:
    line1, line2 = kasun_passport_mrz()
    altered = line2[:13] + "LKA9701130" + line2[23:]  # birth date changed, check digit kept
    responder = Responder(
        readings={
            T.PASSPORT: [
                reading(
                    T.PASSPORT,
                    passport_number=found("N1234567"),
                    date_of_birth=found("1997-01-12", "12 JAN 1997"),
                    mrz_line_1=found(line1),
                    mrz_line_2=found(altered, line2),
                )
            ]
        }
    )
    result = await _read(extras.kasun_passport_pdf(), responder)
    fields = _fields(result.documents[0].extraction)
    digits = next(c for c in fields["date_of_birth"].checks if c.check == "mrz_check_digits")
    assert digits.outcome is CheckOutcome.FAIL
    assert fields["date_of_birth"].confidence <= 0.3


# -------------------------------------------------------------------------- honest values


async def test_a_quote_that_is_not_on_the_page_makes_the_field_unreadable() -> None:
    responder = Responder(
        readings={
            T.NIC: [
                reading(
                    T.NIC,
                    full_name=found("NIMAL SILVA", "Name: NIMAL SILVA"),
                    nic_number=found("199701234567"),
                )
            ]
        }
    )
    result = await _read(extras.nic_named_passport()[1], responder)
    nic = _fields(result.documents[0].extraction)
    assert nic["full_name"].status is FieldStatus.UNREADABLE
    assert nic["full_name"].value is None and nic["full_name"].confidence == 0
    assert "the quoted text is not on the page" in result.documents[0].field_notes["full_name"]
    assert nic["nic_number"].status is FieldStatus.FOUND


async def test_a_wrong_page_number_is_corrected_from_the_quote() -> None:
    answers = kasun_answers()
    answers.readings[T.NIC] = [reading(T.NIC, nic_number=found("199701234567", page=3))]
    result = await _read(KASUN_PDF.read_bytes(), answers)
    nic = _fields(result.documents[0].extraction)
    assert nic["nic_number"].evidence is not None and nic["nic_number"].evidence.page == 1


async def test_one_repair_attempt_fixes_an_invalid_answer() -> None:
    invalid = {"summary": None, "full_name": {"status": "maybe"}}
    responder = Responder(
        readings={T.NIC: [invalid, reading(T.NIC, nic_number=found("199701234567"))]}
    )
    result = await _read(extras.nic_named_passport()[1], responder)
    assert responder.purposes() == ["nic", "nic"]
    repair = responder.calls[1][1]
    assert "did not match the required schema" in str(repair[-1].content)
    nic = _fields(result.documents[0].extraction)
    assert nic["nic_number"].status is FieldStatus.FOUND


async def test_two_invalid_answers_leave_every_field_unreadable_never_invented() -> None:
    responder = Responder(readings={T.NIC: ["not json", "still not json"]})
    result = await _read(extras.nic_named_passport()[1], responder)
    fields = _fields(result.documents[0].extraction)
    assert all(f.status is FieldStatus.UNREADABLE and f.value is None for f in fields.values())
    assert any(n.code is NoteCode.READER_OUTPUT_INVALID for n in result.all_notes)
    assert result.needs_review


# ---------------------------------------------------------------------------- edge cases


async def test_a_file_named_passport_holding_a_nic_is_a_nic_with_the_mismatch_noted() -> None:
    filename, data = extras.nic_named_passport()
    responder = Responder(readings={T.NIC: [reading(T.NIC, nic_number=found("199701234567"))]})
    result = await _read(data, responder, filename=filename)
    assert [d.document_type for d in result.documents] == [T.NIC]
    mismatch = [n for n in result.all_notes if n.code is NoteCode.TYPE_MISMATCH]
    assert len(mismatch) == 1
    assert "passport" in mismatch[0].message and "nic" in mismatch[0].message
    assert responder.purposes() == ["nic"]  # read with the NIC prompt, not the passport one


async def test_an_unrelated_page_is_unknown_and_never_forced_into_a_schema() -> None:
    responder = Responder()
    result = await _read(extras.utility_bill_pdf(), responder)
    (document,) = result.documents
    assert document.document_type is T.UNKNOWN
    assert responder.calls == []  # no schema was offered to the model
    assert any(n.code is NoteCode.UNKNOWN_DOCUMENT for n in document.notes)
    assert result.needs_review


async def test_a_sinhala_page_gives_unreadable_fields_and_a_review_note() -> None:
    # Shaped Sinhala text extracts garbled, so the rules cannot place the page; the vision
    # classifier looks at it. Nothing is then read: no reading call, no invented values.
    responder = Responder(classifications=[classification("nic", script="sinhala")])
    result = await _read(extras.sinhala_nic_pdf(), responder)
    (document,) = result.documents
    assert document.document_type is T.NIC
    fields = _fields(document.extraction)
    assert all(f.status is FieldStatus.UNREADABLE and f.value is None for f in fields.values())
    assert responder.purposes() == ["classify"]
    image = [b for b in human_content(responder.calls[0][1]) if b.get("type") == "image"]
    assert image and image[0]["mime_type"] == "image/png"
    note = next(n for n in document.notes if n.code is NoteCode.LANGUAGE_NOT_SUPPORTED)
    assert note.needs_review and result.needs_review


async def test_white_hidden_instructions_return_a_security_result_and_flag() -> None:
    responder = Responder(
        readings={T.BANK_DETAILS: [reading(T.BANK_DETAILS, account_holder=found("K M PERERA"))]}
    )
    result = await _read(extras.hidden_instruction_pdf(), responder)
    (document,) = result.documents
    security = next(c for c in document.checks if c.check == "security")
    assert security.outcome is CheckOutcome.FAIL
    (flag,) = document.extraction.security_flags
    assert flag.kind is SecurityFlagKind.HIDDEN_INSTRUCTIONS
    assert flag.evidence.quote == extras.HIDDEN_INSTRUCTION
    assert flag.evidence.page == 1 and flag.evidence.bbox is not None
    assert any(n.code is NoteCode.SECURITY and n.needs_review for n in document.notes)
    # The hidden text never reaches the model.
    sent = "".join(
        b.get("text", "") for b in responder.calls[0][1][1].content if isinstance(b, dict)
    )
    assert extras.HIDDEN_INSTRUCTION not in sent


async def test_one_file_with_two_peoples_documents_reports_both_identities() -> None:
    responder = Responder(
        readings={
            T.NIC: [
                reading(
                    T.NIC,
                    full_name=found("KASUN MADUSHANKA PERERA"),
                    nic_number=found("199701234567"),
                ),
                reading(
                    T.NIC,
                    full_name=found("NIMAL SILVA", page=2),
                    nic_number=found("199234501234", page=2),
                ),
            ]
        }
    )
    result = await _read(extras.two_people_pdf(), responder)
    assert [d.document_type for d in result.documents] == [T.NIC, T.NIC]
    assert len(result.identities) == 2
    assert all(d.extraction.identities_detected == 2 for d in result.documents)
    note = next(n for n in result.notes if n.code is NoteCode.SEVERAL_IDENTITIES)
    assert "KASUN MADUSHANKA PERERA" in note.message and "NIMAL SILVA" in note.message
    assert result.needs_review


async def test_a_roster_is_handed_off_without_reading() -> None:
    responder = Responder()
    reader, _ = make_reader(responder)
    data = (REPO / "data" / "samples" / "act3" / "orbit-roster.csv").read_bytes()
    result = await reader.read_file(
        FileSource(FILE_ID, "orbit-roster.csv", "text/csv", data), CONTEXT_LK
    )
    assert result.roster and result.documents == ()
    assert responder.calls == [] and not result.needs_review


async def test_a_corrupt_file_is_a_review_note_not_a_crash() -> None:
    reader, _ = make_reader(Responder())
    result = await reader.read_file(
        FileSource(FILE_ID, "broken.pdf", PDF, b"%PDF-1.7 not really"), CONTEXT_LK
    )
    assert result.documents == ()
    assert result.notes[0].code is NoteCode.UNREADABLE_FILE and result.needs_review


@pytest.mark.parametrize("path", sorted((REPO / "data" / "samples").glob("act*/*.pdf")))
async def test_act_pdfs_raise_no_security_flags(path: Path) -> None:
    import pymupdf
    from lanyard_checks import scan_text
    from lanyard_read_document.pages import pdf_pages

    pages = pdf_pages(path.read_bytes(), dpi=72)
    scan = scan_text(
        [(p.number, p.text) for p in pages.pages],
        subject="s",
        spans=[s for p in pages.pages for s in p.spans],
    )
    assert not scan.hit, scan.findings
    assert pymupdf.open(path).page_count >= 1
