"""The sample generator (SPEC-11 commit 6, R11-8): reproducible, watermarked, PRD messes."""

from __future__ import annotations

import csv
import io
from collections import Counter
from pathlib import Path

import numpy as np
import pymupdf
import pytest
from lanyard_checks import check_nic_format, check_passport_number
from lanyard_contracts.documents import CheckOutcome
from read_testkit import REPO

from data.samples.generator import ACTS, build
from data.samples.generator.__main__ import main
from data.samples.generator.act3 import FORMULA_CELL
from data.samples.generator.common import WATERMARK

SAMPLES = REPO / "data" / "samples"


@pytest.mark.parametrize("act", sorted(ACTS))
def test_samples_regenerate_byte_for_byte(act: str, tmp_path: Path) -> None:
    assert main([act, "--out", str(tmp_path)]) == 0
    for path in sorted((tmp_path / act).iterdir()):
        committed = SAMPLES / act / path.name
        assert committed.exists(), f"{committed} is not committed; run the generator"
        assert path.read_bytes() == committed.read_bytes(), f"{path.name} changed"


def test_the_committed_samples_are_up_to_date() -> None:
    assert main(["--check"]) == 0


def test_every_pdf_page_carries_the_watermark() -> None:
    for path in SAMPLES.glob("act*/*.pdf"):
        with pymupdf.open(path) as document:
            for page in document:
                assert WATERMARK in page.get_text(), f"{path.name} page {page.number + 1}"


def test_text_samples_carry_the_watermark() -> None:
    assert WATERMARK in (SAMPLES / "act2" / "priya-reply.txt").read_text(encoding="utf-8")
    rows = list(csv.reader(io.StringIO((SAMPLES / "act3" / "orbit-roster.csv").read_text())))
    assert all(row[-1] == WATERMARK for row in rows[1:])


def test_photo_cards_carry_the_watermark() -> None:
    from data.samples.generator.act2 import brp_card_html, passport_card_html
    from data.samples.generator.common import render_card

    # The stamp is drawn on every card before the photo effects; it is in the rendered pixels.
    for html in (passport_card_html(), brp_card_html()):
        image = render_card(html, size=(400.0, 260.0), dpi=72)
        pixels = np.asarray(image)
        reds = int(((pixels[..., 0] > 180) & (pixels[..., 1] < 150) & (pixels[..., 2] < 150)).sum())
        assert reds > 50


def test_the_orbit_roster_has_25_people_in_27_rows_with_every_mess() -> None:
    rows = list(csv.reader(io.StringIO((SAMPLES / "act3" / "orbit-roster.csv").read_text())))
    header, body = rows[0], rows[1:]
    assert header[:7] == [
        "Name",
        "Email",
        "Phone",
        "Role",
        "Start Date",
        "NIC / Passport",
        "Contract Type",
    ]
    assert len(body) == 27
    assert len({row[5] for row in body}) == 25  # two duplicate rows
    assert Counter(tuple(r) for r in body).most_common(1)[0][1] == 2  # one exact copy
    assert sum(1 for row in body if not row[1]) == 1  # one missing email
    invalid = [
        row for row in body if check_nic_format(row[5], subject="s").outcome is CheckOutcome.FAIL
    ]
    assert len(invalid) == 1
    assert any(row[0] == "Nimal Silva" and row[5] == "199234501234" for row in body)
    assert sum(1 for row in body if row[3] == FORMULA_CELL) == 1
    assert len({_shape(row[4]) for row in body}) >= 5  # mixed date formats


def _shape(value: str) -> str:
    return "".join("9" if c.isdigit() else "a" if c.isalpha() else c for c in value)


def test_act1_pdf_has_four_pages_and_act2_has_its_four_files() -> None:
    with pymupdf.open(SAMPLES / "act1" / "kasun-perera-documents.pdf") as document:
        assert document.page_count == 4
    assert sorted(build("act2")) == [
        "priya-brp.jpg",
        "priya-offer-letter.pdf",
        "priya-passport.jpg",
        "priya-reply.txt",
    ]


def test_priyas_passport_sample_has_a_valid_mrz_and_number() -> None:
    from lanyard_checks import check_mrz

    from data.samples.generator.act2 import passport_mrz

    assert check_mrz(list(passport_mrz()), subject="s").outcome is CheckOutcome.PASS
    assert check_passport_number("Z1234567", subject="s", country="IND").outcome is (
        CheckOutcome.PASS
    )
