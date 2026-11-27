"""What the vector store holds: policy chunk and entity payloads (architecture section 12).

The ingestion worker (SPEC-12) writes these; retrieval (SPEC-13) reads them and turns policy
chunks into `RetrievedChunk` citations. Each point carries the full payload, so a citation never
needs a second lookup and a payload filter can re-check the client as a second isolation layer.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from lanyard_contracts.common import (
    ContractModel,
    Country,
    KnowledgeScope,
    PageNumber,
    ShortText,
    Slug,
    TenantId,
)

ANY = "any"
"""Payload value for "applies to every country" or "to every contract type"."""

DocumentKey = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,62}/[a-z0-9][a-z0-9_-]{0,80}$"),
    Field(description="Stable ID of a document across its versions: '<scope>/<name>'."),
]

Clause = Annotated[
    str,
    StringConstraints(pattern=r"^[0-9]{1,3}(?:\.[0-9]{1,3}){0,5}$"),
    Field(description="Section number as written in the document, for example '2.1'."),
]

CountryScope = Annotated[
    str,
    StringConstraints(pattern=r"^(?:LK|GB|any)$"),
    Field(description="An ISO country code, or 'any' when the text applies everywhere."),
]

ContractTypeScope = Annotated[
    str,
    StringConstraints(pattern=r"^(?:contractor|fixed_term|permanent|any)$"),
    Field(description="A contract type, or 'any' when the text applies to every engagement."),
]

ChunkText = Annotated[str, StringConstraints(min_length=1, max_length=20_000)]


class KnowledgeDocumentKind(StrEnum):
    """What kind of source a policy chunk comes from (architecture section 12)."""

    ONBOARDING_POLICY = "onboarding_policy"
    AGENCY_STANDARD = "agency_standard"
    COUNTRY_RULES = "country_rules"
    CONTRACT_ANNEX = "contract_annex"
    ACCEPTED_DOCUMENTS = "accepted_documents"


class PolicyChunkPayload(ContractModel):
    """One section chunk of one policy document version, as stored on its Qdrant point."""

    tenant_id: TenantId
    client: KnowledgeScope = Field(description="The client the chunk belongs to, or 'shared'.")
    document_id: UUID = Field(description="The `knowledge_documents` row of this version.")
    document_key: DocumentKey
    document: ShortText = Field(description="Document title.")
    version: ShortText
    document_type: KnowledgeDocumentKind
    section_path: list[ShortText] = Field(
        default_factory=list, description="Headings from the top of the document to the chunk."
    )
    clause: Clause | None = None
    page: PageNumber | None = None
    effective_date: date
    valid_until: date | None = Field(
        default=None,
        description="The next version's effective date: this text no longer applies from then.",
    )
    country: list[CountryScope] = Field(min_length=1)
    contract_type: list[ContractTypeScope] = Field(min_length=1)
    active: bool
    chunk_index: int = Field(ge=0)
    header: Annotated[str, StringConstraints(max_length=1000)] = Field(
        description="One or two sentences placing the chunk in its document (contextual header)."
    )
    text: ChunkText = Field(description="The chunk exactly as in the document, for citations.")

    @model_validator(mode="after")
    def _dates_in_order(self) -> Self:
        if self.valid_until is not None and self.valid_until <= self.effective_date:
            raise ValueError("valid_until must be after effective_date")
        return self


class EntityKind(StrEnum):
    """Which entity list an entity point belongs to."""

    CLIENT = "client"
    INSTITUTION = "institution"


class EntityPayload(ContractModel):
    """A client or an institution, with every name it goes by (`resolve_client`, SPEC-13)."""

    tenant_id: TenantId
    kind: EntityKind
    entity_id: Slug
    canonical_name: ShortText
    names: list[ShortText] = Field(
        min_length=1, description="Canonical name, alternative names and abbreviations."
    )
    country: Country | None = None
    recognised: bool | None = Field(
        default=None, description="Institutions: on the recognised list (SPEC-14)."
    )
    text: ChunkText = Field(description="What was embedded: every name, for dense and BM25.")


class University(ContractModel):
    """A university in `data/reference/universities.yaml` (scope A5, SPEC-12 R12-2).

    `check_university` (SPEC-14) matches a name on a degree by exact name or alternative name;
    `entities__institutions` is built from the same file for `resolve_institution`.
    """

    id: Slug
    name: ShortText = Field(description="Canonical name, as the university writes it.")
    alternative_names: list[ShortText] = Field(
        default_factory=list, description="Other names and abbreviations, for example 'UoM'."
    )
    country: Country
    recognised: bool = Field(description="On the agency's recognised-institution list.")


class UniversityList(ContractModel):
    """The whole reference file."""

    universities: list[University] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [u.id for u in self.universities]
        if len(ids) != len(set(ids)):
            raise ValueError("university ids must be unique")
        return self


__all__ = [
    "ANY",
    "EntityKind",
    "EntityPayload",
    "KnowledgeDocumentKind",
    "PolicyChunkPayload",
    "University",
    "UniversityList",
]
