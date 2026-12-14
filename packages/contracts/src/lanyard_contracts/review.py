"""Decisions people make: case review, action approval and client sign-off (R01-3).

These shapes are the bodies of the review, correction, right-to-work, approval and sign-off
endpoints, and the payloads of `case.review_decided` and `case.signoff_decided`. They live
beside the events because the API forwards each decision to the workflow unchanged.

There is no "approve all": a case review carries one decision per reason (OWASP ASI09).
Batch approval exists only for outbound actions (REVIEW C03).
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from lanyard_contracts.common import (
    ContractModel,
    DocumentType,
    Note,
    ReasonCode,
    RequirementId,
    ScalarValue,
    Slug,
    SupportingKind,
)
from lanyard_contracts.documents import SupportingLabel

FieldPath = Annotated[
    str,
    StringConstraints(
        max_length=200,
        pattern=r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*|\[[0-9]+\])*$",
    ),
    Field(description="Dotted path of a field in an extraction, for example 'date_of_birth'."),
]


# ------------------------------------------------------------------------------- case review


class ReasonVerdict(StrEnum):
    """A reviewer's decision on one reason in the review packet."""

    APPROVE = "approve"
    EDIT = "edit"
    REJECT = "reject"


class CopilotSuggestionSeen(ContractModel):
    """The copilot's suggestion a reviewer saw beside a reason when deciding it (SPEC-35).

    Only a record: the reviewer's own `decision` is what counts. The API checks the suggestion
    against the stored action card before forwarding, so `followed` is never the browser's word.
    """

    action_id: UUID = Field(description="The decision card (`decide_reason`) that suggested it.")
    suggestion: ReasonVerdict
    followed: bool = Field(description="The reviewer's decision matches the suggestion.")


class ReasonDecision(ContractModel):
    """One reason's decision: approve clears it, edit clears it with a note, reject keeps it."""

    reason_code: ReasonCode
    requirement_id: RequirementId | None = Field(
        default=None, description="The required item the reason is about, when there is one."
    )
    decision: ReasonVerdict
    reject_reason_code: ReasonCode | None = Field(
        default=None, description="Why the item is not acceptable; required to reject."
    )
    note: Note | None = Field(default=None, description="Required to edit.")
    copilot: CopilotSuggestionSeen | None = Field(
        default=None, description="The copilot suggestion shown beside this reason, if any."
    )

    @model_validator(mode="after")
    def _decision_has_what_it_needs(self) -> Self:
        if self.copilot is not None and self.copilot.followed != (
            self.copilot.suggestion is self.decision
        ):
            raise ValueError("copilot.followed must say whether the decision matches it")
        if self.decision is ReasonVerdict.REJECT and self.reject_reason_code is None:
            raise ValueError("a reject decision needs reject_reason_code")
        if self.decision is not ReasonVerdict.REJECT and self.reject_reason_code is not None:
            raise ValueError("reject_reason_code is only allowed on a reject decision")
        if self.decision is ReasonVerdict.EDIT and self.note is None:
            raise ValueError("an edit decision needs a note")
        return self


class DecideReasons(ContractModel):
    """One decision per reason in the review packet."""

    kind: Literal["decide_reasons"] = "decide_reasons"
    decisions: list[ReasonDecision] = Field(min_length=1)


class AskForMore(ContractModel):
    """Send the case to Waiting on candidate with a drafted request for these items."""

    kind: Literal["ask_for_more"] = "ask_for_more"
    requirement_ids: list[RequirementId] = Field(min_length=1)
    note: Note | None = Field(default=None, description="Points to include in the draft.")


class Withdraw(ContractModel):
    """The candidate withdrew; the case closes."""

    kind: Literal["withdraw"] = "withdraw"
    note: Note | None = None


class RejectCase(ContractModel):
    """The case is rejected and closes, with a reason code."""

    kind: Literal["reject"] = "reject"
    reason_code: ReasonCode
    note: Note | None = None


class AssignPlacement(ContractModel):
    """Triage: the coordinator picks the placement for an unmatched email (PRD B6)."""

    kind: Literal["assign_placement"] = "assign_placement"
    placement_id: UUID


class SetDocumentType(ContractModel):
    """The coordinator names an `unknown` document; it is read again with that schema."""

    kind: Literal["set_document_type"] = "set_document_type"
    document_id: UUID
    document_type: DocumentType

    @model_validator(mode="after")
    def _not_unknown(self) -> Self:
        if self.document_type is DocumentType.UNKNOWN:
            raise ValueError("document_type must name a known type, not 'unknown'")
        if self.document_type is DocumentType.SUPPORTING_DOCUMENT:
            raise ValueError("file a supporting document with file_as_supporting and its kind")
        return self


class FileAsSupporting(ContractModel):
    """A person files an `unknown` document as a supporting document (SPEC-37): it is not read
    again; it counts as identified and its UNKNOWN_DOCUMENT citation clears. Any kind may be
    chosen, `other` with the person's own label. The agent's suggestion it answers is looked up
    by the workflow and recorded with the answer (`document_filed`), never taken from here."""

    kind: Literal["file_as_supporting"] = "file_as_supporting"
    document_id: UUID
    supporting_kind: SupportingKind
    label: SupportingLabel | None = Field(default=None, description="Required for 'other'.")

    @model_validator(mode="after")
    def _label_only_for_other(self) -> Self:
        if self.supporting_kind is SupportingKind.OTHER and self.label is None:
            raise ValueError("filing as 'other' needs a label, for example 'Proof of address'")
        if self.supporting_kind is not SupportingKind.OTHER and self.label is not None:
            raise ValueError("only 'other' takes a label")
        return self


class LeaveDocumentUnknown(ContractModel):
    """A person declines the agent's suggestion for an unknown document (SPEC-37): nothing
    changes, and the answer is recorded with the suggestion it answered."""

    kind: Literal["leave_document_unknown"] = "leave_document_unknown"
    document_id: UUID


CaseReviewDecision = Annotated[
    DecideReasons
    | AskForMore
    | Withdraw
    | RejectCase
    | AssignPlacement
    | SetDocumentType
    | FileAsSupporting
    | LeaveDocumentUnknown,
    Field(discriminator="kind"),
]
"""Body of `POST /cases/{id}/review`."""


class ReopenCase(ContractModel):
    """An admin reopens a Closed case: it returns to Checking (SPEC-20 R20-5)."""

    kind: Literal["reopen"] = "reopen"
    reason: Note


# ------------------------------------------------------------------------------- rescans


class RescanMode(StrEnum):
    """What a case rescan does (SPEC-35)."""

    RECHECK = "recheck"
    """Keep every reading; run the agent, the checks and the gate again."""
    REREAD = "reread"
    """Read every live document again, then run."""


class RescanRequest(ContractModel):
    """Body of `POST /cases/{id}/rescan`."""

    mode: RescanMode
    reason: Note


class DocumentRescanRequest(ContractModel):
    """Body of `POST /cases/{id}/documents/{document_id}/rescan`."""

    reason: Note


class RescanCase(ContractModel):
    """Check the case again, as forwarded to the workflow (SPEC-35)."""

    kind: Literal["rescan_case"] = "rescan_case"
    mode: RescanMode
    reason: Note


class RescanDocument(ContractModel):
    """Read one document again with its current type, then check the case (SPEC-35)."""

    kind: Literal["rescan_document"] = "rescan_document"
    document_id: UUID
    reason: Note


class RunClientAction(ContractModel):
    """Run one of the client's mapped MCP actions on this case now (SPEC-32): from Run now on
    the case page or a confirmed copilot card. The arguments come from the mapping, never from
    a person or a model; the action goes through the outbox and approvals."""

    kind: Literal["run_client_action"] = "run_client_action"
    action_id: Slug


# -------------------------------------------------------------------- corrections and RTW


class FieldCorrection(ContractModel):
    """Body of `POST /cases/{id}/corrections`: change one extracted value, with a reason."""

    document_id: UUID
    field_path: FieldPath
    new_value: ScalarValue
    reason: Note


class RtwMethod(StrEnum):
    """How the coordinator checked the UK right to work."""

    ONLINE_SHARE_CODE = "online_share_code"
    MANUAL_DOCUMENT = "manual_document"
    EMPLOYER_CHECKING_SERVICE = "employer_checking_service"


class RtwResult(StrEnum):
    """Result of the official right-to-work check."""

    PERMITTED = "permitted"
    PERMITTED_TIME_LIMITED = "permitted_time_limited"
    NOT_PERMITTED = "not_permitted"


class RtwCheckRequest(ContractModel):
    """Body of `POST /cases/{id}/rtw-check`. Lanyard never performs the check itself."""

    method: RtwMethod
    checked_at: AwareDatetime
    result: RtwResult
    reference: Annotated[str, StringConstraints(min_length=1, max_length=100)] = Field(
        description="The check's reference number or the share code used."
    )
    follow_up_date: date | None = Field(
        default=None, description="When a time-limited permission must be checked again."
    )

    @model_validator(mode="after")
    def _time_limited_needs_follow_up(self) -> Self:
        if self.result is RtwResult.PERMITTED_TIME_LIMITED and self.follow_up_date is None:
            raise ValueError("a time-limited result needs follow_up_date")
        return self


class RtwCheckRecord(RtwCheckRequest):
    """A recorded right-to-work check, with the user who performed it."""

    checked_by: UUID


class CorrectField(ContractModel):
    """A field correction, as forwarded to the workflow."""

    kind: Literal["correct_field"] = "correct_field"
    correction: FieldCorrection


class RecordRtwCheck(ContractModel):
    """A right-to-work check record, as forwarded to the workflow."""

    kind: Literal["record_rtw_check"] = "record_rtw_check"
    check: RtwCheckRecord


# ------------------------------------------------------------------------- action approval


class ApprovalVerdict(StrEnum):
    """A person's decision on one outbound action."""

    APPROVE = "approve"
    EDIT = "edit"
    REJECT = "reject"


class EmailEdit(ContractModel):
    """A reviewer's edit of a drafted email. Recipients cannot be edited (scope P7)."""

    subject: Annotated[str, StringConstraints(min_length=1, max_length=998)]
    body_text: Annotated[str, StringConstraints(min_length=1, max_length=50_000)]


class ApprovalDecision(ContractModel):
    """Body of `POST /approvals/{id}`: approve, edit or reject one outbound action."""

    decision: ApprovalVerdict
    edited_email: EmailEdit | None = Field(default=None, description="Required to edit.")
    reject_reason_code: ReasonCode | None = Field(default=None, description="Required to reject.")
    note: Note | None = None

    @model_validator(mode="after")
    def _decision_has_what_it_needs(self) -> Self:
        if (self.decision is ApprovalVerdict.EDIT) != (self.edited_email is not None):
            raise ValueError("edited_email is required for, and only allowed on, an edit")
        if (self.decision is ApprovalVerdict.REJECT) != (self.reject_reason_code is not None):
            raise ValueError("reject_reason_code is required for, and only allowed on, a reject")
        return self


class BatchApprovalRequest(ContractModel):
    """Body of `POST /approvals/batch`: approve many drafted candidate requests at once."""

    approval_ids: list[UUID] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        if len(set(self.approval_ids)) != len(self.approval_ids):
            raise ValueError("approval_ids must not repeat")
        return self


class DecideApproval(ContractModel):
    """An approval decision, as forwarded to the workflow to resume the action step."""

    kind: Literal["decide_approval"] = "decide_approval"
    approval_id: UUID
    batch_approval_id: UUID | None = Field(
        default=None, description="Set when the decision came from a batch approval."
    )
    decision: ApprovalDecision


ReviewDecision = Annotated[
    DecideReasons
    | AskForMore
    | Withdraw
    | RejectCase
    | AssignPlacement
    | SetDocumentType
    | FileAsSupporting
    | LeaveDocumentUnknown
    | CorrectField
    | RecordRtwCheck
    | DecideApproval
    | ReopenCase
    | RescanCase
    | RescanDocument
    | RunClientAction,
    Field(discriminator="kind"),
]
"""Every decision a person can send to a case, as carried by `case.review_decided`."""


# --------------------------------------------------------------------------- client sign-off


class SignoffVerdict(StrEnum):
    """Client HR's decision."""

    APPROVE = "approve"
    REJECT = "reject"


class SignoffDecision(ContractModel):
    """Body of `POST /signoff/{token}`. A rejection needs a comment."""

    decision: SignoffVerdict
    comment: Note | None = None

    @model_validator(mode="after")
    def _reject_needs_comment(self) -> Self:
        if self.decision is SignoffVerdict.REJECT and self.comment is None:
            raise ValueError("a rejection needs a comment")
        return self


__all__ = [
    "ApprovalDecision",
    "ApprovalVerdict",
    "AskForMore",
    "AssignPlacement",
    "BatchApprovalRequest",
    "CaseReviewDecision",
    "CopilotSuggestionSeen",
    "CorrectField",
    "DecideApproval",
    "DecideReasons",
    "DocumentRescanRequest",
    "EmailEdit",
    "FieldCorrection",
    "FieldPath",
    "FileAsSupporting",
    "LeaveDocumentUnknown",
    "ReasonDecision",
    "ReasonVerdict",
    "RecordRtwCheck",
    "RejectCase",
    "ReopenCase",
    "RescanCase",
    "RescanDocument",
    "RescanMode",
    "RescanRequest",
    "ReviewDecision",
    "RtwCheckRecord",
    "RtwCheckRequest",
    "RtwMethod",
    "RtwResult",
    "RunClientAction",
    "SetDocumentType",
    "SignoffDecision",
    "SignoffVerdict",
    "Withdraw",
]
