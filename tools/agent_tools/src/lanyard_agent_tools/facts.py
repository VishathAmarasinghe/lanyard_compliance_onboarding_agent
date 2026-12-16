"""What the harness knows about a case before the agent starts (architecture section 9).

`CaseFacts` is loaded once per run from Postgres by the workflow (never by a tool, never from
the model): the client's settings and effective rule set, the placement and candidate, every
file on the case (passed, refused at the scan or at intake, ignored), links found in emails,
the latest email body, the client's templates and what a coordinator has already recorded.
Tools read it through the `ToolContext`; nothing here can be set by the model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from uuid import UUID

from lanyard_contracts.common import DocumentType, EmailPurpose
from lanyard_contracts.documents import Extraction, Pay
from lanyard_contracts.events import FailureReason, ImageQuality
from lanyard_contracts.intake import LinkKind
from lanyard_contracts.settings import ClientSettings, Requirement, RuleLayer


@dataclass(frozen=True)
class EffectiveRequirement:
    """One required item of the case's rule set, with the layer and version it came from."""

    requirement: Requirement
    layer: RuleLayer
    scope: str
    rule_set_version: int

    @property
    def requirement_id(self) -> str:
        return self.requirement.requirement_id

    @property
    def citation(self) -> str:
        """`rule:<requirement id>`: a reason may cite the rule set itself."""
        return f"rule:{self.requirement.requirement_id}"

    @property
    def accepted_types(self) -> frozenset[DocumentType]:
        accepted = set(self.requirement.conditions.accepted_types)
        accepted.add(self.requirement.document_type)
        return frozenset(accepted)


@dataclass(frozen=True)
class PlacementFacts:
    placement_id: UUID
    role: str
    country: str
    contract_type: str
    start_date: date
    location: str | None = None
    end_date: date | None = None
    pay: Pay | None = None
    """The agreed pay on the placement record, when a coordinator set it (SPEC-38)."""


@dataclass(frozen=True)
class CandidateFacts:
    candidate_id: UUID
    full_name: str
    email: str | None


@dataclass(frozen=True)
class CaseDocument:
    """A passed file on the case, as intake recorded it (one row per file until it is read)."""

    document_id: UUID
    file_id: UUID
    filename: str
    true_type: str
    pages: tuple[int, ...]
    clean_key: str
    sha256: str
    source: str
    upload_id: UUID | None = None
    image_quality: ImageQuality | None = None
    name_mismatch: bool = False
    document_type: DocumentType = DocumentType.UNKNOWN
    type_override: DocumentType | None = None
    """The type a coordinator named for an unknown document (SPEC-16 R16-3)."""

    @property
    def citation(self) -> str:
        return f"document:{self.document_id}"


@dataclass(frozen=True)
class RefusedFile:
    """A file that did not pass the scan, or was refused at intake."""

    file_id: UUID
    filename: str
    reason: FailureReason
    source: str

    @property
    def citation(self) -> str:
        return f"scan:{self.file_id}"


@dataclass(frozen=True)
class IgnoredPart:
    """An inline image below the size floor (a logo or signature), recorded and not scanned."""

    filename: str
    reason: str


@dataclass(frozen=True)
class LinkFacts:
    host: str
    kind: LinkKind

    @property
    def citation(self) -> str:
        return f"intake:link:{self.host}"


@dataclass(frozen=True)
class EmailBodyFacts:
    """The latest email's body: untrusted data, readable as a pseudo-document (R14-2)."""

    email_id: UUID
    text: str
    subject: str
    received_at: datetime
    message_id: str
    references: tuple[str, ...] = ()
    provider_thread_id: str | None = None

    @property
    def document_ref(self) -> str:
        return f"email:{self.email_id}"


@dataclass(frozen=True)
class EmailTemplate:
    subject: str
    body: str


@dataclass(frozen=True)
class CaseFacts:
    tenant_id: str
    case_id: str
    case_version: int
    client_id: str
    client_name: str
    settings: ClientSettings
    settings_version: int
    requirements: tuple[EffectiveRequirement, ...]
    rule_set_versions: dict[str, int] = field(default_factory=dict)
    """'<layer>:<scope>' to the version used, for `VersionsUsed`."""
    placement: PlacementFacts | None = None
    candidate: CandidateFacts | None = None
    documents: tuple[CaseDocument, ...] = ()
    refused_files: tuple[RefusedFile, ...] = ()
    ignored_parts: tuple[IgnoredPart, ...] = ()
    links: tuple[LinkFacts, ...] = ()
    email_body: EmailBodyFacts | None = None
    templates: dict[EmailPurpose, EmailTemplate] = field(default_factory=dict)
    hr_contact: str | None = None
    coordinator_name: str = "The TalentBridge compliance team"
    rtw_recorded: bool = False
    coordinator_verified: frozenset[str] = frozenset()
    """Requirement IDs a coordinator has verified (right-to-work records, review decisions)."""
    stored_extractions: dict[UUID, tuple[Extraction, ...]] = field(default_factory=dict)
    """File ID to what an earlier pass read from it, so a file is never read twice."""
    triage: bool = False

    @property
    def requirement_ids(self) -> frozenset[str]:
        return frozenset(r.requirement_id for r in self.requirements)

    def requirement(self, requirement_id: str) -> EffectiveRequirement | None:
        for req in self.requirements:
            if req.requirement_id == requirement_id:
                return req
        return None

    def document(self, document_id: UUID) -> CaseDocument | None:
        for doc in self.documents:
            if doc.document_id == document_id or doc.file_id == document_id:
                return doc
        return None

    def photo_set(self, document: CaseDocument) -> tuple[CaseDocument, ...]:
        """The photos read together with this one (SPEC-37): every image of the same upload
        that a coordinator has not typed and no earlier pass has read, in file order. A photo
        outside any set (a PDF, a typed or already-read photo, a lone photo) is its own set.
        Photos of two uploads are never one set."""

        def joinable(doc: CaseDocument) -> bool:
            return (
                doc.true_type.startswith("image/")
                and doc.type_override is None
                and doc.upload_id is not None
                and doc.file_id not in self.stored_extractions
            )

        if not joinable(document):
            return (document,)
        members = tuple(
            d for d in self.documents if joinable(d) and d.upload_id == document.upload_id
        )
        return members if len(members) > 1 else (document,)

    @property
    def stored_documents(self) -> tuple[Extraction, ...]:
        """Every stored extraction once (one spanning two photos is stored under both)."""
        seen: dict[UUID, Extraction] = {}
        for extractions in self.stored_extractions.values():
            for extraction in extractions:
                seen.setdefault(extraction.document_id, extraction)
        return tuple(seen.values())

    @property
    def harness_citations(self) -> frozenset[str]:
        """Evidence IDs the harness itself vouches for: refused files, links, the empty case,
        the rule set, and each file on the case."""
        ids = {f.citation for f in self.refused_files}
        ids |= {link.citation for link in self.links}
        ids |= {r.citation for r in self.requirements}
        ids |= {d.citation for d in self.documents}
        if not self.documents and not self.refused_files:
            ids.add("intake:no_files")
        if self.email_body is not None:
            ids.add(self.email_body.document_ref)
        return frozenset(ids)
