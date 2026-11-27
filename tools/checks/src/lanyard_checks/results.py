"""Building `CheckResult`s with stable IDs, and the sourced values consistency checks return.

A check ID is what a reason cites (architecture section 9), so it must be stable for the same
check on the same subject and must never carry personal data: it is built from the check's name
and a subject made of document IDs and field names only.

    check_id("mrz_check_digits", "8d4c.../passport")  -> "check:mrz_check_digits:8d4c.../passport"
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lanyard_contracts.documents import CheckOutcome, CheckResult, Evidence

_MAX_ID = 200
_MAX_DETAIL = 2000


def check_id(check: str, subject: str) -> str:
    """The citation ID of one check on one subject (document ID, field path or case ID)."""
    ident = f"check:{check}:{subject}"
    if len(ident) > _MAX_ID:
        raise ValueError(f"check ID longer than {_MAX_ID} characters: {check}")
    return ident


def result(check: str, subject: str, outcome: CheckOutcome, detail: str | None) -> CheckResult:
    """A `CheckResult` with a stable ID; the detail is trimmed to what the contract allows."""
    text = (detail or "").strip()
    if len(text) > _MAX_DETAIL:
        text = text[: _MAX_DETAIL - 1] + "…"
    return CheckResult(
        check_id=check_id(check, subject),
        check=check,
        outcome=outcome,
        detail=text or None,
    )


def passed(check: str, subject: str, detail: str | None = None) -> CheckResult:
    return result(check, subject, CheckOutcome.PASS, detail)


def failed(check: str, subject: str, detail: str) -> CheckResult:
    return result(check, subject, CheckOutcome.FAIL, detail)


def inconclusive(check: str, subject: str, detail: str) -> CheckResult:
    return result(check, subject, CheckOutcome.INCONCLUSIVE, detail)


@dataclass(frozen=True)
class SourcedValue:
    """A value with where it came from, so a conflict can show both values and both sources.

    `document_type` is the document's type, or a record name such as "placement" for values
    that come from Lanyard's own records (those have no evidence).
    """

    document_type: str
    field: str
    value: str
    evidence: Evidence | None = None
    document_id: str | None = None

    def describe(self) -> str:
        """'1997-01-12 from nic, page 1: "199701234567"' or '... from the placement record'."""
        if self.evidence is None:
            return f"{self.value} from the {self.document_type} record"
        where = (
            "the email body"
            if self.evidence.page is None
            else f"{self.document_type}, page {self.evidence.page}"
        )
        return f'{self.value} from {where}: "{self.evidence.quote}"'


@dataclass(frozen=True)
class ConsistencyResult:
    """A cross-document check: the result a reason cites, plus every value it compared."""

    result: CheckResult
    values: tuple[SourcedValue, ...] = field(default_factory=tuple)

    @property
    def conflicting(self) -> bool:
        return self.result.outcome is CheckOutcome.FAIL
