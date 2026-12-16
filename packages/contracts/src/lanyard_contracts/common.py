"""Base model, constrained primitives and the shared vocabulary every contract uses.

Patterns are written in the subset of regular-expression syntax that Python and JavaScript
read the same way, because they are copied verbatim into the generated Zod schemas.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

SENSITIVE_KEY = "x-lanyard-sensitive"
"""JSON Schema key set on fields that must never leave Lanyard in clear (Slack, logs, traces)."""

SENSITIVE: dict[str, Any] = {SENSITIVE_KEY: True}
"""Pass as `json_schema_extra` to mark a field as sensitive personal or pay data."""


class ContractModel(BaseModel):
    """Base for every contract: immutable, and unknown fields are rejected, not ignored."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_by_alias=True,
        validate_by_name=True,
        serialize_by_alias=True,
    )


# --------------------------------------------------------------------------------- identifiers

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,62}$")]

TenantId = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,62}$"),
    Field(description="The agency, for example 'talentbridge'."),
]

ClientId = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,62}$"),
    Field(description="A client slug, for example 'lumio'. The value 'shared' is reserved."),
]

KnowledgeScope = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,62}$"),
    Field(description="A client slug, or 'shared' for the agency standard and country rules."),
]

CaseId = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$"),
    Field(description="Human-readable case reference, for example 'TB-2026-0142'."),
]

RequirementId = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,95}$"),
    Field(description="Stable ID of a required item in a rule set, for example 'agency.photo_id'."),
]

ReasonCode = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{1,63}$"),
    Field(description="Upper-snake reason code, for example 'DOC_NOT_ACCEPTED'."),
]

CitationId = Annotated[
    str,
    StringConstraints(min_length=1, max_length=200),
    Field(description="A retrieved chunk ID or a code-check ID."),
]

# ------------------------------------------------------------------------------------- values

NonEmptyStr = Annotated[str, StringConstraints(min_length=1)]

ShortText = Annotated[str, StringConstraints(min_length=1, max_length=200)]

Note = Annotated[str, StringConstraints(min_length=1, max_length=2000)]

EmailAddress = Annotated[
    str,
    StringConstraints(max_length=320, pattern=r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$"),
    Field(description="A bare email address, without a display name."),
]

Sha256 = Annotated[
    str,
    StringConstraints(pattern=r"^[0-9a-f]{64}$"),
    Field(description="Lower-case hex SHA-256 of the file's bytes."),
]

ObjectKey = Annotated[
    str,
    StringConstraints(min_length=1, max_length=1024),
    Field(description="Key of an object in the quarantine or clean bucket."),
]

MimeType = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$"),
    Field(description="A lower-case media type, for example 'application/pdf'."),
]

_LABEL = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"

Hostname = Annotated[
    str,
    StringConstraints(max_length=253, pattern=rf"^{_LABEL}(\.{_LABEL})*$"),
    Field(description="A lower-case host name, for example 'drive.google.com'."),
]

Traceparent = Annotated[
    str,
    StringConstraints(pattern=r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$"),
    Field(description="W3C trace context, so one trace follows a case across processes."),
]

Confidence = Annotated[float, Field(ge=0, le=1)]

PageNumber = Annotated[int, Field(ge=1, description="1-based page number.")]

Money = Annotated[
    str,
    StringConstraints(pattern=r"^[0-9]+(\.[0-9]{1,6})?$"),
    Field(description="A non-negative decimal amount as a string, so no precision is lost."),
]

CurrencyCode = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Z]{3}$"),
    Field(description="ISO 4217 currency code, for example 'USD'."),
]

ScalarValue = str | int | float | bool | None
"""A JSON scalar; used where a value's type depends on the field it belongs to."""


# --------------------------------------------------------------------------- shared vocabulary


class DocumentType(StrEnum):
    """Every kind of document Lanyard recognises (architecture section 11, PRD C8)."""

    PASSPORT = "passport"
    NIC = "nic"
    BRP = "brp"
    SHARE_CODE_RESULT = "share_code_result"
    RIGHT_TO_WORK_EVIDENCE = "right_to_work_evidence"
    DEGREE_CERTIFICATE = "degree_certificate"
    POLICE_CLEARANCE = "police_clearance"
    SIGNED_NDA = "signed_nda"
    BACKGROUND_CHECK_CONSENT = "background_check_consent"
    BANK_DETAILS = "bank_details"
    OFFER_CONTRACT = "offer_contract"
    EMERGENCY_CONTACT = "emergency_contact"
    SUPPORTING_DOCUMENT = "supporting_document"
    JOINER_ROSTER = "joiner_roster"
    UNKNOWN = "unknown"


NOT_REQUIREMENT_TYPES: frozenset[DocumentType] = frozenset(
    {DocumentType.UNKNOWN, DocumentType.JOINER_ROSTER, DocumentType.SUPPORTING_DOCUMENT}
)
"""Types no requirement may name or accept: an unknown page, a roster, a supporting document
(SPEC-37). A supporting document is filed and shown, and never satisfies or fails an item."""


class SupportingKind(StrEnum):
    """What a supporting document is (SPEC-37). A closed list kept in code, so page text can
    never add to it. The reader and the agent may set the first six; only a person may set
    `other`, with a short label of their own."""

    COVER_LETTER = "cover_letter"
    CV = "cv"
    ACADEMIC_TRANSCRIPT = "academic_transcript"
    REFERENCE_LETTER = "reference_letter"
    SERVICE_LETTER = "service_letter"
    PROFESSIONAL_CERTIFICATE = "professional_certificate"
    OTHER = "other"


MACHINE_SUPPORTING_KINDS: frozenset[SupportingKind] = frozenset(SupportingKind) - {
    SupportingKind.OTHER
}
"""The kinds Lanyard may set by itself; `other` is for people only."""


class ActionType(StrEnum):
    """Outbound actions. The agent only names them; the workflow runs them after the gate."""

    SAVE_RECORD = "save_record"
    SEND_EMAIL = "send_email"
    NOTIFY_SLACK = "notify_slack"
    APPEND_SHEET_ROW = "append_sheet_row"
    UPDATE_CLIENT_SYSTEM = "update_client_system"


class EmailPurpose(StrEnum):
    """Why an email is sent; picks the template and the approval rule."""

    CANDIDATE_REQUEST = "candidate_request"
    REMINDER = "reminder"
    RESEND_REQUEST = "resend_request"
    WELCOME = "welcome"
    SIGNOFF_REQUEST = "signoff_request"
    CLIENT_HANDOFF = "client_handoff"


class Country(StrEnum):
    """ISO 3166-1 alpha-2 codes of the countries Lanyard has rules for."""

    LK = "LK"
    GB = "GB"


class ContractType(StrEnum):
    """Kind of engagement; rule sets can differ by contract type."""

    CONTRACTOR = "contractor"
    FIXED_TERM = "fixed_term"
    PERMANENT = "permanent"
