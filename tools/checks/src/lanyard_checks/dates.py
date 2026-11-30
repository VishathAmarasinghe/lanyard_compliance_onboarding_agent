"""Dates: parsing by the issuing country's convention, expiry, issue age and order (PRD D16).

Parsing follows architecture section 11: a numeric date is read with the issuing country's
convention (day first in Sri Lanka and the UK). When the country is unknown and both numbers
could be a month, the date is `ambiguous`; the reader keeps it but caps its confidence, so the
item becomes uncertain instead of silently wrong.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from lanyard_contracts.documents import CheckResult

from lanyard_checks.results import failed, inconclusive, passed

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
MONTH_FIRST_COUNTRIES = frozenset({"US", "PH", "FM"})
_SEP = r"[\s./\-,]+"


class DateParseError(ValueError):
    """The text is not a date Lanyard can read."""


@dataclass(frozen=True)
class ParsedDate:
    value: date
    ambiguous: bool = False
    note: str | None = None


def _month(token: str) -> int | None:
    """'APR', 'April', 'Apr.', or a bilingual passport month 'APR/AVR' -> 4."""
    word = re.split(r"[/.]", token.strip().casefold())[0]
    return _MONTHS.get(word[:3]) if len(word) >= 3 else None


def _year(token: str, *, pivot_today: date) -> int:
    year = int(token)
    if len(token) == 2:
        # Two-digit years: the most recent year not more than 10 years in the future.
        century = pivot_today.year // 100 * 100
        year = century + year
        if year > pivot_today.year + 10:
            year -= 100
    return year


def _build(year: int, month: int, day: int, text: str) -> date:
    try:
        return date(year, month, day)
    except ValueError:
        raise DateParseError(f"not a calendar date: {text!r}") from None


def parse_date(text: str, *, country: str | None = None, today: date | None = None) -> ParsedDate:
    """Read a date written in any of the common forms.

    ISO (2026-11-30), numeric with the country's order (30/11/2026, 30.11.26), and dates with
    month names (30 Nov 2026, 30th November 2026, November 30, 2026, 30-NOV-2026, 17 APR/AVR 1991).
    """
    raw = text.strip()
    if not raw:
        raise DateParseError("empty date")
    now = today or date.today()
    cleaned = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", raw, flags=re.IGNORECASE)
    if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", cleaned):
        return ParsedDate(_build(int(m[1]), int(m[2]), int(m[3]), raw))
    if m := re.fullmatch(r"(\d{8})", cleaned):  # 20261130
        v = m[1]
        return ParsedDate(_build(int(v[:4]), int(v[4:6]), int(v[6:]), raw))
    if m := re.fullmatch(rf"(\d{{1,2}}){_SEP}([A-Za-z][A-Za-z./]+){_SEP}(\d{{2,4}})", cleaned):
        month = _month(m[2])
        if month is None:
            raise DateParseError(f"unknown month in {raw!r}")
        return ParsedDate(_build(_year(m[3], pivot_today=now), month, int(m[1]), raw))
    if m := re.fullmatch(rf"([A-Za-z][A-Za-z./]+){_SEP}(\d{{1,2}}){_SEP}(\d{{2,4}})", cleaned):
        month = _month(m[1])
        if month is None:
            raise DateParseError(f"unknown month in {raw!r}")
        return ParsedDate(_build(_year(m[3], pivot_today=now), month, int(m[2]), raw))
    if m := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})", cleaned):
        first, second = int(m[1]), int(m[2])
        year = _year(m[3], pivot_today=now)
        month_first = (country or "").upper() in MONTH_FIRST_COUNTRIES
        if first > 12 >= second:
            return ParsedDate(_build(year, second, first, raw))
        if second > 12 >= first:
            return ParsedDate(_build(year, first, second, raw))
        day, month = (second, first) if month_first else (first, second)
        value = _build(year, month, day, raw)
        if first != second and country is None:
            return ParsedDate(
                value,
                ambiguous=True,
                note=f"{raw!r} could be day-first or month-first; read as day-first.",
            )
        return ParsedDate(value)
    raise DateParseError(f"not a date Lanyard can read: {raw!r}")


# ------------------------------------------------------------------------------------- checks


def check_not_expired(
    expiry: date, *, on: date, subject: str, valid_until: date | None = None
) -> CheckResult:
    """`document_not_expired`: valid today and, when given, still valid on `valid_until`."""
    if expiry < on:
        return failed(
            "document_not_expired", subject, f"Expired on {expiry.isoformat()} (checked {on})."
        )
    if valid_until is not None and expiry < valid_until:
        return failed(
            "document_not_expired",
            subject,
            f"Expires on {expiry.isoformat()}, before {valid_until.isoformat()}.",
        )
    return passed("document_not_expired", subject, f"Valid until {expiry.isoformat()}.")


def check_issue_age(issued: date, *, on: date, max_age_days: int, subject: str) -> CheckResult:
    """`issue_age`: issued no more than `max_age_days` before `on`, and not in the future."""
    if issued > on:
        return failed("issue_age", subject, f"Issue date {issued.isoformat()} is in the future.")
    age = (on - issued).days
    if age > max_age_days:
        return failed(
            "issue_age",
            subject,
            f"Issued {issued.isoformat()}, {age} days ago; the limit is {max_age_days} days.",
        )
    return passed("issue_age", subject, f"Issued {age} days ago (limit {max_age_days}).")


def check_issue_date(
    issued: date, *, today: date, subject: str, start: date | None = None
) -> CheckResult:
    """`issue_date_plausible`: for a document whose rules set no age limit, the issue date is
    not in the future, and its age (today and on the start date) is stated so a person, or a
    policy clause the rule set lacks, can judge it."""
    if issued > today:
        return failed(
            "issue_date_plausible", subject, f"Issue date {issued.isoformat()} is in the future."
        )
    detail = f"Issued {issued.isoformat()}, {(today - issued).days} days ago"
    if start is not None and start >= issued:
        detail += f" and {(start - issued).days} days before the start on {start.isoformat()}"
    return passed(
        "issue_date_plausible",
        subject,
        detail + ". This case's rules set no age limit for this document.",
    )


def check_date_order(
    earlier: date,
    later: date,
    *,
    subject: str,
    labels: tuple[str, str] = ("issued", "expiry"),
    allow_same_day: bool = True,
) -> CheckResult:
    """`date_order`: the first date comes before the second (issued before expiry, signed
    before start)."""
    ok = earlier <= later if allow_same_day else earlier < later
    text = f"{labels[0]} {earlier.isoformat()}, {labels[1]} {later.isoformat()}"
    if ok:
        return passed("date_order", subject, f"In order: {text}.")
    return failed("date_order", subject, f"Out of order: {text}.")


def check_birth_date(
    birth: date, *, on: date, subject: str, min_age: int = 16, max_age: int = 100
) -> CheckResult:
    """`birth_date_plausible`: the holder is of working age."""
    age = on.year - birth.year - ((on.month, on.day) < (birth.month, birth.day))
    if birth > on or not min_age <= age <= max_age:
        return failed(
            "birth_date_plausible",
            subject,
            f"Birth date {birth.isoformat()} gives an age of {age}, outside {min_age}-{max_age}.",
        )
    return passed("birth_date_plausible", subject, f"Age {age}.")


def check_ambiguous(parsed: ParsedDate, *, subject: str) -> CheckResult | None:
    """`date_unambiguous`: an inconclusive result for an ambiguous date, else nothing."""
    if parsed.ambiguous:
        return inconclusive("date_unambiguous", subject, parsed.note or "Ambiguous date.")
    return None
