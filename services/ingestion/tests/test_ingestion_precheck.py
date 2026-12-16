"""The quick check before Docling (SPEC-12, 2026-12-13): a PDF policy that can state no version
or effective date is refused from its text layer in well under a second, not after minutes of
layout and table models. No model runs here; the PDFs are read with pdfium only."""

from __future__ import annotations

import time
from datetime import date

import pytest
from ingestion_testkit import POLICIES
from lanyard_ingestion.parse import DoclingParser, pdf_head_text
from lanyard_ingestion.pipeline import PolicyIngestor, PolicySource
from lanyard_ingestion.split import PolicyMetadataError, precheck_control


def tiny_pdf(*lines: str) -> bytes:
    """A one-page PDF with a text layer, built here so no fixture file is needed."""
    text = " ".join(f"({line}) Tj 0 -16 Td" for line in lines)
    stream = f"BT /F1 12 Tf 72 720 Td {text} ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode()
    out += f"startxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


ACT = tiny_pdf("PERSONAL DATA PROTECTION ACT, No. 9 OF 2022", "Certified on 19th March, 2022")


def test_the_text_layer_of_a_pdf_is_read_without_models() -> None:
    assert "PERSONAL DATA PROTECTION ACT" in pdf_head_text(ACT)
    sample = (POLICIES / "northbank" / "onboarding-policy.pdf").read_bytes()
    assert "Version" in pdf_head_text(sample), "a real policy's control block is in its text layer"


def test_a_file_pdfium_cannot_open_gives_no_text() -> None:
    assert pdf_head_text(b"not a pdf") == ""


@pytest.mark.parametrize(
    ("head", "version", "effective", "missing"),
    [
        ("Personal Data Protection Act", None, None, "version or effective date"),
        ("Personal Data Protection Act", None, date(2022, 3, 19), "no version:"),
        ("Personal Data Protection Act", "2022", None, "no effective date"),
    ],
)
def test_a_head_without_the_words_and_nothing_typed_is_refused(
    head: str, version: str | None, effective: date | None, missing: str
) -> None:
    with pytest.raises(PolicyMetadataError, match=missing):
        precheck_control(head, stated_version=version, stated_effective_date=effective)


@pytest.mark.parametrize(
    ("head", "version", "effective"),
    [
        ("Personal Data Protection Act", "2022", date(2022, 3, 19)),
        ("Version 2.0\nEffective date 1 December 2026", None, None),
        ("This version takes effect ... effective from 1 May 2026", None, None),
        ("version 3", None, date(2026, 1, 1)),
    ],
)
def test_a_head_that_may_state_them_goes_on_to_the_parse(
    head: str, version: str | None, effective: date | None
) -> None:
    precheck_control(head, stated_version=version, stated_effective_date=effective)


async def test_a_pdf_with_no_version_is_refused_before_docling_runs() -> None:
    source = PolicySource(filename="LK_PDPA_No9_2022.pdf", data=ACT, mime="application/pdf")
    started = time.monotonic()
    with pytest.raises(PolicyMetadataError, match="states no version or effective date"):
        await PolicyIngestor._precheck(source)
    assert time.monotonic() - started < 2


async def test_the_quick_check_lets_a_typed_version_and_date_through() -> None:
    source = PolicySource(
        filename="LK_PDPA_No9_2022.pdf",
        data=ACT,
        stated_version="2022",
        stated_effective_date=date(2022, 3, 19),
    )
    await PolicyIngestor._precheck(source)


async def test_word_and_markdown_skip_the_quick_check() -> None:
    source = PolicySource(filename="notes.md", data=b"# Notes\n\nNo control block.\n")
    await PolicyIngestor._precheck(source)


def test_the_parser_defaults_to_the_fast_table_model() -> None:
    from docling.datamodel.pipeline_options import TableFormerMode

    converter = DoclingParser()._build()
    from docling.datamodel.base_models import InputFormat

    options = converter.format_to_options[InputFormat.PDF].pipeline_options
    assert options.table_structure_options.mode is TableFormerMode.FAST
    accurate = DoclingParser(table_mode="accurate")._build()
    assert (
        accurate.format_to_options[InputFormat.PDF].pipeline_options.table_structure_options.mode
        is TableFormerMode.ACCURATE
    )
