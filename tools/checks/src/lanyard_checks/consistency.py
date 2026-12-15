"""Cross-document consistency: the same fact read from several places must agree (PRD D15).

A conflict returns `fail` with every distinct value and where each came from, so the reviewer
sees both dates of birth (or both start dates) side by side and never has to hunt for them.
"""

from __future__ import annotations

import re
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


RECORD_HAS_NO = "The placement record has no {what}; a coordinator must add it (RECORD_INCOMPLETE)."
"""The detail when Lanyard's own record lacks the value: not a doubt about the documents."""

_SITE_CODE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]{2,})+\b")
_NOT_WORD = re.compile(r"[^0-9a-z]+")


def _site_words(text: str) -> str:
    return " ".join(_NOT_WORD.sub(" ", text.casefold()).split())


def sites_match(contract: str, record: str) -> bool:
    """The same site: a shared site code ("HH-HQ"), or one name inside the other once case and
    punctuation are ignored ("Harbour Tower, Colombo 03" in "Head Office, Harbour Tower,
    Colombo 03 (site HH-HQ)")."""
    codes_a, codes_b = set(_SITE_CODE.findall(contract)), set(_SITE_CODE.findall(record))
    if codes_a and codes_b:
        return bool(codes_a & codes_b)
    a, b = _site_words(contract), _site_words(record)
    return bool(a and b) and (a in b or b in a)


def check_sites(
    contract: Sequence[SourcedValue], record: str | None, *, subject: str
) -> ConsistencyResult:
    """`site_consistent` (SPEC-38): the contract's place of work against the placement's site."""
    found = tuple(contract)
    if not record:
        return ConsistencyResult(
            inconclusive("site_consistent", subject, RECORD_HAS_NO.format(what="site")), found
        )
    sources = (*found, SourcedValue("placement", "location", record))
    if not found:
        return ConsistencyResult(
            inconclusive("site_consistent", subject, "No offer or contract gave a place of work."),
            sources,
        )
    different = [v for v in found if not sites_match(v.value, record)]
    if different:
        lines = [v.describe() for v in sources]
        detail = "The site differs between sources: " + "; ".join(lines) + "."
        return ConsistencyResult(failed("site_consistent", subject, detail), sources)
    return ConsistencyResult(
        passed("site_consistent", subject, "The contract names the placement's site."), sources
    )


def check_pay(
    contract: Sequence[SourcedValue], record: str | None, *, subject: str
) -> ConsistencyResult:
    """`pay_consistent` (SPEC-38): the contract's pay against the placement's, each written as
    `<amount> <CURRENCY> per <period>` with the amount normalised, so 690000 and 690,000.00
    agree."""
    if not record:
        return ConsistencyResult(
            inconclusive("pay_consistent", subject, RECORD_HAS_NO.format(what="pay")),
            tuple(contract),
        )
    if not contract:
        return ConsistencyResult(
            inconclusive("pay_consistent", subject, "No offer or contract gave the pay."),
            (SourcedValue("placement", "pay", record),),
        )
    return check_same_value(
        (*contract, SourcedValue("placement", "pay", record)),
        check="pay_consistent",
        subject=subject,
        what="pay",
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
