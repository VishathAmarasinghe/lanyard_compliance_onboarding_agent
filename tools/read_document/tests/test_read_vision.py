"""Photos and scans through the vision model (SPEC-11 commit 3, R11-3, R11-7)."""

from __future__ import annotations

import io
from typing import Any

from lanyard_contracts.common import DocumentType as T
from lanyard_contracts.documents import CheckOutcome, ExtractedField, FieldStatus
from lanyard_contracts.events import ImageQuality
from lanyard_read_document import FileSource, NoteCode
from lanyard_read_document.schemas import field_kinds
from lanyard_scan.images import quality_of
from PIL import Image
from read_testkit import (
    CONTEXT_GB,
    FILE_ID,
    REPO,
    Responder,
    classification,
    found,
    human_content,
    make_reader,
    reading,
    unreadable,
)

from data.samples.generator import extras
from data.samples.generator.act2 import BRP_NUMBER, passport_mrz

ACT2 = REPO / "data" / "samples" / "act2"


def _quality(data: bytes) -> ImageQuality:
    return quality_of(Image.open(io.BytesIO(data)))


def priya_passport_reading(confidence: float = 0.93) -> dict[str, Any]:
    line1, line2 = passport_mrz()
    return reading(
        T.PASSPORT,
        surname=found("NAIR", confidence=confidence),
        given_names=found("PRIYA SURESH", confidence=confidence),
        nationality=found("INDIAN", confidence=confidence),
        passport_number=found("Z1234567", confidence=confidence),
        date_of_birth=found("1991-04-17", "17/04/1991", confidence=confidence),
        sex=found("F", confidence=confidence),
        issue_date=found("2019-06-03", "03/06/2019", confidence=confidence),
        expiry_date=found("2029-06-02", "02/06/2029", confidence=confidence),
        issuing_country=found("IND", confidence=confidence),
        mrz_line_1=found(line1, confidence=confidence),
        mrz_line_2=found(line2, confidence=confidence),
    )


async def _read_photo(data: bytes, responder: Responder, name: str = "IMG_2041.jpg") -> Any:
    reader, _ = make_reader(responder)
    source = FileSource(FILE_ID, name, "image/jpeg", data, image_quality=_quality(data))
    return await reader.read_file(source, CONTEXT_GB)


def _fields(result: Any) -> dict[str, ExtractedField[Any]]:
    data = result.documents[0].extraction.data
    return {n: v for n, v in data if isinstance(v, ExtractedField)}


async def test_priyas_passport_photo_is_classified_and_read_by_the_vision_model() -> None:
    responder = Responder(
        classifications=[classification("passport")],
        readings={T.PASSPORT: [priya_passport_reading()]},
    )
    result = await _read_photo((ACT2 / "priya-passport.jpg").read_bytes(), responder)
    assert responder.purposes() == ["classify", "passport"]
    (document,) = result.documents
    assert document.document_type is T.PASSPORT and document.method == "vision"
    blocks = human_content(responder.calls[1][1])
    images = [b for b in blocks if b.get("type") == "image"]
    assert len(images) == 1 and images[0]["mime_type"] == "image/jpeg"
    assert blocks[0]["text"].startswith('<document type="untrusted-data"')
    fields = _fields(result)
    assert fields["surname"].value == "NAIR"
    for item in fields.values():
        assert item.evidence is not None and item.evidence.page == 1
        assert item.evidence.bbox is None  # photos have no checked box; the viewer shows the page
    digits = {c.check: c.outcome for c in fields["mrz_line_2"].checks}
    assert digits["mrz_check_digits"] is CheckOutcome.PASS
    assert str(fields["date_of_birth"].value) == "1991-04-17"


async def test_a_blurrier_photo_of_the_same_passport_gets_lower_confidence() -> None:
    photos = extras.passport_photos()
    confidences: dict[str, float] = {}
    for label in ("sharp", "soft"):
        responder = Responder(
            classifications=[classification("passport")],
            readings={T.PASSPORT: [priya_passport_reading()]},
        )
        result = await _read_photo(photos[label], responder)
        confidences[label] = _fields(result)["surname"].confidence
        checks = [c.check for c in result.documents[0].checks]
        assert "image_quality" in checks
    assert confidences["soft"] < confidences["sharp"]


async def test_an_unreadable_photo_gives_unreadable_never_an_invented_value() -> None:
    blurred = extras.passport_photos()["blurred"]
    every_field_unreadable = {
        "summary": None,
        **{name: unreadable() for name in field_kinds(T.PASSPORT)},
    }
    responder = Responder(
        classifications=[classification("passport", 0.7)],
        readings={T.PASSPORT: [every_field_unreadable]},
    )
    result = await _read_photo(blurred, responder)
    fields = _fields(result)
    assert all(f.status is FieldStatus.UNREADABLE for f in fields.values())
    assert all(f.value is None and f.evidence is None for f in fields.values())
    assert all(f.confidence == 0 for f in fields.values())
    quality = next(c for c in result.documents[0].checks if c.check == "image_quality")
    assert quality.outcome is CheckOutcome.FAIL
    assert any(n.code is NoteCode.POOR_IMAGE for n in result.all_notes)


async def test_a_found_value_from_a_poor_photo_is_capped_low() -> None:
    blurred = extras.passport_photos()["blurred"]
    responder = Responder(
        classifications=[classification("passport", 0.7)],
        readings={T.PASSPORT: [reading(T.PASSPORT, surname=found("NAIR", confidence=0.9))]},
    )
    result = await _read_photo(blurred, responder)
    assert _fields(result)["surname"].confidence <= 0.4


async def test_a_photo_the_model_cannot_place_is_unknown() -> None:
    responder = Responder(classifications=[classification("passport", 0.4)])
    result = await _read_photo((ACT2 / "priya-brp.jpg").read_bytes(), responder)
    assert result.documents[0].document_type is T.UNKNOWN
    assert responder.purposes() == ["classify"]
    assert result.needs_review


async def test_handwritten_values_are_capped_at_low_confidence() -> None:
    responder = Responder(
        classifications=[classification("brp")],
        readings={
            T.BRP: [
                reading(
                    T.BRP,
                    brp_number=found(BRP_NUMBER, confidence=0.95),
                    remarks=found("WORK PERMITTED", confidence=0.9, handwritten=True),
                )
            ]
        },
    )
    result = await _read_photo((ACT2 / "priya-brp.jpg").read_bytes(), responder)
    fields = _fields(result)
    assert fields["remarks"].confidence <= 0.4
    assert fields["brp_number"].confidence > 0.9
    assert any(n.code is NoteCode.HANDWRITING for n in result.all_notes)


async def test_an_old_brp_reads_with_an_expiry_rule_check_that_does_not_lower_confidence() -> None:
    responder = Responder(
        classifications=[classification("brp")],
        readings={
            T.BRP: [reading(T.BRP, expiry_date=found("2024-12-31", "31.12.24", confidence=0.9))]
        },
    )
    result = await _read_photo((ACT2 / "priya-brp.jpg").read_bytes(), responder)
    expiry = _fields(result)["expiry_date"]
    assert str(expiry.value) == "2024-12-31"
    rule = next(c for c in expiry.checks if c.check == "document_not_expired")
    assert rule.outcome is CheckOutcome.FAIL
    assert expiry.confidence == 0.9  # expired is a rule for the gate, not a reading problem


async def test_a_scanned_pdf_page_is_rendered_for_the_vision_model() -> None:
    import pymupdf

    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_image(page.rect, stream=(ACT2 / "priya-passport.jpg").read_bytes())
        data = document.tobytes()
    responder = Responder(
        classifications=[classification("passport")],
        readings={T.PASSPORT: [reading(T.PASSPORT, surname=found("NAIR"))]},
    )
    reader, _ = make_reader(responder)
    result = await reader.read_file(
        FileSource(FILE_ID, "scan.pdf", "application/pdf", data), CONTEXT_GB
    )
    assert result.documents[0].method == "vision"
    blocks = human_content(responder.calls[1][1])
    assert any(b.get("type") == "image" and b["mime_type"] == "image/png" for b in blocks)


async def test_the_scan_workers_normalised_heic_output_is_what_the_reader_reads() -> None:
    """Scan to reader: a HEIC photo, normalised by the scan worker exactly as in production,
    is read with the image-quality hints the scan verdict carries."""
    import pillow_heif
    from lanyard_scan.filetypes import Kind
    from lanyard_scan.images import normalise

    pillow_heif.register_heif_opener()
    heic = io.BytesIO()
    Image.open(io.BytesIO((ACT2 / "priya-passport.jpg").read_bytes())).save(heic, format="HEIF")
    clean = normalise(heic.getvalue(), Kind.HEIF, max_pixels=40_000_000, jpeg_quality=90)
    assert clean.mime == "image/jpeg"
    responder = Responder(
        classifications=[classification("passport")],
        readings={T.PASSPORT: [reading(T.PASSPORT, surname=found("NAIR"))]},
    )
    reader, _ = make_reader(responder)
    source = FileSource(
        FILE_ID, "IMG_2041.HEIC", "image/heic", clean.data, image_quality=clean.quality
    )
    result = await reader.read_file(source, CONTEXT_GB)
    assert result.documents[0].document_type is T.PASSPORT
    assert result.documents[0].method == "vision"
    blocks = human_content(responder.calls[1][1])
    assert any(b.get("type") == "image" and b["mime_type"] == "image/jpeg" for b in blocks)
