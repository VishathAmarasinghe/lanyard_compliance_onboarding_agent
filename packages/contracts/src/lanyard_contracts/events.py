"""Event payloads and their envelopes (architecture section 17, review addition R01-1).

One queue per event type, named after it. `Envelope` parses any message off the wire into the
right envelope class by its `type`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self, cast
from uuid import UUID, uuid4

from pydantic import (
    AwareDatetime,
    ConfigDict,
    Field,
    RootModel,
    StringConstraints,
    model_validator,
)

from lanyard_contracts.common import (
    ActionType,
    CaseId,
    ContractModel,
    EmailAddress,
    EmailPurpose,
    KnowledgeScope,
    MimeType,
    Note,
    ObjectKey,
    PageNumber,
    ScalarValue,
    Sha256,
    TenantId,
    Traceparent,
)
from lanyard_contracts.envelope import (
    CaseEnvelopeBase,
    EnvelopeBase,
    VersionedCaseEnvelopeBase,
)
from lanyard_contracts.intake import FileSource, UploadFile, UploadPurpose
from lanyard_contracts.review import ReviewDecision, SignoffDecision


class EventType(StrEnum):
    """Every message type; each is also the name of its queue."""

    SCAN_REQUESTED = "scan.requested"
    SCAN_PASSED = "scan.passed"
    SCAN_FAILED = "scan.failed"
    CASE_FILES_READY = "case.files_ready"
    CASE_REVIEW_DECIDED = "case.review_decided"
    CASE_SIGNOFF_DECIDED = "case.signoff_decided"
    CASE_TIMER_FIRED = "case.timer_fired"
    ACTION_REQUESTED = "action.requested"
    INGEST_REQUESTED = "ingest.requested"
    KNOWLEDGE_CHAT_REQUESTED = "knowledge.chat.requested"
    CASE_CHAT_REQUESTED = "case.chat.requested"
    RULES_DRAFT_REQUESTED = "rules.draft.requested"
    MCP_REVIEW_REQUESTED = "mcp.review.requested"


# ------------------------------------------------------------------------------------ scanning


class ScanRequested(ContractModel):
    """Scan one file from the quarantine bucket."""

    file: UploadFile
    quarantine_key: ObjectKey
    expected_file_count: int = Field(
        ge=0, description="Files in the upload as received, not counting archive members."
    )
    client_id: KnowledgeScope | None = Field(
        default=None, description="For policy uploads: the client, or 'shared'."
    )

    @model_validator(mode="after")
    def _scope_only_for_policies(self) -> Self:
        is_policy = self.file.purpose is UploadPurpose.POLICY
        if is_policy and self.client_id is None:
            raise ValueError("a policy upload needs client_id (a client or 'shared')")
        if not is_policy and self.client_id is not None:
            raise ValueError("client_id is only allowed on policy uploads")
        return self


class FailureReason(StrEnum):
    """Why a file was refused. Closed list: anything else is a scanner error and retries."""

    INFECTED = "infected"
    ENCRYPTED = "encrypted"
    UNSUPPORTED = "unsupported"
    TOO_LARGE = "too_large"
    CORRUPT = "corrupt"
    MACRO = "macro"
    ACTIVE_CONTENT = "active_content"
    ARCHIVE_LIMIT = "archive_limit"
    REJECTED_AT_INTAKE = "rejected_at_intake"


class ImageQuality(ContractModel):
    """Image-quality hints for the confidence function (SPEC-07 R07-4, SPEC-11)."""

    width_px: int = Field(ge=1)
    height_px: int = Field(ge=1)
    blur_score: float = Field(ge=0, description="Variance of the Laplacian; lower is blurrier.")
    mean_brightness: float = Field(ge=0, le=255, description="Mean grey level, 0 to 255.")


class _VerdictBase(ContractModel):
    file_id: UUID
    filename: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    sha256: Sha256
    source: FileSource
    parent_file_id: UUID | None = None
    name_mismatch: bool = Field(
        default=False, description="The file name claims a different type than the content."
    )


class PassedVerdict(_VerdictBase):
    """A file that passed every check; its clean copy is in the clean bucket."""

    status: Literal["passed"] = "passed"
    clean_key: ObjectKey
    true_type: MimeType
    page_count: PageNumber | None = Field(
        default=None, description="Pages for PDFs and documents; 1 for images; none for CSV."
    )
    image_quality: ImageQuality | None = None


class FailedVerdict(_VerdictBase):
    """A refused file. It stays in quarantine and never reaches the clean bucket."""

    status: Literal["failed"] = "failed"
    reason: FailureReason
    true_type: MimeType | None = None
    detail: Note | None = Field(
        default=None, description="Internal detail for staff; never sent to the candidate."
    )


FileVerdict = Annotated[PassedVerdict | FailedVerdict, Field(discriminator="status")]


class ScanPassed(ContractModel):
    """One file passed the scan."""

    upload_id: UUID
    purpose: UploadPurpose
    verdict: PassedVerdict


class ScanFailed(ContractModel):
    """One file was refused."""

    upload_id: UUID
    purpose: UploadPurpose
    verdict: FailedVerdict


class FilesReady(ContractModel):
    """Every file of a case upload is settled. Valid with no files (an email with no attachment)."""

    upload_id: UUID
    inbound_email_id: UUID | None = Field(
        default=None, description="The email the files came with; none for a manual upload."
    )
    message_id: Annotated[str, StringConstraints(min_length=1, max_length=998)] | None = Field(
        default=None, description="That email's Message-ID, for thread matching."
    )
    verdicts: list[FileVerdict] = Field(default_factory=list)

    @model_validator(mode="after")
    def _email_reference_complete(self) -> Self:
        if (self.inbound_email_id is None) != (self.message_id is None):
            raise ValueError("inbound_email_id and message_id are set together or not at all")
        return self


class IngestRequested(ContractModel):
    """A policy upload is settled: index the files that passed the scan (REVIEW C12), and record
    every verdict on the upload, so a refused policy shows as refused rather than still scanning.
    Sent even when no file passed."""

    upload_id: UUID
    client_id: KnowledgeScope
    files: list[PassedVerdict] = Field(
        default_factory=list, description="Files that passed the scan: these are indexed."
    )
    refused: list[FailedVerdict] = Field(
        default_factory=list,
        description="Files the scan refused: recorded on the upload, never read.",
    )

    @model_validator(mode="after")
    def _some_file(self) -> Self:
        if not self.files and not self.refused:
            raise ValueError("an ingest request names at least one file")
        return self


# ------------------------------------------------------------------------- people and timers


class ReviewDecided(ContractModel):
    """A person decided something on a case; the workflow resumes the paused thread with it."""

    review_id: UUID
    reviewer_id: UUID
    decided_at: AwareDatetime
    decision: ReviewDecision


class SignoffDecided(ContractModel):
    """Client HR approved or rejected through a signed, single-use link."""

    token_id: UUID
    decided_at: AwareDatetime
    signer_email: EmailAddress | None = None
    decision: SignoffDecision


class TimerKind(StrEnum):
    """What a scheduled job is for (architecture section 8, SPEC-18)."""

    REMINDER = "reminder"
    CHASE_LIMIT = "chase_limit"
    REVIEW_TIMEOUT = "review_timeout"
    SIGNOFF_TIMEOUT = "signoff_timeout"
    PENDING_DEADLINE = "pending_deadline"
    START_DATE_ESCALATION = "start_date_escalation"
    PLACEMENT_STARTED = "placement_started"
    RETENTION = "retention"


class TimerFired(ContractModel):
    """A scheduled job is due; it resumes the case's thread."""

    job_id: UUID
    kind: TimerKind
    fire_at: AwareDatetime


# ------------------------------------------------------------------------------------ actions


class Recipient(StrEnum):
    """Who an outbound email is for. Only addresses already on the case are allowed."""

    CANDIDATE = "candidate"
    CLIENT_HR = "client_hr"


class SaveRecordAction(ContractModel):
    """Write the final case record to the placement."""

    type: Literal[ActionType.SAVE_RECORD] = ActionType.SAVE_RECORD
    placement_id: UUID


class SendEmailAction(ContractModel):
    """Send an approved email, threaded onto the case's conversation."""

    type: Literal[ActionType.SEND_EMAIL] = ActionType.SEND_EMAIL
    purpose: EmailPurpose
    recipient: Recipient
    to: list[EmailAddress] = Field(min_length=1)
    cc: list[EmailAddress] = Field(default_factory=list)
    subject: Annotated[str, StringConstraints(min_length=1, max_length=998)]
    body_text: Annotated[str, StringConstraints(min_length=1, max_length=50_000)]
    in_reply_to: Annotated[str, StringConstraints(min_length=1, max_length=998)] | None = None
    references: list[Annotated[str, StringConstraints(min_length=1, max_length=998)]] = Field(
        default_factory=list
    )
    provider_thread_id: Annotated[str, StringConstraints(min_length=1, max_length=998)] | None = (
        None
    )


class NotifySlackAction(ContractModel):
    """Post a message to a Slack channel. The text is masked before it is sent."""

    type: Literal[ActionType.NOTIFY_SLACK] = ActionType.NOTIFY_SLACK
    channel: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    text: Annotated[str, StringConstraints(min_length=1, max_length=4000)]


class AppendSheetRowAction(ContractModel):
    """Append one row to the client's spreadsheet; every cell is written as text."""

    type: Literal[ActionType.APPEND_SHEET_ROW] = ActionType.APPEND_SHEET_ROW
    cells: list[Annotated[str, StringConstraints(max_length=1000)]] = Field(min_length=1)


class UpdateClientSystemAction(ContractModel):
    """Call an allow-listed tool on the client's MCP server."""

    type: Literal[ActionType.UPDATE_CLIENT_SYSTEM] = ActionType.UPDATE_CLIENT_SYSTEM
    connection_id: UUID
    tool_name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,128}$")]
    arguments: dict[str, ScalarValue] = Field(default_factory=dict)


ActionParams = Annotated[
    SaveRecordAction
    | SendEmailAction
    | NotifySlackAction
    | AppendSheetRowAction
    | UpdateClientSystemAction,
    Field(discriminator="type"),
]


class ActionRequested(ContractModel):
    """Run one outbound action. The envelope's idempotency key makes a retry harmless."""

    action_id: UUID
    approval_id: UUID | None = Field(
        default=None, description="The approval that released the action, when one was needed."
    )
    action: ActionParams


class KnowledgeChatRequested(ContractModel):
    """Answer one knowledge-test question (SPEC-31, ADR-0048). The question, context and the
    selected document versions are read from `knowledge_chat_turns`, never from the message.
    `kind: feedback` sends the turn's stored feedback to Langfuse as a score instead."""

    conversation_id: UUID
    turn_id: UUID
    kind: Literal["answer", "feedback"] = "answer"


class CaseChatRequested(ContractModel):
    """Answer one copilot question on a case (SPEC-35, ADR-0054). The question and the case are
    read from the stored turn, never from the message. `kind: feedback` sends the turn's stored
    feedback to Langfuse as a score; `kind: action` records a confirmed or cancelled card on the
    turn's trace."""

    conversation_id: UUID
    turn_id: UUID
    kind: Literal["answer", "feedback", "action"] = "answer"
    action_id: UUID | None = Field(default=None, description="Set for `kind: action`.")


class RuleDraftRequested(ContractModel):
    """Draft a client's rules from its policy (SPEC-36, ADR-0055). The client and the policy
    versions are read from `rule_drafts`, never from the message. `kind: score` sends the share
    of drafted requirements a person saved unchanged to Langfuse, on the draft's trace."""

    draft_id: UUID
    kind: Literal["draft", "score"] = "draft"


class McpReviewRequested(ContractModel):
    """Review an MCP connection's new or changed tools with AI (SPEC-32, ADR-0051). The tools
    are read from `mcp_tools`, never from the message; an empty list means every tool whose
    review is pending."""

    connection_id: UUID
    tool_ids: list[UUID] = Field(default_factory=list, max_length=200)


# ---------------------------------------------------------------------------------- envelopes


class ScanRequestedEnvelope(EnvelopeBase):
    """Envelope for `scan.requested`."""

    type: Literal[EventType.SCAN_REQUESTED] = EventType.SCAN_REQUESTED
    payload: ScanRequested


class ScanPassedEnvelope(EnvelopeBase):
    """Envelope for `scan.passed`."""

    type: Literal[EventType.SCAN_PASSED] = EventType.SCAN_PASSED
    payload: ScanPassed


class ScanFailedEnvelope(EnvelopeBase):
    """Envelope for `scan.failed`."""

    type: Literal[EventType.SCAN_FAILED] = EventType.SCAN_FAILED
    payload: ScanFailed


class FilesReadyEnvelope(EnvelopeBase):
    """Envelope for `case.files_ready`; `case_id` is set when a manual upload names a case."""

    type: Literal[EventType.CASE_FILES_READY] = EventType.CASE_FILES_READY
    payload: FilesReady


class ReviewDecidedEnvelope(VersionedCaseEnvelopeBase):
    """Envelope for `case.review_decided`."""

    type: Literal[EventType.CASE_REVIEW_DECIDED] = EventType.CASE_REVIEW_DECIDED
    payload: ReviewDecided


class SignoffDecidedEnvelope(VersionedCaseEnvelopeBase):
    """Envelope for `case.signoff_decided`."""

    type: Literal[EventType.CASE_SIGNOFF_DECIDED] = EventType.CASE_SIGNOFF_DECIDED
    payload: SignoffDecided


class TimerFiredEnvelope(VersionedCaseEnvelopeBase):
    """Envelope for `case.timer_fired`."""

    type: Literal[EventType.CASE_TIMER_FIRED] = EventType.CASE_TIMER_FIRED
    payload: TimerFired


class ActionRequestedEnvelope(CaseEnvelopeBase):
    """Envelope for `action.requested`."""

    type: Literal[EventType.ACTION_REQUESTED] = EventType.ACTION_REQUESTED
    payload: ActionRequested


class IngestRequestedEnvelope(EnvelopeBase):
    """Envelope for `ingest.requested`."""

    type: Literal[EventType.INGEST_REQUESTED] = EventType.INGEST_REQUESTED
    payload: IngestRequested


class KnowledgeChatRequestedEnvelope(EnvelopeBase):
    """Envelope for `knowledge.chat.requested`."""

    type: Literal[EventType.KNOWLEDGE_CHAT_REQUESTED] = EventType.KNOWLEDGE_CHAT_REQUESTED
    payload: KnowledgeChatRequested


class CaseChatRequestedEnvelope(EnvelopeBase):
    """Envelope for `case.chat.requested`."""

    type: Literal[EventType.CASE_CHAT_REQUESTED] = EventType.CASE_CHAT_REQUESTED
    payload: CaseChatRequested


class RuleDraftRequestedEnvelope(EnvelopeBase):
    """Envelope for `rules.draft.requested`."""

    type: Literal[EventType.RULES_DRAFT_REQUESTED] = EventType.RULES_DRAFT_REQUESTED
    payload: RuleDraftRequested


class McpReviewRequestedEnvelope(EnvelopeBase):
    """Envelope for `mcp.review.requested`."""

    type: Literal[EventType.MCP_REVIEW_REQUESTED] = EventType.MCP_REVIEW_REQUESTED
    payload: McpReviewRequested


AnyEnvelope = Annotated[
    ScanRequestedEnvelope
    | ScanPassedEnvelope
    | ScanFailedEnvelope
    | FilesReadyEnvelope
    | ReviewDecidedEnvelope
    | SignoffDecidedEnvelope
    | TimerFiredEnvelope
    | ActionRequestedEnvelope
    | IngestRequestedEnvelope
    | KnowledgeChatRequestedEnvelope
    | CaseChatRequestedEnvelope
    | RuleDraftRequestedEnvelope
    | McpReviewRequestedEnvelope,
    Field(discriminator="type"),
]


class Envelope(RootModel[AnyEnvelope]):
    """Any message on the wire, parsed into its envelope class by `type`."""

    model_config = ConfigDict(frozen=True)


EventPayload = (
    ScanRequested
    | ScanPassed
    | ScanFailed
    | FilesReady
    | ReviewDecided
    | SignoffDecided
    | TimerFired
    | ActionRequested
    | IngestRequested
    | KnowledgeChatRequested
    | CaseChatRequested
    | RuleDraftRequested
    | McpReviewRequested
)

_ENVELOPE_FOR_PAYLOAD: dict[type[ContractModel], type[EnvelopeBase]] = {
    ScanRequested: ScanRequestedEnvelope,
    ScanPassed: ScanPassedEnvelope,
    ScanFailed: ScanFailedEnvelope,
    FilesReady: FilesReadyEnvelope,
    ReviewDecided: ReviewDecidedEnvelope,
    SignoffDecided: SignoffDecidedEnvelope,
    TimerFired: TimerFiredEnvelope,
    ActionRequested: ActionRequestedEnvelope,
    IngestRequested: IngestRequestedEnvelope,
    KnowledgeChatRequested: KnowledgeChatRequestedEnvelope,
    CaseChatRequested: CaseChatRequestedEnvelope,
    RuleDraftRequested: RuleDraftRequestedEnvelope,
    McpReviewRequested: McpReviewRequestedEnvelope,
}


def parse_envelope(data: str | bytes) -> AnyEnvelope:
    """Parse a raw message body into its typed envelope; raises `ValidationError` if invalid."""
    return Envelope.model_validate_json(data).root


def build_envelope(
    payload: EventPayload,
    *,
    tenant_id: TenantId,
    idempotency_key: str,
    case_id: CaseId | None = None,
    expected_case_version: int | None = None,
    traceparent: Traceparent | None = None,
    message_id: UUID | None = None,
    occurred_at: datetime | None = None,
) -> AnyEnvelope:
    """Wrap a payload in the envelope for its event type, with a fresh ID and timestamp."""
    envelope_cls = _ENVELOPE_FOR_PAYLOAD[type(payload)]
    envelope = envelope_cls.model_validate(
        {
            "message_id": message_id or uuid4(),
            "tenant_id": tenant_id,
            "case_id": case_id,
            "expected_case_version": expected_case_version,
            "occurred_at": occurred_at or datetime.now(UTC),
            "traceparent": traceparent,
            "idempotency_key": idempotency_key,
            "payload": payload,
        }
    )
    return cast(AnyEnvelope, envelope)


__all__ = [
    "ActionParams",
    "ActionRequested",
    "ActionRequestedEnvelope",
    "AnyEnvelope",
    "AppendSheetRowAction",
    "CaseChatRequested",
    "CaseChatRequestedEnvelope",
    "Envelope",
    "EventPayload",
    "EventType",
    "FailedVerdict",
    "FailureReason",
    "FileVerdict",
    "FilesReady",
    "FilesReadyEnvelope",
    "ImageQuality",
    "IngestRequested",
    "IngestRequestedEnvelope",
    "KnowledgeChatRequested",
    "KnowledgeChatRequestedEnvelope",
    "McpReviewRequested",
    "McpReviewRequestedEnvelope",
    "NotifySlackAction",
    "PassedVerdict",
    "Recipient",
    "ReviewDecided",
    "ReviewDecidedEnvelope",
    "RuleDraftRequested",
    "RuleDraftRequestedEnvelope",
    "SaveRecordAction",
    "ScanFailed",
    "ScanFailedEnvelope",
    "ScanPassed",
    "ScanPassedEnvelope",
    "ScanRequested",
    "ScanRequestedEnvelope",
    "SendEmailAction",
    "SignoffDecided",
    "SignoffDecidedEnvelope",
    "TimerFired",
    "TimerFiredEnvelope",
    "TimerKind",
    "UpdateClientSystemAction",
    "build_envelope",
    "parse_envelope",
]
