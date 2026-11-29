"""Parsing and the section splitter (SPEC-12 commit 2): DOCX and Markdown through real Docling."""

from __future__ import annotations

from datetime import date

import pytest
from ingestion_testkit import docx_policy, markdown_policy
from lanyard_contracts.knowledge import ANY, KnowledgeDocumentKind
from lanyard_ingestion.parse import (
    Block,
    DoclingParser,
    ParsedDocument,
    UnsupportedPolicyFile,
    policy_format,
)
from lanyard_ingestion.split import (
    PolicyMetadataError,
    estimate_tokens,
    read_control,
    sections,
    split,
)

PARSER = DoclingParser()


async def _parse(data: bytes, name: str = "policy.md") -> ParsedDocument:
    return await PARSER.parse(data, filename=name)


async def test_markdown_policy_gives_one_chunk_per_numbered_clause_with_its_path() -> None:
    data = markdown_policy(
        "Northbank Financial onboarding policy",
        sections=[
            ("1. Scope", "Applies to every Northbank placement."),
            ("2. Additional checks", "Northbank requires these checks."),
            ("2.1 Background-check consent", "Every candidate signs the consent form."),
            ("2.2 Degree verification", "The degree is verified with the university."),
            ("3. Sign-off", "The coordinator then Northbank HR sign off."),
        ],
    )
    parsed = await _parse(data)
    chunks = split(parsed, max_tokens=400)

    by_clause = {c.clause: c for c in chunks}
    assert set(by_clause) == {"1", "2", "2.1", "2.2", "3"}
    consent = by_clause["2.1"]
    assert consent.section_path == ("2. Additional checks", "2.1 Background-check consent")
    assert consent.text.startswith("2.1 Background-check consent\n\n")
    assert "consent form" in consent.text
    assert "Degree" not in consent.text  # the next clause is its own chunk
    assert [c.index for c in chunks] == list(range(len(chunks)))


async def test_control_block_is_read_and_kept_out_of_the_chunks() -> None:
    data = markdown_policy(
        "Orbit Telecom onboarding policy",
        version="3.1",
        effective="2026-06-01",
        country="LK",
        contract_types="contractor, fixed-term",
    )
    parsed = await _parse(data)
    control = read_control(parsed, fallback_title="x")
    assert control.title == "Orbit Telecom onboarding policy"
    assert control.version == "3.1"
    assert control.effective_date == date(2026, 6, 1)
    assert control.document_type is KnowledgeDocumentKind.ONBOARDING_POLICY
    assert control.country == ("LK",)
    assert control.contract_type == ("contractor", "fixed_term")
    text = "\n".join(c.text for c in split(parsed, max_tokens=400))
    assert "Effective date" not in text
    assert "SPECIMEN" not in text  # the watermark line is not policy text


async def test_docx_policy_reads_headings_and_control_lines() -> None:
    data = docx_policy(
        "Lumio onboarding policy",
        [("1. Requirements", "The agency standard only."), ("1.1 Approval", "Automatic.")],
    )
    parsed = await _parse(data, "lumio.docx")
    control = read_control(parsed, fallback_title="lumio")
    assert (control.title, control.version, control.country) == (
        "Lumio onboarding policy",
        "2.0",
        ("LK",),
    )
    assert control.contract_type == (ANY,)
    assert [c.clause for c in split(parsed, max_tokens=400)] == ["1", "1.1"]


async def test_a_policy_without_an_effective_date_is_refused() -> None:
    data = b"# Policy\n\nVersion: 1\n\n## 1. Scope\n\nText.\n"
    parsed = await _parse(data)
    with pytest.raises(PolicyMetadataError, match="effective date"):
        read_control(parsed, fallback_title="p")


async def test_the_upload_form_and_the_prose_fill_a_missing_version_and_date() -> None:
    # SPEC-31: an ordinary policy has no control block; the form's values come first, then prose.
    parsed = await _parse(b"# Policy\n\nVersion 1.2. Effective 1 November 2026.\n\n## 1. A\n\nT.\n")
    control = read_control(parsed, fallback_title="p")
    assert (control.version, control.effective_date) == ("1.2", date(2026, 11, 1))
    bare = await _parse(b"# Policy\n\n## 1. A\n\nT.\n")
    control = read_control(
        bare, fallback_title="p", stated_version="3", stated_effective_date=date(2026, 12, 1)
    )
    assert (control.version, control.effective_date) == ("3", date(2026, 12, 1))
    block = await _parse(b"# Policy\n\nVersion: 2\nEffective date: 2026-01-01\n\n## 1. A\n\nT.\n")
    control = read_control(block, fallback_title="p", stated_version="9")
    assert control.version == "2", "the document's own control block wins"


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("Effective date: soon", "YYYY-MM-DD"),
        ("Effective date: 2026-01-01\nDocument type: memo", "document type"),
        ("Effective date: 2026-01-01\nCountry: FR", "country"),
    ],
)
def test_bad_control_values_are_refused(raw: str, message: str) -> None:
    parsed = ParsedDocument(blocks=[Block("text", f"Version: 1\n{raw}")], markdown="")
    with pytest.raises(PolicyMetadataError, match=message):
        read_control(parsed, fallback_title="p")


def test_a_section_over_the_token_cap_is_split_and_every_part_keeps_heading_and_clause() -> None:
    sentence = "The candidate provides the document before the start date. "
    blocks = [
        Block("heading", "4.2 Long clause", level=2, page=3),
        Block("text", sentence * 40, page=3),
        Block("text", sentence * 40, page=4),
    ]
    chunks = split(ParsedDocument(blocks=blocks, markdown=""), max_tokens=120)
    assert len(chunks) > 2
    for chunk in chunks:
        assert chunk.clause == "4.2"
        assert chunk.text.startswith("4.2 Long clause\n\n")
        assert chunk.tokens <= 120 + 5
        assert chunk.page == 3
    joined = " ".join(c.text.removeprefix("4.2 Long clause\n\n") for c in chunks)
    assert joined.count("start date") == 80  # nothing lost, nothing repeated


def test_a_heading_with_no_text_makes_no_chunk_but_stays_in_the_path() -> None:
    blocks = [
        Block("heading", "2. Additional checks", level=1),
        Block("heading", "2.1 Consent", level=1),  # PDFs often give every heading level 1
        Block("text", "Signed consent."),
    ]
    found = sections(ParsedDocument(blocks=blocks, markdown=""))
    assert len(found) == 1
    assert found[0].path == ("2. Additional checks", "2.1 Consent")
    assert found[0].clause == "2.1"


def test_estimate_tokens() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd" * 10) == 10


@pytest.mark.parametrize(
    ("name", "mime", "expected"),
    [
        ("p.pdf", "application/pdf", "pdf"),
        (
            "p.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "docx",
        ),
        ("p.md", "text/csv", "md"),
        ("p.md", None, "md"),
        ("p.markdown", "text/plain", "md"),
    ],
)
def test_policy_format(name: str, mime: str | None, expected: str) -> None:
    assert policy_format(name, mime) == expected


@pytest.mark.parametrize(
    ("name", "mime"), [("p.txt", "text/plain"), ("p.png", "image/png"), ("p.xlsx", None)]
)
def test_other_formats_are_refused(name: str, mime: str | None) -> None:
    with pytest.raises(UnsupportedPolicyFile):
        policy_format(name, mime)


async def test_a_file_with_no_text_is_refused() -> None:
    with pytest.raises(UnsupportedPolicyFile):
        await _parse(b"   \n", "empty.md")
