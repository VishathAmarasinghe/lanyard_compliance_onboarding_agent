"""OpenAI embeddings with the model stamp, and no fallback (architecture section 13, R10-5).

    client = layer.embeddings()
    vectors = await client.aembed_documents(chunks)
    client.stamp.as_metadata()          # stored in each collection's metadata
    client.check_compatible(metadata)   # workers refuse to start on a mismatch

Vectors from different models cannot be compared, so an outage raises `EmbeddingsUnavailable`
instead of switching models; SPEC-13 turns that into BM25-only retrieval and a degraded run.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import openai
from langchain_core.embeddings import Embeddings
from pydantic import SecretStr

from py_common.llm.config import EmbeddingsConfig
from py_common.llm.errors import (
    EmbeddingModelMismatch,
    EmbeddingsUnavailable,
    is_infrastructure_error,
)
from py_common.llm.ledger import ModelCall, TokenUsage, cost_of, current_run
from py_common.llm.limiter import ProviderRateLimiter

log = logging.getLogger(__name__)

STAMP_MODEL = "embedding_model"
STAMP_DIMENSIONS = "embedding_dimensions"
STAMP_PROVIDER = "embedding_provider"


@dataclass(frozen=True)
class EmbeddingStamp:
    """Which model and size made a set of vectors."""

    provider: str
    model: str
    dimensions: int

    def as_metadata(self) -> dict[str, Any]:
        return {
            STAMP_PROVIDER: self.provider,
            STAMP_MODEL: self.model,
            STAMP_DIMENSIONS: self.dimensions,
        }

    @classmethod
    def from_metadata(cls, metadata: Mapping[str, Any]) -> EmbeddingStamp:
        try:
            return cls(
                provider=str(metadata[STAMP_PROVIDER]),
                model=str(metadata[STAMP_MODEL]),
                dimensions=int(metadata[STAMP_DIMENSIONS]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise EmbeddingModelMismatch(
                f"collection metadata has no embedding stamp: {exc}"
            ) from exc


class EmbeddingsClient(Embeddings):
    """`text-embedding-3-large` through the OpenAI SDK, batched, rate-limited and costed.

    The async methods go through the shared rate limiter; the sync methods (required by
    LangChain's `Embeddings` interface) do not, and exist for scripts and tests.
    """

    def __init__(
        self,
        config: EmbeddingsConfig,
        *,
        api_key: SecretStr,
        limiter: ProviderRateLimiter | None = None,
        http_client: Any | None = None,
        http_async_client: Any | None = None,
    ) -> None:
        self._config = config
        self._limiter = limiter
        common: dict[str, Any] = {
            "api_key": api_key.get_secret_value(),
            "timeout": config.timeout_s,
            "max_retries": config.max_retries,
        }
        self._sync = openai.OpenAI(**common, http_client=http_client)
        self._async = openai.AsyncOpenAI(**common, http_client=http_async_client)
        self.stamp = EmbeddingStamp(str(config.provider), config.model, config.dimensions)

    # ------------------------------------------------------------------------- the stamp

    def check_compatible(self, metadata: Mapping[str, Any]) -> None:
        """Raise `EmbeddingModelMismatch` unless a collection was built by this model and size."""
        stored = EmbeddingStamp.from_metadata(metadata)
        if stored != self.stamp:
            raise EmbeddingModelMismatch(
                f"collection was embedded with {stored.model} ({stored.dimensions} dims); "
                f"queries use {self.stamp.model} ({self.stamp.dimensions} dims)"
            )

    # ------------------------------------------------------------------------- embedding

    def _batches(self, texts: Sequence[str]) -> list[list[str]]:
        size = self._config.batch_size
        return [list(texts[i : i + size]) for i in range(0, len(texts), size)]

    def _vectors(self, response: Any, expected: int) -> list[list[float]]:
        vectors = [list(item.embedding) for item in sorted(response.data, key=lambda d: d.index)]
        if len(vectors) != expected:
            raise EmbeddingsUnavailable(f"asked for {expected} vectors, got {len(vectors)}")
        for vector in vectors:
            if len(vector) != self._config.dimensions:
                raise EmbeddingModelMismatch(
                    f"{self._config.model} returned {len(vector)} dims, "
                    f"expected {self._config.dimensions}"
                )
        return vectors

    def _record(self, response: Any, started: float) -> int:
        tokens = int(getattr(getattr(response, "usage", None), "total_tokens", 0) or 0)
        usage = TokenUsage(input_tokens=tokens)
        call = ModelCall(
            role="embeddings",
            provider=str(self._config.provider),
            model=self._config.model,
            attempt="primary",
            prompt_name=None,
            prompt_version=None,
            usage=usage,
            cost_usd=cost_of(usage, self._config.price) if tokens else Decimal(0),
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        run = current_run()
        if run is not None:
            run.add(call)
        log.info(
            "embeddings call",
            extra={"model": call.model, "tokens_in": tokens, "latency_ms": call.latency_ms},
        )
        return tokens

    def _request(self, batch: list[str]) -> dict[str, Any]:
        return {
            "model": self._config.model,
            "input": batch,
            "dimensions": self._config.dimensions,
            "encoding_format": "float",
        }

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for batch in self._batches(texts):
            estimate = math.ceil(sum(len(text) for text in batch) / 4) + len(batch)
            reservation = None
            if self._limiter is not None:
                reservation = await self._limiter.acquire(
                    str(self._config.provider), self._config.model, estimate
                )
            started = time.monotonic()
            try:
                response = await self._async.embeddings.create(**self._request(batch))
            except Exception as exc:
                if reservation is not None and self._limiter is not None:
                    await self._limiter.settle(reservation, 0)
                if is_infrastructure_error(exc):
                    raise EmbeddingsUnavailable(
                        f"{self._config.model} unavailable ({type(exc).__name__})"
                    ) from exc
                raise
            used = self._record(response, started)
            if reservation is not None and self._limiter is not None:
                await self._limiter.settle(reservation, used or estimate)
            vectors += self._vectors(response, len(batch))
        return vectors

    async def aembed_query(self, text: str) -> list[float]:
        return (await self.aembed_documents([text]))[0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for batch in self._batches(texts):
            started = time.monotonic()
            try:
                response = self._sync.embeddings.create(**self._request(batch))
            except Exception as exc:
                if is_infrastructure_error(exc):
                    raise EmbeddingsUnavailable(
                        f"{self._config.model} unavailable ({type(exc).__name__})"
                    ) from exc
                raise
            self._record(response, started)
            vectors += self._vectors(response, len(batch))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]
