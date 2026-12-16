"""Periods written in a policy, as days: a fixed table, never the model's arithmetic.

A drafted `max_age_days` or `pending_allowed_until_day` is accepted only when the number is one
of the periods found in the text it cites, either written in days ("90 days", "day 14") or
converted here: weeks are 7 days, years 365, and months by the table below ("3 months" → 90,
"6 months" → 183, as the agency's rule sets already use). Working or business days are not
calendar days and are never converted. A period with no entry in the table is not converted:
the reviewer sets it by hand.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MONTH_DAYS: dict[int, int] = {
    1: 30,
    2: 60,
    3: 90,
    4: 120,
    5: 150,
    6: 183,
    9: 274,
    12: 365,
    18: 548,
    24: 730,
    36: 1095,
}
"""Months to days. 6 months is 183 (half of 365, rounded up), as Orbit's police clearance."""

WORDS: dict[str, int] = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fourteen": 14,
    "fifteen": 15,
    "eighteen": 18,
    "twenty": 20,
    "twenty-one": 21,
    "twenty-four": 24,
    "twenty-eight": 28,
    "thirty": 30,
    "thirty-six": 36,
    "forty-five": 45,
    "sixty": 60,
    "ninety": 90,
}

_NUMBER = r"(?P<n>\d{1,4}|" + "|".join(sorted(map(re.escape, WORDS), key=len, reverse=True)) + ")"
_PERIOD = re.compile(
    _NUMBER
    + r"(?:\s*\(\d{1,4}\))?[\s-]+(?P<kind>(?:calendar|working|business)[\s-]+)?"
    + r"(?P<unit>days?|weeks?|months?|years?)\b",
    re.IGNORECASE,
)
_DAY_N = re.compile(r"\bday\s+(?P<n>\d{1,3})\b", re.IGNORECASE)


@dataclass(frozen=True)
class Period:
    """A period found in policy text, with its length in days when it has one."""

    phrase: str
    days: int | None
    """None for working days and months with no entry in the table."""


def _count(raw: str) -> int:
    return int(raw) if raw.isdigit() else WORDS[raw.lower()]


def periods_in(text: str) -> list[Period]:
    """Every period in `text`, in order: "within 3 months", "90 days", "by day 14"."""
    found: list[tuple[int, Period]] = []
    for match in _PERIOD.finditer(text):
        count = _count(match.group("n"))
        unit = match.group("unit").lower().rstrip("s")
        kind = (match.group("kind") or "").strip().lower()
        phrase = " ".join(match.group(0).split())
        days: int | None
        if kind.startswith(("working", "business")):
            days = None
        elif unit == "day":
            days = count
        elif unit == "week":
            days = count * 7
        elif unit == "year":
            days = count * 365
        else:
            days = MONTH_DAYS.get(count)
        if days is not None and days < 1:
            days = None
        found.append((match.start(), Period(phrase, days)))
    for match in _DAY_N.finditer(text):
        found.append(
            (match.start(), Period(" ".join(match.group(0).split()), int(match.group("n"))))
        )
    return [period for _, period in sorted(found, key=lambda item: item[0])]


def matching_period(value: int, texts: list[str]) -> Period | None:
    """The first period in the cited texts that is exactly `value` days, or None."""
    for text in texts:
        for period in periods_in(text):
            if period.days == value:
                return period
    return None


def periods_listed(texts: list[str]) -> str:
    """The periods in the cited texts, for a refusal message: '3 months = 90 days, 6 months'."""
    seen: list[str] = []
    for text in texts:
        for period in periods_in(text):
            label = (
                f"{period.phrase} = {period.days} days"
                if period.days is not None and not period.phrase.lower().endswith(("day", "days"))
                else period.phrase
            )
            if label not in seen:
                seen.append(label)
    return ", ".join(seen) if seen else "none"
