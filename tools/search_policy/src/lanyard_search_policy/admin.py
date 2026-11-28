"""Test search for admins (R13-4, architecture section 18).

`admin_search` runs exactly the agent's search for one scope and returns every hit with its
fused and rerank scores, so a compliance lead can see why a clause did or did not come back.
SPEC-20 serves it to `POST /admin/knowledge/search` over a RabbitMQ request/reply queue
(`knowledge.search`), because the API never calls a worker over HTTP (section 7).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from lanyard_contracts.api import KnowledgeSearchRequest, KnowledgeSearchResponse

from lanyard_search_policy.filters import SearchScope
from lanyard_search_policy.results import SearchResult
from lanyard_search_policy.search import PolicySearch


@dataclass(frozen=True)
class AdminHit:
    chunk_id: str
    document_title: str
    document_version: str
    clause: str | None
    layer: str
    fused_score: float
    rerank_score: float | None
    text: str


@dataclass(frozen=True)
class AdminSearchResult:
    result: SearchResult

    @property
    def hits(self) -> list[AdminHit]:
        return [
            AdminHit(
                chunk_id=h.chunk_id,
                document_title=h.chunk.document_title,
                document_version=h.chunk.document_version,
                clause=h.chunk.clause,
                layer=h.layer.value,
                fused_score=h.fused_score,
                rerank_score=h.rerank_score,
                text=h.chunk.text,
            )
            for h in self.result.hits
        ]

    def to_response(self) -> KnowledgeSearchResponse:
        return self.result.to_response()


async def admin_search(
    search: PolicySearch,
    *,
    tenant_id: str,
    client_id: str,
    query: str,
    country: str | None = None,
    contract_type: str | None = None,
    as_of: date | None = None,
) -> AdminSearchResult:
    """Search one scope the way the agent would; `client_id` may be `shared`."""
    scope = SearchScope(
        tenant_id=tenant_id,
        client_id=client_id,
        as_of=as_of or date.today(),
        country=country,
        contract_type=contract_type,
    )
    return AdminSearchResult(await search.search(scope, query))


async def admin_search_request(
    search: PolicySearch, tenant_id: str, request: KnowledgeSearchRequest
) -> AdminSearchResult:
    """The same, from the API's request contract."""
    return await admin_search(
        search,
        tenant_id=tenant_id,
        client_id=request.scope,
        query=request.query,
        country=request.country.value if request.country else None,
        contract_type=request.contract_type.value if request.contract_type else None,
        as_of=request.as_of,
    )
