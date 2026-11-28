"""Hybrid search against a real Qdrant: the right clause with a citation, "no rule found",
client separation, filters and degraded modes (SPEC-13 acceptance, R13-1 to R13-4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

import pytest
from lanyard_contracts.api import KnowledgeSearchRequest
from lanyard_contracts.common import Country
from lanyard_search_policy import (
    NO_RULE_FOUND,
    Layer,
    PolicySearch,
    SearchScope,
    SearchSettings,
    SearchUnavailable,
    admin_search,
)
from lanyard_search_policy.admin import admin_search_request
from py_common.llm import model_run
from qdrant_client import AsyncQdrantClient
from search_testkit import (
    TENANT,
    Clause,
    HashDense,
    HashSparse,
    OverlapReranker,
    build_corpus,
)

pytestmark = pytest.mark.integration

BRP_QUESTION = "Is a BRP accepted as right-to-work evidence?"


def _search(
    reader: AsyncQdrantClient,
    *,
    dense: HashDense | None = None,
    reranker: OverlapReranker | None = None,
) -> PolicySearch:
    return PolicySearch(
        reader,
        dense=dense or HashDense(),
        sparse=HashSparse(),
        reranker=reranker or OverlapReranker(),
        settings=SearchSettings(rerank_threshold=0.5),
    )


def northbank(**kw: Any) -> SearchScope:
    return SearchScope(TENANT, "northbank", date(2026, 3, 2), country="GB", **kw)


async def test_brp_question_returns_the_right_to_work_clause(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    result = await _search(reader).search(northbank(), BRP_QUESTION)
    assert not result.no_rule_found
    top5 = result.hits[:5]
    brp = [h for h in top5 if h.chunk.clause == "2.2"]
    assert brp, [h.chunk.clause for h in top5]
    chunk = brp[0].chunk
    # R13-3: everything a citation needs, and the exact text.
    assert chunk.chunk_id.startswith("chunk:")
    assert chunk.document_title == "UK right-to-work guidance summary"
    assert chunk.document_version == "1.0"
    assert chunk.section_path and chunk.page == 1
    assert chunk.effective_date == date(2026, 1, 1)
    assert "no longer accepted" in chunk.text
    assert brp[0].rerank_score is not None and brp[0].fused_score > 0
    assert set(result.collections) == {"policies__northbank", "policies__shared"}
    assert result.collections["policies__shared"] == "policies__shared__v1"


async def test_no_matching_rule_says_no_rule_found(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    result = await _search(reader).search(northbank(), "parking allowance for company cars")
    assert result.no_rule_found
    assert result.reason_code == NO_RULE_FOUND
    assert result.hits == ()
    assert result.to_response().no_rule_found is True


async def test_client_rules_rank_above_shared(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    result = await _search(reader).search(northbank(), "right work check recorded")
    layers = [h.layer for h in result.hits]
    assert Layer.CLIENT in layers and Layer.SHARED in layers
    assert layers == sorted(layers, key=lambda layer: layer is not Layer.CLIENT)


async def test_a_lumio_search_never_sees_another_clients_policies(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    scope = SearchScope(TENANT, "lumio", date(2026, 3, 2))
    result = await _search(reader).search(scope, "background-check consent screening Northbank")
    assert all(h.chunk.scope in {"lumio", "shared"} for h in result.hits)
    assert set(result.collections) == {"policies__lumio", "policies__shared"}


async def test_a_planted_point_from_another_client_is_never_returned(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    """R13-2: the payload filter (layer 2) stops it in Qdrant; the post-check behind it is
    tested with a stub client in `test_a_mismatched_payload_is_dropped_and_logged`."""
    planted = Clause(
        "lumio",
        "Northbank Financial onboarding policy",
        "7",
        "Planted Northbank secret clause about salary bands for Lumio candidates.",
        payload_client="northbank",
    )
    await build_corpus(writer, extra=[planted])
    scope = SearchScope(TENANT, "lumio", date(2026, 3, 2))
    result = await _search(reader).search(scope, "salary bands secret clause")
    assert all(h.chunk.scope != "northbank" for h in result.hits)
    assert "salary" not in " ".join(h.chunk.text for h in result.hits)


async def test_filters_apply_dates_country_and_contract_type(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    search = _search(reader)
    contractor = SearchScope(TENANT, "orbit", date(2026, 3, 2), "LK", "contractor")
    result = await search.search(contractor, "police clearance certificate issued months")
    clauses = {h.chunk.clause for h in result.hits}
    assert "1.1" in clauses
    assert "1.3" not in clauses  # superseded on 2026-01-01
    assert "9" not in clauses  # not in effect until 2027
    permanent = SearchScope(TENANT, "orbit", date(2026, 3, 2), "LK", "permanent")
    result = await search.search(permanent, "police clearance certificate issued months")
    assert "1.1" not in {h.chunk.clause for h in result.hits}  # contractors only
    before = SearchScope(TENANT, "orbit", date(2025, 6, 1), "LK", "contractor")
    result = await search.search(before, "police clearance certificate issued months")
    assert {h.chunk.clause for h in result.hits} == {"1.3"}  # the rule in force then
    # A UK-only clause never answers a Sri Lankan case.
    lk = SearchScope(TENANT, "lumio", date(2026, 3, 2), "LK")
    result = await search.search(lk, BRP_QUESTION)
    assert "2.2" not in {h.chunk.clause for h in result.hits}


async def test_embeddings_outage_means_bm25_only_and_degraded(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    dense = HashDense(fail=True)
    with model_run() as run:
        result = await _search(reader, dense=dense).search(northbank(), BRP_QUESTION)
    assert dense.calls == 1
    assert result.degraded
    assert any("BM25" in reason for reason in result.degraded_reasons)
    assert run.degraded
    assert "2.2" in {h.chunk.clause for h in result.hits}
    assert all(h.rerank_score is not None for h in result.hits)  # still reranked
    assert all(set(h.ranks) <= {"client:bm25", "shared:bm25"} for h in result.hits)


async def test_reranker_outage_keeps_fused_order_and_degrades(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    result = await _search(reader, reranker=OverlapReranker(fail=True)).search(
        northbank(), BRP_QUESTION
    )
    assert result.degraded
    assert result.hits and all(h.rerank_score is None for h in result.hits)
    assert len(result.hits) <= 5


async def test_rerank_off_and_dense_off_for_the_benchmark(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    reranker = OverlapReranker()
    dense = HashDense()
    result = await _search(reader, dense=dense, reranker=reranker).search(
        northbank(), BRP_QUESTION, rerank=False, dense=False
    )
    assert reranker.calls == [] and dense.calls == 0
    assert not result.degraded  # switched off on purpose, not an outage
    assert result.hits


async def test_a_client_without_a_collection_still_gets_shared_rules(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    scope = SearchScope(TENANT, "newclient", date(2026, 3, 2), "GB")
    result = await _search(reader).search(scope, BRP_QUESTION)
    assert set(result.collections) == {"policies__shared"}
    assert {h.layer for h in result.hits} == {Layer.SHARED}


async def test_qdrant_down_is_search_unavailable(reader: AsyncQdrantClient) -> None:
    from qdrant_client import AsyncQdrantClient as Client

    broken = Client(url="http://127.0.0.1:9", timeout=1)
    try:
        with pytest.raises(SearchUnavailable):
            await _search(broken).search(northbank(), BRP_QUESTION)
    finally:
        await broken.close()


@dataclass
class _Spy:
    """Records every collection the search touches."""

    inner: AsyncQdrantClient
    touched: list[str]

    async def get_aliases(self) -> Any:
        return await self.inner.get_aliases()

    async def query_batch_points(self, collection_name: str, **kw: Any) -> Any:
        self.touched.append(collection_name)
        return await self.inner.query_batch_points(collection_name, **kw)


async def test_only_the_scope_and_shared_collections_are_queried(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    spy = _Spy(reader, [])
    search = _search(spy)  # type: ignore[arg-type]
    await search.search(SearchScope(TENANT, "lumio", date(2026, 3, 2)), BRP_QUESTION)
    assert sorted(spy.touched) == ["policies__lumio", "policies__shared"]


async def test_admin_search_returns_both_scores(
    writer: AsyncQdrantClient, reader: AsyncQdrantClient
) -> None:
    await build_corpus(writer)
    found = await admin_search(
        _search(reader), tenant_id=TENANT, client_id="northbank", query=BRP_QUESTION, country="GB"
    )
    assert found.hits and all(h.rerank_score is not None for h in found.hits)
    assert all(h.fused_score > 0 for h in found.hits)
    response = found.to_response()
    assert response.chunks[0].chunk_id == found.hits[0].chunk_id
    shared_only = await admin_search_request(
        _search(reader),
        TENANT,
        KnowledgeSearchRequest(scope="shared", query=BRP_QUESTION, country=Country.GB),
    )
    assert {h.layer for h in shared_only.hits} == {"shared"}
