"""Format checks: NIC, passport number, UK share code, email and phone (PRD D16, R11-4).

Each returns a `CheckResult` whose detail says what was wrong, without repeating the value, so a
result can be shown or logged without leaking the number it checked.
"""

from __future__ import annotations

import re

from lanyard_contracts.documents import CheckResult

from lanyard_checks.nic import NicError, decode_nic
from lanyard_checks.results import failed, passed

# The contracts' EmailAddress pattern, so a value that passes here also validates there.
_EMAIL = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")

# Passport numbers by issuing country (ICAO 3-letter or ISO 2-letter codes); anything else gets
# the ICAO document-number rule: up to nine letters and digits.
_PASSPORTS: dict[str, re.Pattern[str]] = {
    "LK": re.compile(r"^[A-Z]\d{7}$"),
    "LKA": re.compile(r"^[A-Z]\d{7}$"),
    "IN": re.compile(r"^[A-Z]\d{7}$"),
    "IND": re.compile(r"^[A-Z]\d{7}$"),
    "GB": re.compile(r"^\d{9}$"),
    "GBR": re.compile(r"^\d{9}$"),
}
_PASSPORT_ANY = re.compile(r"^[A-Z0-9]{6,9}$")

_PHONES: dict[str, re.Pattern[str]] = {
    # Sri Lanka: +94 or 0, then nine digits (mobiles start with 7).
    "LK": re.compile(r"^(?:\+94|0094|0)[1-9]\d{8}$"),
    # UK: +44 or 0, then ten digits (mobiles start with 7).
    "GB": re.compile(r"^(?:\+44|0044|0)[1-9]\d{9}$"),
}


def compact(text: str) -> str:
    """Upper case with spaces, dashes and dots removed."""
    return re.sub(r"[\s\-.]", "", text).upper()


def check_nic_format(number: str, *, subject: str) -> CheckResult:
    """`nic_format`: old (nine digits and V or X) or new (twelve digits), with a real birth day."""
    try:
        info = decode_nic(number)
    except NicError as error:
        return failed("nic_format", subject, f"Invalid NIC number: {error}.")
    return passed("nic_format", subject, f"Valid {info.format}-format NIC number.")


def check_passport_number(number: str, *, subject: str, country: str | None = None) -> CheckResult:
    """`passport_number_format`: the issuing country's pattern, else the ICAO rule."""
    value = compact(number)
    pattern = _PASSPORTS.get((country or "").upper(), _PASSPORT_ANY)
    if pattern.match(value):
        return passed("passport_number_format", subject, "Passport number format is valid.")
    where = f" for {country.upper()}" if country else ""
    return failed(
        "passport_number_format", subject, f"Passport number does not match the format{where}."
    )


def normalise_share_code(code: str) -> str:
    return compact(code)


def check_share_code(code: str, *, subject: str) -> CheckResult:
    """`share_code_format`: nine letters and digits; right-to-work codes begin with W."""
    value = normalise_share_code(code)
    if not re.fullmatch(r"[A-Z0-9]{9}", value):
        return failed("share_code_format", subject, "A share code is nine letters and digits.")
    if not value.startswith("W"):
        return failed(
            "share_code_format",
            subject,
            "Right-to-work share codes begin with W; this looks like a code for another service.",
        )
    return passed("share_code_format", subject, "Right-to-work share code format is valid.")


def check_email(address: str, *, subject: str) -> CheckResult:
    """`email_format`: a bare address with a domain."""
    if _EMAIL.match(address.strip()) and len(address.strip()) <= 320:
        return passed("email_format", subject, "Email address format is valid.")
    return failed("email_format", subject, "Not a valid email address.")


def normalise_phone(number: str) -> str:
    return re.sub(r"[\s\-().]", "", number)


def check_phone(number: str, *, subject: str, country: str | None = None) -> CheckResult:
    """`phone_format`: a Sri Lankan or UK number; with no country, either is accepted."""
    value = normalise_phone(number)
    countries = [country.upper()] if country and country.upper() in _PHONES else list(_PHONES)
    for code in countries:
        if _PHONES[code].match(value):
            return passed("phone_format", subject, f"Valid {code} phone number.")
    return failed(
        "phone_format", subject, f"Not a valid phone number for {' or '.join(countries)}."
    )
