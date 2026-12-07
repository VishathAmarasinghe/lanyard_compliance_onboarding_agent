"""Open MCP: connect any tool server, review its tools with AI, approve, use (SPEC-32,
ADR-0050, ADR-0051).

- A **connection** is any MCP server an admin adds: a URL, a transport and a sign-in. Secrets an
  admin pastes are sealed in the database and never returned; responses carry only what kind of
  sign-in it is and when its secret was set.
- **Discovery** stores each tool's contract (description, schemas, the server's hints). Server
  text is untrusted data (rule 14): shown as plain text, given to a model only fenced.
- The **AI review** suggests, per tool, whether it reads or writes, why, its group, its risks and
  a mapping of its inputs to case fields. Code has the last word on Read. Nothing is approved
  by the review: an admin approves (`McpApproveRequest`).
- An approved tool is **pinned** by `contract_sha256`; any change disables it until approved
  again. Per client use is the Tools page switch (`McpEnablementRequest`).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from lanyard_contracts.common import ClientId, ContractModel, ShortText, Slug
from lanyard_contracts.settings import (
    McpActionTrigger,
    McpInputMapping,
    McpInputName,
    McpToolName,
)

WebUrl = Annotated[str, StringConstraints(max_length=2000, pattern=r"^https?://[^\s]+$")]

HeaderName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,100}$")]
"""An HTTP header name (RFC 9110 token)."""

SecretValue = Annotated[str, StringConstraints(min_length=1, max_length=8000)]
"""A secret an admin pastes: sealed on arrival, never returned, never logged."""

SecretRef = Annotated[str, StringConstraints(pattern=r"^secret://[a-z0-9][a-z0-9_-]{0,62}$")]

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

Reason = Annotated[str, StringConstraints(min_length=1, max_length=600)]

REFUSED_HEADERS = frozenset(
    {
        "host",
        "cookie",
        "set-cookie",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-length",
        "content-type",
        "accept",
        "mcp-session-id",
        "mcp-protocol-version",
        "last-event-id",
    }
)
"""Headers a connection may never set: the transport, the proxy and the MCP session own them."""


class McpTransport(StrEnum):
    """How Lanyard talks to the server."""

    STREAMABLE_HTTP = "streamable_http"
    SSE = "sse"
    """The older HTTP and server-sent events transport."""


class McpAuthKind(StrEnum):
    """How a connection signs in."""

    NONE = "none"
    BEARER = "bearer"
    API_KEY = "api_key"
    HEADERS = "headers"
    OAUTH = "oauth"
    SECRET_REF = "secret_ref"  # noqa: S105 - a sign-in kind, not a secret
    """A `secret://name` in the server's secret store, for operators; sent as a bearer token."""


class McpConnectionState(StrEnum):
    """Where a connection is, in plain words on the screen."""

    REGISTERED = "registered"
    """Added, not reached yet."""
    CONNECTED = "connected"
    NEEDS_SIGN_IN = "needs_sign_in"
    UNREACHABLE = "unreachable"
    DISABLED = "disabled"


# ------------------------------------------------------------------------------- sign-in input


class McpHeaderInput(ContractModel):
    """One custom header. `value` may be left out on an edit to keep the stored one."""

    name: HeaderName
    value: SecretValue | None = None


class McpAuthNone(ContractModel):
    kind: Literal[McpAuthKind.NONE] = McpAuthKind.NONE


class McpAuthBearer(ContractModel):
    kind: Literal[McpAuthKind.BEARER] = McpAuthKind.BEARER
    token: SecretValue | None = Field(default=None, description="Left out on an edit: keep it.")


class McpAuthApiKey(ContractModel):
    kind: Literal[McpAuthKind.API_KEY] = McpAuthKind.API_KEY
    header: HeaderName = "X-API-Key"
    prefix: Annotated[str, StringConstraints(max_length=40)] | None = Field(
        default=None, description="Put before the key, for example 'Token '."
    )
    value: SecretValue | None = Field(default=None, description="Left out on an edit: keep it.")


class McpAuthHeaders(ContractModel):
    kind: Literal[McpAuthKind.HEADERS] = McpAuthKind.HEADERS
    headers: list[McpHeaderInput] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def _distinct(self) -> McpAuthHeaders:
        names = [h.name.lower() for h in self.headers]
        if len(set(names)) != len(names):
            raise ValueError("a header may be named once")
        return self


class McpAuthOAuth(ContractModel):
    """OAuth per the MCP authorization specification. With no client ID, Lanyard registers
    itself with the authorization server when the server allows it."""

    kind: Literal[McpAuthKind.OAUTH] = McpAuthKind.OAUTH
    client_id: Annotated[str, StringConstraints(min_length=1, max_length=500)] | None = None
    client_secret: SecretValue | None = None
    scopes: Annotated[str, StringConstraints(max_length=1000)] | None = Field(
        default=None, description="Space-separated; empty means what the server asks for."
    )


class McpAuthSecretRef(ContractModel):
    kind: Literal[McpAuthKind.SECRET_REF] = McpAuthKind.SECRET_REF
    reference: SecretRef


McpAuthInput = Annotated[
    McpAuthNone | McpAuthBearer | McpAuthApiKey | McpAuthHeaders | McpAuthOAuth | McpAuthSecretRef,
    Field(discriminator="kind"),
]


class McpConnectionCreate(ContractModel):
    """`POST /admin/mcp`: add a server. Secrets are sealed and never returned."""

    name: Slug
    url: WebUrl
    transport: McpTransport = McpTransport.STREAMABLE_HTTP
    auth: McpAuthInput = Field(default_factory=McpAuthNone)


class McpConnectionUpdate(ContractModel):
    """`PATCH /admin/mcp/{id}`. A sign-in without its secret keeps the stored secret."""

    url: WebUrl | None = None
    transport: McpTransport | None = None
    auth: McpAuthInput | None = None
    enabled: bool | None = Field(default=None, description="False disables the connection.")


# ------------------------------------------------------------------------------ responses


class McpOAuthSummary(ContractModel):
    client_id: str | None = None
    registered: bool = Field(default=False, description="Lanyard registered itself dynamically.")
    scopes: str | None = None
    authorization_server: str | None = None
    signed_in_at: AwareDatetime | None = None
    expires_at: AwareDatetime | None = None


class McpAuthSummary(ContractModel):
    """What the screen may show about a sign-in: never a secret."""

    kind: McpAuthKind
    header: HeaderName | None = None
    prefix: str | None = None
    header_names: list[HeaderName] = Field(default_factory=list)
    reference: SecretRef | None = None
    secret_set_at: AwareDatetime | None = None
    oauth: McpOAuthSummary | None = None


class McpConnection(ContractModel):
    """A connection in the list."""

    connection_id: UUID
    name: Slug
    url: WebUrl
    transport: McpTransport
    state: McpConnectionState
    last_error: Annotated[str, StringConstraints(max_length=500)] | None = None
    last_checked_at: AwareDatetime | None = None
    discovered_at: AwareDatetime | None = None
    server_name: str | None = None
    server_version: str | None = None
    protocol_version: str | None = None
    auth: McpAuthSummary
    tools_total: int = 0
    tools_pending: int = 0
    tools_approved: int = 0
    tools_changed: int = 0
    clients: list[ClientId] = Field(
        default_factory=list, description="Clients at least one of its tools is switched on for."
    )
    created_at: AwareDatetime


class McpConnectionList(ContractModel):
    """`GET /admin/mcp`."""

    items: list[McpConnection]


# ---------------------------------------------------------------------------------- tools


class McpToolKind(StrEnum):
    READ = "read"
    """The agent and the copilot may call it while they work."""
    WRITE = "write"
    """Runs only as a mapped action, through the outbox and approvals."""


class McpToolState(StrEnum):
    PENDING = "pending"
    """Discovered; waiting for an admin."""
    APPROVED = "approved"
    CHANGED = "changed"
    """It was approved, and the server changed it: off until approved again."""
    REMOVED = "removed"
    """The server no longer offers it."""
    DECLINED = "declined"
    """An admin chose not to use it."""


class McpToolGroup(StrEnum):
    """Where a tool sits on the Tools page."""

    READING_THE_CASE = "reading_the_case"
    CHECKS = "checks"
    RULES_AND_POLICY = "rules_and_policy"
    OUTCOME = "outcome"


class McpConfidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class McpRiskFlag(StrEnum):
    SENDS_MESSAGES = "sends_messages"
    DELETES_OR_CANCELS = "deletes_or_cancels"
    MOVES_MONEY = "moves_money"
    SENDS_PERSONAL_DATA = "sends_personal_data"
    OPEN_INTERNET = "open_internet"


class McpReviewStatus(StrEnum):
    NONE = "none"
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class McpToolHints(ContractModel):
    """The server's own annotations: hints, never trusted on their own."""

    title: str | None = None
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    idempotent_hint: bool | None = None
    open_world_hint: bool | None = None


class McpInputField(ContractModel):
    """One input of a tool's schema, as a readable line for the admin."""

    name: McpInputName
    type: Annotated[str, StringConstraints(max_length=100)] = "any"
    required: bool = False
    description: Annotated[str, StringConstraints(max_length=1000)] | None = None
    choices: list[Annotated[str, StringConstraints(max_length=200)]] = Field(
        default_factory=list, max_length=50
    )


class McpToolContract(ContractModel):
    """A tool as the server describes it: what the pin covers (with the server identity).
    The schemas travel as JSON text (shown as plain text); `inputs` is the readable list."""

    title: str | None = None
    description: Annotated[str, StringConstraints(max_length=10_000)] = ""
    input_schema_json: Annotated[str, StringConstraints(max_length=200_000)] = "{}"
    output_schema_json: Annotated[str, StringConstraints(max_length=200_000)] | None = None
    inputs: list[McpInputField] = Field(default_factory=list, max_length=200)
    hints: McpToolHints = Field(default_factory=McpToolHints)


class McpToolSuggestion(ContractModel):
    """The AI review of one tool: a suggestion an admin approves or changes."""

    summary: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    kind: McpToolKind
    ai_kind: McpToolKind = Field(description="What the model said, before the code guard.")
    confidence: McpConfidence
    reason: Reason
    risk_flags: list[McpRiskFlag] = Field(default_factory=list)
    group: McpToolGroup
    check_this: bool = Field(
        default=False, description="The code guard changed or doubted the suggestion."
    )
    guard_notes: list[Reason] = Field(default_factory=list)
    input_mapping: dict[McpInputName, McpInputMapping] = Field(
        default_factory=dict, description="Write tools: each input from the case."
    )
    trigger: McpActionTrigger | None = None
    context_inputs: dict[McpInputName, McpInputMapping] = Field(
        default_factory=dict, description="Read tools: inputs the case fills, not the model."
    )
    model: str | None = None
    reviewed_at: AwareDatetime
    for_sha256: Sha256


class McpToolApproval(ContractModel):
    kind: McpToolKind
    group: McpToolGroup
    timeout_s: float = Field(gt=0, le=120)
    rate_per_minute: int = Field(ge=1, le=600)
    context_inputs: dict[McpInputName, McpInputMapping] = Field(default_factory=dict)
    approved_sha256: Sha256
    approved_by: str | None = None
    approved_at: AwareDatetime


class McpToolClient(ContractModel):
    client_id: ClientId
    enabled: bool


class McpTool(ContractModel):
    """One discovered tool, as an admin reviews it."""

    tool_id: UUID
    connection_id: UUID
    name: McpToolName
    contract: McpToolContract
    contract_sha256: Sha256
    state: McpToolState
    review_status: McpReviewStatus
    review_error: str | None = None
    suggestion: McpToolSuggestion | None = None
    approval: McpToolApproval | None = None
    approved_contract: McpToolContract | None = Field(
        default=None, description="What was approved, when the server changed the tool since."
    )
    clients: list[McpToolClient] = Field(default_factory=list)
    first_seen_at: AwareDatetime
    last_seen_at: AwareDatetime


class McpConnectionDetail(McpConnection):
    """`GET /admin/mcp/{id}`."""

    tools: list[McpTool] = Field(default_factory=list)


class McpDiscoverResponse(ContractModel):
    """`POST /admin/mcp/{id}/discover`: what changed. New and changed tools go to the review."""

    connection_id: UUID
    state: McpConnectionState
    tools_found: int = 0
    new: int = 0
    changed: int = 0
    removed: int = 0
    review_requested: bool = False
    error: str | None = Field(default=None, description="Why the server could not be listed.")


class McpToolApproveItem(ContractModel):
    tool_id: UUID
    kind: McpToolKind
    group: McpToolGroup
    timeout_s: float = Field(default=15, gt=0, le=120)
    rate_per_minute: int = Field(default=30, ge=1, le=600)
    context_inputs: dict[McpInputName, McpInputMapping] | None = Field(
        default=None, description="Read tools; left out: the review's suggestion."
    )
    description_read: bool = Field(
        default=False, description="'I have read the full description': needed for Read."
    )
    sha256: Sha256 = Field(description="The contract the admin looked at; a newer one is refused.")


class McpApproveRequest(ContractModel):
    """`POST /admin/mcp/{id}/tools/approve`."""

    tools: list[McpToolApproveItem] = Field(min_length=1, max_length=200)


class McpSkipped(ContractModel):
    tool_id: UUID
    reason: Reason


class McpApproveResponse(ContractModel):
    approved: list[UUID] = Field(default_factory=list)
    skipped: list[McpSkipped] = Field(default_factory=list)


class McpDeclineRequest(ContractModel):
    """`POST /admin/mcp/{id}/tools/decline`."""

    tool_ids: list[UUID] = Field(min_length=1, max_length=200)


class McpEnablementRequest(ContractModel):
    """Switch one MCP tool, or every approved tool of a server, on or off for a client."""

    client_id: ClientId
    enabled: bool


class McpToolInfo(ContractModel):
    """An MCP tool on the Tools page."""

    tool_id: UUID
    name: McpToolName
    title: str | None = None
    summary: str | None = None
    kind: McpToolKind | None = None
    group: McpToolGroup | None = None
    state: McpToolState
    timeout_s: float | None = None
    rate_per_minute: int | None = None
    clients: list[McpToolClient] = Field(default_factory=list)


class McpServerTools(ContractModel):
    """One MCP server as a group on the Tools page."""

    connection_id: UUID
    name: Slug
    state: McpConnectionState
    needs_review: int = Field(default=0, description="Tools waiting for an admin.")
    tools: list[McpToolInfo] = Field(default_factory=list)


# ------------------------------------------------------------------------------- OAuth


class McpOAuthStartResponse(ContractModel):
    """`POST /admin/mcp/{id}/oauth/start`: where to send the admin's browser."""

    authorization_url: WebUrl


class McpOAuthStart(ContractModel):
    """RPC `rpc.mcp.oauth` (start), from the API to the workflow."""

    op: Literal["start"] = "start"
    connection_id: UUID
    redirect_uri: WebUrl
    user_id: UUID | None = None


class McpOAuthFinish(ContractModel):
    """RPC `rpc.mcp.oauth` (finish): the callback's code and state."""

    op: Literal["finish"] = "finish"
    state: Annotated[str, StringConstraints(min_length=16, max_length=200)]
    code: Annotated[str, StringConstraints(min_length=1, max_length=4000)] | None = None
    error: Annotated[str, StringConstraints(max_length=500)] | None = None
    iss: Annotated[str, StringConstraints(max_length=2000)] | None = None
    user_id: UUID | None = Field(
        default=None, description="The admin whose browser came back: must be who started it."
    )


class McpOAuthResult(ContractModel):
    connection_id: UUID | None = None
    ok: bool
    error: Annotated[str, StringConstraints(max_length=500)] | None = None
    authorization_url: WebUrl | None = None


# ---------------------------------------------------------------------- the case page


class CaseClientAction(ContractModel):
    """One of the case's client's mapped MCP actions, for Run now on the case page."""

    action_id: Slug
    label: ShortText
    connection: Slug
    tool: McpToolName
    trigger: McpActionTrigger
    approval: Literal["automatic", "approval_required"]


class CaseClientActionList(ContractModel):
    """`GET /cases/{id}/client-actions`."""

    items: list[CaseClientAction] = Field(default_factory=list)


# ------------------------------------------------------------------- Lanyard's own MCP server


class McpClientTokenCreate(ContractModel):
    """`POST /admin/mcp/client-tokens`: a token for an outside assistant, for one client."""

    client_id: ClientId
    label: ShortText


class McpClientToken(ContractModel):
    token_id: UUID
    client_id: ClientId
    label: ShortText
    created_by: str | None = None
    created_at: AwareDatetime
    last_used_at: AwareDatetime | None = None
    revoked_at: AwareDatetime | None = None


class McpClientTokenCreated(McpClientToken):
    """The token itself, shown once."""

    token: Annotated[str, StringConstraints(min_length=20, max_length=200)]
    endpoint: WebUrl


class McpClientTokenList(ContractModel):
    items: list[McpClientToken]


__all__ = [
    "REFUSED_HEADERS",
    "CaseClientAction",
    "CaseClientActionList",
    "HeaderName",
    "McpApproveRequest",
    "McpApproveResponse",
    "McpAuthApiKey",
    "McpAuthBearer",
    "McpAuthHeaders",
    "McpAuthInput",
    "McpAuthKind",
    "McpAuthNone",
    "McpAuthOAuth",
    "McpAuthSecretRef",
    "McpAuthSummary",
    "McpClientToken",
    "McpClientTokenCreate",
    "McpClientTokenCreated",
    "McpClientTokenList",
    "McpConfidence",
    "McpConnection",
    "McpConnectionCreate",
    "McpConnectionDetail",
    "McpConnectionList",
    "McpConnectionState",
    "McpConnectionUpdate",
    "McpDeclineRequest",
    "McpDiscoverResponse",
    "McpEnablementRequest",
    "McpHeaderInput",
    "McpInputField",
    "McpOAuthFinish",
    "McpOAuthResult",
    "McpOAuthStart",
    "McpOAuthStartResponse",
    "McpOAuthSummary",
    "McpReviewStatus",
    "McpRiskFlag",
    "McpServerTools",
    "McpSkipped",
    "McpTool",
    "McpToolApproval",
    "McpToolApproveItem",
    "McpToolClient",
    "McpToolContract",
    "McpToolGroup",
    "McpToolHints",
    "McpToolInfo",
    "McpToolKind",
    "McpToolState",
    "McpToolSuggestion",
    "McpTransport",
    "SecretValue",
]
