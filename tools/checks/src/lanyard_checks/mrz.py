"""Machine-readable zones (ICAO Doc 9303): check digits, parsing, and comparison with the page.

Two layouts are supported:

- TD3, passports: two lines of 44 characters.
- TD1, identity cards and the UK biometric residence permit: three lines of 30 characters.

A check digit is the sum of each character's value times the repeating weights 7, 3, 1, modulo
10, where digits count as themselves, A to Z as 10 to 35, and the filler `<` as 0. A valid MRZ
proves the lines were read, not guessed; it says nothing about whether the document is genuine.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from lanyard_contracts.documents import CheckResult

from lanyard_checks.names import normalise_name
from lanyard_checks.results import failed, inconclusive, passed

_WEIGHTS = (7, 3, 1)
_ALLOWED = re.compile(r"^[A-Z0-9<]+$")
TD3_LENGTH = 44
TD1_LENGTH = 30


class MrzFormatError(ValueError):
    """The lines are not a well-formed TD3 or TD1 zone (wrong length or characters)."""


def char_value(char: str) -> int:
    if char.isdigit():
        return int(char)
    if "A" <= char <= "Z":
        return ord(char) - ord("A") + 10
    if char == "<":
        return 0
    raise MrzFormatError(f"character {char!r} is not allowed in an MRZ")


def check_digit(field: str) -> int:
    """The ICAO 9303 check digit of a field."""
    return sum(char_value(c) * _WEIGHTS[i % 3] for i, c in enumerate(field)) % 10


def normalise_line(line: str) -> str:
    """Upper case, no spaces; the guillemet some readers return for `<` becomes `<`."""
    return re.sub(r"\s+", "", line).upper().replace("\u00ab", "<").replace("\u2039", "<")


@dataclass(frozen=True)
class DigitCheck:
    """One check digit: which field it protects, and whether it holds."""

    field: str
    expected: int
    found: str

    @property
    def valid(self) -> bool:
        return self.found == str(self.expected)


@dataclass(frozen=True)
class MrzData:
    """What the zone says, plus every check digit."""

    layout: str  # "TD3" or "TD1"
    document_code: str
    issuing_country: str
    surname: str
    given_names: str
    document_number: str
    nationality: str
    birth_date: date | None
    sex: str | None
    expiry_date: date | None
    optional_data: str
    digits: tuple[DigitCheck, ...]

    @property
    def valid(self) -> bool:
        return all(d.valid for d in self.digits)

    @property
    def failed_fields(self) -> list[str]:
        return [d.field for d in self.digits if not d.valid]


def _digit(field_name: str, value: str, found: str) -> DigitCheck:
    return DigitCheck(field=field_name, expected=check_digit(value), found=found)


def _yymmdd(value: str, *, future: bool, today: date | None) -> date | None:
    """A YYMMDD date. Birth dates are in the past; expiry dates take the nearest century ahead."""
    if not re.fullmatch(r"\d{6}", value):
        return None
    yy, mm, dd = int(value[:2]), int(value[2:4]), int(value[4:])
    now = today or date.today()
    century = now.year // 100 * 100
    year = century + yy
    if future:
        if year < now.year - 50:
            year += 100
    elif year > now.year:
        year -= 100
    try:
        return date(year, mm, dd)
    except ValueError:
        return None


def _names(zone: str) -> tuple[str, str]:
    surname, _, given = zone.partition("<<")
    return (
        surname.replace("<", " ").strip(),
        re.sub(r"\s+", " ", given.replace("<", " ")).strip(),
    )


def _sex(char: str) -> str | None:
    return {"M": "M", "F": "F", "X": "X", "<": "X"}.get(char)


def _validate(lines: list[str], length: int) -> None:
    for number, line in enumerate(lines, start=1):
        if len(line) != length:
            raise MrzFormatError(f"line {number} has {len(line)} characters, expected {length}")
        if not _ALLOWED.match(line):
            raise MrzFormatError(f"line {number} holds characters an MRZ cannot have")


def parse_td3(line1: str, line2: str, *, today: date | None = None) -> MrzData:
    """A passport zone: two lines of 44 characters."""
    l1, l2 = normalise_line(line1), normalise_line(line2)
    _validate([l1, l2], TD3_LENGTH)
    if not l1.startswith("P"):
        raise MrzFormatError("a passport zone starts with 'P'")
    surname, given = _names(l1[5:])
    number, dob, expiry, personal = l2[0:9], l2[13:19], l2[21:27], l2[28:42]
    digits = [
        _digit("document_number", number, l2[9]),
        _digit("date_of_birth", dob, l2[19]),
        _digit("expiry_date", expiry, l2[27]),
    ]
    # An empty personal-number field may carry `<` or 0 as its check digit (Doc 9303 part 4).
    if personal.strip("<") or l2[42] not in {"<", "0"}:
        digits.append(_digit("personal_number", personal, l2[42]))
    composite = l2[0:10] + l2[13:20] + l2[21:43]
    digits.append(_digit("composite", composite, l2[43]))
    return MrzData(
        layout="TD3",
        document_code=l1[0:2].rstrip("<"),
        issuing_country=l1[2:5].replace("<", ""),
        surname=surname,
        given_names=given,
        document_number=number.rstrip("<"),
        nationality=l2[10:13].replace("<", ""),
        birth_date=_yymmdd(dob, future=False, today=today),
        sex=_sex(l2[20]),
        expiry_date=_yymmdd(expiry, future=True, today=today),
        optional_data=personal.rstrip("<"),
        digits=tuple(digits),
    )


def parse_td1(line1: str, line2: str, line3: str, *, today: date | None = None) -> MrzData:
    """An identity card or residence permit zone: three lines of 30 characters."""
    l1, l2, l3 = normalise_line(line1), normalise_line(line2), normalise_line(line3)
    _validate([l1, l2, l3], TD1_LENGTH)
    number, dob, expiry = l1[5:14], l2[0:6], l2[8:14]
    digits = [
        _digit("document_number", number, l1[14]),
        _digit("date_of_birth", dob, l2[6]),
        _digit("expiry_date", expiry, l2[14]),
    ]
    composite = l1[5:30] + l2[0:7] + l2[8:15] + l2[18:29]
    digits.append(_digit("composite", composite, l2[29]))
    surname, given = _names(l3)
    return MrzData(
        layout="TD1",
        document_code=l1[0:2].rstrip("<"),
        issuing_country=l1[2:5].replace("<", ""),
        surname=surname,
        given_names=given,
        document_number=number.rstrip("<"),
        nationality=l2[15:18].replace("<", ""),
        birth_date=_yymmdd(dob, future=False, today=today),
        sex=_sex(l2[7]),
        expiry_date=_yymmdd(expiry, future=True, today=today),
        optional_data=(l1[15:30] + l2[18:29]).replace("<", ""),
        digits=tuple(digits),
    )


def parse_mrz(lines: list[str], *, today: date | None = None) -> MrzData:
    """Parse two TD3 lines or three TD1 lines."""
    clean = [normalise_line(line) for line in lines if line.strip()]
    if len(clean) == 2:
        return parse_td3(clean[0], clean[1], today=today)
    if len(clean) == 3:
        return parse_td1(clean[0], clean[1], clean[2], today=today)
    raise MrzFormatError(f"an MRZ has two or three lines, not {len(clean)}")


# ------------------------------------------------------------------------------------- checks


def check_mrz(lines: list[str], *, subject: str, today: date | None = None) -> CheckResult:
    """`mrz_check_digits`: pass when every check digit holds; fail names the fields that do not.

    A zone that cannot be parsed at all (wrong length or characters) is inconclusive: the read
    may be incomplete, so it caps confidence but is not proof of tampering.
    """
    try:
        data = parse_mrz(lines, today=today)
    except MrzFormatError as error:
        return inconclusive("mrz_check_digits", subject, f"MRZ could not be parsed: {error}")
    if data.valid:
        return passed(
            "mrz_check_digits",
            subject,
            f"All {len(data.digits)} {data.layout} check digits are valid.",
        )
    return failed(
        "mrz_check_digits",
        subject,
        "Check digit wrong for: " + ", ".join(data.failed_fields) + ".",
    )


def _letters(text: str) -> str:
    return re.sub(r"[^a-z]", "", normalise_name(text).replace(" ", ""))


def compare_with_visual(
    data: MrzData,
    *,
    subject: str,
    document_number: str | None = None,
    surname: str | None = None,
    given_names: str | None = None,
    date_of_birth: date | None = None,
    expiry_date: date | None = None,
    sex: str | None = None,
) -> CheckResult:
    """`mrz_matches_visual`: the values printed on the page agree with the zone.

    Names are compared on letters only, because the zone drops accents, hyphens and spaces and
    may truncate long names, so a visual name that starts with the zone's name passes.
    """
    differences: list[str] = []
    compared = 0
    if document_number is not None:
        compared += 1
        if re.sub(r"[\s<]", "", document_number.upper()) != data.document_number:
            differences.append("document number")
    if surname is not None:
        compared += 1
        if not _letters(surname).startswith(_letters(data.surname)) or not data.surname:
            differences.append("surname")
    if given_names is not None:
        compared += 1
        zone = _letters(data.given_names)
        if not zone or not _letters(given_names).startswith(zone):
            differences.append("given names")
    if date_of_birth is not None:
        compared += 1
        if data.birth_date != date_of_birth:
            differences.append("date of birth")
    if expiry_date is not None:
        compared += 1
        if data.expiry_date != expiry_date:
            differences.append("expiry date")
    if sex is not None:
        compared += 1
        if data.sex != sex.upper()[:1]:
            differences.append("sex")
    if compared == 0:
        return inconclusive("mrz_matches_visual", subject, "No printed values to compare.")
    if differences:
        return failed(
            "mrz_matches_visual",
            subject,
            "The printed page and the MRZ disagree on: " + ", ".join(differences) + ".",
        )
    return passed("mrz_matches_visual", subject, f"{compared} printed values agree with the MRZ.")


# ---------------------------------------------------------------------------------- builders


def _field(value: str, width: int) -> str:
    text = re.sub(r"[^A-Z0-9<]", "<", value.upper().replace(" ", "<"))
    if len(text) > width:
        raise ValueError(f"{value!r} does not fit {width} characters")
    return text.ljust(width, "<")


def _name_zone(surname: str, given_names: str, width: int) -> str:
    zone = surname.upper().replace(" ", "<") + "<<" + given_names.upper().replace(" ", "<")
    return _field(zone[:width], width)


def format_td3(
    *,
    issuing_country: str,
    surname: str,
    given_names: str,
    document_number: str,
    nationality: str,
    birth_date: date,
    sex: str,
    expiry_date: date,
    personal_number: str = "",
    document_code: str = "P",
) -> tuple[str, str]:
    """Build a valid passport zone (used by the sample generator and the tests)."""
    line1 = _field(document_code, 2) + _field(issuing_country, 3)
    line1 += _name_zone(surname, given_names, TD3_LENGTH - 5)
    number = _field(document_number, 9)
    dob = birth_date.strftime("%y%m%d")
    expiry = expiry_date.strftime("%y%m%d")
    personal = _field(personal_number, 14)
    personal_digit = str(check_digit(personal)) if personal_number else "<"
    head = number + str(check_digit(number)) + _field(nationality, 3)
    head += dob + str(check_digit(dob)) + _field(sex, 1)
    head += expiry + str(check_digit(expiry)) + personal + personal_digit
    composite = head[0:10] + head[13:20] + head[21:43]
    return line1, head + str(check_digit(composite))


def format_td1(
    *,
    document_code: str,
    issuing_country: str,
    document_number: str,
    birth_date: date,
    sex: str,
    expiry_date: date,
    nationality: str,
    surname: str,
    given_names: str,
    optional1: str = "",
    optional2: str = "",
) -> tuple[str, str, str]:
    """Build a valid identity-card zone (used by the sample generator and the tests)."""
    number = _field(document_number, 9)
    line1 = _field(document_code, 2) + _field(issuing_country, 3)
    line1 += number + str(check_digit(number)) + _field(optional1, 15)
    dob = birth_date.strftime("%y%m%d")
    expiry = expiry_date.strftime("%y%m%d")
    line2 = dob + str(check_digit(dob)) + _field(sex, 1)
    line2 += expiry + str(check_digit(expiry)) + _field(nationality, 3) + _field(optional2, 11)
    composite = line1[5:30] + line2[0:7] + line2[8:15] + line2[18:29]
    line2 += str(check_digit(composite))
    return line1, line2, _name_zone(surname, given_names, TD1_LENGTH)
