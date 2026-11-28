"""Value normalisation for comparing extracted fields with the truth (RapidFuzz, dates).

A field is compared by its kind: names fuzzily (order and spacing vary), identity numbers
exactly after removing separators, dates as dates whatever their format, booleans exactly. A
bank account number is stored masked (`********6677`), so only its last four digits compare.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from typing import Any

from rapidfuzz import fuzz

NAME_FIELDS = frozenset(
    {
        "full_name",
        "surname",
        "given_names",
        "candidate_name",
        "holder_name",
        "account_holder",
        "signatory_name",
        "name",
        "client_name",
        "university",
    }
)
NUMBER_FIELDS = frozenset(
    {
        "nic_number",
        "passport_number",
        "brp_number",
        "certificate_number",
        "share_code",
        "account_number",
        "identity_number",
        "reference_number",
        "phone",
    }
)
NAME_THRESHOLD = 90.0
TEXT_THRESHOLD = 85.0

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%d-%m-%Y",
    "%d %B %Y",
    "%d %b %Y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%d.%m.%y",
    "%Y/%m/%d",
    "%d %b %y",
)
_DATE_IN_TEXT = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}|\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|"
    r"\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?\s+\d{2,4}|[A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})\b"
)


def text(value: Any) -> str:
    """Upper-case, accents removed, punctuation to spaces, spaces collapsed."""
    raw = unicodedata.normalize("NFKD", str(value))
    raw = "".join(c for c in raw if not unicodedata.combining(c))
    raw = re.sub(r"[^0-9A-Za-z]+", " ", raw)
    return re.sub(r"\s+", " ", raw).strip().upper()


def compact(value: Any) -> str:
    return re.sub(r"[^0-9A-Za-z*]", "", str(value)).upper()


def parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    raw = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", str(value).strip(), flags=re.IGNORECASE)
    raw = raw.replace(".", " ").strip() if re.fullmatch(r"\d{1,2} [A-Za-z]+\. \d{4}", raw) else raw
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def dates_in(text_value: str) -> list[date]:
    found: list[date] = []
    for match in _DATE_IN_TEXT.finditer(text_value):
        parsed = parse_date(match.group(0))
        if parsed is not None:
            found.append(parsed)
    return found


def is_date_field(name: str) -> bool:
    return name.endswith("_date") or name in {"date_of_birth", "checked_on"}


def matches(name: str, expected: Any, actual: Any) -> bool:
    """Whether an extracted value is the expected one, by the field's kind."""
    if expected is None:
        return actual in (None, "")
    if actual is None or actual == "":
        return False
    if isinstance(expected, bool):
        return isinstance(actual, bool) and actual == expected
    if is_date_field(name):
        return parse_date(actual) == parse_date(expected)
    if name == "account_number":
        want, got = compact(expected), compact(actual)
        if "*" in got:
            return got.lstrip("*")[-4:] == want[-4:]
        return got == want
    if name in NUMBER_FIELDS:
        return compact(expected) == compact(actual)
    if name in NAME_FIELDS:
        return fuzz.token_sort_ratio(text(expected), text(actual)) >= NAME_THRESHOLD
    if isinstance(expected, int | float):
        try:
            return float(actual) == float(expected)
        except (TypeError, ValueError):
            return False
    return fuzz.token_set_ratio(text(expected), text(actual)) >= TEXT_THRESHOLD


def _part_in(part: Any, quote: str) -> bool:
    if isinstance(part, bool):
        return True
    if isinstance(part, int | float) or re.fullmatch(r"[\d.,\s]+", str(part)):
        digits = re.sub(r"\D", "", str(part).split(".")[0] if "." in str(part) else str(part))
        return bool(digits) and digits in re.sub(r"\D", "", quote)
    return fuzz.partial_ratio(text(part), text(quote)) >= TEXT_THRESHOLD


def supports(name: str, value: Any, quote: str) -> bool:
    """Whether a quote supports a value: the value (or its date) appears in the quoted text."""
    if not quote.strip():
        return False
    if isinstance(value, bool):
        return True  # a signature or a "signed" line; the quote's presence is the evidence
    if isinstance(value, dict | list | tuple):
        # A structured value (pay: amount, period, currency): every part must be in the quote.
        parts = list(value.values()) if isinstance(value, dict) else list(value)
        parts = [p for p in parts if p not in (None, "")]
        return bool(parts) and all(_part_in(p, quote) for p in parts)
    if is_date_field(name):
        wanted = parse_date(value)
        return wanted is not None and wanted in dates_in(quote)
    if name == "account_number":
        digits = re.sub(r"\D", "", str(value))
        return bool(digits) and digits[-4:] in re.sub(r"\D", "", quote)
    if name in NUMBER_FIELDS:
        return compact(value) in compact(quote)
    return fuzz.partial_ratio(text(value), text(quote)) >= TEXT_THRESHOLD


def quote_in_page(quote: str, page_text: str) -> bool:
    """Whether a quote appears in a page's text layer (spacing and case may differ)."""
    q, p = text(quote), text(page_text)
    if not q:
        return False
    return q in p or fuzz.partial_ratio(q, p) >= 92.0


__all__ = [
    "compact",
    "dates_in",
    "is_date_field",
    "matches",
    "parse_date",
    "quote_in_page",
    "supports",
    "text",
]
