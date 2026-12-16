"""What the model returns: a raw reading per field, derived from the contract's document schemas.

The contract (`packages/contracts`, `documents.py`) defines each document type's fields. The model
does not fill those directly: it returns, for each field, the text it read, the exact quote, the
page and its own confidence, and code turns that into the typed `ExtractedField` (parsing dates,
verifying the quote is on the page, running checks, computing confidence). The reading schema is
built from the contract model's field names at import time, so a field added to the contract is
read without editing this file, and no shape is redefined here.
"""

from __future__ import annotations

from enum import StrEnum
from functools import cache
from typing import Any, Literal, cast

from lanyard_contracts.common import DocumentType, SupportingKind
from lanyard_contracts.documents import (
    AwardStatusField,
    BackgroundCheckConsentData,
    BankDetailsData,
    BoolField,
    BrpData,
    ClearanceResultField,
    ContractTypeField,
    DateField,
    DegreeCertificateData,
    EmergencyContactData,
    IntField,
    NicData,
    NicSidesField,
    OfferContractData,
    PassportData,
    PayField,
    PoliceClearanceData,
    RightToWorkEvidenceData,
    RtwEvidenceKindField,
    SexField,
    ShareCodeResultData,
    SignedNdaData,
    StrField,
    SupportingDocumentData,
)
from pydantic import BaseModel, ConfigDict, Field, create_model


class FieldKind(StrEnum):
    TEXT = "text"
    DATE = "date"
    BOOL = "bool"
    SEX = "sex"
    CONTRACT_TYPE = "contract_type"
    RTW_KIND = "rtw_kind"
    CLEARANCE = "clearance"
    PAY = "pay"
    INT = "int"
    NIC_SIDES = "nic_sides"
    AWARD_STATUS = "award_status"


_KINDS: dict[type[Any], FieldKind] = {
    StrField: FieldKind.TEXT,
    DateField: FieldKind.DATE,
    BoolField: FieldKind.BOOL,
    SexField: FieldKind.SEX,
    ContractTypeField: FieldKind.CONTRACT_TYPE,
    RtwEvidenceKindField: FieldKind.RTW_KIND,
    ClearanceResultField: FieldKind.CLEARANCE,
    PayField: FieldKind.PAY,
    IntField: FieldKind.INT,
    NicSidesField: FieldKind.NIC_SIDES,
    AwardStatusField: FieldKind.AWARD_STATUS,
}

CODE_SET_FIELDS: dict[DocumentType, frozenset[str]] = {
    # The kind comes from the page's classification and the label from a person, never from
    # what the page says about itself (SPEC-37).
    DocumentType.SUPPORTING_DOCUMENT: frozenset({"kind", "label"}),
    # Counted by code from the initials marks; never asked of the model (SPEC-37).
    DocumentType.OFFER_CONTRACT: frozenset({"initialled_every_page"}),
}
"""Fields of a contract model that code fills, so the model's reading leaves them out."""

DATA_MODELS: dict[DocumentType, type[BaseModel]] = {
    DocumentType.PASSPORT: PassportData,
    DocumentType.NIC: NicData,
    DocumentType.BRP: BrpData,
    DocumentType.SHARE_CODE_RESULT: ShareCodeResultData,
    DocumentType.RIGHT_TO_WORK_EVIDENCE: RightToWorkEvidenceData,
    DocumentType.DEGREE_CERTIFICATE: DegreeCertificateData,
    DocumentType.POLICE_CLEARANCE: PoliceClearanceData,
    DocumentType.SIGNED_NDA: SignedNdaData,
    DocumentType.BACKGROUND_CHECK_CONSENT: BackgroundCheckConsentData,
    DocumentType.BANK_DETAILS: BankDetailsData,
    DocumentType.OFFER_CONTRACT: OfferContractData,
    DocumentType.EMERGENCY_CONTACT: EmergencyContactData,
    DocumentType.SUPPORTING_DOCUMENT: SupportingDocumentData,
}
"""Every type the reader extracts. Rosters go to the roster import (SPEC-19); `unknown` has
no fields."""

READABLE_TYPES = tuple(DATA_MODELS)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RawField(_Strict):
    """One field as the model read it."""

    status: Literal["found", "not_found", "unreadable"]
    value: str | None = Field(default=None, description="The value, lightly normalised.")
    quote: str | None = Field(default=None, description="The exact text as printed.")
    page: int | None = Field(default=None, description="The page the quote is on.")
    confidence: float = Field(default=0.0, ge=0, le=1)
    handwritten: bool = False


class Reading(_Strict):
    """Base of every per-type reading; the fields are added by `reading_model`."""

    summary: str | None = Field(default=None, description="A few words naming the document.")

    def fields(self) -> dict[str, RawField]:
        return {name: cast("RawField", getattr(self, name)) for name in field_names_of(self)}


def field_names_of(reading: Reading) -> list[str]:
    return [name for name in type(reading).model_fields if name != "summary"]


@cache
def field_kinds(document_type: DocumentType) -> dict[str, FieldKind]:
    """Each field the model reads for a type and how its text is parsed (code-set fields and
    `document_type` are left out)."""
    model = DATA_MODELS[document_type]
    skip = CODE_SET_FIELDS.get(document_type, frozenset()) | {"document_type"}
    kinds: dict[str, FieldKind] = {}
    for name, info in model.model_fields.items():
        if name in skip:
            continue
        annotation = info.annotation
        kind = _KINDS.get(annotation) if isinstance(annotation, type) else None
        if kind is None:
            raise TypeError(f"{model.__name__}.{name}: no reader for {annotation!r}")
        kinds[name] = kind
    return kinds


@cache
def reading_model(document_type: DocumentType) -> type[Reading]:
    """The structured-output schema for one document type, for example `PassportReading`."""
    name = "".join(part.title() for part in document_type.value.split("_")) + "Reading"
    fields: dict[str, Any] = {key: (RawField, ...) for key in field_kinds(document_type)}
    return create_model(name, __base__=Reading, **fields)


ClassifiableType = Literal[
    "passport",
    "nic",
    "brp",
    "share_code_result",
    "right_to_work_evidence",
    "degree_certificate",
    "police_clearance",
    "signed_nda",
    "background_check_consent",
    "bank_details",
    "offer_contract",
    "emergency_contact",
    "cover_letter",
    "cv",
    "academic_transcript",
    "reference_letter",
    "service_letter",
    "professional_certificate",
    "unknown",
]
"""The document types and the machine supporting kinds a page can be classified as. A kind
answer becomes `supporting_document` with that kind; `other` is never offered (people only)."""

SUPPORTING_ANSWERS: frozenset[str] = frozenset(k.value for k in SupportingKind) - {"other"}


class PageClassification(_Strict):
    """The vision model's answer to "what kind of document is this page?"."""

    document_type: ClassifiableType
    confidence: float = Field(ge=0, le=1)
    script: Literal["latin", "sinhala", "tamil", "other"] = "latin"
    handwritten: bool = False
    summary: str | None = None
    page_number: int | None = Field(
        default=None, ge=1, description="k of a 'Page k of n' printed on the page, else null."
    )
    page_total: int | None = Field(
        default=None, ge=1, description="n of a 'Page k of n' printed on the page, else null."
    )
    form_reference: str | None = Field(
        default=None, description="A form reference printed on the page, e.g. 'TB-F-03'."
    )
    holder_name: str | None = Field(
        default=None, description="The name of the person the page is about, as printed."
    )
