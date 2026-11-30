"""The model server with a fake scorer: validation, batching across requests, health."""

from __future__ import annotations

import asyncio
import math
import threading
from collections.abc import Sequence

import pytest
from lanyard_model_server.app import build_app
from lanyard_model_server.batcher import MicroBatcher, Overloaded
from lanyard_model_server.scorer import sigmoid
from lanyard_model_server.settings import ModelServerSettings
from starlette.testclient import TestClient


class FakeScorer:
    """Scores a pair by how many query words the document contains; records each batch."""

    model_name = "fake-reranker"

    def __init__(self, *, fail: bool = False) -> None:
        self.batches: list[int] = []
        self.fail = fail
        self._lock = threading.Lock()

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        with self._lock:
            self.batches.append(len(pairs))
        if self.fail:
            raise RuntimeError("model crashed")
        out = []
        for query, document in pairs:
            words = set(query.lower().split())
            hits = sum(1 for w in document.lower().split() if w in words)
            out.append(hits / (hits + 1))
        return out


def _client(scorer: FakeScorer, **overrides: object) -> TestClient:
    settings = ModelServerSettings(**overrides)  # type: ignore[arg-type]
    return TestClient(build_app(settings, lambda: scorer))


def test_sigmoid_is_stable_at_the_extremes() -> None:
    assert sigmoid(0) == 0.5
    assert sigmoid(1000) == pytest.approx(1.0)
    assert sigmoid(-1000) == pytest.approx(0.0)
    assert sigmoid(2.0) == pytest.approx(1 / (1 + math.exp(-2.0)))


def test_rerank_scores_in_the_order_sent() -> None:
    with _client(FakeScorer()) as client:
        response = client.post(
            "/v1/rerank",
            json={"query": "brp share code", "documents": ["bank details", "brp share code"]},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["model"] == "fake-reranker"
    assert body["scores"][0] < body["scores"][1]


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"query": "", "documents": ["x"]}, 422),
        ({"query": "q", "documents": []}, 422),
        ({"query": "q"}, 422),
        ({"query": "q", "documents": ["x"], "extra": 1}, 422),
        ({"query": "q", "documents": ["x"] * 6}, 422),
        ({"query": "q" * 30, "documents": ["x"]}, 422),
        ({"query": "q", "documents": ["x" * 41]}, 422),
    ],
)
def test_invalid_requests_are_refused(payload: dict[str, object], status: int) -> None:
    scorer = FakeScorer()
    with _client(scorer, max_documents=5, max_query_chars=20, max_document_chars=40) as client:
        response = client.post("/v1/rerank", json=payload)
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/problem+json")
    assert scorer.batches == []


def test_not_json_is_refused() -> None:
    with _client(FakeScorer()) as client:
        response = client.post("/v1/rerank", content=b"not json")
    assert response.status_code == 422


def test_health_and_readiness() -> None:
    with _client(FakeScorer()) as client:
        assert client.get("/health/live").status_code == 200
        ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "model": "fake-reranker"}


def test_scorer_failure_is_a_500() -> None:
    with _client(FakeScorer(fail=True)) as client:
        response = client.post("/v1/rerank", json={"query": "q", "documents": ["x"]})
    assert response.status_code == 500


async def test_concurrent_requests_share_batches() -> None:
    scorer = FakeScorer()
    batcher = MicroBatcher(scorer, max_pairs=32, max_wait_s=0.05, max_queue=1000)
    await batcher.start()
    try:
        results = await asyncio.gather(
            *(batcher.score([(f"q{i}", f"d{i} q{i}")] * 3) for i in range(8))
        )
    finally:
        await batcher.stop()
    assert all(len(r) == 3 for r in results)
    assert sum(scorer.batches) == 24
    assert len(scorer.batches) < 8  # requests were scored together, not one pass each


async def test_a_large_request_is_split_across_batches() -> None:
    scorer = FakeScorer()
    batcher = MicroBatcher(scorer, max_pairs=4, max_wait_s=0.0, max_queue=1000)
    await batcher.start()
    try:
        pairs = [("query", f"document {i} query") for i in range(10)]
        scores = await batcher.score(pairs)
    finally:
        await batcher.stop()
    assert len(scores) == 10
    assert max(scorer.batches) <= 4
    assert sum(scorer.batches) == 10


async def test_a_full_queue_is_overloaded() -> None:
    batcher = MicroBatcher(FakeScorer(), max_pairs=4, max_wait_s=0.0, max_queue=3)
    await batcher.start()
    try:
        with pytest.raises(Overloaded):
            await batcher.score([("q", "d")] * 4)
    finally:
        await batcher.stop()


async def test_a_failed_batch_fails_every_job_in_it() -> None:
    batcher = MicroBatcher(FakeScorer(fail=True), max_pairs=8, max_wait_s=0.02, max_queue=100)
    await batcher.start()
    try:
        outcomes = await asyncio.gather(
            batcher.score([("q", "a")]), batcher.score([("q", "b")]), return_exceptions=True
        )
    finally:
        await batcher.stop()
    assert all(isinstance(o, RuntimeError) for o in outcomes)


def test_a_repeated_pair_is_scored_once() -> None:
    scorer = FakeScorer()
    body = {"query": "police clearance age", "documents": ["clearance within 90 days", "bank"]}
    with _client(scorer) as client:
        first = client.post("/v1/rerank", json=body).json()["scores"]
        assert sum(scorer.batches) == 2
        second = client.post("/v1/rerank", json=body).json()["scores"]
        assert sum(scorer.batches) == 2  # both pairs came from the cache
        mixed = client.post(
            "/v1/rerank", json={**body, "documents": ["new text", *body["documents"]]}
        ).json()["scores"]
    assert first == second
    assert sum(scorer.batches) == 3  # only the new pair was scored
    assert mixed[1:] == first  # cached and fresh scores come back in the order sent


def test_the_score_cache_can_be_turned_off() -> None:
    scorer = FakeScorer()
    body = {"query": "q", "documents": ["q doc"]}
    with _client(scorer, score_cache_size=0) as client:
        client.post("/v1/rerank", json=body)
        client.post("/v1/rerank", json=body)
    assert sum(scorer.batches) == 2
