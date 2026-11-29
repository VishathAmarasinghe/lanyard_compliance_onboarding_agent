"""Inbound email and upload records (review addition R01-1).

The API writes these when an email or a manual upload arrives, before any file is scanned.
Email text is untrusted data: it is shown and searched, never followed as instructions.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from lanyard_contracts.common import (
    ContractModel,
    EmailAddress,
    Hostname,
    MimeType,
    Sha256,
)


class UploadPurpose(StrEnum):
    """What an upload is for: a candidate's case, or a policy document for retrieval."""

    CASE = "case"
    POLICY = "policy"


class FileSource(StrEnum):
    """Where a file came from inside an email or upload."""

    ATTACHMENT = "attachment"
    INLINE_IMAGE = "inline_image"
    ARCHIVE_MEMBER = "archive_member"
    FORWARDED_ATTACHMENT = "forwarded_attachment"
    MANUAL_UPLOAD = "manual_upload"


class AuthResult(StrEnum):
    """SPF or DKIM result as reported by the email provider."""

    PASS = "pass"  # noqa: S105 - an SPF result, not a password
    FAIL = "fail"
    SOFTFAIL = "softfail"
    NEUTRAL = "neutral"
    NONE = "none"
    TEMPERROR = "temperror"
    PERMERROR = "permerror"


class LinkKind(StrEnum):
    """Kind of link found in an email body. Links are recorded, never fetched."""

    GOOGLE_DRIVE = "google_drive"
    ONEDRIVE = "onedrive"
    DROPBOX = "dropbox"
    WETRANSFER = "wetransfer"
    OTHER_FILE_SHARING = "other_file_sharing"
    OTHER = "other"


class MatchReason(StrEnum):
    """How an upload was matched to its case (SPEC-09 R09-1; SPEC-30 adds sender trust)."""

    THREAD = "thread"
    SUBJECT = "subject"
    EXPLICIT_CASE = "explicit_case"
    EXPLICIT_PLACEMENT = "explicit_placement"
    SENDER = "sender"
    AMBIGUOUS = "ambiguous"
    NONE = "none"
    UNVERIFIED_SENDER = "unverified_sender"
    """The sender failed SPF/DKIM alignment, so its address could not be used (triage)."""


class PersonDocumentsMoved(ContractModel):
    """The `documents_moved_out` case event (SPEC-30 build 5): another person's documents in
    this case's email went to that person's own case. IDs only, never identity values."""

    case_id: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$")]
    document_ids: list[UUID] = Field(min_length=1)
    triage: bool = Field(description="No single active placement matched; a person chooses.")


class LinkFound(ContractModel):
    """A link in an email body: only its host and kind are kept, never the full URL."""

    host: Hostname
    kind: LinkKind


HeaderValue = Annotated[str, StringConstraints(min_length=1, max_length=998)]


class InboundEmail(ContractModel):
    """One received email, as recorded by the API (deduplicated by `message_id`)."""

    email_id: UUID
    message_id: HeaderValue = Field(description="The RFC 5322 Message-ID header.")
    in_reply_to: HeaderValue | None = None
    references: list[HeaderValue] = Field(default_factory=list)
    provider_thread_id: HeaderValue | None = Field(
        default=None, description="The mail provider's thread ID (Gmail threadId), if any."
    )
    from_: EmailAddress = Field(alias="from")
    to: list[EmailAddress] = Field(min_length=1)
    cc: list[EmailAddress] = Field(default_factory=list)
    subject: Annotated[str, StringConstraints(max_length=998)] = ""
    body_text: str = Field(description="Plain-text body. Untrusted data, never instructions.")
    received_at: AwareDatetime
    spf: AuthResult
    dkim: AuthResult
    auth_domain: Annotated[str, StringConstraints(min_length=1, max_length=253)] | None = Field(
        default=None,
        description=(
            "The From organisational domain when DKIM or SPF passed aligned to it (DMARC relaxed "
            "alignment); null when the sender could not be verified (SPEC-30)."
        ),
    )
    links_found: list[LinkFound] = Field(default_factory=list)
    is_forward: bool = False
    forwarded_from: EmailAddress | None = Field(
        default=None, description="The original sender when the email is a forward."
    )

    @model_validator(mode="after")
    def _forward_fields_agree(self) -> Self:
        if self.forwarded_from is not None and not self.is_forward:
            raise ValueError("forwarded_from is set but is_forward is false")
        return self


class UploadFile(ContractModel):
    """One file of an upload, before it is scanned."""

    upload_id: UUID
    file_id: UUID
    sha256: Sha256
    filename: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    declared_type: MimeType = Field(description="The media type the sender declared.")
    size: int = Field(ge=0, description="Size in bytes.")
    source: FileSource
    parent_file_id: UUID | None = Field(
        default=None, description="The archive this file was unpacked from, for archive members."
    )
    purpose: UploadPurpose

    @model_validator(mode="after")
    def _parent_only_for_archive_members(self) -> Self:
        is_member = self.source is FileSource.ARCHIVE_MEMBER
        if is_member and self.parent_file_id is None:
            raise ValueError("an archive member needs parent_file_id")
        if not is_member and self.parent_file_id is not None:
            raise ValueError("parent_file_id is only allowed for archive members")
        return self


__all__ = [
    "AuthResult",
    "FileSource",
    "InboundEmail",
    "LinkFound",
    "LinkKind",
    "MatchReason",
    "PersonDocumentsMoved",
    "UploadFile",
    "UploadPurpose",
]
