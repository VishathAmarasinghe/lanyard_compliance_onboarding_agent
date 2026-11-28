"""The cross-encoder behind the server: ONNX Runtime on CPU through FastEmbed.

`Scorer` is what the batcher calls; tests use a fake. FastEmbed's `TextCrossEncoder` returns
the model's raw logit per pair; the server turns it into a relevance in [0, 1] with the
sigmoid, which is how BGE rerankers are meant to be read and what the retrieval threshold
(`SEARCH_RERANK_THRESHOLD`) is set against.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger(__name__)


class Scorer(Protocol):
    """Scores (query, document) pairs; synchronous and CPU-bound (run in a worker thread)."""

    model_name: str

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[float]: ...


def sigmoid(logit: float) -> float:
    """A numerically safe logistic function."""
    if logit >= 0:
        return 1.0 / (1.0 + math.exp(-logit))
    z = math.exp(logit)
    return z / (1.0 + z)


class FastEmbedScorer:
    """`bge-reranker-v2-m3-int8` (or another FastEmbed cross-encoder), loaded once per process."""

    def __init__(
        self,
        model_name: str,
        *,
        cache_dir: Path | None = None,
        threads: int | None = None,
        batch_size: int = 32,
    ) -> None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        self.model_name = model_name
        self._batch_size = batch_size
        self._model: Any = TextCrossEncoder(
            model_name,
            cache_dir=str(cache_dir) if cache_dir else None,
            threads=threads,
        )
        log.info("reranker loaded", extra={"model": model_name})

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[float]:
        if not pairs:
            return []
        logits = self._model.rerank_pairs(list(pairs), batch_size=self._batch_size)
        return [sigmoid(float(value)) for value in logits]
