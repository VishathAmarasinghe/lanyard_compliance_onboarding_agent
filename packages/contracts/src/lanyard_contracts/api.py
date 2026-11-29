"""Request and response bodies of the `/v1` API (architecture section 18).

Decision bodies (review, corrections, right-to-work check, approvals, sign-off) are defined in
`lanyard_contracts.review`, because the API forwards them to the workflow as event payloads.
Errors use `application/problem+json` (RFC 9457); lists use cursor paging.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints

from lanyard_contracts.case import CaseState, CaseSummary, Priority
from lanyard_contracts.common import (
    SENSITIVE,
    ActionType,
    CaseId,
    ClientId,
    ContractModel,
    ContractType,
    Country,
    DocumentType,
    EmailAddress,
    EmailPurpose,
    KnowledgeScope,
    Note,
    PageNumber,
    ReasonCode,
    ShortText,
    Slug,
)
from lanyard_contracts.events import FailureReason, Recipient
from lanyard_contracts.settings import (
    ApprovalMode,
    ClientSettings,
    McpToolGrant,
    Requirement,
    RuleSet,
)

Cursor = Annotated[str, StringConstraints(min_length=1, max_length=500)]

WebUrl = Annotated[str, StringConstraints(max_length=2000, pattern=r"^https?://[^\s]+$")]


# ------------------------------------------------------------------------------------ errors


class FieldProblem(ContractModel):
    """One invalid field in a request."""

    path: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    message: Note


class Problem(ContractModel):
    """An error response (`application/problem+json`, RFC 9457)."""

    type: Annotated[str, StringConstraints(min_length=1, max_length=500)] = "about:blank"
    title: ShortText
    status: int = Field(ge=400, le=599)
    detail: Note | None = None
    instance: Annotated[str, StringConstraints(max_length=500)] | None = None
    errors: list[FieldProblem] = Field(default_factory=list)


class Accepted(ContractModel):
    """A 202 answer: the request was recorded and will be processed."""

    status: Literal["accepted"] = "accepted"
    id: UUID | None = Field(default=None, description="The record created, when there is one.")


class HealthResponse(ContractModel):
    """`GET /healthz`."""

    status: Literal["ok"] = "ok"


class ReadinessStatus(StrEnum):
    """Readiness of the API and each dependency."""

    OK = "ok"
    FAIL = "fail"


class ReadinessResponse(ContractModel):
    """`GET /readyz`: the API is ready only when every dependency is."""

    status: ReadinessStatus
    checks: dict[Slug, ReadinessStatus]


# -------------------------------------------------------------------------------------- auth


class UserRole(StrEnum):
    """Account roles (REVIEW C09). Client HR has no account; it uses signed links."""

    COORDINATOR = "coordinator"
    COMPLIANCE_LEAD = "compliance_lead"
    ADMIN = "admin"


class LoginRequest(ContractModel):
    """`POST /auth/login`."""

    email: EmailAddress
    password: Annotated[str, StringConstraints(min_length=1, max_length=256)] = Field(
        json_schema_extra=SENSITIVE
    )


class CurrentUser(ContractModel):
    """`GET /auth/me`. Coordinators see only their assigned clients (REVIEW G03)."""

    user_id: UUID
    email: EmailAddress
    display_name: ShortText
    role: UserRole
    client_ids: list[ClientId] = Field(
        description="Assigned clients; every client for admins and the compliance lead."
    )


class LoginResponse(ContractModel):
    """The session is in an httpOnly cookie; mutations send the CSRF token in a header."""

    user: CurrentUser
    csrf_token: Annotated[str, StringConstraints(min_length=16, max_length=200)]


# ------------------------------------------------------------------------------------ intake


class IntakeFileStatus(StrEnum):
    """What happened to a file when it arrived."""

    QUEUED_FOR_SCAN = "queued_for_scan"
    REJECTED_AT_INTAKE = "rejected_at_intake"


class IntakeFileReceipt(ContractModel):
    """One file of a manual upload or an email."""

    file_id: UUID
    filename: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    status: IntakeFileStatus
    reason: FailureReason | None = None


class UploadResponse(ContractModel):
    """`POST /intake/upload` (multipart): the upload and what happened to each file."""

    upload_id: UUID
    case_id: CaseId | None = None
    files: list[IntakeFileReceipt]


# ------------------------------------------------------------------------------------- cases


class InboxSort(StrEnum):
    """The inbox order (ADR-0046). `urgency`: triage first, then priority, start date, time left.
    `newest`: the newest case first."""

    URGENCY = "urgency"
    NEWEST = "newest"


class CaseListQuery(ContractModel):
    """Query parameters of `GET /cases`. The default order is urgency (`sort`)."""

    state: CaseState | None = None
    client_id: ClientId | None = None
    priority: Priority | None = None
    attention: bool = Field(
        default=False,
        description="Only cases that need a person: Needs review, triage, overdue sign-off.",
    )
    sort: InboxSort = InboxSort.URGENCY
    cursor: Cursor | None = None
    limit: int = Field(default=50, ge=1, le=100)


class CaseListResponse(ContractModel):
    """A page of the inbox."""

    items: list[CaseSummary]
    next_cursor: Cursor | None = None


class SignedUrlResponse(ContractModel):
    """`GET /cases/{id}/documents/{docId}/url`: a short-lived link to a clean file."""

    url: WebUrl
    expires_at: AwareDatetime


class ReopenRequest(ContractModel):
    """`POST /cases/{id}/reopen` (admin): the case returns to Checking."""

    reason: Note


class DecisionAccepted(ContractModel):
    """The answer to a review, correction, right-to-work or approval request."""

    status: Literal["accepted"] = "accepted"
    review_id: UUID
    case_id: CaseId


# --------------------------------------------------------------------------------- approvals


class ApprovalStatus(StrEnum):
    """Lifecycle of an outbound action waiting for a person."""

    PENDING = "pending"
    APPROVED = "approved"
    EDITED = "edited"
    REJECTED = "rejected"
    SENT = "sent"


class EmailPreview(ContractModel):
    """The drafted email, exactly as it would be sent."""

    to: list[EmailAddress] = Field(min_length=1)
    cc: list[EmailAddress] = Field(default_factory=list)
    subject: Annotated[str, StringConstraints(min_length=1, max_length=998)]
    body_text: Annotated[str, StringConstraints(min_length=1, max_length=50_000)]


class ApprovalSummary(ContractModel):
    """One outbound action waiting for approval."""

    approval_id: UUID
    case_id: CaseId
    client_id: ClientId | None = None
    candidate_name: ShortText | None = None
    action_type: ActionType
    email_purpose: EmailPurpose | None = None
    recipient: Recipient | None = None
    status: ApprovalStatus
    templated: bool = Field(
        description="Rendered from a candidate template, so it may be batch-approved."
    )
    batchable: bool = Field(
        default=False,
        description="A templated request to a candidate: it may join a batch approval (R16-4).",
    )
    summary: Note | None = Field(default=None, description="What the action does, in words.")
    preview: EmailPreview | None = None
    created_at: AwareDatetime
    decided_at: AwareDatetime | None = None


class ApprovalListQuery(ContractModel):
    """Query parameters of `GET /approvals`."""

    status: ApprovalStatus = ApprovalStatus.PENDING
    client_id: ClientId | None = None
    email_purpose: EmailPurpose | None = Field(
        default=None, description="The template (email purpose) to filter by."
    )
    case_id: CaseId | None = None
    cursor: Cursor | None = None
    limit: int = Field(default=50, ge=1, le=200)


class ApprovalListResponse(ContractModel):
    """`GET /approvals`."""

    items: list[ApprovalSummary]
    next_cursor: Cursor | None = None


class BatchApprovalResponse(ContractModel):
    """`POST /approvals/batch`: each approval keeps its own status and audit entry."""

    batch_approval_id: UUID
    approval_ids: list[UUID]


# ---------------------------------------------------------------------------------- sign-off


class SignoffDocument(ContractModel):
    """A document the client may see on the sign-off page."""

    document_id: UUID
    document_type: DocumentType
    filename: Annotated[str, StringConstraints(min_length=1, max_length=255)]


class SignoffView(ContractModel):
    """`GET /signoff/{token}`: only the summary and the documents this client may see."""

    case_id: CaseId
    client_name: ShortText
    candidate_name: ShortText
    role: ShortText
    start_date: date
    summary: list[Note] = Field(description="What was checked, in plain words.")
    documents: list[SignoffDocument]
    expires_at: AwareDatetime


# --------------------------------------------------------------------------------- batches


class BatchStatus(StrEnum):
    """Where a roster import is."""

    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class BatchRowStatus(StrEnum):
    """What became of one roster row (SPEC-19 R19-2)."""

    CASE_CREATED = "case_created"
    MERGED_DUPLICATE = "merged_duplicate"
    FLAGGED = "flagged"
    INVALID = "invalid"


class BatchSummary(ContractModel):
    """One roster import and its progress."""

    batch_id: UUID
    client_id: ClientId
    client_name: ShortText | None = None
    filename: Annotated[str, StringConstraints(max_length=255)] | None = None
    row_count: int = Field(ge=0)
    status: BatchStatus
    cases_created: int = Field(ge=0)
    merged: int = Field(ge=0)
    flagged: int = Field(ge=0)
    invalid: int = Field(ge=0)
    by_state: dict[CaseState, int] = Field(
        default_factory=dict, description="The batch's cases by their current state."
    )
    created_at: AwareDatetime
    completed_at: AwareDatetime | None = None


class BatchRow(ContractModel):
    """One roster row: the case it became, or why it did not become one."""

    row_number: int = Field(ge=1)
    status: BatchRowStatus
    display_name: ShortText | None = Field(
        default=None, description="The name on the row, as text (never evaluated)."
    )
    errors: list[Note] = Field(default_factory=list)
    flags: list[ReasonCode] = Field(default_factory=list)
    case_id: CaseId | None = None
    case_state: CaseState | None = None
    merged_into_row: int | None = Field(default=None, ge=1)
    returning: bool = Field(default=False, description="A contractor placed with us before.")


class BatchListResponse(ContractModel):
    """`GET /batches`."""

    items: list[BatchSummary]
    next_cursor: Cursor | None = None


class BatchDetail(BatchSummary):
    """`GET /batches/{id}`: the batch and every row."""

    rows: list[BatchRow]


# ---------------------------------------------------------------------------- audit samples


class AuditSample(ContractModel):
    """An automatic Ready sampled for a reviewer after the fact (REVIEW G37, R16-6)."""

    sample_id: UUID
    case_id: CaseId
    client_id: ClientId
    candidate_name: ShortText | None = None
    sampled_at: AwareDatetime
    verdict: Literal["correct", "wrong_ready"] | None = None


class AuditSampleList(ContractModel):
    """`GET /audit-samples`."""

    items: list[AuditSample]


# ------------------------------------------------------------------------------------ admin


class ClientSettingsResponse(ContractModel):
    """`GET /admin/clients/{id}/settings`. A `PUT` takes `ClientSettings` and saves a version."""

    version: int = Field(ge=1)
    effective_from: AwareDatetime
    settings: ClientSettings


class ClientRulesResponse(ContractModel):
    """`GET /admin/clients/{id}/rules`: the client's rule sets, newest version first."""

    client_id: ClientId
    rule_sets: list[RuleSet]


class IngestionStatus(StrEnum):
    """Where a policy document is in the scan and ingestion path."""

    SCANNING = "scanning"
    INGESTING = "ingesting"
    READY = "ready"
    FAILED = "failed"


class KnowledgeDocument(ContractModel):
    """A policy document version in the retrieval registry."""

    document_id: UUID
    scope: KnowledgeScope
    title: ShortText
    version: ShortText
    effective_date: date
    active: bool
    status: IngestionStatus
    uploaded_at: AwareDatetime


class KnowledgeDocumentList(ContractModel):
    """`GET /admin/knowledge`."""

    items: list[KnowledgeDocument]
    next_cursor: Cursor | None = None


class KnowledgePatch(ContractModel):
    """`PATCH /admin/knowledge/{id}`: activate or deactivate a version."""

    active: bool


class KnowledgeSearchRequest(ContractModel):
    """`POST /admin/knowledge/search`: try a retrieval query the way the agent would."""

    scope: KnowledgeScope
    query: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    country: Country | None = None
    contract_type: ContractType | None = None
    as_of: date | None = Field(default=None, description="Only rules in effect on this date.")


class RetrievedChunk(ContractModel):
    """A policy chunk returned by retrieval, with everything a citation needs (SPEC-13)."""

    chunk_id: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    scope: KnowledgeScope
    document_title: ShortText
    document_version: ShortText
    section_path: list[ShortText] = Field(default_factory=list)
    clause: Annotated[str, StringConstraints(min_length=1, max_length=100)] | None = None
    page: PageNumber | None = None
    effective_date: date
    text: Annotated[str, StringConstraints(min_length=1, max_length=20_000)]
    score: float


class KnowledgeSearchResponse(ContractModel):
    """Search results, or "no rule found" when nothing clears the rerank threshold."""

    no_rule_found: bool
    chunks: list[RetrievedChunk]


class ToolRisk(StrEnum):
    """What a tool can do (architecture section 9)."""

    READ = "read"
    CODE_CHECK = "code_check"
    DRAFT = "draft"
    SIGNAL = "signal"
    TERMINAL = "terminal"
    WRITE = "write"


class ToolInfo(ContractModel):
    """A tool in the registry and the clients it is enabled for."""

    name: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    description: Note
    version: ShortText
    risk: ToolRisk
    approval: ApprovalMode
    timeout_s: float = Field(gt=0)
    enabled_for: list[ClientId]


class ToolListResponse(ContractModel):
    """`GET /admin/tools`."""

    items: list[ToolInfo]


class ToolEnablementRequest(ContractModel):
    """`PUT /admin/tools/{name}/enablement`: switch a tool on or off for one client."""

    client_id: ClientId
    enabled: bool


class McpConnectionCreate(ContractModel):
    """`POST /admin/mcp`: register an MCP server. The credential is a reference, never a secret."""

    name: Slug
    url: WebUrl
    transport: Literal["streamable_http"] = "streamable_http"
    credential_ref: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = Field(
        default=None, description="Name of the credential in the secret store."
    )


class McpConnectionStatus(StrEnum):
    """State of an MCP connection."""

    REGISTERED = "registered"
    DISCOVERED = "discovered"
    DISABLED = "disabled"


class McpConnection(ContractModel):
    """A registered MCP server."""

    connection_id: UUID
    name: Slug
    url: WebUrl
    transport: Literal["streamable_http"] = "streamable_http"
    status: McpConnectionStatus
    created_at: AwareDatetime


class McpToolDescription(ContractModel):
    """A discovered MCP tool. The description is untrusted data, pinned by its hash."""

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,128}$")]
    description: Annotated[str, StringConstraints(max_length=10_000)]
    description_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    read_only: bool | None = Field(
        default=None, description="The server's own hint; write tools default to approval."
    )


class McpDiscoverResponse(ContractModel):
    """`POST /admin/mcp/{id}/discover`."""

    connection_id: UUID
    tools: list[McpToolDescription]


class McpAllowlistRequest(ContractModel):
    """`PUT /admin/mcp/{id}/allowlist`: the tools one client may use on this connection."""

    client_id: ClientId
    tools: list[McpToolGrant]


class McpToolGrantInfo(ContractModel):
    """One client's grant of a tool."""

    client_id: ClientId
    approval: ApprovalMode
    enabled: bool
    description_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class McpToolReview(ContractModel):
    """A discovered tool as the admin reviews it: the pinned text beside the current one."""

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,128}$")]
    description: Annotated[str, StringConstraints(max_length=10_000)] = Field(
        description="The current description: untrusted data, shown, never obeyed."
    )
    description_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    read_only: bool | None = None
    pinned_description: Annotated[str, StringConstraints(max_length=10_000)] | None = Field(
        default=None, description="The text an admin approved, when it differs from the current."
    )
    pinned_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    changed: bool = Field(
        default=False, description="The description changed since it was approved."
    )
    grants: list[McpToolGrantInfo] = Field(default_factory=list)


class McpConnectionDetail(McpConnection):
    """`GET /admin/mcp/{id}`: the connection and every discovered tool for review."""

    credential_ref: Annotated[str, StringConstraints(max_length=200)] | None = None
    discovered_at: AwareDatetime | None = None
    tools: list[McpToolReview] = Field(default_factory=list)


class McpConnectionList(ContractModel):
    """`GET /admin/mcp`."""

    items: list[McpConnection]


class ClientInfo(ContractModel):
    """A client in the admin list."""

    client_id: ClientId
    name: ShortText
    country: Country
    auto_approval: bool
    automation_enabled: bool
    settings_version: int = Field(ge=1)
    updated_at: AwareDatetime


class ClientListResponse(ContractModel):
    """`GET /admin/clients`."""

    items: list[ClientInfo]


class ClientCreate(ContractModel):
    """`POST /admin/clients`: a new client, started from an existing one (admin).

    The new client copies the starting client's thresholds, timers, approval rules, email
    templates, rule sets and tool switches, never its contacts, spreadsheet, Slack channel or MCP
    hand-offs: hand-off goes by email to `hr_contact`. Automation starts off, so every case goes
    to a person until an admin has checked the settings and switched it on.
    """

    client_id: ClientId = Field(
        description="A short lowercase id, e.g. 'acme'; it cannot be changed later."
    )
    name: ShortText
    country: Country
    copy_from: ClientId = Field(description="The existing client to start from.")
    hr_contact: EmailAddress = Field(description="Where hand-off and sign-off emails go.")
    hr_contact_name: ShortText | None = None


class KnowledgeChunkView(ContractModel):
    """One indexed chunk of a policy document, as the agent's search sees it."""

    index: int = Field(ge=0)
    section_path: list[ShortText] = Field(default_factory=list)
    clause: Annotated[str, StringConstraints(min_length=1, max_length=100)] | None = None
    page: PageNumber | None = None
    text: Annotated[str, StringConstraints(min_length=1, max_length=20_000)]


class KnowledgeDocumentFile(ContractModel):
    """A short-lived link to a policy document's original file."""

    url: WebUrl
    filename: ShortText
    media_type: ShortText
    expires_at: AwareDatetime


class KnowledgeDocumentContent(ContractModel):
    """`GET /admin/knowledge/{id}/content`: a policy version's original file (when one is
    stored) and its indexed text, chunk by chunk, in document order."""

    document_id: UUID
    scope: KnowledgeScope
    title: ShortText
    version: ShortText
    file: KnowledgeDocumentFile | None = None
    chunks: list[KnowledgeChunkView]


class ClientRulesUpdate(ContractModel):
    """`PUT /admin/clients/{id}/rules`: a new version of the client's rule set."""

    effective_date: date = Field(description="When the new version starts to apply.")
    requirements: list[Requirement] = Field(min_length=1)
    contract_type: ContractType | None = Field(
        default=None, description="Shown for context; requirements carry their contract types."
    )


class AutomationSwitch(ContractModel):
    """`PUT /admin/clients/{id}/automation`: the client's kill switch (architecture §21)."""

    automation_enabled: bool
    note: Note | None = None


class UserInfo(ContractModel):
    """An account in the admin list."""

    user_id: UUID
    email: EmailAddress
    display_name: ShortText
    role: UserRole
    active: bool
    client_ids: list[ClientId]
    last_login_at: AwareDatetime | None = None


class UserListResponse(ContractModel):
    """`GET /admin/users`."""

    items: list[UserInfo]


class UserCreate(ContractModel):
    """`POST /admin/users`."""

    email: EmailAddress
    display_name: ShortText
    role: UserRole
    password: Annotated[str, StringConstraints(min_length=12, max_length=256)] = Field(
        json_schema_extra=SENSITIVE
    )
    client_ids: list[ClientId] = Field(
        default_factory=list, description="For coordinators: the clients they may see."
    )


class UserUpdate(ContractModel):
    """`PUT /admin/users/{id}`: role, status and, for coordinators, assigned clients."""

    display_name: ShortText
    role: UserRole
    active: bool
    client_ids: list[ClientId] = Field(default_factory=list)


class KnowledgeUploadResponse(ContractModel):
    """`POST /admin/knowledge`: the policy file was taken onto the scan path (R20-3)."""

    upload_id: UUID
    files: list[IntakeFileReceipt]


# ------------------------------------------------------------------------------- mailbox


class MailboxStatus(StrEnum):
    """State of the agency's mailbox connection (SPEC-28, ADR-0045)."""

    NOT_CONNECTED = "not_connected"
    CONNECTED = "connected"
    NEEDS_RECONNECT = "needs_reconnect"


class EmailIntakeMode(StrEnum):
    """How inbound email reaches Lanyard (`EMAIL_MODE`)."""

    TEST = "test"
    PULL = "pull"
    PUSH = "push"


class MailboxConnectionView(ContractModel):
    """`GET /admin/mailbox`: the connected mailbox, as the Email page shows it. The stored
    sign-in itself is never part of any response."""

    status: MailboxStatus
    email_address: EmailAddress | None = None
    can_read: bool = False
    can_send: bool = False
    connected_at: AwareDatetime | None = None
    connected_by: ShortText | None = Field(
        default=None, description="Display name of the admin who connected it."
    )
    last_checked_at: AwareDatetime | None = None
    last_error: Note | None = Field(
        default=None, description="Why it needs reconnecting, in plain words."
    )
    watch_expires_at: AwareDatetime | None = None
    intake_mode: EmailIntakeMode
    oauth_configured: bool = Field(
        description="Whether sign-in with Google is set up on this server."
    )


class MailboxConnectResponse(ContractModel):
    """`POST /admin/mailbox/connect`: where to send the browser to approve access."""

    authorize_url: Annotated[
        str,
        StringConstraints(max_length=4000, pattern=r"^https://accounts\.google\.com/[^\s]+$"),
    ]


__all__ = [
    "Accepted",
    "ApprovalListQuery",
    "ApprovalListResponse",
    "ApprovalStatus",
    "ApprovalSummary",
    "AuditSample",
    "AuditSampleList",
    "AutomationSwitch",
    "BatchApprovalResponse",
    "BatchDetail",
    "BatchListResponse",
    "BatchRow",
    "BatchRowStatus",
    "BatchStatus",
    "BatchSummary",
    "CaseListQuery",
    "CaseListResponse",
    "ClientCreate",
    "ClientInfo",
    "ClientListResponse",
    "ClientRulesResponse",
    "ClientRulesUpdate",
    "ClientSettingsResponse",
    "CurrentUser",
    "DecisionAccepted",
    "EmailIntakeMode",
    "EmailPreview",
    "FieldProblem",
    "HealthResponse",
    "InboxSort",
    "IngestionStatus",
    "IntakeFileReceipt",
    "IntakeFileStatus",
    "KnowledgeChunkView",
    "KnowledgeDocument",
    "KnowledgeDocumentContent",
    "KnowledgeDocumentFile",
    "KnowledgeDocumentList",
    "KnowledgePatch",
    "KnowledgeSearchRequest",
    "KnowledgeSearchResponse",
    "KnowledgeUploadResponse",
    "LoginRequest",
    "LoginResponse",
    "MailboxConnectResponse",
    "MailboxConnectionView",
    "MailboxStatus",
    "McpAllowlistRequest",
    "McpConnection",
    "McpConnectionCreate",
    "McpConnectionDetail",
    "McpConnectionList",
    "McpConnectionStatus",
    "McpDiscoverResponse",
    "McpToolDescription",
    "McpToolGrantInfo",
    "McpToolReview",
    "Problem",
    "ReadinessResponse",
    "ReadinessStatus",
    "ReopenRequest",
    "RetrievedChunk",
    "SignedUrlResponse",
    "SignoffDocument",
    "SignoffView",
    "ToolEnablementRequest",
    "ToolInfo",
    "ToolListResponse",
    "ToolRisk",
    "UploadResponse",
    "UserCreate",
    "UserInfo",
    "UserListResponse",
    "UserRole",
    "UserUpdate",
]
