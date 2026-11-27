"""Document types, evidence and the typed extraction of each document (architecture section 11).

Every extracted value carries its evidence, the model's own confidence, the code checks run on
it and a confidence computed by code. "Not found" is a valid answer; nothing is guessed.

`ExtractedField` is the architecture's `Field[T]`. It is used only through concrete aliases
(`StrField`, `DateField`, ...) so the generated JSON Schema and TypeScript stay readable.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from lanyard_contracts.common import (
    SENSITIVE,
    CitationId,
    Confidence,
    ContractModel,
    ContractType,
    CurrencyCode,
    DocumentType,
    EmailAddress,
    Money,
    Note,
    PageNumber,
    ShortText,
    Slug,
)

Fraction = Annotated[float, Field(ge=0, le=1)]

BBox = tuple[Fraction, Fraction, Fraction, Fraction]
"""x0, y0, x1, y1 as fractions of the page width and height."""


class FieldStatus(StrEnum):
    """Whether a value was read. The PRD's "missing" is `not_found` (REVIEW C02)."""

    FOUND = "found"
    NOT_FOUND = "not_found"
    UNREADABLE = "unreadable"


class EvidenceSource(StrEnum):
    """What the evidence points at: a file, or the body of the email (REVIEW G05)."""

    FILE = "file"
    EMAIL_BODY = "email_body"


class Evidence(ContractModel):
    """Where a value was read: the file (or email body), the page and the exact text."""

    source: EvidenceSource = EvidenceSource.FILE
    file_id: Annotated[str, StringConstraints(min_length=1, max_length=200)] = Field(
        description="The file ID, or the inbound email ID when source is 'email_body'."
    )
    page: PageNumber | None = Field(default=None, description="Required for files.")
    quote: Annotated[str, StringConstraints(min_length=1, max_length=2000)] = Field(
        description="The exact text as read."
    )
    bbox: BBox | None = Field(
        default=None, description="Optional box on the page; vision readers rarely give one."
    )

    @model_validator(mode="after")
    def _page_matches_source(self) -> Self:
        if self.source is EvidenceSource.FILE and self.page is None:
            raise ValueError("evidence from a file needs a page")
        if self.source is EvidenceSource.EMAIL_BODY and (self.page or self.bbox) is not None:
            raise ValueError("evidence from the email body has no page or bbox")
        return self


class CheckOutcome(StrEnum):
    """Result of a code check."""

    PASS = "pass"  # noqa: S105 - a check outcome, not a password
    FAIL = "fail"
    INCONCLUSIVE = "inconclusive"


class CheckResult(ContractModel):
    """One code check (MRZ digits, NIC birth date, dates, name match). Reasons cite `check_id`."""

    check_id: CitationId
    check: Slug = Field(description="The check's name, for example 'mrz_check_digits'.")
    outcome: CheckOutcome
    detail: Note | None = None


class ExtractedField[T](ContractModel):
    """One extracted value with its evidence and confidence (the architecture's `Field[T]`)."""

    value: T | None = None
    status: FieldStatus
    evidence: Evidence | None = None
    model_confidence: Confidence = Field(description="What the model reported.")
    checks: list[CheckResult] = Field(default_factory=list)
    confidence: Confidence = Field(
        description="Computed by code from the checks; the gate uses it."
    )

    @model_validator(mode="after")
    def _status_matches_value(self) -> Self:
        if self.status is FieldStatus.FOUND:
            if self.value is None or self.evidence is None:
                raise ValueError("a found value needs both value and evidence")
        elif self.value is not None:
            raise ValueError(f"a value marked {self.status.value} must be null")
        return self


class Sex(StrEnum):
    """Sex as printed on an identity document."""

    F = "F"
    M = "M"
    X = "X"


class RtwEvidenceKind(StrEnum):
    """What a candidate offered as UK right-to-work evidence."""

    PASSPORT = "passport"
    SHARE_CODE = "share_code"
    BRP = "brp"
    OTHER = "other"


class ClearanceResult(StrEnum):
    """The outcome printed on a police clearance certificate."""

    NO_RECORD = "no_record"
    RECORD_FOUND = "record_found"


class PayPeriod(StrEnum):
    """The period a pay amount is quoted for."""

    HOUR = "hour"
    DAY = "day"
    MONTH = "month"
    YEAR = "year"


class Pay(ContractModel):
    """A pay figure from an offer or contract. Sensitive: never sent to Slack (PRD F24)."""

    amount: Money
    currency: CurrencyCode
    period: PayPeriod


class StrField(ExtractedField[str]):
    """An extracted text value."""


class DateField(ExtractedField[date]):
    """An extracted date, normalised to YYYY-MM-DD."""


class BoolField(ExtractedField[bool]):
    """An extracted yes or no, such as whether a document is signed."""


class SexField(ExtractedField[Sex]):
    """An extracted sex marker."""


class ContractTypeField(ExtractedField[ContractType]):
    """An extracted contract type, mapped to Lanyard's values."""


class RtwEvidenceKindField(ExtractedField[RtwEvidenceKind]):
    """The kind of right-to-work evidence offered."""


class ClearanceResultField(ExtractedField[ClearanceResult]):
    """The result printed on a police clearance."""


class PayField(ExtractedField[Pay]):
    """An extracted pay figure."""


SensitiveStr = Annotated[StrField, Field(json_schema_extra=SENSITIVE)]
"""A text field holding personal data: masked in logs, never sent to Slack."""

SensitiveDate = Annotated[DateField, Field(json_schema_extra=SENSITIVE)]
"""A date field holding personal data, such as a date of birth."""

SensitivePay = Annotated[PayField, Field(json_schema_extra=SENSITIVE)]
"""A pay field: never sent to Slack (PRD F24)."""


# ------------------------------------------------------------------------- document schemas


class PassportData(ContractModel):
    """A passport's data page, including the machine-readable lines."""

    document_type: Literal[DocumentType.PASSPORT] = DocumentType.PASSPORT
    surname: StrField
    given_names: StrField
    nationality: StrField
    passport_number: SensitiveStr
    date_of_birth: SensitiveDate
    sex: SexField
    issue_date: DateField
    expiry_date: DateField
    issuing_country: StrField
    mrz_line_1: SensitiveStr
    mrz_line_2: SensitiveStr


class NicData(ContractModel):
    """A Sri Lankan national identity card (old or new number format)."""

    document_type: Literal[DocumentType.NIC] = DocumentType.NIC
    full_name: StrField
    nic_number: SensitiveStr
    date_of_birth: SensitiveDate
    sex: SexField
    address: SensitiveStr
    issue_date: DateField


class BrpData(ContractModel):
    """A UK biometric residence permit. Not accepted as right-to-work evidence since April 2022."""

    document_type: Literal[DocumentType.BRP] = DocumentType.BRP
    full_name: StrField
    brp_number: SensitiveStr
    date_of_birth: SensitiveDate
    nationality: StrField
    permit_type: StrField
    expiry_date: DateField
    remarks: StrField


class ShareCodeResultData(ContractModel):
    """The result page of a UK online right-to-work check made with a share code."""

    document_type: Literal[DocumentType.SHARE_CODE_RESULT] = DocumentType.SHARE_CODE_RESULT
    full_name: StrField
    date_of_birth: SensitiveDate
    share_code: StrField
    work_permission: StrField
    permission_expiry_date: DateField
    checked_on: DateField
    reference_number: StrField


class RightToWorkEvidenceData(ContractModel):
    """What a candidate sent as UK right-to-work evidence (PRD data captured)."""

    document_type: Literal[DocumentType.RIGHT_TO_WORK_EVIDENCE] = (
        DocumentType.RIGHT_TO_WORK_EVIDENCE
    )
    full_name: StrField
    evidence_kind: RtwEvidenceKindField
    share_code: StrField
    nationality: StrField


class DegreeCertificateData(ContractModel):
    """A degree certificate."""

    document_type: Literal[DocumentType.DEGREE_CERTIFICATE] = DocumentType.DEGREE_CERTIFICATE
    holder_name: StrField
    degree: StrField
    field_of_study: StrField
    university: StrField
    award_date: DateField
    certificate_number: StrField


class PoliceClearanceData(ContractModel):
    """A Sri Lankan police clearance certificate."""

    document_type: Literal[DocumentType.POLICE_CLEARANCE] = DocumentType.POLICE_CLEARANCE
    full_name: StrField
    identity_number: SensitiveStr
    certificate_number: StrField
    issue_date: DateField
    result: ClearanceResultField


class SignedNdaData(ContractModel):
    """A client non-disclosure agreement."""

    document_type: Literal[DocumentType.SIGNED_NDA] = DocumentType.SIGNED_NDA
    signatory_name: StrField
    client_name: StrField
    signed: BoolField
    signed_date: DateField


class BackgroundCheckConsentData(ContractModel):
    """A background-check consent form."""

    document_type: Literal[DocumentType.BACKGROUND_CHECK_CONSENT] = (
        DocumentType.BACKGROUND_CHECK_CONSENT
    )
    full_name: StrField
    client_name: StrField
    signed: BoolField
    signed_date: DateField


class BankDetailsData(ContractModel):
    """A bank letter or bank details form."""

    document_type: Literal[DocumentType.BANK_DETAILS] = DocumentType.BANK_DETAILS
    account_holder: StrField
    bank_name: StrField
    branch: StrField
    account_number: SensitiveStr
    letter_date: DateField


class OfferContractData(ContractModel):
    """An offer letter or contract (REVIEW G04)."""

    document_type: Literal[DocumentType.OFFER_CONTRACT] = DocumentType.OFFER_CONTRACT
    candidate_name: StrField
    client_name: StrField
    role: StrField
    contract_type: ContractTypeField
    start_date: DateField
    end_date: DateField
    location: StrField
    signed: BoolField
    signed_date: DateField
    pay: SensitivePay


class EmergencyContactData(ContractModel):
    """An emergency contact, from a form or from the email body (REVIEW C14)."""

    document_type: Literal[DocumentType.EMERGENCY_CONTACT] = DocumentType.EMERGENCY_CONTACT
    name: StrField
    relationship: StrField
    phone: SensitiveStr


class RowIssue(ContractModel):
    """A problem with one cell of a roster row; the raw value stays in `raw_cells`."""

    field: Slug
    code: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{1,63}$")]
    message: Note


class RosterRow(ContractModel):
    """One row of a joiner roster. Invalid cells are null with an issue, never guessed."""

    row_number: int = Field(ge=1, description="The row's number in the sheet, header included.")
    name: ShortText | None = None
    email: EmailAddress | None = Field(default=None, json_schema_extra=SENSITIVE)
    phone: Annotated[str, StringConstraints(max_length=40)] | None = Field(
        default=None, json_schema_extra=SENSITIVE
    )
    role: ShortText | None = None
    start_date: date | None = None
    identity_number: Annotated[str, StringConstraints(max_length=40)] | None = Field(
        default=None, description="NIC or passport number.", json_schema_extra=SENSITIVE
    )
    contract_type: ContractType | None = None
    raw_cells: list[Annotated[str, StringConstraints(max_length=1000)]] = Field(
        description="Every cell as text; formulas are kept as plain text and never evaluated."
    )
    issues: list[RowIssue] = Field(default_factory=list)


class JoinerRosterData(ContractModel):
    """A spreadsheet of new joiners; each valid row becomes a case (PRD B7, Act 3)."""

    document_type: Literal[DocumentType.JOINER_ROSTER] = DocumentType.JOINER_ROSTER
    header: list[Annotated[str, StringConstraints(max_length=200)]]
    rows: list[RosterRow]


class UnknownDocumentData(ContractModel):
    """A document Lanyard could not classify; a coordinator names it (PRD edge cases)."""

    document_type: Literal[DocumentType.UNKNOWN] = DocumentType.UNKNOWN
    summary: Note | None = Field(
        default=None, description="What the reader thinks the document is, in a few words."
    )


DocumentData = Annotated[
    PassportData
    | NicData
    | BrpData
    | ShareCodeResultData
    | RightToWorkEvidenceData
    | DegreeCertificateData
    | PoliceClearanceData
    | SignedNdaData
    | BackgroundCheckConsentData
    | BankDetailsData
    | OfferContractData
    | EmergencyContactData
    | JoinerRosterData
    | UnknownDocumentData,
    Field(discriminator="document_type"),
]
"""The typed data of one document, chosen by `document_type`."""


class SecurityFlagKind(StrEnum):
    """Why a document is treated as a security issue."""

    HIDDEN_INSTRUCTIONS = "hidden_instructions"
    TAMPERING_SUSPECTED = "tampering_suspected"


class SecurityFlag(ContractModel):
    """Text in a document that tries to instruct the system, or other signs of tampering."""

    kind: SecurityFlagKind
    evidence: Evidence


class Extraction(ContractModel):
    """One document read from a file: its pages, its typed data and any security flags."""

    document_id: UUID
    file_id: UUID
    schema_version: Literal[1] = 1
    pages: list[PageNumber] = Field(min_length=1)
    data: DocumentData
    identities_detected: int = Field(
        default=1, ge=1, description="More than one means several people's documents in one file."
    )
    security_flags: list[SecurityFlag] = Field(default_factory=list)


__all__ = [
    "BBox",
    "BackgroundCheckConsentData",
    "BankDetailsData",
    "BoolField",
    "BrpData",
    "CheckOutcome",
    "CheckResult",
    "ClearanceResult",
    "ClearanceResultField",
    "ContractTypeField",
    "DateField",
    "DegreeCertificateData",
    "DocumentData",
    "DocumentType",
    "EmergencyContactData",
    "Evidence",
    "EvidenceSource",
    "ExtractedField",
    "Extraction",
    "FieldStatus",
    "JoinerRosterData",
    "NicData",
    "OfferContractData",
    "PassportData",
    "Pay",
    "PayField",
    "PayPeriod",
    "PoliceClearanceData",
    "RightToWorkEvidenceData",
    "RosterRow",
    "RowIssue",
    "RtwEvidenceKind",
    "RtwEvidenceKindField",
    "SecurityFlag",
    "SecurityFlagKind",
    "Sex",
    "SexField",
    "ShareCodeResultData",
    "SignedNdaData",
    "StrField",
    "UnknownDocumentData",
]
