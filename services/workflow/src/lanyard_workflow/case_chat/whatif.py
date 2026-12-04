"""What if: the case's date checks re-run with one changed input (SPEC-35, `what_if`).

The same code checks the case agent runs (`check_not_expired`, `check_issue_age`,
`check_issue_date`, `lanyard_checks.dates`), once with the case as it is and once with a new
start date or contract type, side by side. A contract type changes which requirements apply,
and so which age limit. Nothing is written: the stored checks and readings stay as they are,
and every result is labelled hypothetical.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from lanyard_agent_tools.facts import EffectiveRequirement
from lanyard_agent_tools.summaries import found_value
from lanyard_checks.dates import check_issue_age, check_issue_date, check_not_expired
from lanyard_contracts.common import DocumentType as T
from lanyard_contracts.documents import CheckResult

from lanyard_workflow.case_chat.case_data import Reading

EXPIRY = {
    T.PASSPORT: "expiry_date",
    T.BRP: "expiry_date",
    T.SHARE_CODE_RESULT: "permission_expiry_date",
}
ISSUE = {T.PASSPORT: "issue_date", T.NIC: "issue_date", T.POLICE_CLEARANCE: "issue_date"}


@dataclass(frozen=True)
class Comparison:
    """One check, today and in the hypothetical."""

    document: str
    check: str
    today: CheckResult | None
    hypothetical: CheckResult | None

    @property
    def changed(self) -> bool:
        before = self.today.outcome if self.today else None
        after = self.hypothetical.outcome if self.hypothetical else None
        return before != after


def _max_age(kind: T, requirements: tuple[EffectiveRequirement, ...]) -> int | None:
    found = next(
        (
            r
            for r in requirements
            if kind in r.accepted_types and r.requirement.conditions.max_age_days
        ),
        None,
    )
    return found.requirement.conditions.max_age_days if found else None


def _checks(
    reading: Reading, *, today: date, start: date | None, max_age: int | None
) -> dict[str, CheckResult]:
    extraction = reading.extraction
    kind = extraction.data.document_type
    doc = str(reading.document.document_id)
    out: dict[str, CheckResult] = {}
    expiry_name = EXPIRY.get(kind)
    expiry: Any = found_value(extraction, expiry_name) if expiry_name else None
    if isinstance(expiry, date):
        out["document_not_expired"] = check_not_expired(
            expiry, on=today, subject=f"{doc}/{expiry_name}", valid_until=start
        )
    issue_name = ISSUE.get(kind)
    issued: Any = found_value(extraction, issue_name) if issue_name else None
    if isinstance(issued, date):
        subject = f"{doc}/{issue_name}"
        if max_age:
            out["issue_age"] = check_issue_age(
                issued, on=start or today, max_age_days=max_age, subject=subject
            )
        else:
            out["issue_date_plausible"] = check_issue_date(
                issued, today=today, start=start, subject=subject
            )
    return out


def compare(
    readings: list[Reading],
    *,
    today: date,
    start_now: date | None,
    start_then: date | None,
    requirements_now: tuple[EffectiveRequirement, ...],
    requirements_then: tuple[EffectiveRequirement, ...],
) -> list[Comparison]:
    """Every date check on every reading, today and in the hypothetical."""
    out: list[Comparison] = []
    for reading in readings:
        kind = reading.extraction.data.document_type
        now = _checks(
            reading, today=today, start=start_now, max_age=_max_age(kind, requirements_now)
        )
        then = _checks(
            reading, today=today, start=start_then, max_age=_max_age(kind, requirements_then)
        )
        label = f"{reading.document.filename} ({kind.value.replace('_', ' ')})"
        for name in sorted(set(now) | set(then)):
            out.append(Comparison(label, name, now.get(name), then.get(name)))
    return out
