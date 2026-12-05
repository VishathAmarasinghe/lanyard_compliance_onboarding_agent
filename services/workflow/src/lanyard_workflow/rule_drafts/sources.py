"""The policy text a draft is made from: the selected versions' chunks, each tagged `P#`.

A client policy is a few dozen chunks, so the drafting agent sees every section's heading and
reads any of them whole; the case agent's retrieval (`lanyard_search_policy`) is there too, for
long policies, limited to the selected versions. Chunks come from the tenant's own points in
each version's own collection (`knowledge_documents.collection`), never from another tenant or
another client. The text is data (rule 14): it goes to the model inside `untrusted-data` tags.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from lanyard_contracts.rule_drafts import DraftCitation, RuleDraftDocument
from lanyard_search_policy import (
    InvalidQuery,
    PolicySearch,
    ScopeError,
    SearchScope,
    SearchUnavailable,
)
from lanyard_search_policy.results import chunk_citation
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

log = logging.getLogger(__name__)

PAGE = 256


class SourcesError(RuntimeError):
    """A selected policy version cannot be drafted from (gone, switched off, not indexed)."""


@dataclass(frozen=True)
class Chunk:
    tag: str
    chunk_id: str
    document_id: str
    title: str
    version: str
    section_path: tuple[str, ...]
    clause: str | None
    page: int | None
    chunk_index: int
    text: str

    @property
    def heading(self) -> str:
        if self.section_path:
            return self.section_path[-1]
        return f"Part {self.chunk_index + 1}"

    def citation(self, quotes: list[str]) -> DraftCitation:
        return DraftCitation(
            chunk_id=self.chunk_id,
            document_id=uuid.UUID(self.document_id),
            document_title=self.title[:200],
            document_version=self.version[:200],
            section_path=[s[:200] for s in self.section_path if s.strip()],
            clause=self.clause[:100] if self.clause else None,
            page=self.page,
            chunk_index=self.chunk_index,
            quotes=quotes,
            text=self.text[:2000],
        )


@dataclass(frozen=True)
class SelectedDocument:
    document_id: str
    title: str
    version: str
    effective_date: date
    collection: str


@dataclass
class PolicySources:
    """The chunks of the selected versions, tagged P1, P2… in document order."""

    documents: tuple[SelectedDocument, ...]
    chunks: dict[str, Chunk] = field(default_factory=dict)
    by_chunk_id: dict[str, str] = field(default_factory=dict)

    def add(self, chunk: Chunk) -> None:
        self.chunks[chunk.tag] = chunk
        self.by_chunk_id[chunk.chunk_id] = chunk.tag

    def neighbours(self, tag: str) -> list[Chunk]:
        chunk = self.chunks[tag]
        return [
            c
            for c in self.chunks.values()
            if c.document_id == chunk.document_id and abs(c.chunk_index - chunk.chunk_index) <= 1
        ]

    def as_documents(self) -> list[RuleDraftDocument]:
        return [
            RuleDraftDocument(
                document_id=uuid.UUID(d.document_id), title=d.title[:200], version=d.version[:200]
            )
            for d in self.documents
        ]

    @property
    def as_of(self) -> date:
        return max((d.effective_date for d in self.documents), default=date.today())


async def selected_documents(
    conn: AsyncConnection, client_id: str, document_ids: list[str]
) -> tuple[SelectedDocument, ...]:
    """The selected versions, checked again here: the client's own, active and indexed."""
    rows = (
        await conn.execute(
            text(
                """
                SELECT id, scope, title, version, effective_date, collection, status, active
                  FROM knowledge_documents WHERE id = ANY(CAST(:ids AS uuid[]))
                """
            ),
            {"ids": document_ids},
        )
    ).all()
    found = {str(r.id): r for r in rows}
    out = []
    for document_id in document_ids:
        row = found.get(document_id)
        if row is None:
            raise SourcesError("A selected policy version no longer exists.")
        if row.scope != client_id:
            raise SourcesError(f"“{row.title}” is not one of this client's policies.")
        if not row.active or row.status != "ready" or not row.collection:
            raise SourcesError(f"“{row.title}” {row.version} is switched off or not indexed.")
        out.append(
            SelectedDocument(
                document_id=document_id,
                title=str(row.title),
                version=str(row.version),
                effective_date=row.effective_date,
                collection=str(row.collection),
            )
        )
    return tuple(sorted(out, key=lambda d: (d.title, d.version)))


async def load_sources(
    qdrant: AsyncQdrantClient, tenant_id: str, documents: tuple[SelectedDocument, ...]
) -> PolicySources:
    """Every chunk of the selected versions, from the tenant's own points only."""
    sources = PolicySources(documents=documents)
    for document in documents:
        payloads: list[tuple[str, dict[str, Any]]] = []
        offset: Any = None
        selector = models.Filter(
            must=[
                models.FieldCondition(key="tenant_id", match=models.MatchValue(value=tenant_id)),
                models.FieldCondition(
                    key="document_id", match=models.MatchValue(value=document.document_id)
                ),
            ]
        )
        while True:
            points, offset = await qdrant.scroll(
                collection_name=document.collection,
                scroll_filter=selector,
                limit=PAGE,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            payloads.extend((str(p.id), dict(p.payload or {})) for p in points)
            if offset is None:
                break
        payloads.sort(key=lambda item: int(item[1].get("chunk_index", 0)))
        for point_id, payload in payloads:
            body = str(payload.get("text") or "").strip()
            if not body:
                continue
            sources.add(
                Chunk(
                    tag=f"P{len(sources.chunks) + 1}",
                    chunk_id=chunk_citation(point_id),
                    document_id=document.document_id,
                    title=str(payload.get("document") or document.title),
                    version=str(payload.get("version") or document.version),
                    section_path=tuple(
                        str(s) for s in (payload.get("section_path") or []) if str(s).strip()
                    ),
                    clause=str(payload["clause"]) if payload.get("clause") else None,
                    page=int(payload["page"]) if payload.get("page") else None,
                    chunk_index=int(payload.get("chunk_index", 0)),
                    text=body,
                )
            )
    return sources


async def search(
    engine: PolicySearch,
    sources: PolicySources,
    *,
    tenant_id: str,
    client_id: str,
    country: str | None,
    query: str,
) -> tuple[list[Chunk], str | None]:
    """The case agent's retrieval over the selected versions only: their tagged chunks, or a
    plain reason why nothing came back."""
    scope = SearchScope(
        tenant_id=tenant_id,
        client_id=client_id,
        as_of=sources.as_of,
        country=country,
        contract_type=None,
        document_ids=tuple(d.document_id for d in sources.documents),
    )
    try:
        result = await engine.search(scope, query)
    except (InvalidQuery, ScopeError) as error:
        return [], f"The search was refused: {error}"
    except SearchUnavailable:
        return [], "The policy search is unavailable right now; read the sections instead."
    hits = []
    for hit in result.hits:
        tag = sources.by_chunk_id.get(hit.chunk_id)
        if tag is not None:
            hits.append(sources.chunks[tag])
    if not hits:
        return [], "No passage answers this (no_rule_found); read the sections instead."
    return hits, None
