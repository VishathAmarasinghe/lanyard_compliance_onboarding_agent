"""Retrieval (SPEC-13): `search_policy` returns the right clause with a citation, or says "no
rule found", and can never read another client's data (architecture sections 9 and 12).

    async with open_policy_search(layer.embeddings()) as search:
        result = await search.search(SearchScope(tenant, client, as_of, country), query)
        result.hits            # cited chunks, client rules first
        result.no_rule_found   # nothing cleared the rerank threshold -> NO_RULE_FOUND
        result.degraded        # BM25 only, or no reranker: no automatic Ready
"""

from lanyard_search_policy.admin import AdminHit, AdminSearchResult, admin_search
from lanyard_search_policy.encoders import Bm25QueryEncoder, DenseQueryEncoder, SparseQueryEncoder
from lanyard_search_policy.factory import open_policy_search
from lanyard_search_policy.filters import ScopeError, SearchScope, policy_filter
from lanyard_search_policy.fusion import Fused, rrf
from lanyard_search_policy.reranker import HttpReranker, Reranker, RerankerUnavailable
from lanyard_search_policy.results import (
    CHUNK_PREFIX,
    NO_RULE_FOUND,
    Layer,
    SearchHit,
    SearchResult,
    chunk_citation,
)
from lanyard_search_policy.search import InvalidQuery, PolicySearch, SearchUnavailable
from lanyard_search_policy.settings import SearchSettings

__all__ = [
    "CHUNK_PREFIX",
    "NO_RULE_FOUND",
    "AdminHit",
    "AdminSearchResult",
    "Bm25QueryEncoder",
    "DenseQueryEncoder",
    "Fused",
    "HttpReranker",
    "InvalidQuery",
    "Layer",
    "PolicySearch",
    "Reranker",
    "RerankerUnavailable",
    "ScopeError",
    "SearchHit",
    "SearchResult",
    "SearchScope",
    "SearchSettings",
    "SearchUnavailable",
    "SparseQueryEncoder",
    "admin_search",
    "chunk_citation",
    "open_policy_search",
    "policy_filter",
    "rrf",
]
