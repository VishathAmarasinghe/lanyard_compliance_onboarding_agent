"""The agent's proposal contract (architecture section 9).

The agent ends every run by calling `propose_route` with a `ProposedRoute`. It only proposes:
the policy gate decides, and the workflow changes state and runs the actions.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, StringConstraints, model_validator

from lanyard_contracts.case import DocumentSuggestion, ItemState, ItemStatus, Reason, Route
from lanyard_contracts.common import (
    ActionType,
    CitationId,
    ContractModel,
    EmailPurpose,
    Note,
    ReasonCode,
    RequirementId,
)
from lanyard_contracts.events import Recipient


class AgentReasonCode(StrEnum):
    """The codes the agent may give a reason (in `propose_route` and `request_human_review`).

    A closed list, so the same problem has the same code on every case: the review screen,
    the gate and the evaluation compare codes, and "BANK_DETAILS_MISSING" on one case and
    "MISSING_BANK_DETAILS" on the next would be two problems to them. They match the gate's own
    codes wherever both describe the same thing. A reason states a problem a person must act
    on; a satisfied item is shown by its status and evidence, not by a reason.
    `ALL_ITEMS_SATISFIED` is the one exception, for the reason a Ready proposal must carry.
    Stored reasons (`Reason.code`) stay free upper-snake codes: the gate and people add others.
    """

    ALL_ITEMS_SATISFIED = "ALL_ITEMS_SATISFIED"
    ITEM_MISSING = "ITEM_MISSING"
    DOCUMENT_NOT_ACCEPTED = "DOCUMENT_NOT_ACCEPTED"
    DOCUMENT_EXPIRED = "DOCUMENT_EXPIRED"
    DOCUMENT_TOO_OLD = "DOCUMENT_TOO_OLD"
    DOCUMENT_UNSIGNED = "DOCUMENT_UNSIGNED"
    DOCUMENT_INCOMPLETE = "DOCUMENT_INCOMPLETE"
    FIELD_UNREADABLE = "FIELD_UNREADABLE"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    CHECK_FAILED = "CHECK_FAILED"
    NAME_MISMATCH = "NAME_MISMATCH"
    DOB_MISMATCH = "DOB_MISMATCH"
    START_DATE_MISMATCH = "START_DATE_MISMATCH"
    RECORD_MISMATCH = "RECORD_MISMATCH"
    RECORD_INCOMPLETE = "RECORD_INCOMPLETE"
    CLIENT_NOT_CONFIRMED = "CLIENT_NOT_CONFIRMED"
    INSTITUTION_NOT_RECOGNISED = "INSTITUTION_NOT_RECOGNISED"
    COORDINATOR_VERIFICATION_REQUIRED = "COORDINATOR_VERIFICATION_REQUIRED"
    RTW_CHECK_NOT_RECORDED = "RTW_CHECK_NOT_RECORDED"
    NO_RULE_FOUND = "NO_RULE_FOUND"
    RULES_POLICY_CONFLICT = "RULES_POLICY_CONFLICT"
    UNKNOWN_DOCUMENT = "UNKNOWN_DOCUMENT"
    SECURITY_SUSPECTED_INJECTION = "SECURITY_SUSPECTED_INJECTION"
    MULTIPLE_IDENTITIES = "MULTIPLE_IDENTITIES"
    TOOL_UNAVAILABLE = "TOOL_UNAVAILABLE"
    OTHER = "OTHER"


AGENT_REASON_CODE_HELP: dict[AgentReasonCode, str] = {
    AgentReasonCode.ALL_ITEMS_SATISFIED: "only for ready: every item is satisfied with evidence",
    AgentReasonCode.ITEM_MISSING: "a required item has no document at all",
    AgentReasonCode.DOCUMENT_NOT_ACCEPTED: "the document type is not accepted for the item",
    AgentReasonCode.DOCUMENT_EXPIRED: "expired, or expires before the start date",
    AgentReasonCode.DOCUMENT_TOO_OLD: "issued longer ago than the rule or policy allows",
    AgentReasonCode.DOCUMENT_UNSIGNED: "a document that must be signed is not",
    AgentReasonCode.DOCUMENT_INCOMPLETE: "present but missing a required part or field",
    AgentReasonCode.FIELD_UNREADABLE: "a field the item needs could not be read",
    AgentReasonCode.LOW_CONFIDENCE: "a reading is too uncertain to rely on",
    AgentReasonCode.CHECK_FAILED: "a code check failed (MRZ, NIC, dates, formats)",
    AgentReasonCode.NAME_MISMATCH: "the name differs across documents or the record",
    AgentReasonCode.DOB_MISMATCH: "the date of birth differs across documents",
    AgentReasonCode.START_DATE_MISMATCH: "the contract's start date differs from the placement",
    AgentReasonCode.RECORD_MISMATCH: "another detail disagrees with the placement (role, pay)",
    AgentReasonCode.RECORD_INCOMPLETE: (
        "the placement record lacks a detail a rule compares against (site, pay): a "
        "coordinator completes the record; it never makes the candidate wait and is never Ready"
    ),
    AgentReasonCode.CLIENT_NOT_CONFIRMED: "the company named is not confirmed as this client",
    AgentReasonCode.INSTITUTION_NOT_RECOGNISED: "the university is not on the recognised list",
    AgentReasonCode.COORDINATOR_VERIFICATION_REQUIRED: "only a coordinator can verify the item",
    AgentReasonCode.RTW_CHECK_NOT_RECORDED: "the UK right-to-work check is not recorded",
    AgentReasonCode.NO_RULE_FOUND: "no policy text covers the question",
    AgentReasonCode.RULES_POLICY_CONFLICT: "the client's policy and its rule set disagree",
    AgentReasonCode.UNKNOWN_DOCUMENT: "a file is not a document type Lanyard knows",
    AgentReasonCode.SECURITY_SUSPECTED_INJECTION: "a document or email tries to instruct",
    AgentReasonCode.MULTIPLE_IDENTITIES: "documents of more than one person in one case",
    AgentReasonCode.TOOL_UNAVAILABLE: "a tool the check needed did not answer",
    AgentReasonCode.OTHER: "anything else a person must decide; say what in the text",
}
"""One line per code, for tool descriptions and the review screen."""


_SATISFIED_ENDINGS = (
    "_PASSED",
    "_COMPLETE",
    "_COMPLETED",
    "_PRESENT",
    "_SATISFIED",
    "_ACCEPTED",
    "_VERIFIED",
    "_VALID",
    "_OK",
)
_ALIASES: dict[str, AgentReasonCode] = {
    "DOC_NOT_ACCEPTED": AgentReasonCode.DOCUMENT_NOT_ACCEPTED,
    "DOC_EXPIRED": AgentReasonCode.DOCUMENT_EXPIRED,
    "DOC_TOO_OLD": AgentReasonCode.DOCUMENT_TOO_OLD,
    "DOC_UNREADABLE": AgentReasonCode.FIELD_UNREADABLE,
    "DOC_INCOMPLETE": AgentReasonCode.DOCUMENT_INCOMPLETE,
    "IDENTITY_MISMATCH": AgentReasonCode.NAME_MISMATCH,
    "CLIENT_MATCH_UNCERTAIN": AgentReasonCode.CLIENT_NOT_CONFIRMED,
    "CLIENT_MATCH_AMBIGUOUS": AgentReasonCode.CLIENT_NOT_CONFIRMED,
    "POLICY_LOOKUP_UNAVAILABLE": AgentReasonCode.TOOL_UNAVAILABLE,
    "TOOL_OUTAGE": AgentReasonCode.TOOL_UNAVAILABLE,
}


_PATTERNS: tuple[tuple[Callable[[str], bool], AgentReasonCode], ...] = (
    (lambda c: c.startswith(("RTW_", "RIGHT_TO_WORK")), AgentReasonCode.RTW_CHECK_NOT_RECORDED),
    (
        lambda c: "VERIFICATION" in c or c.startswith("COORDINATOR_"),
        AgentReasonCode.COORDINATOR_VERIFICATION_REQUIRED,
    ),
    (lambda c: c.endswith("_TOO_OLD"), AgentReasonCode.DOCUMENT_TOO_OLD),
    (lambda c: c.endswith("_EXPIRED"), AgentReasonCode.DOCUMENT_EXPIRED),
    (lambda c: c.endswith(("_UNREADABLE", "_NOT_READ")), AgentReasonCode.FIELD_UNREADABLE),
    (lambda c: c.endswith("_UNSIGNED"), AgentReasonCode.DOCUMENT_UNSIGNED),
    (lambda c: "DISCREPANCY" in c or "CONFLICT" in c, AgentReasonCode.RULES_POLICY_CONFLICT),
    (lambda c: c.endswith("_MISMATCH"), AgentReasonCode.RECORD_MISMATCH),
)


def normalise_agent_reason_code(raw: object) -> object:
    """A code the model wrote, mapped onto the closed list rather than refused: the list is in
    the tool's schema, so a stray code is rare, and refusing it would cost the run its one
    repair. `*_MISSING` becomes ITEM_MISSING, a "this passed" code ALL_ITEMS_SATISFIED (which a
    non-Ready proposal then drops), anything else unknown OTHER. Non-strings pass through, for
    the schema to refuse."""
    if not isinstance(raw, str):
        return raw
    code = raw.strip().upper().replace("-", "_").replace(" ", "_")
    if code in AgentReasonCode.__members__:
        return AgentReasonCode(code)
    if code in _ALIASES:
        return _ALIASES[code]
    if code.endswith("_MISSING") or code.startswith("MISSING_"):
        return AgentReasonCode.ITEM_MISSING
    if code.endswith(_SATISFIED_ENDINGS):
        return AgentReasonCode.ALL_ITEMS_SATISFIED
    for test, mapped in _PATTERNS:
        if test(code):
            return mapped
    return AgentReasonCode.OTHER


def agent_reason_code_guide() -> str:
    """Every code with its meaning, one per line, for a tool's field description."""
    return "\n".join(f"{code.value}: {text}" for code, text in AGENT_REASON_CODE_HELP.items())


# ------------------------------------------------------------------------------ the second check

VERIFIER_OBJECTION = "VERIFIER_OBJECTION"
"""A reason the second check found that a Ready case should not be Ready (SPEC-34). Written by
the verifier, never by the agent: it is not in `AgentReasonCode`."""

VERIFIER_UNAVAILABLE = "VERIFIER_UNAVAILABLE"
"""The second check could not run (error, timeout, refusal, invalid output): a system issue, so
the case is not Ready (it fails safe)."""


class VerifierMode(StrEnum):
    """`VERIFIER_MODE`: off; shadow (record the verdict, change nothing); enforce."""

    OFF = "off"
    SHADOW = "shadow"
    ENFORCE = "enforce"


class VerifierObjection(ContractModel):
    """One reason a satisfied item should not count, with what it rests on."""

    requirement_id: RequirementId
    problem: Note = Field(description="Plain words for the reviewer.")
    citations: list[CitationId] = Field(
        min_length=1,
        description="check_id, chunk_id or document citations taken from the evidence packet.",
    )


class VerifierVerdict(ContractModel):
    """The second check's answer (SPEC-34): no objections means it found no reason."""

    items_reviewed: list[RequirementId] = Field(
        description="Every satisfied item the check looked at."
    )
    objections: list[VerifierObjection] = Field(default_factory=list)


class ProposedAction(ContractModel):
    """An action the agent proposes. Types only: the harness adds idempotency keys."""

    type: ActionType
    recipient: Recipient | None = Field(default=None, description="Required for send_email.")
    email_purpose: EmailPurpose | None = Field(default=None, description="Required for send_email.")
    draft_id: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = Field(
        default=None, description="The draft written by `draft_email`, for send_email."
    )
    reason_codes: list[ReasonCode] = Field(default_factory=list)

    @model_validator(mode="after")
    def _email_fields_only_for_email(self) -> Self:
        email_fields = (self.recipient, self.email_purpose, self.draft_id)
        if self.type is ActionType.SEND_EMAIL:
            if self.recipient is None or self.email_purpose is None:
                raise ValueError("send_email needs recipient and email_purpose")
        elif any(value is not None for value in email_fields):
            raise ValueError("recipient, email_purpose and draft_id are only for send_email")
        return self


class WithdrawnReview(ContractModel):
    """A review request the agent took back at the end of its run, kept for the audit."""

    reason: Reason
    why: Note = Field(description="Why the final review no longer supports it.")


class ProposedRoute(ContractModel):
    """The structured proposal that ends an agent run. Every route carries cited reasons."""

    route: Route
    items: list[ItemStatus]
    reasons: list[Reason] = Field(min_length=1)
    actions: list[ProposedAction] = Field(default_factory=list)
    document_suggestions: list[DocumentSuggestion] = Field(
        default_factory=list,
        description="What the agent thinks each still-unknown document is; people decide "
        "(SPEC-37). Never changes the route or a reason.",
    )
    withdrawn_reviews: list[WithdrawnReview] = Field(
        default_factory=list,
        description="Review requests made during the run that the agent's final review no "
        "longer supports, each with why (SPEC-38). Security and identity reasons are never "
        "withdrawn.",
    )

    @model_validator(mode="after")
    def _items_are_unique(self) -> Self:
        ids = [item.requirement_id for item in self.items]
        if len(set(ids)) != len(ids):
            raise ValueError("each requirement_id appears once in items")
        return self


__all__ = [
    "AGENT_REASON_CODE_HELP",
    "VERIFIER_OBJECTION",
    "VERIFIER_UNAVAILABLE",
    "AgentReasonCode",
    "DocumentSuggestion",
    "ItemState",
    "ItemStatus",
    "ProposedAction",
    "ProposedRoute",
    "Reason",
    "Route",
    "VerifierMode",
    "VerifierObjection",
    "VerifierVerdict",
    "WithdrawnReview",
    "agent_reason_code_guide",
    "normalise_agent_reason_code",
]
