"""What a search returns: cited chunks, or "no rule found" with its reason code (R13-3).

Each hit carries everything a citation needs (chunk ID, document, version, section path,
clause, page, effective date and the exact text) as the contract's `RetrievedChunk`, so the
citation guard (SPEC-14) can check that a reason's quoted words are in the text it cites, and a
reviewer can open the clause without a second lookup.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from lanyard_contracts.api import KnowledgeSearchResponse, RetrievedChunk
from lanyard_contracts.knowledge import PolicyChunkPayload

NO_RULE_FOUND = "NO_RULE_FOUND"
"""The reason code the gate turns into an escalation (architecture section 15)."""

CHUNK_PREFIX = "chunk:"


def chunk_citation(point_id: str) -> str:
    """The citation ID of a chunk: `chunk:<point id>`; check IDs start with `check:`."""
    return f"{CHUNK_PREFIX}{point_id}"


class Layer(StrEnum):
    """Which rule layer a chunk comes from. Client rules rank above shared ones."""

    CLIENT = "client"
    SHARED = "shared"


@dataclass(frozen=True)
class SearchHit:
    chunk: RetrievedChunk
    layer: Layer
    fused_score: float
    rerank_score: float | None
    """None when the reranker was unavailable and the fused order was kept (degraded)."""
    ranks: dict[str, int] = field(default_factory=dict)
    header: str = ""
    document_key: str = ""
    """Stable across versions ('<scope>/<name>'); the benchmark judges chunks by it."""
    document_id: str = ""
    """The `knowledge_documents` row of the version, so a citation opens its content view."""
    chunk_index: int | None = None

    @property
    def chunk_id(self) -> str:
        return self.chunk.chunk_id


def to_chunk(point_id: str, payload: PolicyChunkPayload, score: float) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_citation(point_id),
        scope=payload.client,
        document_title=payload.document,
        document_version=payload.version,
        section_path=list(payload.section_path),
        clause=payload.clause,
        page=payload.page,
        effective_date=payload.effective_date,
        text=payload.text,
        score=score,
    )


@dataclass(frozen=True)
class SearchResult:
    query: str
    hits: tuple[SearchHit, ...]
    degraded: bool = False
    degraded_reasons: tuple[str, ...] = ()
    collections: dict[str, str] = field(default_factory=dict)
    """Alias to the physical collection it pointed at, for `VersionsUsed.index_versions`."""
    dropped_for_isolation: int = 0

    @property
    def no_rule_found(self) -> bool:
        return not self.hits

    @property
    def reason_code(self) -> str | None:
        return NO_RULE_FOUND if self.no_rule_found else None

    @property
    def chunk_ids(self) -> list[str]:
        return [hit.chunk_id for hit in self.hits]

    def to_response(self) -> KnowledgeSearchResponse:
        """The admin test-search response (`POST /admin/knowledge/search`, SPEC-20)."""
        return KnowledgeSearchResponse(
            no_rule_found=self.no_rule_found, chunks=[hit.chunk for hit in self.hits]
        )
