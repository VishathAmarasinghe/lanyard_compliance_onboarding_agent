"""Validate roster rows one by one (SPEC-19 R19-2, the PRD's Act 3 edge cases).

Pure functions over cell text, so every mess in the Act 3 roster is a unit test:

- Header names are matched loosely (`Start Date`, `start_date`, `NIC / Passport`).
- A cell that starts with `=`, `+`, `-` or `@` could run as a formula in a spreadsheet. It is kept
  as plain text and the row is flagged `FORMULA_IN_CELL` (OWASP CSV injection). A phone number
  such as `+94 72 419 1024` is not a formula: a sign followed only by digits and phone
  punctuation is a number, which no spreadsheet runs.
- Dates in mixed formats are read by the client country's convention (day first in Sri Lanka and
  the UK). A numeric date whose parts could be read more than one way even under that convention
  (a two-digit year among two-digit parts, or year-first with slashes) flags the row
  `AMBIGUOUS_DATE`, as does a date that cannot be read at all.
- A missing email flags `MISSING_EMAIL`; an identity number that is neither a valid Sri Lankan
  NIC nor a passport-shaped number flags `INVALID_NIC`.
- A row without a name, or with nothing but blanks, cannot become a person: it is `invalid`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from lanyard_checks.nic import NicError, decode_nic, normalise_nic

FORMULA_IN_CELL = "FORMULA_IN_CELL"
AMBIGUOUS_DATE = "AMBIGUOUS_DATE"
MISSING_EMAIL = "MISSING_EMAIL"
INVALID_NIC = "INVALID_NIC"
INVALID_EMAIL = "INVALID_EMAIL"
MISSING_START_DATE = "MISSING_START_DATE"

FLAG_TEXT = {
    FORMULA_IN_CELL: "A cell starts like a spreadsheet formula; it was kept as plain text and "
    "never run. Check the row's values.",
    AMBIGUOUS_DATE: "The start date could be read more than one way, or not at all; confirm it.",
    MISSING_EMAIL: "The row has no email address, so the candidate cannot be asked for documents.",
    INVALID_NIC: "The identity number is not a valid NIC or passport number.",
    INVALID_EMAIL: "The email address is not valid.",
    MISSING_START_DATE: "The row has no start date.",
}

FIELDS = ("name", "email", "phone", "role", "start_date", "identity", "contract_type")

_ALIASES = {
    "name": ("name", "fullname", "candidate", "contractor", "candidatename"),
    "email": ("email", "emailaddress", "mail"),
    "phone": ("phone", "mobile", "phonenumber", "telephone"),
    "role": ("role", "position", "jobtitle", "title"),
    "start_date": ("startdate", "start", "startson", "commencement"),
    "identity": ("nicpassport", "nic", "passport", "idnumber", "identity", "nicorpassport"),
    "contract_type": ("contracttype", "contract", "engagement"),
}

_FORMULA_START = ("=", "+", "-", "@")
_NUMBER_LIKE = re.compile(r"^[+-][0-9][0-9 ().\-]*$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PASSPORT = re.compile(r"^[A-Z][A-Z0-9]{5,8}$")
_MONTHS = {
    m: i
    for i, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for m in names
}
_CONTRACTS = {
    "contractor": "contractor",
    "contract": "contractor",
    "fixedterm": "fixed_term",
    "fixed": "fixed_term",
    "permanent": "permanent",
    "perm": "permanent",
}


@dataclass
class RosterRow:
    """One data row as read and checked; `row_number` counts data rows from 1."""

    row_number: int
    name: str = ""
    email: str = ""
    phone: str = ""
    role: str = ""
    start_date: date | None = None
    identity: str = ""
    identity_kind: str | None = None  # "nic" or "passport"
    contract_type: str | None = None
    flags: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def invalid(self) -> bool:
        return bool(self.errors)

    def flag(self, code: str) -> None:
        if code not in self.flags:
            self.flags.append(code)


class HeaderError(ValueError):
    """The roster's header does not name the columns a person needs."""


def _key(header: str) -> str:
    return re.sub(r"[^a-z]", "", header.lower())


def map_header(header: Sequence[str]) -> dict[str, int]:
    """Column index of each known field; raises `HeaderError` without a name column."""
    found: dict[str, int] = {}
    for index, title in enumerate(header):
        key = _key(title)
        for name, aliases in _ALIASES.items():
            if name not in found and key in aliases:
                found[name] = index
    if "name" not in found:
        raise HeaderError("the roster has no name column")
    return found


def is_formula(cell: str) -> bool:
    """A cell a spreadsheet could run: starts with = + - @, unless it is just a signed number."""
    if not cell or not cell.startswith(_FORMULA_START):
        return False
    return not _NUMBER_LIKE.match(cell)


def _year(text: str) -> int | None:
    if len(text) == 4 and text.isdigit():
        return int(text)
    if len(text) == 2 and text.isdigit():
        return 2000 + int(text)
    return None


def parse_date(text: str, *, day_first: bool = True) -> tuple[date | None, bool]:
    """(date, ambiguous). `ambiguous` is True when the text cannot be read one way only."""
    value = text.strip()
    if not value:
        return None, False
    # ISO first: 2026-12-01 (also 2026-12-01T00:00:00 from a spreadsheet).
    iso = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ].*)?$", value)
    if iso:
        try:
            return date(int(iso[1]), int(iso[2]), int(iso[3])), False
        except ValueError:
            return None, True
    # A month name anywhere: 1 Dec 2026, Dec 1, 2026, 1-Dec-26.
    words = re.findall(r"[A-Za-z]+|\d+", value)
    names = [w for w in words if w.isalpha()]
    numbers = [w for w in words if w.isdigit()]
    if len(names) == 1 and names[0].lower() in _MONTHS and len(numbers) == 2:
        month = _MONTHS[names[0].lower()]
        first, second = numbers
        if len(first) == 4:
            year, day = int(first), int(second)
        else:
            day, year_ = int(first), _year(second)
            if year_ is None:
                return None, True
            year = year_
        try:
            return date(year, month, day), False
        except ValueError:
            return None, True
    # Numeric with separators: 01/12/2026, 01.12.2026, 1-12-26.
    parts = re.split(r"[/.\-\s]+", value)
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        a, b, c = parts
        if len(a) == 4:
            # Year first with slashes or dots is not ISO: month and day could be either way.
            try:
                found = date(int(a), int(b), int(c))
            except ValueError:
                return None, True
            return found, int(b) <= 12 and int(c) <= 12 and b != c
        numeric_year = _year(c)
        if numeric_year is None:
            return None, True
        ambiguous = len(c) == 2 and int(a) <= 31 and int(b) <= 31 and len(a) == 2
        day, month = (int(a), int(b)) if day_first else (int(b), int(a))
        try:
            return date(numeric_year, month, day), ambiguous
        except ValueError:
            return None, True
    try:
        return datetime.strptime(value, "%d %B %Y").date(), False
    except ValueError:
        return None, True


def check_identity(text: str) -> tuple[str, str | None, bool]:
    """(normalised number, kind, valid). Kind is `nic` or `passport`; empty text is valid."""
    if not text:
        return "", None, True
    number = normalise_nic(text)
    if re.fullmatch(r"\d{12}|\d{9}[VX]", number):
        try:
            return decode_nic(number).number, "nic", True
        except NicError:
            return number, "nic", False
    if _PASSPORT.fullmatch(number):
        return number, "passport", True
    return number, None, False


def read_row(
    row_number: int, cells: Sequence[str], columns: dict[str, int], *, day_first: bool = True
) -> RosterRow:
    """Check one data row. Formula cells are kept as text and flag the row."""

    def cell(name: str) -> str:
        index = columns.get(name)
        if index is None or index >= len(cells):
            return ""
        return cells[index].strip()

    row = RosterRow(row_number=row_number)
    if any(is_formula(c.strip()) for c in cells):
        row.flag(FORMULA_IN_CELL)
    row.name = re.sub(r"\s+", " ", cell("name"))
    if not row.name or is_formula(row.name):
        row.errors.append("The row has no name, so it cannot become a case.")
        return row
    if not any(cell(f) for f in FIELDS if f != "name"):
        row.errors.append("The row has a name but nothing else to check.")
        return row

    email = cell("email")
    if not email:
        row.flag(MISSING_EMAIL)
    elif not _EMAIL.match(email) or is_formula(email):
        row.flag(INVALID_EMAIL)
    else:
        row.email = email.lower()
    row.phone = cell("phone")
    row.role = cell("role")

    start, ambiguous = parse_date(cell("start_date"), day_first=day_first)
    if not cell("start_date"):
        row.flag(MISSING_START_DATE)
    elif start is None or ambiguous:
        row.flag(AMBIGUOUS_DATE)
    row.start_date = start

    number, kind, valid = check_identity(cell("identity"))
    row.identity, row.identity_kind = number, kind
    if not valid:
        row.flag(INVALID_NIC)

    raw_contract = _key(cell("contract_type"))
    row.contract_type = _CONTRACTS.get(raw_contract)
    return row


def dedupe_key_email_name(row: RosterRow) -> tuple[str, str] | None:
    if not row.email:
        return None
    return row.email.lower(), re.sub(r"\s+", " ", row.name.lower()).strip()
