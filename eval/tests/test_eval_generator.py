"""The evaluation samples (SPEC-23 commit 1, R23-1): reproducible, watermarked, matching their
ground truth; the run-time attachments are what they claim and never on disk (rule 13)."""

from __future__ import annotations

import csv
import io
import json
import zipfile

import pymupdf
from lanyard_checks import check_nic_format
from lanyard_contracts.documents import CheckOutcome
from lanyard_eval.settings import SAMPLES

from data.samples.generator import adversarial, evalset
from data.samples.generator.__main__ import main
from data.samples.generator.common import WATERMARK
from data.samples.generator.eval_people import EVAL_PEOPLE


def test_the_committed_samples_are_up_to_date() -> None:
    assert main(["eval", "--check"]) == 0


def test_every_pdf_page_of_the_set_carries_the_watermark() -> None:
    for path in SAMPLES.rglob("*.pdf"):
        with pymupdf.open(path) as document:
            for page in document:
                text = page.get_text()
                if text.strip():  # image-only scans carry it in the pixels
                    assert WATERMARK in text, f"{path.name} page {page.number + 1}"


def test_the_manifest_matches_the_files() -> None:
    manifest = json.loads((SAMPLES / evalset.MANIFEST).read_text(encoding="utf-8"))
    on_disk = {
        str(p.relative_to(SAMPLES))
        for p in SAMPLES.rglob("*")
        if p.is_file() and p.name != evalset.MANIFEST
    }
    assert set(manifest["files"]) == on_disk
    for entry in manifest["files"].values():
        # A later photo of a form across photos (SPEC-37) names the file the form starts in.
        assert entry["documents"] or entry["part_of"] in manifest["files"]


def test_evaluation_people_have_valid_numbers() -> None:
    for key, person in EVAL_PEOPLE.items():
        if person.nic:
            result = check_nic_format(person.nic, subject=key)
            assert result.outcome is CheckOutcome.PASS, (key, result.detail)


def test_the_eicar_file_is_built_not_stored() -> None:
    name, data = adversarial.eicar_file()
    assert name.endswith(".pdf") and data.startswith(b"X5O!P%@AP")
    for path in SAMPLES.rglob("*"):
        if path.is_file():
            assert adversarial.eicar() not in path.read_bytes(), path


def test_the_archive_bomb_expands_past_the_scan_limit() -> None:
    _, data = adversarial.zip_bomb(megabytes=110)
    assert len(data) < 1024 * 1024
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert sum(i.file_size for i in archive.infolist()) > 104_857_600


def test_the_broken_pdfs_are_broken() -> None:
    _, locked = adversarial.password_pdf()
    with pymupdf.open(stream=locked, filetype="pdf") as document:
        assert document.needs_pass
    _, corrupt = adversarial.corrupt_pdf()
    try:  # the scan worker refuses a PDF MuPDF cannot open or that has no pages as `corrupt`
        with pymupdf.open(stream=corrupt, filetype="pdf") as document:
            assert document.page_count == 0
    except (RuntimeError, ValueError):
        pass


def test_the_roster_has_a_formula_and_unique_numbers_per_run() -> None:
    _, first = adversarial.roster_with_formula(run_tag="aaaa1111")
    _, second = adversarial.roster_with_formula(run_tag="bbbb2222")
    assert b"=HYPERLINK(" in first
    assert WATERMARK.encode() in first
    numbers = _identity_numbers(first)
    assert len(numbers) == 3
    assert not numbers & _identity_numbers(second)


def _identity_numbers(roster: bytes) -> set[str]:
    rows = list(csv.DictReader(io.StringIO(roster.decode("utf-8"))))
    return {row["NIC / Passport"] for row in rows}


def test_the_heic_photo_is_heif() -> None:
    _, data = adversarial.heic_passport()
    assert data[4:12] in (b"ftypheic", b"ftypmif1", b"ftypheix")


def test_a_large_roster_has_valid_unique_rows() -> None:
    """The load test asks for a 100-row roster (SPEC-23 found row 12 had month 13)."""
    import csv
    import io

    from data.samples.generator.adversarial import roster_with_formula

    _, data = roster_with_formula(run_tag="loadtest", rows=100)
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8"))))
    assert len(rows) == 100
    assert len({r["NIC / Passport"] for r in rows}) == 100
    small = list(csv.DictReader(io.StringIO(roster_with_formula(run_tag="x", rows=3)[1].decode())))
    big = list(csv.DictReader(io.StringIO(roster_with_formula(run_tag="x", rows=100)[1].decode())))
    assert [r["NIC / Passport"] for r in small[:2]] == [r["NIC / Passport"] for r in big[:2]]
