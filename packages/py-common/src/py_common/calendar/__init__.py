"""Working-day calendars for Sri Lanka and England and Wales (SPEC-18 commit 3, R18-5).

Holidays come from a versioned data file (`data/reference/holidays.yaml`), never from code:

    calendar = calendars().for_country("LK")
    calendar.working_days_between(date(2026, 11, 23), date(2026, 11, 26))   # 2: skips Il Poya
    calendar.add_working_days(date(2026, 11, 20), 3)                       # 2026-11-26

A date outside the years the file covers is treated as a working day unless it falls on a
weekend; `covers(day)` says whether the file knows the year, so a caller can flag it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import cache
from pathlib import Path

import yaml

_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


class CalendarError(ValueError):
    """The calendar data file is missing or invalid."""


@dataclass(frozen=True)
class WorkingCalendar:
    """One country's working days: Monday to Friday, less its public holidays."""

    country: str
    name: str
    version: str
    holidays: dict[date, str] = field(default_factory=dict)
    weekend: frozenset[int] = frozenset({5, 6})

    def covers(self, day: date) -> bool:
        return any(h.year == day.year for h in self.holidays)

    def holiday(self, day: date) -> str | None:
        return self.holidays.get(day)

    def is_working_day(self, day: date) -> bool:
        return day.weekday() not in self.weekend and day not in self.holidays

    def working_days_between(self, start: date, end: date) -> int:
        """Working days after `start` up to and including `end`; negative when `end` is
        earlier. The same day is 0, so "starts in 1 working day" means tomorrow's work."""
        if end == start:
            return 0
        sign = 1 if end > start else -1
        low, high = (start, end) if sign == 1 else (end, start)
        count = 0
        day = low + timedelta(days=1)
        while day <= high:
            if self.is_working_day(day):
                count += 1
            day += timedelta(days=1)
        return sign * count

    def add_working_days(self, start: date, days: int) -> date:
        """The date `days` working days after `start` (before it when negative)."""
        step = 1 if days >= 0 else -1
        remaining = abs(days)
        day = start
        while remaining:
            day += timedelta(days=step)
            if self.is_working_day(day):
                remaining -= 1
        return day

    def holidays_between(self, start: date, end: date) -> list[tuple[date, str]]:
        return sorted((d, n) for d, n in self.holidays.items() if start <= d <= end)


@dataclass(frozen=True)
class Calendars:
    version: str
    countries: dict[str, WorkingCalendar]

    def for_country(self, country: str) -> WorkingCalendar:
        try:
            return self.countries[country]
        except KeyError:
            raise CalendarError(f"no calendar for country {country!r}") from None


def default_path() -> Path:
    """`REFERENCE_DIR/holidays.yaml`, else `data/reference/holidays.yaml` found upwards."""
    explicit = os.environ.get("REFERENCE_DIR")
    if explicit:
        return Path(explicit) / "holidays.yaml"
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "data" / "reference" / "holidays.yaml"
        if candidate.is_file():
            return candidate
    return Path("data/reference/holidays.yaml")


def parse_calendars(data: object) -> Calendars:
    if not isinstance(data, dict) or "countries" not in data or "version" not in data:
        raise CalendarError("holidays.yaml needs 'version' and 'countries'")
    version = str(data["version"])
    found: dict[str, WorkingCalendar] = {}
    for code, body in dict(data["countries"]).items():
        if not isinstance(body, dict):
            raise CalendarError(f"country {code} must be a mapping")
        weekend = frozenset(_WEEKDAYS[str(d).lower()] for d in body.get("weekend", []))
        holidays: dict[date, str] = {}
        for key, name in dict(body.get("holidays") or {}).items():
            day = key if isinstance(key, date) else date.fromisoformat(str(key))
            holidays[day] = str(name)
        found[str(code)] = WorkingCalendar(
            country=str(code),
            name=str(body.get("name", code)),
            version=version,
            holidays=holidays,
            weekend=weekend or frozenset({5, 6}),
        )
    return Calendars(version=version, countries=found)


@cache
def calendars(path: Path | None = None) -> Calendars:
    location = path or default_path()
    try:
        data = yaml.safe_load(location.read_text(encoding="utf-8"))
    except OSError as error:
        raise CalendarError(f"cannot read {location}: {error}") from None
    return parse_calendars(data)


def working_days_until(country: str | None, start: date | None, today: date) -> int | None:
    """Working days from `today` to `start` in the country's calendar; calendar days when the
    country is unknown. None without a start date."""
    if start is None:
        return None
    if country is None:
        return (start - today).days
    try:
        calendar = calendars().for_country(country)
    except CalendarError:
        return (start - today).days
    return calendar.working_days_between(today, start)


__all__ = [
    "CalendarError",
    "Calendars",
    "WorkingCalendar",
    "calendars",
    "default_path",
    "parse_calendars",
    "working_days_until",
]
