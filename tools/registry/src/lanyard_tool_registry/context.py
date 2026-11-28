"""The server-side context every tool call receives (architecture section 9).

The harness builds one `ToolContext` per run from the case in Postgres: tenant, client, case,
the placement's country, contract type and start date, a clock and the working-day calendars.
The model never sees or sets any of it, so it cannot ask for another client's data. Tools reach
their services (database, retrieval, reader) through `services`, typed by the tool package.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Protocol


class Calendars(Protocol):
    """Working-day calendars per country (the data ships with SPEC-18 and SPEC-26)."""

    def working_days_between(self, country: str, start: date, end: date) -> int: ...


class CalendarDays:
    """Calendar days, until the working-day calendars arrive (SPEC-18)."""

    def working_days_between(self, country: str, start: date, end: date) -> int:
        return (end - start).days


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class ToolContext:
    tenant_id: str
    client_id: str
    case_id: str
    case_version: int
    country: str | None = None
    contract_type: str | None = None
    start_date: date | None = None
    clock: Callable[[], datetime] = _utc_now
    calendars: Calendars = field(default_factory=CalendarDays)
    services: Any = None
    """The tool package's services (`lanyard_agent_tools.ToolServices`)."""
    run: Any = None
    """The run's recorder: tool calls, citations, drafts and the proposal (the harness's)."""

    @property
    def today(self) -> date:
        return self.clock().date()

    @property
    def as_of(self) -> date:
        """The date rules are checked against: the start date, or today without one."""
        return self.start_date or self.today
