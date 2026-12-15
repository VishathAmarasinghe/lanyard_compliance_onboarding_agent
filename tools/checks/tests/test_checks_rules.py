"""Dates, formats, names, cross-document consistency and image quality (SPEC-11 R11-4, R11-7)."""

from __future__ import annotations

from datetime import date

import pytest
from lanyard_checks import (
    DateParseError,
    SourcedValue,
    assess,
    check_birth_date,
    check_birth_dates,
    check_date_order,
    check_email,
    check_image_quality,
    check_issue_age,
    check_name_match,
    check_names_consistent,
    check_not_expired,
    check_passport_number,
    check_pay,
    check_phone,
    check_share_code,
    check_sites,
    check_start_dates,
    compare_names,
    name_tokens,
    parse_date,
)
from lanyard_checks.consistency import sites_match
from lanyard_contracts.documents import CheckOutcome, Evidence, EvidenceSource
from lanyard_contracts.events import ImageQuality

TODAY = date(2026, 11, 27)

# ------------------------------------------------------------------------------------ dates


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-11-30", date(2026, 11, 30)),
        ("30/11/2026", date(2026, 11, 30)),
        ("30.11.26", date(2026, 11, 30)),
        ("30 Nov 2026", date(2026, 11, 30)),
        ("30th November 2026", date(2026, 11, 30)),
        ("November 30, 2026", date(2026, 11, 30)),
        ("30-NOV-2026", date(2026, 11, 30)),
        ("17 APR/AVR 1991", date(1991, 4, 17)),
        ("12 Jan 97", date(1997, 1, 12)),
        ("20261130", date(2026, 11, 30)),
    ],
)
def test_dates_in_mixed_formats_parse(text: str, expected: date) -> None:
    parsed = parse_date(text, country="LK", today=TODAY)
    assert parsed.value == expected and not parsed.ambiguous


def test_a_numeric_date_follows_the_country_convention() -> None:
    assert parse_date("03/04/2026", country="GB").value == date(2026, 4, 3)
    assert parse_date("03/04/2026", country="US").value == date(2026, 3, 4)


def test_without_a_country_a_numeric_date_that_could_be_either_is_ambiguous() -> None:
    parsed = parse_date("03/04/2026")
    assert parsed.ambiguous and parsed.note
    assert not parse_date("13/04/2026").ambiguous  # 13 cannot be a month
    assert not parse_date("04/04/2026").ambiguous  # same either way


@pytest.mark.parametrize("text", ["", "soon", "31/02/2026", "30 Foo 2026", "2026-13-01"])
def test_text_that_is_not_a_date_raises(text: str) -> None:
    with pytest.raises(DateParseError):
        parse_date(text)


def test_expiry_and_valid_until() -> None:
    assert check_not_expired(date(2029, 6, 2), on=TODAY, subject="s").outcome is CheckOutcome.PASS
    expired = check_not_expired(date(2024, 12, 31), on=TODAY, subject="s")
    assert expired.outcome is CheckOutcome.FAIL
    before_end = check_not_expired(
        date(2027, 1, 1), on=TODAY, subject="s", valid_until=date(2027, 6, 1)
    )
    assert before_end.outcome is CheckOutcome.FAIL


def test_issue_age_against_a_client_limit() -> None:
    fresh = check_issue_age(date(2026, 9, 1), on=TODAY, max_age_days=180, subject="s")
    assert fresh.outcome is CheckOutcome.PASS
    stale = check_issue_age(date(2026, 1, 1), on=TODAY, max_age_days=180, subject="s")
    assert stale.outcome is CheckOutcome.FAIL
    future = check_issue_age(date(2027, 1, 1), on=TODAY, max_age_days=180, subject="s")
    assert future.outcome is CheckOutcome.FAIL


def test_date_order_issued_before_expiry_and_signed_before_start() -> None:
    assert check_date_order(date(2019, 6, 3), date(2029, 6, 2), subject="s").outcome is (
        CheckOutcome.PASS
    )
    late = check_date_order(
        date(2026, 12, 20), date(2026, 12, 11), subject="s", labels=("signed", "start")
    )
    assert late.outcome is CheckOutcome.FAIL
    assert late.detail is not None and "signed 2026-12-20" in late.detail


def test_birth_date_must_give_a_working_age() -> None:
    assert check_birth_date(date(1997, 1, 12), on=TODAY, subject="s").outcome is CheckOutcome.PASS
    assert check_birth_date(date(2015, 1, 1), on=TODAY, subject="s").outcome is CheckOutcome.FAIL


# ---------------------------------------------------------------------------------- formats


def test_share_codes_are_nine_characters_and_right_to_work_codes_begin_with_w() -> None:
    assert check_share_code("W12 345 678", subject="s").outcome is CheckOutcome.PASS
    assert check_share_code("w4k-9pt-7qx", subject="s").outcome is CheckOutcome.PASS
    assert check_share_code("S12 345 678", subject="s").outcome is CheckOutcome.FAIL
    assert check_share_code("W12 345", subject="s").outcome is CheckOutcome.FAIL


def test_passport_numbers_by_country() -> None:
    assert check_passport_number("Z1234567", subject="s", country="IND").outcome is (
        CheckOutcome.PASS
    )
    assert check_passport_number("N 7654321", subject="s", country="LK").outcome is (
        CheckOutcome.PASS
    )
    assert check_passport_number("123456789", subject="s", country="GB").outcome is (
        CheckOutcome.PASS
    )
    assert check_passport_number("Z12345", subject="s", country="IND").outcome is (
        CheckOutcome.FAIL
    )
    assert check_passport_number("L898902C3", subject="s").outcome is CheckOutcome.PASS


def test_email_and_phone_formats() -> None:
    assert check_email("kasun.perera@example.test", subject="s").outcome is CheckOutcome.PASS
    assert check_email("kasun at example", subject="s").outcome is CheckOutcome.FAIL
    assert check_phone("+94 77 000 0101", subject="s", country="LK").outcome is CheckOutcome.PASS
    assert check_phone("077-000-0101", subject="s").outcome is CheckOutcome.PASS
    assert check_phone("+44 7700 900101", subject="s", country="GB").outcome is CheckOutcome.PASS
    assert check_phone("+44 7700 900101", subject="s", country="LK").outcome is CheckOutcome.FAIL
    assert check_phone("12345", subject="s").outcome is CheckOutcome.FAIL


def test_a_failed_format_check_never_repeats_the_value() -> None:
    result = check_phone("+94 77 000 01019999", subject="s")
    assert result.detail is not None and "0101" not in result.detail


# ------------------------------------------------------------------------------------ names


def test_initials_are_split_into_tokens() -> None:
    assert name_tokens("H.M.K. Perera") == ["h", "m", "k", "perera"]
    assert name_tokens("Mr. Kasun Perera") == ["kasun", "perera"]


def test_surname_first_with_an_initial_matches_with_a_note() -> None:
    match = compare_names("NAIR PRIYA SURESH", "Priya S. Nair")
    assert match.outcome is CheckOutcome.PASS
    text = match.describe()
    assert "order" in text and "Initial S read as Suresh" in text


def test_a_different_surname_does_not_match() -> None:
    match = compare_names("Priya Nair", "Priya Menon")
    assert match.outcome is CheckOutcome.FAIL


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Kasun Madushanka Perera", "K. M. Perera"),
        ("Kasun Madushanka Perera", "H.M.K. Perera".replace("H.", "")),
        ("Kasun Perera", "Kasun Madushanka Perera"),
        ("Kasun Madushanka Perera", "Kasun Madushankha Perera"),
        ("Kasun M. Perera", "K. Madushanka Perera"),
        ("ERIKSSON ANNA MARIA", "Anna María Eriksson"),
    ],
)
def test_normal_variation_passes(a: str, b: str) -> None:
    assert compare_names(a, b).outcome is CheckOutcome.PASS


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Nimal Perera", "Kasun Perera"),
        ("K. Perera", "Nimal Perera"),
        ("Priya Nair", "Nimal Silva"),
    ],
)
def test_real_differences_fail(a: str, b: str) -> None:
    assert compare_names(a, b).outcome is CheckOutcome.FAIL


def test_a_single_shared_name_is_too_weak() -> None:
    assert compare_names("Perera", "Kasun Perera").outcome is CheckOutcome.INCONCLUSIVE


def test_the_name_match_check_carries_the_note() -> None:
    result = check_name_match(
        "NAIR PRIYA SURESH", "Priya S. Nair", subject="case/names", labels=("passport", "offer")
    )
    assert result.outcome is CheckOutcome.PASS
    assert result.detail is not None and result.detail.startswith("passport vs offer:")


# ------------------------------------------------------------------------------ consistency


def _evidence(page: int, quote: str) -> Evidence:
    return Evidence(source=EvidenceSource.FILE, file_id="file-1", page=page, quote=quote)


def test_a_birth_date_conflict_fails_with_both_values_and_both_sources() -> None:
    nic = SourcedValue("nic", "date_of_birth", "1997-01-12", _evidence(1, "199701234567"))
    passport = SourcedValue("passport", "date_of_birth", "1997-02-12", _evidence(5, "12 FEB 1997"))
    result = check_birth_dates([nic, passport], subject="case/dob")
    assert result.conflicting
    assert result.result.outcome is CheckOutcome.FAIL
    assert result.values == (nic, passport)
    detail = result.result.detail or ""
    assert "1997-01-12 from nic, page 1" in detail
    assert "1997-02-12 from passport, page 5" in detail


def test_agreeing_birth_dates_pass_and_one_source_is_inconclusive() -> None:
    a = SourcedValue("nic", "date_of_birth", "1997-01-12", _evidence(1, "x"))
    b = SourcedValue("passport", "date_of_birth", "1997-01-12", _evidence(2, "y"))
    assert check_birth_dates([a, b], subject="s").result.outcome is CheckOutcome.PASS
    assert check_birth_dates([a], subject="s").result.outcome is CheckOutcome.INCONCLUSIVE


def test_a_start_date_conflict_with_the_placement_record_fails() -> None:
    contract = SourcedValue("offer_contract", "start_date", "2026-12-14", _evidence(3, "14 Dec"))
    placement = SourcedValue("placement", "start_date", "2026-12-11")
    result = check_start_dates([contract, placement], subject="s")
    assert result.result.outcome is CheckOutcome.FAIL
    assert "from the placement record" in (result.result.detail or "")


def test_names_across_documents_keep_their_notes() -> None:
    passport = SourcedValue("passport", "name", "NAIR PRIYA SURESH", _evidence(1, "NAIR"))
    offer = SourcedValue("offer_contract", "name", "Priya S. Nair", _evidence(1, "Priya S. Nair"))
    ok = check_names_consistent([passport, offer], subject="s")
    assert ok.result.outcome is CheckOutcome.PASS
    assert "order" in (ok.result.detail or "")
    other = SourcedValue("bank_details", "name", "Priya Menon", _evidence(2, "Priya Menon"))
    bad = check_names_consistent([passport, offer, other], subject="s")
    assert bad.result.outcome is CheckOutcome.FAIL


# ---------------------------------------------------------------------------- image quality


def _quality(blur: float, brightness: float = 140.0, size: int = 3000) -> ImageQuality:
    return ImageQuality(width_px=size, height_px=size, blur_score=blur, mean_brightness=brightness)


def test_a_blurrier_photo_gets_a_lower_cap() -> None:
    sharp, soft, blurred = assess(_quality(400)), assess(_quality(60)), assess(_quality(10))
    assert sharp.cap == 1.0 and sharp.outcome is CheckOutcome.PASS
    assert blurred.cap < soft.cap < sharp.cap
    assert soft.outcome is CheckOutcome.INCONCLUSIVE
    assert blurred.outcome is CheckOutcome.FAIL


def test_dark_glare_and_small_images_are_capped() -> None:
    assert assess(_quality(400, brightness=30)).outcome is CheckOutcome.FAIL
    assert assess(_quality(400, brightness=250)).outcome is CheckOutcome.FAIL
    assert assess(_quality(400, size=400)).outcome is CheckOutcome.FAIL
    assert assess(_quality(400, size=700)).cap < 1.0
    result = check_image_quality(_quality(10), subject="doc")
    assert result.outcome is CheckOutcome.FAIL and "blurred" in (result.detail or "")


# ---------------------------------------------------------------- SPEC-38: site and pay


def _contract(field: str, value: str) -> SourcedValue:
    return SourcedValue("offer_contract", field, value, document_id="doc-1")


@pytest.mark.parametrize(
    ("contract", "record", "same"),
    [
        (
            "Harbour Health Head Office, Harbour Tower, Colombo 03 (site HH-HQ)",
            "Harbour Tower, Colombo 03",
            True,
        ),
        ("Harbour Tower, Colombo 03 (site HH-HQ)", "HH-HQ Head Office", True),
        ("Harbour Tower, Colombo 03 (site HH-HQ)", "Kandy Clinic (site HH-KDY)", False),
        ("Harbour Tower, Colombo 03", "Galle Road Clinic, Colombo 04", False),
    ],
)
def test_sites_match_on_a_shared_code_or_one_name_inside_the_other(
    contract: str, record: str, same: bool
) -> None:
    assert sites_match(contract, record) is same


def test_a_placement_without_a_site_is_a_record_gap_not_a_doubt() -> None:
    out = check_sites([_contract("location", "Harbour Tower")], None, subject="c/location")
    assert out.result.outcome is CheckOutcome.INCONCLUSIVE
    assert "RECORD_INCOMPLETE" in (out.result.detail or "")


def test_a_different_site_fails_listing_both() -> None:
    out = check_sites(
        [_contract("location", "Kandy Clinic (site HH-KDY)")], "HH-HQ", subject="c/location"
    )
    assert out.result.outcome is CheckOutcome.FAIL
    assert "HH-KDY" in (out.result.detail or "") and "HH-HQ" in (out.result.detail or "")


def test_pay_agrees_when_amount_currency_and_period_agree() -> None:
    out = check_pay([_contract("pay", "690000 LKR per month")], "690000 LKR per month", subject="c")
    assert out.result.outcome is CheckOutcome.PASS
    other = check_pay(
        [_contract("pay", "690000 LKR per month")], "650000 LKR per month", subject="c"
    )
    assert other.result.outcome is CheckOutcome.FAIL


def test_a_placement_without_pay_is_a_record_gap() -> None:
    out = check_pay([_contract("pay", "690000 LKR per month")], None, subject="c/pay")
    assert out.result.outcome is CheckOutcome.INCONCLUSIVE
    assert "RECORD_INCOMPLETE" in (out.result.detail or "")
