"""Case states, reasons, requirement status, case views and the case record.

`Reason` and `ItemStatus` are part of the agent's proposal (architecture section 9), but they
also describe a case at rest: the detail view and the case record show them. So they are
defined here and the proposal module reuses them.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from lanyard_contracts.common import (
    SENSITIVE,
    ActionType,
    CaseId,
    CitationId,
    ClientId,
    Confidence,
    ContractModel,
    ContractType,
    Country,
    DocumentType,
    EmailAddress,
    Money,
    Note,
    PageNumber,
    ReasonCode,
    RequirementId,
    ShortText,
    Slug,
    SupportingKind,
    TenantId,
)
from lanyard_contracts.documents import Evidence, Extraction, FieldStatus, SupportingLabel
from lanyard_contracts.events import FailureReason, Recipient
from lanyard_contracts.review import RtwCheckRecord


class CaseState(StrEnum):
    """The seven case states (architecture section 8). Only the workflow changes state."""

    RECEIVED = "received"
    CHECKING = "checking"
    WAITING_ON_CANDIDATE = "waiting_on_candidate"
    NEEDS_REVIEW = "needs_review"
    CLIENT_SIGNOFF = "client_signoff"
    READY = "ready"
    CLOSED = "closed"


class Route(StrEnum):
    """Where a proposal sends a case. The gate may make it safer, never riskier."""

    READY = "ready"
    WAITING_ON_CANDIDATE = "waiting_on_candidate"
    NEEDS_REVIEW = "needs_review"
    CLIENT_SIGNOFF = "client_signoff"


class Priority(StrEnum):
    """Urgent when the start date is inside the client's urgent window."""

    URGENT = "urgent"
    NORMAL = "normal"


class Lane(StrEnum):
    """The queue lane a case runs on (ADR-007: lanes, not message priorities)."""

    URGENT = "urgent"
    NORMAL = "normal"
    BULK = "bulk"


class Reason(ContractModel):
    """Why a case took its route, in plain words, citing retrieved text or a code check."""

    code: ReasonCode
    text: Note
    citations: list[CitationId] = Field(min_length=1)


class DocumentSuggestion(ContractModel):
    """What the agent thinks an unknown document is (SPEC-37). Data shown to people, the same
    as a reason: it changes no state and no gate reason. A person files the page, or not.

    Defined here, beside `Reason`, because both the proposal and the case detail carry it.
    """

    document_id: UUID = Field(description="The document still `unknown` at the end of the run.")
    label: SupportingLabel = Field(
        description="What the agent thinks it is, with no personal details, at most 60 characters."
    )
    kind: SupportingKind | None = Field(
        default=None, description="The matching supporting kind, or none when it fits no kind."
    )
    sensitive: bool = Field(
        default=False, description="The page holds health, pay or family details."
    )
    reason: Annotated[str, StringConstraints(min_length=5, max_length=600)] = Field(
        description="One or two sentences citing what on the page shows it."
    )
    citations: list[CitationId] = Field(min_length=1)

    @model_validator(mode="after")
    def _never_other(self) -> Self:
        if self.kind is SupportingKind.OTHER:
            raise ValueError("only a person files a page as 'other'; suggest no kind instead")
        return self


class ItemState(StrEnum):
    """Status of one required item."""

    SATISFIED = "satisfied"
    MISSING = "missing"
    NOT_ACCEPTED = "not_accepted"
    UNCERTAIN = "uncertain"


class ItemStatus(ContractModel):
    """Status of one required item of the client's rule set, with its evidence."""

    requirement_id: RequirementId
    status: ItemState
    evidence: list[Evidence] = Field(default_factory=list)


class VersionsUsed(ContractModel):
    """Every version a run used, so any decision can be replayed (architecture section 14)."""

    rule_set_version: int | None = Field(default=None, ge=1)
    settings_version: int | None = Field(default=None, ge=1)
    model_snapshots: dict[Slug, ShortText] = Field(
        default_factory=dict, description="Model role to dated snapshot."
    )
    prompt_versions: dict[ShortText, int] = Field(
        default_factory=dict, description="Prompt name to Langfuse version."
    )
    index_versions: dict[ShortText, ShortText] = Field(
        default_factory=dict, description="Collection alias to the collection it pointed at."
    )
    policy_versions: dict[ShortText, ShortText] = Field(
        default_factory=dict, description="Policy document to version."
    )
    tool_versions: dict[ShortText, ShortText] = Field(
        default_factory=dict, description="Tool name to version."
    )


class CostSummary(ContractModel):
    """Token, call and cost totals for a run or a case (REVIEW G25)."""

    model_calls: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    tokens_in: int = Field(ge=0)
    tokens_out: int = Field(ge=0)
    cost_usd: Money
    duration_ms: int = Field(ge=0)


# --------------------------------------------------------------------------------- case views


class PlacementSummary(ContractModel):
    """The placement a case is for: one candidate at one client for one role."""

    placement_id: UUID
    client_id: ClientId
    client_name: ShortText
    role: ShortText
    contract_type: ContractType
    country: Country
    start_date: date
    end_date: date | None = None


class CandidateSummary(ContractModel):
    """The candidate, as shown to staff."""

    candidate_id: UUID
    full_name: ShortText
    email: EmailAddress | None = Field(default=None, json_schema_extra=SENSITIVE)


class DocumentPartSummary(ContractModel):
    """One file of a document that spans several files (SPEC-37)."""

    file_id: UUID
    filename: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    pages: list[PageNumber] = Field(min_length=1)


class DocumentSummary(ContractModel):
    """A document on a case: a passed file, or one document split out of it.

    A document made of several photos lists them in `parts`, in page order; `file_id`,
    `filename` and `pages` are then its first part.
    """

    document_id: UUID
    file_id: UUID
    filename: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    document_type: DocumentType
    pages: list[PageNumber] = Field(min_length=1)
    quality_notes: list[ShortText] = Field(
        default_factory=list, description="For example 'rotated', 'glare', 'low light'."
    )
    name_mismatch: bool = False
    supporting_kind: SupportingKind | None = Field(
        default=None, description="For a supporting document: what kind it is."
    )
    supporting_label: SupportingLabel | None = Field(
        default=None, description="A person's label for a supporting document of kind 'other'."
    )
    award_status: Literal["final", "provisional", "completion_letter"] | None = Field(
        default=None, description="For degree evidence: final, provisional or completion letter."
    )
    parts: list[DocumentPartSummary] = Field(
        default_factory=list, description="Set only when the document spans several files."
    )


class FailedFile(ContractModel):
    """A file that did not pass the scan, with its reason."""

    file_id: UUID
    filename: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    reason: FailureReason


class CaseEvent(ContractModel):
    """One entry of the case's append-only history."""

    seq: int = Field(ge=1)
    type: Slug = Field(description="For example 'state_changed', 'email_received'.")
    at: AwareDatetime
    actor: ShortText = Field(description="'system', 'candidate', or a user ID.")
    summary: Note
    state: CaseState | None = Field(default=None, description="The state after the event.")


class CaseSummary(ContractModel):
    """One row of the inbox. Client and placement fields are null while a case is in triage."""

    case_id: CaseId
    version: int = Field(ge=0)
    state: CaseState
    priority: Priority
    lane: Lane
    client_id: ClientId | None = None
    client_name: ShortText | None = None
    candidate_name: ShortText | None = None
    role: ShortText | None = None
    start_date: date | None = None
    working_days_to_start: int | None = None
    review_due_at: AwareDatetime | None = None
    top_reason: Note | None = None
    reason_count: int = Field(default=0, ge=0)
    triage: bool = Field(default=False, description="No confident placement match yet.")
    degraded: bool = False
    security_flag: bool = False
    updated_at: AwareDatetime


class AgentRunSummary(ContractModel):
    """One agent run on a case: calls, tokens, cost and time (scope DoD, R17-2)."""

    run_id: UUID
    started_at: AwareDatetime
    outcome: ShortText | None = None
    degraded: bool = False
    budget_hit: ShortText | None = None
    model_calls: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    tokens_in: int = Field(ge=0)
    tokens_out: int = Field(ge=0)
    cost_usd: Money
    duration_ms: int = Field(ge=0)


class TriageOption(ContractModel):
    """A placement that could fit a triage case's email (PRD B6, R16-3)."""

    placement_id: UUID
    client_id: ClientId
    client_name: ShortText | None = None
    role: ShortText | None = None
    start_date: date | None = None


class CaseDetail(CaseSummary):
    """Everything the case page shows (architecture section 18, SPEC-17 R17-2)."""

    placement: PlacementSummary | None = None
    candidate: CandidateSummary | None = None
    documents: list[DocumentSummary] = Field(default_factory=list)
    failed_files: list[FailedFile] = Field(default_factory=list)
    extractions: list[Extraction] = Field(default_factory=list)
    items: list[ItemStatus] = Field(default_factory=list)
    reasons: list[Reason] = Field(default_factory=list)
    rtw_checks: list[RtwCheckRecord] = Field(default_factory=list)
    timeline: list[CaseEvent] = Field(default_factory=list)
    versions: VersionsUsed | None = None
    cost: CostSummary | None = None
    pending_approvals: int = Field(default=0, ge=0)
    trace_url: Annotated[str, StringConstraints(max_length=2000)] | None = None
    runs: list[AgentRunSummary] = Field(
        default_factory=list, description="Each agent run, oldest first; `cost` is the total."
    )
    triage_options: list[TriageOption] = Field(
        default_factory=list, description="Placements that fit a triage case's email."
    )
    final_route: Route | None = Field(
        default=None, description="The route of the latest decision (the gate's or a person's)."
    )
    closed_reason: Note | None = None
    rule_set_version: int | None = Field(default=None, ge=1)
    sender_verified: bool | None = Field(
        default=None,
        description=(
            "Whether the latest email on the case came from an authenticated sender (DKIM or SPF "
            "aligned, SPEC-30); null when the case has no email."
        ),
    )
    document_suggestions: list[DocumentSuggestion] = Field(
        default_factory=list,
        description="What the agent thinks each still-unknown document is (SPEC-37).",
    )


CASE_CHANGED_CHANNEL = "lanyard_case_changed"
"""The Postgres NOTIFY channel the workflow announces case changes on (SPEC-09)."""


class CaseChanged(ContractModel):
    """A case changed state or version. The workflow sends it with Postgres NOTIFY on
    `lanyard_case_changed`; the API streams it to the web app over SSE (SPEC-05, SPEC-09).
    Carries no personal data: the client refetches what it shows."""

    tenant_id: TenantId
    case_id: CaseId
    client_id: ClientId | None = Field(default=None, description="Null while in triage.")
    state: CaseState
    version: int = Field(ge=0)
    changed_at: AwareDatetime


# -------------------------------------------------------------------------------- case record


class RecordValue(ContractModel):
    """A value in the case record: normalised value, source, confidence and status."""

    value: Annotated[str, StringConstraints(max_length=2000)] | None = Field(
        default=None, description="Normalised: dates as YYYY-MM-DD, names as written."
    )
    source: Evidence | None = None
    confidence: Confidence
    status: FieldStatus


class CandidateRecord(ContractModel):
    """The candidate's details in the case record, each with its source."""

    full_name: RecordValue | None = None
    date_of_birth: RecordValue | None = Field(default=None, json_schema_extra=SENSITIVE)
    nationality: RecordValue | None = None
    email: RecordValue | None = Field(default=None, json_schema_extra=SENSITIVE)
    phone: RecordValue | None = Field(default=None, json_schema_extra=SENSITIVE)
    nic_number: RecordValue | None = Field(default=None, json_schema_extra=SENSITIVE)
    passport_number: RecordValue | None = Field(default=None, json_schema_extra=SENSITIVE)


class PlacementRecord(ContractModel):
    """The placement in the case record."""

    placement_id: UUID | None = None
    role: ShortText
    country: Country
    contract_type: ContractType | None = None
    location: ShortText | None = None
    start_date: date
    end_date: date | None = None


class RecordDocument(ContractModel):
    """A document in the case record."""

    document_id: UUID | None = None
    file: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    type: DocumentType
    quality: ShortText | None = None


class RuleCitation(ContractModel):
    """The rule behind a check: the policy document, section and quoted text (PRD D18)."""

    source: ShortText = Field(description="The policy document's title.")
    section: Annotated[str, StringConstraints(min_length=1, max_length=100)] | None = None
    text: Note | None = None
    chunk_id: CitationId | None = None
    version: ShortText | None = None


class RecordCheckResult(StrEnum):
    """Outcome of a check in the case record."""

    PASS = "pass"  # noqa: S105 - a check outcome, not a password
    FAIL = "fail"
    MISSING = "missing"
    UNCERTAIN = "uncertain"


class RecordCheck(ContractModel):
    """A check in the case record, with the rule it was checked against."""

    check: Slug
    result: RecordCheckResult
    requirement_id: RequirementId | None = None
    note: Note | None = None
    rule: RuleCitation | None = None


class RecordAction(ContractModel):
    """A next action in the case record."""

    type: ActionType
    to: Recipient | None = None
    needs_approval: bool


class CaseRecord(ContractModel):
    """The case as one JSON record: what was found, checked against which rule, and why the
    case took its route (PRD "Data captured", REVIEW G04). Written to the placement on save."""

    schema_version: Literal[1] = 1
    case_id: CaseId
    client: ClientId
    placement: PlacementRecord
    candidate: CandidateRecord
    documents: list[RecordDocument]
    checks: list[RecordCheck]
    state: CaseState
    route: Route
    priority: Priority
    degraded: bool = False
    reasons: list[Reason]
    next_actions: list[RecordAction] = Field(default_factory=list)
    versions: VersionsUsed
    cost: CostSummary
    generated_at: AwareDatetime


__all__ = [
    "CASE_CHANGED_CHANNEL",
    "AgentRunSummary",
    "CandidateRecord",
    "CandidateSummary",
    "CaseChanged",
    "CaseDetail",
    "CaseEvent",
    "CaseRecord",
    "CaseState",
    "CaseSummary",
    "CostSummary",
    "DocumentPartSummary",
    "DocumentSuggestion",
    "DocumentSummary",
    "FailedFile",
    "ItemState",
    "ItemStatus",
    "Lane",
    "PlacementRecord",
    "PlacementSummary",
    "Priority",
    "Reason",
    "RecordAction",
    "RecordCheck",
    "RecordCheckResult",
    "RecordDocument",
    "RecordValue",
    "Route",
    "RuleCitation",
    "TriageOption",
    "VersionsUsed",
]
