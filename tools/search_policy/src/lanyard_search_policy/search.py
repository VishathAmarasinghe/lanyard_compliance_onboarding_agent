"""Hybrid policy search (architecture section 12; SPEC-13 commits 2 and 3).

    search = PolicySearch(qdrant, dense=embeddings, sparse=Bm25QueryEncoder(), reranker=...)
    result = await search.search(scope, "Is a BRP accepted as right-to-work evidence?")

1. The collections come from the server-side scope only: `policies__<client>` and
   `policies__shared` (R13-2). The model never names a collection or a client.
2. For each collection, Qdrant returns dense top 30 and BM25 top 30 under the case filter.
3. The four lists are fused with RRF to 20 candidates.
4. Every candidate's payload is checked against the scope (tenant, and the collection's own
   client or `shared`); a mismatch is dropped and logged as a security event (layer 2).
5. The cross-encoder rescores the candidates; the top 5 that clear the threshold are returned,
   client rules before shared ones. Nothing above the threshold means "no rule found".

Failures degrade, never guess (R13-1, architecture sections 13 and 21):

- the embeddings API is down (`EmbeddingsUnavailable`): BM25 alone, still reranked, degraded;
- the reranker is down: the fused order is kept, degraded (a person reviews the case);
- Qdrant is down: `SearchUnavailable`, which the tool layer retries and then reports.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from lanyard_contracts.knowledge import PolicyChunkPayload
from py_common.llm import EmbeddingsUnavailable, current_run
from py_common.vectors import POLICY_ALIAS_PREFIX
from pydantic import ValidationError
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from lanyard_search_policy.encoders import DenseQueryEncoder, SparseQueryEncoder
from lanyard_search_policy.filters import SearchScope, policy_filter
from lanyard_search_policy.fusion import rrf
from lanyard_search_policy.glossary import spelled_out, with_full_terms
from lanyard_search_policy.reranker import Reranker, RerankerUnavailable
from lanyard_search_policy.results import Layer, SearchHit, SearchResult, to_chunk
from lanyard_search_policy.settings import SearchSettings

log = logging.getLogger(__name__)

SHARED = "shared"
DENSE = "dense"
SPARSE = "bm25"
MAX_QUERY_CHARS = 1000


class SearchUnavailable(RuntimeError):  # noqa: N818 - reads as a state
    """The vector store could not answer; the read tool retries, then reports it."""


class InvalidQuery(ValueError):  # noqa: N818 - reads as a refusal
    """An empty or over-long query; the model gets the message and can try again."""


@dataclass(frozen=True)
class _Candidate:
    point_id: str
    layer: Layer
    payload: PolicyChunkPayload


def collection_alias(scope: str) -> str:
    return f"{POLICY_ALIAS_PREFIX}{scope}"


class PolicySearch:
    """Reads Qdrant with the read-only key; never writes (architecture section 12, layer 3)."""

    def __init__(
        self,
        qdrant: AsyncQdrantClient,
        *,
        dense: DenseQueryEncoder,
        sparse: SparseQueryEncoder,
        reranker: Reranker,
        settings: SearchSettings | None = None,
        alias_ttl_s: float = 30.0,
    ) -> None:
        self._qdrant = qdrant
        self._dense = dense
        self._sparse = sparse
        self._reranker = reranker
        self.settings = settings or SearchSettings()
        self._alias_ttl_s = alias_ttl_s
        self._aliases: dict[str, str] = {}
        self._aliases_at = 0.0

    # ----------------------------------------------------------------------------- public

    async def search(
        self,
        scope: SearchScope,
        query: str,
        *,
        rerank: bool = True,
        dense: bool = True,
        sparse: bool = True,
    ) -> SearchResult:
        """Search the scope's client collection and the shared rules. `rerank`, `dense` and
        `sparse` are switched off only by the retrieval benchmark, to compare configurations;
        `SEARCH_RERANK_ENABLED=false` switches the reranker off for every search."""
        if not (dense or sparse):
            raise ValueError("a search needs the dense or the sparse vectors")
        text = " ".join(query.split())
        if not text:
            raise InvalidQuery("the query is empty")
        if len(text) > MAX_QUERY_CHARS:
            raise InvalidQuery(f"the query is longer than {MAX_QUERY_CHARS} characters")
        return await self._search(
            scope,
            text,
            rerank=rerank and self.settings.rerank_enabled,
            use_dense=dense,
            use_sparse=sparse,
        )

    # ----------------------------------------------------------------------------- steps

    async def _search(
        self, scope: SearchScope, query: str, *, rerank: bool, use_dense: bool, use_sparse: bool
    ) -> SearchResult:
        degraded: list[str] = []
        layers = [(Layer.CLIENT, scope.client_id)] if scope.client_id != SHARED else []
        layers.append((Layer.SHARED, SHARED))

        # Abbreviations: BM25 gets both forms, the embedding and the reranker the full term.
        lexical, semantic = with_full_terms(query), spelled_out(query)
        dense_vector: list[float] | None = None
        sparse_task = (
            asyncio.create_task(self._sparse.encode_query(lexical)) if use_sparse else None
        )
        if use_dense:
            try:
                dense_vector = await self._dense.aembed_query(semantic)
            except EmbeddingsUnavailable as error:
                degraded.append("embeddings unavailable: BM25-only retrieval")
                log.warning("embeddings unavailable; BM25 only", extra={"error": str(error)})
        sparse_vector = await sparse_task if sparse_task is not None else None
        if dense_vector is None and sparse_vector is None:
            raise SearchUnavailable("no query vector: embeddings are down and BM25 is off")

        lists: dict[str, list[str]] = {}
        candidates: dict[str, _Candidate] = {}
        dropped = 0
        aliases = await self._live_aliases()
        searched: dict[str, str] = {}
        for layer, collection_scope in layers:
            alias = collection_alias(collection_scope)
            if alias not in aliases:
                log.info("no collection for scope yet", extra={"alias": alias})
                continue
            searched[alias] = aliases[alias]
            results = await self._query(alias, scope, collection_scope, dense_vector, sparse_vector)
            for name, points in results.items():
                ranked: list[str] = []
                for point in points:
                    candidate = self._admit(point, layer, scope, collection_scope, alias)
                    if candidate is None:
                        dropped += 1
                        continue
                    candidates[candidate.point_id] = candidate
                    ranked.append(candidate.point_id)
                lists[f"{layer.value}:{name}"] = ranked

        fused = rrf(lists, k=self.settings.rrf_k, limit=self.settings.fused_limit)
        hits = await self._rank(semantic, [(f, candidates[f.key]) for f in fused], rerank, degraded)
        result = SearchResult(
            query=query,
            hits=tuple(hits),
            degraded=bool(degraded),
            degraded_reasons=tuple(degraded),
            collections=searched,
            dropped_for_isolation=dropped,
        )
        run = current_run()
        if run is not None:
            for reason in degraded:
                run.mark_degraded(f"search_policy: {reason}")
        log.info(
            "policy search",
            extra={
                "client_id": scope.client_id,
                "candidates": len(fused),
                "hits": len(hits),
                "no_rule_found": result.no_rule_found,
                "degraded": result.degraded,
                "reranked": rerank,
            },
        )
        return result

    async def _live_aliases(self) -> dict[str, str]:
        now = time.monotonic()
        if self._aliases and now - self._aliases_at < self._alias_ttl_s:
            return self._aliases
        try:
            response = await self._qdrant.get_aliases()
        except Exception as error:
            raise SearchUnavailable(f"Qdrant unavailable ({type(error).__name__})") from error
        self._aliases = {
            a.alias_name: a.collection_name
            for a in response.aliases
            if a.alias_name.startswith(POLICY_ALIAS_PREFIX)
            # Layer 1 sanity: an alias only ever points at one of its own versions.
            and a.collection_name.startswith(f"{a.alias_name}__v")
        }
        self._aliases_at = now
        return self._aliases

    async def _query(
        self,
        alias: str,
        scope: SearchScope,
        collection_scope: str,
        dense_vector: list[float] | None,
        sparse_vector: models.SparseVector | None,
    ) -> dict[str, Sequence[models.ScoredPoint]]:
        flt = policy_filter(scope, collection_scope=collection_scope)
        names: list[str] = []
        requests: list[models.QueryRequest] = []
        if dense_vector is not None:
            names.append(DENSE)
            requests.append(
                models.QueryRequest(
                    query=dense_vector,
                    using=DENSE,
                    filter=flt,
                    limit=self.settings.dense_limit,
                    with_payload=True,
                )
            )
        if sparse_vector is not None:
            names.append(SPARSE)
            requests.append(
                models.QueryRequest(
                    query=sparse_vector,
                    using=SPARSE,
                    filter=flt,
                    limit=self.settings.sparse_limit,
                    with_payload=True,
                )
            )
        try:
            responses = await self._qdrant.query_batch_points(alias, requests=requests)
        except UnexpectedResponse as error:
            if error.status_code == 404:
                log.warning("collection disappeared during search", extra={"alias": alias})
                self._aliases_at = 0.0
                return {}
            raise SearchUnavailable(f"Qdrant answered {error.status_code}") from error
        except Exception as error:
            raise SearchUnavailable(f"Qdrant unavailable ({type(error).__name__})") from error
        return {name: response.points for name, response in zip(names, responses, strict=True)}

    def _admit(
        self,
        point: models.ScoredPoint,
        layer: Layer,
        scope: SearchScope,
        collection_scope: str,
        alias: str,
    ) -> _Candidate | None:
        """Isolation layer 2: the payload must belong to this tenant and this collection's
        scope. Anything else is dropped and logged as a security event (R13-2)."""
        raw: dict[str, Any] = dict(point.payload or {})
        try:
            payload = PolicyChunkPayload.model_validate(raw)
        except ValidationError:
            log.error(
                "policy point with an invalid payload dropped",
                extra={"security_event": "invalid_policy_payload", "collection": alias},
            )
            return None
        if payload.tenant_id != scope.tenant_id or payload.client != collection_scope:
            log.error(
                "policy point from another scope dropped",
                extra={
                    "security_event": "cross_scope_policy_point",
                    "collection": alias,
                    "expected_scope": collection_scope,
                    "point_scope": payload.client,
                    "point_id": str(point.id),
                },
            )
            return None
        return _Candidate(point_id=str(point.id), layer=layer, payload=payload)

    async def _rank(
        self,
        query: str,
        fused: list[tuple[Any, _Candidate]],
        rerank: bool,
        degraded: list[str],
    ) -> list[SearchHit]:
        if not fused:
            return []
        scores: list[float] | None = None
        if rerank:
            documents = [_rerank_text(c.payload) for _, c in fused]
            try:
                scores = await self._reranker.rerank(query, documents)
            except RerankerUnavailable as error:
                degraded.append("reranker unavailable: fused order kept")
                log.warning("reranker unavailable", extra={"error": str(error)})
        if scores is None:
            # No threshold without the cross-encoder: the fused order stands. A rerank-off
            # benchmark run and a degraded run both land here.
            chosen = fused[: self.settings.top_k]
            return _ordered(
                [
                    SearchHit(
                        chunk=to_chunk(c.point_id, c.payload, f.score),
                        layer=c.layer,
                        fused_score=f.score,
                        rerank_score=None,
                        ranks=dict(f.ranks),
                        header=c.payload.header,
                        document_key=c.payload.document_key,
                        document_id=str(c.payload.document_id),
                        chunk_index=c.payload.chunk_index,
                    )
                    for f, c in chosen
                ],
                key=lambda h: h.fused_score,
            )
        scored = sorted(
            zip(fused, scores, strict=True), key=lambda item: (-item[1], -item[0][0].score)
        )
        kept = [(f, c, s) for (f, c), s in scored if s >= self.settings.rerank_threshold][
            : self.settings.top_k
        ]
        return _ordered(
            [
                SearchHit(
                    chunk=to_chunk(c.point_id, c.payload, s),
                    layer=c.layer,
                    fused_score=f.score,
                    rerank_score=s,
                    ranks=dict(f.ranks),
                    header=c.payload.header,
                    document_key=c.payload.document_key,
                    document_id=str(c.payload.document_id),
                    chunk_index=c.payload.chunk_index,
                )
                for f, c, s in kept
            ],
            key=lambda h: h.rerank_score or 0.0,
        )


def _rerank_text(payload: PolicyChunkPayload) -> str:
    """What the cross-encoder reads: the context header, then the chunk, as it was indexed."""
    return f"{payload.header}\n\n{payload.text}" if payload.header else payload.text


def _ordered(hits: list[SearchHit], *, key: Any) -> list[SearchHit]:
    """Client rules first, then shared ones; best first within each layer (section 12)."""
    return sorted(hits, key=lambda h: (h.layer is not Layer.CLIENT, -key(h)))
