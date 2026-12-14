"""Client settings, rule sets and approval rules (scope A4, review addition R01-3).

A client is a folder of files (SPEC-03): `settings.yaml` validates as `ClientSettings`, and
`rules.yaml` as a list of `RuleSet`. Hard rules live here and in the client's policy documents,
never in prompts. Use `load_client_settings` and `load_rule_sets` to get errors that name the
file, the field and the rule that failed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import Field, StringConstraints, TypeAdapter, ValidationError, model_validator

from lanyard_contracts.common import (
    NOT_REQUIREMENT_TYPES,
    ActionType,
    ClientId,
    Confidence,
    ContractModel,
    ContractType,
    Country,
    DocumentType,
    EmailAddress,
    EmailPurpose,
    KnowledgeScope,
    RequirementId,
    ShortText,
    Slug,
)

ToolName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]

McpToolName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,128}$")]

ThresholdKey = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z_]+\.[a-z_][a-z0-9_]*$"),
    Field(description="'<document_type>.<field>', for example 'passport.date_of_birth'."),
]

SlackChannel = Annotated[str, StringConstraints(pattern=r"^#?[a-z0-9][a-z0-9_-]{0,79}$")]


class HandoffDestination(StrEnum):
    """Where a Ready case is handed off (PRD F23)."""

    SHEET = "sheet"
    EMAIL = "email"
    SLACK = "slack"


class ApprovalMode(StrEnum):
    """Whether an action runs on its own or waits for a person."""

    AUTOMATIC = "automatic"
    APPROVAL_REQUIRED = "approval_required"


class Tone(StrEnum):
    """Tone of candidate emails."""

    FRIENDLY = "friendly"
    FORMAL = "formal"


class RetentionBasis(StrEnum):
    """What a retention period counts from."""

    DAYS_AFTER_CLOSE = "days_after_close"
    DAYS_AFTER_START = "days_after_start"


class RetentionRule(ContractModel):
    """When a client's candidate documents are deleted. The audit log is kept."""

    basis: RetentionBasis
    days: int = Field(ge=1, le=3650)


class SignoffSettings(ContractModel):
    """Whether the client's HR must sign off, and who that is."""

    required: bool
    hr_contact: EmailAddress | None = None
    hr_contact_name: ShortText | None = None
    link_ttl_hours: int = Field(default=72, ge=1, le=720)

    @model_validator(mode="after")
    def _required_needs_contact(self) -> Self:
        if self.required and self.hr_contact is None:
            raise ValueError("sign-off is required, so hr_contact must be set")
        return self


class SheetBackend(StrEnum):
    """Spreadsheet implementation behind `append_sheet_row` (ADR-0033)."""

    GOOGLE_SHEETS = "google_sheets"
    XLSX = "xlsx"


class SheetSettings(ContractModel):
    """The spreadsheet a client's Ready cases are appended to."""

    backend: SheetBackend
    spreadsheet: Annotated[str, StringConstraints(min_length=1, max_length=500)] = Field(
        description="A Google spreadsheet ID, or an XLSX path for tests."
    )
    worksheet: ShortText = "Placements"


class ApprovalRule(ContractModel):
    """The approval rule for one action, optionally for one email purpose only."""

    action: ActionType
    email_purpose: EmailPurpose | None = None
    mode: ApprovalMode

    @model_validator(mode="after")
    def _purpose_only_for_email(self) -> Self:
        if self.email_purpose is not None and self.action is not ActionType.SEND_EMAIL:
            raise ValueError("email_purpose is only allowed on a send_email rule")
        return self


class CaseField(StrEnum):
    """A value of the case an MCP tool's input can be filled from (SPEC-32 section 7)."""

    CANDIDATE_NAME = "candidate_name"
    CANDIDATE_FIRST_NAME = "candidate_first_name"
    CANDIDATE_EMAIL = "candidate_email"
    ROLE = "role"
    START_DATE = "start_date"
    END_DATE = "end_date"
    CONTRACT_TYPE = "contract_type"
    COUNTRY = "country"
    LOCATION = "location"
    CASE_ID = "case_id"
    CLIENT_NAME = "client_name"
    PLACEMENT_REF = "placement_ref"


SENSITIVE_DOCUMENT_FIELDS = frozenset(
    {
        "number",
        "nic_number",
        "passport_number",
        "document_number",
        "identity_number",
        "account_number",
        "iban",
        "sort_code",
        "swift",
        "routing_number",
        "date_of_birth",
        "mrz",
        "share_code",
    }
)
"""Document fields that never leave Lanyard through a mapped input: identity, passport and bank
numbers and dates of birth (rule 12)."""


class McpInputSource(StrEnum):
    """Where one input of a mapped MCP tool gets its value."""

    CASE_FIELD = "case_field"
    DOCUMENT_FIELD = "document_field"
    FIXED = "fixed"
    EMPTY = "empty"


class McpInputMapping(ContractModel):
    """One input of an MCP tool, filled by code from the case, never by the model (rule 8)."""

    source: McpInputSource
    field: CaseField | None = None
    document_field: ThresholdKey | None = Field(
        default=None, description="'<document_type>.<field>' from the latest reading."
    )
    value: Annotated[str, StringConstraints(max_length=500)] | int | float | bool | None = None

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if self.source is McpInputSource.CASE_FIELD and self.field is None:
            raise ValueError("a case_field input needs the field")
        if self.source is McpInputSource.DOCUMENT_FIELD:
            if self.document_field is None:
                raise ValueError("a document_field input needs '<document_type>.<field>'")
            if self.document_field.split(".", 1)[1] in SENSITIVE_DOCUMENT_FIELDS:
                raise ValueError(
                    f"{self.document_field} is personal data that never leaves Lanyard"
                )
        if self.source is McpInputSource.FIXED and self.value is None:
            raise ValueError("a fixed input needs its value")
        if self.source is not McpInputSource.CASE_FIELD and self.field is not None:
            raise ValueError("field is only for a case_field input")
        if self.source is not McpInputSource.DOCUMENT_FIELD and self.document_field is not None:
            raise ValueError("document_field is only for a document_field input")
        if self.source is not McpInputSource.FIXED and self.value is not None:
            raise ValueError("value is only for a fixed input")
        return self


McpInputName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_.-]{0,99}$")]


class McpActionTrigger(StrEnum):
    """When a mapped MCP write action runs for a case (SPEC-32 section 7)."""

    READY = "ready"
    NEEDS_REVIEW = "needs_review"
    CLOSED = "closed"
    """Withdrawn or rejected."""
    MANUAL = "manual"
    """Only from Run now on the case page or a confirmed copilot card."""


class McpAction(ContractModel):
    """A client's mapped MCP write action: which approved write tool, when, and where each
    input comes from. The arguments are built by code from the case (rule 8); the call goes
    through the outbox, approvals and the gateway like every outbound action."""

    action_id: Slug = Field(description="Stable within the client, for example 'starter-ticket'.")
    label: ShortText
    connection: Slug = Field(description="The MCP connection's name.")
    tool: McpToolName
    trigger: McpActionTrigger = McpActionTrigger.READY
    inputs: dict[McpInputName, McpInputMapping] = Field(default_factory=dict)
    approval: ApprovalMode = ApprovalMode.APPROVAL_REQUIRED

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        if len(self.inputs) > 60:
            raise ValueError("an MCP action maps at most 60 inputs")
        return self


class PolicyDocumentRef(ContractModel):
    """A policy document of the client, ingested for retrieval (SPEC-12)."""

    path: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    title: ShortText
    version: ShortText
    effective_date: date


class ClientSettings(ContractModel):
    """One client's settings, validated before anything is written (scope A4)."""

    client_id: ClientId
    name: ShortText
    country: Country
    auto_approval_allowed: bool
    automation_enabled: bool = Field(description="The client's kill switch for automatic Ready.")
    default_confidence_threshold: Confidence
    confidence_thresholds: dict[ThresholdKey, Confidence] = Field(default_factory=dict)
    signoff: SignoffSettings
    urgent_window_working_days: int = Field(ge=0, le=60)
    reminder_interval_working_days: int = Field(ge=1, le=30)
    chase_limit: int = Field(ge=0, le=20)
    review_time_limit_hours: int = Field(ge=1, le=720)
    escalation_working_days_before_start: int = Field(ge=0, le=60)
    retention: RetentionRule
    tone: Tone
    template_set: Slug
    handoff_destinations: list[HandoffDestination] = Field(default_factory=list)
    sheet: SheetSettings | None = None
    slack_channel: SlackChannel | None = None
    handoff_email: EmailAddress | None = Field(
        default=None, description="Where the 'email' hand-off goes; defaults to the HR contact."
    )
    approval_rules: list[ApprovalRule] = Field(default_factory=list)
    enabled_tools: list[ToolName] = Field(default_factory=list)
    mcp_actions: list[McpAction] = Field(
        default_factory=list,
        max_length=20,
        description="Mapped MCP write actions (SPEC-32): on an event, Run now or a copilot card.",
    )
    audit_sample_rate: Confidence = Field(
        default=0, description="Share of automatic Ready cases sampled for audit (REVIEW G37)."
    )
    policy_documents: list[PolicyDocumentRef] = Field(default_factory=list)

    @model_validator(mode="after")
    def _settings_agree(self) -> Self:
        destinations = self.handoff_destinations
        if len(set(destinations)) != len(destinations):
            raise ValueError("handoff_destinations must not repeat")
        if HandoffDestination.SHEET in destinations and self.sheet is None:
            raise ValueError("the 'sheet' hand-off needs the sheet settings")
        if HandoffDestination.SLACK in destinations and self.slack_channel is None:
            raise ValueError("the 'slack' hand-off needs slack_channel")
        if not destinations and not any(
            a.trigger is McpActionTrigger.READY for a in self.mcp_actions
        ):
            raise ValueError("a client needs a hand-off: a destination or an MCP action on Ready")
        action_ids = [a.action_id for a in self.mcp_actions]
        if len(set(action_ids)) != len(action_ids):
            raise ValueError("mcp_actions must not repeat an action_id")
        if HandoffDestination.EMAIL in destinations and (
            self.handoff_email is None and self.signoff.hr_contact is None
        ):
            raise ValueError("the 'email' hand-off needs handoff_email or signoff.hr_contact")
        if self.signoff.required and self.auto_approval_allowed:
            raise ValueError("a client that requires sign-off cannot allow automatic approval")
        rule_keys = [(rule.action, rule.email_purpose) for rule in self.approval_rules]
        if len(set(rule_keys)) != len(rule_keys):
            raise ValueError("approval_rules has two rules for the same action and purpose")
        if len(set(self.enabled_tools)) != len(self.enabled_tools):
            raise ValueError("enabled_tools must not repeat")
        return self

    def approval_mode(
        self, action: ActionType, purpose: EmailPurpose | None = None
    ) -> ApprovalMode:
        """The rule for an action: a purpose-specific rule first, then the action's rule.
        With no rule, emails need approval and everything else runs automatically."""
        for rule in self.approval_rules:
            if rule.action is action and rule.email_purpose is purpose and purpose is not None:
                return rule.mode
        for rule in self.approval_rules:
            if rule.action is action and rule.email_purpose is None:
                return rule.mode
        if action is ActionType.SEND_EMAIL:
            return ApprovalMode.APPROVAL_REQUIRED
        return ApprovalMode.AUTOMATIC


class ClientDefaults(ContractModel):
    """Agency defaults a new client starts from (`config/shared/client-defaults.yaml`, SPEC-31).

    `POST /admin/clients` takes only a name, ID, country, HR contact and tone; everything else
    comes from here. No templates and no client rule set are created: email uses the built-in
    templates by tone, and the client starts with the country and agency rule layers only.
    """

    automation_enabled: bool = Field(
        default=False, description="A new client starts with automation off."
    )
    auto_approval_allowed: bool = False
    default_confidence_threshold: Confidence
    confidence_thresholds: dict[ThresholdKey, Confidence] = Field(default_factory=dict)
    signoff_required: bool = False
    link_ttl_hours: int = Field(default=72, ge=1, le=720)
    urgent_window_working_days: int = Field(ge=0, le=60)
    reminder_interval_working_days: int = Field(ge=1, le=30)
    chase_limit: int = Field(ge=0, le=20)
    review_time_limit_hours: int = Field(ge=1, le=720)
    escalation_working_days_before_start: int = Field(ge=0, le=60)
    retention: RetentionRule
    approval_rules: list[ApprovalRule] = Field(
        default_factory=list, description="Every outbound action needs approval by default."
    )
    enabled_tools: dict[Country, list[ToolName]] = Field(
        default_factory=dict, description="The optional checks that fit each country."
    )
    audit_sample_rate: Confidence = 0

    def settings_for(
        self,
        *,
        client_id: str,
        name: str,
        country: Country,
        hr_contact: str,
        hr_contact_name: str | None,
        tone: Tone,
    ) -> ClientSettings:
        """A new client's first settings: these defaults, with the email hand-off to HR."""
        return ClientSettings.model_validate(
            {
                "client_id": client_id,
                "name": name,
                "country": country,
                "auto_approval_allowed": self.auto_approval_allowed,
                "automation_enabled": self.automation_enabled,
                "default_confidence_threshold": self.default_confidence_threshold,
                "confidence_thresholds": dict(self.confidence_thresholds),
                "signoff": {
                    "required": self.signoff_required,
                    "hr_contact": hr_contact,
                    "hr_contact_name": hr_contact_name,
                    "link_ttl_hours": self.link_ttl_hours,
                },
                "urgent_window_working_days": self.urgent_window_working_days,
                "reminder_interval_working_days": self.reminder_interval_working_days,
                "chase_limit": self.chase_limit,
                "review_time_limit_hours": self.review_time_limit_hours,
                "escalation_working_days_before_start": self.escalation_working_days_before_start,
                "retention": self.retention.model_dump(mode="json"),
                "tone": tone,
                "template_set": client_id,
                "handoff_destinations": ["email"],
                "handoff_email": hr_contact,
                "approval_rules": [r.model_dump(mode="json") for r in self.approval_rules],
                "enabled_tools": list(self.enabled_tools.get(country, [])),
                "mcp_actions": [],
                "audit_sample_rate": self.audit_sample_rate,
                "policy_documents": [],
            }
        )


def load_client_defaults(data: Mapping[str, Any], *, source: str) -> ClientDefaults:
    """Validate a parsed `client-defaults.yaml`; raise `SettingsError` naming the fields."""
    try:
        return ClientDefaults.model_validate(data)
    except ValidationError as error:
        raise SettingsError(source, describe_errors(error)) from None


# ---------------------------------------------------------------------------------- rule sets


class RuleLayer(StrEnum):
    """The three layers of rules. A higher layer can add requirements, never remove them."""

    COUNTRY = "country"
    AGENCY = "agency"
    CLIENT = "client"


class RequirementConditions(ContractModel):
    """Extra conditions on a required item."""

    max_age_days: int | None = Field(
        default=None, ge=1, description="For example 183 for a police clearance under 6 months."
    )
    accepted_types: list[DocumentType] = Field(
        default_factory=list,
        description="Document types that satisfy the item; empty means only `document_type`.",
    )
    pending_allowed_until_day: int | None = Field(
        default=None, ge=1, description="The item may arrive up to this day after the start."
    )

    @model_validator(mode="after")
    def _accepted_types_are_documents(self) -> Self:
        bad = NOT_REQUIREMENT_TYPES & set(self.accepted_types)
        if bad:
            names = ", ".join(sorted(t.value for t in bad))
            raise ValueError(f"accepted_types cannot include {names}")
        return self


class Requirement(ContractModel):
    """One required item, for example a photo ID or a signed contract."""

    requirement_id: RequirementId
    title: ShortText
    document_type: DocumentType
    contract_types: list[ContractType] = Field(
        default_factory=list, description="Contract types it applies to; empty means all."
    )
    conditions: RequirementConditions = Field(default_factory=RequirementConditions)
    required_checks: list[Slug] = Field(
        default_factory=list, description="Code checks that must have run, for example 'mrz'."
    )
    coordinator_verification: bool = Field(
        default=False, description="Only a coordinator can satisfy it (REVIEW C08)."
    )

    @model_validator(mode="after")
    def _names_a_document(self) -> Self:
        if self.document_type is DocumentType.SUPPORTING_DOCUMENT:
            raise ValueError(
                "document_type cannot be supporting_document: it never satisfies an item"
            )
        return self


class RuleSet(ContractModel):
    """A versioned set of requirements for one layer: a country, the agency or a client."""

    scope: KnowledgeScope = Field(description="The client, or 'shared' for country and agency.")
    layer: RuleLayer
    country: Country | None = Field(default=None, description="Required for the country layer.")
    version: int = Field(ge=1)
    effective_date: date
    requirements: list[Requirement] = Field(min_length=1)

    @model_validator(mode="after")
    def _layer_and_scope_agree(self) -> Self:
        shared = self.scope == "shared"
        if self.layer is RuleLayer.CLIENT and shared:
            raise ValueError("a client rule set needs the client's ID as scope, not 'shared'")
        if self.layer is not RuleLayer.CLIENT and not shared:
            raise ValueError(f"a {self.layer.value} rule set must have scope 'shared'")
        if (self.layer is RuleLayer.COUNTRY) != (self.country is not None):
            raise ValueError("country is required for, and only allowed on, the country layer")
        ids = [req.requirement_id for req in self.requirements]
        if len(set(ids)) != len(ids):
            raise ValueError("each requirement_id appears once in a rule set")
        return self


# ----------------------------------------------------------------------- stricter only (§2)


class Weakening(ContractModel):
    """One way a higher layer's requirement would be looser than the lower layer's item with
    the same ID (architecture section 2: a higher layer may add, never remove or weaken)."""

    field: Annotated[str, StringConstraints(min_length=1, max_length=100)] = Field(
        description="The field, for example 'conditions.max_age_days'."
    )
    message: Annotated[str, StringConstraints(min_length=1, max_length=500)]


def _accepted(requirement: Requirement) -> set[DocumentType]:
    return {requirement.document_type, *requirement.conditions.accepted_types}


def weakened_fields(lower: Requirement, higher: Requirement) -> list[Weakening]:
    """How `higher` (same requirement ID, a higher layer) would be looser than `lower`; empty
    when it is at least as strict on every field. The API's `checkNotWeaker` is the TypeScript
    twin; both run `packages/contracts/tests/rule_strictness_cases.json` so they cannot drift.

    - `conditions.max_age_days`: no limit, or a longer one, where the lower item had a limit;
    - `conditions.pending_allowed_until_day`: a later deadline, or a deadline where the lower
      item had to arrive before the start;
    - `conditions.accepted_types` (with `document_type`): a document type the lower item did
      not accept;
    - `contract_types`: fewer contract types (empty means every contract type);
    - `required_checks`: a check the lower item required is missing;
    - `coordinator_verification`: dropped where the lower item had it.
    """
    out: list[Weakening] = []
    base, own = lower.conditions, higher.conditions
    if base.max_age_days is not None and (
        own.max_age_days is None or own.max_age_days > base.max_age_days
    ):
        out.append(
            Weakening(
                field="conditions.max_age_days",
                message=f"allows at most {base.max_age_days} days",
            )
        )
    if own.pending_allowed_until_day is not None and (
        base.pending_allowed_until_day is None
        or own.pending_allowed_until_day > base.pending_allowed_until_day
    ):
        out.append(
            Weakening(
                field="conditions.pending_allowed_until_day",
                message=(
                    "needs the item before the start"
                    if base.pending_allowed_until_day is None
                    else f"allows the item until day {base.pending_allowed_until_day} at most"
                ),
            )
        )
    extra = sorted(t.value for t in _accepted(higher) - _accepted(lower))
    if extra:
        out.append(
            Weakening(
                field="conditions.accepted_types",
                message=f"does not accept {', '.join(extra)}",
            )
        )
    if lower.contract_types and higher.contract_types:
        dropped = sorted(c.value for c in set(lower.contract_types) - set(higher.contract_types))
    elif not lower.contract_types and higher.contract_types:
        dropped = sorted(c.value for c in set(ContractType) - set(higher.contract_types))
    else:
        dropped = []
    if dropped:
        out.append(
            Weakening(
                field="contract_types",
                message=f"also applies to {', '.join(dropped)} contracts",
            )
        )
    missing = [c for c in lower.required_checks if c not in higher.required_checks]
    if missing:
        out.append(
            Weakening(
                field="required_checks",
                message=f"requires {', '.join(missing)}; it cannot be dropped",
            )
        )
    if lower.coordinator_verification and not higher.coordinator_verification:
        out.append(
            Weakening(
                field="coordinator_verification",
                message="needs a coordinator to verify this",
            )
        )
    return out


# ---------------------------------------------------------------------------------- loading


class SettingsError(ValueError):
    """A settings or rules file failed validation. The message names file, field and rule."""

    def __init__(self, source: str, problems: list[str]) -> None:
        self.source = source
        self.problems = problems
        lines = "\n".join(f"  - {problem}" for problem in problems)
        super().__init__(f"{source} is invalid:\n{lines}")


def _location(loc: Iterable[int | str]) -> str:
    path = ""
    for part in loc:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}" if path else str(part)
    return path or "(top level)"


def describe_errors(error: ValidationError) -> list[str]:
    """One readable line per problem: the field path, then the rule it broke."""
    problems: list[str] = []
    for item in error.errors(include_url=False):
        loc = [part for part in item["loc"] if not str(part).startswith("function-")]
        message = str(item["msg"]).removeprefix("Value error, ")
        problems.append(f"{_location(loc)}: {message}")
    return problems


def load_client_settings(data: Mapping[str, Any], *, source: str) -> ClientSettings:
    """Validate a parsed `settings.yaml`; raise `SettingsError` naming the file and fields."""
    try:
        return ClientSettings.model_validate(data)
    except ValidationError as error:
        raise SettingsError(source, describe_errors(error)) from None


_RULE_SETS: TypeAdapter[list[RuleSet]] = TypeAdapter(list[RuleSet])


def load_rule_sets(data: object, *, source: str) -> list[RuleSet]:
    """Validate a parsed `rules.yaml` (a list of rule sets); raise `SettingsError` if invalid."""
    try:
        return _RULE_SETS.validate_python(data)
    except ValidationError as error:
        raise SettingsError(source, describe_errors(error)) from None


__all__ = [
    "SENSITIVE_DOCUMENT_FIELDS",
    "ApprovalMode",
    "ApprovalRule",
    "CaseField",
    "ClientDefaults",
    "ClientSettings",
    "HandoffDestination",
    "McpAction",
    "McpActionTrigger",
    "McpInputMapping",
    "McpInputName",
    "McpInputSource",
    "McpToolName",
    "PolicyDocumentRef",
    "Requirement",
    "RequirementConditions",
    "RetentionBasis",
    "RetentionRule",
    "RuleLayer",
    "RuleSet",
    "SettingsError",
    "SheetBackend",
    "SheetSettings",
    "SignoffSettings",
    "SlackChannel",
    "ThresholdKey",
    "Tone",
    "ToolName",
    "Weakening",
    "describe_errors",
    "load_client_defaults",
    "load_client_settings",
    "load_rule_sets",
    "weakened_fields",
]
