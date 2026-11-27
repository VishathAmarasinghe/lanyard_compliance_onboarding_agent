"""Computed confidence (architecture section 11, R11-7): the gate uses this, not the model's score.

The model's own score is only a starting point. Code checks move it:

- a passing strong check (valid MRZ check digits, a NIC whose encoded birth date matches, the
  MRZ agreeing with the printed page, names or birth dates agreeing across documents) raises it;
- a failed reading check caps it low; an inconclusive one caps it lower than the auto-approval
  thresholds, so the item becomes uncertain;
- a weak name match, an ambiguous date, a blurry or dark image, handwriting, or a quote that
  could not be found on the page cap it.

Rule checks that judge the document rather than the reading (expired, too old for the client)
are recorded on the field but do not move confidence: an expired passport read perfectly is
still read perfectly, and the gate handles the rule. Per-field and per-client thresholds live in
client settings and are tuned from the evaluation set (section 15).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from lanyard_contracts.documents import CheckOutcome, CheckResult, FieldStatus

STRONG_CHECKS = frozenset(
    {
        "mrz_check_digits",
        "mrz_matches_visual",
        "nic_birth_date",
        "date_of_birth_consistent",
        "names_consistent",
        "name_match",
    }
)
RULE_CHECKS = frozenset({"document_not_expired", "issue_age"})
"""Judge the document, not the reading: recorded, never used for confidence."""
IGNORED_CHECKS = frozenset({"image_quality", "security"} | RULE_CHECKS)
"""Image quality enters through its cap; security is a case-level reason, not a reading one."""
WEAK_MATCH_CHECKS = frozenset({"name_match", "names_consistent"})


@dataclass(frozen=True)
class ConfidencePolicy:
    """The confidence rules' numbers. Defaults are the launch values (evaluation tunes them)."""

    strong_pass_boost: float = 0.04
    ceiling: float = 0.99
    fail_cap: float = 0.3
    inconclusive_cap: float = 0.7
    weak_match_cap: float = 0.6
    ambiguous_date_cap: float = 0.6
    handwriting_cap: float = 0.4
    unverified_quote_cap: float = 0.5


DEFAULT_POLICY = ConfidencePolicy()


def compute_confidence(
    *,
    status: FieldStatus,
    model_confidence: float,
    checks: Sequence[CheckResult],
    image_cap: float = 1.0,
    handwritten: bool = False,
    quote_verified: bool = True,
    policy: ConfidencePolicy = DEFAULT_POLICY,
) -> float:
    """The field's confidence, between 0 and 1. A value not found or unreadable scores 0."""
    if status is not FieldStatus.FOUND:
        return 0.0
    value = max(0.0, min(1.0, model_confidence))
    relevant = [c for c in checks if c.check not in IGNORED_CHECKS]
    failed = [c for c in relevant if c.outcome is CheckOutcome.FAIL]
    if not failed:
        boosts = sum(
            1 for c in relevant if c.check in STRONG_CHECKS and c.outcome is CheckOutcome.PASS
        )
        value = min(policy.ceiling, value + policy.strong_pass_boost * boosts)
    if failed:
        value = min(value, policy.fail_cap)
    for check in relevant:
        if check.outcome is not CheckOutcome.INCONCLUSIVE:
            continue
        if check.check in WEAK_MATCH_CHECKS:
            value = min(value, policy.weak_match_cap)
        elif check.check == "date_unambiguous":
            value = min(value, policy.ambiguous_date_cap)
        else:
            value = min(value, policy.inconclusive_cap)
    value = min(value, image_cap)
    if handwritten:
        value = min(value, policy.handwriting_cap)
    if not quote_verified:
        value = min(value, policy.unverified_quote_cap)
    return round(value, 4)
