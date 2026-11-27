"""Cross-document consistency: the same fact read from several places must agree (PRD D15).

A conflict returns `fail` with every distinct value and where each came from, so the reviewer
sees both dates of birth (or both start dates) side by side and never has to hunt for them.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import combinations

from lanyard_contracts.documents import CheckOutcome

from lanyard_checks.names import compare_names
from lanyard_checks.results import (
    ConsistencyResult,
    SourcedValue,
    failed,
    inconclusive,
    passed,
    result,
)


def check_same_value(
    values: Sequence[SourcedValue], *, check: str, subject: str, what: str
) -> ConsistencyResult:
    """Pass when every value is equal; fail listing each distinct value with its sources."""
    found = tuple(values)
    if len(found) < 2:
        return ConsistencyResult(
            inconclusive(check, subject, f"Only {len(found)} source for the {what}."), found
        )
    distinct = sorted({v.value for v in found})
    if len(distinct) == 1:
        return ConsistencyResult(
            passed(check, subject, f"The {what} agrees across {len(found)} sources."), found
        )
    lines = [v.describe() for v in found]
    detail = f"The {what} differs between sources: " + "; ".join(lines) + "."
    return ConsistencyResult(failed(check, subject, detail), found)


def check_birth_dates(values: Sequence[SourcedValue], *, subject: str) -> ConsistencyResult:
    """`date_of_birth_consistent`: the NIC-encoded date, the passport and other documents."""
    return check_same_value(
        values, check="date_of_birth_consistent", subject=subject, what="date of birth"
    )


def check_start_dates(values: Sequence[SourcedValue], *, subject: str) -> ConsistencyResult:
    """`start_date_consistent`: the offer or contract against the placement record."""
    return check_same_value(
        values, check="start_date_consistent", subject=subject, what="start date"
    )


def check_names_consistent(values: Sequence[SourcedValue], *, subject: str) -> ConsistencyResult:
    """`names_consistent`: every pair of names matches, allowing order, initials and middle names.

    One failing pair fails the check; a weak pair makes it inconclusive. The notes from every
    pair that needed variation are kept, so "surname first on the passport" is visible.
    """
    found = tuple(values)
    if len(found) < 2:
        return ConsistencyResult(
            inconclusive("names_consistent", subject, f"Only {len(found)} source for the name."),
            found,
        )
    worst = CheckOutcome.PASS
    notes: list[str] = []
    for a, b in combinations(found, 2):
        match = compare_names(a.value, b.value)
        label = f"{a.describe()} vs {b.describe()}"
        if match.outcome is CheckOutcome.FAIL:
            worst = CheckOutcome.FAIL
            notes.append(f"Different names: {label}. {match.describe()}")
        elif match.outcome is CheckOutcome.INCONCLUSIVE:
            if worst is CheckOutcome.PASS:
                worst = CheckOutcome.INCONCLUSIVE
            notes.append(f"Weak match: {label}. {match.describe()}")
        elif match.notes and match.notes != ("Names are identical.",):
            notes.append(f"{a.document_type} vs {b.document_type}: {match.describe()}")
    detail = " ".join(notes) or f"The name agrees across {len(found)} sources."
    return ConsistencyResult(result("names_consistent", subject, worst, detail), found)
