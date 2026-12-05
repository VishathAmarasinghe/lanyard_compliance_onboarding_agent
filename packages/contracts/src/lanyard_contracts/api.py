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
from lanyard_contracts.rule_drafts import RuleSetProvenance
from lanyard_contracts.settings import (
    ApprovalMode,
    ClientSettings,
    HandoffDestination,
    McpToolGrant,
    Requirement,
    RuleLayer,
    RuleSet,
    Tone,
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
    SUPERSEDED = "superseded"  # a newer draft of the same request replaced it (SPEC-30)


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
    provenance: list[RuleSetProvenance] = Field(
        default_factory=list,
        description="Versions saved from a rule draft: the draft, its policies and who saved it.",
    )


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


class ToolStateSource(StrEnum):
    """Why a tool is on or off for a client (SPEC-30 build 3)."""

    ALWAYS_ON = "always_on"  # the registry turns it on for every client
    CLIENT_SETTINGS = "client_settings"  # the client's settings decide (`enabled_tools`)
    OVERRIDE = "override"  # an admin switched it on or off for this client


class ToolClientState(ContractModel):
    """A tool's effective state for one client, by the same rule as `ToolRegistry.enabled`."""

    client_id: ClientId
    effective: bool
    source: ToolStateSource
    locked: bool = Field(description="The agent cannot work without it; it has no switch.")


class ToolInfo(ContractModel):
    """A tool in the registry and its effective state for each client."""

    name: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    description: Note
    version: ShortText
    risk: ToolRisk
    approval: ApprovalMode
    timeout_s: float = Field(gt=0)
    locked: bool = False
    enabled_for: list[ClientId] = Field(
        description="The clients the tool is effectively on for (derived from `clients`)."
    )
    clients: list[ToolClientState] = Field(default_factory=list)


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
    """`POST /admin/clients`: a new client from agency defaults (admin, SPEC-31).

    Everything else comes from `config/shared/client-defaults.yaml`: automation off, every
    outbound action needs approval, hand-off by email to `hr_contact`. No templates and no client
    rule set are created; email uses the built-in templates in the chosen tone.
    """

    client_id: ClientId = Field(
        description="A short lowercase id, e.g. 'acme'; it cannot be changed later."
    )
    name: ShortText
    country: Country
    hr_contact: EmailAddress = Field(description="Where hand-off and sign-off emails go.")
    hr_contact_name: ShortText | None = None
    tone: Tone = Tone.FRIENDLY


class ClientContactKind(StrEnum):
    """Who a client contact is. Any contact may send a roster."""

    HIRING_MANAGER = "hiring_manager"
    HR = "hr"
    DELIVERY_MANAGER = "delivery_manager"


class ClientContact(ContractModel):
    """A person at a client who emails the agency (`/admin/clients/{id}/contacts`)."""

    email: EmailAddress
    name: ShortText
    kind: ClientContactKind
    created_at: AwareDatetime | None = None


class ClientContactList(ContractModel):
    """`GET /admin/clients/{id}/contacts`."""

    items: list[ClientContact]


class EmailTemplateView(ContractModel):
    """One email purpose: the client's custom wording, or the built-in default in its tone."""

    purpose: EmailPurpose
    custom: bool
    subject: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    body: Annotated[str, StringConstraints(min_length=1, max_length=10_000)]
    default_subject: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    default_body: Annotated[str, StringConstraints(min_length=1, max_length=10_000)]
    content_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None


class ClientTemplatesResponse(ContractModel):
    """`GET /admin/clients/{id}/templates`: every editable purpose and the allowed placeholders."""

    client_id: ClientId
    tone: Tone
    placeholders: list[Slug]
    items: list[EmailTemplateView]


class EmailTemplateUpdate(ContractModel):
    """One purpose: custom wording, or `custom: false` to go back to the default."""

    purpose: EmailPurpose
    custom: bool
    subject: Annotated[str, StringConstraints(min_length=1, max_length=300)] | None = None
    body: Annotated[str, StringConstraints(min_length=1, max_length=10_000)] | None = None


class ClientTemplatesUpdate(ContractModel):
    """`PUT /admin/clients/{id}/templates`."""

    items: list[EmailTemplateUpdate] = Field(min_length=1)


class HandoffTestRequest(ContractModel):
    """`POST /admin/clients/{id}/handoff-test`: send a synthetic message to one destination."""

    destination: HandoffDestination


class HandoffTestResponse(ContractModel):
    """What the destination said; `ok: false` carries a plain reason."""

    destination: HandoffDestination
    ok: bool
    detail: Annotated[str, StringConstraints(max_length=500)] = ""


# ------------------------------------------------------------------------------------- people


class PlacementStatus(StrEnum):
    """A placement's status. `completed` is shown as "Ended"."""

    ACTIVE = "active"
    READY = "ready"
    STARTED = "started"
    COMPLETED = "completed"
    WITHDRAWN = "withdrawn"


class IdentityKind(StrEnum):
    """Which identity number a person gave."""

    NIC = "nic"
    PASSPORT = "passport"


IdentityNumber = Annotated[
    str, StringConstraints(min_length=5, max_length=20, pattern=r"^[A-Za-z0-9]+$")
]


class PlacementCreate(ContractModel):
    """A placement: one person at one client for one role and start date."""

    client_id: ClientId
    role: ShortText
    contract_type: ContractType = ContractType.CONTRACTOR
    start_date: date
    end_date: date | None = None


class PlacementUpdate(ContractModel):
    """`PATCH /placements/{id}`: only the fields given change."""

    role: ShortText | None = None
    contract_type: ContractType | None = None
    start_date: date | None = None
    end_date: date | None = None
    status: PlacementStatus | None = None


class PersonCreate(ContractModel):
    """`POST /people`: a candidate with a first placement. The identity number is encrypted and
    keyed-hashed by the workflow, as a roster row is (SPEC-31)."""

    full_name: ShortText
    email: EmailAddress | None = None
    phone: Annotated[str, StringConstraints(min_length=3, max_length=40)] | None = None
    identity_kind: IdentityKind | None = None
    identity_number: IdentityNumber | None = Field(default=None, json_schema_extra=SENSITIVE)
    placement: PlacementCreate


class PersonUpdate(ContractModel):
    """`PATCH /people/{id}`: contact details. Identity numbers are never changed here."""

    full_name: ShortText | None = None
    email: EmailAddress | None = None
    phone: Annotated[str, StringConstraints(min_length=3, max_length=40)] | None = None


class PlacementInfo(ContractModel):
    """A placement on the person view."""

    placement_id: UUID
    external_ref: ShortText
    client_id: ClientId
    client_name: ShortText
    role: ShortText
    contract_type: ContractType
    country: Country
    start_date: date
    end_date: date | None = None
    status: PlacementStatus
    previous_placement_id: UUID | None = None


class PersonCase(ContractModel):
    """A case of the person."""

    case_id: CaseId
    state: CaseState
    client_id: ClientId | None = None
    placement_id: UUID | None = None
    updated_at: AwareDatetime


class PersonSummary(ContractModel):
    """A row of the People table: the person and their latest placement."""

    person_id: UUID
    full_name: ShortText
    email: EmailAddress | None = None
    client_id: ClientId | None = None
    client_name: ShortText | None = None
    role: ShortText | None = None
    start_date: date | None = None
    placement_status: PlacementStatus | None = None
    case_id: CaseId | None = None
    case_state: CaseState | None = None
    placements: int = Field(ge=0)


class PersonListResponse(ContractModel):
    """`GET /people`."""

    items: list[PersonSummary]


class PersonDetail(ContractModel):
    """`GET /people/{id}`: identity numbers are shown masked (last three characters)."""

    person_id: UUID
    external_ref: ShortText
    full_name: ShortText
    email: EmailAddress | None = None
    phone: ShortText | None = None
    nic_masked: ShortText | None = None
    passport_masked: ShortText | None = None
    placements: list[PlacementInfo]
    cases: list[PersonCase]
    created_at: AwareDatetime


class PeopleImportStatus(StrEnum):
    """Where a People CSV import is: the file is scanned first, like any upload."""

    SCANNING = "scanning"
    COMPLETED = "completed"
    FAILED = "failed"


class PeopleImportResponse(ContractModel):
    """`POST /people/import`: the batch the file became, on the Batches page. The counts are
    final once `status` is `completed`; while the file is still being scanned they are zero."""

    batch_id: UUID
    status: PeopleImportStatus = PeopleImportStatus.COMPLETED
    rows: int = Field(ge=0)
    placements: int = Field(ge=0)
    merged: int = Field(ge=0)
    flagged: int = Field(ge=0)
    invalid: int = Field(ge=0)


class PeopleRpcOp(StrEnum):
    """What the API asks the workflow to do over `rpc.people` (SPEC-31, ADR-0048)."""

    CREATE = "create"
    ADD_PLACEMENT = "add_placement"
    UPDATE_PERSON = "update_person"
    UPDATE_PLACEMENT = "update_placement"
    MASKED = "masked"


class PeopleRpcRequest(ContractModel):
    """`rpc.people`: one write (or the masked identity numbers) for a person. The API has
    already checked the user may see the client; the workflow holds the identity keys."""

    op: PeopleRpcOp
    person_id: UUID | None = None
    placement_id: UUID | None = None
    person: PersonCreate | None = None
    placement: PlacementCreate | None = None
    person_update: PersonUpdate | None = None
    placement_update: PlacementUpdate | None = None


class PeopleRpcResult(ContractModel):
    """The answer to `rpc.people`."""

    person_id: UUID
    placement_id: UUID | None = None
    returning: bool = Field(
        default=False, description="The identity number matched a person already on file."
    )
    nic_masked: ShortText | None = None
    passport_masked: ShortText | None = None


# -------------------------------------------------------------------------------- shared rules


class SharedRulesUpdate(ContractModel):
    """`PUT /admin/rules/shared`: a new version of the country or the agency layer."""

    layer: Literal[RuleLayer.COUNTRY, RuleLayer.AGENCY]
    country: Country | None = Field(default=None, description="Required for the country layer.")
    effective_date: date
    requirements: list[Requirement] = Field(min_length=1)


class RuleSetHistory(ContractModel):
    """`GET /admin/rules/history`: every version of one layer, newest first."""

    items: list[RuleSet]


# ----------------------------------------------------------------------------- knowledge chat


class KnowledgeChatContext(ContractModel):
    """What the knowledge agent answers for: a client (or shared only), country, contract type
    and the date the rules must be in effect on."""

    client_id: ClientId | None = Field(default=None, description="None: shared policies only.")
    country: Country | None = None
    contract_type: ContractType | None = None
    as_of: date


class KnowledgeChatRequest(ContractModel):
    """`POST /admin/knowledge/chat`: one question. A new context or selection starts a new
    conversation (no `conversation_id`)."""

    conversation_id: UUID | None = None
    message: Annotated[str, StringConstraints(min_length=2, max_length=2000)]
    context: KnowledgeChatContext
    document_ids: list[UUID] = Field(
        min_length=1, max_length=200, description="The selected policy versions."
    )


class KnowledgeChatAccepted(ContractModel):
    """`202`: the turn is queued; `knowledge_chat.changed` frames follow on the stream."""

    conversation_id: UUID
    turn_id: UUID


class KnowledgeChatStatus(StrEnum):
    """Where a turn is."""

    QUEUED = "queued"
    RUNNING = "running"
    ANSWERED = "answered"
    NO_ANSWER = "no_answer"
    FAILED = "failed"


class KnowledgeChatStepKind(StrEnum):
    """What a step of the "What I did" trail was."""

    RULES = "rules"
    SEARCH = "search"
    READ = "read"
    MODEL = "model"
    CHECK = "check"


class KnowledgeChatStep(ContractModel):
    """One line of the "What I did" trail."""

    seq: int = Field(ge=0)
    kind: KnowledgeChatStepKind
    label: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    detail: Annotated[str, StringConstraints(max_length=2000)] | None = None
    created_at: AwareDatetime


class KnowledgeCitation(ContractModel):
    """A passage an answer rests on."""

    chunk_id: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    document_id: UUID | None = None
    document_title: ShortText
    document_version: ShortText
    section_path: list[ShortText] = Field(default_factory=list)
    clause: Annotated[str, StringConstraints(min_length=1, max_length=100)] | None = None
    page: PageNumber | None = None
    chunk_index: int | None = Field(default=None, ge=0)


class RetrievalHit(ContractModel):
    """One ranked passage in the retrieval details (admins)."""

    chunk_id: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    document_title: ShortText
    layer: Slug
    fused_score: float
    rerank_score: float | None = None


class RetrievalDetail(ContractModel):
    """What one search did: the query, the collections and the scores."""

    query: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    collections: dict[str, str] = Field(default_factory=dict)
    hits: list[RetrievalHit] = Field(default_factory=list)
    no_rule_found: bool
    abstain_reason: Annotated[str, StringConstraints(max_length=500)] | None = None


class KnowledgeChatFeedbackValue(StrEnum):
    """A person's verdict on an answer."""

    HELPFUL = "helpful"
    NOT_HELPFUL = "not_helpful"


class KnowledgeChatTurn(ContractModel):
    """One question and its answer."""

    turn_id: UUID
    question: Annotated[str, StringConstraints(min_length=1, max_length=2000)]
    status: KnowledgeChatStatus
    answer: Annotated[str, StringConstraints(max_length=20_000)] | None = None
    citations: list[KnowledgeCitation] = Field(default_factory=list)
    steps: list[KnowledgeChatStep] = Field(default_factory=list)
    retrieval: list[RetrievalDetail] = Field(
        default_factory=list, description="Shown to admins only."
    )
    model_calls: int = Field(default=0, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    feedback: KnowledgeChatFeedbackValue | None = None
    feedback_note: Note | None = None
    created_at: AwareDatetime
    finished_at: AwareDatetime | None = None


class KnowledgeChatConversation(ContractModel):
    """`GET /admin/knowledge/chat/{conversation_id}`."""

    conversation_id: UUID
    context: KnowledgeChatContext
    document_ids: list[UUID]
    turns: list[KnowledgeChatTurn]


class KnowledgeChatFeedback(ContractModel):
    """`POST /admin/knowledge/chat/turns/{turn_id}/feedback`."""

    value: KnowledgeChatFeedbackValue
    note: Note | None = None
    save_as_eval: bool = Field(
        default=False, description="Not helpful: add it to the evaluation candidates (SPEC-23)."
    )
    expected_source: Note | None = Field(
        default=None, description="Which document should have answered it."
    )


class KnowledgeChatChanged(ContractModel):
    """`knowledge_chat.changed` on `/stream`, sent only to the user who asked."""

    tenant_id: Slug
    user_id: UUID
    conversation_id: UUID
    turn_id: UUID
    status: KnowledgeChatStatus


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
    source_draft_id: UUID | None = Field(
        default=None,
        description="The rule draft this version was opened from (SPEC-36); saving it is the "
        "person's approval of that draft.",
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
    "ClientContact",
    "ClientContactKind",
    "ClientContactList",
    "ClientCreate",
    "ClientInfo",
    "ClientListResponse",
    "ClientRulesResponse",
    "ClientRulesUpdate",
    "ClientSettingsResponse",
    "ClientTemplatesResponse",
    "ClientTemplatesUpdate",
    "CurrentUser",
    "DecisionAccepted",
    "EmailIntakeMode",
    "EmailPreview",
    "EmailTemplateUpdate",
    "EmailTemplateView",
    "FieldProblem",
    "HandoffTestRequest",
    "HandoffTestResponse",
    "HealthResponse",
    "IdentityKind",
    "InboxSort",
    "IngestionStatus",
    "IntakeFileReceipt",
    "IntakeFileStatus",
    "KnowledgeChatAccepted",
    "KnowledgeChatChanged",
    "KnowledgeChatContext",
    "KnowledgeChatConversation",
    "KnowledgeChatFeedback",
    "KnowledgeChatFeedbackValue",
    "KnowledgeChatRequest",
    "KnowledgeChatStatus",
    "KnowledgeChatStep",
    "KnowledgeChatStepKind",
    "KnowledgeChatTurn",
    "KnowledgeChunkView",
    "KnowledgeCitation",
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
    "PeopleImportResponse",
    "PeopleImportStatus",
    "PeopleRpcOp",
    "PeopleRpcRequest",
    "PeopleRpcResult",
    "PersonCase",
    "PersonCreate",
    "PersonDetail",
    "PersonListResponse",
    "PersonSummary",
    "PersonUpdate",
    "PlacementCreate",
    "PlacementInfo",
    "PlacementStatus",
    "PlacementUpdate",
    "Problem",
    "ReadinessResponse",
    "ReadinessStatus",
    "ReopenRequest",
    "RetrievalDetail",
    "RetrievalHit",
    "RetrievedChunk",
    "RuleSetHistory",
    "SharedRulesUpdate",
    "SignedUrlResponse",
    "SignoffDocument",
    "SignoffView",
    "ToolClientState",
    "ToolEnablementRequest",
    "ToolInfo",
    "ToolListResponse",
    "ToolRisk",
    "ToolStateSource",
    "UploadResponse",
    "UserCreate",
    "UserInfo",
    "UserListResponse",
    "UserRole",
    "UserUpdate",
]
