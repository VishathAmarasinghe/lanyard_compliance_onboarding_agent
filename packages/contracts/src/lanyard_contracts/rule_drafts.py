"""Draft a client's rules from its policy, with a backtest (SPEC-36, ADR-0055).

An agent reads a client's active policy versions and drafts the client's rule set: every
requirement cites the clauses it rests on and quotes their words. Code checks every drafted
requirement as it is proposed (`RuleSetDraft` validators here; the citation, number and
stricter-only checks in the workflow), compares the draft with the rules in force (`DiffEntry`)
and runs two backtests with no model calls (`BacktestResult`): synthetic boundary readings
through the gate's own item rules, and a replay of the client's stored readings. A person saves
the draft through the ordinary rules form; nothing takes effect until then.

These are the stored draft (`rule_drafts.draft`), the bodies of `/admin/clients/{id}/rule-drafts…`
and the `rule_draft.changed` stream frame. The client and the policy versions are read from the
stored draft by the workflow, never from a message or from the model.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from lanyard_contracts.common import (
    CaseId,
    ClientId,
    ContractModel,
    Country,
    Note,
    PageNumber,
    RequirementId,
    ShortText,
    Slug,
)
from lanyard_contracts.settings import Requirement, RuleLayer

Quote = Annotated[str, StringConstraints(min_length=3, max_length=300)]
ChunkRef = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Clause = Annotated[str, StringConstraints(min_length=1, max_length=100)]
FieldPath = Annotated[str, StringConstraints(min_length=1, max_length=100)]
FieldValue = Annotated[str, StringConstraints(max_length=500)]


class RuleDraftStatus(StrEnum):
    """Where a draft is. Only `ready` drafts can be opened in the form."""

    DRAFTING = "drafting"
    READY = "ready"
    FAILED = "failed"
    DISCARDED = "discarded"
    SAVED = "saved"


class RuleDraftStepKind(StrEnum):
    """What a step of the drafting trail was."""

    RULES = "rules"
    SECTIONS = "sections"
    SEARCH = "search"
    READ = "read"
    DRAFT = "draft"
    NOTE = "note"
    REFUSED = "refused"
    PROPOSE = "propose"
    CHECK = "check"
    BACKTEST = "backtest"
    MODEL = "model"


# ------------------------------------------------------------------------------- the draft


class DraftCitation(ContractModel):
    """A clause a drafted requirement or a policy point rests on, with the words it quotes.
    Every quote appears in the chunk's text (checked in code before the draft is accepted)."""

    chunk_id: ChunkRef
    document_id: UUID | None = None
    document_title: ShortText
    document_version: ShortText
    section_path: list[ShortText] = Field(default_factory=list)
    clause: Clause | None = None
    page: PageNumber | None = None
    chunk_index: int | None = Field(default=None, ge=0)
    quotes: list[Quote] = Field(min_length=1, max_length=5)
    text: Note | None = Field(
        default=None, description="The clause's text (up to 2000 characters), for the reviewer."
    )


class AgeConversion(ContractModel):
    """How a period written in the policy became a number of days (a fixed table, in code)."""

    field: Literal["max_age_days", "pending_allowed_until_day"]
    phrase: ShortText = Field(description="As written, for example '3 months'.")
    days: int = Field(ge=1)


class InheritedItem(ContractModel):
    """The country or agency item a drafted requirement tightens (it reuses that item's ID)."""

    layer: Literal[RuleLayer.COUNTRY, RuleLayer.AGENCY]
    version: int = Field(ge=1)
    title: ShortText


class DraftRequirement(ContractModel):
    """One drafted requirement with the clauses it rests on."""

    requirement: Requirement
    citations: list[DraftCitation] = Field(min_length=1, max_length=5)
    conversions: list[AgeConversion] = Field(default_factory=list)
    tightens: InheritedItem | None = Field(
        default=None, description="Set when it reuses an inherited item's ID to make it stricter."
    )
    rationale: Note | None = None


class PolicyPoint(ContractModel):
    """A clause that matters but is not a hard rule (an accepted alternative, a process step).
    It stays in the knowledge base for the case agent; the draft lists it so nothing is lost."""

    text: Note
    citations: list[DraftCitation] = Field(min_length=1, max_length=5)


class DraftConflict(ContractModel):
    """Where the policy is weaker than an inherited rule, or says something the draft cannot
    encode. The inherited rule stays; the reviewer decides what to do."""

    requirement_id: RequirementId | None = None
    layer: RuleLayer | None = None
    field: FieldPath | None = None
    text: Note
    citations: list[DraftCitation] = Field(default_factory=list, max_length=5)


class RuleSetDraft(ContractModel):
    """The drafted client layer, with its points and conflicts (stored as `rule_drafts.draft`).

    `requirements` may be empty: a policy that adds nothing to the inherited layers drafts no
    requirement. A new requirement's ID starts with the client's ID; a requirement that tightens
    an inherited item keeps that item's ID (ADR-0055)."""

    client_id: ClientId
    country: Country | None = None
    base_version: int | None = Field(
        default=None, ge=1, description="The client rule set version in force when drafted."
    )
    requirements: list[DraftRequirement] = Field(default_factory=list, max_length=60)
    policy_points: list[PolicyPoint] = Field(default_factory=list, max_length=60)
    conflicts: list[DraftConflict] = Field(default_factory=list, max_length=60)
    summary: Note | None = None

    @model_validator(mode="after")
    def _ids_unique_and_scoped(self) -> Self:
        ids = [d.requirement.requirement_id for d in self.requirements]
        if len(set(ids)) != len(ids):
            raise ValueError("each requirement_id appears once in a draft")
        for draft in self.requirements:
            rid = draft.requirement.requirement_id
            if draft.tightens is None and not rid.startswith(f"{self.client_id}."):
                raise ValueError(
                    f"{rid}: a new requirement's ID starts with '{self.client_id}.'; an "
                    "inherited ID is allowed only when the requirement tightens that item"
                )
        return self


# ---------------------------------------------------------------------------- the diff


class RequirementChange(StrEnum):
    """How a requirement of the draft compares with the rules in force."""

    ADDED = "added"
    TIGHTENS = "tightens"
    CHANGED = "changed"
    UNCHANGED = "unchanged"
    KEPT = "kept"
    """A client requirement in force that the policy does not mention: kept as it is."""
    REPEATS = "repeats"
    """The draft repeated an inherited item without making it stricter: dropped."""


class FieldChange(ContractModel):
    """One field that differs, as text for people."""

    field: FieldPath
    before: FieldValue | None = None
    after: FieldValue | None = None


class DiffEntry(ContractModel):
    """One line of the diff against the rules in force."""

    requirement_id: RequirementId
    title: ShortText
    change: RequirementChange
    layer: RuleLayer | None = Field(
        default=None, description="The inherited layer, for `tightens` and `repeats`."
    )
    fields: list[FieldChange] = Field(default_factory=list)
    note: Note | None = None


# ---------------------------------------------------------------------------- the backtest


class BacktestOutcome(StrEnum):
    """The gate's status for one item, or `not_required` when no rule asks for it, or
    `pending` when it is missing but may still arrive after the start."""

    SATISFIED = "satisfied"
    NOT_ACCEPTED = "not_accepted"
    MISSING = "missing"
    PENDING = "pending"
    UNCERTAIN = "uncertain"
    NOT_REQUIRED = "not_required"


class BoundaryKind(StrEnum):
    """Which edge of a requirement a synthetic boundary case tests."""

    ACCEPTED = "accepted"
    INSIDE_AGE = "inside_age"
    OUTSIDE_AGE = "outside_age"
    WRONG_TYPE = "wrong_type"
    MISSING = "missing"
    PENDING = "pending"
    CONTRACT_IN = "contract_in"
    CONTRACT_OUT = "contract_out"
    COORDINATOR_VERIFIED = "coordinator_verified"
    COORDINATOR_UNVERIFIED = "coordinator_unverified"


class BoundaryRow(ContractModel):
    """One synthetic reading at a requirement's edge, judged by the gate's own item rules under
    the rules in force and under the draft. `passed` when the draft gives what is expected."""

    requirement_id: RequirementId
    kind: BoundaryKind
    case: ShortText = Field(
        description="The synthetic case in words, for example 'Issued 89 days before the start'."
    )
    expected: BacktestOutcome
    current: BacktestOutcome
    draft: BacktestOutcome
    passed: bool
    detail: Note | None = None


class ReplayChange(ContractModel):
    """A past case whose item outcome would change under the draft."""

    case_id: CaseId
    requirement_id: RequirementId
    title: ShortText
    before: BacktestOutcome
    after: BacktestOutcome
    detail: Note | None = None


class ReplayResult(ContractModel):
    """The client's past cases re-judged on their stored readings (no model, nothing written)."""

    cases_checked: int = Field(ge=0)
    readings: int = Field(ge=0)
    changes: list[ReplayChange] = Field(default_factory=list, max_length=500)
    limited: bool = Field(default=False, description="Only the most recent cases were checked.")
    note: Note | None = None


class BacktestResult(ContractModel):
    """Both backtests. A draft whose boundary rows do not all pass is flagged 'a rule does not
    behave as written'."""

    boundary: list[BoundaryRow] = Field(default_factory=list, max_length=600)
    boundary_passed: bool
    failing_requirements: list[RequirementId] = Field(default_factory=list)
    replay: ReplayResult | None = None


# ------------------------------------------------------------------------------- the API


class RuleDraftRequest(ContractModel):
    """`POST /admin/clients/{id}/rule-drafts`: draft from these active policy versions of the
    client, or from every active one when `document_ids` is left out."""

    document_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=20)


class RuleDraftAccepted(ContractModel):
    """`202`: the draft is queued; `rule_draft.changed` frames follow on the stream."""

    draft_id: UUID


class RuleDraftDocument(ContractModel):
    """A policy version a draft was made from."""

    document_id: UUID
    title: ShortText
    version: ShortText


class RuleDraftSummary(ContractModel):
    """One draft in the list."""

    draft_id: UUID
    client_id: ClientId
    status: RuleDraftStatus
    documents: list[RuleDraftDocument] = Field(default_factory=list)
    requested_by: UUID | None = None
    requested_by_name: ShortText | None = None
    requirements: int = Field(default=0, ge=0)
    conflicts: int = Field(default=0, ge=0)
    boundary_passed: bool | None = None
    saved_version: int | None = Field(default=None, ge=1)
    saved_by_name: ShortText | None = None
    error: Note | None = None
    created_at: AwareDatetime
    finished_at: AwareDatetime | None = None


class RuleDraftList(ContractModel):
    """`GET /admin/clients/{id}/rule-drafts`, newest first."""

    items: list[RuleDraftSummary]


class RuleDraftStep(ContractModel):
    """One line of the drafting trail."""

    seq: int = Field(ge=0)
    kind: RuleDraftStepKind
    label: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    detail: Annotated[str, StringConstraints(max_length=2000)] | None = None
    created_at: AwareDatetime


class RuleDraftView(ContractModel):
    """`GET /admin/rule-drafts/{id}`: the draft, its diff, both backtests and its trail."""

    summary: RuleDraftSummary
    draft: RuleSetDraft | None = None
    diff: list[DiffEntry] = Field(default_factory=list)
    backtest: BacktestResult | None = None
    steps: list[RuleDraftStep] = Field(default_factory=list)
    model_calls: int = Field(default=0, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)


class RuleDraftChanged(ContractModel):
    """`rule_draft.changed` on `/stream`, sent only to the person who asked for the draft."""

    tenant_id: Slug
    user_id: UUID
    client_id: ClientId
    draft_id: UUID
    status: RuleDraftStatus


class RuleSetProvenance(ContractModel):
    """Where a saved client rule set version came from: a draft, its policies and who saved it."""

    version: int = Field(ge=1)
    draft_id: UUID
    documents: list[RuleDraftDocument] = Field(default_factory=list)
    saved_by_name: ShortText | None = None


__all__ = [
    "AgeConversion",
    "BacktestOutcome",
    "BacktestResult",
    "BoundaryKind",
    "BoundaryRow",
    "DiffEntry",
    "DraftCitation",
    "DraftConflict",
    "DraftRequirement",
    "FieldChange",
    "InheritedItem",
    "PolicyPoint",
    "ReplayChange",
    "ReplayResult",
    "RequirementChange",
    "RuleDraftAccepted",
    "RuleDraftChanged",
    "RuleDraftDocument",
    "RuleDraftList",
    "RuleDraftRequest",
    "RuleDraftStatus",
    "RuleDraftStep",
    "RuleDraftStepKind",
    "RuleDraftSummary",
    "RuleDraftView",
    "RuleSetDraft",
    "RuleSetProvenance",
]
