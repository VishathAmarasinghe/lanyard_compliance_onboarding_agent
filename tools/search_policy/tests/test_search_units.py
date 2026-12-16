"""Retrieval units: RRF, the case filter, the scope guard and the reranker client."""

from __future__ import annotations

import json
import logging
from datetime import date
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from lanyard_search_policy import (
    HttpReranker,
    PolicySearch,
    RerankerUnavailable,
    ScopeError,
    SearchScope,
    SearchSettings,
    chunk_citation,
    policy_filter,
    rrf,
)
from qdrant_client import models


def test_rrf_sums_reciprocal_ranks() -> None:
    fused = rrf({"dense": ["a", "b", "c"], "bm25": ["b", "d"]}, k=60)
    assert [f.key for f in fused] == ["b", "a", "d", "c"]
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)
    assert fused[0].ranks == {"dense": 2, "bm25": 1}


def test_rrf_limit_and_ties() -> None:
    fused = rrf({"x": ["a", "b"], "y": ["b", "a"]}, k=1, limit=1)
    assert len(fused) == 1
    # a and b tie on score and best rank; the first seen wins.
    assert fused[0].key == "a"


def test_rrf_counts_a_repeated_key_once() -> None:
    fused = rrf({"x": ["a", "a", "b"]}, k=60)
    assert fused[0].score == pytest.approx(1 / 61)
    assert fused[1].ranks == {"x": 3}


def test_rrf_rejects_a_bad_constant() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        rrf({"x": ["a"]}, k=0)


def _keys(flt: models.Filter) -> list[str]:
    keys = []
    for condition in flt.must or []:
        key = getattr(condition, "key", None)
        keys.append(key if key else "nested")
    return keys


def test_filter_has_every_case_condition() -> None:
    scope = SearchScope(
        "talentbridge", "northbank", date(2026, 3, 2), country="GB", contract_type="permanent"
    )
    flt = policy_filter(scope, collection_scope="northbank")
    assert _keys(flt) == [
        "tenant_id",
        "client",
        "active",
        "effective_date",
        "nested",
        "country",
        "contract_type",
    ]
    client = flt.must[1]  # type: ignore[index]
    assert client.match.value == "northbank"  # type: ignore[union-attr]
    country = flt.must[5]  # type: ignore[index]
    assert set(country.match.any) == {"GB", "any"}  # type: ignore[union-attr]


def test_filter_without_country_or_contract_type() -> None:
    flt = policy_filter(SearchScope("t", "lumio", date(2026, 1, 1)), collection_scope="shared")
    assert _keys(flt) == ["tenant_id", "client", "active", "effective_date", "nested"]


@pytest.mark.parametrize(
    "client",
    ["northbank__v1", "Lumio", "", "lumio__", "../shared", "a" * 70],
)
def test_a_forged_scope_is_refused(client: str) -> None:
    with pytest.raises(ScopeError):
        SearchScope("talentbridge", client, date(2026, 1, 1))


def test_chunk_citation_prefix() -> None:
    assert chunk_citation("abc") == "chunk:abc"


def _reranker(handler: object) -> HttpReranker:
    reranker = HttpReranker("http://model-server:8080", retry_delay_s=0)
    reranker._client = httpx.AsyncClient(
        base_url="http://model-server:8080",
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
    )
    return reranker


async def test_reranker_client_sends_and_parses() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "m", "scores": [0.9, 0.1]})

    reranker = _reranker(handler)
    assert await reranker.rerank("q", ["a", "b"]) == [0.9, 0.1]
    assert seen == [{"query": "q", "documents": ["a", "b"]}]
    assert await reranker.rerank("q", []) == []
    await reranker.aclose()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(503, json={"title": "Busy"}),
        httpx.Response(200, json={"scores": [0.1]}),
        httpx.Response(200, json={"scores": ["x", "y"]}),
        httpx.Response(200, content=b"not json"),
    ],
)
async def test_reranker_client_failures_are_typed(response: httpx.Response) -> None:
    reranker = _reranker(lambda request: response)
    with pytest.raises(RerankerUnavailable):
        await reranker.rerank("q", ["a", "b"])
    await reranker.aclose()


async def test_reranker_client_waits_for_a_server_that_is_still_loading() -> None:
    # Production's one degraded run came right after a deploy: the model was still loading.
    answers = iter(
        [
            httpx.Response(503, json={"title": "Model not loaded"}),
            httpx.Response(200, json={"model": "m", "scores": [0.7]}),
        ]
    )
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("refused", request=request)
        return next(answers)

    reranker = _reranker(handler)
    assert await reranker.rerank("q", ["a"]) == [0.7]
    assert len(calls) == 3  # refused, 503, then the answer
    await reranker.aclose()


async def test_reranker_client_gives_up_after_its_retries() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, json={"title": "Busy"})

    reranker = _reranker(handler)
    with pytest.raises(RerankerUnavailable):
        await reranker.rerank("q", ["a"])
    assert len(calls) == 3  # the first try and two retries
    await reranker.aclose()


async def test_reranker_client_connection_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    reranker = _reranker(handler)
    with pytest.raises(RerankerUnavailable):
        await reranker.rerank("q", ["a"])
    await reranker.aclose()


class _StubQdrant:
    """Answers every query with one point whose payload claims another client."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    async def get_aliases(self) -> Any:
        alias = SimpleNamespace(alias_name="policies__lumio", collection_name="policies__lumio__v1")
        return SimpleNamespace(aliases=[alias])

    async def query_batch_points(self, collection_name: str, **kw: Any) -> Any:
        point = SimpleNamespace(id="p1", payload=self.payload, score=1.0)
        return [SimpleNamespace(points=[point]) for _ in kw["requests"]]


class _Dense:
    async def aembed_query(self, text: str) -> list[float]:
        return [1.0]


class _Sparse:
    async def encode_query(self, text: str) -> models.SparseVector:
        return models.SparseVector(indices=[1], values=[1.0])


class _Rerank:
    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        return [1.0] * len(documents)


def _payload(client: str, tenant: str = "talentbridge") -> dict[str, Any]:
    return {
        "tenant_id": tenant,
        "client": client,
        "document_id": "01a21cee-8c54-719c-84ac-baacc0029141",
        "document_key": f"{client}/policy",
        "document": "Policy",
        "version": "1.0",
        "document_type": "onboarding_policy",
        "section_path": ["1"],
        "clause": "1",
        "page": 1,
        "effective_date": "2026-01-01",
        "valid_until": None,
        "country": ["any"],
        "contract_type": ["any"],
        "active": True,
        "chunk_index": 0,
        "header": "",
        "text": "Secret text",
    }


@pytest.mark.parametrize(
    ("payload", "event"),
    [
        (_payload("northbank"), "cross_scope_policy_point"),
        (_payload("lumio", tenant="otheragency"), "cross_scope_policy_point"),
        ({"client": "lumio"}, "invalid_policy_payload"),
    ],
)
async def test_a_mismatched_payload_is_dropped_and_logged(
    payload: dict[str, Any], event: str, caplog: pytest.LogCaptureFixture
) -> None:
    """R13-2: even if the payload filter were bypassed, a point that is not this scope's own
    is dropped before it can be returned, and logged as a security event."""
    search = PolicySearch(
        _StubQdrant(payload),  # type: ignore[arg-type]
        dense=_Dense(),
        sparse=_Sparse(),
        reranker=_Rerank(),
    )
    scope = SearchScope("talentbridge", "lumio", date(2026, 3, 2))
    with caplog.at_level(logging.ERROR):
        result = await search.search(scope, "secret text")
    assert result.hits == ()
    assert result.dropped_for_isolation >= 1
    assert any(getattr(r, "security_event", None) == event for r in caplog.records)


class _CountingRerank:
    def __init__(self) -> None:
        self.calls = 0

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.calls += 1
        return [0.9] * len(documents)


@pytest.mark.parametrize("enabled", [True, False])
async def test_the_reranker_can_be_switched_off_for_every_search(enabled: bool) -> None:
    """`SEARCH_RERANK_ENABLED=false`: the fused order stands, with no rerank score, and the
    search is not degraded (it was asked for, not a failure)."""
    reranker = _CountingRerank()
    search = PolicySearch(
        _StubQdrant(_payload("lumio")),  # type: ignore[arg-type]
        dense=_Dense(),
        sparse=_Sparse(),
        reranker=reranker,
        settings=SearchSettings(rerank_enabled=enabled),
    )
    result = await search.search(SearchScope("talentbridge", "lumio", date(2026, 3, 2)), "text")
    assert reranker.calls == (1 if enabled else 0)
    assert len(result.hits) == 1
    assert result.hits[0].rerank_score == (0.9 if enabled else None)
    assert not result.degraded


def test_abbreviations_are_spelled_out_for_meaning_and_kept_for_keywords() -> None:
    """SPEC-13 decisions log 2026-11-28: the scorer does not know "NIC" (SPEC-23 RC1)."""
    from lanyard_search_policy.glossary import spelled_out, with_full_terms

    question = "Can the NIC satisfy photo ID?"
    assert spelled_out(question) == "Can the national identity card satisfy photo ID?"
    assert with_full_terms(question) == "Can the NIC (national identity card) satisfy photo ID?"
    assert with_full_terms("NIC or passport, which NIC format?") == (
        "NIC (national identity card) or passport, which NIC format?"
    )
    assert spelled_out("Are BRPs accepted?") == "Are biometric residence permits accepted?"
    assert spelled_out("Is a national identity card (NIC) accepted?") == (
        "Is a national identity card accepted?"
    )
    assert with_full_terms("Is a national identity card (NIC) accepted?") == (
        "Is a national identity card (NIC) accepted?"
    )
    assert spelled_out("Nic Perera's contract") == "Nic Perera's contract"  # a name
    assert spelled_out("Is a signed contract required?") == "Is a signed contract required?"
