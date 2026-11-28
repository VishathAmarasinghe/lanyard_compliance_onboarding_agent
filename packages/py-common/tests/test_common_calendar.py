"""The working-day calendar (SPEC-18 commit 3, R18-5)."""

from __future__ import annotations

from datetime import date

import pytest
from py_common.calendar import CalendarError, calendars, parse_calendars, working_days_until


def test_working_days_skip_a_poya_day_in_sri_lanka() -> None:
    lk = calendars().for_country("LK")
    # Il Full Moon Poya, Tuesday 24 November 2026.
    assert lk.holiday(date(2026, 11, 24)) is not None
    assert not lk.is_working_day(date(2026, 11, 24))
    # Mon 23 -> Thu 26: Tue is Poya, so only Wed and Thu count.
    assert lk.working_days_between(date(2026, 11, 23), date(2026, 11, 26)) == 2
    assert lk.add_working_days(date(2026, 11, 23), 1) == date(2026, 11, 25)


def test_working_days_skip_a_bank_holiday_in_the_uk() -> None:
    gb = calendars().for_country("GB")
    # Summer bank holiday, Monday 31 August 2026.
    assert not gb.is_working_day(date(2026, 8, 31))
    # Fri 28 Aug -> Wed 2 Sep: the weekend and the bank holiday are skipped.
    assert gb.working_days_between(date(2026, 8, 28), date(2026, 9, 2)) == 2
    # A Poya day is a normal working day in London.
    assert gb.is_working_day(date(2026, 11, 24))


def test_counting_backwards_and_the_same_day() -> None:
    lk = calendars().for_country("LK")
    assert lk.working_days_between(date(2026, 11, 26), date(2026, 11, 23)) == -2
    assert lk.working_days_between(date(2026, 11, 26), date(2026, 11, 26)) == 0
    assert lk.add_working_days(date(2026, 11, 26), -2) == date(2026, 11, 23)


def test_weekends_and_coverage() -> None:
    lk = calendars().for_country("LK")
    assert not lk.is_working_day(date(2026, 11, 28))  # Saturday
    assert lk.covers(date(2027, 6, 1))
    assert not lk.covers(date(2031, 6, 1))
    assert calendars().version


def test_unknown_country_falls_back_to_calendar_days() -> None:
    assert working_days_until(None, date(2026, 12, 1), date(2026, 11, 27)) == 4
    assert working_days_until("LK", None, date(2026, 11, 27)) is None
    assert working_days_until("LK", date(2026, 11, 30), date(2026, 11, 27)) == 1
    with pytest.raises(CalendarError):
        calendars().for_country("FR")


def test_invalid_data_is_refused() -> None:
    with pytest.raises(CalendarError):
        parse_calendars({"countries": {}})
