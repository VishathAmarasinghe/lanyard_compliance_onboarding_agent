"""What the reader reads: a scanned file from the clean bucket, or the body of an email."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from uuid import UUID

from lanyard_contracts.common import DocumentType
from lanyard_contracts.events import ImageQuality, PassedVerdict

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ROSTER_TYPES = frozenset(
    {
        "text/csv",
        "application/csv",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }
)


@dataclass(frozen=True)
class FileSource:
    """A file that passed the scan, with its clean bytes."""

    file_id: UUID
    filename: str
    true_type: str
    data: bytes = field(repr=False)
    image_quality: ImageQuality | None = None
    type_override: DocumentType | None = None
    """A coordinator named the document's type (SPEC-16 R16-3): every page is read as it."""

    @classmethod
    def from_verdict(cls, verdict: PassedVerdict, data: bytes) -> FileSource:
        return cls(
            file_id=verdict.file_id,
            filename=verdict.filename,
            true_type=verdict.true_type,
            data=data,
            image_quality=verdict.image_quality,
        )

    @property
    def is_pdf(self) -> bool:
        return self.true_type == PDF

    @property
    def is_docx(self) -> bool:
        return self.true_type == DOCX

    @property
    def is_image(self) -> bool:
        return self.true_type.startswith("image/")

    @property
    def is_roster(self) -> bool:
        return self.true_type in ROSTER_TYPES


@dataclass(frozen=True)
class EmailBodySource:
    """The text of an inbound email, read as a pseudo-document (R11-2)."""

    email_id: UUID
    text: str = field(repr=False)


@dataclass(frozen=True)
class ReadContext:
    """What the reader knows about the case: the placement's country sets the date convention
    for documents that do not say where they were issued, and `today` dates the expiry check."""

    today: date
    country: str | None = None
