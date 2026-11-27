"""Sri Lankan national identity card numbers: both formats, and the birth date and sex they encode.

- Old format: nine digits and a letter, `YYDDDSSSC` + `V` or `X` (for example `853400937V`).
  The year is 19YY.
- New format (from 2016): twelve digits, `YYYYDDDSSSSC` (for example `198534000937`). An old
  number becomes a new one by writing the full year and a 0 before the serial number.

`DDD` is the day of the year the holder was born, counted as if every year had 29 February
(so 1 March is always day 61). Women's numbers add 500 to the day. The final digit is a check
digit whose algorithm the Department for Registration of Persons does not publish, so it is not
verified here; the encoded birth date and sex, matched against the card and other documents, are
the check that proves the number was read rather than guessed (PRD D16).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from lanyard_contracts.documents import CheckResult

from lanyard_checks.results import failed, inconclusive, passed

_OLD = re.compile(r"^(\d{2})(\d{3})(\d{3})(\d)([VX])$")
_NEW = re.compile(r"^(\d{4})(\d{3})(\d{4})(\d)$")
# Day counts in a leap year: the NIC calendar always has 29 February.
_MONTH_DAYS = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
_FEMALE_OFFSET = 500


class NicError(ValueError):
    """The text is not a valid NIC number."""


@dataclass(frozen=True)
class NicInfo:
    """What a NIC number encodes."""

    number: str  # as normalised: upper case, no spaces
    format: str  # "old" or "new"
    birth_date: date
    sex: str  # "M" or "F"
    new_number: str  # the twelve-digit form


def normalise_nic(text: str) -> str:
    return re.sub(r"[\s-]", "", text).upper()


def _birth_date(year: int, day_number: int) -> date:
    day = day_number
    for month, length in enumerate(_MONTH_DAYS, start=1):
        if day <= length:
            try:
                return date(year, month, day)
            except ValueError:
                raise NicError(
                    f"day {day_number} is 29 February, but {year} is not a leap year"
                ) from None
        day -= length
    raise NicError(f"day {day_number} is past the end of the year")


def decode_nic(text: str) -> NicInfo:
    """Decode a NIC number, or raise `NicError` saying why it is invalid."""
    number = normalise_nic(text)
    if match := _OLD.match(number):
        yy, ddd, serial, check, _letter = match.groups()
        year, fmt = 1900 + int(yy), "old"
        new_number = f"{year}{ddd}0{serial}{check}"
    elif match := _NEW.match(number):
        yyyy, ddd, _serial, _check = match.groups()
        year, fmt = int(yyyy), "new"
        new_number = number
    else:
        raise NicError("not nine digits and V or X, nor twelve digits")
    day_number = int(ddd)
    sex = "M"
    if day_number > _FEMALE_OFFSET:
        day_number -= _FEMALE_OFFSET
        sex = "F"
    if not 1 <= day_number <= 366:
        raise NicError(f"day number {ddd} is not a day of the year")
    return NicInfo(
        number=number,
        format=fmt,
        birth_date=_birth_date(year, day_number),
        sex=sex,
        new_number=new_number,
    )


@dataclass(frozen=True)
class NicCheck:
    result: CheckResult
    info: NicInfo | None


def check_nic(
    number: str,
    *,
    subject: str,
    date_of_birth: date | None = None,
    sex: str | None = None,
) -> NicCheck:
    """`nic_birth_date`: the number is well formed and encodes the stated birth date and sex.

    Fails on a malformed number or on any disagreement. With no birth date to compare against
    it is inconclusive: a well-formed number alone proves nothing (use `check_nic_format`).
    """
    try:
        info = decode_nic(number)
    except NicError as error:
        return NicCheck(failed("nic_birth_date", subject, f"Invalid NIC number: {error}."), None)
    differences: list[str] = []
    if date_of_birth is not None and date_of_birth != info.birth_date:
        differences.append(
            f"the number encodes birth date {info.birth_date.isoformat()}, "
            f"the document says {date_of_birth.isoformat()}"
        )
    if sex is not None and sex.upper()[:1] in {"M", "F"} and sex.upper()[:1] != info.sex:
        differences.append(f"the number encodes sex {info.sex}, the document says {sex.upper()}")
    if differences:
        return NicCheck(failed("nic_birth_date", subject, "; ".join(differences) + "."), info)
    if date_of_birth is None:
        return NicCheck(
            inconclusive(
                "nic_birth_date",
                subject,
                f"Well-formed {info.format}-format number; no birth date to compare.",
            ),
            info,
        )
    return NicCheck(
        passed(
            "nic_birth_date",
            subject,
            f"Well-formed {info.format}-format number; encoded birth date and sex match.",
        ),
        info,
    )


def encode_nic(birth_date: date, sex: str, serial: int, check: int, *, old: bool = False) -> str:
    """Build a NIC number (for the sample generator and the tests)."""
    day = sum(_MONTH_DAYS[: birth_date.month - 1]) + birth_date.day
    if sex.upper().startswith("F"):
        day += _FEMALE_OFFSET
    if old:
        if not 1900 <= birth_date.year <= 1999 or serial > 999:
            raise ValueError("old-format numbers cover 1900-1999 and three-digit serials")
        return f"{birth_date.year % 100:02d}{day:03d}{serial:03d}{check}V"
    return f"{birth_date.year}{day:03d}{serial:04d}{check}"
