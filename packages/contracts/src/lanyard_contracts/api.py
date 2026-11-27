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
    ShortText,
    Slug,
)
from lanyard_contracts.events import FailureReason, Recipient
from lanyard_contracts.settings import ApprovalMode, ClientSettings, McpToolGrant, RuleSet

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


class CaseListQuery(ContractModel):
    """Query parameters of `GET /cases`. The default order is urgency: priority, start date."""

    state: CaseState | None = None
    client_id: ClientId | None = None
    priority: Priority | None = None
    attention: bool = Field(
        default=False,
        description="Only cases that need a person: Needs review, triage, overdue sign-off.",
    )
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
    action_type: ActionType
    email_purpose: EmailPurpose | None = None
    recipient: Recipient | None = None
    status: ApprovalStatus
    templated: bool = Field(
        description="Rendered from a candidate template, so it may be batch-approved."
    )
    preview: EmailPreview | None = None
    created_at: AwareDatetime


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


__all__ = [
    "Accepted",
    "ApprovalListResponse",
    "ApprovalStatus",
    "ApprovalSummary",
    "BatchApprovalResponse",
    "CaseListQuery",
    "CaseListResponse",
    "ClientRulesResponse",
    "ClientSettingsResponse",
    "CurrentUser",
    "DecisionAccepted",
    "EmailPreview",
    "FieldProblem",
    "HealthResponse",
    "IngestionStatus",
    "IntakeFileReceipt",
    "IntakeFileStatus",
    "KnowledgeDocument",
    "KnowledgeDocumentList",
    "KnowledgePatch",
    "KnowledgeSearchRequest",
    "KnowledgeSearchResponse",
    "LoginRequest",
    "LoginResponse",
    "McpAllowlistRequest",
    "McpConnection",
    "McpConnectionCreate",
    "McpConnectionStatus",
    "McpDiscoverResponse",
    "McpToolDescription",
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
    "UserRole",
]
