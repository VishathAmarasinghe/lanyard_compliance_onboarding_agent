"""MRZ check digits and NIC decoding: known-good vectors pass, altered ones fail (SPEC-11)."""

from __future__ import annotations

from datetime import date

import pytest
from lanyard_checks import (
    MrzFormatError,
    check_mrz,
    check_nic,
    check_nic_format,
    compare_with_visual,
    decode_nic,
    encode_nic,
    format_td1,
    format_td3,
    parse_mrz,
)
from lanyard_checks.mrz import check_digit
from lanyard_contracts.documents import CheckOutcome

TODAY = date(2026, 11, 27)

# ICAO Doc 9303 specimens (part 4, TD3; part 5, TD1).
ICAO_TD3 = [
    "P<UTOERIKSSON<<ANNA<MARIA<<<<<<<<<<<<<<<<<<<",
    "L898902C36UTO7408122F1204159ZE184226B<<<<<10",
]
ICAO_TD1 = [
    "I<UTOD231458907<<<<<<<<<<<<<<<",
    "7408122F1204159UTO<<<<<<<<<<<6",
    "ERIKSSON<<ANNA<MARIA<<<<<<<<<<",
]


def _alter(line: str, index: int, char: str) -> str:
    return line[:index] + char + line[index + 1 :]


# ------------------------------------------------------------------------------------- MRZ


@pytest.mark.parametrize(("field", "digit"), [("L898902C3", 6), ("740812", 2), ("120415", 9)])
def test_check_digits_match_the_icao_specimen(field: str, digit: int) -> None:
    assert check_digit(field) == digit


def test_the_icao_passport_specimen_passes_and_parses() -> None:
    result = check_mrz(ICAO_TD3, subject="doc/passport", today=TODAY)
    assert result.outcome is CheckOutcome.PASS
    assert result.check_id == "check:mrz_check_digits:doc/passport"
    data = parse_mrz(ICAO_TD3, today=TODAY)
    assert (data.surname, data.given_names) == ("ERIKSSON", "ANNA MARIA")
    assert data.document_number == "L898902C3"
    assert data.birth_date == date(1974, 8, 12)
    assert data.expiry_date == date(2012, 4, 15)
    assert (data.sex, data.nationality, data.issuing_country) == ("F", "UTO", "UTO")


def test_the_icao_identity_card_specimen_passes() -> None:
    data = parse_mrz(ICAO_TD1, today=TODAY)
    assert data.layout == "TD1" and data.valid
    assert data.document_number == "D23145890"
    assert check_mrz(ICAO_TD1, subject="s").outcome is CheckOutcome.PASS


@pytest.mark.parametrize(
    ("line", "index", "char", "field"),
    [
        (1, 0, "M", "document_number"),  # L898902C3 -> M898902C3
        (1, 15, "3", "date_of_birth"),  # 740812 -> 740832 is also not a date
        (1, 22, "3", "expiry_date"),
        (1, 30, "F", "personal_number"),
    ],
)
def test_an_altered_passport_zone_fails_naming_the_field(
    line: int, index: int, char: str, field: str
) -> None:
    altered = list(ICAO_TD3)
    altered[line] = _alter(altered[line], index, char)
    result = check_mrz(altered, subject="s", today=TODAY)
    assert result.outcome is CheckOutcome.FAIL
    assert result.detail is not None and field in result.detail


def test_an_altered_check_digit_fails() -> None:
    altered = [ICAO_TD3[0], _alter(ICAO_TD3[1], 43, "1")]
    assert check_mrz(altered, subject="s").outcome is CheckOutcome.FAIL


def test_a_truncated_zone_is_inconclusive_not_failed() -> None:
    result = check_mrz([ICAO_TD3[0], ICAO_TD3[1][:40]], subject="s")
    assert result.outcome is CheckOutcome.INCONCLUSIVE
    with pytest.raises(MrzFormatError):
        parse_mrz(["ONE LINE"])


def test_spaces_and_guillemets_from_a_reader_are_normalised() -> None:
    spaced = [ICAO_TD3[0].replace("<", "«"), " ".join(ICAO_TD3[1])]
    assert check_mrz(spaced, subject="s").outcome is CheckOutcome.PASS


def test_built_zones_are_valid_and_round_trip() -> None:
    line1, line2 = format_td3(
        issuing_country="IND",
        surname="Nair",
        given_names="Priya Suresh",
        document_number="Z1234567",
        nationality="IND",
        birth_date=date(1991, 4, 17),
        sex="F",
        expiry_date=date(2029, 6, 2),
    )
    assert len(line1) == len(line2) == 44
    data = parse_mrz([line1, line2], today=TODAY)
    assert data.valid and data.document_number == "Z1234567"
    assert data.given_names == "PRIYA SURESH"
    td1 = format_td1(
        document_code="IR",
        issuing_country="GBR",
        document_number="ZU1234567",
        birth_date=date(1991, 4, 17),
        sex="F",
        expiry_date=date(2024, 12, 31),
        nationality="IND",
        surname="Nair",
        given_names="Priya Suresh",
    )
    assert parse_mrz(list(td1), today=TODAY).valid


def test_the_printed_page_is_compared_with_the_zone() -> None:
    data = parse_mrz(ICAO_TD3, today=TODAY)
    ok = compare_with_visual(
        data,
        subject="s",
        document_number="L898902C3",
        surname="Eriksson",
        given_names="Anna María",
        date_of_birth=date(1974, 8, 12),
        sex="F",
    )
    assert ok.outcome is CheckOutcome.PASS
    bad = compare_with_visual(data, subject="s", date_of_birth=date(1974, 8, 13))
    assert bad.outcome is CheckOutcome.FAIL
    assert bad.detail is not None and "date of birth" in bad.detail
    assert compare_with_visual(data, subject="s").outcome is CheckOutcome.INCONCLUSIVE


# ------------------------------------------------------------------------------------- NIC


@pytest.mark.parametrize(
    ("number", "birth", "sex", "fmt"),
    [
        ("199701234567", date(1997, 1, 12), "M", "new"),  # Kasun (seed)
        ("199234501234", date(1992, 12, 10), "M", "new"),  # Nimal (seed)
        ("853400937V", date(1985, 12, 5), "M", "old"),
        ("198534000937", date(1985, 12, 5), "M", "new"),  # the same person, new format
        ("916081234V", date(1991, 4, 17), "F", "old"),  # day 108 + 500
        ("200006012345", date(2000, 2, 29), "M", "new"),  # leap day in a leap year
        ("199006112345", date(1990, 3, 1), "M", "new"),  # 1 March is day 61 every year
    ],
)
def test_known_good_nic_numbers_decode(number: str, birth: date, sex: str, fmt: str) -> None:
    info = decode_nic(number)
    assert (info.birth_date, info.sex, info.format) == (birth, sex, fmt)


def test_old_and_new_forms_of_one_number_agree() -> None:
    assert decode_nic("853400937v").new_number == "198534000937"


@pytest.mark.parametrize(
    "number",
    [
        "199737034567",  # day 370: no such day
        "199745034567",  # day 450: between the male and female ranges
        "199906012345",  # 29 February 1999
        "19970123456",  # eleven digits
        "85340093V",  # eight digits and V
        "853400937Z",  # wrong letter
    ],
)
def test_malformed_nic_numbers_fail(number: str) -> None:
    result = check_nic(number, subject="s").result
    assert result.outcome is CheckOutcome.FAIL
    assert check_nic_format(number, subject="s").outcome is CheckOutcome.FAIL


def test_a_nic_matching_its_card_passes() -> None:
    check = check_nic("199701234567", subject="s", date_of_birth=date(1997, 1, 12), sex="M")
    assert check.result.outcome is CheckOutcome.PASS


def test_an_altered_nic_number_fails_against_the_card() -> None:
    # One digit of the day changed: 012 -> 013 encodes 13 January.
    check = check_nic("199701334567", subject="s", date_of_birth=date(1997, 1, 12))
    assert check.result.outcome is CheckOutcome.FAIL
    assert check.result.detail is not None and "1997-01-13" in check.result.detail


def test_a_sex_mismatch_fails() -> None:
    check = check_nic("199701234567", subject="s", date_of_birth=date(1997, 1, 12), sex="F")
    assert check.result.outcome is CheckOutcome.FAIL


def test_with_no_birth_date_to_compare_the_check_is_inconclusive() -> None:
    assert check_nic("199701234567", subject="s").result.outcome is CheckOutcome.INCONCLUSIVE


def test_encoded_numbers_round_trip() -> None:
    number = encode_nic(date(1996, 9, 30), "F", 1234, 5)
    assert decode_nic(number).birth_date == date(1996, 9, 30)
    assert decode_nic(number).sex == "F"
    old = encode_nic(date(1985, 12, 5), "M", 93, 7, old=True)
    assert old == "853400937V"
