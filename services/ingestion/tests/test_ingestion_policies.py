"""The synthetic policies (SPEC-12 commit 5, R12-1): generated deterministically, watermarked,
a mix of formats, and every clause the demo depends on is its own citable chunk with its
section number. PDFs need Docling's layout model, so their checks are integration tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from ingestion_testkit import POLICIES as POLICIES_DIR
from ingestion_testkit import WATERMARK
from lanyard_ingestion.parse import DoclingParser
from lanyard_ingestion.split import Chunk, read_control, split

from data.policies.generate import POLICIES, build

PARSER = DoclingParser()

# R12-1: document, clause, and words the chunk for that clause must contain.
REQUIRED: list[tuple[str, str, tuple[str, ...]]] = [
    ("shared/agency-standard.pdf", "1.1", ("stricter layer adds", "never removes")),
    ("shared/agency-standard.pdf", "2.1", ("photo identity",)),
    ("shared/agency-standard.pdf", "2.2", ("signed",)),
    ("shared/agency-standard.pdf", "2.3", ("Bank details",)),
    ("shared/agency-standard.pdf", "2.4", ("emergency contact",)),
    ("shared/uk-right-to-work.md", "1", ("before the candidate starts work",)),
    ("shared/uk-right-to-work.md", "2.2", ("BRPs", "no longer accepted")),
    ("shared/uk-right-to-work.md", "2.3", ("share code", "online right-to-work service")),
    ("shared/uk-right-to-work.md", "3", ("employer performs", "records")),
    ("shared/sri-lanka-requirements.docx", "1", ("national identity",)),
    ("shared/sri-lanka-requirements.docx", "1.1", ("old format", "new format")),
    ("lumio/onboarding-policy.md", "1", ("agency standard only",)),
    ("lumio/onboarding-policy.md", "2", ("approved automatically",)),
    ("orbit/onboarding-policy.docx", "1.1", ("Police clearance", "6 months")),
    ("orbit/onboarding-policy.docx", "1.2", ("non-disclosure agreement", "signed")),
    ("orbit/onboarding-policy.docx", "2", ("pending", "day 14")),
    ("northbank/onboarding-policy.pdf", "2.1", ("background-check consent",)),
    ("northbank/onboarding-policy.pdf", "2.2", ("verified with the issuing university",)),
    ("northbank/onboarding-policy.pdf", "2.3", ("provisional degree", "30 days")),
    ("northbank/onboarding-policy.pdf", "2.4", ("right-to-work check",)),
    ("northbank/onboarding-policy.pdf", "3", ("coordinator", "Northbank HR")),
]
NEEDS_MODELS = {".pdf"}


def _cases(pdf: bool) -> list[tuple[str, str, tuple[str, ...]]]:
    return [case for case in REQUIRED if (Path(case[0]).suffix in NEEDS_MODELS) == pdf]


async def _chunks(relative: str) -> list[Chunk]:
    data = (POLICIES_DIR / relative).read_bytes()
    parsed = await PARSER.parse(data, filename=Path(relative).name)
    read_control(parsed, fallback_title="x")  # every policy has a valid control block
    return split(parsed, max_tokens=450)


async def _check_clause(relative: str, clause: str, words: tuple[str, ...]) -> None:
    matching = [c for c in await _chunks(relative) if c.clause == clause]
    assert len(matching) == 1, f"{relative} clause {clause}: {len(matching)} chunks"
    chunk = matching[0]
    for word in words:
        assert word.lower() in chunk.text.lower(), f"{relative} {clause}: no {word!r}"
    assert chunk.section_path[-1].startswith(clause)


def test_the_committed_policies_match_the_generator() -> None:
    built = build()
    for relative, data in built.items():
        assert (POLICIES_DIR / relative).read_bytes() == data, f"regenerate {relative}"
    assert build() == built  # deterministic


def test_the_policies_mix_formats_and_cover_every_scope() -> None:
    suffixes = {Path(p.path).suffix for p in POLICIES}
    assert suffixes == {".pdf", ".docx", ".md"}
    scopes = {Path(p.path).parts[0] for p in POLICIES}
    assert scopes == {"shared", "lumio", "orbit", "northbank"}


@pytest.mark.parametrize("policy", POLICIES, ids=lambda p: p.path)
def test_every_policy_is_watermarked(policy: object) -> None:
    path = POLICIES_DIR / policy.path  # type: ignore[attr-defined]
    data = path.read_bytes()
    if path.suffix == ".md":
        assert WATERMARK in data.decode()
    elif path.suffix == ".pdf":
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as document:
            assert all(WATERMARK in page.get_text() for page in document)
    else:
        import io

        import docx

        document = docx.Document(io.BytesIO(data))
        assert WATERMARK in document.sections[0].header.paragraphs[0].text
        assert any(WATERMARK in p.text for p in document.paragraphs)


@pytest.mark.parametrize(("relative", "clause", "words"), _cases(pdf=False))
async def test_each_required_clause_is_its_own_chunk(
    relative: str, clause: str, words: tuple[str, ...]
) -> None:
    await _check_clause(relative, clause, words)


@pytest.mark.integration
@pytest.mark.parametrize(("relative", "clause", "words"), _cases(pdf=True))
async def test_each_required_pdf_clause_is_its_own_chunk(
    relative: str, clause: str, words: tuple[str, ...]
) -> None:
    await _check_clause(relative, clause, words)
