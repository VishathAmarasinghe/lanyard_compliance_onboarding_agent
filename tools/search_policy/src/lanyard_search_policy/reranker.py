"""The client for the reranker on the model server (services/model-server, architecture §12).

    POST {MODEL_SERVER_URL}/v1/rerank  {"query": "...", "documents": ["...", ...]}
      -> {"model": "BAAI/bge-reranker-v2-m3-int8", "scores": [0.93, 0.02, ...]}

Scores are relevance in [0, 1] (the sigmoid of the cross-encoder's logit), in the order sent.
The server is on the internal `core` network; only workers reach it, never the internet.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

import httpx

log = logging.getLogger(__name__)


class RerankerUnavailable(RuntimeError):  # noqa: N818 - reads as a state
    """The model server could not score the pairs (down, timed out, or answered badly)."""


class Reranker(Protocol):
    async def rerank(self, query: str, documents: list[str]) -> list[float]: ...


class HttpReranker:
    """Scores (query, document) pairs on the model server."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_s: float = 20.0,
        retries: int = 2,
        retry_delay_s: float = 2.0,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=httpx.Timeout(timeout_s)
        )
        self._retries = retries
        self._retry_delay_s = retry_delay_s

    async def aclose(self) -> None:
        await self._client.aclose()

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        try:
            response = await self._post(query, documents)
            response.raise_for_status()
            scores = response.json().get("scores")
        except (httpx.HTTPError, ValueError) as error:
            raise RerankerUnavailable(f"reranker failed ({type(error).__name__})") from error
        if (
            not isinstance(scores, list)
            or len(scores) != len(documents)
            or not all(isinstance(s, int | float) for s in scores)
        ):
            raise RerankerUnavailable("reranker answered with the wrong number of scores")
        return [float(s) for s in scores]

    async def _post(self, query: str, documents: list[str]) -> httpx.Response:
        """One rerank call, retried a little while the server is starting or busy: a refused
        connection or a 503 (model still loading, queue full) is worth a short wait, since
        the alternative is a degraded run. A timeout is not retried; it already waited."""
        attempt = 0
        while True:
            try:
                response = await self._client.post(
                    "/v1/rerank", json={"query": query, "documents": documents}
                )
            except httpx.ConnectError:
                if attempt >= self._retries:
                    raise
            else:
                if response.status_code != 503 or attempt >= self._retries:
                    return response
            attempt += 1
            log.info("reranker not ready; retrying", extra={"attempt": attempt})
            await asyncio.sleep(self._retry_delay_s * attempt)
